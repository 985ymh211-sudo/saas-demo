"""SQLite 存储：限流计数、每日免费额度、激活码与 Pro 激活状态。

用 SQLAlchemy Core 建表；SQLite 开启 WAL 后，多 worker 并发读写也不会互相阻塞。
所有 UPSERT 都通过方言 insert 实现，默认 SQLite，切 PostgreSQL 时自动兼容。
"""
from sqlalchemy import (
    Column,
    DateTime,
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
dialect_insert = sqlite_insert if _is_sqlite else pg_insert

engine = create_engine(
    settings.DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": 15} if _is_sqlite else {},
    echo=False,
)

metadata = MetaData()

# 按 IP 的每分钟固定时间窗限流计数
rate_limits = Table(
    "rate_limits",
    metadata,
    Column("ip", String(64), primary_key=True),
    Column("window_start", Integer, primary_key=True),
    Column("count", Integer, nullable=False),
)

# 按 IP + 自然日的免费额度使用计数
usage = Table(
    "usage",
    metadata,
    Column("ip", String(64), primary_key=True),
    Column("date", String(10), primary_key=True),  # YYYY-MM-DD（按配置时区）
    Column("count", Integer, nullable=False),
)

# 激活码：一码一用，首次兑换后绑定到 IP
activation_codes = Table(
    "activation_codes",
    metadata,
    Column("code", String(32), primary_key=True),  # 规范化后的 XXXX-XXXX-XXXX
    Column("plan", String(16), nullable=False),  # monthly / lifetime
    Column("status", String(16), nullable=False),  # unused / used / revoked
    Column("expires_at", DateTime, nullable=True),  # 激活码本身的有效期（UTC，NULL=永不过期）
    Column("created_at", DateTime, nullable=False),
    Column("used_at", DateTime, nullable=True),
    Column("used_by_ip", String(64), nullable=True),
)

# 按 IP 保存的 Pro 激活状态（服务端为准，比 localStorage 可靠）
activated_ips = Table(
    "activated_ips",
    metadata,
    Column("ip", String(64), primary_key=True),
    Column("code", String(32), nullable=False),  # 使用的激活码
    Column("plan", String(16), nullable=False),  # monthly / lifetime
    Column("activated_at", DateTime, nullable=False),
    Column("expires_at", DateTime, nullable=True),  # Pro 到期时间（UTC，NULL=终身）
)

# Pro 开发者 API Key：绑定到激活的 IP，一 IP 一个 Key；只保存哈希，不保存明文
api_keys = Table(
    "api_keys",
    metadata,
    Column("ip", String(64), primary_key=True),
    Column("key_hash", String(64), nullable=False, unique=True),  # SHA-256(明文 Key)
    Column("prefix", String(16), nullable=False),  # 展示用前缀，如 ik_ab12…
    Column("created_at", DateTime, nullable=False),
    Column("last_used_at", DateTime, nullable=True),
)

# 按 IP 的累计压缩统计（只存字节数与张数，不保存任何图片内容）
compression_stats = Table(
    "compression_stats",
    metadata,
    Column("ip", String(64), primary_key=True),
    Column("files", Integer, nullable=False, default=0),  # 累计成功处理张数
    Column("original_bytes", Integer, nullable=False, default=0),  # 累计原始字节
    Column("output_bytes", Integer, nullable=False, default=0),  # 累计输出字节
    Column("updated_at", DateTime, nullable=True),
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
        dialect_insert(rate_limits)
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
