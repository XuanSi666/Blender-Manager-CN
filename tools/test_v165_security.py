"""Blender 管家 1.6.5 安全修复测试（不启动 Blender，不改真实用户配置）。

覆盖 8 项：
1. 插件恢复成功；
2. 插件恢复失败后回滚；
3. 插件目录内部文件变化检测；
4. 共享插件目录识别与去重；
5. 完整环境快照创建和恢复（差异比较、共享保护、回滚）；
6. 数据库损坏后原文件保留与恢复；
7. 多实例桥接识别（PID / EXE / 端口 / token）；
8. 排队任务超时取消，之后不会偷偷执行。

用法：cd 到项目根，py -3 tools/test_v165_security.py
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import types
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core import backup, live_bridge, prefs_backup, prefs_state  # noqa: E402
from app.models import AddonInfo, BlenderVersion  # noqa: E402
from app.services.database import CorruptDatabaseError, Store  # noqa: E402

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS  " if ok else "FAIL  ") + name + ("  | " + detail if detail else ""))
    return bool(ok)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")


def read(path: Path) -> str:
    return path.read_text("utf-8")


def make_version(base: Path, name: str = "4.5.0") -> BlenderVersion:
    install = base / "Blender" / name
    config = base / "config" / name
    user = base / "user"
    addons = user / "scripts" / "addons"
    extensions = user / "extensions" / "user_default"
    for path in (install, config, addons, extensions):
        path.mkdir(parents=True, exist_ok=True)
    exe = install / "blender.exe"
    if not exe.exists():
        exe.write_bytes(b"fake blender")
    prefs = config / "userpref.blend"
    if not prefs.exists():
        prefs.write_bytes(b"BLENDER" + b"\x00" * 64)
    return BlenderVersion(
        version=name,
        exe=str(exe),
        addons_dir=str(addons),
        extensions_dir=str(extensions),
        config_dir=str(config),
        scripts_dir=str(user / "scripts"),
        repo_dirs={"user_default": str(extensions)},
    )


# ---------------------------------------------------------------- 1/2 插件备份恢复
def test_backup_restore() -> None:
    with tempfile.TemporaryDirectory(prefix="bm_sec_backup_") as tmp:
        base = Path(tmp)
        version = make_version(base)
        backup_dir = base / "backups"
        add_recorded: list = []

        dest = Path(version.addons_dir) / "plugin_restore"
        write(dest / "__init__.py", "OLD")
        source = base / "source" / "plugin_restore"
        write(source / "__init__.py", "NEW")

        record = backup.backup_path(source, "plugin_restore", "Plugin", "1.0", "legacy",
                                    version.version, str(backup_dir), note="测试")
        result = backup.restore_backup(record, version, str(backup_dir), add_recorded.append)
        check("1 插件恢复成功", result.get("ok") is True, str(result.get("message")))
        check("1 恢复后内容为新插件", read(dest / "__init__.py") == "NEW")
        check("1 恢复前安全备份已立即保存记录",
              len(add_recorded) == 1 and Path(add_recorded[0].archive_path).exists(),
              str(len(add_recorded)))
        check("1 返回安全备份信息", bool(result.get("safety_backup")))

        # 2. 模拟复制失败，必须回滚到恢复前内容
        write(dest / "__init__.py", "OLD-AGAIN")
        record2 = backup.backup_path(source, "plugin_restore", "Plugin", "1.1", "legacy",
                                     version.version, str(backup_dir), note="测试2")
        original_copytree = backup.shutil.copytree
        calls = {"n": 0}

        def flaky_copytree(src, dst, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("模拟复制失败")
            return original_copytree(src, dst, *args, **kwargs)

        backup.shutil.copytree = flaky_copytree
        try:
            failed = backup.restore_backup(record2, version, str(backup_dir), add_recorded.append)
        finally:
            backup.shutil.copytree = original_copytree
        check("2 恢复失败返回 ok=False", failed.get("ok") is False, str(failed.get("message")))
        check("2 失败后已回滚", failed.get("rolled_back") is True and failed.get("rollback_ok") is True,
              str(failed.get("message")))
        check("2 原插件内容已恢复", read(dest / "__init__.py") == "OLD-AGAIN",
              read(dest / "__init__.py"))
        check("2 消息明确说明回滚", "回滚" in str(failed.get("message")), str(failed.get("message")))

        # 损坏备份不得删除目标插件
        write(dest / "__init__.py", "KEEP")
        bad_archive = base / "bad.zip"
        bad_archive.write_bytes(b"not a zip")
        from app.models import BackupRecord, new_id
        bad_record = BackupRecord(id=new_id(), archive_path=str(bad_archive), module="plugin_restore",
                                  addon_name="Plugin", addon_version="0", kind="legacy",
                                  blender_version=version.version, source_path=str(source),
                                  created_at=time.time())
        bad_result = backup.restore_backup(bad_record, version, str(backup_dir), add_recorded.append)
        check("2 损坏备份被拒绝且目标未被删除",
              bad_result.get("ok") is False and read(dest / "__init__.py") == "KEEP",
              str(bad_result.get("message")))


# ---------------------------------------------------------------- 3 快照指纹
def test_signature_changes() -> None:
    with tempfile.TemporaryDirectory(prefix="bm_sec_sig_") as tmp:
        base = Path(tmp)
        version = make_version(base)
        plugin = Path(version.addons_dir) / "plugin_sig"
        write(plugin / "__init__.py", "A" * 200)
        prefs_backup.clear_signature_cache()
        sig1 = prefs_backup.signature(version)

        write(plugin / "__init__.py", "B" * 200)
        os.utime(plugin / "__init__.py", (time.time() + 5, time.time() + 5))
        sig2 = prefs_backup.signature(version)
        check("3 插件内部重要文件修改可被发现", sig1 != sig2)

        write(plugin / "sub" / "data.txt", "nested")
        prefs_backup.clear_signature_cache()
        sig3 = prefs_backup.signature(version)
        check("3 插件内部新增文件可被发现", sig2 != sig3)

        write(Path(version.addons_dir) / "plugin_new" / "__init__.py", "C")
        prefs_backup.clear_signature_cache()
        sig4 = prefs_backup.signature(version)
        check("3 新增插件目录可被发现", sig3 != sig4)

        sig5 = prefs_backup.signature(version)
        check("3 短时间重复调用命中缓存且结果一致",
              sig5 == sig4 and bool(prefs_backup._SIGNATURE_CACHE))

        # 自定义 / 多版本共享目录同样纳入检测
        shared = base / "shared" / "addons"
        write(shared / "shared_sig" / "__init__.py", "S1")
        prefs_backup.clear_signature_cache()
        shared_sig1 = prefs_backup.signature(version, [str(shared)])
        write(shared / "shared_sig" / "__init__.py", "S2")
        os.utime(shared / "shared_sig" / "__init__.py", (time.time() + 6, time.time() + 6))
        prefs_backup.clear_signature_cache()
        shared_sig2 = prefs_backup.signature(version, [str(shared)])
        check("3 共享/自定义插件目录内部变化可被发现", shared_sig1 != shared_sig2)


# ---------------------------------------------------------------- 4 共享目录识别
def test_shared_classification() -> None:
    with tempfile.TemporaryDirectory(prefix="bm_sec_shared_") as tmp:
        base = Path(tmp)
        version = make_version(base)
        shared = base / "shared" / "addons"
        shared_plugin = shared / "shared_plugin"
        write(shared_plugin / "__init__.py", "SHARED")
        custom = base / "custom_addons"
        custom_plugin = custom / "custom_plugin"
        write(custom_plugin / "__init__.py", "CUSTOM")
        install_plugin = Path(version.exe).parent / "scripts" / "addons" / "install_plugin"
        write(install_plugin / "__init__.py", "INSTALL")
        user_plugin = Path(version.addons_dir) / "user_plugin"
        write(user_plugin / "__init__.py", "USER")

        def info(module: str, path: Path) -> AddonInfo:
            return AddonInfo(name=module, module=module, path=str(path), kind="legacy")

        same = info("shared_plugin", shared_plugin)
        check("4 共享目录被识别为 shared",
              prefs_backup.classify_addon_path(same, version, [str(shared)], [str(shared)]) == "shared")
        check("4 自定义目录被识别为 custom",
              prefs_backup.classify_addon_path(info("custom_plugin", custom_plugin), version,
                                               [str(shared), str(custom)], [str(shared)]) == "custom")
        check("4 安装目录内插件被识别为 install",
              prefs_backup.classify_addon_path(info("install_plugin", install_plugin), version) == "install")
        check("4 用户插件目录被识别为 user",
              prefs_backup.classify_addon_path(info("user_plugin", user_plugin), version) == "user")
        check("4 C 盘默认目录被识别为 default_c",
              prefs_backup.classify_addon_path(
                  info("default_plugin", Path(r"C:\Program Files\Blender Foundation\Blender 5.2\scripts\addons\x")),
                  version) == "default_c")

        dup = info("shared_plugin_alias", shared_plugin)
        items = prefs_backup.collect_environment_items([same, dup], version,
                                                       [str(shared)], [str(shared)])
        check("4 相同共享插件只打包一次", len(items) == 1, str(len(items)))
        check("4 去重别名被记录", items and dup.module in items[0].get("aliases", []),
              str(items[0].get("aliases") if items else []))


# ---------------------------------------------------------------- 5 完整环境快照
def test_environment_snapshot() -> None:
    with tempfile.TemporaryDirectory(prefix="bm_sec_env_") as tmp:
        base = Path(tmp)
        version = make_version(base)
        store = Store(base / "data" / "manager.json")
        shared = base / "shared" / "addons"
        shared_plugin = shared / "shared_plugin"
        write(shared_plugin / "__init__.py", "SHARED-V1")
        write(shared_plugin / "extra.txt", "extra")
        plugin = Path(version.addons_dir) / "plugin_env"
        write(plugin / "__init__.py", "ENV-V1")

        record = prefs_backup.create_snapshot(
            store, version, reason="测试完整环境", extra_dirs=[str(shared)],
            include_addons=True, shared_dirs=[str(shared)])
        check("5 快照标记包含插件文件", record.get("env_included") is True)
        check("5 记录插件数量为 2", int(record.get("env_addon_count", 0)) == 2,
              str(record.get("env_addon_count")))

        with zipfile.ZipFile(record["archive_path"]) as zf:
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            items = manifest["environment"]["items"]
            names = {item["module"]: item for item in items}
            check("5 共享插件记录 shared=True",
                  names.get("shared_plugin", {}).get("shared") is True)
            check("5 记录来源路径与目标路径",
                  bool(names.get("plugin_env", {}).get("source_path"))
                  and bool(names.get("plugin_env", {}).get("target_path")))
            check("5 插件文件已写入 ZIP",
                  any(name.startswith(names["plugin_env"]["payload_prefix"] + "/")
                      for name in zf.namelist()))

        # 修改两个插件后恢复
        write(plugin / "__init__.py", "ENV-V2")
        write(shared_plugin / "__init__.py", "SHARED-V2")
        saved: list = []
        backup_dir = base / "backups"
        result = prefs_backup.restore_environment(
            store, record, version, str(backup_dir), saved.append)
        check("5 环境恢复成功", result.get("ok") is True, str(result.get("message")))
        check("5 普通插件文件恢复", read(plugin / "__init__.py") == "ENV-V1")
        check("5 共享插件文件恢复", read(shared_plugin / "__init__.py") == "SHARED-V1")
        check("5 覆盖前已自动备份", len(result.get("backups", [])) == 2,
              str(len(result.get("backups", []))))

        # 再次恢复：差异比较应全部跳过
        again = prefs_backup.restore_environment(store, record, version, str(backup_dir), saved.append)
        check("5 无差异时全部跳过", not again.get("restored") and len(again.get("skipped", [])) == 2,
              str(again.get("message")))

        # 其它版本正在使用共享插件时，不得覆盖
        other = make_version(base, "5.0.0")
        other_prefs = Path(other.config_dir) / "userpref.blend"
        other_prefs.write_bytes(b"BLENDER" + b"shared_plugin\x00" + b"\x00" * 32)
        store.upsert_version(other)
        write(shared_plugin / "__init__.py", "SHARED-V3")
        protected = prefs_backup.restore_environment(store, record, version, str(backup_dir), saved.append)
        check("5 共享插件被其它版本使用时跳过",
              any("共享" in str(item.get("reason")) for item in protected.get("skipped", [])),
              str(protected.get("message")))
        check("5 未删除/覆盖其它版本正在使用的共享插件",
              read(shared_plugin / "__init__.py") == "SHARED-V3")

        # 失败回滚：只让提取步骤第一次失败
        write(plugin / "__init__.py", "BEFORE-FAIL")
        original_extract = prefs_backup._extract_members
        state = {"n": 0}

        def flaky_extract(zf, prefix, dest):
            state["n"] += 1
            if state["n"] == 1:
                raise OSError("模拟写入失败")
            return original_extract(zf, prefix, dest)

        prefs_backup._extract_members = flaky_extract
        try:
            failed = prefs_backup.restore_environment(store, record, version, str(backup_dir), saved.append)
        finally:
            prefs_backup._extract_members = original_extract
        failed_item = next((item for item in failed.get("failed", [])
                            if item.get("module") == "plugin_env"), {})
        check("5 环境恢复失败返回失败项", failed.get("ok") is False, str(failed.get("message")))
        check("5 失败后按插件回滚", failed_item.get("rolled_back") is True
              and failed_item.get("rollback_ok") is True, str(failed_item))
        check("5 回滚后内容为失败前内容", read(plugin / "__init__.py") == "BEFORE-FAIL",
              read(plugin / "__init__.py"))


# ---------------------------------------------------------------- 6 数据库损坏
def test_database_corrupt() -> None:
    with tempfile.TemporaryDirectory(prefix="bm_sec_db_") as tmp:
        base = Path(tmp)
        path = base / "manager.json"
        corrupt_bytes = b'{"schema_version": 1, "versions": [ this is broken'
        path.write_bytes(corrupt_bytes)

        store = Store(path)
        check("6 损坏数据库被识别", store.database_corrupt is True)
        check("6 原始损坏文件未被覆盖", path.read_bytes() == corrupt_bytes)
        check("6 已保留损坏文件副本",
              bool(store.corrupt_path) and Path(store.corrupt_path).read_bytes() == corrupt_bytes)
        check("6 提示数据库损坏", "损坏" in store.load_error or "失败" in store.load_error,
              store.load_error)
        try:
            store.save()
            blocked = False
        except CorruptDatabaseError:
            blocked = True
        check("6 未确认前拒绝覆盖原始文件", blocked is True)

        # 提供一份可用备份，重新加载时应能读取但不写回
        backup_file = base / "manager_v1_backup.json"
        backup_file.write_text(json.dumps({
            "schema_version": 1,
            "versions": [{"version": "4.5.0", "exe": "C:/Blender/blender.exe", "verified": True}],
            "settings": {
                "wallpaper_path": "D:/wall.mp4",
                "app_icon_path": "D:/icon.ico",
                "glass_opacity": 66,
                "card_opacity": 44,
            },
            "custom_field": "keep-me",
        }), "utf-8")
        store2 = Store(path)
        check("6 找到可用备份", bool(store2.candidate_backups()))
        check("6 备份数据已载入内存但未写回",
              store2.recovered_from.endswith("manager_v1_backup.json")
              and path.read_bytes() == corrupt_bytes)
        ok, message = store2.resolve_corrupt(use_backup=True)
        check("6 用户确认后从备份恢复", ok is True, message)
        data = json.loads(path.read_text("utf-8"))
        check("6 个性化设置未丢失",
              data["settings"].get("wallpaper_path") == "D:/wall.mp4"
              and data["settings"].get("app_icon_path") == "D:/icon.ico"
              and data["settings"].get("glass_opacity") == 66
              and data["settings"].get("card_opacity") == 44)
        check("6 未知字段保留", data.get("custom_field") == "keep-me")
        check("6 损坏副本仍保留", Path(store2.corrupt_path).read_bytes() == corrupt_bytes)

        # 无备份时，用户确认后新建空库，但损坏文件仍保留
        base2 = Path(tmp) / "nobackup"
        base2.mkdir()
        path2 = base2 / "manager.json"
        path2.write_bytes(b"broken")
        store3 = Store(path2)
        ok3, _ = store3.resolve_corrupt(use_backup=False)
        check("6 无备份时可保留损坏文件并新建空库",
              ok3 and Path(store3.corrupt_path).read_bytes() == b"broken"
              and json.loads(path2.read_text("utf-8"))["versions"] == [])

        # 正常旧数据迁移
        base3 = Path(tmp) / "migrate"
        base3.mkdir()
        path3 = base3 / "manager.json"
        path3.write_text(json.dumps({
            "schema_version": 1,
            "versions": [{"version": "3.6.9", "exe": "C:/b36/blender.exe"}],
            "settings": {"wallpaper_blur": 12, "app_icon_path": "D:/i.ico"},
        }), "utf-8")
        store4 = Store(path3)
        check("6 正常旧数据迁移保留版本与设置",
              len(store4.versions) == 1 and store4.settings.get("wallpaper_blur") == 12
              and store4.settings.get("app_icon_path") == "D:/i.ico")


# ---------------------------------------------------------------- 7 多实例桥接
def test_live_bridge_instances() -> None:
    with tempfile.TemporaryDirectory(prefix="bm_sec_bridge_") as tmp:
        base = Path(tmp)
        version = make_version(base)
        other_exe = base / "Blender" / "5.0.0" / "blender.exe"
        other_exe.parent.mkdir(parents=True)
        other_exe.write_bytes(b"x")

        def instance(pid: int, port: int, token: str, exe: str) -> None:
            (base / f"instance_{pid}.json").write_text(json.dumps({
                "pid": pid, "port": port, "token": token, "exe": exe,
                "version": "4.5.0", "bridge": "1.1",
            }), "utf-8")

        instance(111, 1111, "tok111", version.exe)
        instance(222, 2222, "tok222", version.exe)
        instance(333, 3333, "tok333", str(other_exe))

        original = {
            "runtime_dir": live_bridge.runtime_dir,
            "is_running": live_bridge.is_running,
            "pid_alive": live_bridge.winproc.pid_alive,
            "request": live_bridge._request,
        }
        calls: list[tuple] = []

        def fake_request(port, token, payload, timeout):
            calls.append((int(port), str(token), str(payload.get("cmd"))))
            pid = 111 if int(port) == 1111 else 222
            if token != f"tok{pid}":
                return {"ok": False, "error": "token 不匹配"}
            if payload.get("cmd") == "state":
                return {"ok": True, "pid": pid, "exe": version.exe,
                        "modules": ["a.one"], "version": "4.5.0", "count": 1}
            if payload.get("cmd") == "ping":
                return {"ok": True, "pid": pid, "exe": version.exe, "version": "4.5.0",
                        "bridge": "1.1", "can_toggle": True, "ready": True}
            return {"ok": True, "pid": pid, "exe": version.exe, "module": payload.get("module"),
                    "after": True, "saved": True}

        live_bridge.runtime_dir = lambda: base
        live_bridge.is_running = lambda v: True
        live_bridge.winproc.pid_alive = lambda pid: True
        live_bridge._request = fake_request
        try:
            items = live_bridge.alive_instances(version)
            check("7 只识别同一 EXE 的有效实例", len(items) == 2, str([i["pid"] for i in items]))

            ambiguous = live_bridge.query(version, use_cache=False)
            check("7 多实例查询不随意使用 instances[0]",
                  ambiguous.get("ok") is False and ambiguous.get("ambiguous") is True,
                  str(ambiguous.get("error")))
            check("7 多实例时返回实例列表", len(ambiguous.get("instances", [])) == 2)

            calls.clear()
            pid_query = live_bridge.query(version, use_cache=False, pid=222)
            check("7 指定 PID 后查询正确实例",
                  pid_query.get("ok") is True and calls == [(2222, "tok222", "state")],
                  str(calls))

            calls.clear()
            blocked = live_bridge.toggle(version, ["a.one"], True)
            check("7 多实例时拒绝切换", blocked.get("ok") is False and blocked.get("ambiguous") is True,
                  str(blocked.get("error")))
            check("7 拒绝时未发送任何请求", calls == [], str(calls))

            calls.clear()
            done = live_bridge.toggle(version, ["a.one"], True, pid=222)
            check("7 指定 PID 后切换命中正确端口/token",
                  done.get("ok") is True and calls and calls[0][0] == 2222 and calls[0][1] == "tok222",
                  str(calls))

            calls.clear()
            ok_save, _ = live_bridge.save_prefs(version, pid=111)
            check("7 保存偏好按 PID 选择实例",
                  ok_save and calls and calls[0][0] == 1111 and calls[0][1] == "tok111",
                  str(calls))

            no_token = live_bridge.select_instance(version, token="wrong")
            check("7 token 不匹配的实例不会被选中", no_token.get("ok") is False)

            def mismatch_request(port, token, payload, timeout):
                return {"ok": True, "pid": 999, "exe": version.exe,
                        "modules": ["a.one"], "version": "4.5.0"}

            live_bridge._request = mismatch_request
            mismatch = live_bridge.query(version, use_cache=False, pid=111)
            check("7 返回 PID 不一致时拒绝结果",
                  mismatch.get("ok") is False and "PID" in str(mismatch.get("error")),
                  str(mismatch.get("error")))
        finally:
            live_bridge.runtime_dir = original["runtime_dir"]
            live_bridge.is_running = original["is_running"]
            live_bridge.winproc.pid_alive = original["pid_alive"]
            live_bridge._request = original["request"]


# ---------------------------------------------------------------- 8 桥接队列取消
def _build_fake_bpy():
    bpy = types.ModuleType("bpy")

    class _Timers:
        def register(self, *_a, **_k):
            return None

        def unregister(self, *_a, **_k):
            return None

    class _Handlers:
        quit_pre: list = []

    class _Prefs:
        addons = {"demo.addon": object()}

    class _Ctx:
        preferences = _Prefs()

    bpy.app = types.SimpleNamespace(binary_path="C:/fake/blender.exe", version_string="5.2.4",
                                    background=False, timers=_Timers(), handlers=_Handlers())
    bpy.context = _Ctx()
    bpy.ops = types.SimpleNamespace()
    return bpy


def _load_bridge() -> types.ModuleType:
    old_bpy = sys.modules.get("bpy")
    old_appdata = os.environ.get("APPDATA")
    temp = tempfile.mkdtemp(prefix="bm_sec_bpbpy_")
    os.environ["APPDATA"] = temp
    sys.modules["bpy"] = _build_fake_bpy()
    try:
        path = ROOT / "app" / "core" / "bridge" / "bm_bridge.py"
        spec = importlib.util.spec_from_file_location("bm_bridge_security_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        if old_bpy is None:
            sys.modules.pop("bpy", None)
        else:
            sys.modules["bpy"] = old_bpy
        if old_appdata is None:
            os.environ.pop("APPDATA", None)
        else:
            os.environ["APPDATA"] = old_appdata
        shutil.rmtree(temp, ignore_errors=True)


def test_bridge_queue_cancel() -> None:
    module = _load_bridge()
    # _handle 在运行时会 import bpy，测试期间保持假的 bpy 可用
    old_bpy = sys.modules.get("bpy")
    sys.modules["bpy"] = _build_fake_bpy()
    module._STATE["ready"] = True
    executed: list[str] = []
    module._set_addon = lambda *args, **kwargs: (executed.append(args[0]),
                                                 {"ok": True})[1]

    reply = module._handle({"cmd": "set", "module": "demo.addon", "enable": True, "timeout": 0.2})
    check("8 排队任务超时返回已取消",
          reply.get("timeout") is True and reply.get("cancelled") is True, str(reply))
    module._timer()
    check("8 已取消的排队任务之后不会偷偷执行", executed == [], str(executed))

    # 已经开始执行的任务：如实返回“已开始”，不谎称未改动
    started = threading.Event()
    release = threading.Event()

    def blocking_set(*args, **kwargs):
        executed.append(args[0])
        started.set()
        release.wait(3)
        return {"ok": True}

    module._set_addon = blocking_set
    box: dict = {}

    def call_handle():
        box["reply"] = module._handle({"cmd": "set", "module": "demo.addon2", "enable": True,
                                       "timeout": 1.0})

    worker = threading.Thread(target=call_handle)
    worker.start()
    time.sleep(0.1)                 # 等任务入队
    threading.Timer(1.8, release.set).start()
    module._timer()                 # 主线程认领任务并阻塞在 _set_addon
    worker.join(3)
    reply2 = box.get("reply") or {}
    check("8 已开始执行的任务超时如实标记 started",
          reply2.get("timeout") is True and reply2.get("cancelled") is False
          and reply2.get("started") is True, str(reply2))
    check("8 已开始任务不谎称未改动",
          "未改动任何插件" not in str(reply2.get("message")), str(reply2.get("message")))
    if old_bpy is None:
        sys.modules.pop("bpy", None)
    else:
        sys.modules["bpy"] = old_bpy


def main() -> int:
    test_backup_restore()
    test_signature_changes()
    test_shared_classification()
    test_environment_snapshot()
    test_database_corrupt()
    test_live_bridge_instances()
    test_bridge_queue_cancel()
    passed = sum(1 for item in RESULTS if item["ok"])
    total = len(RESULTS)
    print(f"\n{passed}/{total} 通过")
    (ROOT / "tools" / "test_v165_security_results.json").write_text(
        json.dumps({"passed": passed, "total": total, "items": RESULTS},
                   ensure_ascii=False, indent=1), "utf-8")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())