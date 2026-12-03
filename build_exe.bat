@echo off
rem ===========================================================================
rem  SciTrans - build the portable Windows single-file exe
rem
rem  Output : build\dist\SciTrans.exe
rem           (copy that one file to any Windows machine and double-click it)
rem
rem  What it does:
rem    1. creates / reuses a local .venv-build interpreter
rem    2. installs backend deps + PyInstaller into that interpreter
rem    3. refuses to build when frontend\dist has not been built yet
rem    4. runs PyInstaller with packaging\scitrans.spec
rem    5. drops .env.example next to the exe
rem
rem  Everything runs inside .venv-build on purpose: the system interpreter often
rem  has a non-writable site-packages (WinError 5) and cannot install PyInstaller.
rem
rem  The exe ships bytecode only: the app source lives inside the PYZ archive
rem  embedded in the exe, and no .py file is copied into the release folder.
rem
rem  Single file costs one thing: the first start unpacks the bundle into a temp
rem  folder, so it takes a few seconds longer than the old onedir build did.
rem  workspace\ (uploads / outputs / jobs.db / settings.json) is created next to
rem  the exe at first run, never inside that temp folder.
rem ===========================================================================
setlocal
chcp 65001 >nul 2>&1
cd /d "%~dp0"

set "VENV=.venv-build"
set "RELEASE=build\dist"

echo ============================================================
echo  SciTrans - build portable single-file exe
echo  folder : %CD%
echo ============================================================

rem --- 1/5 interpreter --------------------------------------------------------
if exist "%VENV%\Scripts\python.exe" goto :have_venv

where python >nul 2>&1
if errorlevel 1 goto :no_python

echo [1/5] venv    : creating %VENV% ...
python -m venv "%VENV%"
if errorlevel 1 goto :no_python

:have_venv
set "PY=%CD%\%VENV%\Scripts\python.exe"
echo [1/5] python  : %PY%

rem --- 2/5 dependencies -------------------------------------------------------
"%PY%" -c "import fastapi, fitz, uvicorn, httpx, pydantic, multipart, rapidocr, onnxruntime" >nul 2>&1
if not errorlevel 1 goto :have_deps

echo [2/5] deps    : installing backend\requirements.txt (first run, a few minutes) ...
"%PY%" -m pip install --no-input --upgrade pip
"%PY%" -m pip install --no-input -r backend\requirements.txt
if errorlevel 1 goto :pip_failed

:have_deps
"%PY%" -c "import PyInstaller" >nul 2>&1
if not errorlevel 1 goto :have_pyinstaller

echo [2/5] packer  : installing pyinstaller ...
"%PY%" -m pip install --no-input "pyinstaller>=6.6"
if errorlevel 1 goto :pip_failed

:have_pyinstaller
echo [2/5] deps    : ready

rem --- 3/5 frontend bundle ----------------------------------------------------
if not exist "frontend\dist\index.html" goto :no_dist
echo [3/5] frontend: frontend\dist ready

rem --- 4/5 build --------------------------------------------------------------
echo [4/5] packer  : running PyInstaller (this takes a few minutes) ...
"%PY%" -m PyInstaller --noconfirm --clean --distpath build\dist --workpath build\work packaging\scitrans.spec
if errorlevel 1 goto :build_failed

rem --- 5/5 release files ------------------------------------------------------
if not exist "%RELEASE%\SciTrans.exe" goto :build_failed
copy /y ".env.example" "%RELEASE%\.env.example" >nul
rem Keep the existing release workspace and its settings untouched. Only ship the
rem single exe and the explicitly reviewed source/notice files; never copy a local
rem glossary or the workspace directory into a public release.

echo.
echo [5/5] done    : %CD%\%RELEASE%\SciTrans.exe
echo        ship   : copy SciTrans.exe, then double-click it
echo        data   : workspace\ (uploads / outputs / jobs.db / settings.json) is created next to the exe
echo        key    : not bundled - fill API Key again on the target machine
pause
exit /b 0

rem --- error paths ------------------------------------------------------------
:no_python
echo [ERROR] Python not found in PATH. Install Python 3.10+ first.
pause
exit /b 1

:pip_failed
echo [ERROR] pip install failed. Check network / proxy, then re-run.
pause
exit /b 1

:no_dist
echo [ERROR] frontend\dist\index.html not found - the exe would have no UI.
echo         Run: cd frontend ^&^& npm ci ^&^& npm run build
pause
exit /b 1

:build_failed
echo [ERROR] PyInstaller failed. See the log above (build\work\*.log).
pause
exit /b 1
