"""数据库引擎与会话管理。

使用 SQLAlchemy 2.0。本地演示用 SQLite（零安装、零配置）；
生产环境只需把 config.DATABASE_URL 改成 PostgreSQL，模型代码无需改动。
"""
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase

from .config import settings

# SQLite 需要 check_same_thread=False，才能在 FastAPI 的多线程请求下正常工作
connect_args = (
    {"check_same_thread": False}
    if settings.DATABASE_URL.startswith("sqlite")
    else {}
)

engine = create_engine(settings.DATABASE_URL, connect_args=connect_args, echo=False)

# 每个请求创建一个会话，用完关闭
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


class Base(DeclarativeBase):
    """所有 ORM 模型的基类。"""


def get_db():
    """FastAPI 依赖：为每个请求提供独立的数据库会话。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
