"""图片处理核心：压缩 + 格式转换 + 缩放。

用 Pillow 本地处理，不依赖任何外部 API / AI，成本为零。
这是「图片处理工具」产品的第一块核心拼图。
"""
from io import BytesIO

from PIL import Image

# 支持的目标格式
SUPPORTED_FORMATS = {"JPEG", "PNG", "WEBP"}


def process_image(
    data: bytes,
    target_format: str = "WEBP",
    quality: int = 80,
    max_width: int | None = None,
) -> bytes:
    """处理图片：可选缩放 + 压缩 + 转格式，返回处理后的字节。

    - data: 原始图片字节
    - target_format: 目标格式（JPEG / PNG / WEBP）
    - quality: 有损压缩质量（1-100，JPEG/WEBP 有效，PNG 忽略）
    - max_width: 可选，等比缩放到指定宽度
    """
    fmt = target_format.upper()
    if fmt not in SUPPORTED_FORMATS:
        raise ValueError(f"不支持的目标格式: {target_format}")

    img = Image.open(BytesIO(data))
    # 统一转 RGB，避免 PNG 带透明通道转 JPEG 时报错
    if fmt in ("JPEG", "WEBP"):
        img = img.convert("RGB")

    # 可选等比缩放
    if max_width and img.width > max_width:
        ratio = max_width / img.width
        new_size = (max_width, int(img.height * ratio))
        img = img.resize(new_size, Image.LANCZOS)

    out = BytesIO()
    if fmt == "JPEG":
        img.save(out, format="JPEG", quality=quality, optimize=True)
    elif fmt == "PNG":
        img.save(out, format="PNG", optimize=True)
    elif fmt == "WEBP":
        img.save(out, format="WEBP", quality=quality)
    return out.getvalue()
