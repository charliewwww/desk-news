@echo off
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8

netstat -ano | findstr /C:"127.0.0.1:4173" | findstr "LISTENING" >nul
if errorlevel 1 (
  start "DESK" /min py -3 serve.py
)

set /a tries=0
:wait
netstat -ano | findstr /C:"127.0.0.1:4173" | findstr "LISTENING" >nul
if not errorlevel 1 goto open
set /a tries+=1
if %tries% GEQ 20 goto open
ping -n 2 127.0.0.1 >nul
goto wait

:open
start "" "http://127.0.0.1:4173"
