# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['app/main.py'],
    pathex=[],
    binaries=[],
    datas=[('app/core/bridge/bm_bridge.py', 'app/core/bridge'), ('app/ui/manager.png', 'app/ui')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
# Windows Widgets 应用使用系统输入法。保留视频解码、OpenGL 回退和所有受支持壁纸格式。
from pathlib import Path
def required(entry):
    name = Path(entry[0]).name.lower()
    if name.endswith(".qm"):
        return name == "qtbase_zh_cn.qm"
    return name not in {"qtvirtualkeyboardplugin.dll", "qt6virtualkeyboard.dll",
                        "qt6quick.dll", "qt6qml.dll", "qt6qmlmodels.dll",
                        "qt6qmlworkerscript.dll", "qt6qmlmeta.dll", "qt6pdf.dll", "qpdf.dll"}

a.binaries = [entry for entry in a.binaries if required(entry)]
a.datas = [entry for entry in a.datas if required(entry)]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='BlenderManagerCN',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    icon="manager.ico",
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='BlenderManagerCN',
)
