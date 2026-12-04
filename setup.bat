@echo off
setlocal EnableDelayedExpansion
cls

REM Always run from the project root (the folder this file is in)
cd /d "%~dp0"

echo ==============================
echo   Starting update process...
echo ==============================

REM Path to venv python
set VENV_PYTHON=venv\Scripts\python.exe

REM Check if venv exists
if not exist "%VENV_PYTHON%" (
echo ERROR: Virtual environment not found^^!
echo Expected at: %VENV_PYTHON%
pause
exit /b 1
)

echo.
echo Using Python from venv:
"%VENV_PYTHON%" --version

echo.
echo Updating Relay...
set GIT_FAILED=0
for /f "delims=" %%B in ('git branch --show-current') do set "CUR_BRANCH=%%B"
if /i "%CUR_BRANCH%"=="dev" (
echo Developer checkout ^(dev branch^): pulling the latest dev code.
git pull
if errorlevel 1 set GIT_FAILED=1
) else (
if /i not "%CUR_BRANCH%"=="release" (
echo Switching this installation to the update channel ^(release branch^)...
git fetch origin release
if errorlevel 1 set GIT_FAILED=1
if "!GIT_FAILED!"=="0" git checkout release
if errorlevel 1 set GIT_FAILED=1
)
if "!GIT_FAILED!"=="0" (
REM Verified update: checks the SHA and every file hash, backs up the configuration, rolls back on failure
"%VENV_PYTHON%" scripts\relay_update.py --apply
if errorlevel 1 set GIT_FAILED=1
)
)
if "!GIT_FAILED!"=="1" (
echo WARNING: updating from Git failed - continuing with the current code.
)

REM Guard: a folder named backend\git would shadow the GitPython library
if exist "backend\git" (
echo.
echo WARNING: backend\git exists and will break the GitPython import.
echo Delete or rename it - the code now lives in backend\vcs.
)

echo.
echo Upgrading pip...
"%VENV_PYTHON%" -m pip install --upgrade pip

echo.
echo Installing requirements...
"%VENV_PYTHON%" -m pip install -r requirements.txt
if errorlevel 1 (
echo ERROR: Failed to install requirements^^!
pause
exit /b 1
)

echo.
echo ==============================
if "%GIT_FAILED%"=="1" (
echo   Requirements updated, but git pull failed.
) else (
echo   Update completed successfully^^!
)
echo ==============================

pause
