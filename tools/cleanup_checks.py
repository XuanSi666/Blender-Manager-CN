"""用真实的短时 Python 子进程模拟 Blender 发布检测结果与后续收尾。不需要安装 Blender。"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core import tester, process
from app.models import BlenderVersion, AddonInfo, TestResult


class CleanupChecks(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.version = BlenderVersion("4.5", sys.executable)
        self.addon = AddonInfo("样例", "test module", __file__)
        self.folder = td.name
        self.ok = dict(module=self.addon.module, ok=True, status="success", phase="verify",
                       in_preferences=True, check=[True, True], cleanup="exit")
        self.finishing = Event()

    def simulate(self, snapshot, tail="pass", timeout=4, cancel=None):
        script = ("import json,os,time,sys\nfrom pathlib import Path\n"
                  "p=Path(os.environ['BM_TEST_RESULT'])\n"
                  f"p.write_text({json.dumps(snapshot)!r},'utf-8')\n" + tail)

        def launch(cmd, **kwargs):
            return process.run_test_capture([sys.executable, "-c", script], grace=.3, **kwargs)

        with patch.object(tester, "run_test_capture", launch):
            return tester.run_addon_test(self.version, self.addon, timeout, self.folder,
                                         cancel_event=cancel, finishing=self.finishing)

    def test_normal_shutdown(self):
        r = self.simulate(self.ok)
        self.assertEqual((r.status, r.exit_code, r.cleanup_warning), ("success", 0, ""))

    def test_disable_blocked(self):
        r = self.simulate(dict(self.ok, cleanup="disable"), "time.sleep(8)")
        self.assertEqual((r.status, r.timed_out), ("success", False))
        self.assertTrue(self.finishing.is_set())
        self.assertIn("禁用插件超时", r.cleanup_warning)
        saved = TestResult.from_dict(r.to_dict())
        self.assertIn("收尾警告", saved.status_label)
        self.assertIn('"cleanup_stopped": true', Path(r.log_path).read_text("utf-8"))

    def test_exit_blocked(self):
        r = self.simulate(self.ok, "time.sleep(8)")
        self.assertEqual(r.status, "success")
        self.assertIn("Blender 退出超时", r.cleanup_warning)

    def test_failed_then_blocked(self):
        r = self.simulate(dict(module=self.addon.module, phase="enable", ok=False,
                               status="failed", message="RuntimeError: sample"), "time.sleep(8)")
        self.assertEqual((r.status, r.timed_out), ("failed", False))
        self.assertIn("RuntimeError", r.message)
        self.assertTrue(r.cleanup_warning)

    def test_enable_timeout(self):
        r = self.simulate(dict(module=self.addon.module, phase="enable", status="error",
                               ok=False, message=""), "time.sleep(8)", timeout=1)
        self.assertEqual((r.status, r.timed_out), ("error", True))
        self.assertFalse(self.finishing.is_set())
        self.assertIn("启用插件", r.message)

    def test_require_complete_verification(self):
        for change in (dict(module="other"), dict(phase="enable"), dict(ok=False),
                       dict(in_preferences=False), dict(check=[True, False]), dict(check=None)):
            self.assertFalse(tester._conclusive(dict(self.ok, **change), self.addon.module))
        r = self.simulate(dict(self.ok, module="other"))
        self.assertEqual(r.status, "error")

    def test_natural_crash(self):
        r = self.simulate(self.ok, "sys.exit(7)")
        self.assertEqual((r.status, r.exit_code), ("error", 7))
        self.assertIn("异常退出", r.message)

    def test_partial_file_then_recovery(self):
        tail = ("p.write_text('{', 'utf-8')\ntime.sleep(.2)\n"
                f"p.write_text({json.dumps(self.ok)!r},'utf-8')\ntime.sleep(8)")
        r = self.simulate({}, tail)
        self.assertEqual(r.status, "success")
        self.assertIn("退出超时", r.cleanup_warning)

    def test_cancel_during_cleanup(self):
        cancel = Event()
        self.finishing = cancel
        r = self.simulate(self.ok, "time.sleep(8)", cancel=cancel)
        self.assertEqual(r.message, "检测已取消")
        self.assertFalse(r.timed_out)
        self.assertFalse(r.cleanup_warning)


if __name__ == "__main__":
    unittest.main(verbosity=2)
