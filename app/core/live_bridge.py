"""管理器侧的实时状态通道。

流程
----
1. 把 `app/core/bridge/bm_bridge.py` 安装到该 Blender 版本的 `<scripts>/startup/` 目录；
2. Blender 启动时自动执行它，桥接在 127.0.0.1 上监听一个系统随机端口，
   并把 {pid, port, token, exe, version} 写进 `%APPDATA%/BlenderManagerCN/bridge/instance_<pid>.json`；
3. 管理器用进程枚举确认“该 exe 对应的 Blender 正在运行”，再读实例文件、带 token 查询；
4. 返回的模块列表就是 Blender 当前内存里真实启用的插件（不需要保存偏好）。

约束
----
- 只连 127.0.0.1，端口来自实例文件，不做端口扫描；
- 只读查询，不写 Blender 文件、不改插件目录；
- 任何失败都转成结构化错误（含原因），由上层决定显示“实时连接失败”还是回退保存状态。
"""
from __future__ import annotations

import json
import os
import socket
import time
from pathlib import Path
from typing import Any

from app.core import winproc
from app.models import BlenderVersion

BRIDGE_FILE = "bm_bridge.py"
BRIDGE_MIN_VERSION = "1.0"
QUERY_TIMEOUT = 1.5
CACHE_TTL = 0.8

_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def runtime_dir() -> Path:
    base = os.environ.get("APPDATA") or str(Path.home())
    path = Path(base) / "BlenderManagerCN" / "bridge"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return path


def bridge_source() -> str:
    path = Path(__file__).with_name("bridge") / BRIDGE_FILE
    return path.read_text("utf-8")


def startup_dir(version: BlenderVersion) -> Path | None:
    """该版本用户 scripts 目录下的 startup 目录。"""
    scripts = version.scripts_dir or ""
    if not scripts and version.config_dir:
        scripts = str(Path(version.config_dir) / "scripts")
    if not scripts:
        return None
    return Path(scripts) / "startup"


def bridge_path(version: BlenderVersion) -> Path | None:
    folder = startup_dir(version)
    return folder / BRIDGE_FILE if folder else None


def installed(version: BlenderVersion) -> bool:
    path = bridge_path(version)
    try:
        return bool(path and path.exists() and path.stat().st_size > 1024)
    except Exception:
        return False


def install(version: BlenderVersion) -> tuple[bool, str]:
    path = bridge_path(version)
    if path is None:
        return False, "该版本缺少 scripts 目录信息，请先在“Blender 版本”页重新检测"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        source = bridge_source()
        if path.exists():
            try:
                if path.read_text("utf-8") == source:
                    return True, f"实时桥接已就绪（{path}）"
            except Exception:
                pass
        path.write_text(source, "utf-8")
        return True, f"已安装实时桥接到 {path}\n下次启动该版本 Blender 后即可实时同步状态。"
    except Exception as exc:
        return False, f"安装实时桥接失败：{exc}"


def remove(version: BlenderVersion) -> tuple[bool, str]:
    path = bridge_path(version)
    if path is None or not path.exists():
        return True, "该版本没有安装实时桥接"
    try:
        path.unlink()
        return True, f"已移除 {path}"
    except Exception as exc:
        return False, f"移除失败：{exc}"


def _read_instance_files() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    folder = runtime_dir()
    try:
        files = list(folder.glob("instance_*.json"))
    except Exception:
        return items
    for file in files:
        try:
            data = json.loads(file.read_text("utf-8"))
        except Exception:
            _safe_unlink(file)
            continue
        data["_file"] = str(file)
        items.append(data)
    return items


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink()
    except Exception:
        pass


def prune_stale() -> None:
    """清理已退出实例留下的文件，避免越积越多。"""
    for data in _read_instance_files():
        pid = int(data.get("pid") or 0)
        if not pid or not winproc.pid_alive(pid):
            _safe_unlink(Path(data["_file"]))


def running_pids(version: BlenderVersion) -> list[int]:
    return [int(p["pid"]) for p in winproc.processes_for_exe(version.exe)]


def is_running(version: BlenderVersion) -> bool:
    return bool(running_pids(version))


def _normalize_exe(raw: str) -> str:
    try:
        return os.path.normcase(os.path.abspath(str(raw or "")))
    except Exception:
        return ""


def alive_instances(version: BlenderVersion) -> list[dict[str, Any]]:
    """该版本 exe 对应的、仍在运行且登记过桥接端口/token 的实例。

    只返回 exe 路径、PID、端口、token 都有效的实例；同样 exe 打开多个
    Blender 时会返回多条，由 select_instance() 决定是否可以自动操作。
    """
    if not is_running(version):
        return []
    target = _normalize_exe(version.exe)
    result: list[dict[str, Any]] = []
    for data in _read_instance_files():
        pid = int(data.get("pid") or 0)
        exe = str(data.get("exe") or "")
        port = int(data.get("port") or 0)
        token = str(data.get("token") or "")
        if not pid or port <= 0 or not token:
            continue
        if _normalize_exe(exe) != target:
            continue
        if not winproc.pid_alive(pid):
            _safe_unlink(Path(data["_file"]))
            continue
        result.append(data)
    return sorted(result, key=lambda item: int(item.get("pid") or 0))


def _summarize_instances(instances: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给界面/错误提示用的实例摘要（不暴露 token）。"""
    return [{"pid": int(item.get("pid") or 0),
             "port": int(item.get("port") or 0),
             "version": str(item.get("version") or ""),
             "exe": str(item.get("exe") or "")}
            for item in instances]


def select_instance(version: BlenderVersion, pid: int | None = None,
                    port: int | None = None,
                    token: str | None = None) -> dict[str, Any]:
    """按 PID / 端口 / token / EXE 路径确定唯一目标实例。

    未显式指定 PID 或端口且存在多个实例时返回 ambiguous=True，
    绝不随意取 instances[0]。
    """
    instances = alive_instances(version)
    if pid is not None:
        instances = [item for item in instances if int(item.get("pid") or 0) == int(pid)]
    if port is not None:
        instances = [item for item in instances if int(item.get("port") or 0) == int(port)]
    if token is not None:
        instances = [item for item in instances if str(item.get("token") or "") == str(token)]
    if not instances:
        return {"ok": False, "ambiguous": False, "instances": [],
                "error": "没有找到匹配 PID / 端口 / token 的运行中 Blender 实例"}
    if len(instances) > 1 and pid is None and port is None:
        return {"ok": False, "ambiguous": True,
                "instances": _summarize_instances(instances),
                "error": f"检测到 {len(instances)} 个运行中的 Blender 实例，无法自动确定要操作哪一个，"
                         "请先关闭多余的实例或在实例列表中选择目标"}
    return {"ok": True, "ambiguous": False, "instance": instances[0],
            "instances": _summarize_instances(instances)}


def _request(port: int, token: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(("127.0.0.1", int(port)))
        payload = dict(payload)
        payload["token"] = token
        sock.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        buffer = b""
        while b"\n" not in buffer and len(buffer) < 1_000_000:
            chunk = sock.recv(65536)
            if not chunk:
                break
            buffer += chunk
        line = buffer.split(b"\n")[0].decode("utf-8", "replace").strip()
        if not line:
            return {"ok": False, "error": "Blender 未返回数据（可能正在加载界面）"}
        return json.loads(line)
    except socket.timeout:
        return {"ok": False, "timeout": True,
                "error": f"连接 Blender 超时（{timeout:.1f} 秒）"}
    except ConnectionRefusedError:
        return {"ok": False, "error": "Blender 端口拒绝连接（实例可能已退出）"}
    except Exception as exc:
        return {"ok": False, "error": f"实时查询失败：{exc}"}
    finally:
        try:
            sock.close()
        except Exception:
            pass


def _verify_reply(reply: dict[str, Any], instance: dict[str, Any],
                  version: BlenderVersion) -> str:
    """确认返回确实来自目标实例（PID / EXE 路径匹配）。"""
    if not reply.get("ok"):
        return str(reply.get("error") or "实时桥接无响应")
    reply_pid = int(reply.get("pid") or 0)
    instance_pid = int(instance.get("pid") or 0)
    if reply_pid and instance_pid and reply_pid != instance_pid:
        return f"返回实例 PID {reply_pid} 与目标实例 PID {instance_pid} 不一致"
    reply_exe = str(reply.get("exe") or "")
    if reply_exe and _normalize_exe(reply_exe) != _normalize_exe(version.exe):
        return "返回实例的 EXE 路径与所选版本不一致"
    return ""


def ping(version: BlenderVersion, timeout: float = 1.5,
         pid: int | None = None) -> dict[str, Any]:
    """探测运行实例与桥接能力（版本、是否支持在主线程切换）。"""
    choice = select_instance(version, pid=pid)
    if not choice.get("ok"):
        return {"ok": False, "ambiguous": bool(choice.get("ambiguous")),
                "instances": choice.get("instances") or [],
                "error": str(choice.get("error") or "没有可用的实时桥接连接")}
    instance = choice["instance"]
    reply = _request(int(instance["port"]), str(instance.get("token") or ""),
                     {"cmd": "ping"}, timeout)
    error = _verify_reply(reply, instance, version)
    if error:
        return {"ok": False, "error": error,
                "instances": choice.get("instances") or []}
    reply["instance"] = {"pid": reply.get("pid"), "version": reply.get("version", "")}
    return reply


def _version_tuple(text: str) -> tuple[int, ...]:
    import re as _re

    return tuple(int(x) for x in _re.findall(r"\d+", str(text or ""))[:3]) or (0,)


def supports_toggle(version: BlenderVersion) -> tuple[bool, str, dict[str, Any]]:
    """该版本运行中的实例是否能在内部直接切换插件。"""
    if not is_running(version):
        return False, "Blender 未运行", {}
    info = ping(version)
    if not info.get("ok"):
        return False, str(info.get("error") or "实时桥接无响应"), {}
    bridge_version = str(info.get("bridge") or "0")
    if _version_tuple(bridge_version) < (1, 1):
        return False, f"运行中的 Blender 加载的是旧版桥接 v{bridge_version}", info
    if not info.get("can_toggle", True):
        return False, "该 Blender 以后台模式运行，没有主线程事件循环", info
    if not info.get("ready", True):
        return False, "该 Blender 还在启动（正在加载已启用插件），等界面可用后再试", info
    return True, "", info


def toggle(version: BlenderVersion, modules: list[str], enable: bool,
           save: bool = True, per_timeout: float = 20.0,
           pid: int | None = None) -> dict[str, Any]:
    """在运行中的 Blender 内部切换插件（主线程执行）。

    返回 {"ok": bool, "results": {module: reply}, "unsupported": bool,
          "instance": {...}, "error": str, "ambiguous": bool, "instances": [...]}
    """
    choice = select_instance(version, pid=pid)
    if not choice.get("ok"):
        return {"ok": False, "results": {}, "unsupported": False,
                "ambiguous": bool(choice.get("ambiguous")),
                "instances": choice.get("instances") or [],
                "error": str(choice.get("error") or "没有可用的实时桥接连接")}
    instance = choice["instance"]
    results: dict[str, dict[str, Any]] = {}
    unsupported = False
    for index, module in enumerate(modules):
        payload = {
            "cmd": "set",
            "module": module,
            "enable": bool(enable),
            # 批量时只在最后一个插件上保存，减少重复写 3MB 偏好文件
            "save": bool(save and index == len(modules) - 1),
            "timeout": per_timeout,
        }
        reply = _request(int(instance["port"]), str(instance.get("token") or ""), payload, per_timeout)
        error = _verify_reply(reply, instance, version)
        if error:
            reply = dict(reply)
            reply["ok"] = False
            reply.setdefault("error", error)
        if not reply.get("ok") and "未知命令" in str(reply.get("error") or ""):
            unsupported = True
        results[module] = reply
        if unsupported:
            break
    ok = bool(results) and all(r.get("ok") for r in results.values()) and not unsupported
    invalidate(version)
    return {"ok": ok, "results": results, "unsupported": unsupported,
            "ambiguous": False, "instances": choice.get("instances") or [],
            "instance": {"pid": instance.get("pid"), "version": instance.get("version", "")},
            "error": "" if ok else next((str(r.get("error") or "") for r in results.values()
                                         if not r.get("ok")), "")}


def query(version: BlenderVersion, timeout: float = QUERY_TIMEOUT, use_cache: bool = True,
          pid: int | None = None) -> dict[str, Any]:
    """查询运行中实例的真实启用模块。

    返回 {"ok": bool, "modules": set[str] | None, "running": bool,
          "error": str, "instance": dict, "cached": bool,
          "ambiguous": bool, "instances": [...]}

    存在多个实例且未指定 pid 时返回 ambiguous，绝不随意读取 instances[0]。
    """
    key = f"{str(version.exe).lower()}|{pid if pid is not None else '*'}"
    now = time.time()
    if use_cache:
        hit = _cache.get(key)
        if hit and now - hit[0] < CACHE_TTL:
            data = dict(hit[1])
            data["cached"] = True
            return data

    result: dict[str, Any] = {"ok": False, "modules": None, "running": False,
                              "error": "", "instance": {}, "cached": False,
                              "ambiguous": False, "instances": []}
    if not winproc.is_windows():
        result["error"] = "仅支持 Windows 本机实时检测"
        return result
    if not is_running(version):
        result["error"] = "Blender 未运行"
        return result
    result["running"] = True

    choice = select_instance(version, pid=pid)
    if not choice.get("ok"):
        result["ambiguous"] = bool(choice.get("ambiguous"))
        result["instances"] = choice.get("instances") or []
        result["error"] = str(choice.get("error") or
                              "Blender 正在运行，但没有连上实时桥接（可能未安装桥接，或刚启动还没加载完成）")
        _cache[key] = (now, result)
        return result

    instance = choice["instance"]
    result["instances"] = choice.get("instances") or []
    reply = _request(int(instance["port"]), str(instance.get("token") or ""),
                     {"cmd": "state"}, timeout)
    error = _verify_reply(reply, instance, version)
    if error or not isinstance(reply.get("modules"), list):
        result["error"] = error or "实时查询失败"
        _cache[key] = (now, result)
        return result
    result.update({
        "ok": True,
        "modules": {str(m) for m in reply["modules"]},
        "instance": {"pid": reply.get("pid") or instance.get("pid"),
                     "version": reply.get("version") or instance.get("version", ""),
                     "age": reply.get("age"), "count": reply.get("count")},
        "error": "",
    })
    _cache[key] = (now, result)
    return result


def invalidate(version: BlenderVersion | None = None) -> None:
    if version is None:
        _cache.clear()
    else:
        _cache.pop(str(version.exe).lower(), None)


def save_prefs(version: BlenderVersion, timeout: float = 5.0,
               pid: int | None = None) -> tuple[bool, str]:
    """让运行中的实例保存偏好（用户显式要求时使用）。"""
    choice = select_instance(version, pid=pid)
    if not choice.get("ok"):
        return False, str(choice.get("error") or "没有可用的实时桥接连接")
    instance = choice["instance"]
    reply = _request(int(instance["port"]), str(instance.get("token") or ""),
                     {"cmd": "save"}, timeout)
    error = _verify_reply(reply, instance, version)
    if error:
        return False, error
    if reply.get("ok"):
        invalidate(version)
        return True, "已在 Blender 中保存偏好设置"
    return False, str(reply.get("error") or "保存失败")
