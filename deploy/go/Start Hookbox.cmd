@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1
if "%~1"=="" (
    start "" /b ".\hookbox.exe"
    popd
    exit /b
)
start "" /wait /b ".\hookbox.exe" %*
set "hookboxExit=%errorlevel%"
if not "%hookboxExit%"=="0" pause
popd
exit /b %hookboxExit%
