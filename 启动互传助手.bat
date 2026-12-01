@echo off
chcp 65001 >nul
title Transfer Hub
cd /d "%~dp0"

set PY="C:\Users\Admin\anaconda3\python.exe"
if not exist %PY% set PY=python

echo Starting transfer service...
echo.
%PY% transfer_server.py
echo.
echo Service stopped. Press any key to close.
pause >nul