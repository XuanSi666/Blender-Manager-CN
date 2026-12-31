# 第三方开源项目说明（Blender 管家 1.0）

1.0 的主题适配层是在本项目原有深空玻璃主题基础上，参考以下项目的公开设计思路实现的。
**没有把任何第三方主题框架作为运行依赖安装，也没有混用多套主题引擎。**

| 项目 | 许可证 | 使用方式 |
| --- | --- | --- |
| [Qt-Material](https://github.com/dunderlab/qt-material) | BSD 2-Clause | 参考其按控件状态拆分 QSS、统一控件样式的组织方式；未复制其源码，未安装该库。 |
| [QtShadcn](https://github.com/BugCodeX/QtShadcn) | MIT | 参考“设计令牌 → 组件语义”的分层方式；未复制其源码，未安装该库。 |
| [PyQt-Fluent-Widgets / QFluentWidgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets) | GPL-3.0 | 仅做机制调研。因其 GPL-3.0 许可证与本项目不兼容，未复制任何代码、资源，也未引入依赖。 |

## 许可证原文要点

- **BSD 2-Clause**：允许在保留版权声明与免责声明的前提下使用、修改和再分发。
- **MIT**：允许在保留版权声明与许可声明的前提下使用、修改和再分发。
- **GPL-3.0**：具有传染性的 copyleft 许可证；本项目未使用其代码。

## 依赖变化

- 无新增 Python / Qt 依赖。
- 仍使用项目原有的 PySide6。
- 复选框、单选框状态图由 `app/ui/theme.py` 在运行时用 QPainter 生成，不引入外部图标包。

## Windows 便携版运行库

本次构建使用 Python 3.12.6、PySide6 6.11.1、Qt 6 和 shiboken6 6.11.1，通过 PyInstaller 6.22.3 打包。各运行库适用其各自的许可证。Qt 动态库保存在 _internal 中。便携包附带 Python 许可文件。

- Python 许可与源码 https://www.python.org/downloads/release/python-3126/
- Qt for Python 许可 https://doc.qt.io/qtforpython-6/licenses.html
- Qt 许可 https://doc.qt.io/qt-6/licensing.html
- Qt 及 Qt for Python 源码 https://download.qt.io/archive/qt/ 和 https://download.qt.io/official_releases/QtForPython/
- GNU LGPL 第三版 https://www.gnu.org/licenses/lgpl-3.0.html
- PyInstaller 许可及打包例外 https://pyinstaller.org/en/stable/license.html
