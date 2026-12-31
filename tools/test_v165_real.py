"""Blender 管家 1.6.5 真实环境测试（使用真实 Blender 5.2，隔离临时配置）。

覆盖：
R1 真实插件备份恢复后能被 Blender 5.2 成功加载；
R2 真实插件文件内部的快照指纹变化；
R3 真实插件文件的完整环境快照与差异恢复；
R4 真实 manager.json 副本损坏后的保留与恢复；
R5 两个真实 Blender 实例下的多实例识别、歧义拒绝和按 PID 操作。

所有 Blender 用户配置、插件目录、数据库均为 TEMP 下的副本或临时目录，
不会修改真实 userpref.blend / manager.json。
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.core import addon_scan, backup, live_bridge, prefs_backup  # noqa: E402
from app.models import BlenderVersion  # noqa: E402
from app.services.database import Store  # noqa: E402

_fixture_root = Path(os.environ.get("BM_TEST_ROOT", "test_fixtures"))


RESULTS: list[dict] = []
SHARED_SOURCE = _fixture_root / "plugin/addons"


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS  " if ok else "FAIL  ") + name + ("  | " + detail if detail else ""))
    return bool(ok)


def manager_settings() -> dict:
    path = Path(os.environ["APPDATA"]) / "BlenderManagerCN" / "manager.json"
    return json.loads(path.read_text("utf-8"))


def blender_exe() -> str:
    exe = manager_settings().get("settings", {}).get("last_version_exe", "")
    if not exe or not Path(exe).exists():
        raise SystemExit("找不到 Blender 5.2 可执行文件")
    return exe


def make_version(base: Path, name: str = "5.2.4 LTS") -> BlenderVersion:
    config = base / "config"
    scripts = base / "scripts"
    addons = scripts / "addons"
    extensions = scripts / "extensions" / "user_default"
    for path in (config, addons, extensions):
        path.mkdir(parents=True, exist_ok=True)
    prefs = config / "userpref.blend"
    if not prefs.exists():
        prefs.write_bytes(b"BLENDER" + b"\x00" * 64)
    return BlenderVersion(
        version=name,
        exe=blender_exe(),
        addons_dir=str(addons),
        extensions_dir=str(extensions),
        config_dir=str(config),
        scripts_dir=str(scripts),
        repo_dirs={"user_default": str(extensions)},
    )


def file_hash(path: Path) -> str:
    digest = hashlib.sha1()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def copy_plugin(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"))


def write_guard_plugin(base: Path, marker: Path) -> Path:
    plugin = base / "bm_real_guard"
    plugin.mkdir(parents=True)
    marker_literal = str(marker).replace("\\", "\\\\")
    (plugin / "__init__.py").write_text(
        'bl_info = {"name": "BM Real Guard", "version": (1, 0, 0),\n'
        '           "blender": (2, 80, 0), "category": "Object"}\n'
        '_loaded = False\n'
        'def register():\n'
        '    global _loaded\n'
        '    _loaded = True\n'
        f'    open(r"{marker_literal}", "w").write("registered")\n'
        'def unregister():\n'
        '    global _loaded\n'
        '    _loaded = False\n', "utf-8")
    return plugin


def run_blender(version: BlenderVersion, expression: str, timeout: float = 180.0) -> str:
    env = dict(os.environ)
    env["BLENDER_USER_CONFIG"] = str(version.config_dir)
    env["BLENDER_USER_SCRIPTS"] = str(version.scripts_dir)
    env.pop("BLENDER_USER_EXTENSIONS", None)
    proc = subprocess.run(
        [version.exe, "--background", "--python-expr", expression],
        cwd=str(Path(version.exe).parent), env=env,
        capture_output=True, text=True, timeout=timeout,
        encoding="utf-8", errors="replace")
    return (proc.stdout or "") + "\n" + (proc.stderr or "")


# ---------------------------------------------------------------- R1/R2
def test_real_restore_and_signature() -> None:
    with tempfile.TemporaryDirectory(prefix="bm_real_restore_") as tmp:
        base = Path(tmp)
        version = make_version(base)
        marker = base / "guard_marker.txt"
        source = write_guard_plugin(base / "source", marker)
        record = backup.backup_path(source, "bm_real_guard", "BM Real Guard", "1.0",
                                    "legacy", version.version, str(base / "backups"),
                                    note="真实环境恢复测试")
        result = backup.restore_backup(record, version, str(base / "backups"))
        restored = Path(version.addons_dir) / "bm_real_guard"
        check("R1 真实插件恢复到临时插件目录",
              result.get("ok") is True and (restored / "__init__.py").exists(),
              str(result.get("message")))

        output = run_blender(
            version,
            "import bpy, bm_real_guard; "
            "bpy.ops.preferences.addon_enable(module='bm_real_guard'); "
            "print('BM_REAL_LOADED=' + str(getattr(bm_real_guard, '_loaded', False)))")
        check("R1 恢复后的插件被 Blender 5.2 成功加载",
              "BM_REAL_LOADED=True" in output and marker.exists(),
              "marker=" + str(marker.exists()))

        prefs_backup.clear_signature_cache()
        sig1 = prefs_backup.signature(version)
        write(restored / "notes.txt", "changed inside plugin")
        os.utime(restored / "notes.txt", (time.time() + 5, time.time() + 5))
        sig2 = prefs_backup.signature(version)
        check("R2 真实插件内部文件变化被快照指纹发现", sig1 != sig2)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, "utf-8")


# ---------------------------------------------------------------- R3
def test_real_environment_snapshot() -> None:
    with tempfile.TemporaryDirectory(prefix="bm_real_env_") as tmp:
        base = Path(tmp)
        version = make_version(base / "version")
        store = Store(base / "data" / "manager.json")
        shared = base / "shared" / "addons"
        shared.mkdir(parents=True, exist_ok=True)

        candidates = []
        for item in sorted(SHARED_SOURCE.iterdir(), key=lambda p: p.name.lower()):
            if not item.is_dir() or not (item / "__init__.py").is_file():
                continue
            size = sum(f.stat().st_size for f in item.rglob("*") if f.is_file())
            if size < 6 * 1024 * 1024:
                candidates.append(item)
            if len(candidates) >= 3:
                break
        if not check("R3 找到真实共享插件样本", len(candidates) == 3,
                     str([p.name for p in candidates])):
            return
        for item in candidates:
            copy_plugin(item, shared / item.name)

        addons = addon_scan.scan_version(version, [str(shared)])
        check("R3 真实插件扫描到共享目录内容", len(addons) >= 3, str(len(addons)))
        record = prefs_backup.create_snapshot(
            store, version, reason="真实环境完整快照", extra_dirs=[str(shared)],
            include_addons=True, shared_dirs=[str(shared)])
        check("R3 完整环境快照包含真实插件",
              record.get("env_included") is True and int(record.get("env_addon_count", 0)) == 3,
              str(record.get("env_addon_count")))
        check("R3 快照记录了真实插件文件",
              int(record.get("env_file_count", 0)) > 0, str(record.get("env_file_count")))

        target = shared / candidates[0].name
        first_py = next(target.rglob("*.py"))
        original = file_hash(first_py)
        first_py.write_text(first_py.read_text("utf-8") + "\n# modified for real test\n", "utf-8")
        result = prefs_backup.restore_environment(
            store, record, version, str(base / "backups"), store.add_backup)
        check("R3 真实插件文件差异恢复成功",
              result.get("ok") is True and file_hash(first_py) == original,
              str(result.get("message")))
        check("R3 真实环境恢复产生安全备份", len(result.get("backups", [])) >= 1,
              str(len(result.get("backups", []))))


# ---------------------------------------------------------------- R4
def test_real_database_copy() -> None:
    real_path = Path(os.environ["APPDATA"]) / "BlenderManagerCN" / "manager.json"
    if not check("R4 真实 manager.json 存在", real_path.is_file(), str(real_path)):
        return
    before = file_hash(real_path)
    original = json.loads(real_path.read_text("utf-8"))
    with tempfile.TemporaryDirectory(prefix="bm_real_db_") as tmp:
        data = Path(tmp) / "data"
        data.mkdir()
        path = data / "manager.json"
        shutil.copy2(real_path, path)
        shutil.copy2(real_path, data / "manager_v1_backup.json")
        path.write_bytes(b'{"schema_version": 1, "versions": [ broken')
        store = Store(path)
        check("R4 真实数据库副本损坏后原文件保留",
              store.database_corrupt is True and path.read_bytes().startswith(b'{"schema_version": 1, "versions": [ broken'))
        check("R4 找到真实数据备份并可载入", bool(store.recovered_from),
              str(store.recovered_from))
        settings = original.get("settings") or {}
        ok, message = store.resolve_corrupt(use_backup=True)
        recovered = json.loads(path.read_text("utf-8"))
        same = all(recovered.get("settings", {}).get(key) == value
                   for key, value in settings.items())
        check("R4 真实个性化设置恢复后保持一致", ok is True and same, message)
        check("R4 真实数据库文件未被测试修改", file_hash(real_path) == before)


# ---------------------------------------------------------------- R5
def test_real_multi_instance() -> None:
    exe = blender_exe()
    base_root = Path(tempfile.mkdtemp(prefix="bm_real_multi_"))
    procs: list[subprocess.Popen] = []
    versions: list[BlenderVersion] = []
    try:
        for index in (1, 2):
            base = base_root / f"instance_{index}"
            version = make_version(base, f"5.2.4 LTS #{index}")
            plugin_source = write_guard_plugin(base / "plugin_source", base / "marker.txt")
            copy_plugin(plugin_source, Path(version.addons_dir) / "bm_real_guard")
            ok, message = live_bridge.install(version)
            if not check(f"R5 实例 {index} 桥接安装", ok, message.splitlines()[0]):
                return
            env = dict(os.environ)
            env["BLENDER_USER_CONFIG"] = str(version.config_dir)
            env["BLENDER_USER_SCRIPTS"] = str(version.scripts_dir)
            env.pop("BLENDER_USER_EXTENSIONS", None)
            # 实例 1 用离屏 GUI（可切换插件）；实例 2 用后台进程（只参与多实例歧义判断）
            if index == 1:
                args = [exe, "--window-geometry", "-2600", "-2600", "520", "360",
                        "--python-expr", "import time; time.sleep(240)"]
            else:
                args = [exe, "--background", "--python-expr", "import time; time.sleep(240)"]
            proc = subprocess.Popen(
                args, cwd=str(Path(exe).parent), env=env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            procs.append(proc)
            versions.append(version)

        target_pids = {proc.pid for proc in procs}
        live_version = BlenderVersion(version="5.2.4 LTS", exe=exe)
        found: dict[int, dict] = {}
        deadline = time.time() + 180
        while time.time() < deadline:
            alive = {int(item.get("pid") or 0): item
                     for item in live_bridge.alive_instances(live_version)}
            found = {pid: alive[pid] for pid in target_pids if pid in alive}
            if len(found) == 2:
                break
            time.sleep(0.8)
        check("R5 两个真实 Blender 实例均注册桥接", len(found) == 2,
              str(sorted(found)))

        if len(found) == 2:
            query = live_bridge.query(live_version, use_cache=False)
            check("R5 多实例查询返回歧义并拒绝自动选择",
                  query.get("ok") is False and query.get("ambiguous") is True,
                  str(query.get("error")))
            check("R5 歧义结果包含两个实例",
                  len({item.get("pid") for item in query.get("instances", [])}) >= 2,
                  str(query.get("instances")))
            toggle = live_bridge.toggle(live_version, ["bm_real_guard"], True)
            check("R5 多实例切换被拒绝且不发送操作",
                  toggle.get("ok") is False and toggle.get("ambiguous") is True,
                  str(toggle.get("error")))

            pid = procs[0].pid
            ping = {}
            ping_deadline = time.time() + 300
            while time.time() < ping_deadline:
                ping = live_bridge.ping(live_version, timeout=3.0, pid=pid)
                if ping.get("ok") and ping.get("ready"):
                    break
                time.sleep(1.0)
            check("R5 指定 PID 后真实 ping 成功且主线程就绪",
                  ping.get("ok") is True and int(ping.get("pid") or 0) == pid
                  and ping.get("ready") is True,
                  str(ping.get("error") or ""))
            state = live_bridge.query(live_version, use_cache=False, pid=pid)
            check("R5 指定 PID 后真实状态查询成功",
                  state.get("ok") is True and int(state.get("instance", {}).get("pid") or 0) == pid,
                  str(state.get("error") or ""))

            enabled = live_bridge.toggle(live_version, ["bm_real_guard"], True,
                                         save=True, per_timeout=20.0, pid=pid)
            check("R5 指定 PID 后真实启用插件成功", enabled.get("ok") is True,
                  str(enabled.get("error") or enabled.get("results")))
            state2 = live_bridge.query(live_version, use_cache=False, pid=pid)
            check("R5 启用后真实状态包含该插件",
                  state2.get("ok") is True
                  and "bm_real_guard" in (state2.get("modules") or set()),
                  str(state2.get("error") or ""))
            disabled = live_bridge.toggle(live_version, ["bm_real_guard"], False,
                                          save=True, per_timeout=20.0, pid=pid)
            check("R5 指定 PID 后真实禁用插件成功", disabled.get("ok") is True,
                  str(disabled.get("error") or disabled.get("results")))
            state3 = live_bridge.query(live_version, use_cache=False, pid=pid)
            check("R5 禁用后真实状态不再包含该插件",
                  state3.get("ok") is True
                  and "bm_real_guard" not in (state3.get("modules") or set()),
                  str(state3.get("error") or ""))
    finally:
        for proc in procs:
            try:
                proc.terminate()
            except Exception:
                pass
        for proc in procs:
            try:
                proc.wait(timeout=15)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        time.sleep(1.0)
        try:
            live_bridge.prune_stale()
        except Exception:
            pass
        shutil.rmtree(base_root, ignore_errors=True)


def main() -> int:
    test_real_restore_and_signature()
    test_real_environment_snapshot()
    test_real_database_copy()
    test_real_multi_instance()
    passed = sum(1 for item in RESULTS if item["ok"])
    total = len(RESULTS)
    print(f"\n{passed}/{total} 通过")
    (ROOT / "tools" / "test_v165_real_results.json").write_text(
        json.dumps({"passed": passed, "total": total, "items": RESULTS},
                   ensure_ascii=False, indent=2), "utf-8")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())