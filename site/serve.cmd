@echo off
setlocal
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
py -3 serve.py
exit /b %ERRORLEVEL%
