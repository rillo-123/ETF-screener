@echo off
setlocal
set "SCRIPT=%~dp0logon-database-refresh.ps1"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT%" -Manual
exit /b %ERRORLEVEL%
