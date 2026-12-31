"""Blender 管家工作台。"""
from pathlib import Path
import threading

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QTabWidget, QWidget, QVBoxLayout, QHBoxLayout,
    QTableWidget, QHeaderView, QAbstractItemView, QLabel, QLineEdit, QPushButton,
    QFileDialog, QCheckBox, QComboBox)

from app.core import workbench as wb, exchange
from app.models import format_time
from app.ui.widgets import ThemedDialog, muted, setup_table, make_item, SectionTitle
from app.ui.message_box import QMessageBox
from app.workers.tasks import FunctionWorker


def button(layout, label, callback, primary=False):
    b = QPushButton(label)
    b.setAutoDefault(False)
    if not primary:
        b.setObjectName("ghost")
    b.clicked.connect(callback)
    layout.addWidget(b)
    return b


def line(layout):
    h = QHBoxLayout()
    h.setSpacing(8)
    layout.addLayout(h)
    return h


def table(layout, titles, multi=False):
    t = QTableWidget(0, len(titles))
    t.setHorizontalHeaderLabels(titles)
    setup_table(t, row_height=36)
    if not multi:
        t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.horizontalHeader().setSectionResizeMode(len(titles)-1, QHeaderView.Stretch)
    layout.addWidget(t, 1)
    return t


def fill(t, rows):
    t.setRowCount(0)
    t.setRowCount(len(rows))
    for i, row in enumerate(rows):
        for col, value in enumerate(row):
            text = str(value)
            t.setItem(i, col, make_item(text, tooltip=text))


class Workbench(ThemedDialog):
    def __init__(self, ctx, parent=None):
        super().__init__(parent)
        self.ctx = ctx
        self.store = ctx.store
        self.v = ctx.current_version()
        self.extra = ctx.extra_dirs()
        self.worker = None
        self.items = []
        self.state = None
        self.choices = {}
        self.setWindowTitle("Blender 管家  ·  工作台")
        self.resize(980, 635)
        self.setMinimumSize(790, 500)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 16, 20, 14)
        layout.setSpacing(12)
        head = line(layout)
        head.addWidget(SectionTitle("工作台"))
        tag = QLabel("Blender  " + self.v.version if self.v else "尚未选择 Blender")
        if self.v:
            tag.setToolTip(self.v.exe)
        head.addWidget(tag)
        head.addStretch()
        self.refresh = button(head, "重新扫描", self.scan)
        self.launch = button(head, "出厂设置启动", self.factory, True)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        self.profiles_tab()
        self.history_tabs()
        self.tools_tabs()
        self.packages_tab()
        self.download_tab()
        bottom = line(layout)
        self.status = muted("请先在主窗口登记并选择 Blender，可直接使用回收站和官方下载。")
        bottom.addWidget(self.status, 1)
        self.cancel = button(bottom, "取消下载", self.stop_download)
        self.cancel.hide()
        self.close_btn = button(bottom, "关闭", self.reject)
        self.history()
        self.available(True)
        if self.v:
            self.status.setText("正在准备插件列表…")
            QTimer.singleShot(0, self.scan)
        else:
            for idx in [0, 2, 3, 4, 5]:
                self.tabs.setTabEnabled(idx, False)
            self.tabs.setCurrentIndex(1 if self.trash else 6)

    def tab(self, title, intro):
        w = QWidget()
        box = QVBoxLayout(w)
        box.setContentsMargins(14, 15, 14, 12)
        box.setSpacing(11)
        box.addWidget(muted(intro))
        self.tabs.addTab(w, title)
        return box

    def available(self, ready):
        self.tabs.setEnabled(ready)
        self.refresh.setEnabled(ready and bool(self.v))
        self.launch.setEnabled(ready and bool(self.v))
        self.close_btn.setEnabled(ready)
        if ready:
            self.cancel.hide()

    def reject(self):
        if not self.worker:
            super().reject()

    def closeEvent(self, event):
        if self.worker:
            event.ignore()
        else:
            super().closeEvent(event)

    def ask(self, title, message):
        return QMessageBox.question(self, title, message) == QMessageBox.Yes

    def notice(self, message):
        QMessageBox.information(self, "工作台", str(message))

    def run(self, label, func, callback=None, modifies=False):
        if self.worker:
            return
        self.available(False)
        self.status.setText(label + "…")
        self.callback = callback or self.notice
        self.modifies = modifies
        self.outcome = None
        self.worker = FunctionWorker(func)
        self.worker.progress.connect(self.status.setText)
        self.worker.done.connect(self.completed)
        self.worker.failed.connect(self.failed)
        self.worker.finished.connect(self.finished_job)
        self.worker.start()

    def completed(self, value):
        self.outcome = True, value

    def failed(self, message, trace):
        self.outcome = False, message

    def finished_job(self):
        self.worker.deleteLater()
        self.worker = None
        self.available(True)
        ok, value = self.outcome or (False, "任务中断")
        self.status.setText("操作完成" if ok else "未完成，请检查提示。")
        if self.modifies:
            self.history()
            self.ctx.invalidate_enabled()
            self.ctx.invalidate_addons()
        callback, reload = self.callback, self.modifies
        if ok:
            callback(value)
        else:
            QMessageBox.warning(self, "操作未完成", str(value))
        if reload and self.v:
            self.scan()

    def factory(self):
        if self.ask("出厂设置启动", f"{self.v.exe}\n\n本次使用出厂设置，关闭脚本自动执行。不会清空现有文件。请勿在该会话中保存偏好。继续吗？"):
            try:
                wb.factory_start(self.v)
            except OSError as exc:
                self.notice(exc)

    def scan(self):
        self.run("扫描插件与测试记录", lambda: wb.scan(self.store, self.v, self.extra), self.scanned)

    def scanned(self, data):
        self.items, self.state, notes, times = data
        fill(self.issues, notes)
        fill(self.ranks, [(i, f"{ms / 1000:.2f} 秒", n, result, m)
                          for i, (ms, n, result, m) in enumerate(times, 1)])
        self.status.setText(f"可配置插件 {len(self.items)} 个    ·    诊断提示 {len(notes)} 条    ·    有效耗时记录 {len(times)} 条")
        self.load_names(self.names.currentText())
        self.history()

    def profiles_tab(self):
        box = self.tab("工作方案", "选中一行或多行，指定启用、禁用或保持原状。保存方案后可随时切换。只读、重复和状态未知的插件不会被切换。")
        h = line(box)
        self.names = QComboBox()
        self.names.setMinimumWidth(165)
        self.names.currentIndexChanged.connect(self.select_name)
        h.addWidget(self.names)
        self.name = QLineEdit()
        self.name.setPlaceholderText("新方案名，例如 建模、渲染")
        self.name.setMaxLength(48)
        h.addWidget(self.name, 1)
        button(h, "保存方案", self.save)
        button(h, "删除方案", self.remove)
        h = line(box)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索插件名或模块")
        self.search.textChanged.connect(self.filter)
        h.addWidget(self.search, 1)
        button(h, "设为启用", lambda: self.set_rows(True))
        button(h, "设为禁用", lambda: self.set_rows(False))
        button(h, "保持原状", lambda: self.set_rows(None))
        self.grid = table(box, ["插件名称", "当前状态", "方案动作", "模块"], True)
        h = line(box)
        self.summary = muted("等待扫描")
        h.addWidget(self.summary, 1)
        button(h, "用当前状态填充", self.capture)
        button(h, "预览并应用", self.apply, True)

    def load_names(self, selected):
        self.names.blockSignals(True)
        self.names.clear()
        self.names.addItem("新建方案")
        self.names.addItems(sorted(wb.profiles(self.store, self.v)))
        self.names.setCurrentIndex(max(0, self.names.findText(selected)))
        self.names.blockSignals(False)
        self.select_name()

    def select_name(self, *_):
        name = self.names.currentText() if self.names.currentIndex() > 0 else ""
        self.name.setText(name)
        self.choices = dict(wb.profiles(self.store, self.v).get(name, {}))
        state = {True:"已启用", False:"已禁用", None:"未知"}
        fill(self.grid, [(a.name, state[self.state.is_enabled(a.module)], "", a.module) for a in self.items])
        self.render_choices()
        self.filter()

    def render_choices(self):
        for i, a in enumerate(self.items):
            val = self.choices.get(a.module)
            self.grid.setItem(i, 2, make_item({True:"启用", False:"禁用", None:"保持原状"}[val],
                {True:"#46dcb2", False:"#ffaf78", None:"#97afc7"}[val]))
        diff, skipped = wb.changes(self.items, self.state, self.choices)
        self.summary.setText(f"已指定 {len(self.choices)} 项    ·    需切换 {len(diff)} 项    ·    将跳过 {len(skipped)} 项")

    def filter(self, *_):
        key = self.search.text().strip().casefold()
        for i, a in enumerate(self.items):
            self.grid.setRowHidden(i, key not in (a.name+" "+a.module).casefold())

    def set_rows(self, val):
        for index in self.grid.selectionModel().selectedRows():
            if not self.grid.isRowHidden(index.row()):
                key = self.items[index.row()].module
                if val is None:
                    self.choices.pop(key, None)
                else:
                    self.choices[key] = val
        self.render_choices()

    def capture(self):
        self.choices = {a.module: val for a in self.items if (val := self.state.is_enabled(a.module)) is not None}
        self.render_choices()

    def save(self):
        name = self.name.text().strip()
        if name == "新建方案":
            return self.notice("请换一个方案名")
        if name in wb.profiles(self.store, self.v) and not self.ask("保存方案", f"替换方案「{name}」吗？"):
            return
        try:
            wb.save_profile(self.store, self.v, name, self.choices)
            self.load_names(name)
            self.status.setText(f"已保存「{name}」")
        except Exception as exc:
            self.notice(exc)

    def remove(self):
        name = self.names.currentText()
        if self.names.currentIndex() > 0 and self.ask("删除方案", f"删除方案「{name}」？不会卸载插件。"):
            try:
                wb.save_profile(self.store, self.v, name, None)
                self.load_names("")
            except Exception as exc:
                self.notice(exc)

    def apply(self):
        diff, skipped = wb.changes(self.items, self.state, self.choices)
        if not diff:
            return self.notice(f"没有可切换的项目。跳过 {len(skipped)} 项，请检查插件和已保存偏好。")
        detail = "\n".join(("启用  " if val else "禁用  ") + a.name for a, val in diff)
        if self.ask("切换工作方案", f"目标 {self.v.exe}\n需关闭该版本 Blender。将备份偏好并后台启动 Blender 加载插件、保存设置。仅对可信插件继续。\n跳过 {len(skipped)} 项\n\n{detail}"):
            self.run("切换工作方案", lambda: wb.apply_profile(self.store, self.v, self.extra, diff), modifies=True)

    def history_tabs(self):
        box = self.tab("回收站", "插件存放在原目录下的 .bm_recycle 文件夹。还原不会覆盖现有项目。更换电脑前请连同原目录一起保留。")
        self.bin = table(box, ["插件", "版本", "Blender", "回收时间", "原位置"])
        h = line(box)
        button(h, "永久删除选中项", lambda: self.take(True))
        h.addStretch()
        button(h, "还原至原位置", lambda: self.take(False), True)
        box = self.tab("版本回退", "从当前 Blender 可写目录的备份中选择版本。回退前自动备份现有插件。其他目录请使用主窗口的「备份与迁移」。")
        self.records = table(box, ["插件", "版本", "备份时间", "来源", "原位置"])
        h = line(box)
        h.addStretch()
        button(h, "回退到选中版本", self.rollback, True)

    def history(self):
        self.trash = list(self.store.data.get("trash", []))
        fill(self.bin, [(r["name"], r["version"], r["blender"], format_time(r["time"]), r["origin"]) for r in self.trash])
        roots = wb.writable_roots(self.v, self.extra) if self.v else set()
        self.backups = sorted([r for r in self.store.backups if Path(r.source_path).parent.resolve() in roots],
                              key=lambda r: r.created_at, reverse=True)
        fill(self.records, [(r.addon_name, r.addon_version, format_time(r.created_at), r.note or "手动备份", r.source_path)
                            for r in self.backups])

    def take(self, permanent):
        i = self.bin.currentRow()
        if i < 0:
            return self.notice("请先选中一条回收记录。")
        row = self.trash[i]
        action = "永久删除，无法撤销" if permanent else "还原到原位置"
        if self.ask(action, f"{row['name']}\n原位置 {row['origin']}\n\n确认{action}？"):
            self.run("处理回收记录", lambda: wb.take_out(self.store, row, permanent), modifies=True)

    def rollback(self):
        i = self.records.currentRow()
        if i < 0:
            return self.notice("请先选中一条备份记录。")
        rec = self.backups[i]
        if self.ask("确认回退", f"回退至 {rec.addon_name} · {rec.addon_version}\n{rec.source_path}\n\n共用该目录的版本也会受影响。继续吗？"):
            self.run("回退插件版本", lambda: wb.rollback(self.store, self.v, self.extra, rec), modifies=True)

    def tools_tabs(self):
        box = self.tab("插件诊断", "检查同名模块、扩展清单和声明的版本范围。未列出的插件仍需实际加载测试。")
        self.issues = table(box, ["类型", "插件 / 模块", "详情或文件位置"])
        box = self.tab("加载耗时", "按最近一次有效的后台测试总耗时排列，包含 Blender 启动时间。请在主窗口完成兼容性测试后重新扫描。")
        self.ranks = table(box, ["排名", "后台总耗时", "插件", "结果", "模块"])

    def packages_tab(self):
        box = self.tab("环境包", "导出包含已保存的偏好、本地插件和路径记录。请妥善保管。内置和官方在线插件需在 Blender 中另行获取。")
        box.addWidget(SectionTitle("保存当前环境"))
        h = line(box)
        button(h, "导出环境 ZIP", self.export_zip)
        h.addStretch()
        box.addSpacing(18)
        box.addWidget(SectionTitle("导入到所选 Blender"))
        box.addWidget(muted("仅接受可信、相同主次版本的管家环境包。插件写入本机默认目录。请先关闭 Blender。"))
        self.overwrite = QCheckBox("允许替换同名插件，替换前逐个备份")
        self.prefs = QCheckBox("同时恢复整份偏好设置，覆盖前另存当前偏好。旧电脑中的路径可能需要手动调整")
        box.addWidget(self.overwrite)
        box.addWidget(self.prefs)
        h = line(box)
        button(h, "选择 ZIP 并预览", self.import_zip, True)
        h.addStretch()
        box.addStretch()

    def export_zip(self):
        path, _ = QFileDialog.getSaveFileName(self, "导出到新文件", "Blender环境.zip", "ZIP (*.zip)")
        if path:
            self.run("导出环境", lambda: exchange.export_package(self.store, self.v, self.extra, Path(path)))

    def import_zip(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择可信环境包", "", "ZIP (*.zip)")
        if path:
            self.run("检查环境包", lambda: exchange.read_package(path, self.v), lambda plan: self.preview(path, plan))

    def preview(self, path, plan):
        overwrite, prefs = self.overwrite.isChecked(), self.prefs.isChecked()
        details = "\n".join(("新增" if not exists else "替换" if overwrite else "跳过") + "  " + str(dest)
                            for _, dest, exists in plan)
        if self.ask("确认导入", f"{self.v.exe}\n{'将覆盖整份偏好设置' if prefs else '保留当前偏好'}。按项保存，单项失败不会撤销已完成项。\n\n{details}"):
            self.run("导入环境", lambda: exchange.import_package(self.store, self.v, path, plan, prefs, overwrite), modifies=True)

    def download_tab(self):
        box = self.tab("官方下载", "手动从 download.blender.org 获取 Windows 版本。仅保存官方 ZIP 并核对 SHA-256，不会自动解压或执行。")
        h = line(box)
        button(h, "获取官方系列", lambda: self.run("获取版本", exchange.releases, self.got_releases))
        self.branches = QComboBox()
        self.branches.currentIndexChanged.connect(self.clear_files)
        h.addWidget(self.branches, 1)
        button(h, "列出安装包", self.fetch_files)
        self.files = table(box, ["架构", "官方文件名"])
        h = line(box)
        h.addStretch()
        button(h, "下载选中 ZIP", self.download, True)

    def got_releases(self, names):
        self.branches.clear()
        self.branches.addItems(names)
        self.fetch_files()

    def clear_files(self, *_):
        self.files.setRowCount(0)

    def fetch_files(self):
        branch = self.branches.currentText()
        if not branch:
            return self.notice("请先获取官方系列。")
        self.run("读取官方文件列表", lambda: exchange.windows_files(branch),
                 lambda names: fill(self.files, [("ARM64" if "arm64" in n else "x64", n) for n in names]))

    def stop_download(self):
        self.cancel_event.set()
        self.status.setText("正在取消下载…")

    def download(self):
        idx = self.files.currentRow()
        if idx < 0:
            return self.notice("请选中一个官方版本。")
        name, branch = self.files.item(idx, 1).text(), self.branches.currentText()
        folder = QFileDialog.getExistingDirectory(self, "保存官方 ZIP")
        if folder:
            self.cancel_event = threading.Event()
            self.cancel.show()
            self.run("下载和校验", lambda: exchange.download(branch, name, folder, self.worker.progress.emit, self.cancel_event))
