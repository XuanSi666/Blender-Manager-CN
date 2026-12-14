@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在打包便携版（内嵌 Blender 图标）...
py -3 -m PyInstaller --noconfirm --clean --windowed --name BlenderManagerCN ^
  --icon "app\ui\blender.ico" ^
  --add-data "app\ui\blender_logo_mask.png;app\ui" ^
  --add-data "app\ui\blender.ico;app\ui" ^
  --add-data "app\core\bridge\bm_bridge.py;app\core\bridge" ^
  app\main.py
if errorlevel 1 (
    echo 打包失败，请检查上方日志。
    pause
    exit /b 1
)
if not exist "dist\BlenderManagerCN\portable.flag" type nul > "dist\BlenderManagerCN\portable.flag"
if not exist "dist\BlenderManagerCN\data" mkdir "dist\BlenderManagerCN\data"
if not exist "dist\BlenderManagerCN\data\.keep" type nul > "dist\BlenderManagerCN\data\.keep"
echo.
echo 打包完成：dist\BlenderManagerCN\BlenderManagerCN.exe
pause