"""离屏复测设置预览和两张表格，QT_SCALE_FACTOR 可选 1、1.25、1.5、2。"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["QT_QPA_PLATFORM"] = "offscreen"

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QApplication, QTableWidgetItem, QWidget
from PySide6.QtTest import QTest
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QStyle, QStyleOptionViewItem
from app import config
from app.ui.main_window import MainWindow
from app.ui.message_box import QMessageBox


class DisplayChecks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        td = tempfile.TemporaryDirectory()
        cls.addClassCleanup(td.cleanup)
        base = Path(td.name)
        (base / "portable.flag").touch()
        for ctx in (patch.dict(os.environ, {"APPDATA": str(base)}),
                    patch.object(config, "app_base_dir", return_value=base)):
            ctx.start()
            cls.addClassCleanup(ctx.stop)
        cls.app = QApplication.instance() or QApplication([])
        for name in ("msyh.ttc", "msyhbd.ttc", "msyhl.ttc"):
            QFontDatabase.addApplicationFont("C:/Windows/Fonts/" + name)
        cls.app.setFont(QFont("Microsoft YaHei UI", 10))
        cls.w = MainWindow()
        cls.w.resize(1380, 900)
        cls.w.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls.w.close()
        cls.app.processEvents()

    def page(self, index):
        self.w.nav.setCurrentRow(index)
        self.app.processEvents()
        return self.w.pages[index]

    def test_preview_reset(self):
        settings = self.page(6)
        preview = settings.theme_preview
        settings.show_detail("theme")
        settings.scroll.ensureWidgetVisible(preview)
        self.app.processEvents()
        canvas = preview._canvas
        initial = canvas.styleSheet()
        settings.card_radius.setValue(21)
        settings.chip_radius.setValue(14)
        self.assertNotEqual(initial, preview._canvas.styleSheet())
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes), \
             patch.object(QMessageBox, "information"):
            settings.reset()
            self.assertFalse([w for w in self.app.topLevelWidgets() if w.objectName() == "pvCanvas"],
                             "预览在恢复默认设置时脱离了设置页")
            self.app.processEvents()
            self.assertIs(canvas, preview._canvas)
            self.assertIs(canvas.parentWidget(), preview)
            self.assertEqual(canvas.styleSheet(), initial)
            self.assertTrue(canvas.isVisible())
            settings.view_stack.setCurrentIndex(0)
            settings.reset()
            self.app.processEvents()
            self.assertFalse(canvas.isVisible())
            self.assertEqual(len(preview.findChildren(QWidget, "pvCanvas")), 1)
            self.assertFalse(any(w.objectName() == "pvCanvas" for w in self.app.topLevelWidgets()))
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            self.assertIs(canvas.parentWidget(), preview)

    def test_outer_corners_and_zero_settings(self):
        from app.ui.theme import current_card_radius
        from app.ui.widgets import version_chip_radius
        settings = self.page(6)
        settings.show_detail("theme")
        initial = current_card_radius()
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes), \
             patch.object(QMessageBox, "information"):
            try:
                for radius in [24, 0]:
                    for slider in (settings.card_radius, settings.input_radius, settings.chip_radius,
                                   settings.edge_highlight, settings.border_opacity):
                        slider.setValue(radius)
                    settings.card_opacity.setValue(80)
                    settings.liquid_check.setChecked(bool(radius))
                    self.assertEqual(current_card_radius(), initial)
                    settings.save()
                    settings.load()
                    self.app.processEvents()
                    self.assertEqual(current_card_radius(), radius)
                    self.assertEqual(version_chip_radius(), radius)
                    self.assertEqual(settings.card_radius.value(), radius)
                    self.assertEqual(settings.input_radius.value(), min(20, radius))
                    self.assertEqual(settings.chip_radius.value(), radius)
                    self.assertEqual(settings.edge_highlight.value(), radius)
                    self.assertEqual(settings.border_opacity.value(), radius)
                    self.assertEqual(settings.card_opacity.value(), 80)
                    self.assertEqual(settings.liquid_check.isChecked(), bool(radius))
                    if radius:
                        for preview in [settings.theme_preview, settings.card_preview]:
                            self.assertEqual(preview.grab().toImage().pixelColor(0,0).alpha(), 0)
                    table = self.page(2).table
                    table.setRowCount(30)
                    table.selectRow(0)
                    for scroll in [0, 5]:
                        table.verticalScrollBar().setValue(scroll)
                        self.app.processEvents()
                        mask = table.viewport().mask()
                        self.assertTrue(mask.isEmpty() or mask.contains(QPoint(0, 0)))
                        self.assertTrue(mask.isEmpty() or mask.contains(QPoint(table.viewport().width()-1, 0)))
                    initial = radius
                    self.page(6)
            finally:
                settings.reset()
                self.app.processEvents()

    def test_dialog_surfaces_and_brand(self):
        from app.ui.workbench import Workbench
        from app.ui.personalize_dialog import IconDialog, GeneralDialog, WallpaperDialog
        from app.ui.pages.overview import AddonPickerDialog, HomeSlotDialog
        from app.ui.widgets import TextDialog
        from app.ui.prefs_dialog import PreferencesDialog, SnapshotPreviewDialog
        from app.ui.runtime_log import RuntimeLogDialog
        from app.models import BlenderVersion
        from PySide6.QtWidgets import QPushButton
        from PySide6.QtGui import QPixmap
        w = self.w
        v = BlenderVersion("5.3.1", "example.exe")
        prefs = PreferencesDialog(w.ctx, v, w)
        with patch("app.ui.prefs_dialog.prefs_backup.load_snapshot_changes", return_value=("ok", [], {})):
            sub = SnapshotPreviewDialog(w.ctx, v, {}, prefs)
        dialogs = (sub, prefs, Workbench(w.ctx, w), IconDialog(w), GeneralDialog(w),
                   WallpaperDialog(w), HomeSlotDialog(0, {}, w), AddonPickerDialog([], w),
                   RuntimeLogDialog(w), TextDialog("详情", [], parent=w))
        expected = w.windowIcon().pixmap(32,32).toImage()
        self.assertFalse(expected.isNull())
        self.assertEqual(self.app.windowIcon().pixmap(32,32).toImage(), expected)
        for label in (w.titlebar.logo, w.sidebar_logo):
            self.assertFalse(label.pixmap().isNull())
        for dialog in dialogs:
            dialog.show()
            self.app.processEvents()
            self.assertTrue(dialog.windowFlags() & Qt.FramelessWindowHint)
            self.assertFalse(dialog.testAttribute(Qt.WA_TranslucentBackground))
            self.assertTrue(dialog.isSizeGripEnabled())
            self.assertEqual(dialog.layout().indexOf(dialog._dialog_titlebar), 0)
            self.assertEqual(dialog.windowIcon().pixmap(32,32).toImage(), expected)
            self.assertFalse(dialog._brand.pixmap().isNull())
            self.assertEqual(dialog.grab().toImage().pixelColor(3,3).alpha(), 255)
            dialog.findChild(QPushButton, "dialogClose").click()
            self.assertFalse(dialog.isVisible())
        white = QPixmap(80, 60)
        white.fill(Qt.white)
        with patch.object(w.wallpaper, "is_active", return_value=True), \
             patch.object(w.wallpaper, "current_pixmap", return_value=white):
            prefs.show()
            self.app.processEvents()
            self.assertLess(prefs.grab().toImage().pixelColor(3,3).lightness(), 95)
            prefs.reject()
        box = QMessageBox(w)
        self.assertEqual(box.windowIcon().pixmap(32,32).toImage(), expected)
        self.assertFalse(box._brand.pixmap().isNull())
        box.reject()

    def test_icon_preview_cancel_and_reset(self):
        from app.ui.personalize_dialog import IconDialog
        from PySide6.QtGui import QPixmap
        chooser = IconDialog(self.w)
        expected = self.w.windowIcon().pixmap(32,32).toImage()
        path = str(self.w.store.path.parent/"preview.png")
        pix = QPixmap(64,64)
        pix.fill(Qt.red)
        self.assertTrue(pix.save(path))
        with patch("app.ui.personalize_dialog.QFileDialog.getOpenFileName", return_value=(path, "")):
            chooser._pick()
            self.assertNotEqual(self.w.windowIcon().pixmap(32,32).toImage(), expected)
            self.assertEqual(chooser._brand.pixmap().toImage().pixelColor(4,4), QColor(Qt.red))
            chooser.reject()
            self.assertEqual(self.w.windowIcon().pixmap(32,32).toImage(), expected)
            chooser._pick()
            chooser._reset()
            chooser.accept()
            self.assertEqual(self.w.windowIcon().pixmap(32,32).toImage(), expected)
            self.assertEqual(self.w.store.settings["app_icon_path"], "")

    def check_table(self, table, name):
        table.setRowCount(40)
        for i in range(40):
            table.setItem(i, 0, QTableWidgetItem(str(i+1)))
            table.setItem(i, 1, QTableWidgetItem("示例 " + str(i+1)))
        self.app.processEvents()
        self.assertTrue(table.isVisible())
        self.assertTrue(table.showGrid())
        self.assertGreater(table.verticalScrollBar().maximum(), 6)
        for offset in (0, 7):
            table.verticalScrollBar().setValue(offset)
            self.app.processEvents()
            pix = table.grab()
            dpr = pix.devicePixelRatio()
            image = pix.toImage()
            # 避开文字及竖线，比较前四条横线，允许缩放引发的单像素取整差异。
            x = table.columnViewportPosition(1) + table.columnWidth(1) - 12
            self.assertTrue(0 < x < table.viewport().width())
            origin = table.viewport().mapTo(table, QPoint(0, 0))
            px = round((origin.x() + x) * dpr)
            first = table.rowAt(2)
            self.assertEqual(first, offset)
            colors = []
            for row in range(first, first + 4):
                py = round((origin.y() + table.rowViewportPosition(row) + table.rowHeight(row)) * dpr)
                self.assertLess(py + 1, image.height())
                colors.append(max((image.pixelColor(px, j) for j in range(py-3, py+2)),
                                  key=lambda c: c.red()))
            print(name, "DPI", dpr, "offset", offset, [c.name() for c in colors])
            folder = os.getenv("BM_DISPLAY_CAPTURE")
            if folder:
                pix.save(str(Path(folder) / f"{name}-{offset}.png"))
            for channel in ("red", "green", "blue"):
                values = [getattr(c, channel)() for c in colors]
                self.assertLessEqual(max(values)-min(values), 4, (name, offset, values))

    def test_plugin_checks_select_rows(self):
        for table in (self.page(2).table, self.page(4).matrix):
            table.setRowCount(3)
            table.scrollToTop()
            for row in range(3):
                item = QTableWidgetItem()
                item.setCheckState(Qt.Unchecked)
                table.setItem(row, 0, item)
            self.app.processEvents()
            for row, selected in [(1, [1]), (2, [1, 2]), (1, [2]), (2, [])]:
                index = table.model().index(row, 0)
                opt = QStyleOptionViewItem()
                opt.initFrom(table)
                opt.widget = table
                opt.rect = table.visualRect(index)
                table.itemDelegate().initStyleOption(opt, index)
                box = table.style().subElementRect(QStyle.SE_ItemViewItemCheckIndicator, opt, table)
                QTest.mouseClick(table.viewport(), Qt.LeftButton, Qt.NoModifier, box.center())
                self.app.processEvents()
                self.assertEqual(table.currentRow(), row)
                self.assertEqual(sorted(i.row() for i in table.selectionModel().selectedRows()), selected)
                self.assertEqual([i for i in range(3) if table.item(i, 0).checkState()==Qt.Checked], selected)
            table.check_all(True)
            self.assertEqual(len(table.selectionModel().selectedRows()), 3)
            table.check_all(False)
            self.assertFalse(table.selectedIndexes())

    def test_selected_status_colors(self):
        table = self.page(4).matrix
        table.setRowCount(2)
        table.setColumnCount(8)
        table.scrollToTop()
        table.horizontalScrollBar().setValue(0)
        for col in range(8):
            table.setColumnWidth(col, 84)
        for col, color in enumerate(["#ff6b6b", "#3ecf8e", "#f2c14e", "#8a97a8"], 4):
            item = QTableWidgetItem("5.3")
            item.setForeground(QColor(color))
            item.setTextAlignment(Qt.AlignCenter)
            table.setItem(0, col, item)
        for selected in [1, 0]:
            table.selectRow(selected)
            self.app.processEvents()
            for col in range(4, 8):
                pix = table.viewport().grab(table.visualItemRect(table.item(0, col))).toImage()
                colors = [pix.pixelColor(x, y) for y in range(pix.height()) for x in range(pix.width())]
                target = table.item(0, col).foreground().color()
                def diff(c):
                    return max(abs(a-b) for a,b in zip(c.getRgb()[:3], target.getRgb()[:3]))
                self.assertLess(min(map(diff, colors)), 28, (selected, col, target.name()))

    def test_version_grid(self):
        self.check_table(self.page(1).table, "versions")

    def test_matrix_grid(self):
        self.check_table(self.page(4).matrix, "matrix")


if __name__ == "__main__":
    unittest.main(verbosity=2)
