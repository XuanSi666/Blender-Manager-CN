"""安装、迁移和恢复共用的同盘暂存与替换。"""
from pathlib import Path
import os
import shutil
import tempfile
import threading

write_lock = threading.RLock()


def serialized(func):
    from functools import wraps
    @wraps(func)
    def invoke(*args, **kwargs):
        with write_lock:
            return func(*args, **kwargs)
    return invoke


def target_path(root, name):
    root = Path(root).resolve()
    name = str(name)
    dest = root / name
    if (not name.strip(" .") or name != Path(name).name or name != name.rstrip(" .")
            or ":" in name or dest.is_reserved() or dest.is_symlink()
            or getattr(dest, "is_junction", lambda: False)() or dest.resolve().parent != root):
        raise ValueError(f"插件目标不是有效的子项：{name}")
    return dest


def same_path(src, dest):
    a, b = Path(src), Path(dest)
    return a.resolve() == b.resolve() or (a.exists() and b.exists() and a.samefile(b))


def replace_item(src, dest, overwrite, before=None):
    """先备好新文件，再登记旧版备份。提交点之前出错保留原件。"""
    src, dest = Path(src), Path(dest)
    with write_lock:
        dest = target_path(dest.parent, dest.name)
        if not src.exists() or same_path(src, dest):
            raise ValueError("来源不存在或与目标相同，未改动原文件")
        if src.resolve() in dest.parents or dest in src.resolve().parents:
            raise ValueError("来源与目标不能互相包含")
        exists = dest.exists()
        if exists and not overwrite:
            raise FileExistsError(f"目标已存在，未允许覆盖：{dest}")
        if exists and not before:
            raise ValueError("缺少备份操作，已取消替换")
        dest.parent.mkdir(parents=True, exist_ok=True)
        scratch = Path(tempfile.mkdtemp(prefix=".bm_stage_", dir=dest.parent))
        staged, old = scratch / "new", scratch / "previous"
        try:
            if src.is_dir():
                shutil.copytree(src, staged)
                if not any(staged.iterdir()):
                    raise ValueError("来源目录为空")
            else:
                shutil.copy2(src, staged)
                if staged.stat().st_size != src.stat().st_size:
                    raise OSError("文件未复制完整")
            if exists:
                before(dest)
                dest.rename(old)
            try:
                if dest.exists():
                    raise FileExistsError("目标已被其他操作更改")
                staged.rename(dest)
            except BaseException as exc:
                if old.exists():
                    try:
                        if dest.exists():
                            raise FileExistsError(dest)
                        old.rename(dest)
                    except OSError as recovery:
                        raise RuntimeError(f"提交失败：{exc}。请从 {old} 取回原件：{recovery}") from exc
                raise
            if old.is_dir():
                shutil.rmtree(old, ignore_errors=True)
            elif old.exists():
                try:
                    old.unlink()
                except OSError:
                    pass
        finally:
            # 恢复失败时 previous 是用户原件，绝不能随暂存目录一起删除。
            if not old.exists():
                shutil.rmtree(scratch, ignore_errors=True)
