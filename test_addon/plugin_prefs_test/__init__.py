"""插件参数保存测试。

这是一个专门配合 Blender 管家测试「插件参数读取 / 保存 / 恢复」的最小插件：
- 在插件偏好设置里提供常见的参数类型（开关、整数、浮点、文本、枚举、颜色、向量、目录）；
- 提供「保存预设」把当前参数写入预设目录中的 JSON；
- 提供「恢复默认设置」把所有参数重置为注册默认值。

它不做任何实际功能，只用于验证：
1. 在 Blender 中修改参数并退出后，管家能否保存快照；
2. 手动读取当前参数时，管家能否读出这里的参数；
3. 恢复偏好快照后，这些参数能否回到修改前的状态。
"""
from __future__ import annotations

import json
import os
import time

import bpy
from bpy.props import (BoolProperty, EnumProperty, FloatProperty,
                       FloatVectorProperty, IntProperty, StringProperty)

bl_info = {
    "name": "插件参数保存测试",
    "author": "Blender 管家",
    "version": (1, 0, 0),
    "blender": (2, 93, 0),
    "location": "偏好设置 > 插件 > 插件参数保存测试；3D 视图侧栏 > 参数测试",
    "description": "用于测试 Blender 管家读取、保存、恢复插件参数设置，不具备实际功能。",
    "category": "System",
}

ADDON_ID = __package__ if __package__ else "plugin_prefs_test"
PRESET_KEYS = (
    "enable_feature", "panel_title", "iterations", "opacity", "mode",
    "accent_color", "offset", "preset_dir", "preset_note",
)


def get_prefs(context=None):
    context = context or bpy.context
    addon = context.preferences.addons.get(ADDON_ID)
    return addon.preferences if addon else None


def default_preset_dir() -> str:
    return bpy.utils.user_resource(
        "CONFIG", path=os.path.join("plugin_prefs_test", "presets"), create=True)


def preset_values(prefs) -> dict:
    data = {}
    for key in PRESET_KEYS:
        try:
            value = getattr(prefs, key)
        except Exception:
            continue
        if isinstance(value, (bool, int, float, str)):
            data[key] = value
        else:
            try:
                data[key] = list(value)
            except Exception:
                data[key] = str(value)
    data["saved_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    return data


class PREFSTEST_AddonPreferences(bpy.types.AddonPreferences):
    bl_idname = ADDON_ID

    enable_feature: BoolProperty(
        name="启用示例功能", default=True, description="布尔类型参数")
    panel_title: StringProperty(
        name="面板标题", default="插件参数保存测试", description="字符串参数")
    iterations: IntProperty(
        name="迭代次数", default=8, min=1, max=100, description="整数类型参数")
    opacity: FloatProperty(
        name="不透明度", default=0.75, min=0.0, max=1.0, description="浮点类型参数")
    mode: EnumProperty(
        name="工作模式",
        items=[
            ("FAST", "快速", "以速度优先"),
            ("BALANCED", "平衡", "速度与质量平衡"),
            ("QUALITY", "高质量", "以质量优先"),
        ],
        default="BALANCED",
        description="枚举类型参数",
    )
    accent_color: FloatVectorProperty(
        name="强调色", subtype="COLOR", size=4,
        default=(0.33, 0.66, 1.0, 1.0), min=0.0, max=1.0,
        description="颜色参数（FloatVector）")
    offset: FloatVectorProperty(
        name="偏移", subtype="TRANSLATION", size=3,
        default=(0.0, 0.0, 0.0), description="三维向量参数")
    preset_dir: StringProperty(
        name="预设保存目录", subtype="DIR_PATH", default="",
        description="保存参数预设 JSON 的目录，留空时自动创建到 Blender 配置目录")
    preset_note: StringProperty(
        name="预设备注", default="测试预设", description="写入预设文件的备注文本")
    last_preset: StringProperty(name="最近预设", default="")
    save_count: IntProperty(name="累计保存次数", default=0, min=0)

    def draw(self, context):
        layout = self.layout
        box = layout.box()
        box.label(text="常用参数（修改后退出 Blender，再由管家保存/读取）", icon="PREFERENCES")
        col = box.column(align=True)
        col.prop(self, "enable_feature")
        col.prop(self, "panel_title")
        col.prop(self, "iterations")
        col.prop(self, "opacity")
        col.prop(self, "mode")
        col.prop(self, "accent_color")
        col.prop(self, "offset")

        preset_box = layout.box()
        preset_box.label(text="预设目录", icon="FILE_FOLDER")
        row = preset_box.row(align=True)
        row.prop(self, "preset_dir", text="")
        row.operator("prefs_test.save_preset", text="保存预设", icon="FILE_TICK")
        preset_box.prop(self, "preset_note")
        preset_box.operator("prefs_test.open_preset_dir", text="打开预设目录",
                            icon="FILEBROWSER")
        if self.last_preset:
            preset_box.label(text="最近保存：" + self.last_preset)
        preset_box.label(text=f"累计保存次数：{self.save_count}")

        layout.separator()
        layout.operator("prefs_test.restore_defaults", text="恢复默认设置",
                        icon="LOOP_BACK")


class PREFSTEST_OT_save_preset(bpy.types.Operator):
    bl_idname = "prefs_test.save_preset"
    bl_label = "保存预设"
    bl_description = "把当前插件参数写入预设目录中的 JSON 文件"

    def execute(self, context):
        prefs = get_prefs(context)
        if prefs is None:
            self.report({"ERROR"}, "未找到插件偏好设置")
            return {"CANCELLED"}
        folder = bpy.path.abspath(prefs.preset_dir) if prefs.preset_dir else ""
        if not folder:
            folder = default_preset_dir()
        try:
            os.makedirs(folder, exist_ok=True)
            filename = "preset_" + time.strftime("%Y%m%d_%H%M%S") + ".json"
            path = os.path.join(folder, filename)
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(preset_values(prefs), handle, ensure_ascii=False, indent=2)
        except Exception as exc:
            self.report({"ERROR"}, f"保存预设失败：{exc}")
            return {"CANCELLED"}
        prefs.preset_dir = folder
        prefs.last_preset = path
        prefs.save_count += 1
        self.report({"INFO"}, f"已保存预设：{path}")
        return {"FINISHED"}


class PREFSTEST_OT_open_preset_dir(bpy.types.Operator):
    bl_idname = "prefs_test.open_preset_dir"
    bl_label = "打开预设目录"
    bl_description = "在系统文件管理器中打开预设目录"

    def execute(self, context):
        prefs = get_prefs(context)
        if prefs is None:
            return {"CANCELLED"}
        folder = bpy.path.abspath(prefs.preset_dir) if prefs.preset_dir else ""
        if not folder:
            folder = default_preset_dir()
            prefs.preset_dir = folder
        try:
            os.makedirs(folder, exist_ok=True)
            bpy.ops.wm.path_open(filepath=folder)
        except Exception as exc:
            self.report({"ERROR"}, f"无法打开目录：{exc}")
            return {"CANCELLED"}
        return {"FINISHED"}


class PREFSTEST_OT_restore_defaults(bpy.types.Operator):
    bl_idname = "prefs_test.restore_defaults"
    bl_label = "恢复默认设置"
    bl_description = "把本插件的所有参数恢复为默认值"

    def execute(self, context):
        prefs = get_prefs(context)
        if prefs is None:
            return {"CANCELLED"}
        count = 0
        for prop in prefs.bl_rna.properties:
            if prop.identifier == "rna_type" or prop.is_readonly:
                continue
            try:
                prefs.property_unset(prop.identifier)
                count += 1
            except Exception:
                continue
        self.report({"INFO"}, f"已恢复默认设置（{count} 项）")
        return {"FINISHED"}


class PREFSTEST_PT_panel(bpy.types.Panel):
    bl_label = "插件参数保存测试"
    bl_idname = "PREFSTEST_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "参数测试"

    def draw(self, context):
        prefs = get_prefs(context)
        layout = self.layout
        if prefs is None:
            layout.label(text="请先在偏好设置中启用插件")
            return
        layout.prop(prefs, "enable_feature")
        layout.prop(prefs, "iterations")
        layout.prop(prefs, "opacity")
        layout.prop(prefs, "mode")
        layout.prop(prefs, "accent_color")
        column = layout.column(align=True)
        column.operator("prefs_test.save_preset", text="保存预设", icon="FILE_TICK")
        column.operator("prefs_test.restore_defaults", text="恢复默认设置",
                        icon="LOOP_BACK")


CLASSES = (
    PREFSTEST_AddonPreferences,
    PREFSTEST_OT_save_preset,
    PREFSTEST_OT_open_preset_dir,
    PREFSTEST_OT_restore_defaults,
    PREFSTEST_PT_panel,
)


def register():
    for cls in CLASSES:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES):
        try:
            bpy.utils.unregister_class(cls)
        except Exception:
            pass


if __name__ == "__main__":
    register()
