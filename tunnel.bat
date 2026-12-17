@echo off
cd /d "%~dp0"
echo ==================================================
echo  Step 1/2: starting backend server (port 8000)
echo  Step 2/2: starting cloudflared tunnel
echo.
echo  A login link will appear below in a moment.
echo  Copy it into your browser and authorize Cloudflare.
echo  After authorizing, a "trycloudflare.com" URL appears.
echo ==================================================
start "saas-server" /min .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
ping -n 3 127.0.0.1 >nul
cloudflared tunnel --url http://localhost:8000
