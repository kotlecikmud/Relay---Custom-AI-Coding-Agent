
@echo off
title GitHub Upload

echo.
echo ====================================
echo       UPLOADING PROJECT TO GITHUB
echo ====================================
echo.

git add .
git commit -m "-"
git push

echo.
echo ====================================
echo           UPLOAD FINISHED
echo ====================================
pause
