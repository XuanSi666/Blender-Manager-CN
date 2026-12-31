"""跨版本验证：4.5 / 3.6 / 5.1 的桥接是否都能加载并返回实时模块。

用各版本真实 config 的副本 + 临时 scripts 目录，不碰用户真实配置。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.core import live_bridge, winproc  # noqa: E402
from app.models import BlenderVersion  # noqa: E402

_fixture_root = Path(os.environ.get("BM_TEST_ROOT", "test_fixtures"))


CASES = [
    ("4.5.11 LTS", str(_fixture_root / "blender-4.5/blender.exe"), "4.5"),
    ("3.6.23", str(_fixture_root / "blender-3.6/blender.exe"), "3.6"),
    ("5.1.1", str(_fixture_root / "blender-5.1.1-windows-x64/blender-5.1.1-windows-x64/blender.exe"), "5.1"),
]

results = []


def check(name, ok, detail=""):
    results.append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + (f" :: {detail}" if detail else ""))


def run_case(label: str, exe: str, folder: str) -> None:
    exe_path = Path(exe)
    if not exe_path.exists():
        check(f"{label} 可执行文件存在", False, exe)
        return
    src_config = Path(os.environ["APPDATA"]) / "Blender Foundation" / "Blender" / folder / "config"
    if not src_config.exists():
        check(f"{label} 存在用户配置", False, str(src_config))
        return
    base = Path(tempfile.mkdtemp(prefix=f"bm_live_{folder}_"))
    config = base / "config"
    shutil.copytree(src_config, config)
    scripts = config / "scripts"
    version = BlenderVersion(version=label, exe=str(exe_path), config_dir=str(config),
                             scripts_dir=str(scripts))
    ok, message = live_bridge.install(version)
    check(f"{label} 桥接安装", ok, message.splitlines()[0])
    env = {**os.environ, "BLENDER_USER_CONFIG": str(config),
           "BLENDER_USER_SCRIPTS": str(scripts)}
    proc = subprocess.Popen([str(exe_path), "--background", "--python-expr", "import time; time.sleep(30)"],
                            cwd=str(exe_path.parent), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        instance = None
        deadline = time.time() + 180
        while time.time() < deadline:
            if winproc.processes_for_exe(str(exe_path)):
                found = live_bridge.alive_instances(version)
                if found:
                    instance = found[0]
                    break
            time.sleep(0.5)
        check(f"{label} 运行实例注册桥接", instance is not None,
              json.dumps({k: v for k, v in (instance or {}).items() if k != "token"}, ensure_ascii=False))
        if instance:
            reply = live_bridge.query(version, use_cache=False)
            modules = reply.get("modules") or set()
            check(f"{label} 实时查询返回模块", bool(reply.get("ok")) and len(modules) > 0,
                  f"{len(modules)} 个模块；{reply.get('error') or ''}")
            check(f"{label} 返回实例路径与所选 exe 一致",
                  str(reply.get("instance", {}).get("pid")) == str(instance.get("pid")),
                  f"pid={reply.get('instance', {}).get('pid')}")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:
            proc.kill()
        time.sleep(1.0)
        shutil.rmtree(base, ignore_errors=True)


def main() -> int:
    for label, exe, folder in CASES:
        print(f"\n=== {label} ===")
        run_case(label, exe, folder)
    passed = sum(1 for r in results if r["ok"])
    print(f"\n{passed}/{len(results)} 通过")
    out = ROOT / "tools" / "test_bridge_versions.json"
    out.write_text(json.dumps({"passed": passed, "total": len(results), "results": results},
                              ensure_ascii=False, indent=2), "utf-8")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
