"""FastAPI 应用入口。

启动流程（lifespan）：
    1. 建表 + 写种子数据（幂等）
    2. 注册 API 路由
    3. 挂载前端静态页面（打开 http://127.0.0.1:8000/ 即网站首页）

启动命令：uvicorn app.main:app --reload
"""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from .routers import auth, billing, images, subscriptions, tenants
from .seed import init_db

# 前端静态资源目录（static/index.html 是网站首页）
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="SaaS 订阅制 MVP 演示",
    description="多租户 + RBAC + 订阅计费 + 配额 的最小可运行闭环",
    version="0.1.0",
    lifespan=lifespan,
)

app.include_router(auth.router)
app.include_router(tenants.router)
app.include_router(subscriptions.router)
app.include_router(billing.router)
app.include_router(images.router)


@app.get("/health")
def health():
    return {"status": "ok"}


# 挂载前端页面（放在所有 API 路由之后，作为兜底，API 优先匹配）
app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
