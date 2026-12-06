@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在检查 PySide6...
py -3 -c "import PySide6" 2>nul
if errorlevel 1 (
    echo 未检测到 PySide6，正在安装依赖...
    py -3 -m pip install -r requirements.txt
    if errorlevel 1 (
        echo 依赖安装失败，请检查 Python 与网络。
        pause
        exit /b 1
    )
)
py -3 app\main.py
if errorlevel 1 pause
