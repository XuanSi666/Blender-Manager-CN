"""基于真实 Blender 后台进程的插件加载测试，以及启用/禁用操作。

测试进程统一使用 `--background --factory-startup`：
- 不加载用户已启用的第三方插件，避免启动阶段被无关插件拖慢或崩溃；
- 仍然可以从用户插件目录、扩展仓库中加载被测插件；
- 启用目标插件后检查偏好设置与 addon_utils.check，随后禁用，不写回用户配置。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from threading import Event
from pathlib import Path
from typing import Any

from app.core.process import run_capture, run_test_capture
from app.services.diagnostics import log as runtime_log
from app.core import prefs_state
from app.core.compact_check import temporary_env, workspace
from app.models import (STATUS_ERROR, STATUS_FAILED, STATUS_SUCCESS, AddonInfo,
                        BlenderVersion, TestResult, new_id)

TEST_SCRIPT = r"""# Blender 管家 V1 - 后台加载测试脚本（由程序自动生成）
import bpy, os, sys, json, time, traceback, addon_utils

sys.dont_write_bytecode = True
MODULE = os.environ.get("BM_TEST_MODULE", "")
RESULT_PATH = os.environ.get("BM_TEST_RESULT", "")
result = {
    "module": MODULE,
    "ok": False,
    "status": "error",
    "phase": "start",
    "message": "",
    "blender_version": bpy.app.version_string,
    "python_version": sys.version.split()[0],
}

def save_result():
    if not RESULT_PATH:
        return
    # 每次发布完整快照，避免父进程读到半个 JSON。
    for retry in range(3):
        try:
            with open(RESULT_PATH + ".tmp", "w", encoding="utf-8") as handle:
                json.dump(result, handle, ensure_ascii=False)
            os.replace(RESULT_PATH + ".tmp", RESULT_PATH)
            return
        except OSError:
            time.sleep(.01)
    print("BM_TEST_RESULT_WRITE_ERROR", flush=True)

result["phase"] = "enable"
save_result()
try:
    bpy.ops.preferences.addon_enable(module=MODULE)
except BaseException:
    result["message"] = traceback.format_exc()
    result["status"] = "failed"
    result["cleanup"] = "exit"
    save_result()
else:
    result["phase"] = "verify"
    save_result()
    keys = list(bpy.context.preferences.addons.keys())
    in_prefs = MODULE in keys
    result["in_preferences"] = bool(in_prefs)
    loaded = None
    try:
        check = addon_utils.check(MODULE)
        result["check"] = [bool(check[0]), bool(check[1])]
        loaded = bool(check[1])
    except BaseException:
        result["check_error"] = traceback.format_exc()
    result["ok"] = bool(in_prefs and loaded is True)
    actual = getattr(sys.modules.get(MODULE), "__file__", "") or ""
    result["loaded_file"] = actual
    expected = os.environ.get("BM_TEST_ENTRY", "")
    if result["ok"] and expected and (not actual or
            os.path.normcase(os.path.realpath(actual)) != os.path.normcase(os.path.realpath(expected))):
        result["ok"] = False
        result["message"] = "加载位置与所选插件不符，请检查同名插件：" + (actual or "未知")
    elif not in_prefs:
        result["message"] = "启用后插件未出现在 Blender 偏好设置的已启用列表中"
    elif loaded is False:
        result["message"] = "addon_utils.check 报告插件未加载"
    elif loaded is None:
        result["message"] = "无法核实插件加载状态：" + result.get("check_error", "")
    result["status"] = "success" if result["ok"] else ("error" if in_prefs and loaded is not False else "failed")
    if result["status"] == "error" and loaded is True:
        result["check_error"] = result["message"]
    result["cleanup"] = "disable" if in_prefs else "exit"
    save_result()
    if in_prefs:
        try:
            bpy.ops.preferences.addon_disable(module=MODULE)
            if MODULE in bpy.context.preferences.addons.keys():
                result["cleanup_error"] = "禁用后仍在已启用列表中"
        except BaseException:
            result["cleanup_error"] = traceback.format_exc()
        result["cleanup"] = "exit"
        save_result()

print("BM_TEST_RESULT=" + json.dumps(result, ensure_ascii=False), flush=True)
"""

TOGGLE_SCRIPT = r"""# Blender 管家 V1 - 启用/禁用并回读校验（由程序自动生成）
import bpy, os, json, traceback, addon_utils

MODULE = os.environ.get("BM_MODULE", "")
ENABLE = os.environ.get("BM_ENABLE", "1") == "1"
RESULT_PATH = os.environ.get("BM_RESULT", "")
result = {
    "module": MODULE, "enable": ENABLE, "ok": False, "message": "",
    "before": None, "after": None, "saved": False,
    "blender_version": bpy.app.version_string,
}

def save_result():
    if not RESULT_PATH:
        return
    try:
        with open(RESULT_PATH, "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False, indent=2)
    except Exception:
        pass

def keys():
    return list(bpy.context.preferences.addons.keys())

save_result()
result["before"] = MODULE in keys()
try:
    if ENABLE:
        if not result["before"]:
            bpy.ops.preferences.addon_enable(module=MODULE)
    else:
        if result["before"]:
            bpy.ops.preferences.addon_disable(module=MODULE)
except BaseException:
    result["message"] = traceback.format_exc()

result["after"] = MODULE in keys()
result["ok"] = result["after"] == ENABLE
if ENABLE and result["ok"]:
    try:
        check = addon_utils.check(MODULE)
        result["check"] = [bool(check[0]), bool(check[1])]
        if bool(check[1]) is False:
            result["ok"] = False
            result["message"] = "addon_utils.check 报告插件未加载"
    except BaseException:
        result["check_error"] = traceback.format_exc()
if result["ok"]:
    try:
        bpy.ops.wm.save_userpref()
        result["saved"] = True
    except BaseException:
        result["message"] = (result["message"] + "\n" + traceback.format_exc()).strip()
        result["ok"] = False
save_result()
print("BM_TOGGLE_RESULT=" + json.dumps(result, ensure_ascii=False))
"""

BATCH_TOGGLE_SCRIPT = r"""# Blender 管家 V1 - 批量启用/禁用（一次启动，处理全部选中插件）
import bpy, os, json, traceback, addon_utils

MODULES = json.loads(os.environ.get("BM_MODULES", "[]"))
ENABLE = os.environ.get("BM_ENABLE", "1") == "1"
RESULT_PATH = os.environ.get("BM_RESULT", "")
items = []
for module in MODULES:
    items.append({
        "module": module, "enable": ENABLE, "ok": False, "message": "",
        "before": None, "after": None, "saved": False,
    })

def save_result():
    if not RESULT_PATH:
        return
    try:
        with open(RESULT_PATH, "w", encoding="utf-8") as handle:
            json.dump({"items": items}, handle, ensure_ascii=False, indent=2)
    except Exception:
        pass

def keys():
    return list(bpy.context.preferences.addons.keys())

save_result()
changed = False
for item in items:
    module = item["module"]
    try:
        item["before"] = module in keys()
        if item["before"] == ENABLE:
            item["ok"] = True
            item["message"] = "已是启用状态，无需重复操作" if ENABLE else "已是禁用状态，无需重复操作"
            save_result()
            continue
        if ENABLE:
            bpy.ops.preferences.addon_enable(module=module)
        else:
            bpy.ops.preferences.addon_disable(module=module)
    except BaseException:
        item["message"] = traceback.format_exc()
    item["after"] = module in keys()
    item["ok"] = item["after"] == ENABLE
    if ENABLE and item["ok"]:
        try:
            check = addon_utils.check(module)
            item["check"] = [bool(check[0]), bool(check[1])]
            if bool(check[1]) is False:
                item["ok"] = False
                item["message"] = "addon_utils.check 报告插件未加载"
        except BaseException:
            item["check_error"] = traceback.format_exc()
    changed = changed or (item["before"] != item["after"])
    item["changed"] = item["before"] != item["after"]
    save_result()

if changed:
    try:
        bpy.ops.wm.save_userpref()
        for item in items:
            if item.get("changed"):
                item["saved"] = True
    except BaseException:
        message = traceback.format_exc()
        for item in items:
            if item.get("changed"):
                item["ok"] = False
                item["message"] = (item["message"] + "\n" + message).strip()
save_result()
print("BM_BATCH_RESULT=" + json.dumps({"items": items}, ensure_ascii=False))
"""

BAD_CHARS = re.compile(r"[^0-9A-Za-z._\-\u4e00-\u9fff]+")


def _safe_name(text: str, limit: int = 60) -> str:
    cleaned = BAD_CHARS.sub("_", text or "unknown").strip("_")
    return cleaned[:limit] or "unknown"


def _log_dir(base: str) -> Path:
    root = Path(base) if base else Path(tempfile.gettempdir()) / "BlenderManagerLogs"
    day = time.strftime("%Y-%m-%d")
    path = root / day
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write_log(base_dir: str, version: BlenderVersion, addon: AddonInfo,
               proc_out: str, result: dict[str, Any], command: str, kind: str) -> str:
    try:
        folder = _log_dir(base_dir)
        stamp = time.strftime("%H%M%S") + "_" + new_id()[:8]
        name = f"{kind}_{_safe_name(version.version)}_{_safe_name(addon.module)}_{stamp}.log"
        path = folder / name
        header = [
            "Blender 管家 V1 测试日志",
            f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"Blender：{version.version}  ({version.exe})",
            f"插件：{addon.name}  模块：{addon.module}  类型：{addon.kind}",
            f"插件路径：{addon.path}",
            f"命令：{command}",
            "---- 进程输出 ----",
        ]
        body = "\n".join(header) + "\n" + (proc_out or "（无输出）")
        body += "\n---- 解析结果 ----\n" + json.dumps(result, ensure_ascii=False, indent=2)
        path.write_text(body, "utf-8", errors="replace")
        return str(path)
    except Exception:
        return ""


def _write_batch_log(base_dir: str, version: BlenderVersion, addons: list[AddonInfo],
                     proc_out: str, result: dict[str, Any], command: str) -> str:
    try:
        folder = _log_dir(base_dir)
        stamp = time.strftime("%H%M%S")
        path = folder / f"toggle_batch_{_safe_name(version.version)}_{stamp}.log"
        header = [
            "Blender 管家 V1 批量启用/禁用日志",
            f"时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
            f"Blender：{version.version}  ({version.exe})",
            f"插件数量：{len(addons)}",
            "插件列表：" + "、".join(f"{a.name}（{a.module}）" for a in addons[:40]),
            f"命令：{command}",
            "---- 进程输出 ----",
        ]
        body = "\n".join(header) + "\n" + (proc_out or "（无输出）")
        body += "\n---- 解析结果 ----\n" + json.dumps(result, ensure_ascii=False, indent=2)
        path.write_text(body, "utf-8", errors="replace")
        return str(path)
    except Exception:
        return ""


def _summarize(message: str) -> str:
    lines = [x.strip() for x in (message or "").splitlines() if x.strip()]
    for line in reversed(lines):
        if re.search(r"(Error|Exception|错误)", line):
            return line[:300]
    return (lines[-1][:300] if lines else "")


def scripts_root_for(addon: AddonInfo, version: BlenderVersion) -> str:
    """返回需要注入 BLENDER_USER_SCRIPTS 的 scripts 根目录，空表示不注入。"""
    path = Path(addon.path)
    try:
        if addon.kind == "extension":
            return ""
        if version.addons_dir:
            base = Path(version.addons_dir).resolve()
            target = path.resolve().parent
            if str(target).lower() == str(base).lower():
                return str(Path(version.scripts_dir) if version.scripts_dir else base.parent)
        return str(path.resolve().parent.parent)
    except Exception:
        return ""


def extensions_root_for(addon: AddonInfo, version: BlenderVersion) -> str:
    """扩展测试时注入 BLENDER_USER_EXTENSIONS，使用插件所在仓库的根目录。

    - user_default 仓库：注入其父目录，保证被测扩展真实可见；
    - system / blender_org 仓库：不注入，避免覆盖官方仓库；
    - 返回空字符串表示不设置该环境变量。
    """
    if addon.kind != "extension":
        return ""
    try:
        path = Path(addon.path).resolve()
    except Exception:
        return ""
    for module, directory in (version.repo_dirs or {}).items():
        try:
            repo = Path(directory).resolve()
        except Exception:
            continue
        if path == repo or repo in path.parents:
            return str(repo.parent) if module == "user_default" else ""
    if version.extensions_dir:
        try:
            user_default = Path(version.extensions_dir).resolve()
        except Exception:
            return ""
        if path == user_default or user_default in path.parents:
            return str(user_default.parent)
    return ""


def _base_result(version: BlenderVersion, addon: AddonInfo, trigger: str) -> TestResult:
    return TestResult(
        id=new_id(), module=addon.module, addon_name=addon.name,
        addon_version=addon.version, kind=addon.kind,
        blender_version=version.version, exe=version.exe,
        addon_path=addon.path, fingerprint=addon.fingerprint,
        status=STATUS_ERROR, tested_at=time.time(), trigger=trigger,
    )


def _conclusive(payload: dict, module: str) -> bool:
    """只有本次插件的明确结论才可开始计算收尾时间。"""
    if not isinstance(payload, dict) or payload.get("module") != module:
        return False
    phase, status = payload.get("phase"), payload.get("status")
    if status == STATUS_SUCCESS:
        check = payload.get("check")
        return (phase == "verify" and payload.get("ok") is True
                and payload.get("in_preferences") is True
                and isinstance(check, list) and len(check) == 2 and check[1] is True)
    if payload.get("ok") is not False or not isinstance(payload.get("message"), str) or not payload["message"]:
        return False
    return ((status == STATUS_FAILED and phase in ("enable", "verify"))
            or (status == STATUS_ERROR and phase == "verify" and bool(payload.get("check_error"))))


def run_addon_test(version: BlenderVersion, addon: AddonInfo, timeout: float,
                   log_dir: str, trigger: str = "manual", *,
                   cancel_event: Event | None = None, finishing: Event | None = None) -> TestResult:
    runtime_log("检测线程开始", 版本=version.version, 模块=addon.module)
    result = _base_result(version, addon, trigger)
    started = time.monotonic()

    exe = Path(version.exe)
    if not exe.exists():
        result.status = STATUS_ERROR
        result.message = "Blender 可执行文件不存在，无法测试"
        result.duration_ms = 0
        return result
    if not Path(addon.path).exists():
        result.status = STATUS_FAILED
        result.message = "插件文件或目录不存在"
        result.tested_at = time.time()
        return result

    major, minor = version.major_minor
    if addon.kind == "extension" and (major, minor) < (4, 2):
        result.status = STATUS_FAILED
        result.message = f"Blender {version.version} 没有 Extensions 系统，不能按扩展机制加载"
        return result

    with workspace("bm_test_") as workdir:
        script_path = workdir / "bm_test_plugin.py"
        result_path = workdir / "result.json"
        script_path.write_text(TEST_SCRIPT, "utf-8")
        env = {
            **temporary_env(workdir),
            "BM_TEST_ENTRY": str((Path(addon.path) / "__init__.py" if Path(addon.path).is_dir()
                                  else Path(addon.path)).resolve()),
            "BM_TEST_MODULE": addon.module,
            "BM_TEST_RESULT": str(result_path),
            "BM_TEST_KIND": addon.kind,
        }
        scripts_root = scripts_root_for(addon, version)
        if scripts_root:
            env["BLENDER_USER_SCRIPTS"] = scripts_root
        ext_root = extensions_root_for(addon, version)
        if ext_root:
            env["BLENDER_USER_EXTENSIONS"] = ext_root
        cmd = [str(exe), "--background", "--factory-startup", "--disable-autoexec",
               "--python", str(script_path)]
        if cancel_event is not None and cancel_event.is_set():
            result.message = "检测已取消"
            return result
        payload = {}
        last_stage = None

        def read_snapshot():
            nonlocal payload, last_stage
            try:
                data = json.loads(result_path.read_bytes())
            except (OSError, ValueError):
                return False
            if not isinstance(data, dict) or data.get("module") != addon.module:
                return False
            ready = _conclusive(data, addon.module)
            stage = (data.get("phase"), data.get("status"), data.get("cleanup"))
            if stage != last_stage:
                runtime_log("检测阶段", 版本=version.version, 模块=addon.module,
                            阶段=stage[0], 结果=stage[1] if ready else "待确认", 收尾=stage[2])
                last_stage = stage
            if ready or not _conclusive(payload, addon.module):
                payload = data
            if ready and finishing is not None:
                finishing.set()
            return ready

        proc = run_test_capture(cmd, timeout=timeout, cwd=str(exe.parent), env=env,
                                cancel_event=cancel_event, result_ready=read_snapshot)
        if cancel_event is not None and cancel_event.is_set():
            result.message = "检测已取消"
            return result
        read_snapshot()
        if not _conclusive(payload, addon.module):
            for line in reversed(proc.output.splitlines()):
                if not line.startswith("BM_TEST_RESULT="):
                    continue
                try:
                    parsed = json.loads(line[len("BM_TEST_RESULT="):])
                except ValueError:
                    continue
                if _conclusive(parsed, addon.module):
                    payload = parsed
                    break

    result.duration_ms = int((time.monotonic() - started) * 1000)
    result.exit_code = proc.code
    result.timed_out = proc.timed_out
    phase = payload.get("phase")
    cleanup = payload.get("cleanup")
    if proc.timed_out:
        stage = {"enable": "启用插件", "verify": "核实加载状态"}.get(str(phase), "启动 Blender")
        result.message = f"测试超时（{timeout:g} 秒），停在{stage}，已终止检测进程"
    elif not _conclusive(payload, addon.module):
        if proc.code is None:
            result.message = proc.output[:300] or "无法启动 Blender"
        elif proc.code != 0:
            result.message = f"Blender 进程异常退出（退出代码 {proc.code}），未返回完整测试结果"
        else:
            result.message = "Blender 未返回完整且匹配的测试结果"
    else:
        result.status = payload["status"]
        result.message = ("后台加载并启用成功" if result.status == STATUS_SUCCESS
                          else _summarize(str(payload["message"])))
        if proc.cleanup_stopped:
            stage = "禁用插件" if cleanup == "disable" else "Blender 退出"
            result.cleanup_warning = f"{stage}超时，已结束本次后台检测进程"
        elif proc.code != 0:
            result.cleanup_warning = f"Blender 异常退出（退出代码 {proc.code}）"
            if result.status == STATUS_SUCCESS:
                result.status = STATUS_ERROR
        elif cleanup == "disable":
            result.cleanup_warning = "插件禁用未确认完成"
        if payload.get("cleanup_error"):
            result.cleanup_warning = "禁用插件出错 " + _summarize(payload["cleanup_error"]) + (
                "，" + result.cleanup_warning if result.cleanup_warning else "")
        if result.cleanup_warning:
            result.message += "。" + result.cleanup_warning
    report = dict(payload, manager_status=result.status, manager_message=result.message,
                  exit_code=proc.code, timed_out=proc.timed_out, cleanup_stopped=proc.cleanup_stopped)
    result.reuse_key = addon.extra.get("reuse_key", "")
    result.log_path = _write_log(log_dir, version, addon, proc.output, report, proc.command, "test")
    runtime_log("解析 Blender 返回值", 版本=version.version, 模块=addon.module,
                阶段=phase, 脚本结果=payload.get("status"), 结果=result.status,
                收尾=cleanup, 警告=result.cleanup_warning or "无",
                日志=Path(result.log_path).name if result.log_path else "未写入")
    return result


def toggle_addon(version: BlenderVersion, addon: AddonInfo, enable: bool,
                 timeout: float, log_dir: str) -> dict[str, Any]:
    """真实执行启用/禁用，并以"偏好设置内容 + 进程内状态"双重校验结果。

    注意：该操作需要 Blender 正常加载用户偏好设置，若用户启用插件很多，启动会比较慢。
    """
    started = time.time()
    output: dict[str, Any] = {
        "ok": False, "message": "", "verified": False, "log_path": "",
        "before": None, "after": None, "timed_out": False, "exit_code": None,
        "duration_ms": 0, "saved": False,
    }
    exe = Path(version.exe)
    if not exe.exists():
        output["message"] = "Blender 可执行文件不存在"
        return output
    if not Path(addon.path).exists():
        output["message"] = "插件文件或目录不存在"
        return output

    workdir = Path(tempfile.mkdtemp(prefix="bm_toggle_"))
    script_path = workdir / "bm_toggle.py"
    result_path = workdir / "result.json"
    script_path.write_text(TOGGLE_SCRIPT, "utf-8")
    env = {
        "BM_MODULE": addon.module,
        "BM_ENABLE": "1" if enable else "0",
        "BM_RESULT": str(result_path),
    }
    scripts_root = scripts_root_for(addon, version)
    if scripts_root:
        env["BLENDER_USER_SCRIPTS"] = scripts_root
    ext_root = extensions_root_for(addon, version)
    if ext_root:
        env["BLENDER_USER_EXTENSIONS"] = ext_root

    cmd = [str(exe), "--background", "--python", str(script_path)]
    proc = run_capture(cmd, timeout=timeout, cwd=str(exe.parent), env=env)
    payload: dict[str, Any] = {}
    if result_path.exists():
        try:
            payload = json.loads(result_path.read_text("utf-8", errors="replace"))
        except Exception:
            payload = {}
    for line in proc.output.splitlines():
        if line.startswith("BM_TOGGLE_RESULT="):
            try:
                payload = json.loads(line[len("BM_TOGGLE_RESULT="):])
            except Exception:
                pass
    output["log_path"] = _write_log(log_dir, version, addon, proc.output, payload, proc.command, "toggle")
    output["exit_code"] = proc.code
    output["timed_out"] = proc.timed_out
    output["duration_ms"] = int((time.time() - started) * 1000)
    if payload:
        output["before"] = payload.get("before")
        output["after"] = payload.get("after")
        output["saved"] = bool(payload.get("saved"))
        output["ok"] = bool(payload.get("ok"))
        output["message"] = _summarize(str(payload.get("message", ""))) or ("操作成功" if output["ok"] else "操作未生效")
        if output["ok"] and payload.get("check"):
            output["verified"] = bool(payload["check"][1])
    elif proc.timed_out:
        output["message"] = (f"操作超时（{int(timeout)} 秒）。Blender 启动时可能正在加载大量已启用插件，"
                             "本次未完成，用户配置不会被视为已修改")
    else:
        output["message"] = f"Blender 未返回结果（退出代码 {proc.code}），操作未确认"
    if proc.timed_out:
        output["ok"] = False
    return output


def toggle_addons(version: BlenderVersion, addons: list[AddonInfo], enable: bool,
                  timeout: float, log_dir: str) -> list[tuple[AddonInfo, dict[str, Any]]]:
    """批量启用/禁用：只启动一次 Blender，处理全部选中插件。

    与逐个调用 toggle_addon 相比，避免每个插件都重新加载一遍用户已启用插件。
    已经处于目标状态的插件直接跳过，不启动 Blender。
    """
    results: dict[str, dict[str, Any]] = {}

    def blank(message: str = "") -> dict[str, Any]:
        return {"ok": False, "message": message, "verified": False, "log_path": "",
                "before": None, "after": None, "timed_out": False, "exit_code": None,
                "duration_ms": 0, "saved": False, "skipped": False}

    exe = Path(version.exe)
    pending: list[AddonInfo] = []
    for addon in addons:
        if not exe.exists():
            results[addon.module] = blank("Blender 可执行文件不存在")
            continue
        if not Path(addon.path).exists():
            results[addon.module] = blank("插件文件或目录不存在")
            continue
        pending.append(addon)

    state = prefs_state.read_enabled(version, [a.module for a in pending])
    run_list: list[AddonInfo] = []
    for addon in pending:
        current = state.is_enabled(addon.module) if state.status == prefs_state.OK else None
        if current == enable:
            item = blank("已是启用状态，无需重复操作" if enable else "已是禁用状态，无需重复操作")
            item.update({"ok": True, "before": current, "after": current, "skipped": True})
            results[addon.module] = item
        else:
            run_list.append(addon)

    if not run_list:
        return [(a, results[a.module]) for a in addons]

    started = time.time()
    workdir = Path(tempfile.mkdtemp(prefix="bm_toggle_batch_"))
    script_path = workdir / "bm_toggle_batch.py"
    result_path = workdir / "result.json"
    script_path.write_text(BATCH_TOGGLE_SCRIPT, "utf-8")
    env = {
        "BM_MODULES": json.dumps([a.module for a in run_list], ensure_ascii=False),
        "BM_ENABLE": "1" if enable else "0",
        "BM_RESULT": str(result_path),
    }
    effective_timeout = max(float(timeout), 120.0 + 3.0 * len(run_list))
    cmd = [str(exe), "--background", "--python", str(script_path)]
    proc = run_capture(cmd, timeout=effective_timeout, cwd=str(exe.parent), env=env)

    payload: dict[str, Any] = {}
    if result_path.exists():
        try:
            payload = json.loads(result_path.read_text("utf-8", errors="replace"))
        except Exception:
            payload = {}
    for line in proc.output.splitlines():
        if line.startswith("BM_BATCH_RESULT="):
            try:
                payload = json.loads(line[len("BM_BATCH_RESULT="):])
            except Exception:
                pass
    log_path = _write_batch_log(log_dir, version, run_list, proc.output, payload, proc.command)

    raw_items = payload.get("items") if isinstance(payload, dict) else []
    parsed = {str(x.get("module")): x for x in raw_items if isinstance(x, dict)} if isinstance(raw_items, list) else {}
    for addon in run_list:
        item = parsed.get(addon.module)
        if item is None:
            out = blank("操作超时，未获得该插件的结果" if proc.timed_out
                        else f"Blender 未返回该插件的结果（退出代码 {proc.code}）")
            out.update({"timed_out": proc.timed_out, "exit_code": proc.code, "log_path": log_path})
            results[addon.module] = out
            continue
        out = blank()
        out.update({
            "ok": bool(item.get("ok")),
            "message": _summarize(str(item.get("message", ""))) or ("操作成功" if item.get("ok") else "操作未生效"),
            "before": item.get("before"),
            "after": item.get("after"),
            "saved": bool(item.get("saved")),
            "timed_out": proc.timed_out,
            "exit_code": proc.code,
            "log_path": log_path,
        })
        changed = out["before"] != out["after"]
        if changed and not out["saved"]:
            out["ok"] = False
            out["message"] = "操作已执行但偏好未确认保存"
        if out["ok"] and item.get("check"):
            out["verified"] = bool(item["check"][1])
        results[addon.module] = out

    duration_ms = int((time.time() - started) * 1000)
    for addon in run_list:
        results[addon.module]["duration_ms"] = duration_ms
    return [(a, results[a.module]) for a in addons]
