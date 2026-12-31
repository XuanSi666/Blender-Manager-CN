"""节省空间模式的离线检查。只使用临时目录和模拟索引。"""
import os
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from threading import Event
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core import addon_scan, compact_check as c, tester
from app.core.compat import static_compat
from app.core.process import ProcResult
from app.models import BlenderVersion, TestResult


class CompactChecks(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.v = BlenderVersion("4.2.1", str(self.root / "blender.exe"), addons_dir=td.name)
        Path(self.v.exe).write_bytes(b"sim")
        self.src = self.root / "sample.py"
        self.src.write_text("import bpy\nbpy.ops.object.select_all()\nbpy.types.Object\n")
        self.a = addon_scan.parse_addon_file(self.src)
        self.stop = Event()
        self.tasks = [(self.v, self.a)]
        self.cache = self.root / "api"
        a = self.pending([])[0][1]
        t = tester._base_result(self.v, a, "batch")
        t.reuse_key = a.extra["reuse_key"]
        self.good = TestResult.from_dict(replace(t, status="success", exit_code=0).to_dict())

    def pending(self, history):
        return c.incremental(self.tasks, history, self.stop, lambda *args: None)

    def test_safe_reuse_and_retry(self):
        self.assertFalse(self.pending([self.good]))
        for change in [dict(status="failed"), dict(cleanup_warning="退出异常"),
                       dict(timed_out=True), dict(stale=True), dict(reuse_key=""),
                       dict(exit_code=1), dict(status="error")]:
            t = replace(self.good, tested_at=self.good.tested_at + 1, **change)
            self.assertTrue(self.pending([self.good, t]))

    def test_changed_same_size_and_time(self):
        stamp = self.src.stat().st_mtime_ns
        self.src.write_bytes(self.src.read_bytes().replace(b"Object", b"Camera"))
        os.utime(self.src, ns=(stamp, stamp))
        self.assertTrue(self.pending([self.good]))

    def test_hidden_code_after_first_250_files(self):
        src = self.root / "pkg"
        src.mkdir()
        (src / "__init__.py").touch()
        for i in range(255):
            (src / f"{i}.txt").touch()
        code = src / "z.py"
        code.write_text("x=1")
        key = c._source_key(src, self.stop)
        code.write_text("x=2")
        self.assertNotEqual(c._source_key(src, self.stop), key)

    def test_same_path_upgrade(self):
        Path(self.v.exe).write_bytes(b"updated")
        self.assertTrue(self.pending([self.good]))

    def test_shared_scan_has_batch_scope(self):
        with patch.object(addon_scan, "parse_addon_file", wraps=addon_scan.parse_addon_file) as parse:
            with addon_scan.shared_scan():
                for _ in range(8):
                    self.assertEqual(len(addon_scan.scan_version(self.v)), 1)
            self.assertEqual(parse.call_count, 1)
            addon_scan.scan_version(self.v)
            self.assertEqual(parse.call_count, 2)

    def test_manifest_patch_and_upper(self):
        a = replace(self.a, kind="extension", blender_min="4.2.2", blender_max="4.5.0")
        self.assertEqual(static_compat(a, self.v)[0], "不兼容")
        self.assertEqual(static_compat(a, replace(self.v, version="4.2.2"))[0], "声明范围内")
        self.assertEqual(static_compat(a, replace(self.v, version="4.5.0"))[0], "不兼容")

    def test_preview_does_not_import(self):
        self.src.write_text("raise RuntimeError()\nbpy.ops.bm.missing()\nfrom bpy.types import Missing\n")
        with patch.object(c, "_index", return_value=({"bpy.types.Object"}, "测试")):
            summary, rows, results = c.preview(self.tasks, self.cache, self.stop, lambda *args: None)
        self.assertIn("bpy.ops.bm.missing", rows[0])
        self.assertEqual(next(iter(results.values()))["status"], "error")
        self.assertIn("bpy.types.Missing", rows[0])

    def test_private_temp(self):
        with c.workspace("bm_test_") as p:
            env = c.temporary_env(p)
            self.assertEqual(Path(env["BLENDER_USER_CONFIG"]).parent, p)
            self.assertEqual(Path(env["TMP"]), p)
            (p / "blender_a1").mkdir()
        self.assertFalse(p.exists())

    def test_cache_refresh_and_cancel(self):
        def mock_run(*args, env, **kwargs):
            Path(env["BM_NAMES"]).write_text("bpy.types.Object\nbpy.ops.object.select_all")
            return ProcResult(0, "", 0, False, "")
        with patch.object(c, "run_test_capture", side_effect=mock_run) as run:
            for state in ["新建", "已复用"]:
                self.assertEqual(c._index(self.v, self.cache, self.stop)[1], state)
            self.assertEqual(run.call_count, 1)
            next(self.cache.glob("*.gz")).write_bytes(b"broken")
            self.assertEqual(c._index(self.v, self.cache, self.stop)[1], "新建")
            Path(self.v.exe).write_bytes(b"updated")
            self.assertEqual(c._index(self.v, self.cache, self.stop)[1], "新建")
            self.assertEqual(len(list(self.cache.iterdir())), 1)
            self.stop.set()
            self.assertFalse(self.pending([]))
            self.assertEqual(c.preview(self.tasks, self.cache, self.stop, None), ([], [], {}))
            self.assertEqual(run.call_count, 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
