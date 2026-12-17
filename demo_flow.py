"""端到端验证脚本：跑通「注册 → 登录 → 建租户 → 下单 → 支付 → webhook 发额 → 消耗 → 配额耗尽 → 升级」全流程。

用法：
    1. 先启动服务：  uvicorn app.main:app --reload
    2. 再运行本脚本：python demo_flow.py

它会直接对 http://127.0.0.1:8000 发起真实 HTTP 请求，每一步打印状态码与关键结果。
"""
import hashlib
import hmac
import json

import httpx

BASE = "http://127.0.0.1:8000"


def show(step, label, resp):
    print(f"\n[{step}] {label}")
    print(f"    {resp.request.method} {resp.request.url} -> HTTP {resp.status_code}")
    body = resp.json()
    print(f"    {body}")


def main():
    with httpx.Client(base_url=BASE, timeout=10) as c:
        email = "demo@example.com"
        password = "pass123456"

        # 1. 注册
        r = c.post("/auth/register", json={"email": email, "password": password})
        if r.status_code == 409:
            print("\n[1] 注册（用户已存在，跳过，稍后直接登录）")
        else:
            show(1, "注册新用户", r)

        # 2. 登录拿 JWT
        r = c.post("/auth/login", json={"email": email, "password": password})
        show(2, "登录获取 JWT", r)
        token = r.json()["access_token"]
        auth = {"Authorization": f"Bearer {token}"}

        # 3. 创建租户（创建者自动成为 owner）
        r = c.post("/tenants", json={"name": "我的公司", "slug": "myco"}, headers=auth)
        show(3, "创建租户", r)
        tenant_id = r.json()["id"]

        # 4. 下单订阅 free（配额 = 3）
        r = c.post(
            "/subscriptions/orders",
            json={"tenant_id": tenant_id, "plan_code": "free"},
            headers=auth,
        )
        show(4, "创建订阅订单（free）", r)
        pay_url = r.json()["pay_url"]

        # 5. 模拟支付（网关付款 → 触发 webhook → 激活订阅 + 发放配额）
        r = c.post(pay_url)
        show(5, "模拟支付（触发 webhook 激活 + 发额）", r)

        # 6. 查看配额
        r = c.get("/billing/usage", params={"tenant_id": tenant_id}, headers=auth)
        show(6, "查看配额", r)

        # 7. 消耗配额 3 次（应全部成功）
        for i in range(3):
            r = c.post("/billing/consume", params={"tenant_id": tenant_id}, headers=auth)
            show(f"7.{i + 1}", f"调用核心功能（消耗配额）第 {i + 1} 次", r)

        # 8. 第 4 次应返回 403（配额耗尽，服务端强制）
        r = c.post("/billing/consume", params={"tenant_id": tenant_id}, headers=auth)
        show(8, "第 4 次调用（应 403 配额耗尽）", r)

        # 9. 升级到 pro（配额 = 100）再消费
        r = c.post(
            "/subscriptions/orders",
            json={"tenant_id": tenant_id, "plan_code": "pro"},
            headers=auth,
        )
        r = c.post(r.json()["pay_url"])
        show(9, "升级到 pro 并支付", r)
        r = c.post("/billing/consume", params={"tenant_id": tenant_id}, headers=auth)
        show(10, "升级后再次消费（应成功）", r)

        # 10. 验证 webhook 验签：错误签名 → 401；正确签名 → 激活
        r = c.post(
            "/subscriptions/orders",
            json={"tenant_id": tenant_id, "plan_code": "pro"},
            headers=auth,
        )
        oid = r.json()["provider_order_id"]
        body = json.dumps({"event": "payment.succeeded", "provider_order_id": oid})

        r = c.post("/subscriptions/webhook", content=body, headers={"X-Signature": "0" * 64})
        show(11, "webhook 错误签名（应 401 被拒）", r)

        from app.config import settings

        good_sig = hmac.new(settings.WEBHOOK_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
        r = c.post("/subscriptions/webhook", content=body, headers={"X-Signature": good_sig})
        show(12, "webhook 正确签名（应成功激活）", r)

    print("\n=== 端到端流程跑通完成 ===")


if __name__ == "__main__":
    main()
