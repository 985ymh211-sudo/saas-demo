"""P1 测试：智能压缩、AVIF 探测、开发者 API（API Key 鉴权）、ICO 输入。"""
import base64
import io

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.activation import generate_codes
from app.config import settings
from app.main import app


@pytest.fixture(autouse=True)
def _reset_limits(monkeypatch):
    """API 限流默认关闭；个别用例里单独打开。"""
    monkeypatch.setattr(settings, "API_RATE_LIMIT_PER_MINUTE", 0)
    yield


# ---------- 测试图片 ----------
def noisy_png(size=(160, 160), seed=0) -> bytes:
    import random

    if isinstance(size, int):
        size = (size, size)
    rnd = random.Random(seed)
    img = Image.new("RGB", size)
    px = img.load()
    for x in range(size[0]):
        for y in range(size[1]):
            px[x, y] = (rnd.randrange(256), rnd.randrange(256), rnd.randrange(256))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def simple_png(size=(64, 64), mode="RGBA") -> bytes:
    img = Image.new(mode, size, (0, 0, 0, 0) if mode == "RGBA" else (120, 80, 200))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


# ---------- 智能压缩（引擎级）----------
def test_auto_quality_picks_lower_quality_for_small_target():
    from app.image_processor import process_image

    data = noisy_png()
    fixed_low = process_image(data, "WEBP", 30)
    fixed_high = process_image(data, "WEBP", 90)
    assert len(fixed_low.data) < len(fixed_high.data)

    # 目标取在两者之间：自动模式应找到满足体积的某个中间质量，且不高于 90
    target = (len(fixed_low.data) + len(fixed_high.data)) // 2
    result = process_image(data, "WEBP", 80, quality_mode="auto", target_kb=target)
    assert result.auto_quality is True
    assert result.target_met is True
    assert len(result.data) <= target * 1024
    assert 30 <= result.quality <= 90


def test_auto_quality_without_target_uses_ceiling():
    from app.image_processor import process_image

    result = process_image(simple_png(), "WEBP", 80, quality_mode="auto")
    assert result.auto_quality is True
    assert result.quality == settings.AUTO_QUALITY_CEIL
    assert result.target_met is None


def test_auto_quality_target_too_small_reports_not_met():
    from app.image_processor import process_image

    data = noisy_png()
    result = process_image(data, "JPEG", 80, quality_mode="auto", target_kb=1)
    assert result.auto_quality is True
    assert result.target_met is False
    assert result.quality == settings.AUTO_QUALITY_FLOOR
    assert "目标" in result.note


def test_auto_quality_switches_png_to_webp_when_target_too_small():
    from app.image_processor import process_image

    data = noisy_png()
    # PNG 无损无法压到 5KB，应自动改用 WebP
    result = process_image(data, "PNG", 80, quality_mode="auto", target_kb=5)
    assert result.format == "WEBP"
    assert result.auto_quality is True
    assert result.note and "WebP" in result.note


def test_target_kb_implies_auto_mode_even_with_fixed_mode():
    from app.image_processor import process_image

    result = process_image(simple_png(), "WEBP", 80, quality_mode="fixed", target_kb=64)
    assert result.auto_quality is True


def test_auto_quality_removes_exif_like_fixed_mode():
    from app.image_processor import process_image

    exif = Image.Exif()
    exif[274] = 6
    buf = io.BytesIO()
    img = Image.new("RGB", (60, 20), (0, 128, 255))
    img.save(buf, "JPEG", quality=95, exif=exif)
    result = process_image(buf.getvalue(), "JPEG", 80, quality_mode="auto")
    out = Image.open(io.BytesIO(result.data))
    assert len(out.getexif()) == 0


# ---------- AVIF 探测 ----------
def test_health_reports_avif_feature(client):
    data = client.get("/health").json()
    assert data["features"]["avif"] is True
    assert "AVIF" in data["output_formats"]


def test_avif_probe_returns_true_when_available():
    from app.image_processor import is_avif_available

    assert is_avif_available() is True


# ---------- 开发者 API ----------
def _pro_client(ip="10.9.0.1"):
    """创建一个已激活 Pro、并生成好 API Key 的客户端。"""
    code = generate_codes(1, plan="lifetime")[0]
    test_client = TestClient(app, client=(ip, 50000))
    res = test_client.post("/activate", json={"code": code})
    assert res.status_code == 200, res.text
    key_res = test_client.post("/api/keys", json={"rotate": False})
    assert key_res.status_code == 200, key_res.text
    return test_client, key_res.json()["api_key"]


def test_api_compress_requires_key(client):
    res = client.post(
        "/api/v1/compress",
        json={"image": base64.b64encode(simple_png()).decode()},
    )
    assert res.status_code == 401
    assert "API Key" in res.json()["detail"]


def test_api_key_requires_pro(client):
    res = client.post("/api/keys", json={"rotate": False})
    assert res.status_code == 403
    res = client.get("/api/keys")
    assert res.status_code == 403


def test_api_key_lifecycle_and_compress_json():
    test_client, api_key = _pro_client()

    # 查看 Key 状态
    status = test_client.get("/api/keys").json()
    assert status["api_key"]["exists"] is True
    assert status["api_key"]["prefix"].startswith("ik_")

    # 已存在 Key 时再次生成默认拒绝
    assert test_client.post("/api/keys", json={"rotate": False}).status_code == 409

    # 未轮换时，旧 Key 仍可用
    headers = {"Authorization": f"Bearer {api_key}"}
    res = test_client.post(
        "/api/v1/compress",
        headers=headers,
        json={
            "image": base64.b64encode(noisy_png(96)).decode(),
            "target_format": "WEBP",
            "quality_mode": "auto",
            "target_kb": 20,
        },
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["ok"] is True
    assert body["format"] == "WEBP"
    assert body["auto_quality"] is True
    assert body["target_met"] is True
    assert body["output_size"] <= 20 * 1024
    assert base64.b64decode(body["data"]).startswith(b"RIFF")

    # 轮换后旧 Key 立即失效
    rotated = test_client.post("/api/keys", json={"rotate": True})
    assert rotated.status_code == 200
    new_key = rotated.json()["api_key"]
    assert new_key != api_key
    old_res = test_client.post(
        "/api/v1/compress",
        headers=headers,
        json={"image": base64.b64encode(simple_png()).decode()},
    )
    assert old_res.status_code == 401
    # 新 Key 可用
    new_headers = {"X-API-Key": new_key}
    assert test_client.post(
        "/api/v1/compress",
        headers=new_headers,
        json={"image": base64.b64encode(simple_png()).decode()},
    ).status_code == 200


def test_api_compress_multipart_binary():
    test_client, api_key = _pro_client("10.9.0.2")
    res = test_client.post(
        "/api/v1/compress",
        headers={"Authorization": f"Bearer {api_key}"},
        files={"file": ("a.png", simple_png(), "image/png")},
        data={"target_format": "WEBP", "response_format": "binary"},
    )
    assert res.status_code == 200
    assert res.headers["content-type"] == "image/webp"
    assert Image.open(io.BytesIO(res.content)).format == "WEBP"


def test_api_compress_rejects_invalid_base64_and_bad_format():
    test_client, api_key = _pro_client("10.9.0.3")
    headers = {"Authorization": f"Bearer {api_key}"}
    res = test_client.post("/api/v1/compress", headers=headers, json={"image": "not-base64!!!"})
    assert res.status_code in (400, 415)
    res = test_client.post(
        "/api/v1/compress",
        headers=headers,
        json={"image": base64.b64encode(simple_png()).decode(), "target_format": "BMP"},
    )
    assert res.status_code == 400


def test_api_key_revoked_immediately(client):
    test_client, api_key = _pro_client("10.9.0.4")
    headers = {"Authorization": f"Bearer {api_key}"}
    assert test_client.delete("/api/keys").status_code == 200
    res = test_client.post(
        "/api/v1/compress",
        headers=headers,
        json={"image": base64.b64encode(simple_png()).decode()},
    )
    assert res.status_code == 401


def test_api_expired_pro_invalidates_key(monkeypatch):
    """月付 Pro 到期后，API Key 自动失效。"""
    from datetime import datetime, timedelta

    from app.database import activated_ips, engine
    from sqlalchemy import update

    test_client, api_key = _pro_client("10.9.0.5")
    headers = {"Authorization": f"Bearer {api_key}"}
    assert test_client.post(
        "/api/v1/compress",
        headers=headers,
        json={"image": base64.b64encode(simple_png()).decode()},
    ).status_code == 200

    past = datetime.utcnow() - timedelta(days=1)
    with engine.begin() as conn:
        conn.execute(update(activated_ips).where(activated_ips.c.ip == "10.9.0.5").values(expires_at=past))

    res = test_client.post(
        "/api/v1/compress",
        headers=headers,
        json={"image": base64.b64encode(simple_png()).decode()},
    )
    assert res.status_code == 401


def test_api_rate_limit(monkeypatch):
    test_client, api_key = _pro_client("10.9.0.6")
    monkeypatch.setattr(settings, "API_RATE_LIMIT_PER_MINUTE", 1)
    headers = {"Authorization": f"Bearer {api_key}"}
    payload = {"image": base64.b64encode(simple_png()).decode()}
    assert test_client.post("/api/v1/compress", headers=headers, json=payload).status_code == 200
    res = test_client.post("/api/v1/compress", headers=headers, json=payload)
    assert res.status_code == 429
    assert int(res.headers["retry-after"]) >= 1


def test_api_disabled_returns_503(monkeypatch):
    test_client, api_key = _pro_client("10.9.0.7")
    monkeypatch.setattr(settings, "API_ENABLED", False)
    res = test_client.post(
        "/api/v1/compress",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"image": base64.b64encode(simple_png()).decode()},
    )
    assert res.status_code == 503


def test_usage_payload_exposes_api_key_state():
    test_client, api_key = _pro_client("10.9.0.8")
    usage = test_client.get("/usage").json()
    assert usage["api"]["enabled"] is True
    assert usage["api"]["has_key"] is True
    assert usage["api"]["key_prefix"].startswith("ik_")
    assert usage["limits"]["max_target_kb"] == settings.MAX_TARGET_KB


def test_api_compress_handles_ico_input():
    test_client, api_key = _pro_client("10.9.0.9")
    buf = io.BytesIO()
    Image.new("RGBA", (32, 32), (10, 20, 30, 200)).save(buf, "ICO", sizes=[(16, 16), (32, 32)])
    res = test_client.post(
        "/api/v1/compress",
        headers={"Authorization": f"Bearer {api_key}"},
        json={"image": base64.b64encode(buf.getvalue()).decode(), "target_format": "PNG"},
    )
    assert res.status_code == 200
    assert res.json()["format"] == "PNG"
