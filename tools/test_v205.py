"""V2.0.5 测试：在“运行中的 Blender 内部直接切换插件”。

A 部分（纯逻辑，不启动 Blender）：桥接 1.1 的命令分派、后台模式拒绝、编排层三路选择。
B 部分（真实 Blender 5.2 GUI，临时配置副本）：桥接 1.1 在主线程真实执行 disable/enable +
save_userpref，并测耗时；全程不改动真实的用户偏好文件。

用法：cd 到项目根，py -3 tools/test_v205.py
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS  " if ok else "FAIL  ") + name + ("  | " + detail if detail else ""))
    return bool(ok)


# ---------------------------------------------------------------- 工具
def request(port: int, token: str, payload: dict, timeout: float = 30.0) -> dict:
    body = dict(payload)
    body["token"] = token
    with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout) as sock:
        sock.sendall((json.dumps(body, ensure_ascii=False) + "\n").encode("utf-8"))
        data = b""
        while b"\n" not in data:
            chunk = sock.recv(65536)
            if not chunk:
                break
            data += chunk
    line = data.split(b"\n")[0].decode("utf-8", "replace").strip()
    return json.loads(line) if line else {"ok": False, "error": "空响应"}


def cleanup_instance(pid: int | None = None) -> None:
    """删掉假 bpy / 被测 Blender 留下的实例文件，避免管理器看到幽灵实例。"""
    path = (Path(os.environ["APPDATA"]) / "BlenderManagerCN" / "bridge"
            / f"instance_{pid or os.getpid()}.json")
    try:
        path.unlink()
    except Exception:
        pass


def load_manager_settings() -> dict:
    path = Path(os.environ.get("APPDATA", "")) / "BlenderManagerCN" / "manager.json"
    return json.loads(path.read_text("utf-8"))


def blender_exe() -> str:
    exe = load_manager_settings().get("settings", {}).get("last_version_exe", "")
    if not exe or not Path(exe).exists():
        raise SystemExit("找不到 5.2 的 blender.exe")
    return exe


# ---------------------------------------------------------------- A：桥接逻辑
def build_fake_bpy(background: bool):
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

    app = types.SimpleNamespace(
        binary_path="C:/fake/blender.exe",
        version_string="5.2.4",
        background=background,
        timers=_Timers(),
        handlers=_Handlers(),
        version=(5, 2, 4),
    )
    bpy.app = app
    bpy.context = _Ctx()
    bpy.ops = types.SimpleNamespace()
    return bpy


def load_bridge_module(background: bool, monkey_toggle=None):
    import importlib.util

    sys.modules["bpy"] = build_fake_bpy(background)
    path = ROOT / "app" / "core" / "bridge" / "bm_bridge.py"
    spec = importlib.util.spec_from_file_location("bm_bridge_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def part_a() -> None:
    cleanup_instance()
    module = load_bridge_module(background=True)
    ping = module._handle({"cmd": "ping"})
    check("A1 桥接版本为 1.1", ping.get("bridge") == "1.1", str(ping.get("bridge")))
    check("A2 后台模式 ping 标记 can_toggle=False", ping.get("can_toggle") is False)
    reply = module._handle({"cmd": "set", "module": "demo.addon", "enable": True})
    check("A3 后台模式拒绝 set 并说明原因",
          reply.get("ok") is False and "后台模式" in str(reply.get("error")), str(reply.get("error")))
    reply = module._handle({"cmd": "bogus"})
    check("A4 未知命令返回错误", reply.get("ok") is False)

    module2 = load_bridge_module(background=False)
    calls = []

    def fake_save():
        calls.append("save")
        return {"ok": True, "saved": True}

    module2._save_prefs = fake_save
    module2._STATE["ready"] = True   # 模拟 Blender 已完成启动
    import threading

    box: dict = {}

    def call():
        box["reply"] = module2._handle({"cmd": "save", "timeout": 5})

    thread = threading.Thread(target=call)
    thread.start()
    time.sleep(0.2)
    module2._timer()          # 模拟 Blender 主线程的定时器回调
    thread.join(5)
    reply = box.get("reply") or {}
    check("A5 save 经由主线程任务队列执行", reply.get("ok") is True and calls == ["save"], str(reply))

    # 非法模块名必须在桥接侧被拒（避免拼出奇怪路径/模块）
    bad = module2._set_addon("../../evil", True, False)
    check("A6 非法模块名被拒绝", bad.get("ok") is False and "非法" in str(bad.get("message")), str(bad))

    module3 = load_bridge_module(background=False)
    reply = module3._handle({"cmd": "set", "module": "demo.addon", "enable": True})
    check("A6b Blender 还没进入事件循环时拒绝切换并说明",
          reply.get("ok") is False and reply.get("not_ready") and "启动" in str(reply.get("message")),
          str(reply.get("message")))

    # 等待方超时后，任务必须被取消，不能在之后偷偷执行
    module4 = load_bridge_module(background=False)
    module4._STATE["ready"] = True
    reply = module4._handle({"cmd": "set", "module": "demo.addon", "enable": True, "timeout": 1.0})
    check("A6c 超时时返回 timeout 标记并取消任务",
          reply.get("timeout") is True and reply.get("ok") is False and reply.get("cancelled") is True, str(reply))


def part_a_orchestrator() -> None:
    from app.core import addon_toggle, live_bridge
    from app.models import BlenderVersion

    version = BlenderVersion(exe="C:/fake/blender.exe", version="5.2.4 LTS")
    plan = addon_toggle.plan(None)
    check("A7 未选版本 → blocked", plan["mode"] == addon_toggle.MODE_BLOCKED)

    original = (live_bridge.is_running, live_bridge.supports_toggle)
    try:
        live_bridge.is_running = lambda v: False
        check("A8 未运行 → background", addon_toggle.plan(version)["mode"] == addon_toggle.MODE_BACKGROUND)

        live_bridge.is_running = lambda v: True
        live_bridge.supports_toggle = lambda v: (False, "运行中的 Blender 加载的是旧版桥接 v1.0", {})
        plan = addon_toggle.plan(version)
        check("A9 运行中但桥接旧 → blocked", plan["mode"] == addon_toggle.MODE_BLOCKED, plan["reason"])

        live_bridge.supports_toggle = lambda v: (True, "", {"bridge": "1.1"})
        check("A10 运行中且桥接 1.1 → live", addon_toggle.plan(version)["mode"] == addon_toggle.MODE_LIVE)

        class _Addon:
            def __init__(self, module):
                self.module = module
                self.name = module

        addons = [_Addon("a.one"), _Addon("a.two")]
        live_bridge.query = lambda v, timeout=3.0, use_cache=False: {"ok": True, "modules": ["a.one"]}
        live_bridge.toggle = lambda v, modules, enable, save=True: {
            "ok": True, "unsupported": False, "instance": {"pid": 1, "version": "5.2.4"},
            "results": {m: {"ok": True, "before": False, "after": True, "saved": True, "message": ""}
                        for m in modules}}
        mode, results = addon_toggle.toggle(version, addons, True, 60, "", addon_toggle.MODE_LIVE)
        skipped = [r for a, r in results if r.get("skipped")]
        done = [r for a, r in results if not r.get("skipped")]
        check("A11 live 路径跳过已是目标状态的插件", mode == addon_toggle.MODE_LIVE and len(skipped) == 1,
              f"skipped={len(skipped)} done={len(done)}")
        check("A12 live 结果带 mode/verified/duration", all(r.get("mode") == "live" for _a, r in results)
              and all(r.get("verified") for r in done) and all(r.get("duration_ms") is not None for _a, r in results))

        live_bridge.toggle = lambda v, modules, enable, save=True: {
            "ok": False, "unsupported": True, "results": {}, "instance": {}, "error": ""}
        mode, results = addon_toggle.toggle(version, [_Addon("a.three")], True, 60, "", addon_toggle.MODE_LIVE)
        check("A13 旧桥接返回 unsupported → 每条都失败并说明",
              all(not r.get("ok") and "旧版桥接" in r.get("message", "") for _a, r in results))

        live_bridge.supports_toggle = lambda v: (False, "实时桥接无响应", {})
        mode, results = addon_toggle.toggle(version, [_Addon("a.four")], True, 60, "")
        blocked = results[0][1]
        check("A14 blocked 路径不静默回退后台，并提示手动处理",
              mode == addon_toggle.MODE_BLOCKED and blocked.get("blocked")
              and "手动" in blocked.get("message", ""))
    finally:
        live_bridge.is_running, live_bridge.supports_toggle = original


# ---------------------------------------------------------------- B：真实 Blender
TEST_MODULE = "bm_v205_toggle"


def prepare_temp(work: Path) -> tuple[Path, Path]:
    """准备精简临时配置：不复制真实插件库，只注入一个可切换测试插件。

    复制完整真实配置会加载 100+ 第三方插件（部分插件会反复写文件/联网），
    导致 GUI 启动被阻塞，无法稳定验证桥接。这里使用空配置 + 测试插件。
    """
    config = work / "config"
    scripts = work / "scripts"
    if work.exists():
        shutil.rmtree(work, ignore_errors=True)
    for path in (config, scripts / "addons", scripts / "startup"):
        path.mkdir(parents=True, exist_ok=True)

    addon = scripts / "addons" / TEST_MODULE
    addon.mkdir(parents=True, exist_ok=True)
    (addon / "__init__.py").write_text(
        'bl_info = {"name": "BM V205 Toggle Test", "version": (1, 0, 0),\n'
        '           "blender": (2, 80, 0), "category": "Object"}\n'
        'def register():\n    pass\n'
        'def unregister():\n    pass\n', "utf-8")

    bridge = (ROOT / "app" / "core" / "bridge" / "bm_bridge.py").read_text("utf-8")
    (scripts / "startup" / "bm_bridge.py").write_text(bridge, "utf-8")
    (scripts / "startup" / "zz_bm_prepare.py").write_text(
        'import bpy, os, sys, traceback, addon_utils\n'
        '_addons = os.path.join(os.environ.get("BLENDER_USER_SCRIPTS", ""), "addons")\n'
        'if _addons and _addons not in sys.path:\n'
        '    sys.path.insert(0, _addons)\n'
        'def _bm_prepare(*_args):\n'
        '    try:\n'
        '        getattr(addon_utils, "modules_refresh", lambda: None)()\n'
        f'        bpy.ops.preferences.addon_enable(module="{TEST_MODULE}")\n'
        '        bpy.ops.wm.save_userpref()\n'
        '    except Exception:\n'
        '        traceback.print_exc()\n'
        '    return None\n'
        '_bm_prepare()\n'
        'bpy.app.handlers.load_post.append(_bm_prepare)\n', "utf-8")
    return config, scripts


def wait_instance(pid: int, timeout: float) -> dict:
    path = Path(os.environ["APPDATA"]) / "BlenderManagerCN" / "bridge" / f"instance_{pid}.json"
    started = time.time()
    while time.time() - started < timeout:
        if path.exists():
            try:
                data = json.loads(path.read_text("utf-8"))
                if data.get("pid") == pid:
                    return data
            except Exception:
                pass
        time.sleep(0.5)
    return {}


def pick_addon(modules: list[str]) -> str:
    if TEST_MODULE in modules:
        return TEST_MODULE
    return ""


def part_b() -> None:
    exe = blender_exe()
    work = Path(os.environ["TEMP"]) / "bm_v205_test"
    config, scripts = prepare_temp(work)
    check("B1 精简临时配置已准备好（不影响真实 userpref）",
          (scripts / "startup" / "bm_bridge.py").exists()
          and (scripts / "addons" / TEST_MODULE / "__init__.py").exists())

    env = dict(os.environ)
    env["BLENDER_USER_CONFIG"] = str(config)
    env["BLENDER_USER_SCRIPTS"] = str(scripts)
    env.pop("BLENDER_USER_EXTENSIONS", None)
    log = work / "blender.out"
    started = time.time()
    with open(log, "wb") as handle:
        proc = subprocess.Popen([exe, "--window-geometry", "-2600", "-2600", "520", "360"],
                                stdout=handle, stderr=subprocess.STDOUT, cwd=str(Path(exe).parent), env=env)
    info = wait_instance(proc.pid, 600)
    startup_s = time.time() - started
    if not check("B2 运行中的 Blender 启动了桥接", bool(info), f"pid={proc.pid} 启动 {startup_s:.1f}s"):
        proc.kill()
        return
    port, token = info["port"], info["token"]
    check("B3 实例文件记录桥接版本 1.1", info.get("bridge") == "1.1", str(info.get("bridge")))

    ping = request(port, token, {"cmd": "ping"})
    check("B4 ping 可用且允许切换", ping.get("ok") and ping.get("bridge") == "1.1" and ping.get("can_toggle"),
          f"bridge={ping.get('bridge')} can_toggle={ping.get('can_toggle')}")

    # 桥接脚本在启动早期就装好，但主线程要等插件加载完才跑定时器；等它真正就绪再测，
    # 否则测到的是“Blender 还在启动”的情况（另一条用例 B15 专门测这个）。
    ready_s = time.time()
    ready = False
    while time.time() - ready_s < 600:
        probe = request(port, token, {"cmd": "ping"})
        if probe.get("ready"):
            ready = True
            break
        time.sleep(0.5)
    ready_s = time.time() - ready_s
    check("B5 等 Blender 主线程就绪（加载完全部插件）", ready, f"桥接启动 {startup_s:.1f}s，就绪 +{ready_s:.1f}s")

    state = {}
    modules: list[str] = []
    state_deadline = time.time() + 60
    while time.time() < state_deadline:
        state = request(port, token, {"cmd": "state"})
        modules = state.get("modules") or []
        if TEST_MODULE in modules:
            break
        time.sleep(0.5)
    check("B6 能读到运行实例内真实启用的插件",
          bool(state.get("ok")) and TEST_MODULE in modules,
          f"{len(modules)} 个模块，快照延迟 {state.get('age')}s")

    module = pick_addon(modules)
    if not check("B7 找到可切换的第三方插件", bool(module), module):
        proc.kill()
        return

    prefs = config / "userpref.blend"
    prefs_deadline = time.time() + 30
    while not prefs.exists() and time.time() < prefs_deadline:
        time.sleep(0.3)
    if not check("B7.1 启动脚本已保存临时 userpref.blend", prefs.exists(), str(prefs)):
        proc.kill()
        return
    before_stat = (prefs.stat().st_mtime_ns, prefs.stat().st_size)

    t0 = time.time()
    reply = request(port, token, {"cmd": "set", "module": module, "enable": False, "save": True}, timeout=30)
    disable_s = time.time() - t0
    check("B8 在运行实例内禁用插件成功", reply.get("ok") and reply.get("after") is False,
          f"{module} {reply}")
    check("B9 禁用耗时 < 2 秒", disable_s < 2.0, f"{disable_s:.3f}s")

    state = request(port, token, {"cmd": "state"})
    check("B10 实时状态已不含该插件", module not in (state.get("modules") or []))

    after_stat = (prefs.stat().st_mtime_ns, prefs.stat().st_size)
    check("B11 偏好文件已由 Blender 本身保存", after_stat[0] > before_stat[0],
          f"mtime {before_stat[0]} → {after_stat[0]}")

    t0 = time.time()
    reply = request(port, token, {"cmd": "set", "module": module, "enable": True, "save": True}, timeout=30)
    enable_s = time.time() - t0
    check("B12 在运行实例内重新启用成功", reply.get("ok") and reply.get("after") is True, str(reply))
    check("B13 启用耗时 < 2 秒", enable_s < 2.0, f"{enable_s:.3f}s")
    state = request(port, token, {"cmd": "state"})
    check("B14 实时状态已恢复该插件", module in (state.get("modules") or []))

    t0 = time.time()
    reply = request(port, token, {"cmd": "set", "module": module, "enable": True, "save": True}, timeout=30)
    again_s = time.time() - t0
    check("B15 重复启用不重复加载，并说明无需操作",
          reply.get("ok") and "已是目标状态" in str(reply.get("message")), f"{again_s:.3f}s {reply.get('message')}")

    tokens = json.dumps({"bridge_start_s": round(startup_s, 2), "ready_s": round(ready_s, 2),
                         "disable_s": round(disable_s, 3),
                         "enable_s": round(enable_s, 3), "repeat_s": round(again_s, 3),
                         "module": module, "modules": len(modules)}, ensure_ascii=False)
    (ROOT / "tools" / "test_v205_timing.json").write_text(tokens, "utf-8")

    subprocess.run(["taskkill", "/F", "/PID", str(proc.pid)], capture_output=True)
    time.sleep(1.0)
    try:
        (Path(os.environ["APPDATA"]) / "BlenderManagerCN" / "bridge" / f"instance_{proc.pid}.json").unlink()
    except Exception:
        pass
    shutil.rmtree(work, ignore_errors=True)


def main() -> int:
    part_a()
    part_a_orchestrator()
    cleanup_instance()
    part_b()
    passed = sum(1 for r in RESULTS if r["ok"])
    total = len(RESULTS)
    print(f"\n{passed}/{total} 通过")
    (ROOT / "tools" / "test_v205_results.json").write_text(
        json.dumps({"passed": passed, "total": total, "items": RESULTS}, ensure_ascii=False, indent=1), "utf-8")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
