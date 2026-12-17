"""初始化种子数据：内置角色、权限点、套餐。

在应用启动时（main.py 的 lifespan）自动执行，幂等——重复执行不会产生重复数据。
"""
from sqlalchemy.orm import Session

from .database import Base, SessionLocal, engine
from .models import Permission, Plan, Role


def seed(db: Session) -> None:
    # 1) 权限点（resource:action 编码，便于代码判定）
    perms = {
        "tenant:manage": "管理租户成员",
        "billing:read": "查看用量",
        "billing:consume": "调用核心付费功能",
    }
    perm_objs: dict[str, Permission] = {}
    for code, desc in perms.items():
        p = db.query(Permission).filter(Permission.code == code).first()
        if p is None:
            p = Permission(code=code, description=desc)
            db.add(p)
            db.flush()
        perm_objs[code] = p

    # 2) 角色及其权限点
    roles = {
        "owner": ["tenant:manage", "billing:read", "billing:consume"],
        "admin": ["tenant:manage", "billing:read", "billing:consume"],
        "member": ["billing:read", "billing:consume"],
    }
    for name, codes in roles.items():
        r = db.query(Role).filter(Role.name == name).first()
        if r is None:
            r = Role(name=name, description=name)
            db.add(r)
            db.flush()
        r.permissions = [perm_objs[c] for c in codes]

    # 3) 套餐（free 配额设小，便于演示配额耗尽）
    plans = [
        {
            "code": "free",
            "name": "免费版",
            "price_cents": 0,
            "billing_cycle": "monthly",
            "quota_limit": 3,
            "description": "体验用，每周期 3 次",
        },
        {
            "code": "pro",
            "name": "专业版",
            "price_cents": 9900,
            "billing_cycle": "monthly",
            "quota_limit": 100,
            "description": "每周期 100 次",
        },
    ]
    for p in plans:
        if db.query(Plan).filter(Plan.code == p["code"]).first() is None:
            db.add(Plan(**p))

    db.commit()


def init_db() -> None:
    """建表 + 写种子数据（幂等）。"""
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed(db)
    finally:
        db.close()
