"""图片处理核心：压缩 + 格式转换 + 等比缩放。

只依赖 Pillow 在本地处理：不调用外部 API、不落盘、不保留任何用户图片。

设计要点：
- 透明通道：转 WebP / AVIF / PNG 时保留 alpha；转 JPEG 时合成到白色背景（不再变黑底）。
- EXIF 方向：先按 Orientation 把旋转「烘焙」进像素，再剥离全部 EXIF（含 GPS，保护隐私）。
- 色彩：保留 ICC 配置文件，避免广色域照片（如 iPhone 的 Display P3）出现色偏。
- 安全：限制像素总数、拒绝动图与无法识别的文件；所有异常信息都可以直接展示给用户。
"""
from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from .config import settings

# Pillow 自带的压缩炸弹阈值设得比 Pro 上限更高；实际像素上限由 process_image 按方案精确检查
Image.MAX_IMAGE_PIXELS = max(settings.PRO_MAX_PIXELS * 2, 200_000_000)

# 可输出的格式
SUPPORTED_FORMATS = {"JPEG", "PNG", "WEBP", "AVIF"}

# 可输入的格式（以 Pillow 识别出的真实格式为准，不看扩展名和客户端声明的 MIME）
SUPPORTED_INPUT_FORMATS = {"JPEG", "MPO", "PNG", "WEBP", "AVIF", "GIF", "BMP", "TIFF"}

# 各输出格式对应的 MIME 类型
MIME = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp", "AVIF": "image/avif"}

# AUTO（保持原格式）时的别名与兜底格式
_AUTO_ALIASES = {"MPO": "JPEG"}
_AUTO_FALLBACK = "WEBP"

# 透明像素合成到 JPEG 时使用的背景色（白）
_JPEG_BACKGROUND = (255, 255, 255)


class ImageProcessError(Exception):
    """图片处理相关错误的基类；str(exc) 可直接展示给用户。"""


class UnsupportedTargetFormatError(ImageProcessError):
    """目标格式不支持。"""


class InvalidImageError(ImageProcessError):
    """不是图片，或图片已损坏。"""


class UnsupportedImageError(ImageProcessError):
    """是图片，但当前不支持（如动图）。"""


class ImageTooLargeError(ImageProcessError):
    """像素数超过上限（防压缩炸弹）。"""


def format_pixel_limit(limit: int) -> str:
    """把像素上限格式化成「5000 万像素 / 1 亿像素」。"""
    if limit >= 100_000_000:
        return f"{limit / 100_000_000:g} 亿像素"
    if limit >= 10_000:
        return f"{limit / 10_000:g} 万像素"
    return f"{limit} 像素"


@dataclass(frozen=True)
class ProcessResult:
    """一次处理的结果。"""

    data: bytes
    format: str          # 实际输出格式：JPEG / PNG / WEBP / AVIF
    width: int           # 输出宽度
    height: int          # 输出高度
    source_format: str   # Pillow 识别出的原始格式

    @property
    def mime(self) -> str:
        return MIME[self.format]


def _has_alpha(img: Image.Image) -> bool:
    if img.mode in ("RGBA", "LA", "PA"):
        return True
    return img.mode == "P" and "transparency" in img.info


def _flatten_alpha(img: Image.Image, background: tuple[int, int, int]) -> Image.Image:
    """把带透明通道的图合成到纯色背景上，返回 RGB 图。"""
    rgba = img.convert("RGBA")
    canvas = Image.new("RGB", rgba.size, background)
    canvas.paste(rgba, mask=rgba.getchannel("A"))
    return canvas


def _normalize_mode(img: Image.Image, fmt: str) -> Image.Image:
    """把各种色彩模式（CMYK / P / LA / PA / I;16 ...）归一化成目标格式能保存的模式。"""
    if fmt == "PNG":
        if img.mode in ("1", "L", "LA", "P", "RGB", "RGBA"):
            return img
        if img.mode == "PA":
            return img.convert("RGBA")
        return img.convert("RGBA") if _has_alpha(img) else img.convert("RGB")

    if fmt == "JPEG":
        if _has_alpha(img):
            return _flatten_alpha(img, _JPEG_BACKGROUND)
        if img.mode in ("L", "RGB"):
            return img
        return img.convert("RGB")

    # WEBP / AVIF：支持透明通道，统一成 RGB 或 RGBA
    if _has_alpha(img):
        return img if img.mode == "RGBA" else img.convert("RGBA")
    if img.mode == "RGB":
        return img
    return img.convert("RGB")


def _resize_to_width(img: Image.Image, max_width: int) -> Image.Image:
    """等比缩小到指定宽度；本来就够小则原样返回（不放大）。"""
    if img.width <= max_width:
        return img
    if img.mode == "P":
        # 调色板图直接做 LANCZOS 缩放会出现色块，先展开成真彩色
        img = img.convert("RGBA" if "transparency" in img.info else "RGB")
    new_height = max(1, round(img.height * max_width / img.width))
    return img.resize((max_width, new_height), Image.Resampling.LANCZOS)


def _to_bytes(img: Image.Image, fmt: str, **save_kwargs) -> bytes:
    out = BytesIO()
    img.save(out, format=fmt, **save_kwargs)
    return out.getvalue()


def _encode(
    img: Image.Image,
    fmt: str,
    quality: int,
    icc_profile: bytes | None,
    source_size: int | None = None,
) -> bytes:
    """按目标格式编码；不写入 EXIF / XMP / 注释等元数据。"""
    extra: dict = {"icc_profile": icc_profile} if icc_profile else {}

    if fmt == "JPEG":
        return _to_bytes(img, "JPEG", quality=quality, optimize=True, progressive=True, **extra)
    if fmt == "PNG":
        # PNG 是无损格式，quality 不生效；optimize 会尝试最优过滤与 zlib 9 级压缩
        data = _to_bytes(img, "PNG", optimize=True, **extra)
        # optimize 并非对所有图都更小：若结果没有比原 PNG 小，再用默认压缩级别试一次，取较小者
        if source_size is not None and len(data) >= source_size:
            alt = _to_bytes(img, "PNG", compress_level=6, **extra)
            if len(alt) < len(data):
                data = alt
        return data
    if fmt == "WEBP":
        return _to_bytes(img, "WEBP", quality=quality, method=6, **extra)
    if fmt == "AVIF":
        # speed 0-10，越小越慢越小；6 是速度与体积的平衡点
        return _to_bytes(img, "AVIF", quality=quality, speed=6, **extra)
    raise UnsupportedTargetFormatError(f"不支持的目标格式：{fmt}")  # pragma: no cover


def process_image(
    data: bytes,
    target_format: str = "WEBP",
    quality: int = 80,
    max_width: int | None = None,
    max_pixels: int | None = None,
) -> ProcessResult:
    """处理图片：校验 → 修正方向 → 归一化模式 → 可选缩放 → 编码。

    参数
    ----
    data: 原始图片字节
    target_format: JPEG / PNG / WEBP / AVIF，或 AUTO（保持原格式；无对应输出格式时转 WebP）
    quality: 1-100，仅对 JPEG / WEBP / AVIF 生效；PNG 为无损，忽略该参数
    max_width: 可选，等比缩小到指定宽度（只缩小，不放大）
    max_pixels: 可选，像素总数上限；默认使用免费上限 ``settings.MAX_PIXELS``，
        接口层会按用户方案传入 Pro 上限

    异常
    ----
    UnsupportedTargetFormatError / InvalidImageError / UnsupportedImageError / ImageTooLargeError
    """
    fmt = target_format.strip().upper()
    if fmt != "AUTO" and fmt not in SUPPORTED_FORMATS:
        raise UnsupportedTargetFormatError(
            f"不支持的目标格式：{target_format}（可选 AUTO / {' / '.join(sorted(SUPPORTED_FORMATS))}）"
        )
    if not 1 <= quality <= 100:
        raise ImageProcessError("质量参数必须在 1-100 之间")
    if max_width is not None and not 16 <= max_width <= settings.MAX_WIDTH_LIMIT:
        raise ImageProcessError(f"最大宽度必须在 16-{settings.MAX_WIDTH_LIMIT} 之间")
    if not data:
        raise InvalidImageError("文件内容为空")

    pixel_limit = settings.MAX_PIXELS if max_pixels is None else max_pixels
    try:
        with Image.open(BytesIO(data)) as img:
            source_format = (img.format or "").upper()
            if source_format not in SUPPORTED_INPUT_FORMATS:
                raise UnsupportedImageError(
                    f"暂不支持 {source_format or '未知'} 格式的图片"
                    "（支持 JPG / PNG / WebP / AVIF / GIF / BMP / TIFF）"
                )
            if getattr(img, "is_animated", False):
                raise UnsupportedImageError("暂不支持动图（GIF / 动态 WebP / APNG），请上传静态图片")

            if img.width * img.height > pixel_limit:
                raise ImageTooLargeError(
                    f"图片像素过大（{img.width}×{img.height}），"
                    f"最多支持 {format_pixel_limit(pixel_limit)}"
                )

            if fmt == "AUTO":
                resolved = _AUTO_ALIASES.get(source_format, source_format)
                fmt = resolved if resolved in SUPPORTED_FORMATS else _AUTO_FALLBACK

            try:
                img.load()
                # 1) 按 EXIF Orientation 把方向烘焙进像素（之后不再保存 EXIF，避免竖图变横图）
                img = ImageOps.exif_transpose(img)
                # 2) 保留 ICC 色彩配置，避免广色域图片色偏
                icc_profile = img.info.get("icc_profile")
                # 3) 归一化色彩模式（透明通道 / CMYK / 调色板等）
                img = _normalize_mode(img, fmt)
                # 4) 可选等比缩放
                if max_width is not None:
                    img = _resize_to_width(img, max_width)
                # 5) 编码输出（源图是 PNG 时把原始体积传进去，便于挑选更小的无损编码）
                out = _encode(
                    img,
                    fmt,
                    quality,
                    icc_profile,
                    source_size=len(data) if source_format == "PNG" else None,
                )
                out_width, out_height = img.size
            except Image.DecompressionBombError:
                raise ImageTooLargeError("图片像素过大，无法处理") from None
            except ImageProcessError:
                raise
            except MemoryError:
                raise ImageTooLargeError("图片过大，处理时内存不足") from None
            except (OSError, SyntaxError, ValueError):
                raise InvalidImageError("图片已损坏或无法解析") from None
    except UnidentifiedImageError:
        raise UnsupportedImageError(
            "无法识别的图片文件（支持 JPG / PNG / WebP / AVIF / GIF / BMP / TIFF）"
        ) from None
    except Image.DecompressionBombError:
        raise ImageTooLargeError("图片像素过大，无法处理") from None

    return ProcessResult(
        data=out,
        format=fmt,
        width=out_width,
        height=out_height,
        source_format=source_format,
    )
