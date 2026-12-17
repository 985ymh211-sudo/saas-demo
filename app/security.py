"""安全层：密码哈希 + JWT 签发/校验。

铁律：认证（你是谁）与授权（你能干什么）分离——本模块只负责「认证」。
授权（权限点判定）在 deps.py。
"""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

import jwt

from .config import settings

# ---------- 密码哈希 ----------
# 演示用 stdlib 的 pbkdf2_hmac（零额外依赖）；生产环境建议换 bcrypt / argon2id。
_PBKDF2_ITERATIONS = 100_000


def hash_password(password: str) -> str:
    """加盐哈希，格式：<salt>$<hex digest>。"""
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), _PBKDF2_ITERATIONS)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """校验密码；用 compare_digest 防止时序攻击。"""
    try:
        salt, hex_dk = stored.split("$")
    except ValueError:
        return False
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), _PBKDF2_ITERATIONS)
    return secrets.compare_digest(dk.hex(), hex_dk)


# ---------- JWT ----------
def create_access_token(user_id: int) -> str:
    """签发短时效 Access Token（默认 30 分钟）。sub 里只放 user_id，不放敏感信息。"""
    expire = datetime.now(timezone.utc) + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    payload = {"sub": str(user_id), "exp": expire}
    return jwt.encode(payload, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


def decode_access_token(token: str) -> int | None:
    """校验并解析 token，返回 user_id；无效/过期返回 None。"""
    try:
        payload = jwt.decode(token, settings.JWT_SECRET, algorithms=[settings.JWT_ALGORITHM])
        return int(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None
