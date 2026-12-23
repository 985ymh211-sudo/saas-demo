"""图片处理核心：压缩 + 格式转换 + 等比缩放 + 智能压缩。

只依赖 Pillow 在本地处理：不调用外部 API、不落盘、不保留任何用户图片。

设计要点：
- 透明通道：转 WebP / AVIF / PNG 时保留 alpha；转 JPEG 时合成到白色背景（不再变黑底）。
- EXIF 方向：先按 Orientation 把旋转「烘焙」进像素，再剥离全部 EXIF（含 GPS，保护隐私）。
- 色彩：保留 ICC 配置文件，避免广色域照片（如 iPhone 的 Display P3）出现色偏。
- 智能压缩：``quality_mode=auto`` 时用二分查找在质量区间内取满足目标体积 / 画质阈值
  的最高质量；PNG 无损压不到目标时自动回退到 WebP 有损压缩。
- 安全：限制像素总数、拒绝动图与无法识别的文件；所有异常信息都可以直接展示给用户。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError

from .config import settings

# Pillow 自带的压缩炸弹阈值设得比 Pro 上限更高；实际像素上限由 process_image 按方案精确检查
Image.MAX_IMAGE_PIXELS = max(settings.PRO_MAX_PIXELS * 2, 200_000_000)


def _load_optional_plugins() -> set[str]:
    """尝试注册可选格式插件（HEIF/HEIC），返回当前真实可识别的输入格式集合。"""
    formats: set[str] = set(settings.input_formats)
    try:  # pillow-heif 为可选依赖；未安装时忽略
        import pillow_heif  # type: ignore

        pillow_heif.register_heif_opener()
        formats.add("HEIF")
        formats.add("AVIF" if formats & {"AVIF"} else "HEIF")
    except Exception:  # noqa: BLE001 - 可选依赖缺失或注册失败不影响主流程
        pass
    return formats


# 可输出的格式
SUPPORTED_FORMATS = {"JPEG", "PNG", "WEBP", "AVIF"}

# 可输入的格式（以 Pillow 识别出的真实格式为准，不看扩展名和客户端声明的 MIME）
SUPPORTED_INPUT_FORMATS = {"JPEG", "MPO", "PNG", "WEBP", "AVIF", "GIF", "BMP", "TIFF", "ICO"}
if settings.input_formats:
    SUPPORTED_INPUT_FORMATS |= settings.input_formats
SUPPORTED_INPUT_FORMATS |= _load_optional_plugins()

# 输入格式的展示名称（用于错误提示）
_INPUT_FORMAT_LABELS = {
    "JPEG": "JPG",
    "MPO": "JPG",
    "PNG": "PNG",
    "WEBP": "WebP",
    "AVIF": "AVIF",
    "GIF": "GIF",
    "BMP": "BMP",
    "TIFF": "TIFF",
    "ICO": "ICO",
    "HEIF": "HEIC",
    "HEIC": "HEIC",
    "SVG": "SVG",
}


def input_format_label(fmt: str | None) -> str:
    """把内部格式名转成展示名称（如 MPO → JPG）。"""
    return _INPUT_FORMAT_LABELS.get((fmt or "").upper(), (fmt or "未知").upper())


def supported_input_labels() -> list[str]:
    """按稳定顺序返回当前支持的输入格式展示名列表（去重）。"""
    order = ["JPEG", "PNG", "WEBP", "AVIF", "ICO", "GIF", "BMP", "TIFF", "HEIC", "SVG"]
    labels: list[str] = []
    for fmt in order:
        if fmt not in SUPPORTED_INPUT_FORMATS:
            continue
        label = input_format_label(fmt)
        if label not in labels:
            labels.append(label)
    return labels


def supported_input_text() -> str:
    """用于错误提示的「支持 JPG / PNG / …」文本。"""
    return " / ".join(supported_input_labels())


def is_avif_available() -> bool:
    """探测 Pillow 是否真正具备 AVIF 编码能力（处理内置小测试图，失败则视为不可用）。"""
    try:
        img = Image.new("RGB", (8, 8), (120, 80, 200))
        out = _to_bytes(img, "AVIF", quality=60, speed=8)
        if not out:
            return False
        with Image.open(BytesIO(out)) as check:
            return check.format == "AVIF"
    except Exception:  # noqa: BLE001 - 任何异常都说明当前环境不可用
        return False


# 各输出格式对应的 MIME 类型
MIME = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp", "AVIF": "image/avif"}

# AUTO（保持原格式）时的别名与兜底格式
_AUTO_ALIASES = {"MPO": "JPEG", "ICO": "PNG"}
_AUTO_FALLBACK = "WEBP"

# 会受质量参数影响的有损输出格式
_LOSSY_FORMATS = {"JPEG", "WEBP", "AVIF"}

# 透明像素合成到 JPEG 时使用的背景色（白）
_JPEG_BACKGROUND = (255, 255, 255)

# 自动质量模式的合法取值
QUALITY_MODES = {"fixed", "auto"}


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
    quality: int         # 实际使用的质量（无损 PNG 为 100 或调用值；自动模式为二分结果）
    auto_quality: bool = False  # 是否经过自动质量 / 目标大小智能压缩
    target_met: bool | None = None  # 是否满足目标体积（无目标时为 None）
    note: str = ""       # 智能压缩的补充说明（如「PNG 无法压到目标，已自动改用 WebP」）

    @property
    def mime(self) -> str:
        return MIME[self.format]

    @property
    def size(self) -> int:
        return len(self.data)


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


def _auto_quality(
    img: Image.Image,
    fmt: str,
    icc_profile: bytes | None,
    *,
    source_size: int | None,
    target_bytes: int | None,
    low: int,
    high: int,
) -> tuple[bytes, int, bool | None]:
    """在 [low, high] 区间内二分查找质量，返回 ``(编码结果, 实际质量, 是否达标)``。

    - 无 ``target_bytes``：返回画质上限 ``high`` 的编码结果，``target_met`` 为 None（无目标）。
    - 有 ``target_bytes``：找体积 <= target_bytes 的最高质量；若最低质量仍超标则返回最低质量并标记未达标。
    """
    if target_bytes is None:
        return _encode(img, fmt, high, icc_profile, source_size=source_size), high, None

    # 质量越高体积越大（同一编码器下单调），先快速检查两端
    best: tuple[bytes, int] | None = None
    best_fit: tuple[bytes, int] | None = None
    cache: dict[int, bytes] = {}

    def encode(q: int) -> bytes:
        if q not in cache:
            cache[q] = _encode(img, fmt, q, icc_profile, source_size=source_size)
        return cache[q]

    high_data = encode(high)
    if len(high_data) <= target_bytes:
        return high_data, high, True

    lo, hi = low, high
    while lo <= hi:
        mid = (lo + hi) // 2
        data = encode(mid)
        if len(data) <= target_bytes:
            best_fit = (data, mid)
            lo = mid + 1
        else:
            best = (data, mid)
            hi = mid - 1

    if best_fit is not None:
        return best_fit[0], best_fit[1], True
    # 最低质量仍超标：返回 low 的编码并标记未达标
    fallback = encode(low)
    return fallback, low, len(fallback) <= target_bytes


def _resolve_quality_params(
    fmt: str,
    quality: int,
    quality_mode: str,
    target_kb: int | None,
) -> tuple[str, int | None, bool]:
    """校验并归一化质量参数，返回 ``(mode, target_bytes, warn_note_needed)``。"""
    mode = (quality_mode or "fixed").strip().lower()
    if mode not in QUALITY_MODES:
        raise ImageProcessError(f"不支持的质量模式：{quality_mode}（可选 fixed / auto）")
    if target_kb is not None:
        if not isinstance(target_kb, int) or target_kb < 1:
            raise ImageProcessError("目标大小必须为正整数（单位 KB）")
        if target_kb > settings.MAX_TARGET_KB:
            raise ImageProcessError(f"目标大小不能超过 {settings.MAX_TARGET_KB} KB")
    target_bytes = target_kb * 1024 if target_kb is not None else None
    if mode == "fixed" and target_bytes is not None:
        # 传了 target_kb 但没显式选自动模式：按自动处理，避免参数被静默忽略
        mode = "auto"
    # PNG 是严格无损（除非在智能压缩时回退 WebP），自动模式下若没有目标，直接返回无损即可
    return mode, target_bytes, False


def process_image(
    data: bytes,
    target_format: str = "WEBP",
    quality: int = 80,
    max_width: int | None = None,
    max_pixels: int | None = None,
    *,
    quality_mode: str = "fixed",
    target_kb: int | None = None,
) -> ProcessResult:
    """处理图片：校验 → 修正方向 → 归一化模式 → 可选缩放 → 编码（可智能压缩）。

    参数
    ----
    data: 原始图片字节
    target_format: JPEG / PNG / WEBP / AVIF，或 AUTO（保持原格式；无对应输出格式时转 WebP）
    quality: 1-100，仅对 JPEG / WEBP / AVIF 生效；PNG 为无损，忽略该参数
    max_width: 可选，等比缩小到指定宽度（只缩小，不放大）
    max_pixels: 可选，像素总数上限；默认使用免费上限 ``settings.MAX_PIXELS``，
        接口层会按用户方案传入 Pro 上限
    quality_mode: ``fixed``（默认，使用 quality）或 ``auto``（自动质量 / 目标大小智能压缩）
    target_kb: 可选目标体积（KB）；给出后会自动切换为 ``auto``，二分查找不超过该体积的最高质量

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

    mode, target_bytes, _ = _resolve_quality_params(fmt, quality, quality_mode, target_kb)
    auto_mode = mode == "auto"

    pixel_limit = settings.MAX_PIXELS if max_pixels is None else max_pixels
    try:
        with Image.open(BytesIO(data)) as img:
            source_format = (img.format or "").upper()
            if source_format not in SUPPORTED_INPUT_FORMATS:
                raise UnsupportedImageError(
                    f"暂不支持 {source_format or '未知'} 格式的图片（支持 {supported_input_text()}）"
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
                source_size = len(data) if source_format == "PNG" else None
                out_quality = quality
                auto_used = False
                target_met: bool | None = None
                note = ""
                if not auto_mode or fmt not in _LOSSY_FORMATS:
                    out = _encode(img, fmt, quality, icc_profile, source_size=source_size)
                    if auto_mode and fmt == "PNG":
                        out_quality = 100
                        if target_bytes is not None:
                            target_met = len(out) <= target_bytes
                            if not target_met:
                                # PNG 是无损格式，压不到目标体积：自动改用 WebP 有损编码
                                webp_img = _normalize_mode(img, "WEBP")
                                webp_out, out_quality, target_met = _auto_quality(
                                    webp_img,
                                    "WEBP",
                                    icc_profile,
                                    source_size=None,
                                    target_bytes=target_bytes,
                                    low=settings.AUTO_QUALITY_FLOOR,
                                    high=settings.AUTO_QUALITY_CEIL,
                                )
                                fmt = "WEBP"
                                out = webp_out
                                auto_used = True
                                note = (
                                    "PNG 为无损格式，无法压到目标体积，已自动改用 WebP"
                                    if target_met
                                    else "PNG 为无损格式，已自动改用 WebP（目标体积可能仍偏小）"
                                )
                            else:
                                auto_used = True
                                note = "PNG 保持无损压缩"
                else:
                    low = min(settings.AUTO_QUALITY_FLOOR, settings.AUTO_QUALITY_CEIL)
                    high = max(settings.AUTO_QUALITY_FLOOR, settings.AUTO_QUALITY_CEIL)
                    out, out_quality, target_met = _auto_quality(
                        img,
                        fmt,
                        icc_profile,
                        source_size=source_size,
                        target_bytes=target_bytes,
                        low=low,
                        high=high,
                    )
                    auto_used = True
                    if target_bytes is not None and not target_met:
                        note = (
                            f"目标 {math.ceil(target_bytes / 1024)} KB 偏小，"
                            f"已使用最低质量 {out_quality}（体积仍略高）"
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
        # ICO 文件头合法但数据损坏时，提示「已损坏」而不是「无法识别」
        if data[:4] == b"\x00\x00\x01\x00":
            raise InvalidImageError("图片已损坏或无法解析（ICO 文件不完整）") from None
        raise UnsupportedImageError(
            f"无法识别的图片文件（支持 {supported_input_text()}）"
        ) from None
    except Image.DecompressionBombError:
        raise ImageTooLargeError("图片像素过大，无法处理") from None

    return ProcessResult(
        data=out,
        format=fmt,
        width=out_width,
        height=out_height,
        source_format=source_format,
        quality=out_quality,
        auto_quality=auto_used,
        target_met=target_met,
        note=note,
    )
