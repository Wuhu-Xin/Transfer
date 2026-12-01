@echo off
chcp 65001 >nul
title Open local page
cd /d "%~dp0"

if not exist "local_url.txt" (
  echo Service not started. Please run the start bat first.
  pause
  exit /b
)
set /p URL=<"local_url.txt"
echo Opening %URL%
start "" "%URL%"