"""Pro 开发者 API Key。

- 仅 Pro 激活的 IP 可以生成 / 查看 / 轮换自己的 API Key（一 IP 一个）。
- Key 明文只在生成/轮换时返回一次，数据库只保存 SHA-256 哈希与展示用前缀。
- 调用 ``/api/v1/compress`` 时通过 ``Authorization: Bearer <key>`` 或 ``X-API-Key`` 鉴权。
"""
from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import delete, select, update

from .database import api_keys, dialect_insert, engine
from .activation import get_activation, utcnow

_KEY_PREFIX = "ik_"  # image key
_KEY_BYTES = 24  # 192 bit 随机数，base64url 后 32 字符


class ApiKeyError(Exception):
    """API Key 相关错误；``str(exc)`` 可直接展示给用户。"""

    def __init__(self, message: str, *, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class ApiKeyInfo:
    """API Key 的公开信息（不含明文）。"""

    ip: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None = None

    @property
    def masked(self) -> str:
        return f"{self.prefix}…"

    @property
    def created_at_iso(self) -> str:
        return _iso(self.created_at) or ""

    @property
    def last_used_at_iso(self) -> str | None:
        return _iso(self.last_used_at)


@dataclass(frozen=True)
class GeneratedKey:
    """生成或轮换后返回的结果，``plaintext`` 只在这一次响应里出现。"""

    plaintext: str
    info: ApiKeyInfo


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def _hash_key(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def _new_plaintext() -> str:
    return _KEY_PREFIX + secrets.token_urlsafe(_KEY_BYTES)


def _to_info(row: Any) -> ApiKeyInfo:
    return ApiKeyInfo(
        ip=row["ip"],
        prefix=row["prefix"],
        created_at=row["created_at"],
        last_used_at=row["last_used_at"],
    )


def get_api_key(ip: str) -> ApiKeyInfo | None:
    """查询某个 IP 当前绑定的 API Key 信息（不存在返回 None）。"""
    with engine.connect() as conn:
        row = (
            conn.execute(select(api_keys).where(api_keys.c.ip == ip))
            .mappings()
            .first()
        )
    return _to_info(row) if row else None


def issue_api_key(ip: str, *, rotate: bool = False) -> GeneratedKey:
    """为 Pro IP 生成 API Key；已有 Key 时默认报错，``rotate=True`` 时轮换覆盖。

    返回的 ``plaintext`` 只在此刻可见，请用户自行保存；之后只能看到前缀。
    """
    activation = get_activation(ip)
    if not activation.active:
        raise ApiKeyError("只有 Pro 用户可以生成 API Key，请先解锁 Pro", status_code=403)

    existing = get_api_key(ip)
    if existing is not None and not rotate:
        raise ApiKeyError(
            "当前 IP 已经生成过 API Key；如需重新生成，请使用「轮换 API Key」",
            status_code=409,
        )

    plaintext = _new_plaintext()
    prefix = plaintext[:12]  # 展示前缀：ik_ + 9 字符，足够区分且不泄露密钥
    now = utcnow()
    with engine.begin() as conn:
        conn.execute(delete(api_keys).where(api_keys.c.ip == ip))
        conn.execute(
            dialect_insert(api_keys).values(
                ip=ip,
                key_hash=_hash_key(plaintext),
                prefix=prefix,
                created_at=now,
                last_used_at=None,
            )
        )
    return GeneratedKey(
        plaintext=plaintext,
        info=ApiKeyInfo(ip=ip, prefix=prefix, created_at=now, last_used_at=None),
    )


def revoke_api_key(ip: str) -> bool:
    """撤销某个 IP 的 API Key，返回是否确实删除了记录。"""
    with engine.begin() as conn:
        result = conn.execute(delete(api_keys).where(api_keys.c.ip == ip))
    return bool(result.rowcount)


def authenticate_key(plaintext: str | None) -> str | None:
    """校验明文 API Key，返回对应 IP；无效返回 None。

    同时会校验该 IP 的 Pro 状态是否仍有效（月付 Pro 到期后 Key 自动失效）。
    """
    if not plaintext or not isinstance(plaintext, str):
        return None
    candidate = plaintext.strip()
    if not candidate.startswith(_KEY_PREFIX) or len(candidate) < 16:
        return None
    key_hash = _hash_key(candidate)
    with engine.connect() as conn:
        row = (
            conn.execute(select(api_keys).where(api_keys.c.key_hash == key_hash))
            .mappings()
            .first()
        )
    if row is None:
        return None
    ip = row["ip"]
    activation = get_activation(ip)
    if not activation.active:
        return None
    # 记录最近使用时间（最多每次请求一次轻量 UPDATE）
    try:
        with engine.begin() as conn:
            conn.execute(
                update(api_keys)
                .where(api_keys.c.ip == ip)
                .values(last_used_at=utcnow())
            )
    except Exception:  # noqa: BLE001 - 记录时间失败不影响鉴权
        pass
    return ip


def describe_api_key(ip: str) -> dict[str, Any]:
    """给 /usage 或 /api/keys 响应用的 API Key 描述（不含明文）。"""
    info = get_api_key(ip)
    if info is None:
        return {"exists": False, "prefix": None, "masked": None, "created_at": None, "last_used_at": None}
    return {
        "exists": True,
        "prefix": info.prefix,
        "masked": info.masked,
        "created_at": info.created_at_iso,
        "last_used_at": info.last_used_at_iso,
    }
