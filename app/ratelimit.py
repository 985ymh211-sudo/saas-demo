"""按 IP 的固定时间窗限流（FastAPI 依赖注入）。

说明：
- 依赖是同步函数，FastAPI 会自动放到线程池执行，不阻塞事件循环。
- 位于 cloudflared / Nginx 之后时，需让 uvicorn 信任代理头（见 server.py 的 proxy_headers），
  这样 request.client.host 才是真实客户端 IP。
- RATE_LIMIT_PER_MINUTE=0 时关闭限流（本地调试 / 测试用）。
"""
import time

from fastapi import HTTPException, Request, status

from .config import settings
from .database import hit_rate_limit

WINDOW_SECONDS = 60


def _client_ip(request: Request) -> str:
    if request.client and request.client.host:
        return request.client.host[:64]
    return "unknown"


def rate_limit(request: Request) -> None:
    limit = settings.RATE_LIMIT_PER_MINUTE
    if limit <= 0:
        return

    now = int(time.time())
    window_start = now - (now % WINDOW_SECONDS)
    exceeded, _remaining = hit_rate_limit(_client_ip(request), window_start, limit)
    if exceeded:
        retry_after = WINDOW_SECONDS - (now % WINDOW_SECONDS)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"请求过于频繁（每分钟最多 {limit} 次），请 {retry_after} 秒后再试",
            headers={"Retry-After": str(retry_after)},
        )
