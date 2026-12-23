"""FastAPI 应用入口。

启动流程（lifespan）：
    1. 初始化 SQLite（限流 / 每日额度 / 激活码 / Pro 激活表，幂等）
    2. 注册 API 路由（图片处理、额度查询、激活码兑换）
    3. 挂载前端静态页面（打开 http://127.0.0.1:8000/ 即网站首页）

启动命令：uvicorn app.main:app --reload
"""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from .config import settings
from .database import init_db
from .image_processor import SUPPORTED_FORMATS, is_avif_available, supported_input_labels
from .routers import account, api, images

# 前端静态资源目录（static/index.html 是网站首页）
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

# 单文件前端没有任何外部依赖，CSP 只放行同源资源与 blob:/data: 预览图
_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "img-src 'self' blob: data:; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self' 'unsafe-inline'; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)

# /docs、/redoc 由 FastAPI 自带页面提供，其 Swagger UI / ReDoc 静态资源来自 jsDelivr，
# 单独给文档页一条更宽松的 CSP，避免被首页的严格策略拦截成空白页
_DOCS_CSP = (
    "default-src 'self'; "
    "img-src 'self' data: https://fastapi.tiangolo.com https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "font-src 'self' data: https://cdn.jsdelivr.net https://fonts.gstatic.com; "
    "connect-src 'self'; "
    "frame-ancestors 'none'"
)
_DOCS_PATHS = {"/docs", "/redoc", "/docs/oauth2-redirect"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="图片压缩工具",
    description=(
        "免费在线图片压缩与格式转换：支持 JPG / PNG / WebP / AVIF，"
        "保留透明通道与色彩配置，可等比缩放；图片仅在内存中处理，不保存、不记录。"
        f"单文件最大 {settings.MAX_UPLOAD_MB}MB。\n\n"
        f"免费用户每个 IP 每天可处理 {settings.FREE_DAILY_LIMIT} 张；"
        "输入激活码解锁 Pro 后不限张数、支持更大像素与批量处理。"
    ),
    version="1.3.0",
    lifespan=lifespan,
)

app.include_router(images.router)
app.include_router(account.router)
app.include_router(api.router)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """给所有响应补上基础安全头；HTML 页面额外下发 CSP。"""
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("X-Frame-Options", "DENY")
    content_type = response.headers.get("content-type", "")
    if content_type.startswith("text/html"):
        policy = _DOCS_CSP if request.url.path in _DOCS_PATHS else _CONTENT_SECURITY_POLICY
        response.headers.setdefault("Content-Security-Policy", policy)
    return response


@app.get(
    "/health",
    tags=["运维"],
    summary="健康检查与能力探测",
    description=(
        "返回服务状态，以及当前环境真实可用的能力：AVIF 是否可编码（处理内置测试图探测）、"
        "输入 / 输出格式列表、智能压缩、Pro API、水印与压缩统计是否开启等，前端据此隐藏不可用选项。"
    ),
)
def health():
    avif = is_avif_available()
    return {
        "status": "ok",
        "version": app.version,
        "features": {
            "avif": avif,
            "smart_quality": True,
            "pro_api": True,
            "ico": "ICO" in supported_input_labels(),
            "watermark": True,
            "stats": settings.STATS_ENABLED,
        },
        "input_formats": supported_input_labels(),
        "output_formats": sorted(SUPPORTED_FORMATS if avif else SUPPORTED_FORMATS - {"AVIF"}),
    }


# 挂载前端页面（放在所有 API 路由之后，作为兜底，API 优先匹配）
app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
