@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

rem Prefer the interpreter that already has httpx installed.
set "PY=python"
%PY% -c "import httpx" >nul 2>nul
if errorlevel 1 (
  py -3 -c "import httpx" >nul 2>nul
  if not errorlevel 1 set "PY=py -3"
)

echo.
echo ============================================================
echo  footballskill local update
echo ============================================================
%PY% run_local.py %*
if errorlevel 1 (
  echo.
  echo Update failed. See error above.
  pause
  exit /b 1
)

echo.
echo Done. Press any key to close.
pause >nul
endlocal