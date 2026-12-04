@echo off
rem Double-click this file to install (first time) and start the Araknis Network Diagnostic.
cd /d "%~dp0"
set PY=
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul && set PY=py -3
if not defined PY (
  python -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>nul && set PY=python
)
if not defined PY (
  echo Python 3 isn't installed on this computer ^(version 3.8 or newer is needed^).
  echo.
  echo 1. Download the Windows installer from https://www.python.org/downloads/windows/
  echo 2. Run it. On the first screen TICK "Add python.exe to PATH", then Install Now.
  echo 3. Double-click this file again.
  echo.
  start "" "https://www.python.org/downloads/windows/"
  pause
  exit /b 1
)
%PY% installer\bootstrap.py %*
echo.
pause
