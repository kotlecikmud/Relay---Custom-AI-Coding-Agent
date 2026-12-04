@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title GitHub Upload (dev branch)

REM ==========================================================================
REM  Developer upload.  Everything goes to the `dev` branch.
REM  If you mark the upload as a release, GitHub Actions tests it and publishes
REM  it to the `release` branch - that is the branch users' installations follow
REM  and update from automatically. Never push to `release` by hand.
REM ==========================================================================

echo.
echo ====================================
echo       UPLOADING PROJECT TO GITHUB
echo ====================================
echo.

REM Check if this is a Git repository
git rev-parse --is-inside-work-tree >nul 2>&1
if errorlevel 1 (
    echo ERROR: This directory is not a Git repository.
    echo Please run this script from your project directory.
    goto error
)

REM Get current branch
for /f "delims=" %%B in ('git branch --show-current') do set "BRANCH=%%B"

if not defined BRANCH (
    echo ERROR: No branch is currently checked out.
    goto error
)

if /i "!BRANCH!"=="release" (
    echo ERROR: You are on the 'release' branch. It is written only by GitHub Actions.
    echo Switch to the dev branch:  git switch dev
    goto error
)

REM Uploads always go to dev
if /i not "!BRANCH!"=="dev" (
    echo You are on '!BRANCH!' - uploads always go to the 'dev' branch.
    git show-ref --verify --quiet refs/heads/dev
    if errorlevel 1 (
        echo Creating branch 'dev' from '!BRANCH!'...
        git switch -c dev
    ) else (
        git merge-base --is-ancestor HEAD dev
        if errorlevel 1 (
            echo ERROR: '!BRANCH!' has commits that are not in 'dev'. Merge them first:
            echo    git switch dev ^&^& git merge !BRANCH!
            goto error
        )
        git switch dev
    )
    if errorlevel 1 goto error
    set "BRANCH=dev"
)

echo Current branch: !BRANCH!
echo.

REM Ensure origin remote exists
git remote get-url origin >nul 2>&1
if errorlevel 1 (
    echo Adding GitHub remote...
    git remote add origin https://github.com/kotlecikmud/Relay---Custom-AI-Coding-Agent.git
    if errorlevel 1 goto error
)

REM Python for the release tool (project venv if present)
set "PY=python"
if exist "venv\Scripts\python.exe" set "PY=venv\Scripts\python.exe"

REM Release preparation: asks whether this is a release and collects changelog lines (English + Polish)
set "OLDVER=0.0.0"
if exist VERSION set /p OLDVER=<VERSION
"!PY!" scripts\release.py interactive
if errorlevel 1 goto error
set "NEWVER=!OLDVER!"
if exist VERSION set /p NEWVER=<VERSION

REM Stage changes
echo.
echo Staging changes...
git add .
if errorlevel 1 goto error

REM Check for staged changes
git diff --cached --quiet
if errorlevel 1 (
    echo.
    echo ====================================
    echo          COMMIT MESSAGE
    echo ====================================
    echo.

    set "COMMIT_MSG="
    set "DEFAULT_MSG=Update project"
    if not "!NEWVER!"=="!OLDVER!" set "DEFAULT_MSG=Release v!NEWVER!"
    set /p "COMMIT_MSG=Enter commit message [!DEFAULT_MSG!]: "

    REM Use default message if input is empty
    if not defined COMMIT_MSG set "COMMIT_MSG=!DEFAULT_MSG!"

    echo.
    echo Creating commit: !COMMIT_MSG!

    git commit -m "!COMMIT_MSG!"
    if errorlevel 1 goto error
) else (
    echo.
    echo No changes to commit.
)

REM Push dev
echo.
echo Pushing branch !BRANCH! to GitHub...

git push -u origin "!BRANCH!"
if errorlevel 1 goto error

echo.
echo ====================================
echo           UPLOAD FINISHED
echo ====================================
if not "!NEWVER!"=="!OLDVER!" (
    echo.
    echo  Release v!NEWVER! was pushed to dev.
    echo  GitHub Actions now tests it and publishes it to the 'release' branch;
    echo  users get an update notification within a few hours.
    echo  Progress: https://github.com/kotlecikmud/Relay---Custom-AI-Coding-Agent/actions
) else (
    echo.
    echo  Uploaded to dev only - users are not affected.
)
echo.
pause
exit /b 0

:error
echo.
echo ====================================
echo             UPLOAD FAILED
echo ====================================
echo.
pause
exit /b 1
