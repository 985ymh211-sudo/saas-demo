"""数据模型：多租户 + RBAC + 订阅计费 + 配额。

对应技能文档里的核心表：
  users / tenants / roles / permissions / role_permissions / tenant_users
  plans / subscriptions / orders / usages

多租户隔离用「共享库共享表 + tenant_id 行级隔离」——SaaS 起步的标准做法，
规模上来后再拆独立库 / 独立 schema。
"""
from datetime import datetime, timezone

from sqlalchemy import String, Integer, Boolean, DateTime, ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def utcnow() -> datetime:
    """统一用 UTC 时间（naive）。SQLite 不保存时区信息，用 naive UTC 避免比较时报错。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(Base):
    """用户（全局账号）。登录方式与租户成员关系分开存。"""
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    memberships: Mapped[list["TenantUser"]] = relationship(back_populates="user")


class Tenant(Base):
    """租户（组织）。所有业务数据都挂 tenant_id 做行级隔离。"""
    __tablename__ = "tenants"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    slug: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    memberships: Mapped[list["TenantUser"]] = relationship(back_populates="tenant")


class Role(Base):
    """角色（owner / admin / member）。通过 role_permissions 关联权限点。"""
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50), unique=True)
    description: Mapped[str] = mapped_column(String(255), default="")

    permissions: Mapped[list["Permission"]] = relationship(
        secondary="role_permissions", back_populates="roles"
    )


class Permission(Base):
    """权限点，用 resource:action 编码（如 billing:consume），便于代码判定。"""
    __tablename__ = "permissions"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    description: Mapped[str] = mapped_column(String(255), default="")

    roles: Mapped[list["Role"]] = relationship(
        secondary="role_permissions", back_populates="permissions"
    )


class RolePermission(Base):
    """角色-权限 多对多中间表。"""
    __tablename__ = "role_permissions"

    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"), primary_key=True)
    permission_id: Mapped[int] = mapped_column(ForeignKey("permissions.id"), primary_key=True)


class TenantUser(Base):
    """租户成员：把「用户 ↔ 租户 ↔ 角色」绑定在一起。"""
    __tablename__ = "tenant_users"

    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"))

    user: Mapped["User"] = relationship(back_populates="memberships")
    tenant: Mapped["Tenant"] = relationship(back_populates="memberships")
    role: Mapped["Role"] = relationship()


class Plan(Base):
    """套餐。价格用「分」存整数，避免浮点误差。"""
    __tablename__ = "plans"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(50), unique=True)  # free / pro
    name: Mapped[str] = mapped_column(String(100))
    price_cents: Mapped[int] = mapped_column(Integer, default=0)
    billing_cycle: Mapped[str] = mapped_column(String(20), default="monthly")  # monthly/yearly
    quota_limit: Mapped[int] = mapped_column(Integer, default=0)  # 每计费周期的配额
    description: Mapped[str] = mapped_column(Text, default="")


class Subscription(Base):
    """订阅：租户当前有效的套餐与到期时间。"""
    __tablename__ = "subscriptions"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("plans.id"))
    status: Mapped[str] = mapped_column(String(20), default="active")  # active/canceled/expired
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    plan: Mapped["Plan"] = relationship()


class Order(Base):
    """订单：记录每一次下单，用作「幂等发额」的依据。

    provider_order_id 是支付网关侧的单号，webhook 靠它定位订单，
    金额/套餐一律以这里的 plan 映射为准，绝不读 webhook 请求体。
    """
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey("plans.id"))
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending/paid/failed
    provider: Mapped[str] = mapped_column(String(50), default="mock")
    provider_order_id: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    # PayPal 侧订单号（沙盒/live 模式用，mock 模式为空）
    paypal_order_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    plan: Mapped["Plan"] = relationship()


class Usage(Base):
    """配额用量：每个租户每个计费周期一行，服务端强制校验。"""
    __tablename__ = "usages"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_id: Mapped[int] = mapped_column(ForeignKey("tenants.id"), index=True)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    limit_count: Mapped[int] = mapped_column(Integer, default=0)
    used_count: Mapped[int] = mapped_column(Integer, default=0)


class VerificationCode(Base):
    """邮箱验证码 / 密码重置码。

    开发模式下验证码直接可见（mail.py 返回），生产走 SMTP 邮件。
    """
    __tablename__ = "verification_codes"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(255), index=True)
    code: Mapped[str] = mapped_column(String(16))
    purpose: Mapped[str] = mapped_column(String(20))  # register / reset_password
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
