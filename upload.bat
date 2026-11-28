
@echo off
setlocal EnableDelayedExpansion
title GitHub Upload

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

echo Current branch: !BRANCH!
echo.

REM Ensure origin remote exists
git remote get-url origin >nul 2>&1
if errorlevel 1 (
    echo Adding GitHub remote...
    git remote add origin https://github.com/kotlecikmud/Relay---Custom-AI-Coding-Agent.git
    if errorlevel 1 goto error
)

REM Stage changes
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
    set /p "COMMIT_MSG=Enter commit message: "

    REM Use default message if input is empty
    if not defined COMMIT_MSG set "COMMIT_MSG=Update project"

    echo.
    echo Creating commit: !COMMIT_MSG!

    git commit -m "!COMMIT_MSG!"
    if errorlevel 1 goto error
) else (
    echo.
    echo No changes to commit.
)

REM Push current branch
echo.
echo Pushing branch !BRANCH! to GitHub...

git push -u origin "!BRANCH!"
if errorlevel 1 goto error

echo.
echo ====================================
echo           UPLOAD FINISHED
echo ====================================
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
