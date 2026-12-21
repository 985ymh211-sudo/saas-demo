"""Pydantic 请求/响应模型：定义每个 API 的输入输出契约。

与数据库模型（models.py）分开，避免把内部字段（如 password_hash）直接暴露给客户端。
"""
from datetime import datetime

from pydantic import BaseModel, Field


# ---------- 认证 ----------
class RegisterIn(BaseModel):
    email: str
    password: str = Field(min_length=6, max_length=128)
    code: str  # 邮箱验证码


class SendCodeIn(BaseModel):
    email: str
    purpose: str = "register"  # register / reset_password


class ForgotPasswordIn(BaseModel):
    email: str


class ResetPasswordIn(BaseModel):
    email: str
    code: str
    new_password: str = Field(min_length=6, max_length=128)


class LoginIn(BaseModel):
    email: str
    password: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"


class UserOut(BaseModel):
    id: int
    email: str
    is_active: bool

    model_config = {"from_attributes": True}


# ---------- 租户 ----------
class TenantIn(BaseModel):
    name: str
    slug: str = Field(min_length=2, max_length=50)


class TenantOut(BaseModel):
    id: int
    name: str
    slug: str
    role: str  # 当前用户在该租户内的角色名


# ---------- 订阅 / 订单 ----------
class OrderIn(BaseModel):
    tenant_id: int
    plan_code: str  # 只传套餐 code，价格/配额以服务端 plan 为准


class OrderOut(BaseModel):
    id: int
    tenant_id: int
    plan_code: str
    amount_cents: int
    status: str
    provider_order_id: str
    pay_url: str  # 模拟支付网关的收银地址


class WebhookPayload(BaseModel):
    event: str
    provider_order_id: str


# ---------- 配额 ----------
class UsageOut(BaseModel):
    tenant_id: int
    plan_code: str
    limit_count: int
    used_count: int
    remaining: int


class ConsumeOut(BaseModel):
    ok: bool
    remaining: int
    used_count: int
