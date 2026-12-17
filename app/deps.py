"""依赖注入：认证拿当前用户、校验租户成员身份、校验权限点。

这是「授权」的落点——业务代码只声明「我需要哪个权限点」，鉴权逻辑集中在这里。
授权链路（来自技能文档）：
    请求 → 验 JWT 拿 user_id → 查租户成员(role) → 查 role 的权限集 → 命中放行 / 否则 403
"""
from fastapi import Depends, HTTPException, Query, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from .database import get_db
from .models import Permission, Role, TenantUser, User
from .security import decode_access_token

bearer_scheme = HTTPBearer(auto_error=False)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    """认证：从 Authorization: Bearer <token> 解析出当前用户。"""
    if credentials is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="缺少登录凭证")
    user_id = decode_access_token(credentials.credentials)
    if user_id is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="登录凭证无效或已过期")
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="用户不存在或已禁用")
    return user


def get_membership(tenant_id: int, user: User, db: Session) -> TenantUser:
    """校验用户是否属于该租户（IDOR 防护：任何按 id 取资源都要校验归属）。"""
    m = (
        db.query(TenantUser)
        .filter(TenantUser.tenant_id == tenant_id, TenantUser.user_id == user.id)
        .first()
    )
    if m is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="您不是该租户的成员")
    return m


def require_permission(code: str):
    """返回一个依赖：校验当前用户在指定租户内是否拥有某权限点。

    用法：def consume(..., membership=Depends(require_permission("billing:consume")))
    """

    def checker(
        tenant_id: int = Query(..., description="租户ID"),
        user: User = Depends(get_current_user),
        db: Session = Depends(get_db),
    ) -> TenantUser:
        m = get_membership(tenant_id, user, db)
        has = (
            db.query(Permission)
            .join(Permission.roles)
            .filter(Role.id == m.role_id, Permission.code == code)
            .first()
        )
        if has is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN, detail=f"缺少权限点: {code}"
            )
        return m

    return checker
