@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo   Open Smart-Factory 开发服务
echo ============================================================
echo.

if not exist ".venv\Scripts\python.exe" (
  echo [错误] 找不到 .venv\Scripts\python.exe
  echo.
  echo 这个虚拟环境是本机建的目录联接，指向 mes_demo\.venv。
  echo 如果 mes_demo 被删了或换了机器，需要重建：
  echo     python -m venv .venv
  echo     .venv\Scripts\pip install -r requirements.txt
  echo.
  pause
  exit /b 1
)

echo 访问地址： http://127.0.0.1:8000/
echo 演示账号： admin / admin123
echo.
echo 关闭这个窗口即停止服务。Ctrl+C 也可以。
echo ------------------------------------------------------------
echo.

.venv\Scripts\python.exe manage.py runserver 8000

echo.
echo 服务已停止。
pause
