@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Режим разработки: автоперезапуск при изменении файлов.
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
