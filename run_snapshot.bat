@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
set "PY=python"
%PY% -c "import httpx" >nul 2>nul
if errorlevel 1 (
  py -3 -c "import httpx" >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)
%PY% engine\snapshot_odds.py
if errorlevel 1 (
  echo Snapshot failed.
  pause
  exit /b 1
)
%PY% engine\update_closing.py
echo Snapshot complete.
endlocal