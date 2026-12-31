"""Blender 偏好参数的读取、差异计算与写回。

判断「哪些项被修改过」需要与出厂默认值对比。实测发现：RNA 注册默认值
`bl_rna.properties[名].default` 并不可靠——例如 font_directory 的注册默认是 '//'，
但出厂实际值在 Windows 上是 'C:\\WINDOWS\\Fonts\\'；cycles 等插件的默认值也是运行时
检测得到的。若直接用 RNA 默认值，会把这些平台/运行时初始化项误判为「被修改」。

因此采用**双读取对比**：
- 当前 dump：正常后台启动（加载当前偏好与已启用插件），导出当前值；
- 出厂 dump：加 --factory-startup，导出核心偏好的出厂值，并逐个启用当前已启用的
  第三方插件读取其出厂设置（只读，不保存）。
逐项对比两者，只保留「当前值 ≠ 出厂值」的修改项。

本模块职责：DUMP_SCRIPT（读取，支持 factory 模式）、build_diff（纯 Python 对比，可单测）、
APPLY_SCRIPT / apply_preferences（写回，整批校验 + 单次保存）。只读写本地文件，不联网；
写回前必须由调用方先备份 userpref.blend。
"""
from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from app.core.process import run_capture_progress

# 核心偏好的四个目标对象 → 中文分类名
CATEGORY_LABELS = {
    "view": "界面偏好",
    "edit": "编辑偏好",
    "filepaths": "文件路径",
    "inputs": "输入与操作",
}
CATEGORY_ORDER = ("view", "edit", "filepaths", "inputs")

# 少数插件属性没有可用的中文翻译；按模块限定，避免同名属性误译。
PROPERTY_LABELS = {
    "core:view:language": "界面语言",
    "core:view:show_extensions_updates": "显示扩展更新提示",
    "core:view:show_splash": "显示启动画面",
    "core:view:show_statusbar_memory": "状态栏显示内存用量",
    "core:edit:undo_steps": "撤销步数",
    "core:edit:use_anim_channel_group_colors": "使用动画通道组颜色",
    "core:edit:use_keyframe_insert_available": "仅对可用通道插入关键帧",
    "addon:bl_ext.blender_org.k_tools_render_preset_manager:user_presets_path": "用户预设保存路径",
    "addon:bl_ext.blender_org.node_pinyin:full_pinyin": "使用全拼",
    "addon:bl_ext.blender_org.node_pinyin:fuzzy_f_h": "模糊音：f / h",
    "addon:bl_ext.blender_org.node_pinyin:fuzzy_n_l": "模糊音：n / l",
    "addon:bl_ext.blender_org.node_pinyin:fuzzy_r_l": "模糊音：r / l",
}


def property_label(change: dict) -> str:
    key = str(change.get("key", ""))
    translated = str(change.get("translated_name") or "").strip()
    name = str(change.get("name") or "").strip()
    return PROPERTY_LABELS.get(key) or (translated if any("\u4e00" <= ch <= "\u9fff" for ch in translated)
                                        else name or str(change.get("property", "")))


# ---------------------------------------------------------------------------
# 读取脚本：导出当前值 + 类型元数据（factory 模式下导出出厂值）
# ---------------------------------------------------------------------------
DUMP_SCRIPT = r'''
import bpy, json, os, sys, addon_utils

FACTORY = os.environ.get("BM_FACTORY", "") == "1"
try:
    FACTORY_MODULES = json.loads(os.environ.get("BM_FACTORY_MODULES", "[]"))
except Exception:
    FACTORY_MODULES = []


def addon_display_name(module):
    """取插件在 Blender 插件管理里显示的名称（bl_info / 扩展清单）。"""
    mod = None
    try:
        mod = sys.modules.get(module)
    except Exception:
        mod = None
    try:
        if mod is not None:
            info = addon_utils.module_bl_info(mod)
            name = str(info.get("name") or "").strip()
            if name:
                return name
    except Exception:
        pass
    try:
        file = getattr(mod, "__file__", "") if mod is not None else ""
        if file:
            manifest = os.path.join(os.path.dirname(file), "blender_manifest.toml")
            if os.path.isfile(manifest):
                import tomllib
                with open(manifest, "rb") as handle:
                    info = tomllib.load(handle)
                name = str(info.get("name") or "").strip()
                if name:
                    return name
    except Exception:
        pass
    return ""


def export_obj(obj):
    """把一个偏好对象的可序列化 RNA 属性导出为 {属性名: 描述}。"""
    out = {}
    try:
        props = obj.bl_rna.properties
    except Exception:
        return out
    for prop in props:
        try:
            pid = prop.identifier
            if pid == "rna_type":
                continue
            ptype = prop.type
            if ptype not in ("BOOLEAN", "INT", "FLOAT", "STRING", "ENUM"):
                continue  # 跳过 Pointer/Collection 等复杂类型
            is_array = bool(getattr(prop, "is_array", False))
            try:
                value = getattr(obj, pid)
            except Exception:
                continue
            if is_array:
                try:
                    value = list(value)
                except Exception:
                    continue
            if isinstance(value, set):
                value = sorted(value)  # ENUM flag 返回 set
            name = str(getattr(prop, "name", "") or pid)
            context = getattr(prop, "translation_context", "*") or "*"
            try:
                translated_name = bpy.app.translations.pgettext_iface(name, context)
            except Exception:
                translated_name = name
            item = {
                "value": value,
                "name": name,
                "translated_name": translated_name,
                "type": ptype,
                "subtype": (getattr(prop, "subtype", "") or ""),
                "readonly": bool(getattr(prop, "is_readonly", False)),
                "is_array": is_array,
            }
            if ptype == "ENUM":
                entries = []
                try:
                    for e in prop.enum_items:
                        entries.append({"id": e.identifier, "name": e.name})
                except Exception:
                    pass
                item["enum_items"] = entries
                item["dynamic_enum"] = not bool(entries)
            if ptype in ("INT", "FLOAT"):
                for key in ("hard_min", "hard_max", "soft_min", "soft_max"):
                    try:
                        item[key] = getattr(prop, key)
                    except Exception:
                        pass
            out[pid] = item
        except Exception:
            continue
    return out


data = {"blender_version": bpy.app.version_string, "factory": FACTORY,
        "core": {}, "addons": {}, "addon_names": {},
        "enabled_modules": [], "errors": []}
try:
    prefs = bpy.context.preferences
    print("BM_STAGE=40|正在读取核心偏好", flush=True)
    for target in ("view", "edit", "filepaths", "inputs"):
        try:
            data["core"][target] = export_obj(getattr(prefs, target))
        except Exception as exc:
            data["errors"].append("core:%s:%s" % (target, exc))

    if FACTORY:
        # 出厂模式：核心默认值已读取，再逐个启用当前已启用的第三方插件读出厂设置
        print("BM_STAGE=55|正在读取插件出厂默认值", flush=True)
        total = max(1, len(FACTORY_MODULES))
        for index, module in enumerate(FACTORY_MODULES):
            try:
                bpy.ops.preferences.addon_enable(module=module)
                pref = prefs.addons[module].preferences
                if pref is not None:
                    data["addons"][module] = export_obj(pref)
                display = addon_display_name(module)
                if display:
                    data["addon_names"][module] = display
            except Exception as exc:
                data["errors"].append("addon:%s:%s" % (module, exc))
            if index % 2 == 0 or index == total - 1:
                pct = 58 + int(34 * (index + 1) / total)
                print("BM_STAGE=%d|插件默认值 %d/%d" % (pct, index + 1, len(FACTORY_MODULES)),
                      flush=True)
    else:
        # 当前模式：读取已启用插件的当前设置
        print("BM_STAGE=55|正在读取已启用插件", flush=True)
        try:
            modules = sorted(prefs.addons.keys())
        except Exception:
            modules = []
        data["enabled_modules"] = modules
        total = max(1, len(modules))
        for index, module in enumerate(modules):
            try:
                pref = prefs.addons[module].preferences
                if pref is not None:
                    data["addons"][module] = export_obj(pref)
                display = addon_display_name(module)
                if display:
                    data["addon_names"][module] = display
            except Exception as exc:
                data["errors"].append("addon:%s:%s" % (module, exc))
            if index % 2 == 0 or index == total - 1:
                pct = 58 + int(34 * (index + 1) / total)
                print("BM_STAGE=%d|正在读取插件设置 %d/%d" % (pct, index + 1, len(modules)),
                      flush=True)
except Exception as exc:
    data["errors"].append("fatal:%s" % exc)

out = ""
if "--" in sys.argv:
    i = sys.argv.index("--")
    if len(sys.argv) > i + 1:
        out = sys.argv[i + 1]
print("BM_STAGE=96|正在写入设置参数文件", flush=True)
with open(out, "w", encoding="utf-8") as handle:
    json.dump(data, handle, ensure_ascii=False, indent=1, default=str)
print("BM_PREFS_OK=" + out, flush=True)
'''


def dump_preferences(exe: str, timeout: float = 150, progress=None,
                     factory: bool = False, factory_modules: list[str] | None = None,
                     env: dict[str, str] | None = None) -> dict[str, Any]:
    """后台启动一次 Blender 导出偏好。只读，不改文件。

    factory=True 时用 --factory-startup 读出厂值，并逐个启用 factory_modules 里的插件。
    env 可注入 BLENDER_USER_SCRIPTS / BLENDER_USER_EXTENSIONS 让自定义目录插件可被发现。
    """
    def report(percent: int, label: str) -> None:
        if progress is None:
            return
        try:
            progress(max(0, min(100, int(percent))), str(label))
        except Exception:
            pass

    temp_dir = Path(tempfile.mkdtemp(prefix="bm_prefs_"))
    script = temp_dir / "dump_prefs.py"
    output = temp_dir / "prefs.json"
    try:
        script.write_text(DUMP_SCRIPT, "utf-8")
        report(3, "正在启动后台 Blender" + ("（出厂默认）" if factory else "（加载已启用插件）"))

        def on_line(line: str):
            if line.startswith("BM_PREFS_OK="):
                report(100, "读取完成")
                return True
            if not line.startswith("BM_STAGE="):
                return None
            percent_text, _, label = line[len("BM_STAGE="):].partition("|")
            try:
                percent = int(percent_text)
            except ValueError:
                percent = 0
            report(percent, label or "正在读取设置参数")
            return None

        cmd = [exe, "--background"]
        if factory:
            cmd.append("--factory-startup")
        cmd += ["--python", str(script), "--", str(output)]
        run_env = dict(env or {})
        if factory:
            run_env["BM_FACTORY"] = "1"
            run_env["BM_FACTORY_MODULES"] = json.dumps(factory_modules or [], ensure_ascii=False)
        result = run_capture_progress(cmd, timeout=timeout, on_line=on_line,
                                      cwd=str(Path(exe).parent), env=run_env)
        if not output.exists():
            if result.timed_out:
                raise RuntimeError(f"读取超时（{timeout:.0f} 秒）。插件较多时后台加载较慢，可稍后重试。")
            tail = (result.output or "").strip()[-600:]
            raise RuntimeError("Blender 没有返回偏好数据。" + ("\n\n" + tail if tail else ""))
        data = json.loads(output.read_text("utf-8"))
        data["_meta"] = {"ok": True, "duration": round(result.duration, 1),
                         "timed_out": result.timed_out, "factory": factory}
        report(100, "读取完成")
        return data
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# 差异计算（纯 Python，可单测）：当前 dump 与出厂 dump 对比
# ---------------------------------------------------------------------------
def _scalar_differ(current, default, ptype: str):
    """返回 True/False 表示是否不同；None 表示无法判断。"""
    if default is None:
        return None
    try:
        if ptype == "BOOLEAN":
            return bool(current) != bool(default)
        if ptype == "INT":
            return int(current) != int(default)
        if ptype == "FLOAT":
            return float(current) != float(default)
    except (TypeError, ValueError):
        return current != default
    return current != default  # STRING / ENUM


def _values_differ(current, default, ptype: str, is_array: bool):
    if is_array:
        if not isinstance(current, list) or not isinstance(default, list):
            return None
        if len(current) != len(default):
            return True
        for a, b in zip(current, default):
            if _scalar_differ(a, b, ptype):
                return True
        return False
    return _scalar_differ(current, default, ptype)


def _editor_for(item: dict) -> str:
    if item.get("is_array"):
        return "unsupported"  # 数组首版只读展示，不提供写回
    ptype = item.get("type")
    if ptype == "BOOLEAN":
        return "bool"
    if ptype == "INT":
        return "int"
    if ptype == "FLOAT":
        return "float"
    if ptype == "ENUM":
        return "unsupported" if item.get("dynamic_enum") else "enum"
    if ptype == "STRING":
        subtype = item.get("subtype") or ""
        if subtype == "PASSWORD":
            return "password"
        if subtype in ("FILE_PATH", "DIR_PATH"):
            return "path"
        return "string"
    return "unsupported"


def _make_change(scope: str, target: str, module: str, prop: str,
                 cur_item: dict, default) -> dict:
    ptype = cur_item.get("type", "")
    editor = _editor_for(cur_item)
    readonly = bool(cur_item.get("readonly"))
    constraints = {}
    for key in ("hard_min", "hard_max", "soft_min", "soft_max"):
        if key in cur_item:
            constraints[key] = cur_item[key]
    if cur_item.get("enum_items"):
        constraints["enum_items"] = cur_item["enum_items"]
    return {
        "key": f"{scope}:{module or target}:{prop}",
        "scope": scope,
        "target": target,
        "category": CATEGORY_LABELS.get(target, "插件设置") if scope == "core" else "插件设置",
        "module": module,
        "title": module,
        "property": prop,
        "name": cur_item.get("name", ""),
        "translated_name": cur_item.get("translated_name", ""),
        "value_type": ptype,
        "subtype": cur_item.get("subtype", ""),
        "is_array": bool(cur_item.get("is_array")),
        "default": default,               # 出厂值（来自 factory dump）
        "current": cur_item.get("value"),  # 当前值
        "readonly": readonly,
        "editor": editor,
        "writable": (not readonly) and editor != "unsupported",
        "constraints": constraints,
    }


def _diff_group(scope, target, module, cur_props, fac_props, changes, unresolved):
    if not isinstance(cur_props, dict):
        return
    fac_props = fac_props if isinstance(fac_props, dict) else {}
    for prop, cur_item in cur_props.items():
        if not isinstance(cur_item, dict) or cur_item.get("readonly"):
            continue  # 只读属性多为运行时状态，不当作“被修改”
        fac_item = fac_props.get(prop)
        if fac_item is None:
            unresolved.append({"scope": scope, "module": module or target,
                               "property": prop, "reason": "出厂读取中无此项（版本差异）"})
            continue
        ptype = cur_item.get("type", "")
        is_array = bool(cur_item.get("is_array"))
        try:
            differ = _values_differ(cur_item.get("value"), fac_item.get("value"),
                                    ptype, is_array)
        except Exception:
            differ = None
        if differ is None:
            unresolved.append({"scope": scope, "module": module or target,
                               "property": prop, "reason": "无法比较"})
            continue
        if differ:
            changes.append(_make_change(scope, target, module, prop,
                                        cur_item, fac_item.get("value")))


def build_diff(current: dict, factory: dict) -> dict[str, Any]:
    """对比当前 dump 与出厂 dump，产出「与出厂默认不同」的修改项。

    返回 {status, changes[], unresolved[], counts{...}}。
    """
    changes: list[dict] = []
    unresolved: list[dict] = []

    cur_core = current.get("core") or {}
    fac_core = factory.get("core") or {}
    for target in CATEGORY_ORDER:
        _diff_group("core", target, "", cur_core.get(target) or {},
                    fac_core.get(target) or {}, changes, unresolved)

    cur_addons = current.get("addons") or {}
    fac_addons = factory.get("addons") or {}
    for module, cur_props in cur_addons.items():
        fac_props = fac_addons.get(module)
        if fac_props is None:
            unresolved.append({"scope": "addon", "module": str(module), "property": "*",
                               "reason": "出厂环境未能启用该插件，无法取得默认值"})
            continue
        _diff_group("addon", "", str(module), cur_props, fac_props, changes, unresolved)

    def sort_key(change):
        if change["scope"] == "core":
            return (0, CATEGORY_ORDER.index(change["target"])
                    if change["target"] in CATEGORY_ORDER else 99, change["property"])
        return (1, change["module"], change["property"])

    changes.sort(key=sort_key)
    # 给插件修改项补上 Blender 插件管理里显示的名称，界面不再只显示英文模块名
    addon_names = current.get("addon_names") or {}
    for change in changes:
        if change.get("scope") == "addon":
            change["addon_name"] = str(addon_names.get(change.get("module"), "") or "")
    core_count = sum(1 for c in changes if c["scope"] == "core")
    addon_count = len(changes) - core_count
    status = "complete" if not unresolved else "partial"
    return {
        "status": status,
        "changes": changes,
        "unresolved": unresolved,
        "counts": {"total": len(changes), "core": core_count,
                   "addon": addon_count, "unresolved": len(unresolved)},
    }


def read_changes(exe: str, timeout: float = 150, progress=None,
                 env: dict[str, str] | None = None) -> dict[str, Any]:
    """完整读取流程：先读当前偏好，再读出出厂默认值，返回 diff 结果。

    会启动两次后台 Blender（当前 + 出厂）。env 可注入插件脚本/扩展目录。
    """
    if progress:
        progress(2, "第一次启动：读取当前偏好")
    current = dump_preferences(exe, timeout, progress, factory=False, env=env)
    modules = current.get("enabled_modules", [])
    if progress:
        progress(50, "第二次启动：读取出厂默认值")
    factory = dump_preferences(exe, timeout, progress, factory=True,
                               factory_modules=modules, env=env)
    diff = build_diff(current, factory)
    diff["blender_version"] = current.get("blender_version", "")
    diff["current"] = current
    diff["factory"] = factory
    return diff


# ---------------------------------------------------------------------------
# 写回脚本：整批校验 → 整批修改 → 回读 → 单次保存
# ---------------------------------------------------------------------------
APPLY_SCRIPT = r'''
import bpy, json, os, sys

payload_path = os.environ.get("BM_PAYLOAD", "")
result_path = os.environ.get("BM_RESULT", "")
with open(payload_path, "r", encoding="utf-8") as handle:
    items = json.load(handle)

results = []
prefs = bpy.context.preferences


def target_obj(item):
    if item.get("scope") == "core":
        return getattr(prefs, item["target"], None)
    module = item.get("module", "")
    if module not in prefs.addons.keys():
        return None
    return prefs.addons[module].preferences


def coerce(value, ptype, is_array):
    if is_array:
        return [coerce(v, ptype, False) for v in value]
    if ptype == "BOOLEAN":
        return bool(value)
    if ptype == "INT":
        return int(value)
    if ptype == "FLOAT":
        return float(value)
    return str(value)


def values_equal(a, b, ptype):
    try:
        if ptype == "BOOLEAN":
            return bool(a) == bool(b)
        if ptype == "INT":
            return int(a) == int(b)
        if ptype == "FLOAT":
            return float(a) == float(b)
    except (TypeError, ValueError):
        return a == b
    return a == b


def save():
    try:
        with open(result_path, "w", encoding="utf-8") as handle:
            json.dump({"results": results}, handle, ensure_ascii=False, indent=1)
    except Exception:
        pass


# 第一遍：整批校验，不修改任何内存
valid = True
for index, item in enumerate(items):
    res = {"key": item.get("key"), "ok": False, "message": ""}
    results.append(res)
    obj = target_obj(item)
    if obj is None:
        res["message"] = "目标对象不存在（插件可能未启用）"
        valid = False
        continue
    prop = item["property"]
    try:
        rna_prop = obj.bl_rna.properties[prop]
    except KeyError:
        res["message"] = "属性不存在"
        valid = False
        continue
    if getattr(rna_prop, "is_readonly", False):
        res["message"] = "属性只读"
        valid = False
        continue
    try:
        current = getattr(obj, prop)
        if getattr(rna_prop, "is_array", False):
            current = list(current)
    except Exception as exc:
        res["message"] = "读取当前值失败：%s" % exc
        valid = False
        continue
    expected = item.get("expected_current")
    ptype = item.get("value_type", "")
    is_array = bool(item.get("is_array"))
    if item.get("force"):
        same = True  # 从历史快照恢复：以快照值为准，不要求与当前值一致
    elif is_array:
        same = isinstance(expected, list) and len(expected) == len(current) and all(
            values_equal(a, b, ptype) for a, b in zip(current, expected))
    else:
        same = values_equal(current, expected, ptype)
    if not same:
        res["message"] = "当前值已在别处被修改，与读取时不一致，请重新读取"
        valid = False
        continue
    try:
        item["_desired"] = coerce(item.get("desired"), ptype, is_array)
    except Exception as exc:
        res["message"] = "目标值类型不合法：%s" % exc
        valid = False
        continue
    res["ok"] = True

if not valid:
    save()
    print("BM_APPLY_RESULT=" + json.dumps({"saved": False, "results": results},
                                          ensure_ascii=False), flush=True)
    sys.exit(0)

# 第二遍：整批修改内存
applied = True
for item, res in zip(items, results):
    obj = target_obj(item)
    try:
        setattr(obj, item["property"], item["_desired"])
        res["ok"] = True
    except Exception as exc:
        res["ok"] = False
        res["message"] = "写入失败：%s" % exc
        applied = False

# 第三遍：回读校验
if applied:
    for item, res in zip(items, results):
        obj = target_obj(item)
        try:
            back = getattr(obj, item["property"])
            if getattr(obj.bl_rna.properties[item["property"]], "is_array", False):
                back = list(back)
            desired = item["_desired"]
            ptype = item.get("value_type", "")
            if isinstance(desired, list):
                ok = len(back) == len(desired) and all(
                    values_equal(a, b, ptype) for a, b in zip(back, desired))
            else:
                ok = values_equal(back, desired, ptype)
            if not ok:
                res["ok"] = False
                res["message"] = "回读值与目标不一致"
                applied = False
        except Exception as exc:
            res["ok"] = False
            res["message"] = "回读失败：%s" % exc
            applied = False

saved = False
if applied:
    print("BM_APPLY_SAVING=1", flush=True)
    try:
        bpy.ops.wm.save_userpref()
        saved = True
    except Exception as exc:
        for res in results:
            res["ok"] = False
            res["message"] = "保存偏好失败：%s" % exc
save()
print("BM_APPLY_RESULT=" + json.dumps({"saved": saved, "results": results},
                                      ensure_ascii=False), flush=True)
'''


def apply_preferences(exe: str, items: list[dict], timeout: float = 180,
                      progress=None, env: dict[str, str] | None = None) -> dict[str, Any]:
    """把修改写回 Blender 偏好。调用前必须已备份 userpref.blend。

    items 每项需含 scope/target/module/property/value_type/is_array/
    expected_current/desired/key。返回 {"saved":bool,"results":[...],...}。
    """
    temp_dir = Path(tempfile.mkdtemp(prefix="bm_apply_"))
    script = temp_dir / "apply_prefs.py"
    payload = temp_dir / "payload.json"
    result_file = temp_dir / "result.json"
    try:
        script.write_text(APPLY_SCRIPT, "utf-8")
        payload.write_text(json.dumps(items, ensure_ascii=False), "utf-8")
        run_env = {"BM_PAYLOAD": str(payload), "BM_RESULT": str(result_file)}
        run_env.update(env or {})

        def on_line(line: str):
            if line.startswith("BM_APPLY_RESULT="):
                return True  # 拿到结果即结束，不等 Blender 缓慢退出
            if line.startswith("BM_APPLY_SAVING=") and progress:
                try:
                    progress(95, "正在保存偏好文件")
                except Exception:
                    pass
            return None

        proc = run_capture_progress(
            [exe, "--background", "--python", str(script)],
            timeout=max(float(timeout), 180.0), on_line=on_line,
            cwd=str(Path(exe).parent), env=run_env)
        data: dict[str, Any] = {}
        if result_file.exists():
            try:
                data = json.loads(result_file.read_text("utf-8"))
            except Exception:
                data = {}
        for line in proc.output.splitlines():
            if line.startswith("BM_APPLY_RESULT="):
                try:
                    data = json.loads(line[len("BM_APPLY_RESULT="):])
                except Exception:
                    pass
        data.setdefault("saved", False)
        data.setdefault("results", [])
        data["output"] = proc.output or ""
        data["timed_out"] = proc.timed_out
        data["exit_code"] = proc.code
        return data
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
