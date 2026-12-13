@echo off
REM Stop the PoE2 advice overlay (reads PID from overlay.pid)
cd /d "%~dp0"
if exist overlay.pid (
    for /f "usebackq" %%P in ("overlay.pid") do (
        taskkill /PID %%P /F >nul 2>&1
    )
    del overlay.pid
    echo Overlay stopped.
) else (
    echo overlay.pid not found. Close pythonw.exe in Task Manager.
)
pause
