"""V2.0.4 修复验证：任务状态机 + 实时桥接（真实 Blender 实例）。

运行：py -3 tools\test_v204.py
不加任何假数据：实时部分会真的启动一个 5.2 后台实例，并复制真实 userpref.blend 到临时目录。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

_fixture_root = Path(os.environ.get("BM_TEST_ROOT", "test_fixtures"))


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BLENDER = Path(str(_fixture_root / "blender-5.2-windows-x64/blender.exe"))
CONFIG = Path(os.environ["APPDATA"]) / "Blender Foundation" / "Blender" / "5.2" / "config"

RESULTS: list[dict] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    RESULTS.append({"name": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name + (f" :: {detail}" if detail else ""))


# ---------------------------------------------------------------- 1. 任务状态机
def test_task_state() -> None:
    from PySide6.QtWidgets import QApplication
    from app.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    window = MainWindow()
    check("状态栏只有一个文字区域（无 busy_label）", not hasattr(window, "busy_label"))
    check("初始状态为就绪", window.statusBar().currentMessage().startswith("就绪"),
          window.statusBar().currentMessage())

    token_a = window.begin_task("正在扫描插件目录", 0)
    text_a = window.statusBar().currentMessage()
    check("任务开始只显示一条文字", text_a.count("正在扫描插件目录") == 1, text_a)
    check("任务开始时进度条可见", window.progress.isVisible() or window.progress.isVisibleTo(window))

    window.update_task(token_a, done=3, total=10, label="animbox")
    text = window.statusBar().currentMessage()
    check("显示任务名+当前/总进度", "3/10" in text and "animbox" in text, text)
    check("进度条为确定进度", window.progress.maximum() == 10 and window.progress.value() == 3)

    # 新任务开始后，旧任务的结束回调不能覆盖新任务
    token_b = window.begin_task("正在卸载插件", 4)
    window.update_task(token_b, done=1, total=4, label="foo")
    window.end_task(token_a, message="旧任务结束")
    still = window.statusBar().currentMessage()
    check("旧任务不能清掉新任务状态", "正在卸载插件" in still and "1/4" in still, still)
    check("旧任务不能隐藏新任务进度条", window.progress.isVisibleTo(window))

    window.end_task(token_b, message="卸载完成：成功 4 个")
    check("任务结束后进度条隐藏", not window.progress.isVisibleTo(window))
    check("任务结束后文字被清除", "正在卸载" not in window.statusBar().currentMessage(),
          window.statusBar().currentMessage())

    # 失败路径
    token_c = window.begin_task("正在启用插件", 2)
    window.fail_task(token_c, "操作失败：模拟异常")
    check("失败后状态被清除", "正在启用" not in window.statusBar().currentMessage()
          and "模拟异常" in window.statusBar().currentMessage(), window.statusBar().currentMessage())
    check("失败后进度条隐藏", not window.progress.isVisibleTo(window))

    # 超时路径：把超时设成 1 秒，等看门狗清除
    token_d = window.begin_task("正在迁移插件", 0, timeout=0.2)
    deadline = time.time() + 3
    while time.time() < deadline and window.task_active:
        app.processEvents()
        time.sleep(0.05)
    check("超时后自动清除任务状态", not window.task_active, window.statusBar().currentMessage())
    check("超时提示可见", "超时" in window.statusBar().currentMessage(), window.statusBar().currentMessage())

    # 任务中的临时提示不会打断任务文字
    token_e = window.begin_task("正在备份插件", 0)
    window._status("临时提示")
    check("任务中临时提示不覆盖任务文字", "正在备份插件" in window.statusBar().currentMessage(),
          window.statusBar().currentMessage())
    window.end_task(token_e)
    check("任务结束后补显示临时提示", "临时提示" in window.statusBar().currentMessage(),
          window.statusBar().currentMessage())

    window.close()
    window.deleteLater()
    app.processEvents()


# ---------------------------------------------------------------- 2. 进程检测
def test_process_probe() -> None:
    from app.core import winproc, live_bridge
    from app.models import BlenderVersion

    procs = winproc.running_processes("blender.exe")
    check("能枚举本机进程", isinstance(procs, list), f"blender.exe 进程数 {len(procs)}")
    if procs:
        check("能取到进程真实路径", any(p.get("exe") for p in procs),
              next((p["exe"] for p in procs if p.get("exe")), ""))
    version = BlenderVersion(version="5.2.4 LTS", exe=str(BLENDER), config_dir=str(CONFIG))
    check("未运行时 is_running=False", not live_bridge.is_running(version))
    check("未运行时 prune_stale 不报错", live_bridge.prune_stale() is None)


# ---------------------------------------------------------------- 3. 实时桥接
def _make_temp_env() -> tuple[Path, Path]:
    base = Path(tempfile.mkdtemp(prefix="bm_live_"))
    config = base / "config"
    shutil.copytree(CONFIG, config)
    return base, config


def test_live_bridge() -> None:
    from app.core import live_bridge, winproc, addon_state, prefs_state
    from app.models import BlenderVersion

    if not BLENDER.exists():
        check("实时桥接测试", False, f"找不到 {BLENDER}")
        return

    base, config = _make_temp_env()
    scripts = config / "scripts"
    version = BlenderVersion(version="5.2.4 LTS", exe=str(BLENDER),
                             config_dir=str(config), scripts_dir=str(scripts))
    ok, message = live_bridge.install(version)
    check("桥接安装到临时 scripts/startup", ok and (scripts / "startup" / "bm_bridge.py").exists(),
          message.replace("\n", " "))

    prefs = prefs_state.prefs_file(version)
    before = (prefs.stat().st_mtime, prefs.stat().st_size) if prefs else None

    script = config / "test_live.py"
    script.write_text(
        "import os, sys, time, addon_utils, bpy\n"
        "base = os.environ.get('BM_TEST_BASE', '')\n"
        "root = os.path.dirname(bpy.app.binary_path).lower()\n"
        "target = ''\n"
        "for name in sorted(bpy.context.preferences.addons.keys()):\n"
        "    mod = sys.modules.get(name)\n"
        "    path = getattr(mod, '__file__', '') or ''\n"
        "    if path and not path.lower().startswith(root):\n"
        "        target = name\n"
        "        break\n"
        "open(os.path.join(base, 'target.txt'), 'w', encoding='utf-8').write(target or 'NONE')\n"
        "print('BM_TEST_START', target, flush=True)\n"
        "time.sleep(12)\n"
        "try:\n"
        "    bpy.ops.preferences.addon_disable(module=target)\n"
        "    ok = target not in bpy.context.preferences.addons.keys()\n"
        "except Exception as exc:\n"
        "    ok = repr(exc)\n"
        "open(os.path.join(base, 'disabled.txt'), 'w', encoding='utf-8').write(str(ok))\n"
        "print('BM_TEST_DISABLED', ok, flush=True)\n"
        "time.sleep(14)\n", "utf-8")

    env = dict(os.environ)
    env["BLENDER_USER_CONFIG"] = str(config)
    env["BLENDER_USER_SCRIPTS"] = str(scripts)
    env["BM_TEST_BASE"] = str(base)
    proc = subprocess.Popen([str(BLENDER), "--background", "--python", str(script)],
                            cwd=str(BLENDER.parent), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        instance = None
        deadline = time.time() + 150
        while time.time() < deadline:
            if winproc.processes_for_exe(str(BLENDER)):
                instances = live_bridge.alive_instances(version)
                if instances:
                    instance = instances[0]
                    break
            time.sleep(0.5)
        check("Blender 启动后自动注册实时桥接实例", instance is not None,
              json.dumps({k: v for k, v in (instance or {}).items() if k != "token"}, ensure_ascii=False))

        target = ""
        deadline = time.time() + 150
        while time.time() < deadline:
            file = base / "target.txt"
            if file.exists():
                target = file.read_text("utf-8").strip()
                break
            time.sleep(0.5)
        check("Blender 内选出一个真实加载的第三方插件作为样本", bool(target) and target != "NONE",
              target)

        reply = live_bridge.query(version, use_cache=False) if instance else {"ok": False, "error": "无实例"}
        modules = reply.get("modules") or set()
        check("实时查询成功", bool(reply.get("ok")), str(reply.get("error") or ""))
        check("实时列表来自运行实例并包含该插件", bool(target) and target in modules,
              f"共 {len(modules)} 个模块")

        state = addon_state.read_state(version, [target, "bm_not_exists_addon"])
        check("实时状态标记为 live", state.mode == addon_state.MODE_LIVE, state.mode)
        check("实时已启用标签正确", state.label(target) == addon_state.LABEL_LIVE_ON,
              state.label(target))
        check("实时已禁用标签正确",
              state.label("bm_not_exists_addon") == addon_state.LABEL_LIVE_OFF)

        # 等 Blender 内部禁用该插件
        deadline = time.time() + 60
        changed = False
        while time.time() < deadline:
            live_bridge.invalidate(version)
            reply = live_bridge.query(version, use_cache=False)
            if reply.get("ok") and target not in (reply.get("modules") or set()):
                changed = True
                break
            time.sleep(1.0)
        note = ""
        marker = base / "disabled.txt"
        if marker.exists():
            note = "Blender 内部禁用结果：" + marker.read_text("utf-8").strip()
        check("Blender 内部禁用后实时状态立即变为已禁用", changed, note)

        after = (prefs.stat().st_mtime, prefs.stat().st_size) if prefs else None
        check("此时磁盘 userpref.blend 未被修改（旧逻辑会误判为已启用）", before == after,
              f"{before} -> {after}")
        saved = prefs_state.read_enabled(version, [target])
        check("保存状态仍显示该插件已启用（证明两通道确实不同）",
              saved.is_enabled(target) is True)

        state2 = addon_state.read_state(version, [target])
        check("用户场景：管理器实时显示已禁用", state2.is_enabled(target) is False
              and state2.label(target) == addon_state.LABEL_LIVE_OFF)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except Exception:
            proc.kill()
        time.sleep(1.5)

    # Blender 关闭后：回到已保存状态
    deadline = time.time() + 30
    while time.time() < deadline and winproc.processes_for_exe(str(BLENDER)):
        time.sleep(0.5)
    check("Blender 关闭后进程检测为未运行", not live_bridge.is_running(version))
    state3 = addon_state.read_state(version, [target] if target else ["animbox"])
    check("关闭后回退为已保存状态", state3.mode == addon_state.MODE_SAVED, state3.mode)
    if target:
        check("已保存标签正确（该插件在偏好文件里仍是已保存启用）",
              state3.label(target) == addon_state.LABEL_SAVED_ON, state3.label(target))
    check("桥接实例文件在退出后清理", not live_bridge.alive_instances(version))

    live_bridge.remove(version)
    check("可移除桥接", not (scripts / "startup" / "bm_bridge.py").exists())
    shutil.rmtree(base, ignore_errors=True)


# ---------------------------------------------------------------- 4. 运行中但连不上
def test_live_failed_mode() -> None:
    from app.core import live_bridge, addon_state
    from app.models import BlenderVersion

    if not BLENDER.exists():
        check("实时连接失败模式", False, "找不到 Blender")
        return
    base, config = _make_temp_env()
    version = BlenderVersion(version="5.2.4 LTS", exe=str(BLENDER),
                             config_dir=str(config), scripts_dir=str(config / "scripts"))
    # 故意不安装桥接：模拟“Blender 在跑但没连上”
    proc = subprocess.Popen([str(BLENDER), "--background", "--python-expr", "import time; time.sleep(14)"],
                            cwd=str(BLENDER.parent), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env={**os.environ, "BLENDER_USER_CONFIG": str(config),
                                 "BLENDER_USER_SCRIPTS": str(config / "scripts")})
    try:
        deadline = time.time() + 90
        running = False
        while time.time() < deadline:
            if live_bridge.is_running(version):
                running = True
                break
            time.sleep(0.5)
        check("能检测到该版本 Blender 正在运行", running)
        if running:
            state = addon_state.read_state(version, ["animbox"])
            check("运行中但取不到实时数据 -> 实时连接失败（不冒充实时/保存状态）",
                  state.mode == addon_state.MODE_LIVE_FAILED, state.mode)
            check("实时连接失败标签正确", state.label("animbox") == addon_state.LABEL_LIVE_FAILED,
                  state.label("animbox"))
            check("实时连接失败时 is_enabled 返回未知", state.is_enabled("animbox") is None)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        time.sleep(1.0)
        shutil.rmtree(base, ignore_errors=True)


def main() -> int:
    # 这些用例要求“该 exe 当前没有别的实例在跑”（要验证启动→关闭的整段变化）。
    # 如果用户正开着同一个 Blender，实时数据是真的能拿到的，用例前提不成立，
    # 硬跑会得到一堆误报失败，所以先拦住并说明。
    from app.core import winproc

    if winproc.is_windows() and winproc.processes_for_exe(str(BLENDER)):
        print(f"跳过：{BLENDER} 现在有实例在运行（可能是你正在用的 Blender）。\n"
              "这组用例需要它处于关闭状态，请关闭后重跑。")
        return 3
    tests = [test_task_state, test_process_probe, test_live_bridge, test_live_failed_mode]
    for test in tests:
        print(f"\n=== {test.__name__} ===")
        try:
            test()
        except Exception:
            check(f"{test.__name__} 未抛出异常", False, traceback.format_exc()[-1500:])
    passed = sum(1 for r in RESULTS if r["ok"])
    print(f"\n总计 {passed}/{len(RESULTS)} 通过")
    out = ROOT / "tools" / "test_v204_results.json"
    out.write_text(json.dumps({"passed": passed, "total": len(RESULTS), "results": RESULTS},
                              ensure_ascii=False, indent=2), "utf-8")
    print("结果已写入", out)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
