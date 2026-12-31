@echo off
chcp 65001 >nul
cd /d "%~dp0"
setlocal
set "PYEXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if exist "%PYEXE%" (
    "%PYEXE%" -B app\main.py
) else (
    where py >nul 2>nul
    if errorlevel 1 (
        python -B app\main.py
    ) else (
        py -3 -B app\main.py
    )
)
if errorlevel 1 pause
