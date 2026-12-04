@echo off
setlocal
cd /d "%~dp0"
title AI Agent launcher

REM Usage:
REM   start.bat          dev mode: backend + Vite dev server in two windows
REM   start.bat build    build the frontend, then serve everything on port 8000
REM   start.bat clean    delete frontend\node_modules, reinstall it, then start in dev mode
REM
REM Installs whatever is missing: venv, Python packages, Node.js, frontend packages.
REM The server runs under scripts\run_server.py, which also applies updates (Settings -> Updates).

set VENV_DIR=venv
set VENV_PYTHON=%VENV_DIR%\Scripts\python.exe

REM ---------- Python virtual environment ----------
if not exist "%VENV_PYTHON%" (
echo Virtual environment not found - creating it at %VENV_DIR% ...
where py >nul 2>nul
if errorlevel 1 (python -m venv "%VENV_DIR%") else (py -3 -m venv "%VENV_DIR%")
)
if not exist "%VENV_PYTHON%" (
echo ERROR: Could not create the virtual environment.
echo Install Python 3 from https://www.python.org and try again.
pause
exit /b 1
)

REM ---------- Guard against the old backend\git folder ----------
if exist "backend\git" (
echo ERROR: backend\git exists and breaks the GitPython import.
echo Delete or rename it - the code now lives in backend\vcs.
pause
exit /b 1
)

REM ---------- Python packages ----------
if exist "requirements.txt" (
echo Checking Python packages...
"%VENV_PYTHON%" -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
echo ERROR: Failed to install Python requirements!
pause
exit /b 1
)
)

REM ---------- Node.js ----------
where node >nul 2>nul
if errorlevel 1 (
where winget >nul 2>nul
if errorlevel 1 (
echo ERROR: Node.js not found. Install it from https://nodejs.org
echo and run start.bat again in a NEW window.
pause
exit /b 1
)
echo Node.js not found - installing it with winget...
winget install -e --id OpenJS.NodeJS.LTS --accept-package-agreements --accept-source-agreements
echo.
echo Node.js was installed. CLOSE this window and run start.bat again.
pause
exit /b 0
)

REM ---------- Frontend packages ----------
REM Install if vite is missing or package-lock.json is newer than the last install
set NEED_NPM=0
if /i "%~1"=="clean" (
echo Removing frontend\node_modules for a clean reinstall...
if exist "frontend\node_modules" rmdir /s /q "frontend\node_modules"
)
if not exist "frontend\node_modules\.bin\vite.cmd" set NEED_NPM=1
if "%NEED_NPM%"=="0" powershell -NoProfile -Command "try { if ((Get-Item 'frontend\package-lock.json' -EA Stop).LastWriteTime -gt (Get-Item 'frontend\node_modules\.package-lock.json' -EA Stop).LastWriteTime) { exit 1 } } catch { exit 1 }"
if "%NEED_NPM%"=="0" if errorlevel 1 set NEED_NPM=1

if "%NEED_NPM%"=="1" (
echo Installing frontend packages - this can take a few minutes...
pushd frontend
call npm install --no-audit --no-fund
if errorlevel 1 (
echo ERROR: npm install failed!
popd
pause
exit /b 1
)
popd
)

if /i "%~1"=="build" goto build

:dev
echo Starting backend...
start "AI Agent - Backend" cmd /k ""%VENV_PYTHON%" scripts\run_server.py"

echo Waiting for the backend to accept connections...
powershell -NoProfile -Command "$ok=$false; for($i=0;$i -lt 90;$i++){ try { Invoke-WebRequest 'http://127.0.0.1:8000/openapi.json' -UseBasicParsing -TimeoutSec 2 | Out-Null; $ok=$true; break } catch { Start-Sleep 1 } }; if($ok){exit 0}else{exit 1}"
if errorlevel 1 (
echo WARNING: the backend did not respond within 90 seconds.
echo Check the Backend window for errors.
)

echo Starting frontend...
start "AI Agent - Frontend" /d "%~dp0frontend" cmd /k npm run dev
timeout /t 4 /nobreak >nul
start "" http://localhost:5173

echo.
echo ==============================
echo   Web UI:   http://localhost:5173
echo   Backend:  http://127.0.0.1:8000
echo   API docs: http://127.0.0.1:8000/docs
echo ==============================
echo Close the Backend and Frontend windows to stop everything.
echo This window closes automatically.
timeout /t 8 >nul
exit /b 0

:build
echo Building frontend...
pushd frontend
call npm run build
if errorlevel 1 (
echo ERROR: frontend build failed!
popd
pause
exit /b 1
)
popd

REM Open the browser a few seconds after the server starts
start "" /min powershell -NoProfile -Command "for($i=0;$i -lt 90;$i++){ try { Invoke-WebRequest 'http://127.0.0.1:8000/openapi.json' -UseBasicParsing -TimeoutSec 2 | Out-Null; break } catch { Start-Sleep 1 } }; Start-Process 'http://127.0.0.1:8000'"

echo Starting backend on http://127.0.0.1:8000 - close this window to stop.
"%VENV_PYTHON%" scripts\run_server.py

pause
