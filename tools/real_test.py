"""V2 真实功能验证脚本（不启动图形界面）。

覆盖：
1. 真实 Blender 版本探测（测试目录下的便携版）
2. 真实插件扫描（5.2 用户目录 + 共享插件目录 额外目录）
3. 后台兼容性测试：传统插件 / 扩展 / 坏插件 / 超时 / 缺文件 / 低版本不支持扩展
4. 启用/禁用的真实写入与 userpref.blend 回读（隔离配置目录）
5. 安装器：ZIP（传统/扩展/单文件/越界路径）、文件夹、单文件
6. 备份、恢复、跨版本迁移
7. 第一版 JSON 数据迁移

结果写入 tools/real_test_results.json，日志在 tools/real_test_data/logs。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core import addon_scan, backup, blender_probe, installer, prefs_state, tester  # noqa: E402
from app.models import AddonInfo, BlenderVersion, new_id  # noqa: E402
from app.services.database import Store  # noqa: E402

_fixture_root = Path(os.environ.get("BM_TEST_ROOT", "test_fixtures"))


PROBE_DIR = ROOT / "tools" / "blender_probe"
DATA = ROOT / "tools" / "real_test_data"
BLENDER_ROOT = _fixture_root
EXTRA_ADDONS = _fixture_root / "plugin/addons"

RESULTS: dict = {"started_at": time.strftime("%Y-%m-%d %H:%M:%S"), "steps": {}, "checks": []}


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS["checks"].append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + ("  " + detail if detail else ""))


def copy(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def prepare() -> None:
    if DATA.exists():
        shutil.rmtree(DATA)
    (DATA / "scripts" / "addons").mkdir(parents=True)
    (DATA / "extensions" / "user_default").mkdir(parents=True)
    (DATA / "logs").mkdir(parents=True)
    (DATA / "backups").mkdir(parents=True)
    (DATA / "config_iso").mkdir(parents=True)
    copy(PROBE_DIR / "bm_legacy_test", DATA / "scripts" / "addons" / "bm_legacy_test")
    copy(PROBE_DIR / "bm_test_ext", DATA / "extensions" / "user_default" / "bm_test_ext")
    broken = DATA / "scripts" / "addons" / "bm_broken"
    broken.mkdir()
    (broken / "__init__.py").write_text(
        'bl_info = {"name": "BM Broken Test", "version": (1, 0, 0),\n'
        '           "blender": (2, 80, 0), "category": "Object"}\n'
        "def register():\n    raise RuntimeError('simulated register failure')\n"
        "def unregister():\n    pass\n", "utf-8")
    slow = DATA / "scripts" / "addons" / "bm_slow"
    slow.mkdir()
    (slow / "__init__.py").write_text(
        'bl_info = {"name": "BM Slow Test", "version": (1, 0, 0), "blender": (2, 80, 0)}\n'
        "import time\n"
        "def register():\n    time.sleep(40)\n"
        "def unregister():\n    pass\n", "utf-8")
    module_py = DATA / "single_mod.py"
    module_py.write_text('bl_info = {"name": "BM Single Module", "version": (1, 0, 0)}\n', "utf-8")


def make_version(info: dict) -> BlenderVersion:
    return blender_probe.probe_to_version(info)


def step_probe() -> dict[str, BlenderVersion]:
    t0 = time.time()
    infos = []
    exes = blender_probe.find_blender_exes(BLENDER_ROOT, max_depth=4, limit=20)
    print("found exes:", [str(x) for x in exes])
    for exe in exes:
        t1 = time.time()
        info = blender_probe.probe_blender(exe, timeout=45)
        info["probe_seconds"] = round(time.time() - t1, 1)
        infos.append(info)
        print(f"probe {exe}: {info['version']} verified={info['verified']} {info['probe_seconds']}s")
    by_version = {}
    for info in infos:
        if info["verified"]:
            version = make_version(info)
            key = version.short_version
            if key not in by_version:
                by_version[key] = version
    RESULTS["steps"]["probe"] = {
        "seconds": round(time.time() - t0, 1),
        "count": len(infos),
        "verified": sum(1 for x in infos if x["verified"]),
        "items": [{k: info.get(k) for k in ("exe", "version", "verified", "python_version",
                                             "addons_dir", "extensions_dir", "config_dir",
                                             "probe_seconds", "note")} for info in infos],
    }
    check("探测全部 Blender 便携版", len(infos) >= 7 and all(x["verified"] for x in infos),
          f"{len(infos)} 个，已验证 {sum(1 for x in infos if x['verified'])} 个")
    return by_version


def step_scan(v52: BlenderVersion) -> tuple[list[AddonInfo], list[AddonInfo]]:
    real = addon_scan.scan_version(v52)
    extra = addon_scan.scan_version(v52, [str(EXTRA_ADDONS)])
    RESULTS["steps"]["scan"] = {
        "real_addons": len(real),
        "with_extra": len(extra),
        "extra_only": len([a for a in extra if str(EXTRA_ADDONS).lower() in a.path.lower()]),
        "kinds": {kind: len([a for a in extra if a.kind == kind]) for kind in {a.kind for a in extra}},
        "readonly": len([a for a in extra if a.readonly]),
        "sample": [{"name": a.name, "module": a.module, "kind": a.kind, "version": a.version,
                    "path": a.path} for a in extra[:8]],
    }
    check("扫描 5.2 用户插件与扩展", len(real) > 0, f"{len(real)} 个")
    check("扫描额外插件目录 共享插件目录", len(extra) > len(real),
          f"{len(extra)} 个（含额外 {len(extra) - len(real)}）")
    return real, extra


def find_addon(items: list[AddonInfo], module: str) -> AddonInfo | None:
    return next((a for a in items if a.module == module), None)


def step_tests(versions: dict[str, BlenderVersion], addons: list[AddonInfo]) -> None:
    base = DATA / "scripts" / "addons"
    good = addon_scan.parse_addon_folder(base / "bm_legacy_test", "legacy", "bm_legacy_test")
    broken = addon_scan.parse_addon_folder(base / "bm_broken", "legacy", "bm_broken")
    slow = addon_scan.parse_addon_folder(base / "bm_slow", "legacy", "bm_slow")
    ext = addon_scan.parse_addon_folder(DATA / "extensions" / "user_default" / "bm_test_ext",
                                        "extension", "bl_ext.user_default.bm_test_ext",
                                        repo="user_default")

    def ext_version(version: BlenderVersion) -> BlenderVersion:
        copy_v = BlenderVersion.from_dict(version.to_dict())
        copy_v.extensions_dir = str(DATA / "extensions" / "user_default")
        copy_v.repo_dirs = {"user_default": str(DATA / "extensions" / "user_default")}
        return copy_v

    cases = []
    for key in ("5.2", "4.5", "3.6"):
        if key in versions:
            cases.append((f"{key} 传统插件 正常", versions[key], good, 60, "success"))
    if "5.2" in versions:
        cases += [
            ("5.2 传统插件 register 抛异常", versions["5.2"], broken, 60, "failed"),
            ("5.2 扩展 正常", ext_version(versions["5.2"]), ext, 60, "success"),
            ("5.2 插件缺文件", versions["5.2"],
             AddonInfo(name="不存在", module="bm_missing", path=str(DATA / "nope"), kind="legacy"), 20, "failed"),
            ("5.2 超时终止", versions["5.2"], slow, 8, "error"),
        ]
    if "4.5" in versions:
        cases.append(("4.5 扩展 正常", ext_version(versions["4.5"]), ext, 60, "success"))
    if "3.6" in versions:
        cases.append(("3.6 扩展 不支持", versions["3.6"], ext, 20, "failed"))

    items = []
    for label, version, addon, timeout, expected in cases:
        t0 = time.time()
        result = tester.run_addon_test(version, addon, timeout, str(DATA / "logs"), trigger="selftest")
        ok = result.status == expected
        items.append({
            "label": label, "expected": expected, "status": result.status, "ok": ok,
            "duration_s": round(time.time() - t0, 1), "exit_code": result.exit_code,
            "timed_out": result.timed_out, "message": result.message,
            "log_path": result.log_path, "module": addon.module, "kind": addon.kind,
        })
        print(f"test {label}: {result.status} ({time.time()-t0:.1f}s) {result.message[:100]}")
        check("测试 " + label, ok, f"{result.status} / {result.message[:80]}")
        time.sleep(0.2)
    RESULTS["steps"]["tests"] = items


def step_toggle(v52: BlenderVersion, addons: list[AddonInfo]) -> None:
    iso = BlenderVersion.from_dict(v52.to_dict())
    iso.config_dir = str(DATA / "config_iso")
    iso.scripts_dir = str(DATA / "scripts")
    iso.addons_dir = str(DATA / "scripts" / "addons")
    iso.extensions_dir = str(DATA / "extensions" / "user_default")
    iso.repo_dirs = {"user_default": str(DATA / "extensions" / "user_default")}
    addon = addon_scan.parse_addon_folder(DATA / "scripts" / "addons" / "bm_legacy_test",
                                          "legacy", "bm_legacy_test")
    os.environ["BLENDER_USER_CONFIG"] = iso.config_dir
    os.environ["BLENDER_USER_SCRIPTS"] = iso.scripts_dir
    os.environ["BLENDER_USER_EXTENSIONS"] = str(DATA / "extensions")

    before = prefs_state.read_enabled(iso, [addon.module])
    out_on = tester.toggle_addon(iso, addon, True, 180, str(DATA / "logs"))
    after_on = prefs_state.read_enabled(iso, [addon.module])
    out_off = tester.toggle_addon(iso, addon, False, 180, str(DATA / "logs"))
    after_off = prefs_state.read_enabled(iso, [addon.module])
    RESULTS["steps"]["toggle"] = {
        "before_status": before.status, "enable": out_on, "after_enable": after_on.status,
        "after_enable_value": after_on.is_enabled(addon.module),
        "disable": out_off, "after_disable": after_off.status,
        "after_disable_value": after_off.is_enabled(addon.module),
        "prefs_path": after_off.prefs_path,
    }
    check("启用插件真实写入并回读", bool(out_on.get("ok")) and after_on.is_enabled(addon.module) is True,
          f"ok={out_on.get('ok')} saved={out_on.get('saved')} 回读={after_on.is_enabled(addon.module)}")
    check("禁用插件真实写入并回读", bool(out_off.get("ok")) and after_off.is_enabled(addon.module) is False,
          f"ok={out_off.get('ok')} 回读={after_off.is_enabled(addon.module)}")


def fake_version(base: BlenderVersion, root: Path, version_text: str = "4.5.0") -> BlenderVersion:
    v = BlenderVersion.from_dict(base.to_dict())
    v.version = version_text
    v.version_tuple = [int(x) for x in version_text.split(".")[:3]]
    v.addons_dir = str(root / "scripts" / "addons")
    v.scripts_dir = str(root / "scripts")
    v.extensions_dir = str(root / "extensions" / "user_default")
    v.repo_dirs = {"user_default": v.extensions_dir}
    v.config_dir = str(root / "config")
    return v


def make_zip(src: Path, zip_path: Path, arc_root: str) -> None:
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for file in src.rglob("*"):
            if file.is_file():
                zf.write(file, f"{arc_root}/{file.relative_to(src).as_posix()}")


def step_install(v45: BlenderVersion) -> None:
    root45 = DATA / "fake45"
    version = fake_version(v45, root45)
    zip_legacy = DATA / "zip_legacy.zip"
    make_zip(DATA / "scripts" / "addons" / "bm_legacy_test", zip_legacy, "bm_legacy_test")
    zip_ext = DATA / "zip_ext.zip"
    make_zip(DATA / "extensions" / "user_default" / "bm_test_ext", zip_ext, "bm_test_ext")
    zip_single = DATA / "zip_single.zip"
    with zipfile.ZipFile(zip_single, "w") as zf:
        zf.write(DATA / "single_mod.py", "single_mod.py")
    zip_slip = DATA / "zip_slip.zip"
    with zipfile.ZipFile(zip_slip, "w") as zf:
        zf.writestr("bm_legacy_test/__init__.py", (DATA / "scripts" / "addons" / "bm_legacy_test"
                                                   / "__init__.py").read_text("utf-8"))
        zf.writestr("../../evil_outside.txt", "should never be written")

    analysis_legacy = installer.analyze_zip(zip_legacy)
    analysis_ext = installer.analyze_zip(zip_ext)
    analysis_single = installer.analyze_zip(zip_single)
    r1 = installer.install_zip(version, str(zip_legacy), "auto", False, None, str(DATA / "logs"), analysis_legacy)
    r2 = installer.install_zip(version, str(zip_ext), "auto", False, None, str(DATA / "logs"), analysis_ext)
    r3 = installer.install_zip(version, str(zip_single), "auto", False, None, str(DATA / "logs"), analysis_single)
    slip_version = fake_version(v45, DATA / "fake_slip")
    r4 = installer.install_zip(slip_version, str(zip_slip), "auto", False, None, str(DATA / "logs"))
    r5 = installer.install_folder(version, str(DATA / "scripts" / "addons" / "bm_broken"), "auto", False,
                                  None, str(DATA / "logs"))
    py_version = fake_version(v45, DATA / "fake_py")
    r6 = installer.install_py(py_version, str(DATA / "single_mod.py"), False, None, str(DATA / "logs"))
    r7 = installer.install_folder(version, str(DATA / "scripts" / "addons" / "bm_legacy_test"), "auto",
                                  True, None, str(DATA / "logs"))
    outside_hits = [str(p) for p in DATA.rglob("evil_outside.txt")]
    RESULTS["steps"]["install"] = {
        "analysis": {"legacy": analysis_legacy.kind, "ext": analysis_ext.kind,
                     "single": analysis_single.kind},
        "legacy": r1, "extension": r2, "single": r3, "zip_slip": r4,
        "folder": r5, "py": r6, "overwrite": r7,
        "outside_exists": bool(outside_hits), "outside_hits": outside_hits,
    }
    RESULTS["steps"]["install"].pop("analysis", None)
    for key, value in RESULTS["steps"]["install"].items():
        if isinstance(value, dict):
            value.pop("analysis", None)
    check("ZIP 安装传统插件", bool(r1.get("ok")) and Path(r1["installed_path"]).exists(), r1["message"])
    check("ZIP 安装扩展到 user_default", bool(r2.get("ok")) and "extensions" in r2["installed_path"],
          r2["message"])
    check("ZIP 安装单文件插件", bool(r3.get("ok")) and r3["installed_path"].endswith(".py"), r3["message"])
    check("ZIP 越界路径被拦截", not outside_hits,
          f"安装结果 ok={r4.get('ok')} 外部文件={outside_hits} {r4.get('message','')}")
    check("文件夹安装", bool(r5.get("ok")), r5["message"])
    check("单文件安装", bool(r6.get("ok")), r6["message"])
    check("覆盖安装(带备份回调为空)", bool(r7.get("ok")), r7["message"])


def step_backup(v45: BlenderVersion) -> None:
    src_addon = find_addon(addon_scan.scan_version(fake_version(v45, DATA / "fake45")), "bm_legacy_test")
    if src_addon is None:
        src_addon = addon_scan.parse_addon_folder(DATA / "scripts" / "addons" / "bm_legacy_test",
                                                  "legacy", "bm_legacy_test")
    rec = backup.backup_addon(src_addon, v45, str(DATA / "backups"), note="自测备份")
    target = fake_version(v45, DATA / "fake36_restore", "4.5.1")
    restored = backup.restore_backup(rec, target, str(DATA / "backups"))
    target_file = Path(restored.get("target", "")) / "__init__.py"
    check("备份插件为 ZIP", Path(rec.archive_path).exists() and rec.size_bytes > 0,
          f"{rec.size_bytes} bytes")
    check("恢复备份到其他目录", bool(restored.get("ok")) and target_file.exists(), restored.get("message", ""))

    plan = backup.plan_migration(fake_version(v45, DATA / "fake45"),
                                 fake_version(v45, DATA / "fake36_mig"), [src_addon])
    mig = backup.migrate(fake_version(v45, DATA / "fake45"), fake_version(v45, DATA / "fake36_mig"),
                         [src_addon], str(DATA / "backups"), log_dir=str(DATA / "logs"))
    migrated_file = Path(mig["results"][0]["target"]) / "__init__.py"
    check("跨版本迁移复制插件", mig["success"] == 1 and migrated_file.exists()
          and (DATA / "scripts" / "addons" / "bm_legacy_test" / "__init__.py").exists(),
          f"success={mig['success']} failed={mig['failed']}")
    ext_addon = addon_scan.parse_addon_folder(DATA / "extensions" / "user_default" / "bm_test_ext",
                                              "extension", "bl_ext.user_default.bm_test_ext")
    blocked = backup.plan_migration(fake_version(v45, DATA / "fake45"),
                                    fake_version(v45, DATA / "fake36_mig", "3.6.0"), [ext_addon])
    check("扩展到 3.6 迁移被阻止", blocked[0].status == "blocked", blocked[0].message)
    RESULTS["steps"]["backup"] = {
        "record": rec.to_dict(), "restore": restored, "migration": mig,
        "plan": [{"module": p.addon.module, "status": p.status, "target": p.target_path} for p in plan],
        "blocked": {"status": blocked[0].status, "message": blocked[0].message},
        "source_intact": (DATA / "scripts" / "addons" / "bm_legacy_test" / "__init__.py").exists(),
    }


def step_migration_json() -> None:
    v1 = DATA / "v1_store" / "manager.json"
    v1.parent.mkdir(parents=True, exist_ok=True)
    v1.write_text(json.dumps({
        "versions": [{"version": "5.2.4 LTS", "exe": str(_fixture_root / "blender-5.2-windows-x64/blender.exe"),
                      "verified": True},
                     {"version": "4.5.11 LTS", "exe": str(_fixture_root / "blender-4.5/blender.exe"),
                      "verified": True}],
        "settings": {"last_version": str(_fixture_root / "blender-5.2-windows-x64/blender.exe")},
        "custom_field": {"keep": True},
    }, ensure_ascii=False), "utf-8")
    store = Store(v1)
    data = store.data
    check("第一版数据迁移保留版本", len(store.versions) == 2 and data["schema_version"] == 2,
          f"schema={data['schema_version']} versions={len(store.versions)}")
    check("第一版数据迁移生成备份", (v1.parent / "manager_v1_backup.json").exists(),
          str(v1.parent / "manager_v1_backup.json"))
    check("未知字段被保留", data.get("custom_field") == {"keep": True}, str(data.get("custom_field")))
    RESULTS["steps"]["migration_json"] = {
        "schema_version": data["schema_version"], "versions": [v.version for v in store.versions],
        "backup_exists": (v1.parent / "manager_v1_backup.json").exists(),
        "settings": data.get("settings"), "unknown_kept": data.get("custom_field"),
    }


def main() -> int:
    prepare()
    versions = step_probe()
    if "5.2" not in versions:
        print("5.2 未探测成功，停止")
        return 2
    addons, extra = step_scan(versions["5.2"])
    step_tests(versions, extra)
    step_toggle(versions["5.2"], extra)
    step_install(versions["4.5"] if "4.5" in versions else versions["5.2"])
    step_backup(versions["4.5"] if "4.5" in versions else versions["5.2"])
    step_migration_json()
    RESULTS["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    RESULTS["summary"] = {
        "total": len(RESULTS["checks"]),
        "passed": sum(1 for c in RESULTS["checks"] if c["ok"]),
        "failed": sum(1 for c in RESULTS["checks"] if not c["ok"]),
    }
    out = ROOT / "tools" / "real_test_results.json"
    out.write_text(json.dumps(RESULTS, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps(RESULTS["summary"], ensure_ascii=False))
    print("written", out)
    return 0 if RESULTS["summary"]["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
