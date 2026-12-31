# Blender 管家 1.1.9

在 Windows 10 / 11 x64 上集中管理多个 Blender 版本、插件、偏好与备份。

[下载便携版](https://github.com/XuanSi666/Blender-Manager-CN/releases/download/v1.1.9/BlenderManagerCN_1.1.9_portable.zip) · [更新说明](https://github.com/XuanSi666/Blender-Manager-CN/releases/tag/v1.1.9) · [版本列表](https://github.com/XuanSi666/Blender-Manager-CN/releases)

## 开始使用

1. 完整解压到可写目录，保留 _internal 与 portable.flag，双击 BlenderManagerCN.exe。首次启动会在同目录创建 data。升级请先备份数据，解压到新目录。
2. 在「Blender 版本」扫描或添加 blender.exe，指定当前版本。在设置中添加自定义扫描目录和共享插件目录，也可以设置 BLENDER_SHARED_ADDONS 指向一个共享目录。
3. 在「插件安装」选择 ZIP、插件目录或 Python 文件。在「插件管理」搜索、启用、禁用或卸载当前版本的插件。
4. 打开「多版本检测」，先快速预检，再按需实测可信插件。后台实测会执行代码，不能保证第三方插件不会在电脑上写入数据。
5. 使用「备份与迁移」保护插件和偏好。工作台提供启停方案、回收站、版本回退、诊断和环境包等工具。

## 从源码运行与构建

在 Windows 上使用 Python 3.12 x64，在源码根目录打开命令提示符。以下命令使用独立虚拟环境。

```bat
py -3.12 -m venv .venv
call .venv\Scripts\activate.bat
python -m pip install -r requirements.txt
python -B app\main.py
```

构建前请备份 dist 下的旧文件。运行以下命令会重新生成 dist/BlenderManagerCN。发布时只分发尚未运行过的构建目录。

```bat
python -m pip install PyInstaller==6.22.3 PySide6==6.11.1
build_portable.bat
```

使用 `python -B app/main.py --self-check` 自检。tools 下的实机测试脚本按需配置 BM_TEST_ROOT 和测试样本，默认使用相对目录 test_fixtures。test_addon 是用于开发的示例插件。

## 许可

[PolyForm Noncommercial 1.0.0](LICENSE) 仅允许非商业使用。详见 [第三方说明](THIRD_PARTY_NOTICES.md)。本项目为独立工具，与 Blender 官方无隶属关系。
