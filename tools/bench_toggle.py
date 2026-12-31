"""测时：Blender 后台启动 vs 真正的启用/禁用+保存偏好。

每个案例都在临时配置副本上跑，不碰用户真实 userpref.blend。
用法：py -3 tools\bench_toggle.py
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

_fixture_root = Path(os.environ.get("BM_TEST_ROOT", "test_fixtures"))


ROOT = Path(__file__).resolve().parent.parent
CASES = [
    ("5.2.4 LTS", str(_fixture_root / "blender-5.2-windows-x64/blender.exe"), "5.2"),
    ("4.5.11 LTS", str(_fixture_root / "blender-4.5/blender.exe"), "4.5"),
]

EXPR = r"""
import bpy, time, json, sys, os
t0 = time.time()
mods = list(bpy.context.preferences.addons.keys())
target = None
for name in mods:
    mod = sys.modules.get(name)
    path = getattr(mod, "__file__", "") or ""
    if path and not path.lower().startswith(os.path.dirname(bpy.app.binary_path).lower()):
        target = name
        break
target = target or (mods[0] if mods else "")
op = 0.0
if target:
    t1 = time.time()
    bpy.ops.preferences.addon_disable(module=target)
    t2 = time.time()
    bpy.ops.wm.save_userpref()
    t3 = time.time()
    op = t3 - t1
    detail = {"target": target, "disable": round(t2 - t1, 3), "save": round(t3 - t2, 3)}
else:
    detail = {"target": None}
print("BM_BENCH=" + json.dumps({"modules": len(mods), "op": round(op, 3), **detail}), flush=True)
"""


def run(version_label: str, exe: str, folder: str, factory: bool) -> dict:
    base = Path(tempfile.mkdtemp(prefix="bm_bench_"))
    config = base / "config"
    src = Path(os.environ["APPDATA"]) / "Blender Foundation" / "Blender" / folder / "config"
    if src.exists():
        shutil.copytree(src, config)
    else:
        config.mkdir(parents=True)
    env = {**os.environ, "BLENDER_USER_CONFIG": str(config),
           "BLENDER_USER_SCRIPTS": str(config / "scripts")}
    args = [exe, "--background", "--disable-crash-handler", "--python-expr", EXPR]
    if factory:
        args.insert(2, "--factory-startup")
    started = time.time()
    out = subprocess.run(args, env=env, cwd=str(Path(exe).parent),
                         capture_output=True, timeout=900).stdout.decode("utf-8", "replace")
    wall = time.time() - started
    payload = {}
    for line in out.splitlines():
        if line.startswith("BM_BENCH="):
            payload = json.loads(line[len("BM_BENCH="):])
    shutil.rmtree(base, ignore_errors=True)
    return {"version": version_label, "factory": factory, "wall": round(wall, 2), **payload}


def main() -> int:
    rows = []
    for label, exe, folder in CASES:
        if not Path(exe).exists():
            print("skip missing", exe)
            continue
        rows.append(run(label, exe, folder, factory=True))
        rows.append(run(label, exe, folder, factory=False))
    for row in rows:
        print(json.dumps(row, ensure_ascii=False))
    out = ROOT / "tools" / "bench_toggle.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=2), "utf-8")
    print("written", out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
