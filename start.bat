@echo off
cd /d "%~dp0"
echo ============================================
echo   SaaS demo server is starting...
echo   Open http://127.0.0.1:8000/ in your browser
echo   Keep this window open while using the site.
echo   (Close this window to stop the server.)
echo ============================================
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
