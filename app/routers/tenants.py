"""租户路由：创建租户、列出我加入的租户。"""
from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from ..database import get_db
from ..deps import get_current_user
from ..models import Role, Tenant, TenantUser, User
from ..schemas import TenantIn, TenantOut

router = APIRouter(prefix="/tenants", tags=["租户"])


@router.post("", response_model=TenantOut, status_code=status.HTTP_201_CREATED)
def create_tenant(
    data: TenantIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """创建租户，创建者自动成为 owner。"""
    if db.query(Tenant).filter(Tenant.slug == data.slug).first():
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="该 slug 已被占用")

    owner_role = db.query(Role).filter(Role.name == "owner").first()
    tenant = Tenant(name=data.name, slug=data.slug)
    db.add(tenant)
    db.flush()  # 立即拿到 tenant.id
    db.add(TenantUser(tenant_id=tenant.id, user_id=user.id, role_id=owner_role.id))
    db.commit()
    db.refresh(tenant)
    return TenantOut(id=tenant.id, name=tenant.name, slug=tenant.slug, role="owner")


@router.get("", response_model=list[TenantOut])
def list_tenants(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """列出当前用户加入的所有租户，并附上各自的角色。"""
    rows = (
        db.query(Tenant, TenantUser)
        .join(TenantUser, TenantUser.tenant_id == Tenant.id)
        .filter(TenantUser.user_id == user.id)
        .all()
    )
    return [TenantOut(id=t.id, name=t.name, slug=t.slug, role=m.role.name) for t, m in rows]
