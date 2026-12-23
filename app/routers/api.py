"""Pro 开发者 API。

- ``GET  /api/keys``          查看当前 Pro IP 的 API Key 信息（不含明文）
- ``POST /api/keys``          生成 / 轮换当前 Pro IP 的 API Key（明文只返回一次）
- ``DELETE /api/keys``        撤销当前 IP 的 API Key
- ``POST /api/v1/compress``   开发者压缩接口：支持 JSON（base64）或 multipart 上传

鉴权：``Authorization: Bearer <key>`` 或 ``X-API-Key: <key>``。
Pro 激活状态到期后，对应 Key 自动失效。
"""
from __future__ import annotations

import base64
import binascii
import logging
import threading
import time
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from pydantic import BaseModel, Field, ValidationError

from ..apikeys import (
    ApiKeyError,
    authenticate_key,
    describe_api_key,
    issue_api_key,
    revoke_api_key,
)
from ..config import settings
from ..database import hit_rate_limit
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
    process_image,
)
from ..ratelimit import client_ip

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Pro 开发者 API"])

# 与 /images/process 共享同一套并发控制思路（独立实例即可，避免循环导入）
_api_slots = threading.BoundedSemaphore(settings.MAX_CONCURRENCY)
_API_JOB_TIMEOUT_SECONDS = 20
_FORMAT_CHOICES = "AUTO / " + " / ".join(sorted(SUPPORTED_FORMATS))


# ---------- 请求模型 ----------
class CompressRequest(BaseModel):
    image: str = Field(
        ...,
        description="图片内容的 Base64（可带 data:image/...;base64, 前缀）",
        min_length=8,
    )
    target_format: str = Field("AUTO", description="AUTO / JPEG / PNG / WEBP / AVIF")
    quality: int = Field(80, ge=1, le=100, description="固定质量 1-100")
    quality_mode: str = Field("fixed", description="fixed=固定质量；auto=自动质量 / 目标大小")
    target_kb: int | None = Field(None, ge=1, description="目标体积（KB），传入后自动启用智能压缩")
    max_width: int | None = Field(
        None, ge=16, le=settings.MAX_WIDTH_LIMIT, description="等比缩小到该宽度（不放大）"
    )
    white_background: bool = Field(False, description="垫白底（电商主图；透明图合成白底）")
    watermark_text: str = Field("", description="文字水印内容（留空不添加）")
    watermark_position: str = Field(
        "bottom-right", description="水印位置 top-left / top-right / bottom-left / bottom-right / center"
    )
    watermark_opacity: int = Field(50, ge=1, le=100, description="水印不透明度 1-100")
    watermark_size: int = Field(6, ge=1, le=100, description="水印字号占图片短边百分比")
    watermark_color: str = Field("white", description="水印颜色 white / black")
    response_format: str = Field(
        "json", description="json=返回 base64 与元数据；binary=直接返回图片二进制"
    )


class ApiKeyRequest(BaseModel):
    rotate: bool = Field(False, description="是否轮换已有 Key（旧 Key 立即失效）")


# ---------- 鉴权 ----------
def _extract_key(authorization: str | None, x_api_key: str | None) -> str | None:
    if authorization:
        parts = authorization.split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer":
            return parts[1].strip()
    if x_api_key:
        return x_api_key.strip()
    return None


def _require_api_key(
    request: Request,
    authorization: str | None = Header(default=None, description="Bearer <API Key>"),
    x_api_key: str | None = Header(default=None, alias="X-API-Key", description="API Key"),
) -> str:
    """校验 API Key，返回对应的 Pro IP；失败时抛出 401/403。"""
    if not settings.API_ENABLED:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="开发者 API 已关闭")

    key = _extract_key(authorization, x_api_key)
    if not key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="缺少 API Key：请在 Authorization: Bearer <key> 或 X-API-Key 请求头中提供",
            headers={"WWW-Authenticate": "Bearer"},
        )
    ip = authenticate_key(key)
    if ip is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="API Key 无效或对应的 Pro 已到期",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # 独立 API 限流（按 Key 对应 IP 计数，与网页端 / 激活接口分开）
    limit = settings.API_RATE_LIMIT_PER_MINUTE
    if limit > 0:
        now = int(time.time())
        window_start = now - (now % 60)
        exceeded, _ = hit_rate_limit(f"api:{ip}"[:64], window_start, limit)
        if exceeded:
            retry_after = 60 - (now % 60)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"API 调用过于频繁（每分钟最多 {limit} 次），请 {retry_after} 秒后再试",
                headers={"Retry-After": str(retry_after)},
            )
    return ip


def _run_api_processing(
    data: bytes,
    fmt: str,
    quality: int,
    max_width: int | None,
    quality_mode: str,
    target_kb: int | None,
    watermark: WatermarkOptions | None = None,
    white_background: bool = False,
) -> ProcessResult:
    if not _api_slots.acquire(timeout=_API_JOB_TIMEOUT_SECONDS):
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
            max_pixels=settings.PRO_MAX_PIXELS,
            quality_mode=quality_mode,
            target_kb=target_kb,
            watermark=watermark,
            white_background=white_background,
        )
    finally:
        _api_slots.release()


def _build_watermark(
    text: str,
    position: str,
    opacity: int,
    size: int,
    color: str,
) -> WatermarkOptions | None:
    """校验并构造水印参数；text 为空返回 None。参数不合法时抛 400。"""
    wm_text = (text or "").strip()
    if not wm_text:
        return None
    if len(wm_text) > settings.WATERMARK_TEXT_MAX:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"水印文字不能超过 {settings.WATERMARK_TEXT_MAX} 个字符",
        )
    pos = (position or "bottom-right").strip().lower()
    if pos not in WATERMARK_POSITIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="水印位置只能是 top-left / top-right / bottom-left / bottom-right / center",
        )
    color_key = (color or "white").strip().lower()
    if color_key not in WATERMARK_COLORS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="水印颜色只能是 white 或 black",
        )
    opacity_min = max(1, min(100, settings.WATERMARK_OPACITY_MIN))
    if not opacity_min <= opacity <= 100:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"水印透明度必须在 {opacity_min}-100 之间",
        )
    size_min = max(1, min(50, settings.WATERMARK_SIZE_MIN))
    size_max = max(size_min, min(80, settings.WATERMARK_SIZE_MAX))
    if not size_min <= size <= size_max:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"水印字号必须在 {size_min}-{size_max} 之间（占图片短边百分比）",
        )
    return WatermarkOptions(
        text=wm_text, position=pos, opacity=opacity, size=size, color=color_key
    )


def _decode_base64_image(raw: str) -> bytes:
    text = raw.strip()
    if text.startswith("data:"):
        head, _, payload = text.partition(",")
        if not payload:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="图片 Base64 内容为空")
        text = payload
    try:
        return base64.b64decode(text, validate=False)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="图片 Base64 解码失败") from None


def _validate_common(
    target_format: str, quality_mode: str, target_kb: int | None, max_width: int | None
) -> tuple[str, str]:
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
        if target_kb > settings.MAX_TARGET_KB:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"目标大小不能超过 {settings.MAX_TARGET_KB} KB",
            )
        mode = "auto"
    if max_width is not None and not 16 <= max_width <= settings.MAX_WIDTH_LIMIT:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"最大宽度必须在 16-{settings.MAX_WIDTH_LIMIT} 之间",
        )
    return fmt, mode


def _error_to_http(exc: ImageProcessError) -> HTTPException:
    if isinstance(exc, ImageTooLargeError):
        return HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(exc))
    if isinstance(exc, UnsupportedImageError):
        return HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=str(exc))
    if isinstance(exc, (InvalidImageError, UnsupportedTargetFormatError)):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


# ---------- API Key 管理（需 Pro 激活，按 IP）----------
@router.get("/api/keys", summary="查看当前 IP 的 API Key 状态（Pro）")
def get_api_key_status(request: Request):
    ip = client_ip(request)
    from ..activation import get_activation

    activation = get_activation(ip)
    if not activation.active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="只有 Pro 用户可以查看 API Key")
    return {
        "is_pro": True,
        "enabled": settings.API_ENABLED,
        "api_key": describe_api_key(ip),
        "endpoint": "/api/v1/compress",
        "rate_limit_per_minute": settings.API_RATE_LIMIT_PER_MINUTE,
        "max_pixels": settings.PRO_MAX_PIXELS,
    }


@router.post(
    "/api/keys",
    summary="生成 / 轮换当前 IP 的 API Key（Pro）",
    description="返回的明文 Key 只显示这一次，请立即保存；再次调用时默认会拒绝，传 rotate=true 可轮换。",
)
def create_api_key(request: Request, payload: ApiKeyRequest | None = None):
    ip = client_ip(request)
    rotate = bool(payload.rotate) if payload is not None else False
    try:
        generated = issue_api_key(ip, rotate=rotate)
    except ApiKeyError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from None
    return {
        "ok": True,
        "api_key": generated.plaintext,
        "prefix": generated.info.prefix,
        "masked": generated.info.masked,
        "created_at": generated.info.created_at_iso,
        "endpoint": "/api/v1/compress",
        "warning": "请立即保存 API Key，之后只能看到前缀与最近使用时间",
    }


@router.delete("/api/keys", summary="撤销当前 IP 的 API Key（Pro）")
def delete_api_key(request: Request):
    ip = client_ip(request)
    from ..activation import get_activation

    if not get_activation(ip).active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="只有 Pro 用户可以撤销 API Key")
    removed = revoke_api_key(ip)
    return {"ok": True, "revoked": removed}


# ---------- 开发者压缩接口 ----------
@router.post(
    "/api/v1/compress",
    summary="开发者压缩接口（Pro API Key）",
    description=(
        "两种提交方式：\n"
        "1) `application/json`：`{\"image\": \"<base64>\", \"target_format\": \"WEBP\", \"quality_mode\": \"auto\", \"target_kb\": 120}`\n"
        "2) `multipart/form-data`：`file` 字段上传图片，其余选项同网页端表单。\n\n"
        "Pro 增值能力：`white_background=true` 垫白底；`watermark_text` / `watermark_position` / "
        "`watermark_opacity` / `watermark_size` / `watermark_color` 添加文字水印。\n\n"
        "默认返回 JSON（含 base64 图片、实际格式、质量与体积）；传 `response_format=binary` 可直接拿到图片二进制。\n\n"
        "鉴权：`Authorization: Bearer <API Key>` 或 `X-API-Key: <API Key>`。"
    ),
    responses={
        200: {"description": "处理成功（JSON 或图片二进制）"},
        400: {"description": "参数错误、Base64 或图片损坏"},
        401: {"description": "缺少 / 无效 API Key"},
        413: {"description": "文件过大"},
        415: {"description": "不支持的图片格式"},
        429: {"description": "调用过于频繁"},
        503: {"description": "服务繁忙或 API 已关闭"},
    },
)
async def api_compress(request: Request, ip: str = Depends(_require_api_key)):
    from ..routers.images import _read_limited, _safe_stem  # 复用分块读取与文件名清洗

    content_type = (request.headers.get("content-type") or "").lower()
    download_name: str | None = None
    response_format = "json"
    white_background = False
    watermark: WatermarkOptions | None = None

    try:
        if content_type.startswith("application/json"):
            try:
                body = await request.json()
                payload = CompressRequest.model_validate(body)
            except (ValidationError, ValueError):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="JSON 请求格式不正确，需包含 image（Base64）等字段",
                ) from None
            data = _decode_base64_image(payload.image)
            fmt, mode = _validate_common(
                payload.target_format, payload.quality_mode, payload.target_kb, payload.max_width
            )
            quality = payload.quality
            max_width = payload.max_width
            target_kb = payload.target_kb
            white_background = payload.white_background
            watermark = _build_watermark(
                payload.watermark_text,
                payload.watermark_position,
                payload.watermark_opacity,
                payload.watermark_size,
                payload.watermark_color,
            )
            response_format = payload.response_format.strip().lower() or "json"
        else:
            # multipart：交给表单解析，模型校验由下方手工完成
            form = await request.form()
            upload = form.get("file")
            if upload is None or not hasattr(upload, "read"):
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="缺少 file 字段")
            data = await _read_limited(upload, settings.MAX_UPLOAD_BYTES)
            target_format = str(form.get("target_format") or "AUTO")
            quality_mode = str(form.get("quality_mode") or "fixed")
            try:
                quality = int(form.get("quality") or 80)
                raw_width = form.get("max_width")
                max_width = int(raw_width) if raw_width not in (None, "") else None
                raw_target = form.get("target_kb")
                target_kb = int(raw_target) if raw_target not in (None, "") else None
            except (TypeError, ValueError):
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="数值参数格式不正确") from None
            if not 1 <= quality <= 100:
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="quality 必须在 1-100 之间")
            fmt, mode = _validate_common(target_format, quality_mode, target_kb, max_width)
            wb_raw = str(form.get("white_background") or "").strip().lower()
            white_background = wb_raw in ("1", "true", "yes", "on")
            try:
                wm_opacity = int(form.get("watermark_opacity") or 50)
                wm_size = int(form.get("watermark_size") or 6)
            except (TypeError, ValueError):
                raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="水印数值参数格式不正确") from None
            watermark = _build_watermark(
                str(form.get("watermark_text") or ""),
                str(form.get("watermark_position") or "bottom-right"),
                wm_opacity,
                wm_size,
                str(form.get("watermark_color") or "white"),
            )
            response_format = str(form.get("response_format") or "json").strip().lower() or "json"
            filename = getattr(upload, "filename", None)
            if filename:
                download_name = _safe_stem(filename)

        if not data:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="文件内容为空")
        if len(data) > settings.MAX_UPLOAD_BYTES:
            limit_mb = settings.MAX_UPLOAD_MB
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"文件过大，单个文件不能超过 {limit_mb} MB",
            )

        try:
            result = await run_in_threadpool(
                _run_api_processing,
                data,
                fmt,
                quality,
                max_width,
                mode,
                target_kb,
                watermark,
                white_background,
            )
        except ImageProcessError as exc:
            raise _error_to_http(exc) from None
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001 - 表单解析等底层异常，避免泄露内部信息
        logger.exception("API 请求解析失败")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="请求格式不正确") from None

    out_name = f"{download_name or 'image'}.{result.format.lower()}"
    headers = {
        "Cache-Control": "no-store",
        "X-Output-Format": result.format,
        "X-Output-Width": str(result.width),
        "X-Output-Height": str(result.height),
        "X-Original-Size": str(len(data)),
        "X-Output-Size": str(len(result.data)),
        "X-Quality": str(result.quality),
        "X-Auto-Quality": "1" if result.auto_quality else "0",
        "X-Watermark": "1" if result.watermark else "0",
        "X-White-Background": "1" if result.background else "0",
    }
    if result.target_met is not None:
        headers["X-Target-Met"] = "1" if result.target_met else "0"

    if response_format == "binary":
        headers["Content-Disposition"] = f'attachment; filename="{out_name}"'
        return Response(content=result.data, media_type=MIME[result.format], headers=headers)

    return {
        "ok": True,
        "format": result.format,
        "mime": result.mime,
        "width": result.width,
        "height": result.height,
        "quality": result.quality,
        "auto_quality": result.auto_quality,
        "target_met": result.target_met,
        "note": result.note,
        "watermark": result.watermark,
        "white_background": result.background,
        "original_size": len(data),
        "output_size": len(result.data),
        "data": base64.b64encode(result.data).decode("ascii"),
        "data_url": f"data:{result.mime};base64," + base64.b64encode(result.data).decode("ascii"),
    }