"""用临时数据验证真实 Qt 调度、进度、落盘与取消，无需 Blender。"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from app import config
from app.core import addon_scan, tester
from app.models import AddonInfo, BlenderVersion
from app.services.database import Store
from app.services.test_service import BatchTestService
from app.ui.main_window import MainWindow
from app.ui.message_box import QMessageBox


class BatchChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        base = Path(td.name)
        (base / "portable.flag").touch()
        self.enterContext(patch.dict(os.environ, {"APPDATA": str(base)}))
        self.enterContext(patch.object(config, "app_base_dir", return_value=base))
        self.store = Store()
        self.svc = BatchTestService(self.store)
        self.summaries = []
        self.svc.batchFinished.connect(self.summaries.append)
        self.versions = [BlenderVersion(f"4.{i}", str(base / str(i) / "blender.exe"))
                         for i in range(8)]
        self.addon = AddonInfo("例子", "sample", str(base / "sample.py"))
        self.jobs = [(v, self.addon) for v in self.versions]

    def until(self, condition):
        deadline = time.monotonic() + 6
        while not condition():
            self.app.processEvents()
            time.sleep(.005)
            self.assertLess(time.monotonic(), deadline, "界面超时")

    def test_parallel_order_and_saved_before_finish(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        threads, progress, counts = [], [], []
        def fake(v, a, *args, **kwargs):
            threads.append(threading.get_ident())
            if v != self.versions[0]:
                gate.wait(3)
            r = tester._base_result(v, a, "batch")
            r.status = "success"
            return r
        self.svc.progress.connect(lambda n, total, msg: progress.append(n))
        self.svc.resultReady.connect(lambda r: counts.append(threading.get_ident()))
        with patch.object(tester, "run_addon_test", fake):
            self.assertTrue(self.svc.start(self.jobs, 10, "", 2))
            self.assertFalse(self.svc.start(self.jobs, 10, ""))
            self.until(lambda: progress[-1] == 1)
            self.assertEqual(len(json.loads(self.store.path.read_text("utf-8"))["tests"]), 1)
            gate.set()
            self.until(lambda: not self.svc.running)
        self.assertEqual(progress, sorted(progress))
        self.assertEqual((progress[0], progress[-1]), (0, 8))
        self.assertEqual(counts, [threading.get_ident()] * 8)
        self.assertNotIn(threading.get_ident(), threads)
        self.assertLessEqual(len(set(threads)), 2)
        self.assertEqual(len(self.summaries), 1)
        self.assertEqual(self.summaries[0]["counts"]["success"], 8)
        self.assertEqual(len(Store().tests), 8)

    def test_exception_does_not_stop_batch(self):
        def fake(v, a, *args, **kwargs):
            if v == self.versions[0]:
                raise RuntimeError("模拟异常")
            r = tester._base_result(v, a, "batch")
            r.status = "failed"
            return r
        with patch.object(tester, "run_addon_test", fake):
            self.svc.start(self.jobs, 10, "", 1)
            self.until(lambda: not self.svc.running)
        self.assertEqual(self.summaries[0]["counts"], {"success": 0, "failed": 7, "error": 1})
        self.assertIn("模拟异常", self.store.tests[0].message)

    def test_save_failure_and_retry(self):
        with patch.object(self.store, "save", side_effect=OSError("磁盘已满")):
            self.svc.start(self.jobs[:1], 2, "")
            self.until(lambda: not self.svc.running)
        self.assertEqual(self.summaries[0]["unsaved"], 1)
        self.assertIn("磁盘已满", self.summaries[0]["error"])
        self.assertFalse(self.store.tests)
        self.svc.start(self.jobs[:1], 2, "")
        self.until(lambda: not self.svc.running)
        self.assertEqual(len(Store().tests), 1)

    def test_cancel_and_restart(self):
        started = threading.Event()
        stopped = threading.Event()
        def fake(v, a, *args, cancel_event, **kwargs):
            started.set()
            if cancel_event.wait(3):
                stopped.set()
            return tester._base_result(v, a, "batch")
        with patch.object(tester, "run_addon_test", fake):
            self.svc.start(self.jobs, 10, "", 1)
            self.until(started.is_set)
            self.svc.cancel()
            self.svc.cancel()
        self.svc.start(self.jobs[:1], 2, "")
        self.until(lambda: stopped.is_set() and not self.svc.running)
        self.assertEqual([s["cancelled"] for s in self.summaries], [True, False])
        self.assertEqual(len(Store().tests), 1)

    def window(self):
        w = MainWindow()
        w.ctx.extra_dirs = lambda: []
        w.store.update_settings({"confirm_before_test": False, "auto_install_bridge": False,
                                 "notify_on_test_finish": False})
        w.store.save_versions(self.versions)
        w.ctx.current_version_exe = self.versions[0].exe
        w.ctx.set_cached_addons(self.versions[0], [self.addon])
        w.nav.setCurrentRow(4)
        w.show()
        self.app.processEvents()
        p = w.pages[4]
        p.matrix.item(0, 0).setCheckState(Qt.Checked)
        def close():
            self.until(lambda: (not w.ctx.scans and not p.preparing
                                and (not p._scan_job or not p._scan_job.isRunning())
                                and (not p._matrix_worker or not p._matrix_worker.isRunning())))
            w.close()
            self.app.processEvents()
        self.addCleanup(close)
        return w, p

    def test_all_versions_button_and_skip_missing(self):
        w, p = self.window()
        p.mode.setCurrentIndex(1)
        workers = []
        def scan(v, extra):
            workers.append(threading.get_ident())
            time.sleep(.015)
            return [] if v.exe == self.versions[-1].exe else [self.addon]
        with patch.object(addon_scan, "scan_version", scan):
            p.test_every.click()
            self.assertTrue(p.preparing)
            self.assertTrue(p.batch_bar.isVisible())
            self.until(lambda: w.test_service is not None and not w.test_service.running)
        self.assertNotIn(threading.get_ident(), workers)
        self.assertIn("跳过 1", p.batch_label.text())
        self.assertEqual(p.records.rowCount(), 7)
        self.assertFalse(w.task_active)
        self.assertTrue(p.test_selected.isEnabled())
        p.test_selected.click()
        self.until(lambda: not w.test_service.running)
        self.assertEqual(p.records.rowCount(), 8)

    def test_default_quick_both_scopes(self):
        w, p = self.window()
        self.assertEqual(p.mode.currentData(), "api")
        self.assertFalse(p.reuse.isVisible())
        with patch.object(w, "run_tests") as real, patch.object(w, "show_text_dialog") as dialog, \
                patch.object(addon_scan, "scan_version", return_value=[self.addon]), \
                patch("app.core.compact_check.preview", return_value=(["index"], [], {})) as quick:
            for button, scope, count in [(p.test_selected, "当前版本", 1), (p.test_every, "全版本", 8)]:
                dialog.reset_mock()
                button.click()
                self.assertFalse(p.mode.isEnabled())
                self.assertIn("快速 API 预检", p.batch_label.text())
                self.until(lambda: not p.preparing)
                self.assertTrue(p.mode.isEnabled())
                self.assertTrue(p.detail_button.isEnabled())
                dialog.assert_not_called()
                p.detail_button.click()
                dialog.assert_called_once()
                self.assertIn("index", dialog.call_args.args[2])
                self.assertIn(scope, dialog.call_args.args[0])
                self.assertEqual(len(quick.call_args.args[0]), count)
                self.assertIn("快速 API 预检", p.batch_label.text())
            real.assert_not_called()
            self.assertEqual(p.records.rowCount(), 0)

    def test_background_title_and_switch_back(self):
        w, p = self.window()
        p.mode.setCurrentIndex(1)
        self.assertTrue(p.reuse.isVisible())
        p.test_selected.click()
        self.assertIn("Blender 后台实测", w._test_title)
        self.until(lambda: not w.test_service.running)
        self.assertIn("Blender 后台实测", p.batch_label.text())
        self.assertTrue(p.mode.isEnabled())
        self.assertEqual(p.records.rowCount(), 1)
        p.mode.setCurrentIndex(0)
        with patch.object(w, "show_text_dialog"), patch.object(w, "run_tests") as real:
            p.test_selected.click()
            self.until(lambda: not p.preparing)
            real.assert_not_called()
        self.assertEqual(p.records.rowCount(), 1)

    def test_detection_entry(self):
        w, p = self.window()
        self.assertFalse(hasattr(w.pages[2], "test_button"))
        self.assertFalse(hasattr(w.pages[2], "test_selected"))
        self.assertFalse(p.detail_button.isEnabled())
        self.assertTrue(p.detail_button.isVisible())
        self.assertIs(p.detail_button.parentWidget(), p.runtime_button.parentWidget())
        self.assertTrue(p.test_selected.isEnabled())

    def test_cancel_during_scan(self):
        w, p = self.window()
        with patch.object(addon_scan, "scan_version", lambda *args: time.sleep(.03) or []):
            p.test_every.click()
            p.stop_button.click()
            self.until(lambda: not p.preparing)
        self.assertIn("取消", p.batch_label.text())
        self.assertIsNone(w.test_service)
        self.assertFalse(w.task_active)

    def test_scan_error(self):
        w, p = self.window()
        with patch.object(addon_scan, "scan_version", side_effect=OSError("读取失败")):
            p.test_every.click()
            self.until(lambda: not p.preparing)
        self.assertIn("读取失败", p.batch_label.text())
        self.assertFalse(w.task_active)
        self.assertTrue(p.test_every.isEnabled())

    def test_decline_confirmation(self):
        w, p = self.window()
        p.mode.setCurrentIndex(1)
        w.store.update_settings({"confirm_before_test": True})
        with patch.object(addon_scan, "scan_version", return_value=[self.addon]), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.No):
            p.test_every.click()
            self.until(lambda: not p.preparing)
        self.assertIsNone(w.test_service)
        self.assertFalse(w.task_active)
        self.assertTrue(p.test_every.isEnabled())


if __name__ == "__main__":
    unittest.main(verbosity=2)

