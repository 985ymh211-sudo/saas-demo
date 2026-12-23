@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ==================================================
echo  第 1 步：启动图片压缩工具后端（端口 8000）
echo  第 2 步：启动 cloudflared 内网穿透
echo.
echo  稍后会显示一个登录链接，复制到浏览器授权。
echo  授权后会出现一个 trycloudflare.com 公网地址。
echo  注意：公网地址任何拿到的人都能访问，用完请关掉本窗口。
echo ==================================================
start "image-tool-server" /min .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --proxy-headers
ping -n 3 127.0.0.1 >nul
cloudflared tunnel --url http://localhost:8000
