"""部署入口：读取 PORT 环境变量并启动服务。

本地开发：  uvicorn app.main:app --reload
云端部署：  python server.py   （监听 $PORT + 0.0.0.0）
"""
import os

import uvicorn

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, log_level="info")
