"""图片处理接口：上传 → 压缩/转换/缩放 → 直接返回处理后的图片。

游客即可使用，无需登录。所有处理都在内存中完成，不保存、不记录用户图片。
"""
from __future__ import annotations

import threading
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from ..config import settings
from ..image_processor import (
    MIME,
    SUPPORTED_FORMATS,
    ImageProcessError,
    ImageTooLargeError,
    InvalidImageError,
    ProcessResult,
    UnsupportedImageError,
    UnsupportedTargetFormatError,
    process_image,
)
from ..ratelimit import rate_limit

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


def _run_processing(data: bytes, fmt: str, quality: int, max_width: int | None) -> ProcessResult:
    """在线程池中执行 CPU 密集的图片处理，并用信号量限制并发数。"""
    if not _job_slots.acquire(timeout=_JOB_TIMEOUT_SECONDS):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="当前处理任务较多，请稍后重试",
        )
    try:
        return process_image(data, fmt, quality, max_width)
    finally:
        _job_slots.release()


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
        "上传一张图片，返回处理后的图片二进制。支持 JPG / PNG / WebP / AVIF / GIF / BMP / TIFF 输入，"
        "可输出 JPEG / PNG / WEBP / AVIF，或传 AUTO 保持原格式。"
    ),
    dependencies=[Depends(rate_limit)],
    responses={
        200: {"content": {"image/*": {}}, "description": "处理后的图片二进制"},
        400: {"description": "参数错误或图片已损坏"},
        413: {"description": "文件过大（超过大小或像素上限）"},
        415: {"description": "不是支持的图片格式（含动图）"},
        429: {"description": "请求过于频繁"},
        503: {"description": "服务繁忙"},
    },
)
async def process(
    file: UploadFile = File(..., description="待处理的图片"),
    target_format: str = Form("AUTO", description="AUTO=保持原格式；或 JPEG / PNG / WEBP / AVIF"),
    quality: int = Form(80, ge=1, le=100, description="压缩质量 1-100，仅对 JPEG / WEBP / AVIF 生效"),
    max_width: int | None = Form(
        None, ge=16, le=settings.MAX_WIDTH_LIMIT, description="可选，等比缩小到该宽度（不放大）"
    ),
):
    """处理单张图片：校验参数 → 限量读取 → 线程池处理 → 返回结果（可直接下载）。"""
    fmt = target_format.strip().upper()
    if fmt != "AUTO" and fmt not in SUPPORTED_FORMATS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"不支持的目标格式：{target_format}（可选 {_FORMAT_CHOICES}）",
        )

    data = await _read_limited(file, settings.MAX_UPLOAD_BYTES)
    if not data:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="文件内容为空")

    try:
        result = await run_in_threadpool(_run_processing, data, fmt, quality, max_width)
    except ImageTooLargeError as exc:
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail=str(exc)) from None
    except UnsupportedImageError as exc:
        raise HTTPException(status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=str(exc)) from None
    except (InvalidImageError, UnsupportedTargetFormatError, ImageProcessError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from None

    download_name = f"{_safe_stem(file.filename)}.{result.format.lower()}"
    headers = {
        "Content-Disposition": _content_disposition(download_name),
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
        "X-Output-Format": result.format,
        "X-Output-Width": str(result.width),
        "X-Output-Height": str(result.height),
        "X-Original-Size": str(len(data)),
        "X-Output-Size": str(len(result.data)),
    }
    return Response(content=result.data, media_type=MIME[result.format], headers=headers)
