@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

py -3 --version >nul 2>nul
if not errorlevel 1 (
  py -3 PCBridge.py
  goto end
)
python --version >nul 2>nul
if not errorlevel 1 (
  python PCBridge.py
  goto end
)

echo.
echo   파이썬이 아직 안 깔려 있어요.
echo   https://www.python.org/downloads/ 에서 Install Python을 눌러 주세요.
echo   설치 첫 화면에서 Add python.exe to PATH 를 꼭 체크하세요.
echo.
pause
exit /b 1

:end
if errorlevel 1 pause
