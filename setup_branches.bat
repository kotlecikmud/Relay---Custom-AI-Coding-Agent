@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title Relay - set up GitHub branches

REM ==========================================================================
REM  One-time setup of the update channels on GitHub:
REM    dev      developer branch (upload.bat pushes here)
REM    release  branch that users' installations follow and update from
REM  Safe to run again: existing branches are left alone.
REM ==========================================================================

set "REPO_URL=https://github.com/kotlecikmud/Relay---Custom-AI-Coding-Agent.git"

set "PY=python"
if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"

echo.
echo ====================================
echo     SETTING UP dev / release BRANCHES
echo ====================================
echo.

git --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: git is not installed or not on PATH.
    goto error
)

REM --- repository + remote ---------------------------------------------------
git rev-parse --is-inside-work-tree >nul 2>&1
if errorlevel 1 (
    echo This folder is not a git repository yet - initialising it.
    git init -b dev
    if errorlevel 1 goto error
)
git remote get-url origin >nul 2>&1
if errorlevel 1 (
    echo Adding remote origin: %REPO_URL%
    git remote add origin %REPO_URL%
    if errorlevel 1 goto error
)

REM --- validate version + changelog before anything is published --------------
"!PY!" scripts\release.py validate
if errorlevel 1 (
    echo ERROR: version / changelog validation failed - see above.
    goto error
)
set "VER=0.0.0"
set /p VER=<VERSION

REM --- dev branch -------------------------------------------------------------
for /f "delims=" %%B in ('git branch --show-current') do set "BRANCH=%%B"
if /i "!BRANCH!"=="release" (
    echo ERROR: you are on 'release'. Run: git switch dev   ^(or main^) and try again.
    goto error
)
if /i not "!BRANCH!"=="dev" (
    git show-ref --verify --quiet refs/heads/dev
    if errorlevel 1 (
        echo Creating branch dev from !BRANCH!...
        git switch -c dev
    ) else (
        git switch dev
    )
    if errorlevel 1 goto error
)

git add -A
git diff --cached --quiet
if errorlevel 1 (
    echo Committing current changes to dev...
    git commit -m "Add update system, releases and localisation"
    if errorlevel 1 goto error
)

echo.
echo Pushing dev...
git push -u origin dev
if errorlevel 1 goto error

REM --- release branch ---------------------------------------------------------
echo.
git ls-remote --exit-code --heads origin release >nul 2>&1
if not errorlevel 1 (
    echo Branch 'release' already exists on GitHub - leaving it alone.
    goto settings
)

echo Branch 'release' does not exist on GitHub yet.
echo GitHub Actions would create it on your first release; creating it now lets
echo users clone it immediately. It will contain version !VER! ^(tag v!VER!^).
set "ANSWER=n"
set /p "ANSWER=Create 'release' now? [y/N]: "
if /i not "!ANSWER!"=="y" goto settings

for /f "delims=" %%S in ('git rev-parse HEAD') do set "SRC_SHA=%%S"
set "OUT=%TEMP%\relay_release_%RANDOM%"
if exist "!OUT!" rmdir /s /q "!OUT!"

"!PY!" scripts\release.py build-release --out "!OUT!" --source-sha !SRC_SHA!
if errorlevel 1 goto error

pushd "!OUT!"
git init -q -b release
git config core.autocrlf false
git add -A
git commit -q -m "Release v!VER!" -m "Built from dev !SRC_SHA!"
if errorlevel 1 (
    echo ERROR: could not commit - is git user.name / user.email configured?
    popd
    goto error
)
git tag -a "v!VER!" -m "Relay !VER!"
git remote add origin %REPO_URL%
git push origin release "v!VER!"
if errorlevel 1 (
    popd
    goto error
)
popd
rmdir /s /q "!OUT!" 2>nul
echo Branch 'release' published ^(v!VER!^).

:settings
echo.
echo ====================================
echo        BRANCHES ARE READY
echo ====================================
echo.
echo Remaining one-time settings on github.com ^(Settings of the repository^):
echo.
echo  1. Actions - General - Workflow permissions:
echo       choose "Read and write permissions"   ^(the release workflow pushes to 'release'^)
echo  2. Branches - add a rule for 'release':
echo       restrict who can push ^(nobody but GitHub Actions^), block force pushes
echo  3. ^(optional^) Branches - Default branch: dev
echo.
echo Users install with:
echo   git clone --branch release %REPO_URL%
echo.
pause
exit /b 0

:error
echo.
echo ====================================
echo             SETUP FAILED
echo ====================================
echo.
pause
exit /b 1
