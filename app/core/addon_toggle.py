"""启用/禁用插件的执行编排。

三条路径
--------
1. live      该版本 Blender 正在运行且加载了 v1.1+ 桥接 → 直接在运行中的实例主线程内
             调用 addon_enable / addon_disable + save_userpref，耗时通常 0.01–0.3 秒，
             不启动新进程、不重新 import 那 100 多个已启用插件；
2. blocked   进程在跑但桥接太旧/没响应 → 明确报错，**不**偷偷另起后台 Blender，
             否则后台那次 save_userpref 会把用户正在编辑的偏好覆盖掉；
3. background 没在运行 → 走原来的后台进程流程（tester.toggle_addons），慢但无副作用。

返回值统一成 tester 的形状：[(AddonInfo, {"ok":..., "message":..., ...})]，
UI 层不需要区分走了哪条路径。
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from app.core import live_bridge, tester
from app.models import AddonInfo, BlenderVersion

MODE_LIVE = "live"
MODE_BACKGROUND = "background"
MODE_BLOCKED = "blocked"

MODE_TEXT = {
    MODE_LIVE: "在运行中的 Blender 内直接切换",
    MODE_BACKGROUND: "后台启动 Blender 处理",
    MODE_BLOCKED: "无法在运行中的 Blender 内切换",
}


def _blank(message: str = "") -> dict[str, Any]:
    return {"ok": False, "message": message, "verified": False, "log_path": "",
            "before": None, "after": None, "timed_out": False, "exit_code": None,
            "duration_ms": 0, "saved": False, "skipped": False, "mode": MODE_LIVE}


def plan(version: BlenderVersion | None) -> dict[str, Any]:
    """决定这次操作会走哪条路径（用于确认框文案，不会真的去切换）。"""
    if version is None:
        return {"mode": MODE_BLOCKED, "reason": "没有选择 Blender 版本", "info": {}}
    try:
        running = live_bridge.is_running(version)
    except Exception as exc:  # 枚举进程失败不应该挡路
        return {"mode": MODE_BACKGROUND, "reason": f"进程检测失败：{exc!r}", "info": {}}
    if not running:
        return {"mode": MODE_BACKGROUND, "reason": "该版本 Blender 未运行", "info": {}}
    ok, reason, info = live_bridge.supports_toggle(version)
    if ok:
        return {"mode": MODE_LIVE, "reason": "", "info": info}
    return {"mode": MODE_BLOCKED, "reason": reason, "info": info}


def _write_log(log_dir: str, version: BlenderVersion, addons: list[AddonInfo], enable: bool,
               payload: dict[str, Any]) -> str:
    if not log_dir:
        return ""
    try:
        directory = Path(log_dir)
        directory.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        action = "enable" if enable else "disable"
        path = directory / f"toggle_live_{version.version}_{action}_{stamp}.log"
        lines = [f"模式：{payload.get('mode')}（Blender {version.version}）",
                 f"动作：{'启用' if enable else '禁用'} {len(addons)} 个插件",
                 f"实例：{payload.get('instance')}", ""]
        for item in payload.get("items", []):
            lines.append(f"[{item.get('module')}] ok={item.get('ok')} before={item.get('before')} "
                         f"after={item.get('after')} saved={item.get('saved')} {item.get('message', '')}")
        path.write_text("\n".join(lines), "utf-8")
        return str(path)
    except Exception:
        return ""


def _live_toggle(version: BlenderVersion, addons: list[AddonInfo], enable: bool,
                 log_dir: str) -> tuple[list[tuple[AddonInfo, dict[str, Any]]], str]:
    started = time.time()
    results: dict[str, dict[str, Any]] = {}

    current: set[str] = set()
    snapshot_error = ""
    reply = live_bridge.query(version, timeout=3.0, use_cache=False)
    if reply.get("ok"):
        current = {str(x) for x in reply.get("modules") or []}
    else:
        snapshot_error = str(reply.get("error") or "读取运行中插件列表失败")

    todo: list[AddonInfo] = []
    for addon in addons:
        if not snapshot_error and (addon.module in current) == enable:
            item = _blank("已是启用状态，无需重复操作" if enable else "已是禁用状态，无需重复操作")
            item.update({"ok": True, "before": addon.module in current,
                         "after": addon.module in current, "skipped": True})
            results[addon.module] = item
        else:
            todo.append(addon)

    payload: dict[str, Any] = {"mode": MODE_LIVE, "instance": "", "items": []}
    if todo:
        outcome = live_bridge.toggle(version, [a.module for a in todo], enable, save=True)
        payload["instance"] = outcome.get("instance") or {}
        if outcome.get("unsupported"):
            for addon in todo:
                item = _blank("运行中的 Blender 加载的是旧版桥接，不支持直接切换（重启 Blender 后可用）")
                item["unsupported"] = True
                results[addon.module] = item
        else:
            per = outcome.get("results") or {}
            for addon in todo:
                raw = per.get(addon.module) or {}
                item = _blank()
                if not raw:
                    item["message"] = outcome.get("error") or "Blender 没有返回该插件的结果"
                else:
                    item.update({
                        "before": raw.get("before"),
                        "after": raw.get("after"),
                        "saved": bool(raw.get("saved")),
                        "ok": bool(raw.get("ok")),
                        "message": str(raw.get("message") or raw.get("error")
                                       or ("操作成功" if raw.get("ok") else "操作未生效")),
                    })
                    if item["ok"]:
                        item["verified"] = item["after"] == enable
                results[addon.module] = item
                payload["items"].append({"module": addon.module, **item})

    duration_ms = int((time.time() - started) * 1000)
    for addon in addons:
        item = results.get(addon.module)
        if item is None:
            item = _blank("操作未执行")
            results[addon.module] = item
        item["duration_ms"] = duration_ms
        item["mode"] = MODE_LIVE

    log_path = _write_log(log_dir, version, addons, enable, payload)
    for addon in addons:
        results[addon.module]["log_path"] = log_path
    return [(a, results[a.module]) for a in addons], log_path


def _blocked(version: BlenderVersion, addons: list[AddonInfo], reason: str) -> list[tuple[AddonInfo, dict[str, Any]]]:
    message = (f"Blender {version.version} 正在运行，但{reason}。\n"
               "为避免覆盖你当前界面的偏好设置，已取消本次操作。"
               "请在该 Blender 里手动切换，或关闭它后再由管理器处理。")
    out: list[tuple[AddonInfo, dict[str, Any]]] = []
    for addon in addons:
        item = _blank(message)
        item.update({"mode": MODE_BLOCKED, "blocked": True})
        out.append((addon, item))
    return out


def toggle(version: BlenderVersion, addons: list[AddonInfo], enable: bool,
           timeout: float, log_dir: str, mode: str = "") -> tuple[str, list[tuple[AddonInfo, dict[str, Any]]]]:
    """执行启用/禁用，返回 (实际使用的模式, 结果列表)。"""
    choice = mode or plan(version)["mode"]
    if choice == MODE_LIVE:
        results, _ = _live_toggle(version, addons, enable, log_dir)
        return MODE_LIVE, results
    if choice == MODE_BLOCKED:
        reason = plan(version)["reason"] or "实时桥接不可用"
        return MODE_BLOCKED, _blocked(version, addons, reason)
    results = tester.toggle_addons(version, addons, enable, timeout, log_dir)
    for _, item in results:
        item.setdefault("mode", MODE_BACKGROUND)
    return MODE_BACKGROUND, results
