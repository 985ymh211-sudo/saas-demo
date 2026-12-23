"""免费额度、激活码与 Pro 激活状态。

- 激活码：一码一用，首次兑换后绑定到 IP；支持月付（兑换后 N 天）与终身两种方案。
- 激活状态：按 IP 存在服务端（``activated_ips``），比纯 localStorage 可靠。
- 每日额度：按 IP + 本地自然日（默认 UTC+8）计数，使用条件 UPSERT 原子预留名额，
  处理失败时退还，避免无效文件白白消耗额度。
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import SQLAlchemyError

from .config import settings
from .database import (
    activated_ips,
    activation_codes,
    api_keys,
    compression_stats,
    dialect_insert,
    engine,
    usage,
)

# 激活码字符集：去掉容易混淆的 0/O/1/I；12 位约 60 bit 熵，足够防猜测
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_CODE_LENGTH = 12
_CODE_GROUP = 4
_CODE_EXAMPLE = "XXXX-XXXX-XXXX"

PLAN_MONTHLY = "monthly"
PLAN_LIFETIME = "lifetime"
PLANS = {PLAN_MONTHLY: "月付 Pro", PLAN_LIFETIME: "终身 Pro"}

CODE_UNUSED = "unused"
CODE_USED = "used"
CODE_REVOKED = "revoked"


class ActivationError(Exception):
    """激活码相关错误；``str(exc)`` 可直接展示给用户。"""

    def __init__(self, message: str, *, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


@dataclass(frozen=True)
class ActivationStatus:
    """某个 IP 当前的 Pro 激活状态。"""

    active: bool
    plan: str | None = None
    code: str | None = None
    activated_at: datetime | None = None
    expires_at: datetime | None = None

    @property
    def plan_label(self) -> str | None:
        if not self.active or not self.plan:
            return None
        return PLANS.get(self.plan)


@dataclass(frozen=True)
class CodeInfo:
    """激活码在数据库里的信息（用于校验/测试）。"""

    code: str
    plan: str
    status: str
    expires_at: datetime | None
    created_at: datetime | None = None
    used_at: datetime | None = None
    used_by_ip: str | None = None


# ---------- 时间与展示 ----------
def utcnow() -> datetime:
    """当前 UTC 时间（naive，便于 SQLite / PostgreSQL 统一存储与比较）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")


def quota_day(now: datetime | None = None) -> tuple[str, int]:
    """返回 ``(本地自然日 YYYY-MM-DD, 距下次重置的秒数)``。

    使用固定 UTC 偏移（``QUOTA_UTC_OFFSET_HOURS``，默认 +8），不依赖系统 tzdata。
    """
    if now is None:
        now = utcnow()
    elif now.tzinfo is not None:
        now = now.astimezone(timezone.utc).replace(tzinfo=None)
    local = now + timedelta(hours=settings.QUOTA_UTC_OFFSET_HOURS)
    day = local.date().isoformat()
    next_midnight = datetime.combine(local.date() + timedelta(days=1), datetime.min.time())
    resets_in = int((next_midnight - local).total_seconds())
    return day, max(1, resets_in)


def format_pixels(limit: int) -> str:
    """把像素上限格式化成「5000 万像素 / 1 亿像素」。"""
    if limit >= 100_000_000:
        return f"{limit / 100_000_000:g} 亿像素"
    if limit >= 10_000:
        return f"{limit / 10_000:g} 万像素"
    return f"{limit} 像素"


# ---------- 激活码 ----------
def normalize_code(raw: str | None) -> str | None:
    """把用户输入规范化为 ``XXXX-XXXX-XXXX``；格式不合法返回 None。

    忽略大小写、空格与连字符，因此输入 ``abcd1234efgh`` 或带横线的小写都能识别。
    """
    if not raw or not isinstance(raw, str):
        return None
    cleaned = "".join(ch for ch in raw.upper() if not ch.isspace() and ch != "-")
    if len(cleaned) != _CODE_LENGTH:
        return None
    if any(ch not in _CODE_ALPHABET for ch in cleaned):
        return None
    return "-".join(
        cleaned[i : i + _CODE_GROUP] for i in range(0, _CODE_LENGTH, _CODE_GROUP)
    )


def _new_code() -> str:
    chars = [secrets.choice(_CODE_ALPHABET) for _ in range(_CODE_LENGTH)]
    return "-".join(
        "".join(chars[i : i + _CODE_GROUP]) for i in range(0, _CODE_LENGTH, _CODE_GROUP)
    )


def generate_codes(
    count: int = 1,
    *,
    plan: str = PLAN_LIFETIME,
    expires_at: datetime | None = None,
) -> list[str]:
    """生成并入库 ``count`` 个一次性激活码，返回规范化后的码列表。

    plan: ``monthly``（兑换后解锁 ``PRO_MONTHLY_DAYS`` 天）或 ``lifetime``（永久）。
    expires_at: 激活码本身的有效期（UTC，naive 或 aware 均可）；None 表示永不过期。
    """
    if plan not in PLANS:
        raise ValueError(f"未知方案：{plan}（可选 {' / '.join(PLANS)}）")
    if not 1 <= count <= 1000:
        raise ValueError("一次生成数量必须在 1-1000 之间")
    if expires_at is not None and expires_at.tzinfo is not None:
        expires_at = expires_at.astimezone(timezone.utc).replace(tzinfo=None)

    created_at = utcnow()
    codes: list[str] = []
    with engine.begin() as conn:
        while len(codes) < count:
            code = _new_code()
            stmt = (
                dialect_insert(activation_codes)
                .values(
                    code=code,
                    plan=plan,
                    status=CODE_UNUSED,
                    expires_at=expires_at,
                    created_at=created_at,
                    used_at=None,
                    used_by_ip=None,
                )
                .on_conflict_do_nothing(index_elements=[activation_codes.c.code])
                .returning(activation_codes.c.code)
            )
            inserted = conn.execute(stmt).scalar_one_or_none()
            if inserted is not None:
                codes.append(code)
    return codes


def _to_code_info(row: Any) -> CodeInfo:
    return CodeInfo(
        code=row["code"],
        plan=row["plan"],
        status=row["status"],
        expires_at=row["expires_at"],
        created_at=row["created_at"],
        used_at=row["used_at"],
        used_by_ip=row["used_by_ip"],
    )


def verify_code(raw_code: str) -> CodeInfo | None:
    """校验激活码格式并在数据库中查找；找不到返回 None（不会消费激活码）。"""
    canonical = normalize_code(raw_code)
    if canonical is None:
        return None
    with engine.connect() as conn:
        row = (
            conn.execute(
                select(activation_codes).where(activation_codes.c.code == canonical)
            )
            .mappings()
            .first()
        )
    return _to_code_info(row) if row else None


def _row_to_activation(row: Any, now: datetime) -> ActivationStatus:
    if row is None:
        return ActivationStatus(active=False)
    expires_at = row["expires_at"]
    if expires_at is not None and expires_at <= now:
        return ActivationStatus(active=False)
    return ActivationStatus(
        active=True,
        plan=row["plan"],
        code=row["code"],
        activated_at=row["activated_at"],
        expires_at=expires_at,
    )


def get_activation(ip: str, now: datetime | None = None) -> ActivationStatus:
    """查询某个 IP 当前是否处于 Pro 有效期内。"""
    now = now or utcnow()
    with engine.connect() as conn:
        row = (
            conn.execute(select(activated_ips).where(activated_ips.c.ip == ip))
            .mappings()
            .first()
        )
    return _row_to_activation(row, now)


def redeem_code(raw_code: str, ip: str) -> tuple[ActivationStatus, bool]:
    """用激活码为当前 IP 解锁 Pro。

    返回 ``(激活状态, 此前是否已经激活)``；失败时抛出 ``ActivationError``。
    已激活的 IP 再次提交有效格式的激活码会幂等返回成功，不会消耗新码。
    """
    canonical = normalize_code(raw_code)
    if canonical is None:
        raise ActivationError(f"激活码格式不正确，应为 {_CODE_EXAMPLE}")

    now = utcnow()
    existing = get_activation(ip, now)
    if existing.active:
        return existing, True

    try:
        with engine.begin() as conn:
            # 条件 UPDATE 一步完成「检查未使用/未过期 + 占用」，并发下只有一个请求能成功
            claimed = conn.execute(
                update(activation_codes)
                .where(
                    activation_codes.c.code == canonical,
                    activation_codes.c.status == CODE_UNUSED,
                    or_(
                        activation_codes.c.expires_at.is_(None),
                        activation_codes.c.expires_at > now,
                    ),
                )
                .values(status=CODE_USED, used_at=now, used_by_ip=ip)
            ).rowcount == 1

            if not claimed:
                row = (
                    conn.execute(
                        select(activation_codes).where(activation_codes.c.code == canonical)
                    )
                    .mappings()
                    .first()
                )
                if row is None:
                    raise ActivationError("激活码无效，请检查是否输入正确")
                if row["status"] == CODE_REVOKED:
                    raise ActivationError("该激活码已失效，请联系站长")
                if row["status"] == CODE_USED:
                    if row["used_by_ip"] == ip:
                        # 同一 IP 并发兑换：另一个请求已成功，直接返回当前激活状态
                        current = (
                            conn.execute(
                                select(activated_ips).where(activated_ips.c.ip == ip)
                            )
                            .mappings()
                            .first()
                        )
                        if current is not None:
                            return _row_to_activation(current, now), True
                    raise ActivationError("该激活码已被使用", status_code=409)
                if row["expires_at"] is not None and row["expires_at"] <= now:
                    raise ActivationError("该激活码已过期，请联系站长")
                raise ActivationError("激活码暂时无法使用，请稍后重试")

            plan = conn.execute(
                select(activation_codes.c.plan).where(activation_codes.c.code == canonical)
            ).scalar_one()
            pro_expires = (
                now + timedelta(days=settings.PRO_MONTHLY_DAYS)
                if plan == PLAN_MONTHLY
                else None
            )
            conn.execute(
                dialect_insert(activated_ips)
                .values(
                    ip=ip,
                    code=canonical,
                    plan=plan,
                    activated_at=now,
                    expires_at=pro_expires,
                )
                .on_conflict_do_update(
                    index_elements=[activated_ips.c.ip],
                    set_={
                        "code": canonical,
                        "plan": plan,
                        "activated_at": now,
                        "expires_at": pro_expires,
                    },
                )
            )
            return (
                ActivationStatus(
                    active=True,
                    plan=plan,
                    code=canonical,
                    activated_at=now,
                    expires_at=pro_expires,
                ),
                False,
            )
    except SQLAlchemyError:
        raise ActivationError("激活服务暂时不可用，请稍后重试", status_code=503) from None


# ---------- 每日免费额度 ----------
def get_used(ip: str, day: str) -> int:
    """查询 ip 在 day 当天已使用的免费额度。"""
    with engine.connect() as conn:
        used = conn.execute(
            select(usage.c.count).where(usage.c.ip == ip, usage.c.date == day)
        ).scalar_one_or_none()
    return int(used or 0)


def reserve_quota(ip: str, day: str, limit: int) -> tuple[bool, int]:
    """尝试为 ip 在 day 预留 1 个免费名额，返回 ``(是否成功, 已用数量)``。

    并发安全：用带 ``WHERE count < limit`` 的条件 UPSERT 原子加一，
    超额时不会写入也不会返回行。``limit <= 0`` 表示没有免费额度。
    """
    if limit <= 0:
        return False, get_used(ip, day)

    stmt = (
        dialect_insert(usage)
        .values(ip=ip, date=day, count=1)
        .on_conflict_do_update(
            index_elements=[usage.c.ip, usage.c.date],
            set_={"count": usage.c.count + 1},
            where=usage.c.count < limit,
        )
        .returning(usage.c.count)
    )
    with engine.begin() as conn:
        row = conn.execute(stmt).first()
        # 顺手清理过期日期的记录，表里只保留当天数据
        conn.execute(delete(usage).where(usage.c.date < day))
        if row is not None:
            return True, int(row[0])
        used = conn.execute(
            select(usage.c.count).where(usage.c.ip == ip, usage.c.date == day)
        ).scalar_one_or_none()
    return False, int(used or 0)


def refund_quota(ip: str, day: str) -> None:
    """处理失败时退还 1 个免费名额（不会减到负数；归零后删除该行）。"""
    with engine.begin() as conn:
        conn.execute(
            update(usage)
            .where(usage.c.ip == ip, usage.c.date == day, usage.c.count > 0)
            .values(count=usage.c.count - 1)
        )
        conn.execute(
            delete(usage).where(
                usage.c.ip == ip,
                usage.c.date == day,
                usage.c.count == 0,
            )
        )


def quota_headers(limit: int, used: int, resets_in: int) -> dict[str, str]:
    """免费用户的额度响应头；前端据此实时更新「今日免费剩余」。"""
    return {
        "X-Quota-Limit": str(limit),
        "X-Quota-Used": str(used),
        "X-Quota-Remaining": str(max(0, limit - used)),
        "X-Quota-Reset": str(max(1, resets_in)),
    }


# ---------- 累计压缩统计（只存字节数与张数，不存图片）----------
def record_compression(ip: str, original_bytes: int, output_bytes: int) -> None:
    """为 ip 累加一次成功处理的统计（原子 UPSERT，并发安全）。"""
    if original_bytes < 0 or output_bytes < 0:
        return
    now = utcnow()
    stmt = (
        dialect_insert(compression_stats)
        .values(
            ip=ip,
            files=1,
            original_bytes=original_bytes,
            output_bytes=output_bytes,
            updated_at=now,
        )
        .on_conflict_do_update(
            index_elements=[compression_stats.c.ip],
            set_={
                "files": compression_stats.c.files + 1,
                "original_bytes": compression_stats.c.original_bytes + original_bytes,
                "output_bytes": compression_stats.c.output_bytes + output_bytes,
                "updated_at": now,
            },
        )
    )
    with engine.begin() as conn:
        conn.execute(stmt)


def get_compression_stats(ip: str) -> dict[str, Any]:
    """返回 ip 的累计统计；没有记录时全为 0。"""
    with engine.connect() as conn:
        row = (
            conn.execute(
                select(compression_stats).where(compression_stats.c.ip == ip)
            )
            .mappings()
            .first()
        )
    files = int(row["files"]) if row else 0
    original = int(row["original_bytes"]) if row else 0
    output = int(row["output_bytes"]) if row else 0
    saved = original - output
    return {
        "files": files,
        "original_bytes": original,
        "output_bytes": output,
        "saved_bytes": saved,
        "saved_percent": round((saved / original) * 100, 1) if original > 0 else 0,
        "updated_at": _iso(row["updated_at"]) if row else None,
    }


# ---------- 方案信息（/usage 响应）----------
def build_upgrade_info() -> dict[str, Any]:
    """升级弹窗需要的全部展示信息，集中由后端配置生成，前端不写死价格/链接。"""
    free_limit = settings.FREE_DAILY_LIMIT
    benefits = []
    if free_limit > 0:
        benefits.append(f"无限张数：不再受每日 {free_limit} 张免费额度限制")
    else:
        benefits.append("无限张数：不再受免费额度限制")
    benefits.extend(
        [
            f"大图处理：单张像素上限提升至 {format_pixels(settings.PRO_MAX_PIXELS)}",
            f"批量处理：一次最多处理 {settings.PRO_BATCH_LIMIT} 张（免费版 {settings.FREE_BATCH_LIMIT} 张）",
            "电商主图工具：批量垫白底、添加文字水印（位置 / 透明度 / 颜色可选）",
            "开发者 API：可生成 API Key 调用 /api/v1/compress，接入自己的程序或工作流",
            "原有能力全部保留：透明通道、EXIF 方向修正、ICC 色彩、隐私剥离",
        ]
    )
    return {
        "paypal_link": settings.PRO_PAYPAL_LINK,
        "paypal_lifetime_link": settings.PRO_PAYPAL_LIFETIME_LINK,
        "monthly_price": settings.PRO_MONTHLY_PRICE,
        "lifetime_price": settings.PRO_LIFETIME_PRICE,
        "monthly_days": settings.PRO_MONTHLY_DAYS,
        "contact": settings.PRO_CONTACT,
        "benefits": benefits,
    }


def build_usage_payload(ip: str, *, now: datetime | None = None) -> dict[str, Any]:
    """组装 ``GET /usage`` / ``POST /activate`` 返回的当前 IP 额度与方案信息。"""
    now = now or utcnow()
    activation = get_activation(ip, now)
    day, resets_in = quota_day(now)
    used = get_used(ip, day)
    limit = settings.FREE_DAILY_LIMIT
    is_pro = activation.active

    # 该 IP 的 API Key 公开信息（不含明文），前端 Pro 弹窗据此显示
    with engine.connect() as conn:
        key_row = (
            conn.execute(select(api_keys.c.prefix).where(api_keys.c.ip == ip)).first()
            if is_pro
            else None
        )
    api_key_prefix = key_row[0] if key_row else None

    return {
        "plan": "pro" if is_pro else "free",
        "is_pro": is_pro,
        "unlimited": is_pro,
        "free_daily_limit": limit,
        "used_today": used,
        "remaining_today": None if is_pro else max(0, limit - used),
        "quota_date": day,
        "resets_in_seconds": resets_in,
        "pro": {
            "active": is_pro,
            "plan": activation.plan if is_pro else None,
            "plan_label": activation.plan_label if is_pro else None,
            "activated_at": _iso(activation.activated_at) if is_pro else None,
            "expires_at": _iso(activation.expires_at) if is_pro else None,
        },
        "limits": {
            "max_upload_mb": settings.MAX_UPLOAD_MB,
            "max_width_limit": settings.MAX_WIDTH_LIMIT,
            "free_max_pixels": settings.MAX_PIXELS,
            "pro_max_pixels": settings.PRO_MAX_PIXELS,
            "free_batch_files": settings.FREE_BATCH_LIMIT,
            "pro_batch_files": settings.PRO_BATCH_LIMIT,
            "batch_files": settings.PRO_BATCH_LIMIT if is_pro else settings.FREE_BATCH_LIMIT,
            "max_target_kb": settings.MAX_TARGET_KB,
            "api_rate_limit_per_minute": settings.API_RATE_LIMIT_PER_MINUTE,
            "watermark_text_max": settings.WATERMARK_TEXT_MAX,
            "watermark_opacity_min": settings.WATERMARK_OPACITY_MIN,
            "watermark_size_min": settings.WATERMARK_SIZE_MIN,
            "watermark_size_max": settings.WATERMARK_SIZE_MAX,
        },
        "api": {
            "enabled": settings.API_ENABLED,
            "endpoint": "/api/v1/compress",
            "key_prefix": api_key_prefix,
            "has_key": api_key_prefix is not None,
        },
        "features": {
            "watermark_pro": True,  # 水印 / 白底为 Pro 增值能力
            "stats": settings.STATS_ENABLED,
        },
        "stats": get_compression_stats(ip) if settings.STATS_ENABLED else None,
        "upgrade": build_upgrade_info(),
    }
