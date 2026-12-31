"""离屏冒烟测试：不显示窗口，构造全部页面并逐页截图。

用法：
    python tools/smoke_test.py
截图输出到 tools/smoke/ 目录，便于人工核查布局。
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

SMOKE_DATA = ROOT / "tools" / "smoke_data"
if SMOKE_DATA.exists():
    shutil.rmtree(SMOKE_DATA, ignore_errors=True)
SMOKE_DATA.mkdir(parents=True, exist_ok=True)
os.environ["APPDATA"] = str(SMOKE_DATA)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402


def main() -> int:
    app = QApplication(sys.argv)
    from app.ui.main_window import MainWindow  # noqa: E402

    window = MainWindow()
    window.resize(1360, 860)
    out = ROOT / "tools" / "smoke"
    out.mkdir(parents=True, exist_ok=True)
    print("store:", window.store.path)
    failures = []
    for index, name in enumerate(["overview", "versions", "addons", "install",
                                 "compatibility", "backup", "settings"]):
        window.nav.setCurrentRow(index)
        app.processEvents()
        page = window.stack.currentWidget()
        try:
            page.on_show()
            app.processEvents()
        except Exception as exc:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            failures.append(f"{name}: {exc}")
        pix = window.grab()
        pix.save(str(out / f"{index}_{name}.png"))
        print("shot", name, pix.size())
    if failures:
        print("FAILURES:", failures)
        return 1
    print("SMOKE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
