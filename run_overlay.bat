@echo off
REM PoE2 advice overlay launcher (no console window)
REM Double-click this file to start the overlay.
cd /d "%~dp0"
where pythonw.exe >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw.exe poe2_advice_overlay.py
) else (
    start "" py.exe -w poe2_advice_overlay.py
)
