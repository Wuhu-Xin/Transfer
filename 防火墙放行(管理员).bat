@echo off
chcp 65001 >nul
title Allow firewall
cd /d "%~dp0"

net session >nul 2>&1
if %errorlevel% neq 0 (
  echo Please RUN AS ADMINISTRATOR (right click - Run as admin).
  pause
  exit /b
)

set PY="C:\Users\Admin\anaconda3\python.exe"
netsh advfirewall firewall delete rule name="TransferHub-Python" >nul 2>&1
netsh advfirewall firewall add rule name="TransferHub-Python" dir=in action=allow program=%PY% profile=private enable=yes
echo.
echo Firewall rule added (Private network). Done.
pause