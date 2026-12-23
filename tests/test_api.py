"""接口层测试：参数校验、错误码、响应头、限流与安全头。"""
import io

import pytest
from PIL import Image

from app.config import settings


def png_bytes(size=(40, 30), mode="RGBA") -> bytes:
    img = Image.new(mode, size, (0, 0, 0, 0) if mode == "RGBA" else (120, 80, 200))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def upload(client, data: bytes, name="photo.png", mime="image/png", **form):
    return client.post("/images/process", files={"file": (name, data, mime)}, data=form or None)


# ---------- 页面与基础 ----------
def test_index_page_has_no_external_dependencies(client):
    res = client.get("/")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/html")
    assert "default-src 'self'" in res.headers["content-security-policy"]
    assert res.headers["x-content-type-options"] == "nosniff"
    body = res.text
    assert "图片压缩工具" in body
    for external in ("unpkg.com", "cdnjs.cloudflare.com", "tailwindcss", "alpine"):
        assert external not in body.lower(), f"首页不应再依赖外部资源：{external}"


def test_docs_page_csp_allows_swagger_assets(client):
    """文档页的 Swagger UI 资源来自 jsDelivr，不能被首页的严格 CSP 拦成空白页。"""
    res = client.get("/docs")
    assert res.status_code == 200
    csp = res.headers["content-security-policy"]
    assert "https://cdn.jsdelivr.net" in csp
    assert "frame-ancestors 'none'" in csp
    assert res.headers["x-frame-options"] == "DENY"


def test_health(client):
    data = client.get("/health").json()
    assert data["status"] == "ok"
    features = data["features"]
    assert features["smart_quality"] is True
    assert features["pro_api"] is True
    assert features["avif"] in (True, False)  # 真实探测结果
    assert "version" in data
    assert "PNG" in data["output_formats"] and "JPEG" in data["output_formats"]
    assert "ICO" in data["input_formats"]


def test_health_hides_avif_when_encoder_unavailable(client, monkeypatch):
    """AVIF 探测失败时 /health 应报告 avif=false，且输出格式里不再出现 AVIF。"""
    monkeypatch.setattr("app.main.is_avif_available", lambda: False)
    data = client.get("/health").json()
    assert data["features"]["avif"] is False
    assert "AVIF" not in data["output_formats"]


def test_smart_quality_api_headers(client):
    """自动质量 / 目标大小：返回实际质量与是否达标。"""
    res = upload(client, png_bytes(), target_format="WEBP", quality_mode="auto")
    assert res.status_code == 200
    assert res.headers["x-auto-quality"] == "1"
    assert 1 <= int(res.headers["x-quality"]) <= 100
    assert "x-target-met" not in res.headers

    res2 = upload(client, png_bytes(), target_format="WEBP", target_kb="4")
    assert res2.status_code == 200
    assert res2.headers["x-auto-quality"] == "1"
    assert res2.headers["x-target-met"] in ("0", "1")


def test_target_kb_validation(client):
    res = upload(client, png_bytes(), target_format="WEBP", target_kb="0")
    assert res.status_code == 422
    res = upload(client, png_bytes(), target_format="WEBP", target_kb="99999999")
    assert res.status_code == 422


def test_invalid_quality_mode(client):
    res = upload(client, png_bytes(), target_format="WEBP", quality_mode="ultra")
    assert res.status_code == 400
    assert "质量模式" in res.json()["detail"]


def test_ico_input_accepted(client):
    buf = io.BytesIO()
    Image.new("RGBA", (32, 32), (10, 20, 30, 200)).save(buf, "ICO", sizes=[(16, 16), (32, 32)])
    res = upload(client, buf.getvalue(), name="icon.ico", mime="image/x-icon", target_format="PNG")
    assert res.status_code == 200
    assert res.headers["x-output-format"] == "PNG"
    assert Image.open(io.BytesIO(res.content)).format == "PNG"


def test_legacy_routes_removed(client):
    for method, path in (
        ("post", "/auth/login"),
        ("post", "/auth/register"),
        ("get", "/tenants"),
        ("get", "/billing/quota"),
        ("get", "/subscriptions/plans"),
    ):
        res = getattr(client, method)(path)
        assert res.status_code in (404, 405), f"遗留路由 {path} 不应再可用"


# ---------- 正常流程 ----------
def test_default_auto_keeps_png_and_sets_headers(client):
    res = upload(client, png_bytes(), name="我的 照片.png")
    assert res.status_code == 200
    assert res.headers["content-type"] == "image/png"
    assert res.headers["x-output-format"] == "PNG"
    assert res.headers["x-output-width"] == "40"
    assert res.headers["x-output-height"] == "30"
    assert res.headers["x-original-size"] == str(len(png_bytes()))
    assert res.headers["x-output-size"] == str(len(res.content))
    assert res.headers["cache-control"] == "no-store"
    assert res.headers["x-content-type-options"] == "nosniff"
    assert "filename*=UTF-8''" in res.headers["content-disposition"]
    assert Image.open(io.BytesIO(res.content)).mode == "RGBA"


def test_webp_with_quality_and_resize(client):
    res = upload(client, png_bytes(), target_format="WEBP", quality="60", max_width="20")
    assert res.status_code == 200
    assert res.headers["content-type"] == "image/webp"
    assert res.headers["x-output-format"] == "WEBP"
    assert res.headers["x-output-width"] == "20"
    assert res.headers["x-output-height"] == "15"
    out = Image.open(io.BytesIO(res.content))
    assert out.format == "WEBP" and out.size == (20, 15)


def test_avif_output(client):
    res = upload(client, png_bytes(), target_format="AVIF", quality="70")
    assert res.status_code == 200
    assert res.headers["content-type"] == "image/avif"
    assert Image.open(io.BytesIO(res.content)).format == "AVIF"


def test_filename_is_sanitized(client):
    res = upload(client, png_bytes(), name='../../evil"<script>.png')
    assert res.status_code == 200
    disposition = res.headers["content-disposition"]
    assert "<" not in disposition and ">" not in disposition
    assert 'filename="' in disposition and "filename*=UTF-8''" in disposition
    # 只有包裹 ASCII 兜底文件名的那一对引号，文件名里不能注入引号
    assert disposition.count('"') == 2
    assert "evil" in disposition and disposition.endswith(".png")


# ---------- 参数校验 ----------
def test_invalid_target_format(client):
    res = upload(client, png_bytes(), target_format="BMP")
    assert res.status_code == 400
    assert "不支持的目标格式" in res.json()["detail"]


@pytest.mark.parametrize("quality", ["0", "101", "abc"])
def test_invalid_quality(client, quality):
    assert upload(client, png_bytes(), quality=quality).status_code == 422


@pytest.mark.parametrize("width", ["8", "20000", "abc"])
def test_invalid_max_width(client, width):
    assert upload(client, png_bytes(), max_width=width).status_code == 422


# ---------- 错误输入 ----------
def test_non_image_upload_returns_415(client):
    res = upload(client, b"hello world", name="note.txt", mime="text/plain")
    assert res.status_code == 415
    detail = res.json()["detail"]
    assert "无法识别" in detail
    assert "BytesIO" not in detail, "错误信息不应泄露内部对象"


def test_animated_gif_returns_415(client):
    frames = [Image.new("RGB", (10, 10), c) for c in ("red", "blue")]
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
    res = upload(client, buf.getvalue(), name="anim.gif", mime="image/gif")
    assert res.status_code == 415
    assert "动图" in res.json()["detail"]


def test_empty_file_returns_400(client):
    res = upload(client, b"", name="empty.png")
    assert res.status_code == 400
    assert "空" in res.json()["detail"]


def test_file_too_large_returns_413(client, monkeypatch):
    monkeypatch.setattr(settings, "MAX_UPLOAD_MB", 1)
    big = png_bytes() + b"\x00" * (1024 * 1024 + 1)
    res = upload(client, big, name="big.png")
    assert res.status_code == 413
    assert "不能超过 1 MB" in res.json()["detail"]


def test_pixel_limit_returns_413(client, monkeypatch):
    monkeypatch.setattr(settings, "MAX_PIXELS", 1000)  # 40x30 = 1200 > 1000
    res = upload(client, png_bytes())
    assert res.status_code == 413
    assert "像素过大" in res.json()["detail"]


# ---------- 限流 ----------
def test_rate_limit_returns_429_with_retry_after(client, limited):
    data = png_bytes()
    assert upload(client, data).status_code == 200
    assert upload(client, data).status_code == 200

    res = upload(client, data)
    assert res.status_code == 429
    assert int(res.headers["retry-after"]) >= 1
    assert "请求过于频繁" in res.json()["detail"]

    # 限流按 IP + 时间窗计数，不会影响其他 IP 的测试数据
    assert res.headers["content-type"].startswith("application/json")
