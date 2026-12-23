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
from functools import lru_cache
from io import BytesIO
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError

from .config import settings

# Pillow 自带的压缩炸弹阈值设得比 Pro 上限更高；实际像素上限由 process_image 按方案精确检查
Image.MAX_IMAGE_PIXELS = max(settings.PRO_MAX_PIXELS * 2, 200_000_000)


# ---------- 水印字体 ----------
# 常见系统中文字体候选（Windows / macOS / Linux 常见路径；按顺序取第一个存在的）
_FONT_CANDIDATES = (
    "C:/Windows/Fonts/msyh.ttc",
    "C:/Windows/Fonts/msyhbd.ttc",
    "C:/Windows/Fonts/simhei.ttf",
    "C:/Windows/Fonts/simsun.ttc",
    "C:/Windows/Fonts/Deng.ttf",
    "C:/Windows/Fonts/msjh.ttc",
    "C:/Windows/Fonts/arial.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Light.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
)


@lru_cache(maxsize=1)
def resolve_font_path() -> str | None:
    """找到可用的水印字体文件路径；找不到返回 None（调用方回退到 Pillow 内置字体）。"""
    configured = (settings.WATERMARK_FONT or "").strip()
    if configured:
        if os.path.isfile(configured):
            return configured
        # 相对项目根目录的写法也支持一下
        candidate = (Path(__file__).resolve().parent.parent / configured)
        if candidate.is_file():
            return str(candidate)
    for path in _FONT_CANDIDATES:
        if os.path.isfile(path):
            return path
    return None


def watermark_font(size: int) -> ImageFont.ImageFont:
    """按字号获取水印字体；系统中文字体不可用时回退 Pillow 内置字体。"""
    size = max(1, int(size))
    path = resolve_font_path()
    if path:
        try:
            return ImageFont.truetype(path, size)
        except Exception:  # noqa: BLE001 - 字体文件损坏等，回退内置字体
            pass
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # 旧版 Pillow 的 load_default 不支持 size
        return ImageFont.load_default()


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

# 水印位置
WATERMARK_POSITIONS = {"top-left", "top-right", "bottom-left", "bottom-right", "center"}
# 水印颜色
WATERMARK_COLORS = {"white", "black"}
_WATERMARK_RGB = {"white": (255, 255, 255), "black": (0, 0, 0)}
_WATERMARK_STROKE_RGB = {"white": (0, 0, 0), "black": (255, 255, 255)}


@dataclass(frozen=True)
class WatermarkOptions:
    """文字水印参数（由接口层校验后传入）。"""

    text: str
    position: str = "bottom-right"
    opacity: int = 50  # 10-100（百分比）
    size: int = 6      # 字号占图片短边的百分比（2-20）
    color: str = "white"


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
    note: str = ""       # 补充说明（如「PNG 无法压到目标，已自动改用 WebP」「已添加水印」）
    watermark: bool = False  # 是否添加了文字水印
    background: bool = False  # 是否已垫白底（透明 / 非白背景）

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


def _make_white_background(img: Image.Image) -> Image.Image:
    """把图片垫成白底不透明的 RGB 图（电商主图场景）。

    - 带透明通道：合成到纯白背景（不影响其他像素）
    - 不透明：把接近纯白但带一点灰的「伪白底」也统一成纯白（阈值 246，避免误伤主体）
    """
    if _has_alpha(img):
        return _flatten_alpha(img, _JPEG_BACKGROUND)
    rgb = img if img.mode == "RGB" else img.convert("RGB")
    # 只把非常接近白色的像素拉成纯白；主体颜色不受影响
    r, g, b = rgb.split()
    r = r.point(lambda v: 255 if v >= 246 else v)
    g = g.point(lambda v: 255 if v >= 246 else v)
    b = b.point(lambda v: 255 if v >= 246 else v)
    return Image.merge("RGB", (r, g, b))


def _watermark_anchor(position: str, width: int, height: int, text_w: int, text_h: int) -> tuple[int, int]:
    """计算水印左上角坐标（左右/底边预留约 3% 短边边距）。"""
    margin = max(8, round(min(width, height) * 0.03))
    if position == "top-left":
        return margin, margin
    if position == "top-right":
        return max(0, width - margin - text_w), margin
    if position == "bottom-left":
        return margin, max(0, height - margin - text_h)
    if position == "center":
        return (width - text_w) // 2, (height - text_h) // 2
    return max(0, width - margin - text_w), max(0, height - margin - text_h)


def apply_watermark(img: Image.Image, options: WatermarkOptions) -> Image.Image:
    """在 RGB / RGBA 图上绘制半透明文字水印，返回新图（不修改原图）。

    - 不透明图：转 RGBA 叠加水印层后合成
    - 透明图：水印只画在已有像素上（不新增透明像素），透明区域保持透明
    - 采用略放大再缩小的思路保证「叠加半透明」不出现边缘锯齿：先铺一块透明水印层，
      再把 alpha 按透明度缩放后整体 alpha_composite
    """
    text = (options.text or "").strip()
    if not text:
        return img
    position = (options.position or "bottom-right").strip().lower()
    if position not in WATERMARK_POSITIONS:
        position = "bottom-right"
    color = (options.color or "white").strip().lower()
    if color not in WATERMARK_COLORS:
        color = "white"
    opacity = max(1, min(100, int(options.opacity)))
    size_pct = max(1, min(100, int(options.size)))

    base = img if img.mode == "RGBA" else img.convert("RGBA")
    width, height = base.size
    # 字号：按短边百分比，字号随图片尺寸自适应（很小 / 很大的图都设上下限）
    font_size = max(10, round(min(width, height) * size_pct / 100))
    font = watermark_font(font_size)

    # 量出文字尺寸（兼容不同 Pillow 版本：textbbox 可能返回 0 宽高）
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1), (0, 0, 0, 0)))
    bbox = probe.textbbox((0, 0), text, font=font)
    text_w = max(0, bbox[2] - bbox[0])
    text_h = max(0, bbox[3] - bbox[1])
    if text_w <= 0 or text_h <= 0:
        return img

    # 水印文字太长时按可用宽度缩小字号（左右各留 3% 边距）
    max_w = max(1, round(width * 0.94))
    if text_w > max_w:
        font_size = max(8, int(font_size * max_w / text_w))
        font = watermark_font(font_size)
        bbox = probe.textbbox((0, 0), text, font=font)
        text_w = max(0, bbox[2] - bbox[0])
        text_h = max(0, bbox[3] - bbox[1])
        if text_w <= 0 or text_h <= 0:
            return img

    # 单独画一层透明水印（描边保证在任意背景上都可辨识）
    pad = max(2, font_size // 8)
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    draw_x, draw_y = _watermark_anchor(position, width, height, text_w, text_h)
    # 抵消 textbbox 的左上偏移，让文字真正贴到计算出的坐标
    origin = (draw_x - bbox[0], draw_y - bbox[1])
    stroke_w = max(1, round(font_size / 14))
    draw.text(
        origin,
        text,
        font=font,
        fill=_WATERMARK_RGB[color] + (255,),
        stroke_width=stroke_w,
        stroke_fill=_WATERMARK_STROKE_RGB[color] + (220,),
    )

    # 按不透明度缩放水印层 alpha（255 * opacity%）
    alpha_scale = max(1, min(255, round(255 * opacity / 100)))
    r, g, b, a = layer.split()
    a = a.point(lambda v: (v * alpha_scale) // 255)
    layer = Image.merge("RGBA", (r, g, b, a))

    # 透明图：水印只保留在已有像素上（不新增透明像素）
    if _has_alpha(img):
        base_alpha = base.getchannel("A")
        # ImageChops.multiply 对两张 L 图逐像素相乘（等效 min/255 的线性叠加）
        from PIL import ImageChops

        layer.putalpha(ImageChops.multiply(layer.getchannel("A"), base_alpha))

    out = Image.alpha_composite(base, layer)
    # 不透明图无需保留 alpha 通道；否则 JPEG 编码会因 RGBA 报错
    return out if _has_alpha(img) else out.convert("RGB")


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
    watermark: WatermarkOptions | None = None,
    white_background: bool = False,
) -> ProcessResult:
    """处理图片：校验 → 修正方向 → 归一化模式 → 可选缩放 → 白底 / 水印 → 编码（可智能压缩）。

    参数
    ----
    data: 原始图片字节
    target_format: JPEG / PNG / WEBP / AVIF，或 AUTO（保持原格式；无对应输出格式时转 WebP）
    quality: 1-100，仅对 JPEG / WEBP / AVIF 生效；PNG 为无损，忽略该参数
    max_width: 可选，等比缩小到指定宽度（只缩小，不放大）
    max_pixels: 可选，像素总数上限；默认使用免费上限 ``settings.MAX_PIXELS``，
        接口层会按用户方案传入 Pro 上限
    quality_mode: ``fixed``（默认，使用 quality）或 ``auto``（自动质量 / 目标大小智能压缩）；
        当目标格式为 AUTO 时自动按实际输出格式应用智能压缩
    target_kb: 可选目标体积（KB）；给出后会自动切换为 ``auto``，二分查找不超过该体积的最高质量
    watermark: 可选文字水印（Pro 增值能力；接口层负责权限校验）
    white_background: 是否垫白底（Pro 增值能力；透明图合成白底，JPEG 天然白底）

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
                # 5) 可选垫白底（电商主图）：放在缩放之后，保证背景与最终尺寸一致
                used_background = False
                if white_background:
                    img = _make_white_background(img)
                    used_background = True
                # 6) 可选文字水印：放在最后、编码之前，保证水印按最终尺寸绘制
                used_watermark = False
                if watermark is not None and (watermark.text or "").strip():
                    img = apply_watermark(img, watermark)
                    used_watermark = True
                # 7) 编码输出（源图是 PNG 时把原始体积传进去，便于挑选更小的无损编码）
                source_size = len(data) if source_format == "PNG" else None
                out_quality = quality
                auto_used = False
                target_met: bool | None = None
                note_parts: list[str] = []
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
                                note_parts.append(
                                    "PNG 为无损格式，无法压到目标体积，已自动改用 WebP"
                                    if target_met
                                    else "PNG 为无损格式，已自动改用 WebP（目标体积可能仍偏小）"
                                )
                            else:
                                auto_used = True
                                note_parts.append("PNG 保持无损压缩")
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
                        note_parts.append(
                            f"目标 {math.ceil(target_bytes / 1024)} KB 偏小，"
                            f"已使用最低质量 {out_quality}（体积仍略高）"
                        )
                if used_background:
                    note_parts.append("已垫白底")
                if used_watermark:
                    note_parts.append("已添加水印")
                note = "；".join(note_parts)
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
        watermark=used_watermark,
        background=used_background,
    )
