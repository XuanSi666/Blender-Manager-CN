@echo off
setlocal
cd /d "%~dp0"
python -m PyInstaller --noconfirm --clean BlenderManagerCN.spec || exit /b 1
set "OUT=dist\BlenderManagerCN"
type nul > "%OUT%\portable.flag"
for %%F in (LICENSE THIRD_PARTY_NOTICES.md README.md CHANGELOG_V1.1.9.md) do copy /Y "%%F" "%OUT%\" >nul || exit /b 1
python -c "from pathlib import Path; import sys,shutil; shutil.copyfile(Path(sys.base_prefix)/'LICENSE.txt',Path('dist/BlenderManagerCN/Python-LICENSE.txt'))" || exit /b 1
echo Ready in %OUT%
