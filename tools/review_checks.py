"""Blender 管家 1.0 文件操作回归检查。用装有 PySide6 的 Python 3.11+ 运行本文件，参数为源码根目录。
仅适用于可信源码。复制 app 到临时目录，构造样例数据，不启动 Blender。FAIL 代表未达预期。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile


class FileChecks(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(dir=WORK))
        self.addons = self.root / "addons"
        self.addons.mkdir()
        self.version = BlenderVersion("4.5.0", str(self.root / "blender.exe"),
                                      addons_dir=str(self.addons),
                                      extensions_dir=str(self.root / "ext"))
        self.backups = str(self.root / "backups")
        self.logs = str(self.root / "logs")
        self.src = self.root / "demo.py"
        self.src.write_text("value = 1\n", encoding="utf-8")
        self.dst = self.addons / self.src.name

    def record(self):
        return backup.backup_path(self.src, "demo", "demo", "1", "module",
                                  self.version.version, self.backups)

    def test_01_failed_backup_preserves_existing(self):
        """恢复前备份失败，原插件应保持不变。"""
        record = self.record()
        self.dst.write_bytes(b"original")
        with patch.object(backup, "backup_path", side_effect=OSError("模拟备份失败")):
            result = backup.restore_backup(record, self.version, self.backups)
        self.assertFalse(result["ok"])
        self.assertTrue(self.dst.is_file() and self.dst.read_bytes() == b"original",
                        "恢复前备份失败后，原插件已丢失或改变")

    def test_02_early_failure_no_cleanup(self):
        """尚未确定目标时，不应尝试清理任何插件路径。拦截清理调用。"""
        record = self.record()
        with patch.object(backup, "_remove_path") as remove, \
             patch.object(backup, "_extract_payload", side_effect=OSError("模拟解压失败")):
            result = backup.restore_backup(record, self.version, self.backups)
        self.assertFalse(result["ok"])
        remove.assert_not_called()

    def test_03_module_round_trip(self):
        """单文件备份恢复后仍须为同名文件且内容一致。"""
        result = backup.restore_backup(self.record(), self.version, self.backups)
        self.assertTrue(result["ok"], result["message"])
        self.assertTrue(self.dst.is_file(), "恢复声称成功，demo.py 却不是文件")
        self.assertEqual(self.dst.read_bytes(), self.src.read_bytes())

    def test_04_zip_no_overwrite(self):
        """未授权覆盖时，单文件 ZIP 不得改写原文件。"""
        self.dst.write_bytes(b"old")
        package = self.root / "release.zip"
        with ZipFile(package, "w") as z:
            z.write(self.src, self.src.name)
        result = installer.install_zip(self.version, str(package), "auto", False,
                                       lambda *_: self.fail("不应进入替换流程"), self.logs)
        self.assertEqual(self.dst.read_bytes(), b"old", "未勾选覆盖，同名文件却已改变")
        self.assertFalse(result["ok"])

    def test_05_module_install_directory(self):
        """界面选定自定义目录后，直接安装 .py 应遵循该目录。"""
        custom = self.root / "custom"
        from app.ui.pages.install import InstallPage
        from types import SimpleNamespace
        result = InstallPage._install_job(SimpleNamespace(), self.version, "dir:" + str(custom),
                                          str(self.src), "py", False, self.backups, self.logs, None)
        self.assertTrue(result["ok"], result["message"])
        self.assertEqual(Path(result["installed_path"]), custom / self.src.name)

    def test_06_extension_id(self):
        """安装完成后点击启用，应能找到刚安装的扩展。拦截后续 Blender 操作。"""
        from types import SimpleNamespace
        from app.ui.pages import install
        package = self.root / "ext.zip"
        with ZipFile(package, "w") as z:
            z.writestr("blender_manifest.toml", 'id = "sample_ext"\nname = "Sample"\nversion = "1.0.0"\n')
            z.writestr("__init__.py", "")
        result = installer.install_zip(self.version, str(package), "auto", False, None, self.logs)
        self.assertTrue(result["ok"], result["message"])
        addons = addon_scan.scan_version(self.version)
        self.assertEqual(len(addons), 1)
        ctx = SimpleNamespace(current_version=lambda: self.version, addons=lambda *a, **kw: addons)
        page = SimpleNamespace(ctx=ctx, analysis=installer.analyze_zip(package),
                               result_path=SimpleNamespace(text=lambda: result["installed_path"]))
        with patch.object(install, "QMessageBox"), patch.object(install.addon_toggle, "plan",
                return_value={"mode": install.addon_toggle.MODE_BLOCKED, "reason": "测试终止"}) as plan:
            install.InstallPage.enable_installed(page)
        self.assertTrue(plan.called, f"启用未找到 {page.analysis.module_name}，扫描值为 {addons[0].module}")

    def test_07_database_empty(self):
        """零字节主库应触发损坏保护，并发现可用备份。"""
        main = self.root / "manager.json"
        main.write_bytes(b"")
        (self.root / "manager.backup.json").write_text(
            json.dumps({"schema_version": 2, "versions": [self.version.to_dict()]}), "utf-8")
        store = Store(main)
        self.assertTrue(store.database_corrupt and store.recovered_from and store.versions,
                        "空文件被当作正常数据库处理")
        self.assertEqual(main.read_bytes(), b"")

    def test_08_relocate(self):
        """更改数据库目录后，原有设置快照仍应可见。"""
        store = Store(self.root / "manager.json")
        prefs_backup.save_index(store, [{"id": "example", "exe": self.version.exe}])
        store.relocate(self.root / "other")
        self.assertEqual([r["id"] for r in prefs_backup.list_snapshots(store)], ["example"])

    def test_09_legacy_round_trip(self):
        """对照组，普通目录型插件备份和恢复。"""
        folder = self.root / "sample"
        folder.mkdir()
        (folder / "__init__.py").write_bytes(b"# demo")
        record = backup.backup_path(folder, "sample", "sample", "1", "legacy",
                                    self.version.version, self.backups)
        result = backup.restore_backup(record, self.version, self.backups)
        self.assertTrue(result["ok"], result["message"])
        self.assertEqual((self.addons / "sample" / "__init__.py").read_bytes(), b"# demo")

    def test_10_shared_migration(self):
        """两个安装共用实际插件目录时，迁移不应改变源文件。"""
        self.dst.write_bytes(b"# original")
        source_version = BlenderVersion("4.5.1", str(self.root / "other/blender.exe"),
                                        addons_dir=str(self.addons))
        addon = addon_scan.scan_version(source_version)[0]
        backup.migrate(source_version, self.version, [addon], self.backups)
        self.assertTrue(self.dst.is_file() and self.dst.read_bytes() == b"# original",
                        "迁移后源插件已改变")

    def test_11_upgrade_copy_error(self):
        """覆盖安装时模拟复制失败，旧版应留在原位。"""
        self.dst.write_bytes(b"old")
        def before(path, info):
            return backup.backup_path(path, info.module, info.name, info.version, info.kind,
                                      self.version.version, self.backups).id
        with patch.object(installer.shutil, "copy2", side_effect=OSError("模拟复制失败")):
            result = installer.install_py(self.version, str(self.src), True, before, self.logs)
        self.assertFalse(result["ok"])
        self.assertTrue(self.dst.is_file() and self.dst.read_bytes() == b"old",
                        "复制失败后原位置没有可用的旧插件")


if __name__ == "__main__":
    source = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    if not (source / "app/core/backup.py").is_file():
        raise SystemExit("请传入含 app 目录的 Blender 管家源码根目录。")
    original = Path.cwd()
    sys.dont_write_bytecode = True
    with tempfile.TemporaryDirectory(prefix="bm_review_") as tmp:
        WORK = Path(tmp).resolve()
        shutil.copytree(source / "app", WORK / "app", ignore=shutil.ignore_patterns("__pycache__"))
        sys.path.insert(0, str(WORK))
        os.environ["APPDATA"] = str(WORK / "profile")
        os.environ["LOCALAPPDATA"] = str(WORK / "local")
        tempfile.tempdir = str(WORK)
        sandbox = WORK / "current"
        sandbox.mkdir()
        os.chdir(sandbox)
        try:
            from app.core import addon_scan, backup, installer, prefs_backup
            from app.models import BlenderVersion
            from app.services.database import Store

            suite = unittest.defaultTestLoader.loadTestsFromTestCase(FileChecks)
            outcome = unittest.TextTestRunner(verbosity=2).run(suite)
        finally:
            os.chdir(original)
    sys.exit(0 if outcome.wasSuccessful() else 1)
