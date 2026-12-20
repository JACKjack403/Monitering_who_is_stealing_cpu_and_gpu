@echo off
setlocal
title FrameLog
set "PY=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if not exist "%PY%" set "PY=%~dp0runtime\python.exe"
if not exist "%PY%" (
 echo Local Python runtime not found.
 pause
 exit /b 1
)
"%PY%" -I -B -S -X utf8 "%~dp0game_assist.py"
set "RESULT=%ERRORLEVEL%"
echo.
pause
exit /b %RESULT%
