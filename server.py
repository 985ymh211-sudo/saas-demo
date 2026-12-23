"""部署入口：读取环境变量并启动服务。

本地开发：  uvicorn app.main:app --reload
云端部署：  python server.py   （监听 $PORT + 0.0.0.0，默认 2 个 worker）

说明：图片处理是 CPU 密集任务，多 worker 能避免单进程被一张大图拖住；
      位于 cloudflared / Nginx 之后时，proxy_headers 让限流能拿到真实客户端 IP。
"""
import os

import uvicorn

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    workers = int(os.environ.get("WEB_CONCURRENCY", "2"))
    uvicorn.run(
        "app.main:app",
        host="0.0.0.0",
        port=port,
        workers=workers,
        log_level=os.environ.get("LOG_LEVEL", "info"),
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )
