"""按需建立 API 名称索引。预检不导入待测模块，不写入真实加载记录。"""
from __future__ import annotations

import ast
import gzip
import hashlib
import os
import tempfile
import time
import zlib
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from app.core.addon_scan import SKIP_DIR_NAMES
from app.core.compat import static_compat
from app.core.process import run_test_capture
from app.services.diagnostics import log


@contextmanager
def workspace(prefix):
    tmp = None
    try:
        with tempfile.TemporaryDirectory(prefix=prefix, ignore_cleanup_errors=True) as tmp:
            yield Path(tmp)
    finally:
        if tmp and Path(tmp).exists():
            log("检测临时目录清理未完成", 路径=tmp)


def temporary_env(folder: Path) -> dict[str, str]:
    config = folder / "config"
    config.mkdir()
    return {"TEMP": str(folder), "TMP": str(folder), "TMPDIR": str(folder),
            "BLENDER_USER_CONFIG": str(config), "PYTHONDONTWRITEBYTECODE": "1"}


def _hash(value):
    return hashlib.sha256(repr(value).encode("utf-8", "surrogatepass")).hexdigest()[:32]


def _build(version):
    p = Path(version.exe)
    stat = p.stat()
    return _hash((os.path.normcase(str(p.resolve())), version.version, version.python_version,
                  stat.st_size, stat.st_mtime_ns))


def _raise(exc):
    raise exc


def _files(path, stopped):
    if path.is_file():
        yield path
        return
    for root, dirs, files in os.walk(path, onerror=_raise):
        if stopped.is_set():
            raise InterruptedError
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIR_NAMES)
        if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
               for p in (Path(root) / d for d in dirs)):
            raise OSError("含链接目录，无法完整检查")
        for name in sorted(files):
            if stopped.is_set():
                raise InterruptedError
            yield Path(root) / name


def _source_key(path, stopped):
    """代码、清单按内容比对，其余文件只读元数据。任何读取失败都要求重测。"""
    digest = hashlib.sha256()
    try:
        for file in _files(path, stopped):
            stat = file.stat()
            digest.update(repr((file.relative_to(path.parent).as_posix(), stat.st_size,
                                stat.st_mtime_ns)).encode("utf-8", "surrogatepass"))
            if file.suffix.lower() in {".py", ".toml", ".pyi"}:
                with file.open("rb") as src:
                    while block := src.read(131072):
                        digest.update(block)
        return digest.digest() if path.exists() else None
    except OSError:
        return None


def incremental(tasks, history, stopped, progress):
    """只复用最近一次正常退出的成功记录。共享插件在本批次只计算一次。"""
    latest = {}
    for t in sorted(history, key=lambda x: x.tested_at):
        latest[t.exe, t.module] = t
    sources, builds, pending = {}, {}, []
    for i, (v, a) in enumerate(tasks):
        if stopped.is_set():
            break
        if i % 10 == 0:
            progress(i, len(tasks), "核对历史记录 · " + a.name)
        if v.exe not in builds:
            try:
                builds[v.exe] = _build(v)
            except OSError:
                builds[v.exe] = None
        if a.path not in sources:
            sources[a.path] = _source_key(Path(a.path), stopped)
        key = ""
        if builds[v.exe] and sources[a.path]:
            key = _hash(("v1", builds[v.exe], a.path, a.kind, a.module, sources[a.path],
                         v.scripts_dir, v.extensions_dir, v.repo_dirs))
        t = latest.get((v.exe, a.module))
        if (key and t and t.reuse_key == key and t.status == "success" and t.exit_code == 0
                and not (t.stale or t.timed_out or t.cleanup_warning)):
            continue
        pending.append((v, replace(a, extra={**a.extra, "reuse_key": key})))
    return pending


# 不提取文档、图标或运行库。按名称排序方便压缩，索引与插件数无关。
_EXTRACT = """
import bpy, os, sys
sys.dont_write_bytecode = True
names = ['bpy.types.' + t for t in dir(bpy.types) if not t.startswith('_')]
for group in dir(bpy.ops):
    if not group.startswith('_'):
        names.extend('bpy.ops.' + group + '.' + op for op in dir(getattr(bpy.ops, group))
                     if not op.startswith('_'))
with open(os.environ['BM_NAMES'], 'w', encoding='utf-8') as out:
    out.write('\\n'.join(sorted(names)))
"""


def _index(version, cache, stopped):
    build = _build(version)
    path = cache / (_hash(os.path.normcase(version.exe)) + ".txt.gz")
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            data = f.read(2_000_001)
        header, *names = data.splitlines()
        if (len(data) <= 2_000_000 and header == "api1:" + build
                and "bpy.types.Object" in names and "bpy.ops.object.select_all" in names):
            return set(names), "已复用"
    except (OSError, EOFError, ValueError, zlib.error):
        pass
    with workspace("bm_api_") as root:
        env = temporary_env(root)
        for key in ("BLENDER_USER_SCRIPTS", "BLENDER_USER_EXTENSIONS"):
            target = root / key
            target.mkdir()
            env[key] = str(target)
        out = root / "names.txt"
        env["BM_NAMES"] = str(out)
        script = root / "names.py"
        script.write_text(_EXTRACT, "utf-8")
        cmd = [version.exe, "--background", "--factory-startup", "--disable-autoexec",
               "--python", str(script)]
        proc = run_test_capture(cmd, timeout=45, cwd=str(Path(version.exe).parent), env=env,
                                cancel_event=stopped, result_ready=lambda: False)
        if stopped.is_set():
            raise InterruptedError
        if not proc.ok or not out.is_file():
            log("API 提取失败", 版本=version.version, 输出=proc.output[-500:])
            raise OSError("提取失败，请查看运行日志")
        data = out.read_text("utf-8")
    names = set(data.splitlines())
    if not {"bpy.types.Object", "bpy.ops.object.select_all"} <= names:
        raise ValueError("返回的 API 索引不完整")
    try:
        cache.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=cache) as stage_dir:
            stage = Path(stage_dir) / "index.gz"
            stage.write_bytes(gzip.compress(("api1:" + build + "\n" + data).encode("utf-8"), mtime=0))
            stage.replace(path)
        return names, "新建"
    except OSError:
        return names, "仅本次使用，缓存写入失败"


def _references(path, stopped):
    refs, incomplete = set(), False
    count = 0
    try:
        for file in _files(path, stopped):
            if file.suffix.lower() != ".py":
                continue
            try:
                if file.stat().st_size > 2_000_000:
                    incomplete = True
                    continue
                tree = ast.parse(file.read_bytes())
                count += 1
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom) and node.module == "bpy.types":
                        refs.update("bpy.types." + a.name for a in node.names if a.name != "*")
                    if not isinstance(node, ast.Attribute):
                        continue
                    obj = node.value
                    if isinstance(obj, ast.Attribute) and isinstance(obj.value, ast.Name):
                        if obj.value.id == "bpy" and obj.attr == "types":
                            refs.add("bpy.types." + node.attr)
                    elif isinstance(obj, ast.Attribute) and isinstance(obj.value, ast.Attribute):
                        head = obj.value
                        if isinstance(head.value, ast.Name) and head.value.id == "bpy" and head.attr == "ops":
                            refs.add(f"bpy.ops.{obj.attr}.{node.attr}")
            except (OSError, SyntaxError, ValueError, RecursionError):
                incomplete = True
    except OSError:
        incomplete = True
    return refs, incomplete or not count


def preview_key(version, module, path):
    return _hash((os.path.normcase(version.exe), version.version, module, os.path.normcase(path)))


def preview(tasks, cache, stopped, progress):
    sources, summary, rows, results = {}, [], [], {}
    checked_at = time.time()
    last_exe = names = None
    for i, (v, a) in enumerate(tasks):
        if stopped.is_set():
            break
        if v.exe != last_exe:
            progress(i, len(tasks), "读取 API · " + v.version)
            last_exe = v.exe
            try:
                names, state = _index(v, cache, stopped)
                summary.append(f"{v.version}　{len(names)} 个名称 · {state}")
            except (OSError, ValueError) as exc:
                names = None
                summary.append(f"{v.version}　索引不可用 · {exc}")
        if stopped.is_set():
            break
        if i % 5 == 0:
            progress(i, len(tasks), f"{v.version} · {a.name}")
        if a.path not in sources:
            sources[a.path] = _references(Path(a.path), stopped)
        refs, partial = sources[a.path]
        label, note = static_compat(a, v)
        issues = [note] if label in {"不兼容", "机制不支持"} else []
        if not names:
            issues.append("未检查 API")
        elif not refs:
            issues.append("未识别到直接接口引用")
        elif missing := sorted(refs - names):
            issues.append(f"{len(missing)} 个待核实接口（最多列 5 个） " + ", ".join(missing[:5]))
        if partial:
            issues.append("源码未完整读取")
        status = ("failed" if label in {"不兼容", "机制不支持"} else
                  "error" if issues else "success")
        results[preview_key(v, a.module, a.path)] = {
            "status": status, "note": " · ".join(issues) or "未发现明显的接口或版本声明问题。",
            "time": checked_at, "fingerprint": a.fingerprint,
        }
        if issues:
            rows.append(f"{v.version}　{a.name}　" + " · ".join(issues))
    if tasks and not stopped.is_set():
        progress(len(tasks), len(tasks), "预检完成")
    return summary, rows, results
