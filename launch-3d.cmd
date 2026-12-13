@echo off
where py.exe >nul 2>&1
if errorlevel 1 (
    python.exe -B "%~dp0startup_console.py" %*
) else (
    py.exe -3 -B "%~dp0startup_console.py" %*
)
exit /b %errorlevel%
