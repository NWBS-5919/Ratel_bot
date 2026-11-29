@echo off
rem 벌꿀오소리 실행 (작업 스케줄러가 부팅할 때 이 파일을 실행한다)
rem 한글 로그가 깨지지 않게 UTF-8 모드, 로그는 logs\ratel_bot.log (5MB씩 3개까지)
cd /d "%~dp0\..\.."
set PYTHONUTF8=1
set JARVIS_LOG_FILE=%CD%\logs\ratel_bot.log
if not exist logs mkdir logs
".venv\Scripts\python.exe" main.py
