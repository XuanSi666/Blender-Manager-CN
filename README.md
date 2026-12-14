# Blender 管家（Blender Manager CN）

面向 Windows 的 Blender 多版本、插件与偏好设置管理工具。

- **当前版本**：V1.0
- **运行平台**：Windows 10 / 11
- **项目地址**：<https://github.com/XuanSi666/Blender-Manager-CN>
- **下载地址**：<https://github.com/XuanSi666/Blender-Manager-CN/releases>
- **许可证**：[PolyForm Noncommercial 1.0.0](LICENSE)（禁止任何形式的商业使用）

## 软件介绍

Blender 管家把“版本、插件、偏好、测试、备份”放在同一个窗口里，适合同时安装多个 Blender 版本、插件数量较多的用户。软件完全在本地运行，不上传插件、路径或偏好内容。

本软件由 AI 编程完成，开源分享仅供学习交流，**禁止任何形式的商业行为**。

## 主要功能

以下按软件左侧菜单顺序介绍，截图均来自 V1.0 实际界面。

### 首页

![首页](docs/screenshots/01-home.png)

集中展示版本与环境、插件状态、偏好设置快照、加载测试与关于软件五个入口，并统计已登记版本、插件、快照与测试数量；顶部可直接启动当前 Blender 版本。

### Blender 版本

![Blender 版本](docs/screenshots/02-blender-version.png)

扫描或手动添加 Blender 安装目录（也可直接指定 `blender.exe`），在后台读取真实版本、Python 版本、插件目录与扩展仓库；支持设为当前版本、重新检测与启动次数统计。

### 插件管理

![插件管理](docs/screenshots/03-addons.png)

扫描传统插件、扩展与自定义目录，支持按名称/拼音搜索、按首字母筛选、按分类与类型过滤；可批量启用/禁用、安装与卸载，并显示真实启用状态、多版本兼容检测与安装目录。

### 插件安装

![插件安装](docs/screenshots/04-addon-install.png)

支持选择 ZIP、插件文件夹或 `.py` 文件，自动识别插件结构、类型、模名与目标安装位置；安装前确认目标 Blender 版本，覆盖同名插件时自动创建备份，也可勾选“安装后立即启用”。

### 多版本检测

![多版本检测](docs/screenshots/05-multi-version-check.png)

以“插件 × Blender 版本”矩阵展示兼容性：绿色为成功、黄色为异常、红色为加载失败、灰色为未检测；支持单版本/全版本测试与测试记录查看，异常可一键重试。

### 备份与迁移

![备份与迁移](docs/screenshots/06-backup-migrate.png)

按插件打包为 ZIP 备份，包含插件目录与 `bm_backup.json` 元信息；恢复前自动保存当前状态，跨版本迁移只复制、不移动原文件，备份记录可查看详情与清理。

### 设置中心

![设置中心](docs/screenshots/07-settings.png)

统一管理常规设置、兼容性测试、主题美化、壁纸与图标、实时桥接、自动保存；在“关于软件”中查看版本信息、GitHub 地址并手动检查更新。

### 其他特性

- **真实启用状态**：Blender 运行时通过本机桥接读取实例；未运行时解析该版本的 `userpref.blend`。
- **偏好设置快照**：保存完整 `userpref.blend` 与插件启用清单，支持恢复、固定与自动清理。
- **自动保存**：只跟踪由管家启动的 Blender，退出后检测到变化才生成新快照，不覆盖旧快照。
- **深空玻璃界面**：统一卡片、输入框、弹层样式，可调整圆角、边框、卡片透明度与视频壁纸。
- **自适应布局**：表格列宽随窗口变化，优先补足显示不全的文字列，再平均分配剩余空间。
- **高 DPI 支持**：默认窗口按 2330×1540 物理像素打开，并随屏幕缩放比例自动换算。
- **便携运行**：便携版数据写入程序目录下的 `data\`，整个文件夹拷走即可继续使用。
- **界面提示精简**：去掉多余的鼠标悬停提示，减少遮挡与闪烁。
- **内置应用图标**：exe 内嵌 Blender 图标，资源管理器与任务栏显示一致。

## 下载与安装

1. 打开 [Releases](https://github.com/XuanSi666/Blender-Manager-CN/releases)，下载 `BlenderManagerCN_1.0_portable.zip`。
2. 解压到任意目录，双击 `BlenderManagerCN.exe` 运行，无需安装。
3. 首次运行会在程序目录生成 `data\manager.json`；移动软件时请连同整个文件夹一起复制。
4. 软件没有代码签名，Windows SmartScreen 提示时选择“更多信息 → 仍要运行”。

## 从源码运行

需要 Python 3.12+ 与 Windows 10/11：

```powershell
pip install -r requirements.txt
python launcher.py
```

也可以双击 `run_windows.bat`。

### 自行打包便携版

直接双击 `build_portable.bat` 即可（已包含图标与资源文件），等价命令：

```powershell
python -m PyInstaller --noconfirm --clean --windowed --name BlenderManagerCN `
  --icon "app/ui/blender.ico" `
  --add-data "app/ui/blender_logo_mask.png;app/ui" `
  --add-data "app/ui/blender.ico;app/ui" `
  --add-data "app/core/bridge/bm_bridge.py;app/core/bridge" `
  app/main.py
```

打包完成后，在 `dist\BlenderManagerCN\` 中新建空文件 `portable.flag` 和空目录 `data\`，即可作为便携版分发。

> `app/ui/blender.ico` 是软件默认图标，打包时通过 `--icon` 内嵌进 exe；缺少它时资源管理器与任务栏会显示系统通用图标。

## 使用说明

1. **版本管理**：点击“添加安装目录”选择 Blender 安装目录（不是单个 exe 也可以），或使用扫描目录批量登记。
2. **插件管理**：进入插件页后选择当前版本，查看插件状态；通过管家启动 Blender 时才能读取运行时真实状态。
3. **偏好快照**：在“偏好设置”中手动保存快照；自动保存只针对由管家启动的 Blender，退出后检测到变化才创建新快照。
4. **备份与迁移**：按插件创建备份包；恢复前会先保存当前状态，迁移只复制到目标版本。
5. **加载测试**：选择插件与版本后后台加载，测试历史会记录成功率和日志。
6. **设置中心**：调整主题、壁纸、卡片透明度、版本栏位置、自动保存、并发测试与更新检查。

## 数据位置

- **便携版**：`BlenderManagerCN.exe` 同级的 `data\`，包含 `manager.json`、设置快照、备份包与日志。
- **源码运行**：默认 `%APPDATA%\BlenderManagerCN`。
- 所有数据仅保存在本地；只有手动点击“检查更新”时才会访问 GitHub 公开 API。

## 检查更新

设置中心 →“关于软件” → 点击“检查更新”。软件会读取 GitHub 最新 Release：

- 发现更高版本时显示可点击的下载提示；
- 当前已是最新版本时显示当前版本号；
- 尚未发布 Release 时显示“暂无发布版本”。

## 常见问题

**扫描不到 Blender？**
在“版本管理”中手动添加安装目录；部分绿色版或自定义目录需要手动指定。

**插件全部变成未启用？**
Blender 重置偏好后，启用清单会写入 `userpref.blend`。在偏好快照中找到重置前的记录并恢复，重启 Blender 即可。

**自动保存为什么没有生成快照？**
自动保存只跟踪由管家启动的 Blender；直接从桌面启动的实例不会记录。退出时偏好没有变化也不会新建快照。

**会被杀毒软件误报吗？**
便携版使用 PyInstaller 打包且未签名，可能出现误报。请从本项目 Releases 下载，并自行校验来源。

## 开源声明

本项目采用 **PolyForm Noncommercial License 1.0.0**：

- 允许个人学习、研究、修改与分享；
- **禁止任何形式的商业使用**，包括但不限于收费分发、商业软件集成、商业服务与商业培训；
- 使用或分发时请保留本许可证与版权声明。

本软件由 AI 编程完成，按“现状”提供，不附带任何明示或默示担保。后台测试会执行插件代码，请只测试可信来源的插件。第三方组件与许可证见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。

## 反馈与贡献

欢迎通过 [GitHub Issues](https://github.com/XuanSi666/Blender-Manager-CN/issues) 反馈问题或提交 Pull Request。

提交问题时请说明：Blender 版本、插件名称与版本、操作步骤、错误日志或截图。请勿在 Issue 中上传包含个人路径的完整 `manager.json`。