@echo off
setlocal
cd /d "%~dp0"
REM Usage: reset.bat [--dry-run] [--yes] [--keep-keys] [--logs]  (default = FULL reset incl. API keys)
REM Close the start.bat window (backend) before running this.
set VENV_PYTHON=..\general_purpose_venv\Scripts\python.exe
if exist "%VENV_PYTHON%" (
"%VENV_PYTHON%" scripts\reset_environment.py %*
) else (
python scripts\reset_environment.py %*
)
pause
