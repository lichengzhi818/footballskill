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
  echo Snapshot warning: Sporttery snapshot failed; smart-money will use current odds.csv.
)
%PY% engine\smart_money.py --snapshot --signals
%PY% engine\clv_analyzer.py
%PY% engine\update_closing.py
echo Snapshot complete.
endlocal