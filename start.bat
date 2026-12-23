@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   图片压缩工具 正在启动...
echo   启动后打开 http://127.0.0.1:8000/
echo   使用期间请保持本窗口开启（关闭即停止服务）
echo ============================================
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
