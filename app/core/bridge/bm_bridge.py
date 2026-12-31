"""Blender 插件管家 · 实时状态桥（运行在 Blender 内部）

作用
----
Blender 启动时自动加载，在本机回环地址（127.0.0.1）上开一个临时端口，
把 Blender **当前实际启用**的插件模块列表返回给管理器。

为什么需要它
------------
userpref.blend 只在“保存偏好 / 正常退出”时才写入。用户在 Blender 里禁用插件但不保存，
磁盘文件没有任何变化，管理器按文件读取就会一直显示“已启用”。只有问运行中的实例，
才能拿到真实状态。

安全边界
--------
- 只监听 127.0.0.1，端口由系统随机分配，不向局域网/公网开放；
- 每个实例生成随机 token，写在只有当前用户可读的运行时文件里，请求必须带 token；
- 只提供读状态、ping、在 Blender 内启用/禁用指定插件、保存偏好；所有操作用
  `bpy.app.timers` 排队到主线程执行（bpy.ops 不是线程安全的），不删文件、不改插件目录；
- 后台模式（--background）没有主线程事件循环，会拒绝切换请求而不是冒险执行；
- 任何异常都只写日志，不抛出到 Blender，不影响 Blender 正常运行。

安装位置
--------
<user scripts>/startup/bm_bridge.py —— Blender 启动时自动 import，无需启用插件，
也不会出现在偏好设置的插件列表里，因此不会污染用户的启用状态。
"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
import time

BRIDGE_VERSION = "1.1"
CLIENT_TIMEOUT = 2.0
TIMER_INTERVAL = 0.2
SNAPSHOT_EVERY = 3          # 每 3 个 tick（约 0.6 秒）刷一次快照
JOB_TIMEOUT = 8.0
_MODULE_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,120}$")
_jobs: list[dict] = []
_jobs_lock = threading.Lock()
_tick_count = 0

_STATE = {
    "sock": None,
    "thread": None,
    "port": None,
    "token": "",
    "started": 0.0,
    "snapshot": {},
    "snapshot_at": 0.0,
    "lock": threading.Lock(),
    "instance_file": "",
    "started_flag": False,
    # 主线程定时器至少跑过一次 → 说明 Blender 已经进入事件循环（插件加载完、界面可交互）
    "ready": False,
}


def runtime_dir():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    path = os.path.join(base, "BlenderManagerCN", "bridge")
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        pass
    return path


def _log(message):
    try:
        path = os.path.join(runtime_dir(), "bridge.log")
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("%s pid=%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), os.getpid(), message))
    except Exception:
        pass


def enabled_modules():
    """当前实际启用的插件模块名（含 4.2+ 的扩展 bl_ext.<repo>.<id>）。"""
    import bpy

    modules = []
    try:
        modules = list(bpy.context.preferences.addons.keys())
    except Exception as exc:
        _log("读取 preferences.addons 失败：%r" % (exc,))
    return sorted({str(m) for m in modules if m})


def _snapshot():
    import bpy

    modules = enabled_modules()
    info = {
        "modules": modules,
        "at": time.time(),
        "pid": os.getpid(),
        "exe": getattr(bpy.app, "binary_path", "") or "",
        "version": getattr(bpy.app, "version_string", "") or "",
        "count": len(modules),
    }
    with _STATE["lock"]:
        _STATE["snapshot"] = info
        _STATE["snapshot_at"] = info["at"]
    return info


def _enqueue(cmd, params):
    job = {"cmd": cmd, "params": params or {}, "event": threading.Event(),
           "result": None, "cancelled": False, "started": False}
    with _jobs_lock:
        _jobs.append(job)
    return job


def _take_job():
    """主线程取下一个任务；取任务与标记 started 在同一把锁内完成。

    这样不会出现“已被队列取出、但还没真正执行”的中间状态，
    等待方超时时可以明确判断任务是尚未开始（可取消）还是已开始。
    """
    with _jobs_lock:
        while _jobs:
            job = _jobs.pop(0)
            if job.get("cancelled"):
                continue
            job["started"] = True
            return job
    return None


def _cancel(job) -> tuple[bool, bool]:
    """返回 (是否成功取消, 是否已经开始执行)。

    只有尚未开始执行的任务才能取消；已经开始的只能如实告知调用方。
    """
    with _jobs_lock:
        if job.get("started"):
            return False, True
        job["cancelled"] = True
        try:
            _jobs.remove(job)
        except ValueError:
            pass
        return True, False


def _set_addon(module, enable, save):
    """只在主线程调用（bpy.ops 不是线程安全的）。"""
    import bpy

    if not _MODULE_RE.match(module or ""):
        return {"ok": False, "message": "非法模块名：%s" % (module or "")}
    prefs = bpy.context.preferences
    try:
        before = module in prefs.addons.keys()
    except Exception as exc:
        return {"ok": False, "message": "读取偏好失败：%r" % (exc,)}
    message = ""
    if before == enable:
        after = before
        message = "已是目标状态，未做改动"
    else:
        try:
            if enable:
                bpy.ops.preferences.addon_enable(module=module)
            else:
                bpy.ops.preferences.addon_disable(module=module)
        except Exception as exc:
            message = "Blender 报错：%r" % (exc,)
        try:
            after = module in prefs.addons.keys()
        except Exception:
            after = before
        if after == before and not message:
            message = "Blender 没有改变该插件状态（可能加载失败）"
    saved = False
    if save:
        try:
            bpy.ops.wm.save_userpref()
            saved = True
        except Exception as exc:
            message = (message + " " if message else "") + "保存偏好失败：%r" % (exc,)
    return {"ok": after == enable, "module": module, "before": before, "after": after,
            "saved": saved, "message": message}


def _save_prefs():
    import bpy

    bpy.ops.wm.save_userpref()
    return {"ok": True, "saved": True}


def _run_job(job):
    if job.get("cancelled"):
        # 等待方已经超时放弃，绝不能在之后偷偷改变用户状态
        job["result"] = {"ok": False, "cancelled": True,
                         "message": "请求已超时取消，未执行任何改动"}
        job["event"].set()
        return
    try:
        cmd = job.get("cmd")
        params = job.get("params") or {}
        if cmd == "set":
            result = _set_addon(str(params.get("module") or ""),
                                bool(params.get("enable")),
                                bool(params.get("save", True)))
        elif cmd == "save":
            result = _save_prefs()
        else:
            result = {"ok": False, "error": "未知任务：%s" % cmd}
    except Exception as exc:
        result = {"ok": False, "error": "%r" % (exc,)}
    job["result"] = result
    job["event"].set()


def _timer():
    global _tick_count
    try:
        processed = 0
        while True:
            job = _take_job()
            if job is None:
                break
            _run_job(job)
            processed += 1
        _tick_count += 1
        _STATE["ready"] = True
        # 有任务时立刻刷新快照（状态列要马上变成“实时已…”，平时每 3 拍刷一次）
        if processed or _tick_count % SNAPSHOT_EVERY == 0:
            _snapshot()
    except Exception as exc:
        _log("定时器异常：%r" % (exc,))
    return TIMER_INTERVAL


def _handle(request):
    cmd = str(request.get("cmd") or "")
    if cmd == "ping":
        import bpy

        return {
            "ok": True,
            "bridge": BRIDGE_VERSION,
            "pid": os.getpid(),
            "exe": getattr(bpy.app, "binary_path", "") or "",
            "version": getattr(bpy.app, "version_string", "") or "",
            "background": bool(getattr(bpy.app, "background", False)),
            "can_toggle": not bool(getattr(bpy.app, "background", False)),
            "ready": bool(_STATE.get("ready")),
            "uptime": round(time.time() - float(_STATE.get("started") or time.time()), 1),
        }
    if cmd == "state":
        with _STATE["lock"]:
            snap = dict(_STATE["snapshot"])
            at = _STATE["snapshot_at"]
        age = (time.time() - at) if at else 999.0
        if age > 3.0:
            # 主线程定时器还没跑过（例如刚启动，或后台模式没有事件循环），
            # 这里同步读一次；读失败就明确返回失败，不返回假数据。
            try:
                snap = _snapshot()
                age = time.time() - float(snap.get("at") or 0)
            except Exception as exc:
                return {"ok": False, "error": "无法读取 Blender 当前偏好：%r" % (exc,)}
        return {
            "ok": True,
            "modules": list(snap.get("modules") or []),
            "count": int(snap.get("count") or 0),
            "age": round(age, 3),
            "pid": os.getpid(),
            "exe": snap.get("exe", ""),
            "version": snap.get("version", ""),
        }
    if cmd in ("set", "save"):
        import bpy

        if getattr(bpy.app, "background", False):
            return {"ok": False, "error": "该 Blender 以后台模式运行，没有主线程事件循环，不能在其内部切换插件"}
        params = {"module": str(request.get("module") or ""),
                  "enable": bool(request.get("enable")),
                  "save": bool(request.get("save", True))} if cmd == "set" else {}
        timeout = float(request.get("timeout") or JOB_TIMEOUT)
        if not _STATE.get("ready"):
            return {"ok": False, "not_ready": True,
                    "message": "Blender 还在启动（正在加载已启用插件），暂时不能切换；"
                               "等界面完全可用后再试一次"}
        job = _enqueue(cmd, params)
        if not job["event"].wait(max(1.0, timeout)):
            cancelled, started = _cancel(job)
            if cancelled:
                message = ("Blender 在 %.1f 秒内没有开始执行该操作（可能正在渲染、弹窗或仍在启动），"
                           "已取消，本次未改动任何插件" % timeout)
            elif started:
                message = ("Blender 已开始执行该操作，但 %.1f 秒内没有返回结果（可能正在渲染或写入偏好），"
                           "操作可能仍在进行；请稍后刷新确认实际状态" % timeout)
            else:
                message = "Blender 在 %.1f 秒内没有执行该操作，本次未改动任何插件" % timeout
            return {"ok": False, "timeout": True, "cancelled": cancelled,
                    "started": started, "message": message}
        return job["result"] or {"ok": False, "message": "无结果"}
    return {"ok": False, "error": "未知命令：%s" % cmd}


def _serve(sock):
    while True:
        try:
            conn, _addr = sock.accept()
        except socket.timeout:
            continue
        except OSError:
            break
        except Exception:
            break
        try:
            threading.Thread(target=_client, args=(conn,), daemon=True).start()
        except Exception:
            try:
                conn.close()
            except Exception:
                pass


def _client(conn):
    response = {"ok": False, "error": "内部错误"}
    try:
        conn.settimeout(CLIENT_TIMEOUT)
        buffer = b""
        while b"\n" not in buffer and len(buffer) < 65536:
            chunk = conn.recv(4096)
            if not chunk:
                break
            buffer += chunk
        line = buffer.split(b"\n")[0].decode("utf-8", "replace").strip()
        request = json.loads(line) if line else {}
        token = str(_STATE.get("token") or "")
        if token and str(request.get("token") or "") != token:
            response = {"ok": False, "error": "token 不匹配"}
        else:
            response = _handle(request)
    except Exception as exc:
        response = {"ok": False, "error": "%r" % (exc,)}
    try:
        conn.sendall((json.dumps(response, ensure_ascii=False) + "\n").encode("utf-8"))
    except Exception:
        pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _write_instance_file(port):
    import bpy

    data = {
        "pid": os.getpid(),
        "port": port,
        "token": _STATE["token"],
        "exe": getattr(bpy.app, "binary_path", "") or "",
        "version": getattr(bpy.app, "version_string", "") or "",
        "bridge": BRIDGE_VERSION,
        "started": _STATE["started"],
    }
    path = os.path.join(runtime_dir(), "instance_%d.json" % os.getpid())
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
        os.replace(tmp, path)
        _STATE["instance_file"] = path
    except Exception as exc:
        _log("写入实例文件失败：%r" % (exc,))


def _cleanup():
    path = _STATE.get("instance_file") or ""
    if path:
        try:
            os.remove(path)
        except Exception:
            pass
    sock = _STATE.get("sock")
    if sock is not None:
        try:
            sock.close()
        except Exception:
            pass


def start():
    """启动桥接服务。重复调用安全。"""
    if _STATE["started_flag"]:
        return False
    _STATE["started_flag"] = True
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(8)
        sock.settimeout(0.5)
    except Exception as exc:
        _log("监听失败：%r" % (exc,))
        _STATE["started_flag"] = False
        return False

    import uuid

    _STATE["sock"] = sock
    _STATE["port"] = sock.getsockname()[1]
    _STATE["token"] = uuid.uuid4().hex
    _STATE["started"] = time.time()

    try:
        _snapshot()
    except Exception as exc:
        _log("首次读取状态失败：%r" % (exc,))

    try:
        thread = threading.Thread(target=_serve, args=(sock,), name="bm-bridge", daemon=True)
        thread.start()
        _STATE["thread"] = thread
    except Exception as exc:
        _log("无法启动监听线程：%r" % (exc,))
        return False

    _write_instance_file(_STATE["port"])

    try:
        import bpy

        try:
            bpy.app.timers.register(_timer, first_interval=TIMER_INTERVAL, persistent=True)
        except TypeError:  # 老版本没有 persistent 参数
            bpy.app.timers.register(_timer, first_interval=TIMER_INTERVAL)
        except Exception:
            pass
        try:
            bpy.app.handlers.quit_pre.append(lambda *a: _cleanup())
        except Exception:
            pass
        try:
            import atexit

            atexit.register(_cleanup)
        except Exception:
            pass
    except Exception as exc:
        _log("注册定时器失败：%r" % (exc,))

    _log("桥接已启动，端口 %s" % _STATE["port"])
    return True


def stop():
    _STATE["started_flag"] = False
    _cleanup()


# 作为 startup 脚本被 import 时自动启动；显式 import 用于调试时也不会重复启动。
try:
    start()
except Exception as exc:  # 绝不因为桥接问题影响 Blender 启动
    _log("启动异常：%r" % (exc,))
    if "bpy" not in sys.modules:
        pass
