"""P2 测试：暗色主题 / i18n 静态资源、水印 / 白底图（Pro 专属）、累计压缩统计。"""
import io

import pytest
from PIL import Image

from app.activation import generate_codes
from app.config import settings
from app.image_processor import (
    WatermarkOptions,
    apply_watermark,
    process_image,
    resolve_font_path,
)


# ---------- 测试素材 ----------
def transparent_png(size=(120, 90), fg=(200, 30, 30, 255)) -> bytes:
    img = Image.new("RGBA", size, (0, 0, 0, 0))
    px = img.load()
    for x in range(size[0] // 3, 2 * size[0] // 3):
        for y in range(size[1] // 3, 2 * size[1] // 3):
            px[x, y] = fg
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def opaque_jpeg(size=(120, 90), color=(40, 120, 220)) -> bytes:
    img = Image.new("RGB", size, color)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def near_white_png(size=(60, 60)) -> bytes:
    """接近纯白（非纯白）的不透明背景，用于验证白底归一化。"""
    img = Image.new("RGB", size, (250, 251, 252))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def upload(client, data: bytes, name="img.png", **extra):
    return client.post(
        "/images/process",
        files={"file": (name, data, "image/png")},
        data=extra,
    )


def activate(client) -> None:
    code = generate_codes(1, plan="lifetime")[0]
    res = client.post("/activate", json={"code": code})
    assert res.status_code == 200


# ---------- 引擎级：白底 / 水印 ----------
def test_white_background_flattens_transparent():
    result = process_image(transparent_png(), "PNG", white_background=True)
    assert result.background is True
    img = Image.open(io.BytesIO(result.data))
    assert img.mode == "RGB"
    assert img.getpixel((2, 2)) == (255, 255, 255)  # 透明角变纯白
    assert img.getpixel((60, 45)) == (200, 30, 30)  # 前景保留
    assert "已垫白底" in result.note


def test_white_background_normalizes_near_white():
    result = process_image(near_white_png(), "PNG", white_background=True)
    assert result.background is True
    img = Image.open(io.BytesIO(result.data))
    assert img.getpixel((2, 2)) == (255, 255, 255)


def test_watermark_on_opaque_image_all_output_formats():
    data = opaque_jpeg()
    wm = WatermarkOptions(text="SHOP", position="bottom-right", opacity=60, size=8, color="white")
    for fmt in ("AUTO", "JPEG", "WEBP", "PNG"):
        result = process_image(data, fmt, 80, watermark=wm)
        assert result.watermark is True
        assert "已添加水印" in result.note
        img = Image.open(io.BytesIO(result.data))
        assert img.width == 120 and img.height == 90


def test_watermark_on_transparent_does_not_add_opaque_pixels():
    data = transparent_png()
    wm = WatermarkOptions(text="SHOP", position="bottom-right", opacity=60, size=8, color="white")
    result = process_image(data, "PNG", watermark=wm)
    assert result.watermark is True
    img = Image.open(io.BytesIO(result.data)).convert("RGBA")
    # 左上角透明区域保持全透明：水印没有凭空增加不透明像素
    assert img.getpixel((2, 2))[3] == 0


def test_watermark_white_background_and_watermark_combined():
    data = transparent_png()
    wm = WatermarkOptions(text="SHOP", opacity=50, size=6)
    result = process_image(data, "JPEG", 80, white_background=True, watermark=wm)
    assert result.background is True and result.watermark is True
    img = Image.open(io.BytesIO(result.data))
    assert img.mode == "RGB"
    assert img.getpixel((2, 2)) == (255, 255, 255)


def test_apply_watermark_keeps_rgb_for_opaque_input():
    img = Image.new("RGB", (100, 80), (30, 30, 30))
    out = apply_watermark(img, WatermarkOptions(text="X"))
    assert out.mode == "RGB"


def test_resolve_font_path_finds_system_font_or_none():
    path = resolve_font_path()
    assert path is None or isinstance(path, str)


# ---------- 接口级：Pro 权限与参数校验 ----------
def test_pro_features_require_pro(client):
    data = transparent_png()
    assert upload(client, data, white_background="true").status_code == 403
    assert upload(client, data, watermark_text="SHOP").status_code == 403
    res = upload(client, data, white_background="true", watermark_text="SHOP")
    assert res.status_code == 403
    assert "Pro" in res.json()["detail"]


def test_pro_can_use_white_background_and_watermark(client):
    activate(client)
    data = transparent_png()
    res = upload(
        client,
        data,
        white_background="true",
        watermark_text="SHOP",
        watermark_position="bottom-left",
        watermark_color="black",
        watermark_opacity="55",
        watermark_size="7",
    )
    assert res.status_code == 200
    assert res.headers["X-White-Background"] == "1"
    assert res.headers["X-Watermark"] == "1"
    img = Image.open(io.BytesIO(res.content))
    assert img.mode == "RGB"
    assert img.getpixel((2, 2)) == (255, 255, 255)


@pytest.mark.parametrize(
    "extra",
    [
        {"watermark_text": "X" * (settings.WATERMARK_TEXT_MAX + 1)},
        {"watermark_text": "X", "watermark_position": "middle"},
        {"watermark_text": "X", "watermark_color": "red"},
        {"watermark_text": "X", "watermark_opacity": "5"},
        {"watermark_text": "X", "watermark_size": "99"},
    ],
)
def test_invalid_watermark_params_rejected(client, extra):
    activate(client)
    res = upload(client, transparent_png(), **extra)
    assert res.status_code == 400


def test_watermark_opacity_out_of_form_range_returns_422(client):
    activate(client)
    res = upload(client, transparent_png(), watermark_text="X", watermark_opacity="0")
    assert res.status_code == 422


# ---------- 接口级：累计压缩统计 ----------
def test_stats_recorded_per_ip_and_exposed(client):
    before = client.get("/stats").json()
    assert before["enabled"] is True
    assert before["stats"]["files"] == 0

    data1 = transparent_png()
    data2 = opaque_jpeg()
    r1 = upload(client, data1)
    r2 = upload(client, data2, name="p.jpg")
    assert r1.status_code == 200 and r2.status_code == 200

    stats = client.get("/stats").json()["stats"]
    assert stats["files"] == 2
    assert stats["original_bytes"] == len(data1) + len(data2)
    assert stats["output_bytes"] == len(r1.content) + len(r2.content)
    assert stats["saved_bytes"] == stats["original_bytes"] - stats["output_bytes"]
    assert 0 <= stats["saved_percent"] <= 100
    assert stats["updated_at"]

    usage_stats = client.get("/usage").json()["stats"]
    assert usage_stats["files"] == 2
    assert usage_stats["saved_bytes"] == stats["saved_bytes"]

    health = client.get("/health").json()
    assert health["features"]["stats"] is True
    assert health["features"]["watermark"] is True
    assert health["version"] == "1.3.0"


def test_stats_disabled(client, monkeypatch):
    monkeypatch.setattr(settings, "STATS_ENABLED", False)
    assert upload(client, transparent_png()).status_code == 200
    assert client.get("/stats").json() == {"enabled": False, "stats": None}
    assert client.get("/usage").json()["stats"] is None
    assert client.get("/health").json()["features"]["stats"] is False


def test_stats_failed_upload_not_counted(client):
    assert upload(client, b"not-an-image", name="bad.png").status_code == 415
    assert client.get("/stats").json()["stats"]["files"] == 0


# ---------- 静态资源：暗色主题与 i18n ----------
def test_frontend_includes_theme_and_i18n(client):
    res = client.get("/")
    assert res.status_code == 200
    html = res.text
    assert 'html[data-theme="dark"]' in html
    assert "prefers-color-scheme: dark" in html
    assert "imgtool.theme" in html
    assert "const I18N" in html and "en:" in html
    assert 'id="themeToggle"' in html and 'id="langToggle"' in html
    assert 'id="proTools"' in html and 'id="statsBar"' in html
