"""PayPal Orders API v2 封装（沙盒 / 生产）。

只在 PAYPAL_MODE 为 sandbox / live 时使用；mock 模式完全不经过这里。

四个能力：拿 token、创建订单、捕获订单、webhook 验签。
"""
import base64

import httpx

from .config import settings


def _api_base() -> str:
    return "https://api-m.sandbox.paypal.com" if settings.PAYPAL_MODE == "sandbox" else "https://api-m.paypal.com"


def _basic_auth() -> str:
    raw = f"{settings.PAYPAL_CLIENT_ID}:{settings.PAYPAL_CLIENT_SECRET}"
    return base64.b64encode(raw.encode()).decode()


def _access_token() -> str:
    """用 client_id + secret 换取访问令牌。"""
    r = httpx.post(
        f"{_api_base()}/v1/oauth2/token",
        headers={"Authorization": f"Basic {_basic_auth()}"},
        data={"grant_type": "client_credentials"},
        timeout=20,
    )
    r.raise_for_status()
    return r.json()["access_token"]


def create_order(
    amount_cents: int,
    currency: str,
    custom_id: str,
    return_url: str,
    cancel_url: str,
) -> dict:
    """创建 PayPal 订单，返回 {paypal_order_id, approve_url}。

    custom_id 传我们自己系统的订单号（provider_order_id），
    这样 webhook 回调时能靠它定位到本地订单。
    """
    token = _access_token()
    amount = f"{amount_cents / 100:.2f}"  # 分 -> 元，两位小数
    body = {
        "intent": "CAPTURE",
        "purchase_units": [
            {
                "custom_id": custom_id,
                "amount": {"currency_code": currency, "value": amount},
            }
        ],
        "application_context": {
            "return_url": return_url,
            "cancel_url": cancel_url,
            "user_action": "PAY_NOW",
        },
    }
    r = httpx.post(
        f"{_api_base()}/v2/checkout/orders",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json=body,
        timeout=20,
    )
    r.raise_for_status()
    data = r.json()
    approve = next(link["href"] for link in data["links"] if link["rel"] == "approve")
    return {"paypal_order_id": data["id"], "approve_url": approve}


def capture_order(paypal_order_id: str) -> dict:
    """捕获（真正扣款）。返回 PayPal 的 capture 结果。"""
    token = _access_token()
    r = httpx.post(
        f"{_api_base()}/v2/checkout/orders/{paypal_order_id}/capture",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        timeout=20,
    )
    r.raise_for_status()
    return r.json()


def verify_webhook(headers: dict, raw_body: str) -> bool:
    """用 PayPal 官方接口验签 webhook，返回是否通过。

    headers 里取 paypal-* 开头的几个字段，raw_body 传原始 JSON 字符串。
    """
    token = _access_token()
    verify_body = {
        "auth_algo": headers.get("paypal-auth-algo"),
        "cert_url": headers.get("paypal-cert-url"),
        "transmission_id": headers.get("paypal-transmission-id"),
        "transmission_sig": headers.get("paypal-transmission-sig"),
        "transmission_time": headers.get("paypal-transmission-time"),
        "webhook_id": settings.PAYPAL_WEBHOOK_ID,
        "webhook_event": raw_body,
    }
    r = httpx.post(
        f"{_api_base()}/v1/notifications/verify-webhook-signature",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        json=verify_body,
        timeout=20,
    )
    r.raise_for_status()
    return r.json().get("verification_status") == "SUCCESS"
