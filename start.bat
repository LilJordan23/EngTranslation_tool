@echo off
rem ===========================================================================
rem  SciTrans portable launcher (Windows, no installer required)
rem
rem  What it does on a fresh machine:
rem    1. picks a Python interpreter (local .venv > system python)
rem    2. bootstraps backend deps into .venv when they are missing
rem    3. builds frontend\dist when the web UI has not been built yet
rem    4. starts uvicorn and opens the browser
rem
rem  Everything (workspace, jobs.db, settings.json) stays inside this folder,
rem  so the whole directory can be copied to another machine as-is.
rem ===========================================================================
setlocal
chcp 65001 >nul 2>&1
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
cd /d "%~dp0"

set "HOST=localhost"
set "PORT=8000"
set "OPEN_BROWSER=1"

echo ============================================================
echo  SciTrans - portable launcher
echo  folder : %CD%
echo  url    : http://%HOST%:%PORT%
echo ============================================================

rem --- 1/4 interpreter --------------------------------------------------------
set "PY="
if exist ".venv\Scripts\python.exe" (
  set "PY=%CD%\.venv\Scripts\python.exe"
  echo [1/4] python  : .venv ^(portable^)
  goto :deps_ok
)

rem `py -3` is deliberately avoided: a stale launcher entry can point at a
rem missing interpreter and fail before we ever see a version string.
where python >nul 2>&1
if errorlevel 1 goto :no_python

python -c "import fastapi, fitz, uvicorn, httpx, pydantic, multipart" >nul 2>&1
if errorlevel 1 goto :make_venv

set "PY=python"
echo [1/4] python  : system interpreter, deps already present
goto :deps_ok

:make_venv
echo [1/4] python  : deps missing, creating .venv ...
python -m venv .venv
if errorlevel 1 goto :venv_failed
set "PY=%CD%\.venv\Scripts\python.exe"
"%PY%" -m pip install --upgrade pip
"%PY%" -m pip install -r backend\requirements.txt
if errorlevel 1 goto :pip_failed
echo       .venv ready

:deps_ok

rem --- 2/4 frontend bundle ----------------------------------------------------
if exist "frontend\dist\index.html" (
  echo [2/4] frontend: frontend\dist ready
  goto :ui_ok
)

where npm >nul 2>&1
if errorlevel 1 goto :no_npm

echo [2/4] frontend: dist missing, running npm ci + npm run build ...
pushd frontend
call npm ci
if errorlevel 1 goto :npm_failed
call npm run build
if errorlevel 1 goto :npm_failed
popd
echo       frontend built

:ui_ok

rem --- 3/4 port pre-flight ---------------------------------------------------
rem Two very different situations both look like "port already in use":
rem   * our own previous instance is still running  -> just open the browser
rem   * some unrelated program owns the port        -> tell the user how to free it
rem Starting a second SciTrans would make two processes share one jobs.db,
rem so we never blindly fall back to another port here.
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 'http://%HOST%:%PORT%/api/health'; if ($r.Content -like '*api_key_configured*') { exit 10 } else { exit 11 } } catch { exit 0 }"
if errorlevel 11 goto :port_busy
if errorlevel 10 goto :already_running

rem --- 4/4 start server, then open the browser -------------------------------
echo [3/4] server  : uvicorn app.main:app on %HOST%:%PORT%
echo [4/4] browser : opening shortly - press Ctrl+C in this window to stop
echo ------------------------------------------------------------

if "%OPEN_BROWSER%"=="1" start "" powershell -NoProfile -WindowStyle Hidden -Command "Start-Sleep -Seconds 4; Start-Process 'http://%HOST%:%PORT%/'"

cd backend
"%PY%" -m uvicorn app.main:app --host %HOST% --port %PORT%
echo.
echo [SciTrans] server stopped (exit code %ERRORLEVEL%).
pause
exit /b 0

rem --- error paths ------------------------------------------------------------
:no_python
echo [ERROR] Python not found in PATH. Install Python 3.10+ first:
echo         https://www.python.org/downloads/
pause
exit /b 1

:venv_failed
echo [ERROR] Could not create .venv ^(python -m venv failed^).
pause
exit /b 1

:pip_failed
echo [ERROR] pip install failed. Check network / proxy, then re-run start.bat.
pause
exit /b 1

:npm_failed
popd
echo [ERROR] frontend build failed.
echo         Run manually: cd frontend ^&^& npm ci ^&^& npm run build
pause
exit /b 1

:no_npm
echo [WARN] Node.js/npm not found and frontend\dist is missing.
echo        The API will start, but there is no web UI yet.
echo        Install Node.js 18+, then run: cd frontend ^&^& npm ci ^&^& npm run build
set "OPEN_BROWSER=0"
goto :ui_ok

:already_running
echo [3/4] server  : SciTrans is ALREADY running on http://%HOST%:%PORT%/ - reusing it
start "" "http://%HOST%:%PORT%/"
exit /b 0

:port_busy
echo [ERROR] port %PORT% is taken by a different program.
echo         See who owns it : netstat -ano ^| findstr :%PORT%
echo         Free it         : taskkill /PID ^<pid^> /F
echo         Or change PORT at the top of this file, then re-run start.bat.
pause
exit /b 1
