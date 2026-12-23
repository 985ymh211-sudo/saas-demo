"""图片处理引擎单元测试：透明通道、EXIF、ICC、缩放、格式与异常。"""
import io
import random

import pytest
from PIL import Image, ImageCms

from app.config import settings
from app.image_processor import (
    ImageProcessError,
    ImageTooLargeError,
    InvalidImageError,
    UnsupportedImageError,
    UnsupportedTargetFormatError,
    process_image,
)


# ---------- 测试图片构造工具 ----------
def make_rgba_png(size=(40, 30)) -> bytes:
    """左上角 10x10 是不透明红色，其余全透明。"""
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    for x in range(10):
        for y in range(10):
            img.putpixel((x, y), (255, 0, 0, 255))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def make_jpeg(size=(60, 20), color=(0, 128, 255), exif: Image.Exif | None = None) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    kwargs = {"quality": 95}
    if exif is not None:
        kwargs["exif"] = exif
    img.save(buf, "JPEG", **kwargs)
    return buf.getvalue()


def open_result(result) -> Image.Image:
    return Image.open(io.BytesIO(result.data))


# ---------- 透明通道 ----------
@pytest.mark.parametrize("fmt", ["WEBP", "AVIF"])
def test_alpha_preserved_for_webp_and_avif(fmt):
    result = process_image(make_rgba_png(), fmt, 80)
    out = open_result(result)
    assert out.mode == "RGBA"
    rgba = out.convert("RGBA")
    assert rgba.getpixel((35, 25))[3] == 0, "透明区域应保持透明"
    r, g, b, a = rgba.getpixel((3, 3))
    assert a == 255 and r > 200 and g < 60 and b < 60, "不透明区域颜色应保持"


def test_png_keeps_alpha():
    out = open_result(process_image(make_rgba_png(), "PNG", 80))
    assert out.mode == "RGBA"
    assert out.getpixel((35, 25))[3] == 0


def test_jpeg_composites_transparency_on_white():
    out = open_result(process_image(make_rgba_png(), "JPEG", 90)).convert("RGB")
    r, g, b = out.getpixel((35, 25))
    assert r > 245 and g > 245 and b > 245, "透明区域应合成到白底，而不是变黑"


# ---------- EXIF 方向与元数据 ----------
def test_exif_orientation_is_baked_then_stripped():
    exif = Image.Exif()
    exif[274] = 6          # Orientation = 6：需要顺时针旋转 90°
    exif[0x013B] = "secret-author"
    src = make_jpeg(size=(60, 20), exif=exif)

    result = process_image(src, "JPEG", 85)
    out = open_result(result)

    assert (result.width, result.height) == (20, 60), "方向应烘焙进像素（宽高互换）"
    assert out.getexif().get(274) is None, "输出不应再带 Orientation 标签"
    assert len(out.getexif()) == 0, "EXIF（含作者等隐私信息）应被剥离"


# ---------- ICC 色彩配置 ----------
def test_icc_profile_preserved():
    icc = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    buf = io.BytesIO()
    Image.new("RGB", (24, 24), (10, 20, 30)).save(buf, "PNG", icc_profile=icc)
    src = buf.getvalue()

    for fmt in ("JPEG", "PNG", "WEBP", "AVIF"):
        out = open_result(process_image(src, fmt, 80))
        assert out.info.get("icc_profile"), f"{fmt} 输出应保留 ICC 配置"


# ---------- 格式解析 ----------
@pytest.mark.parametrize(
    ("src_fmt", "expected"),
    [("PNG", "PNG"), ("JPEG", "JPEG"), ("WEBP", "WEBP"), ("AVIF", "AVIF")],
)
def test_auto_keeps_original_format(src_fmt, expected):
    buf = io.BytesIO()
    Image.new("RGB", (32, 24), (120, 80, 200)).save(buf, src_fmt, quality=80)
    result = process_image(buf.getvalue(), "AUTO", 80)
    assert result.format == expected
    assert result.mime.startswith("image/")


def test_auto_maps_legacy_inputs_to_webp():
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), "green").save(buf, "GIF")
    assert process_image(buf.getvalue(), "AUTO").format == "WEBP"

    buf = io.BytesIO()
    Image.new("RGB", (16, 16), "blue").save(buf, "BMP")
    assert process_image(buf.getvalue(), "AUTO").format == "WEBP"


def test_avif_output_is_decodable():
    result = process_image(make_rgba_png(), "AVIF", 60)
    assert result.format == "AVIF"
    assert result.mime == "image/avif"
    assert open_result(result).format == "AVIF"


# ---------- 缩放 ----------
def test_max_width_scales_proportionally():
    result = process_image(make_rgba_png(size=(100, 50)), "PNG", 80, max_width=30)
    assert (result.width, result.height) == (30, 15)


def test_max_width_never_upscales():
    result = process_image(make_rgba_png(size=(100, 50)), "PNG", 80, max_width=500)
    assert (result.width, result.height) == (100, 50)


# ---------- 色彩模式 ----------
def test_cmyk_jpeg_converted_to_rgb():
    buf = io.BytesIO()
    Image.new("CMYK", (20, 20)).save(buf, "JPEG")
    out = open_result(process_image(buf.getvalue(), "JPEG", 80))
    assert out.mode == "RGB"


def test_palette_png_keeps_palette_or_converts_for_webp():
    buf = io.BytesIO()
    Image.new("P", (20, 20)).save(buf, "PNG")
    src = buf.getvalue()
    assert open_result(process_image(src, "PNG", 80)).mode == "P"
    assert open_result(process_image(src, "WEBP", 80)).mode == "RGB"


# ---------- 异常与边界 ----------
def test_animated_gif_rejected():
    frames = [Image.new("RGB", (10, 10), c) for c in ("red", "blue")]
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
    with pytest.raises(UnsupportedImageError, match="动图"):
        process_image(buf.getvalue(), "WEBP")


def test_non_image_rejected():
    with pytest.raises(UnsupportedImageError):
        process_image(b"this is definitely not an image", "WEBP")


def test_empty_input_rejected():
    with pytest.raises(InvalidImageError):
        process_image(b"", "WEBP")


def test_corrupted_image_rejected():
    src = make_rgba_png()
    with pytest.raises(InvalidImageError):
        process_image(src[: len(src) // 2], "PNG")


def test_pixel_limit(monkeypatch):
    monkeypatch.setattr(settings, "MAX_PIXELS", 1000)  # 40x30 = 1200 > 1000
    with pytest.raises(ImageTooLargeError, match="像素过大"):
        process_image(make_rgba_png(), "WEBP")


@pytest.mark.parametrize("fmt", ["BMP", "GIF", "TIFF", ""])
def test_unsupported_target_format(fmt):
    with pytest.raises(UnsupportedTargetFormatError):
        process_image(make_rgba_png(), fmt)


@pytest.mark.parametrize("quality", [0, -1, 101])
def test_quality_out_of_range(quality):
    with pytest.raises(ImageProcessError):
        process_image(make_rgba_png(), "WEBP", quality)


@pytest.mark.parametrize("max_width", [0, 15, 20000])
def test_max_width_out_of_range(max_width):
    with pytest.raises(ImageProcessError):
        process_image(make_rgba_png(), "WEBP", 80, max_width=max_width)


def test_png_to_png_does_not_grow_clean_source():
    """optimize=True 并非对所有图都更小；引擎应回退到更小的编码结果。"""
    img = Image.new("RGB", (300, 200))
    px = img.load()
    for x in range(300):
        for y in range(200):
            px[x, y] = (x % 256, y % 256, (x * y) % 256)
    buf = io.BytesIO()
    img.save(buf, "PNG")  # Pillow 默认 compress_level=6
    src = buf.getvalue()

    out = process_image(src, "PNG", 80).data
    assert len(out) <= len(src)


def test_quality_affects_lossy_size():
    rnd = random.Random(0)
    img = Image.new("RGB", (96, 96))
    px = img.load()
    for x in range(96):
        for y in range(96):
            px[x, y] = (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    src = buf.getvalue()

    small = process_image(src, "WEBP", 20).data
    large = process_image(src, "WEBP", 95).data
    assert len(small) < len(large)
