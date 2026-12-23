"""商业化闭环测试：免费额度、402 升级提示、激活码解锁 Pro、错误码与方案差异。"""
import io
import json
import os
import re
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select, update

from app.activation import (
    PLAN_LIFETIME,
    PLAN_MONTHLY,
    generate_codes,
    normalize_code,
    quota_day,
    utcnow,
    verify_code,
)
from app.config import settings
from app.database import activated_ips, activation_codes, engine, usage
from app.main import app

ROOT = Path(__file__).resolve().parent.parent
CODE_RE = re.compile(r"^[A-HJ-NP-Z2-9]{4}(-[A-HJ-NP-Z2-9]{4}){2}$")


def png_bytes(size=(40, 30)) -> bytes:
    img = Image.new("RGB", size, (120, 80, 200))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def upload(client, data: bytes | None = None, name="photo.png", mime="image/png", **form):
    payload = png_bytes() if data is None else data
    return client.post("/images/process", files={"file": (name, payload, mime)}, data=form or None)


@contextmanager
def client_for(ip: str):
    """构造一个指定客户端 IP 的 TestClient，用于验证按 IP 隔离。"""
    with TestClient(app, client=(ip, 50000)) as test_client:
        yield test_client


# ---------- 激活码生成与校验 ----------
def test_generate_and_verify_codes():
    codes = generate_codes(3)
    assert len(codes) == 3 and len(set(codes)) == 3
    for code in codes:
        assert CODE_RE.match(code), code
        info = verify_code(code.lower().replace("-", " "))
        assert info is not None
        assert info.code == code
        assert info.plan == PLAN_LIFETIME
        assert info.status == "unused"
        assert info.expires_at is None
        assert info.used_by_ip is None

    assert verify_code("ABCD-EFGH-JKLM") is None
    assert verify_code("bad") is None
    assert normalize_code("  abcd-efgh jklm ") == "ABCD-EFGH-JKLM"
    assert normalize_code("abcd\u3000efgh\u3000jklm") == "ABCD-EFGH-JKLM"
    assert normalize_code("ABCD-EFGH-JKL0") is None  # 0 不在字符集里
    assert normalize_code("") is None

    with pytest.raises(ValueError):
        generate_codes(0)
    with pytest.raises(ValueError):
        generate_codes(1, plan="weekly")


def test_generate_codes_cli_json(tmp_path):
    env = {
        **os.environ,
        "DATABASE_URL": f"sqlite:///{(tmp_path / 'cli.db').as_posix()}",
    }
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "generate_codes.py"),
            "-n",
            "2",
            "--plan",
            "monthly",
            "--json",
        ],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["plan"] == PLAN_MONTHLY
    assert payload["count"] == 2
    assert payload["monthly_days"] == settings.PRO_MONTHLY_DAYS
    assert len(payload["codes"]) == 2
    for code in payload["codes"]:
        assert CODE_RE.match(code)


# ---------- 额度查询与免费额度 ----------
def test_usage_default_for_new_ip(client):
    res = client.get("/usage")
    assert res.status_code == 200
    data = res.json()
    assert data["plan"] == "free"
    assert data["is_pro"] is False
    assert data["unlimited"] is False
    assert data["free_daily_limit"] == settings.FREE_DAILY_LIMIT == 10
    assert data["used_today"] == 0
    assert data["remaining_today"] == 10
    assert 1 <= data["resets_in_seconds"] <= 86400
    assert data["pro"] == {
        "active": False,
        "plan": None,
        "plan_label": None,
        "activated_at": None,
        "expires_at": None,
    }
    limits = data["limits"]
    assert limits["batch_files"] == settings.FREE_BATCH_LIMIT == 3
    assert limits["free_batch_files"] == 3
    assert limits["pro_batch_files"] == 30
    assert limits["free_max_pixels"] == settings.MAX_PIXELS
    assert limits["pro_max_pixels"] == settings.PRO_MAX_PIXELS

    upgrade = data["upgrade"]
    assert upgrade["paypal_link"].startswith("https://www.paypal.com/")
    assert upgrade["paypal_lifetime_link"].startswith("https://www.paypal.com/")
    assert upgrade["monthly_price"] == "$4.99"
    assert upgrade["lifetime_price"] == "$29"
    assert any("无限张数" in item for item in upgrade["benefits"])
    assert "code" not in data["pro"], "不应向客户端暴露激活码"


def test_free_quota_exhausted_returns_402(client, monkeypatch):
    monkeypatch.setattr(settings, "FREE_DAILY_LIMIT", 2)
    data = png_bytes()

    r1 = upload(client, data)
    assert r1.status_code == 200
    assert r1.headers["x-plan"] == "free"
    assert r1.headers["x-quota-limit"] == "2"
    assert r1.headers["x-quota-used"] == "1"
    assert r1.headers["x-quota-remaining"] == "1"
    assert int(r1.headers["x-quota-reset"]) >= 1

    r2 = upload(client, data)
    assert r2.status_code == 200
    assert r2.headers["x-quota-used"] == "2"
    assert r2.headers["x-quota-remaining"] == "0"

    usage_data = client.get("/usage").json()
    assert usage_data["used_today"] == 2
    assert usage_data["remaining_today"] == 0

    r3 = upload(client, data)
    assert r3.status_code == 402
    assert r3.headers["x-plan"] == "free"
    assert r3.headers["x-quota-limit"] == "2"
    assert r3.headers["x-quota-used"] == "2"
    assert r3.headers["x-quota-remaining"] == "0"
    assert int(r3.headers["x-quota-reset"]) >= 1
    detail = r3.json()["detail"]
    assert "免费额度已用完" in detail and "升级 Pro" in detail

    # 被拒绝的请求不会继续增加计数
    assert client.get("/usage").json()["used_today"] == 2


def test_failed_processing_does_not_consume_quota(client, monkeypatch):
    monkeypatch.setattr(settings, "FREE_DAILY_LIMIT", 1)

    # 非图片 415
    assert upload(client, b"not an image", name="x.txt", mime="text/plain").status_code == 415
    # 空文件 400
    assert upload(client, b"", name="empty.png").status_code == 400
    # 损坏图片 400 / 415
    broken = upload(client, b"\x89PNG\r\n\x1a\n" + b"broken", name="broken.png")
    assert broken.status_code in (400, 415)
    # 像素过大 413
    monkeypatch.setattr(settings, "MAX_PIXELS", 1000)
    assert upload(client, png_bytes((40, 30))).status_code == 413
    assert client.get("/usage").json()["remaining_today"] == 1

    # 正常处理才消耗额度
    monkeypatch.setattr(settings, "MAX_PIXELS", 50_000_000)
    assert upload(client, png_bytes()).status_code == 200
    assert client.get("/usage").json()["remaining_today"] == 0
    assert upload(client, png_bytes()).status_code == 402


def test_quota_is_per_ip(client, monkeypatch):
    monkeypatch.setattr(settings, "FREE_DAILY_LIMIT", 1)
    assert upload(client, png_bytes()).status_code == 200
    assert upload(client, png_bytes()).status_code == 402

    with client_for("203.0.113.9") as other:
        assert other.get("/usage").json()["remaining_today"] == 1
        assert upload(other, png_bytes()).status_code == 200
        assert upload(other, png_bytes()).status_code == 402


def test_quota_day_uses_configured_offset(monkeypatch):
    monkeypatch.setattr(settings, "QUOTA_UTC_OFFSET_HOURS", 8)
    # UTC 15:59:30 = 北京时间 23:59:30，距离次日还有 30 秒
    day, resets = quota_day(datetime(2026, 12, 23, 15, 59, 30))
    assert day == "2026-12-23"
    assert resets == 30
    # UTC 16:00 = 北京时间次日 00:00
    day2, resets2 = quota_day(datetime(2026, 12, 23, 16, 0, 0))
    assert day2 == "2026-12-24"
    assert resets2 == 86400


def test_yesterdays_usage_does_not_count_and_is_cleaned(client, monkeypatch):
    monkeypatch.setattr(settings, "FREE_DAILY_LIMIT", 1)
    today, _ = quota_day()
    yesterday = (datetime.fromisoformat(today) - timedelta(days=1)).date().isoformat()
    with engine.begin() as conn:
        conn.execute(usage.insert().values(ip="testclient", date=yesterday, count=1))

    assert client.get("/usage").json()["used_today"] == 0
    assert upload(client, png_bytes()).status_code == 200
    with engine.connect() as conn:
        rows = conn.execute(select(usage).where(usage.c.ip == "testclient")).mappings().all()
    assert [row["date"] for row in rows] == [today]


# ---------- 激活与 Pro 权益 ----------
def test_activate_unlocks_pro_and_removes_quota(client, monkeypatch):
    monkeypatch.setattr(settings, "FREE_DAILY_LIMIT", 1)
    data = png_bytes()
    assert upload(client, data).status_code == 200
    assert upload(client, data).status_code == 402

    code = generate_codes(1, plan=PLAN_LIFETIME)[0]
    # 小写 + 去掉连字符也能识别
    res = client.post("/activate", json={"code": code.lower().replace("-", "")})
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["already_active"] is False

    usage_data = body["usage"]
    assert usage_data["is_pro"] is True
    assert usage_data["plan"] == "pro"
    assert usage_data["unlimited"] is True
    assert usage_data["remaining_today"] is None
    assert usage_data["used_today"] == 1  # 激活前免费处理过的 1 张仍如实返回
    assert usage_data["pro"]["active"] is True
    assert usage_data["pro"]["plan"] == PLAN_LIFETIME
    assert usage_data["pro"]["plan_label"] == "终身 Pro"
    assert usage_data["pro"]["expires_at"] is None
    assert usage_data["limits"]["batch_files"] == settings.PRO_BATCH_LIMIT == 30

    used_info = verify_code(code)
    assert used_info is not None and used_info.status == "used"
    assert used_info.used_by_ip == "testclient"

    # 无限处理：超过原免费额度仍可成功，且不再返回免费额度头
    for _ in range(3):
        r = upload(client, data)
        assert r.status_code == 200
        assert r.headers["x-plan"] == "pro"
        assert "x-quota-remaining" not in r.headers
    assert client.get("/usage").json()["is_pro"] is True

    # 同一 IP 重复提交激活码幂等，且不会消耗新码
    code2 = generate_codes(1)[0]
    again = client.post("/activate", json={"code": code2})
    assert again.status_code == 200
    assert again.json()["already_active"] is True
    unused = verify_code(code2)
    assert unused is not None and unused.status == "unused"


def test_code_is_single_use_across_ips(client):
    code = generate_codes(1)[0]
    with client_for("198.51.100.7") as first:
        res = first.post("/activate", json={"code": code})
        assert res.status_code == 200
        assert res.json()["usage"]["is_pro"] is True

    with client_for("198.51.100.8") as second:
        res = second.post("/activate", json={"code": code})
        assert res.status_code == 409
        assert "已被使用" in res.json()["detail"]
        assert second.get("/usage").json()["is_pro"] is False


@pytest.mark.parametrize("code", ["", "abc", "ABCD-EFGH-JKL", "ABCD-EFGH-JKLI", "ABCD-EFGH-JKL0"])
def test_invalid_code_format_rejected(client, code):
    res = client.post("/activate", json={"code": code})
    if not code:
        assert res.status_code == 422  # Pydantic min_length
    else:
        assert res.status_code == 400
        assert "格式" in res.json()["detail"]


def test_activate_requires_code_field(client):
    assert client.post("/activate", json={}).status_code == 422
    res = client.post("/activate", json={"code": "   "})
    assert res.status_code == 400
    assert "格式" in res.json()["detail"]


def test_nonexistent_code_rejected(client):
    res = client.post("/activate", json={"code": "ABCD-EFGH-JKLM"})
    assert res.status_code == 400
    assert "无效" in res.json()["detail"]
    assert client.get("/usage").json()["is_pro"] is False


def test_revoked_code_rejected(client):
    code = generate_codes(1)[0]
    with engine.begin() as conn:
        conn.execute(
            update(activation_codes)
            .where(activation_codes.c.code == code)
            .values(status="revoked")
        )
    res = client.post("/activate", json={"code": code})
    assert res.status_code == 400
    assert "失效" in res.json()["detail"]
    assert client.get("/usage").json()["is_pro"] is False


def test_expired_code_rejected(client):
    past = datetime.now(timezone.utc) - timedelta(minutes=1)
    code = generate_codes(1, expires_at=past)[0]
    res = client.post("/activate", json={"code": code})
    assert res.status_code == 400
    assert "过期" in res.json()["detail"]
    assert client.get("/usage").json()["is_pro"] is False


def test_monthly_activation_expires_back_to_free(client, monkeypatch):
    monkeypatch.setattr(settings, "FREE_DAILY_LIMIT", 1)
    monkeypatch.setattr(settings, "PRO_MONTHLY_DAYS", 30)

    code = generate_codes(1, plan=PLAN_MONTHLY)[0]
    res = client.post("/activate", json={"code": code})
    assert res.status_code == 200
    pro = res.json()["usage"]["pro"]
    assert pro["plan"] == PLAN_MONTHLY
    assert pro["plan_label"] == "月付 Pro"
    assert pro["expires_at"] is not None

    expires = datetime.fromisoformat(pro["expires_at"].replace("Z", "+00:00"))
    delta = expires - datetime.now(timezone.utc)
    assert timedelta(days=29, hours=23) < delta <= timedelta(days=30, minutes=1)

    # 模拟月付到期
    with engine.begin() as conn:
        conn.execute(
            update(activated_ips)
            .where(activated_ips.c.ip == "testclient")
            .values(expires_at=utcnow() - timedelta(seconds=1))
        )
    usage_data = client.get("/usage").json()
    assert usage_data["is_pro"] is False
    assert usage_data["plan"] == "free"
    assert usage_data["remaining_today"] == 1

    assert upload(client, png_bytes()).status_code == 200
    assert upload(client, png_bytes()).status_code == 402

    # 到期后可用新码重新激活
    code2 = generate_codes(1, plan=PLAN_LIFETIME)[0]
    res2 = client.post("/activate", json={"code": code2})
    assert res2.status_code == 200
    assert res2.json()["usage"]["pro"]["plan"] == PLAN_LIFETIME


def test_pro_pixel_limit_and_free_upgrade_hint(client, monkeypatch):
    monkeypatch.setattr(settings, "MAX_PIXELS", 1000)
    monkeypatch.setattr(settings, "PRO_MAX_PIXELS", 5000)
    monkeypatch.setattr(settings, "FREE_DAILY_LIMIT", 1)

    data = png_bytes((40, 30))  # 1200 像素
    res = upload(client, data)
    assert res.status_code == 413
    detail = res.json()["detail"]
    assert "像素过大" in detail
    assert "升级 Pro" in detail and "5000 像素" in detail
    assert client.get("/usage").json()["remaining_today"] == 1  # 失败已退还额度

    code = generate_codes(1)[0]
    assert client.post("/activate", json={"code": code}).status_code == 200

    ok = upload(client, data)
    assert ok.status_code == 200
    assert ok.headers["x-plan"] == "pro"

    too_big = png_bytes((80, 80))  # 6400 > 5000
    res2 = upload(client, too_big)
    assert res2.status_code == 413
    assert "最多支持 5000 像素" in res2.json()["detail"]
    assert "升级 Pro" not in res2.json()["detail"]


def test_activation_rate_limit_returns_429(client, monkeypatch):
    monkeypatch.setattr(settings, "ACTIVATION_RATE_LIMIT_PER_MINUTE", 2)
    for _ in range(2):
        assert client.post("/activate", json={"code": "bad"}).status_code == 400

    res = client.post("/activate", json={"code": "bad"})
    assert res.status_code == 429
    assert int(res.headers["retry-after"]) >= 1
    assert "激活尝试过于频繁" in res.json()["detail"]
