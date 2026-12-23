"""pytest 公共配置：在导入 app 之前把环境变量指向独立的测试数据库。"""
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 测试用独立 SQLite，避免污染本地 data.db
_TMP_DIR = tempfile.mkdtemp(prefix="image-tool-test-")
os.environ["DATABASE_URL"] = f"sqlite:///{Path(_TMP_DIR, 'test.db').as_posix()}"
os.environ["RATE_LIMIT_PER_MINUTE"] = "0"  # 默认关闭限流；限流用例里单独打开

from fastapi.testclient import TestClient  # noqa: E402

from app.config import settings  # noqa: E402
from app.database import engine, rate_limits  # noqa: E402
from app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def _clean_rate_limits():
    """每个用例开始前清空限流表，保证用例之间互不影响。"""
    with engine.begin() as conn:
        conn.execute(rate_limits.delete())
    yield


@pytest.fixture
def limited(monkeypatch):
    """把每分钟限额调小，便于测试 429。"""
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MINUTE", 2)
    return settings
