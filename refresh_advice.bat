@echo off
REM PoE2 조언 새로고침 (수동) — advice.txt 갱신 후 오버레이 재시작
REM 스크립트가 있는 폴더 기준으로 동작합니다 (사용자 경로 하드코딩 없음).
cd /d "%~dp0"
REM 1) 조언 갱신 (로그에서 최신 레벨/지역 읽음)
start "" /wait pythonw.exe update_advice_local.py --no-screenshot
REM 2) 오버레이 재시작 (새 조언으로 바로 표시)
if exist overlay.pid (
    for /f %%p in (overlay.pid) do taskkill /PID %%p /F >nul 2>&1
)
timeout /t 2 /nobreak >nul
start "" run_overlay.bat
