"""工作台回归测试。仅在临时目录使用模拟插件、Blender 和网络响应。"""
import os
import io
import sys
import time
import threading
import hashlib
import unittest
from pathlib import Path
from unittest.mock import patch
from dataclasses import replace

os.environ["QT_QPA_PLATFORM"] = "offscreen"
from release_checks import ReleaseChecks
from app.core import workbench as wb, exchange, backup, addon_scan, live_bridge
from app.services.database import Store
from app.models import TestResult


class WorkbenchChecks(unittest.TestCase):
    def setUp(self):
        ReleaseChecks.setUp(self)
        mock = patch.object(live_bridge, "is_running", return_value=False)
        mock.start()
        self.addCleanup(mock.stop)
        self.prefs = self.root / "userpref.blend"
        self.prefs.write_bytes(b"BLENDER-demo\0")
        self.item = addon_scan.preview_addon(self.file)

    def test_recycle(self):
        row = wb.recycle(self.store, self.v, self.item, [])
        self.assertFalse(self.file.exists())
        self.assertFalse(addon_scan.scan_version(self.v))
        self.file.write_bytes(b"new")
        with self.assertRaises(FileExistsError):
            wb.take_out(self.store, row)
        self.assertEqual(self.file.read_bytes(), b"new")
        self.file.unlink()
        wb.take_out(Store(), row)
        self.assertEqual(self.file.read_bytes(), b"old")

    def test_recycle_directory_and_delete(self):
        folder = self.addons / "package"
        folder.mkdir()
        (folder / "__init__.py").write_bytes(b"test")
        row = wb.recycle(self.store, self.v, addon_scan.preview_addon(folder), [])
        wb.take_out(self.store, row, True)
        self.assertFalse(wb.trash_paths(row)[1].exists())
        self.assertFalse(Store().data["trash"])
        self.assertTrue(self.file.exists())

    def test_recycle_save_error(self):
        with patch.object(self.store, "save", side_effect=OSError("test")), self.assertRaises(OSError):
            wb.recycle(self.store, self.v, self.item, [])
        self.assertEqual(self.file.read_bytes(), b"old")
        self.assertFalse(self.store.data.get("trash"))

    def test_profiles(self):
        wb.save_profile(self.store, self.v, "渲染", {"demo":False})
        self.assertEqual(wb.profiles(Store(), self.v)["渲染"], {"demo":False})
        self.assertFalse(wb.profiles(self.store, replace(self.v, exe="other")))
        wb.save_profile(self.store, self.v, "渲染", None)
        self.assertFalse(wb.profiles(Store(), self.v))

    def toggle(self, version, group, value, *args):
        self.prefs.write_bytes(b"BLENDER-saved\0")
        return "background", [(self.item, {"ok": self.success})]

    def test_switch(self):
        self.success = True
        with patch.object(wb.addon_toggle, "toggle", self.toggle):
            wb.apply_profile(self.store, self.v, [], [(self.item, False)])
        self.assertEqual(self.prefs.read_bytes(), b"BLENDER-saved\0")

    def test_switch_rollback(self):
        self.success = False
        with patch.object(wb.addon_toggle, "toggle", self.toggle), self.assertRaises(RuntimeError):
            wb.apply_profile(self.store, self.v, [], [(self.item, False)])
        self.assertEqual(self.prefs.read_bytes(), b"BLENDER-demo\0")

    def test_rollback(self):
        r = backup.backup_addon(self.item, self.v, self.out)
        self.file.write_bytes(b"updated")
        wb.rollback(self.store, self.v, [], r)
        self.assertEqual(self.file.read_bytes(), b"old")
        other = self.root / "verify"
        other.mkdir()
        self.assertEqual(backup.unpack(Path(self.store.backups[0].archive_path), other).read_bytes(), b"updated")

    def test_duplicates(self):
        (self.root / "second").mkdir()
        (self.root / "second/demo.py").write_bytes(b"extra")
        items, state, notes, times = wb.scan(self.store, self.v, [str(self.root / "second")])
        self.assertEqual(len(notes), 2)
        self.assertFalse(items)

    def test_ranking(self):
        self.store.add_test(TestResult.from_dict(dict(module="demo", blender_version=self.v.version,
            exe=self.v.exe, duration_ms=126, status="success", fingerprint=self.item.fingerprint)))
        self.assertEqual(wb.scan(self.store, self.v, [])[3][0][0], 126)

    def test_export_import(self):
        folder = self.addons / "pkg"
        folder.mkdir()
        (folder / "__init__.py").write_bytes(b"test")
        p = self.root / "environment.zip"
        exchange.export_package(self.store, self.v, [], p)
        target = self.root / "other"
        target.mkdir()
        v = replace(self.v, addons_dir=str(target / "addons"), config_dir=str(target))
        plan = exchange.read_package(p, v)
        self.assertEqual(len(plan), 2)
        exchange.import_package(self.store, v, p, plan, True, False)
        self.assertEqual((target / "addons/pkg/__init__.py").read_bytes(), b"test")
        self.assertEqual((target / "userpref.blend").read_bytes(), self.prefs.read_bytes())
        (target / "addons/demo.py").write_bytes(b"keep")
        exchange.import_package(self.store, v, p, exchange.read_package(p, v), False, False)
        self.assertEqual((target / "addons/demo.py").read_bytes(), b"keep")

    def test_official(self):
        name = "blender-4.5.0-windows-x64.zip"
        def response(url, timeout):
            data = b"example"
            if url.endswith(".sha256"):
                data = (hashlib.sha256(data).hexdigest() + "  " + name).encode()
            elif url.endswith("/"):
                data = f'<a href="Blender4.5/"></a><a href="{name}"></a>'.encode()
            r = io.BytesIO(data)
            r.geturl = lambda: url
            r.headers = {}
            return r
        with patch.object(exchange, "urlopen", response):
            branch = exchange.releases()[0]
            self.assertEqual(exchange.windows_files(branch), [name])
            exchange.download(branch, name, self.root, lambda x: None, threading.Event())
        self.assertEqual((self.root / name).read_bytes(), b"example")

    def test_launch(self):
        with patch.object(wb.subprocess, "Popen") as popen:
            wb.factory_start(self.v)
            self.assertEqual(popen.call_args.args[0], [self.v.exe, "--factory-startup", "--disable-autoexec"])

    def test_workbench(self):
        from PySide6.QtWidgets import QApplication
        from PySide6.QtGui import QFontDatabase, QFont
        from app.ui.main_window import MainWindow
        from app.ui.workbench import Workbench
        app = QApplication.instance() or QApplication([])
        for font in ("msyh.ttc","msyhbd.ttc","msyhl.ttc"):
            QFontDatabase.addApplicationFont("C:/Windows/Fonts/"+font)
        app.setFont(QFont("Microsoft YaHei UI", 10))
        main = MainWindow()
        main.ctx.extra_dirs = lambda: []
        empty = Workbench(main.ctx, main)
        self.assertEqual(empty.tabs.currentIndex(), 6)
        empty.close()
        main.store.save_versions([self.v])
        w = Workbench(main.ctx, main)
        w.show()
        app.processEvents()
        end = time.monotonic() + 5
        while w.worker and time.monotonic() < end:
            app.processEvents()
            time.sleep(.01)
        self.assertFalse(w.worker)
        self.assertEqual(w.grid.rowCount(), 1)
        w.grid.selectRow(0)
        w.set_rows(False)
        w.name.setText("渲染")
        w.save()
        self.assertEqual(w.choices, {"demo": False})
        self.assertEqual(w.tabs.count(), 7)
        for i in range(7):
            w.tabs.setCurrentIndex(i)
            app.processEvents()
        w.close()
        main.close()
        app.processEvents()


if __name__ == "__main__":
    unittest.main(defaultTest="WorkbenchChecks", verbosity=2)
