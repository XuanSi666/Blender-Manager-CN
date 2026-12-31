"""真实数据界面诊断：打印表格行数、列宽、按钮尺寸，并截图。

用法：py -3 tools\diagnose_ui.py
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PySide6.QtWidgets import QApplication, QPushButton  # noqa: E402


def main() -> int:
    app = QApplication(sys.argv)
    from app.ui.main_window import MainWindow

    window = MainWindow()
    window.resize(1360, 860)
    window.show()
    out = ROOT / "tools" / "diagnose"
    out.mkdir(parents=True, exist_ok=True)
    for index, name in [(1, "versions"), (2, "addons")]:
        window.nav.setCurrentRow(index)
        for _ in range(10):
            app.processEvents()
            time.sleep(0.1)
        page = window.stack.currentWidget()
        page.on_show()
        deadline = time.time() + 20
        while time.time() < deadline:
            app.processEvents()
            time.sleep(0.2)
            if not getattr(page, "_scan_worker", None) or not page._scan_worker.isRunning():
                break
        for _ in range(6):
            app.processEvents()
            time.sleep(0.1)
        table = getattr(page, "table", None)
        print(f"--- {name} ---")
        if name == "addons" and hasattr(page, "rescan"):
            print("summary-before", page.summary.text())
            t0 = time.time()
            page.rescan()
            while time.time() - t0 < 20:
                app.processEvents()
                time.sleep(0.2)
                if not page._scan_worker or not page._scan_worker.isRunning():
                    break
            print("rescan seconds", round(time.time() - t0, 2))
            print("summary-after", page.summary.text())
        if table is not None:
            print("rows", table.rowCount(), "cols", table.columnCount())
            header = table.horizontalHeader()
            print("widths", [header.sectionSize(i) for i in range(table.columnCount())])
            for row in range(min(table.rowCount(), 2)):
                widget = table.cellWidget(row, table.columnCount() - 1)
                if widget:
                    buttons = widget.findChildren(QPushButton)
                    print("row", row, "action size", widget.size().width(), widget.size().height(),
                          [(b.text(), b.size().width(), b.sizeHint().width()) for b in buttons])
        print("store versions", [v.version for v in window.store.versions])
        pix = window.grab()
        pix.save(str(out / f"{name}.png"))
    window.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
