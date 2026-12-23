"""SQLite 存储：仅保存按 IP 的限流计数（固定时间窗）。

用 SQLAlchemy Core 建一张小表；SQLite 开启 WAL 后，多 worker 并发读写也不会互相阻塞。
"""
from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    delete,
    event,
)
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from .config import settings

_is_sqlite = settings.DATABASE_URL.startswith("sqlite")
# UPSERT 是方言相关语法：默认 SQLite，换 PostgreSQL 时自动切换
_insert = sqlite_insert if _is_sqlite else pg_insert

engine = create_engine(
    settings.DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 15} if _is_sqlite else {},
    echo=False,
)

metadata = MetaData()

rate_limits = Table(
    "rate_limits",
    metadata,
    Column("ip", String(64), primary_key=True),
    Column("window_start", Integer, primary_key=True),
    Column("count", Integer, nullable=False),
)

if _is_sqlite:

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, _connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA busy_timeout=5000")
        cursor.close()


def init_db() -> None:
    """建表（幂等）。"""
    metadata.create_all(bind=engine)


def hit_rate_limit(ip: str, window_start: int, limit: int) -> tuple[bool, int]:
    """在固定时间窗内为 ip 计数一次。

    返回 (是否超限, 本窗口剩余可用次数)。并发安全：依赖 SQLite 的原子 UPSERT。
    """
    stmt = (
        _insert(rate_limits)
        .values(ip=ip, window_start=window_start, count=1)
        .on_conflict_do_update(
            index_elements=[rate_limits.c.ip, rate_limits.c.window_start],
            set_={"count": rate_limits.c.count + 1},
        )
        .returning(rate_limits.c.count)
    )
    with engine.begin() as conn:
        count = conn.execute(stmt).scalar_one()
        # 顺手清理过期窗口：表里始终只有最近两分钟的少量行
        conn.execute(delete(rate_limits).where(rate_limits.c.window_start < window_start - 1))
    return count > limit, max(0, limit - count)
