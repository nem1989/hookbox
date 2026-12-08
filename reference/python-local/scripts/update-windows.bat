@echo off
setlocal
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0update-windows.ps1" %*
exit /b %ERRORLEVEL%
