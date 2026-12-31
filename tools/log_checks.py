"""运行日志、界面超时转储、异常记录和重启查看。只操作临时测试目录。"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PySide6.QtWidgets import QApplication
from app import config
from app.services import diagnostics as diag
from app.ui.runtime_log import RuntimeLogDialog


class LoggingChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name)
        (self.base / "portable.flag").touch()
        self.enterContext(patch.object(config, "app_base_dir", return_value=self.base))
        self.addCleanup(diag.stop)

    def test_blocked_ui_stack_and_previous_session(self):
        diag.start()
        diag.watch(self.app, seconds=1)
        diag.log("模拟刷新前")
        path = diag.current()
        time.sleep(1.4)
        text = diag.tail(path)
        self.assertIn("模拟刷新前", text)
        self.assertIn("Timeout", text)
        self.assertIn("test_blocked_ui_stack_and_previous_session", text)
        self.app.processEvents()
        self.assertIn("界面心跳恢复", diag.tail(path))
        diag.stop()
        diag.start()
        dialog = RuntimeLogDialog(None)
        self.assertIn("本次运行", dialog.files.currentText())
        dialog.locate_timeout()
        self.assertIn("没有界面超时记录", dialog.footer.text())
        dialog.files.setCurrentIndex(1)
        self.assertIn("上次运行", dialog.files.currentText())
        self.assertIn("Timeout", dialog.viewer.toPlainText())
        dialog.locate_timeout()
        self.assertEqual(dialog.viewer.textCursor().selectedText(), "Timeout (")
        dialog.close()

    def test_retention(self):
        diag.start()
        other = diag.folder() / "manager_personal.log"
        other.write_text("keep me", "utf-8")
        diag.stop()
        for i in range(diag.KEEP + 2):
            diag.start()
            diag.stop()
        self.assertTrue(other.exists())
        self.assertEqual(len(diag.sessions()), diag.KEEP)

    def test_log_failure_nonfatal(self):
        with patch.object(diag, "folder", side_effect=OSError("只读目录")):
            diag.start()
            diag.log("不影响检测")
            self.assertIn("只读目录", diag.problem())
            self.assertIsNone(diag.current())

    def test_trace_and_unicode(self):
        diag.start()
        try:
            raise RuntimeError("测试用异常")
        except RuntimeError:
            diag.error("检测异常")
        diag.log("解析完成", 模块="⚛ 动态特效\nsecond")
        text = diag.tail(diag.current())
        self.assertIn("RuntimeError: 测试用异常", text)
        self.assertIn("⚛ 动态特效\\nsecond", text)
        self.assertIn("仅显示末尾内容", diag.tail(diag.current(), limit=24))


if __name__ == "__main__":
    unittest.main(verbosity=2)
