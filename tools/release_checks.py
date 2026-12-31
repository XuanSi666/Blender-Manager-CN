"""使用临时便携目录运行，不启动 Blender。"""
import sys
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import config
from app.core import backup, prefs_backup, file_ops
from app.models import BlenderVersion, TestResult
from app.services.database import Store


class ReleaseChecks(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = p = Path(td.name)
        (p / "portable.flag").touch()
        mocked = patch.object(config, "app_base_dir", return_value=p)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.store = Store()
        self.addons = p / "addons"
        self.addons.mkdir()
        self.v = BlenderVersion("4.5.1", str(p / "bin/blender.exe"),
                                config_dir=str(p), addons_dir=str(self.addons))
        self.file = self.addons / "demo.py"
        self.file.write_bytes(b"old")
        self.out = self.store.settings["backup_dir"]

    def test_commit_error(self):
        src = self.root / "demo.py"
        src.write_bytes(b"new")
        rename = Path.rename
        def fail(p, dest):
            if p.name == "new":
                raise PermissionError("模拟提交失败")
            return rename(p, dest)
        with patch.object(Path, "rename", fail), self.assertRaises(PermissionError):
            file_ops.replace_item(src, self.file, True, lambda _: None)
        self.assertEqual(self.file.read_bytes(), b"old")
        self.assertEqual(src.read_bytes(), b"new")

    def test_old_zip(self):
        z = self.root / "legacy.zip"
        with ZipFile(z, "w") as f:
            f.writestr("bm_backup.json", '{"kind":"module"}')
            f.writestr("payload/demo.py/demo.py", b"v1")
        backup._restore_archive_to(z, self.file)
        self.assertEqual(self.file.read_bytes(), b"v1")

    def test_relocate(self):
        z = prefs_backup.snapshot_root(self.store) / "prefs.zip"
        z.parent.mkdir()
        z.write_bytes(b"copy")
        prefs_backup.save_index(self.store, [{"id":"x", "archive_path":str(z)}])
        self.store.relocate(self.root / "another")
        dest = Path(prefs_backup.load_index(Store())[0]["archive_path"])
        self.assertNotEqual(dest, z)
        self.assertEqual(dest.read_bytes(), z.read_bytes())
        with self.assertRaises(ValueError):
            self.store.relocate(z.parent.parent)

    def test_portable_move(self):
        old = self.root / "data"
        rec = backup.backup_path(self.file, "demo", "demo", "1", "module", "4.5", self.out)
        self.store.add_backup(rec)
        logs = str(self.root / "custom")
        self.store.update_settings({"log_dir": logs})
        new = self.root / "other"
        new.mkdir()
        (new / "portable.flag").touch()
        old.rename(new / "data")
        with patch.object(config, "app_base_dir", return_value=new):
            moved = Store()
            self.assertTrue(Path(moved.backups[0].archive_path).exists())
            self.assertEqual(moved.settings["log_dir"], logs)
            self.assertEqual(Path(moved.settings["backup_dir"]), new / "data/backups")

    def test_revision(self):
        self.store.data["tests"] = [{} for _ in range(5000)]
        before = self.store.test_revision
        self.store.add_test(TestResult.from_dict({"module": "test"}))
        self.assertGreater(self.store.test_revision, before)
        self.assertEqual(len(self.store.data["tests"]), 5000)

    def test_environment(self):
        (self.root / "userpref.blend").write_bytes(b"BLENDER-demo\0")
        rec = prefs_backup.create_snapshot(self.store, self.v, include_addons=True)
        self.file.write_bytes(b"updated")
        r = prefs_backup.restore_environment(self.store, rec, self.v, self.out, self.store.add_backup)
        self.assertTrue(r["ok"] and r["restored"], r)
        self.assertEqual(self.file.read_bytes(), b"old")
        self.assertEqual(len(self.store.backups), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
