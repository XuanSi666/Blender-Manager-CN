"""真实窗口截图：临时显示主窗口并逐页截图，用于核查中文渲染与布局。

用法：
    python tools/ui_snapshot.py
截图输出到 tools/snapshot/。窗口会在屏幕上短暂出现。
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SNAP_DATA = ROOT / "tools" / "snapshot_data"
if SNAP_DATA.exists():
    shutil.rmtree(SNAP_DATA, ignore_errors=True)
SNAP_DATA.mkdir(parents=True, exist_ok=True)
os.environ["APPDATA"] = str(SNAP_DATA)

from PySide6.QtWidgets import QApplication  # noqa: E402


def main() -> int:
    app = QApplication(sys.argv)
    from app.ui.main_window import MainWindow

    window = MainWindow()
    window.resize(1360, 860)
    window.show()
    out = ROOT / "tools" / "snapshot"
    out.mkdir(parents=True, exist_ok=True)
    names = ["overview", "versions", "addons", "install",
             "compatibility", "backup", "settings"]
    for index, name in enumerate(names):
        window.nav.setCurrentRow(index)
        for _ in range(6):
            app.processEvents()
            time.sleep(0.08)
        window.stack.currentWidget().on_show()
        for _ in range(8):
            app.processEvents()
            time.sleep(0.08)
        pix = window.grab()
        pix.save(str(out / f"{index}_{name}.png"))
        print("shot", name, pix.size())
    window.close()
    print("SNAPSHOT_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
