
@echo off
title GitHub Upload

echo.
echo ====================================
echo       UPLOADING PROJECT TO GITHUB
echo ====================================
echo.

git init

git branch -M main

git add .

git commit -m "Initial project upload"

git remote get-url origin >nul 2>&1
if errorlevel 1 (
    git remote add origin https://github.com/kotlecikmud/Relay---Custom-AI-Coding-Agent.git
)

git push -u origin main

echo.
echo ====================================
echo           UPLOAD FINISHED
echo ====================================
pause
