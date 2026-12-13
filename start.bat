@echo off
cd /d "%~dp0"
set PY=
py --version >nul 2>&1 && set PY=py
if not defined PY python --version >nul 2>&1 && set PY=python
if not defined PY (
  echo Python is not installed.
  echo A download page will open. Install Python, tick "Add python.exe to PATH",
  echo then double-click start.bat again.
  start https://www.python.org/downloads/windows/
  pause
  exit /b 1
)
%PY% -m pip install -r requirements.txt
if errorlevel 1 (
  echo Could not install the required parts. Check your internet connection.
  pause
  exit /b 1
)
start "" cmd /c "timeout /t 3 >nul & start http://127.0.0.1:5000"
%PY% app.py
pause
