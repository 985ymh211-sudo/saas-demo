"""配额与核心功能：体现「配额服务端强制，不靠前端拦截」。"""
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from ..database import get_db
from ..deps import get_current_user, get_membership, require_permission
from ..models import Subscription, Usage, User
from ..schemas import ConsumeOut, UsageOut

router = APIRouter(prefix="/billing", tags=["配额与核心功能"])


def _get_usage(db: Session, tenant_id: int) -> Usage | None:
    return db.query(Usage).filter(Usage.tenant_id == tenant_id).first()


@router.get("/usage", response_model=UsageOut)
def get_usage(
    tenant_id: int = Query(..., description="租户ID"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """查看当前套餐与剩余配额（需是本租户成员）。"""
    get_membership(tenant_id, user, db)

    usage = _get_usage(db, tenant_id)
    if usage is None:
        raise HTTPException(status_code=404, detail="该租户尚未开通任何套餐")

    sub = db.query(Subscription).filter(Subscription.tenant_id == tenant_id).first()
    plan_code = sub.plan.code if sub else "none"
    return UsageOut(
        tenant_id=tenant_id,
        plan_code=plan_code,
        limit_count=usage.limit_count,
        used_count=usage.used_count,
        remaining=max(usage.limit_count - usage.used_count, 0),
    )


@router.post("/consume", response_model=ConsumeOut)
def consume(
    tenant_id: int = Query(..., description="租户ID"),
    _membership=Depends(require_permission("billing:consume")),
    db: Session = Depends(get_db),
):
    """模拟「调用一次核心付费功能」，消耗 1 个配额。

    注意：配额校验在服务端强制，前端拦不住；没有权限点会被 403。
    """
    usage = _get_usage(db, tenant_id)
    if usage is None:
        raise HTTPException(status_code=status.HTTP_402_PAYMENT_REQUIRED, detail="未开通套餐，请先订阅")

    if usage.limit_count - usage.used_count <= 0:
        # 配额耗尽：服务端直接 403
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="配额已用完，请升级套餐")

    usage.used_count += 1
    db.commit()
    remaining = usage.limit_count - usage.used_count
    return ConsumeOut(ok=True, remaining=remaining, used_count=usage.used_count)
