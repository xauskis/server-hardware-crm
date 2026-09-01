@echo off
chcp 65001 >nul
cd /d "%~dp0"
setlocal

rem Самопроверка идёт на отдельной временной базе — рабочие данные не трогаются.
set "CRM_DB=%TEMP%\crm-selfcheck.db"
set "PORT=8013"
set "RESULT=1"

if exist "%CRM_DB%" del /q "%CRM_DB%*" >nul 2>&1

echo Готовлю тестовую базу...
.venv\Scripts\python.exe seed.py >nul || goto :cleanup

echo Запускаю приложение на порту %PORT%...
start "crm-selfcheck" /min .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port %PORT%

for /l %%i in (1,1,25) do (
    .venv\Scripts\python.exe -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:%PORT%/healthz',timeout=2)" >nul 2>&1 && goto :ready
    timeout /t 1 /nobreak >nul
)
echo Сервер не поднялся за отведённое время.
goto :cleanup

:ready
echo.
.venv\Scripts\python.exe tests\selfcheck.py --url http://127.0.0.1:%PORT%
set "RESULT=%ERRORLEVEL%"

:cleanup
rem Гасим сервер по занятому порту — надёжнее, чем по заголовку окна
powershell -NoProfile -Command "$c = Get-NetTCPConnection -LocalPort %PORT% -State Listen -ErrorAction SilentlyContinue; if ($c) { Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue }" >nul 2>&1
del /q "%CRM_DB%*" >nul 2>&1

echo.
if "%RESULT%"=="0" (echo Проверка пройдена.) else (echo Проверка выявила проблемы.)
if not "%CI%"=="1" pause
exit /b %RESULT%
