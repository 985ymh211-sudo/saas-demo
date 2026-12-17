"""订阅计费闭环：下单 → 支付（mock 或 PayPal 沙盒）→ 回调验签 → 激活订阅 / 发放配额。

铁律：
1. webhook 必须验签（mock 用 HMAC；PayPal 用官方 verify-webhook-signature）
2. 金额/套餐从服务端订单映射表取，绝不读请求体
3. 幂等：同一订单重复回调不重复发额
4. 下单要求已登录（依赖 get_current_user）
"""
import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from sqlalchemy.orm import Session

from .. import paypal
from ..config import settings
from ..database import get_db
from ..deps import get_current_user, get_membership
from ..models import Order, Plan, Subscription, Usage, User
from ..schemas import OrderIn, OrderOut

router = APIRouter(prefix="/subscriptions", tags=["订阅计费"])


def _is_paypal() -> bool:
    return settings.PAYPAL_MODE in ("sandbox", "live")


def _sign(raw_body: str) -> str:
    return hmac.new(settings.WEBHOOK_SECRET.encode(), raw_body.encode(), hashlib.sha256).hexdigest()


def _grant_order(order: Order, db: Session) -> dict:
    """发额核心（幂等）：把订单标记为已付，激活订阅并发放配额。

    mock 与 PayPal 两条路径验签/定位订单后，都收敛到这里。
    """
    if order.status == "paid":
        return {"status": "already_paid", "order_id": order.id}

    plan = order.plan
    order.status = "paid"
    order.paid_at = datetime.now(timezone.utc)

    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=30 if plan.billing_cycle == "monthly" else 365)

    sub = db.query(Subscription).filter(Subscription.tenant_id == order.tenant_id).first()
    if sub is None:
        sub = Subscription(
            tenant_id=order.tenant_id, plan_id=plan.id, status="active", expires_at=expires_at
        )
        db.add(sub)
    else:
        sub.plan_id = plan.id
        sub.status = "active"
        sub.started_at = now
        sub.expires_at = expires_at

    usage = db.query(Usage).filter(Usage.tenant_id == order.tenant_id).first()
    if usage is None:
        usage = Usage(
            tenant_id=order.tenant_id,
            period_start=now,
            period_end=expires_at,
            limit_count=plan.quota_limit,
            used_count=0,
        )
        db.add(usage)
    else:
        usage.period_start = now
        usage.period_end = expires_at
        usage.limit_count = plan.quota_limit
        usage.used_count = 0

    db.commit()
    return {"status": "activated", "order_id": order.id, "plan": plan.code, "quota": plan.quota_limit}


@router.post("/orders", response_model=OrderOut, status_code=201)
def create_order(
    data: OrderIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """下单：创建 pending 订单，返回支付地址。

    - mock 模式：返回本地模拟支付地址
    - sandbox/live 模式：先调 PayPal 创建订单，返回 PayPal 收银台 approve 链接
    """
    # 1) IDOR 防护：必须是该租户成员才能给它下单
    get_membership(data.tenant_id, user, db)

    # 2) 价格/配额一律以服务端 plan 为准
    plan = db.query(Plan).filter(Plan.code == data.plan_code).first()
    if plan is None:
        raise HTTPException(status_code=404, detail="套餐不存在")

    order = Order(
        tenant_id=data.tenant_id,
        plan_id=plan.id,
        amount_cents=plan.price_cents,
        status="pending",
        provider="paypal" if _is_paypal() else "mock",
        provider_order_id=uuid.uuid4().hex,
    )

    pay_url = f"/subscriptions/mock-pay/{order.provider_order_id}"

    if _is_paypal():
        try:
            result = paypal.create_order(
                amount_cents=plan.price_cents,
                currency="USD",
                custom_id=order.provider_order_id,
                return_url=f"{settings.PUBLIC_BASE_URL}/subscriptions/paypal/return?order={order.provider_order_id}",
                cancel_url=f"{settings.PUBLIC_BASE_URL}/",
            )
        except Exception as e:  # PayPal 调用失败，不要落下半截订单
            db.rollback()
            raise HTTPException(status_code=502, detail=f"PayPal 创建订单失败：{e}")
        order.paypal_order_id = result["paypal_order_id"]
        pay_url = result["approve_url"]

    db.add(order)
    db.commit()
    db.refresh(order)

    return OrderOut(
        id=order.id,
        tenant_id=order.tenant_id,
        plan_code=plan.code,
        amount_cents=order.amount_cents,
        status=order.status,
        provider_order_id=order.provider_order_id,
        pay_url=pay_url,
    )


# ---------- mock 模式（本地，无外部依赖） ----------

@router.post("/mock-pay/{provider_order_id}")
def mock_pay(provider_order_id: str, db: Session = Depends(get_db)):
    """模拟「用户在支付网关完成付款」（仅 mock 模式）。"""
    order = db.query(Order).filter(Order.provider_order_id == provider_order_id).first()
    if order is None:
        raise HTTPException(status_code=404, detail="订单不存在")
    return _grant_order(order, db)


@router.post("/webhook")
async def webhook(request: Request, db: Session = Depends(get_db)):
    """mock 模式验签入口（HMAC-SHA256）。"""
    raw_body = (await request.body()).decode("utf-8")
    signature = request.headers.get("X-Signature", "")
    if not hmac.compare_digest(signature, _sign(raw_body)):
        raise HTTPException(status_code=401, detail="签名校验失败")
    payload = json.loads(raw_body)
    order = db.query(Order).filter(Order.provider_order_id == payload.get("provider_order_id")).first()
    if order is None:
        raise HTTPException(status_code=404, detail="订单不存在")
    return _grant_order(order, db)


# ---------- PayPal 真实支付（沙盒 / 生产） ----------

@router.get("/paypal/return", response_class=HTMLResponse)
def paypal_return(order: str = Query(...), db: Session = Depends(get_db)):
    """用户 approve 后 PayPal 重定向回这里（GET），服务端执行 capture 并发额。"""
    o = db.query(Order).filter(Order.provider_order_id == order).first()
    if o is None:
        return HTMLResponse("<h2>订单不存在</h2>", status_code=404)

    try:
        result = paypal.capture_order(o.paypal_order_id)
        status = result.get("status")
    except Exception as e:
        return HTMLResponse(f"<h2>支付捕获失败</h2><p>{e}</p>", status_code=502)

    if status == "COMPLETED":
        _grant_order(o, db)
        return HTMLResponse("<h2>支付成功，配额已发放</h2><p>可回到网站查看。</p>")
    return HTMLResponse(f"<h2>支付状态：{status}</h2><p>请稍候，以 webhook 通知为准。</p>")


@router.get("/paypal/cancel", response_class=HTMLResponse)
def paypal_cancel():
    return HTMLResponse("<h2>已取消支付</h2><p>可以返回重新下单。</p>")


@router.post("/paypal/webhook")
async def paypal_webhook(request: Request, db: Session = Depends(get_db)):
    """PayPal 异步 webhook 入口：官方验签通过后，按 custom_id 定位订单并发额。"""
    raw_body = (await request.body()).decode("utf-8")

    if not paypal.verify_webhook(dict(request.headers), raw_body):
        raise HTTPException(status_code=401, detail="签名校验失败")

    event = json.loads(raw_body)
    # 只处理「捕获完成」事件，其余忽略
    if event.get("event_type") != "PAYMENT.CAPTURE.COMPLETED":
        return {"status": "ignored", "event_type": event.get("event_type")}

    custom_id = event.get("resource", {}).get("custom_id")
    order = db.query(Order).filter(Order.provider_order_id == custom_id).first()
    if order is None:
        raise HTTPException(status_code=404, detail="订单不存在")

    return _grant_order(order, db)
