"""离屏核对实际扫描、目录合并、两种颜色和持久化。"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel
from app import config
from app.core import addon_scan, addon_state, compact_check, tester, version_matrix as vm
from app.models import BlenderVersion
from app.services.database import Store
from app.ui.main_window import MainWindow


class CatalogChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (base / "portable.flag").touch()
        self.enterContext(patch.dict(os.environ, {"APPDATA": str(base)}))
        self.enterContext(patch.object(config, "app_base_dir", return_value=base))
        self.enterContext(patch("app.context.common_shared_addon_dirs", return_value=[]))
        self.shared = base / "addons"
        self.shared.mkdir()
        self.versions = []
        for number in ("3.6", "4.2", "5.3"):
            d = base / number
            d.mkdir()
            self.versions.append(BlenderVersion(number, str(d / "blender.exe"), addons_dir=str(d)))
        self.current = self.versions[-1]
        for root, module, code in [
            (self.shared, "shared", 'bl_info={"blender":(4,2,0)}\nbpy.ops.x.missing()'),
            (self.shared, "dup", 'bpy.ops.x.missing()'),
            (base / "3.6", "other", "bpy.types.Object"),
            (base / "5.3", "dup", "bpy.types.Object"),
            (base / "5.3", "local", "bpy.types.Object")]:
            (root / (module + ".py")).write_text(code, "utf-8")
        self.extra = [str(self.shared)]
        self.enterContext(patch.object(compact_check, "_index", return_value=({"bpy.types.Object"}, "测试")))
        self.store = Store()
        self.store.update_settings({"auto_install_bridge": False, "extra_addon_dirs": self.extra})
        self.store.save_versions(self.versions)
        self.w = MainWindow()
        self.w.ctx.current_version_exe = self.current.exe
        self.state = addon_state.AddonState(mode=addon_state.MODE_SAVED, enabled={"dup": True})
        self.w.ctx.enabled_state = lambda *args: self.state
        self.w.show()
        self.p = self.w.pages[4]
        self.w.nav.setCurrentRow(4)
        self.addCleanup(self.close)
        self.until(lambda: self.p._catalog_worker is None and self.p.matrix.rowCount() == 4
                   and self.p._matrix_cells and all(self.p._matrix_cells))
        self.table = self.p.matrix
        self.dialog = self.enterContext(patch.object(self.w, "show_text_dialog"))

    def until(self, condition):
        stop = time.monotonic() + 10
        while not condition():
            self.app.processEvents()
            time.sleep(.004)
            self.assertLess(time.monotonic(), stop, "界面未按时返回")

    def close(self):
        self.until(lambda: not self.w.ctx.scans and not self.p.preparing and not self.p._catalog_worker
                   and not self.p._matrix_worker and not self.p._matrix_timer.isActive()
                   and all(not worker or not worker.isRunning() for worker in
                           (self.p._scan_job, self.w.pages[2]._matrix_worker, self.w.pages[2]._scan_worker)))
        self.w.close()
        self.app.processEvents()

    def row(self, module):
        return next(i for i, a in enumerate(self.p._matrix_addons) if a.module == module)

    def test_union_and_actual_target(self):
        self.assertEqual(set(a.module for a in self.p._matrix_addons), {"other", "shared", "local", "dup"})
        other = self.row("other")
        self.assertEqual(self.table.item(other, 6).text(), "—")
        self.table.item(other, 0).setCheckState(Qt.Checked)
        self.p.test_selected.click()
        self.assertFalse(self.p.preparing)
        self.assertFalse(self.dialog.called)
        self.table.item(self.row("dup"), 0).setCheckState(Qt.Checked)
        self.p.test_selected.click()
        self.until(lambda: not self.p.preparing)
        self.assertEqual(len(self.w.store.api_results), 1)
        self.assertEqual(next(iter(self.w.store.api_results.values()))["status"], "success")
        self.assertIn("跳过 1", self.p.batch_label.text())

    def test_api_mode_switch_and_restart(self):
        row = self.row("shared")
        addon = self.p._matrix_addons[row]
        test = tester._base_result(self.current, addon, "batch")
        test.status = "success"
        test.cleanup_warning = "退出超时"
        self.w.store.add_test(test)
        self.p.matrix.item(row, 0).setCheckState(Qt.Checked)
        self.p.test_every.click()
        self.until(lambda: self.p._matrix_cells[row] and self.p._matrix_cells[row][-1].api)
        self.assertEqual([self.table.item(row, i).foreground().color().name() for i in (4, 5, 6)],
                         ["#ff6b6b", "#f2c14e", "#f2c14e"])
        self.assertTrue(self.table.item(row, 5).isSelected())
        self.assertIn("bpy.ops.x.missing", self.table.item(row, 6).toolTip())
        self.dialog.assert_not_called()
        self.p.detail_button.click()
        self.assertIn("bpy.ops.x.missing", self.dialog.call_args.args[2])
        self.p._open_cell(row, 6)
        self.assertIn("API", self.dialog.call_args.args[0])
        self.p.mode.setCurrentIndex(1)
        self.assertFalse(self.p.detail_button.isEnabled())
        self.until(lambda: not self.p._matrix_cells[row][-1].show_api)
        self.assertEqual(self.table.item(row, 6).text(), "5.3")
        self.assertIn("退出超时", self.table.item(row, 6).toolTip())
        self.assertEqual(self.table.item(row, 6).foreground().color().name(), "#3ecf8e")
        self.p.mode.setCurrentIndex(0)
        self.until(lambda: self.p._matrix_cells[row][-1].show_api)
        self.assertEqual(self.table.item(row, 6).foreground().color().name(), "#f2c14e")
        db = Store()
        self.assertEqual(len(db.tests), 1)
        self.assertEqual(len(db.api_results), 3)
        cells = vm.catalog_matrix([addon], self.versions, self.p._catalog, db, "api")[addon.module]
        self.assertEqual([c.status for c in cells], ["failed", "error", "error"])

    def test_installed_state_and_chip(self):
        self.w.nav.setCurrentRow(2)
        page = self.w.pages[2]
        self.until(lambda: page.table.rowCount() == 2)
        self.assertEqual([a.module for a in page._filtered], ["dup", "local"])
        def labels():
            return [(page.table.item(i, 5).text(), page.table.item(i, 5).foreground().color().name())
                    for i in range(2)]
        self.assertEqual(labels(), [("已启用", "#3ecf8e"), ("未启用", "#93a4bb")])
        self.state.mode = addon_state.MODE_LIVE
        page._render()
        self.assertEqual(labels(), [("已启用", "#3ecf8e"), ("未启用", "#93a4bb")])
        self.state.mode = addon_state.MODE_LIVE_FAILED
        page._render()
        self.assertEqual(labels()[0][0], "—")
        self.state.mode = addon_state.MODE_SAVED
        page.table.item(0, 0).setCheckState(Qt.Checked)
        self.w.nav.setCurrentRow(4)
        self.table.item(self.row("dup"), 0).setCheckState(Qt.Checked)
        self.p.test_selected.click()
        self.until(lambda: not self.p.preparing)
        self.dialog.assert_not_called()
        self.w.nav.setCurrentRow(2)
        self.until(lambda: page._matrix.get("dup") and page._matrix["dup"][-1].api)
        self.assertEqual(page._matrix["dup"][-1].color, "#3ecf8e")
        self.assertEqual(len(page.table.cellWidget(0, 6).findChildren(QLabel)), 1)
        self.assertEqual(page.table.item(0, 0).checkState(), Qt.Checked)

    def test_refresh_and_reselect(self):
        (Path(self.versions[1].addons_dir) / "more.py").write_text("bpy.types.Object", "utf-8")
        self.p.refresh()
        self.until(lambda: not self.p._catalog_worker and self.table.rowCount() == 5)
        self.w.ctx.set_current_version(self.versions[0].exe)
        self.w.nav.setCurrentRow(2)
        self.until(lambda: self.w.pages[2].table.rowCount() == 1)
        self.assertEqual(self.w.pages[2]._filtered[0].module, "other")

    def test_result_rollback_and_changed_source(self):
        addon = self.p._catalog[self.current.exe.lower()]["dup"]
        key = compact_check.preview_key(self.current, addon.module, addon.path)
        info = {"status": "success", "note": "OK", "time": 1, "fingerprint": "changed"}
        with patch.object(self.store, "save", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.store.save_api_results({key: info})
        self.assertEqual(self.store.api_results, {})
        self.store.save_api_results({key: info})
        self.assertEqual(vm.catalog_matrix([addon], self.versions, self.p._catalog, self.store, "api")
                         ["dup"][-1].status, "untested")


if __name__ == "__main__":
    unittest.main(verbosity=2)

