"""图片处理接口：上传 → 压缩/转换/缩放 → 直接返回处理后的图片。

游客即可使用，无需登录。所有处理都在内存中完成，不保存、不记录用户图片。
免费用户按 IP 每天有免费额度；Pro 用户不限张数并使用更高的像素上限。
"""
from __future__ import annotations

import logging
import threading
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from ..activation import (
    get_activation,
    quota_day,
    quota_headers,
    record_compression,
    refund_quota,
    reserve_quota,
)
from ..config import settings
from ..image_processor import (
    MIME,
    SUPPORTED_FORMATS,
    WATERMARK_COLORS,
    WATERMARK_POSITIONS,
    ImageProcessError,
    ImageTooLargeError,
    InvalidImageError,
    ProcessResult,
    UnsupportedImageError,
    UnsupportedTargetFormatError,
    WatermarkOptions,
    format_pixel_limit,
    process_image,
)
from ..ratelimit import client_ip, rate_limit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/images", tags=["图片处理"])

# 限制同一进程内同时进行的图片处理数，避免大图并发打满 CPU / 内存
_job_slots = threading.BoundedSemaphore(settings.MAX_CONCURRENCY)
_JOB_TIMEOUT_SECONDS = 20
_CHUNK_SIZE = 1024 * 1024  # 1MB
_FORMAT_CHOICES = "AUTO / " + " / ".join(sorted(SUPPORTED_FORMATS))


async def _read_limited(file: UploadFile, max_bytes: int) -> bytes:
    """分块读取上传内容，超过上限立即中止（不把超大文件整个读进内存）。"""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            limit_mb = max_bytes // (1024 * 1024)
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"文件过大，单个文件不能超过 {limit_mb} MB",
            )
        chunks.append(chunk)
    return b"".join(chunks)


def _run_processing(
    data: bytes,
    fmt: str,
    quality: int,
    max_width: int | None,
    max_pixels: int,
    quality_mode: str = "fixed",
    target_kb: int | None = None,
    watermark: WatermarkOptions | None = None,
    white_background: bool = False,
) -> ProcessResult:
    """在线程池中执行 CPU 密集的图片处理，并用信号量限制并发数。"""
    if not _job_slots.acquire(timeout=_JOB_TIMEOUT_SECONDS):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="当前处理任务较多，请稍后重试",
        )
    try:
        return process_image(
            data,
            fmt,
            quality,
            max_width,
            max_pixels=max_pixels,
            quality_mode=quality_mode,
            target_kb=target_kb,
            watermark=watermark,
            white_background=white_background,
        )
    finally:
        _job_slots.release()


def _record_compression(ip: str, original_bytes: int, output_bytes: int) -> None:
    """统计累加失败只记日志，不影响图片处理结果。"""
    try:
        record_compression(ip, original_bytes, output_bytes)
    except Exception:  # pragma: no cover - 仅在数据库异常时触发
        logger.exception("记录压缩统计失败：ip=%s", ip)


def _refund_quota(ip: str, day: str) -> None:
    """处理失败时退还额度；极端 DB 故障只记日志，不掩盖原始错误。"""
    try:
        refund_quota(ip, day)
    except Exception:  # pragma: no cover - 仅在数据库异常时触发
        logger.exception("退还免费额度失败：ip=%s day=%s", ip, day)


def _safe_stem(filename: str | None) -> str:
    """从上传文件名里取出安全的文件名主干（去掉路径、控制字符与非法符号）。"""
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0] if "." in name else name
    stem = "".join(ch for ch in stem if ch.isprintable() and ch not in '"\\/:*?<>|')
    return stem.strip()[:80] or "image"


def _content_disposition(filename: str) -> str:
    """生成兼容中文文件名的 Content-Disposition（ASCII 兜底 + RFC 5987）。"""
    ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\' else "_" for ch in filename)
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


@router.post(
    "/process",
    summary="压缩 / 转换 / 缩放单张图片",
    description=(
        "上传一张图片，返回处理后的图片二进制。支持 JPG / PNG / WebP / AVIF / ICO / GIF / BMP / TIFF 输入，"
        "可输出 JPEG / PNG / WEBP / AVIF，或传 AUTO 保持原格式。\n\n"
        "智能压缩：传 `quality_mode=auto` 自动选择画质，或传 `target_kb` 指定目标体积（KB），"
        "服务端用二分查找在画质与体积之间取最优；PNG 无法压到目标时会自动改用 WebP。\n\n"
        "Pro 增值（水印 / 白底图）：`white_background=true` 垫白底，`watermark_text` + "
        "`watermark_position` / `watermark_opacity` / `watermark_size` / `watermark_color` 添加文字水印。\n\n"
        "免费用户按 IP 每天有限额度（默认 10 张，成功处理才计数）；Pro 用户不限张数。"
        "响应头 `X-Plan` 与 `X-Quota-*` 会返回当前方案与额度。"
    ),
    dependencies=[Depends(rate_limit)],
    responses={
        200: {"content": {"image/*": {}}, "description": "处理后的图片二进制"},
        400: {"description": "参数错误或图片已损坏"},
        402: {"description": "今日免费额度已用完，需要升级 Pro"},
        403: {"description": "水印 / 白底图为 Pro 专属功能"},
        413: {"description": "文件过大（超过大小或像素上限）"},
        415: {"description": "不是支持的图片格式（含动图）"},
        422: {"description": "表单参数不合法（如目标大小超限）"},
        429: {"description": "请求过于频繁"},
        503: {"description": "服务繁忙"},
    },
)
async def process(
    request: Request,
    file: UploadFile = File(..., description="待处理的图片"),
    target_format: str = Form("AUTO", description="AUTO=保持原格式；或 JPEG / PNG / WEBP / AVIF"),
    quality: int = Form(80, ge=1, le=100, description="压缩质量 1-100，仅对 JPEG / WEBP / AVIF 生效"),
    max_width: int | None = Form(
        None, ge=16, le=settings.MAX_WIDTH_LIMIT, description="可选，等比缩小到该宽度（不放大）"
    ),
    quality_mode: str = Form(
        "fixed", description="fixed=按 quality 固定值；auto=自动质量 / 目标大小智能压缩"
    ),
    target_kb: int | None = Form(
        None,
        ge=1,
        le=settings.MAX_TARGET_KB,
        description="可选目标体积（KB）；传入后自动启用智能压缩",
    ),
    white_background: bool = Form(False, description="Pro：垫白底（透明图合成白底，电商主图）"),
    watermark_text: str = Form("", description="Pro：文字水印内容（留空不添加）"),
    watermark_position: str = Form(
        "bottom-right", description="Pro：水印位置 top-left / top-right / bottom-left / bottom-right / center"
    ),
    watermark_opacity: int = Form(50, ge=1, le=100, description="Pro：水印不透明度 1-100"),
    watermark_size: int = Form(6, ge=1, le=100, description="Pro：水印字号占图片短边百分比"),
    watermark_color: str = Form("white", description="Pro：水印颜色 white / black"),
):
    """处理单张图片：校验参数 → 检查额度 → 限量读取 → 线程池处理 → 返回结果。"""
    fmt = target_format.strip().upper()
    if fmt != "AUTO" and fmt not in SUPPORTED_FORMATS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的目标格式：{target_format}（可选 {_FORMAT_CHOICES}）",
        )
    mode = quality_mode.strip().lower()
    if mode not in ("fixed", "auto"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="质量模式只能是 fixed（固定质量）或 auto（自动质量 / 目标大小）",
        )
    if target_kb is not None:
        # 传了目标体积即视为智能压缩
        mode = "auto"

    ip = client_ip(request)
    is_pro = get_activation(ip).active

    # ---------- 水印 / 白底（Pro 增值能力）----------
    wm_text = (watermark_text or "").strip()
    wants_watermark = bool(wm_text)
    wants_pro_feature = white_background or wants_watermark
    if wants_pro_feature and not is_pro:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="水印与白底图为 Pro 专属功能，升级 Pro 后即可使用",
        )

    watermark: WatermarkOptions | None = None
    if wants_watermark:
        if len(wm_text) > settings.WATERMARK_TEXT_MAX:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"水印文字不能超过 {settings.WATERMARK_TEXT_MAX} 个字符",
            )
        pos = (watermark_position or "bottom-right").strip().lower()
        if pos not in WATERMARK_POSITIONS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="水印位置只能是 top-left / top-right / bottom-left / bottom-right / center",
            )
        color = (watermark_color or "white").strip().lower()
        if color not in WATERMARK_COLORS:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="水印颜色只能是 white（白字黑描边）或 black（黑字白描边）",
            )
        opacity_min = max(1, min(100, settings.WATERMARK_OPACITY_MIN))
        if not opacity_min <= watermark_opacity <= 100:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"水印透明度必须在 {opacity_min}-100 之间",
            )
        size_min = max(1, min(50, settings.WATERMARK_SIZE_MIN))
        size_max = max(size_min, min(80, settings.WATERMARK_SIZE_MAX))
        if not size_min <= watermark_size <= size_max:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"水印字号必须在 {size_min}-{size_max} 之间（占图片短边百分比）",
            )
        watermark = WatermarkOptions(
            text=wm_text,
            position=pos,
            opacity=watermark_opacity,
            size=watermark_size,
            color=color,
        )

    day, resets_in = quota_day()
    limit = settings.FREE_DAILY_LIMIT
    reserved = False
    used = 0

    if not is_pro:
        allowed, used = reserve_quota(ip, day, limit)
        if not allowed:
            detail = (
                f"今日免费额度已用完（{limit} 张/天），升级 Pro 可无限处理"
                if limit > 0
                else "免费额度已关闭，升级 Pro 可无限处理"
            )
            raise HTTPException(
                status_code=status.HTTP_402_PAYMENT_REQUIRED,
                detail=detail,
                headers={
                    "X-Plan": "free",
                    **quota_headers(limit, max(used, limit), resets_in),
                },
            )
        reserved = True

    max_pixels = settings.PRO_MAX_PIXELS if is_pro else settings.MAX_PIXELS
    try:
        data = await _read_limited(file, settings.MAX_UPLOAD_BYTES)
        if not data:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="文件内容为空")

        result = await run_in_threadpool(
            _run_processing,
            data,
            fmt,
            quality,
            max_width,
            max_pixels,
            mode,
            target_kb,
            watermark,
            white_background,
        )
    except ImageTooLargeError as exc:
        if reserved:
            _refund_quota(ip, day)
        detail = str(exc)
        if not is_pro and settings.PRO_MAX_PIXELS > settings.MAX_PIXELS:
            detail += f"；升级 Pro 可处理最高 {format_pixel_limit(settings.PRO_MAX_PIXELS)} 的大图"
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=detail) from None
    except UnsupportedImageError as exc:
        if reserved:
            _refund_quota(ip, day)
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=str(exc)) from None
    except (InvalidImageError, UnsupportedTargetFormatError, ImageProcessError) as exc:
        if reserved:
            _refund_quota(ip, day)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None
    except BaseException:
        # 空文件、文件过大、客户端断开、并发等待超时等：都不应消耗用户额度
        if reserved:
            _refund_quota(ip, day)
        raise

    download_name = f"{_safe_stem(file.filename)}.{result.format.lower()}"
    if settings.STATS_ENABLED:
        _record_compression(ip, len(data), len(result.data))
    headers = {
        "Content-Disposition": _content_disposition(download_name),
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "X-Output-Format": result.format,
        "X-Output-Width": str(result.width),
        "X-Output-Height": str(result.height),
        "X-Original-Size": str(len(data)),
        "X-Output-Size": str(len(result.data)),
        "X-Quality": str(result.quality),
        "X-Auto-Quality": "1" if result.auto_quality else "0",
        "X-Watermark": "1" if result.watermark else "0",
        "X-White-Background": "1" if result.background else "0",
        "X-Plan": "pro" if is_pro else "free",
    }
    if result.target_met is not None:
        headers["X-Target-Met"] = "1" if result.target_met else "0"
    if result.note:
        headers["X-Process-Note"] = quote(result.note)
    if not is_pro:
        headers.update(quota_headers(limit, used, resets_in))
    return Response(content=result.data, media_type=MIME[result.format], headers=headers)
