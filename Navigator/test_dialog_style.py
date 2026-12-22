"""Exercise the standard static Qt dialogs with no desktop or game access."""

from unittest import SkipTest, TestCase
from unittest.mock import patch

from PySide6.QtCore import QEvent, QTimer
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDoubleSpinBox,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QWidget,
)

from dialog_style import _PromptStyle, install_dialog_style
from game_connection import pick

Role = QPalette.ColorRole


def luminance(color):
    def linear(value):
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    r, g, b, _ = color.getRgbF()
    return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)


def contrast(a, b):
    dark, light = sorted((luminance(a), luminance(b)))
    return (light + 0.05) / (dark + 0.05)


class DialogStyleTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(["prompts", "-platform", "offscreen"])
        if cls.app.platformName() != "offscreen":
            raise SkipTest("Run with QT_QPA_PLATFORM=offscreen")
        cls.addClassCleanup(cls.app.setPalette, cls.app.palette())
        palette = cls.app.palette()
        for role in (Role.Window, Role.Base, Role.Button, Role.Highlight):
            palette.setColor(role, QColor("#0d1117"))
        for role in (Role.WindowText, Role.Text, Role.ButtonText, Role.HighlightedText):
            palette.setColor(role, QColor("#fafafa"))
        cls.app.setPalette(palette)
        existing = cls.app.findChild(_PromptStyle)
        install_dialog_style(cls.app)
        install_dialog_style(cls.app)
        if existing is None:
            cls.addClassCleanup(cls.uninstall)

    @classmethod
    def uninstall(cls):
        handler = cls.app.findChild(_PromptStyle)
        cls.app.removeEventFilter(handler)
        handler.deleteLater()
        cls.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def setUp(self):
        self.page = QWidget()
        self.page.setStyleSheet(
            "QWidget {color:#163541} QLabel {color:#234451} "
            "QLineEdit, QAbstractSpinBox, QPushButton {background:#111111; color:#111111}"
        )
        self.addCleanup(self.page.deleteLater)

    def inspect(self, launch, check):
        # Do not let an assertion escape a Qt callback and leave exec() waiting.
        results = []

        def examine():
            dialog = self.app.activeModalWidget()
            try:
                self.assertIsInstance(dialog, QDialog)
                background = dialog.grab().toImage().pixelColor(4, 4)
                self.assertGreater(luminance(background), 0.85)
                labels = [c for c in dialog.findChildren(QLabel) if c.text()]
                self.assertTrue(labels)
                for label in labels:
                    fg = label.palette().color(Role.WindowText)
                    self.assertGreaterEqual(contrast(fg, background), 4.5)
                buttons = dialog.findChildren(QPushButton)
                self.assertTrue(buttons)
                for button in buttons:
                    self.check_button(button)
                check(dialog)
                results.append(None)
            except (
                AssertionError,
                AttributeError,
                RuntimeError,
                TypeError,
                ValueError,
            ) as exc:
                results.append(exc)
            finally:
                if dialog:
                    dialog.reject()

        QTimer.singleShot(0, examine)
        launch()
        self.assertEqual(len(results), 1)
        if results[0]:
            raise results[0]

    def check_button(self, button):
        # :default colours are applied during painting, not in button.palette().
        image = button.grab().toImage()
        bg = image.pixelColor(image.width() // 2, 4)
        best = max(
            contrast(bg, image.pixelColor(x, y))
            for x in range(7, image.width() - 7)
            for y in range(7, image.height() - 7)
        )
        self.assertGreaterEqual(best, 4.5, button.text())

    def test_parentless_startup_and_editor_prompts(self):
        def check(dialog):
            self.assertTrue(dialog.testOption(QMessageBox.Option.DontUseNativeDialog))

        for kind, parent in (
            ("information", None),
            ("critical", None),
            ("warning", self.page),
            ("question", self.page),
        ):
            with self.subTest(kind=kind):
                self.inspect(
                    lambda kind=kind, parent=parent: getattr(QMessageBox, kind)(
                        parent, "蓝色星原·扫荡助手", "请确认是否保存当前方案"
                    ),
                    check,
                )

    def test_save_confirmation_preserves_cancel_as_default(self):
        buttons = QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel

        def check(dialog):
            self.assertEqual(dialog.standardButtons(), buttons)
            self.assertIs(dialog.defaultButton(), dialog.button(QMessageBox.Cancel))

        self.inspect(
            lambda: QMessageBox.question(
                self.page, "未保存方案", "是否保存修改？", buttons, QMessageBox.Cancel
            ),
            check,
        )

    def test_process_picker_in_dark_system_theme(self):
        def check(dialog):
            items = dialog.findChild(QListWidget)
            self.assertTrue(items)
            items.setCurrentRow(0)
            image = items.viewport().grab().toImage()
            scale = image.devicePixelRatio()
            for row in (0, 1):
                rect = items.visualItemRect(items.item(row))
                bg = image.pixelColor(
                    int((rect.right() - 10) * scale), int(rect.center().y() * scale)
                )
                if row:
                    self.assertGreater(luminance(bg), 0.85)
                else:
                    self.assertLess(luminance(bg), 0.25)
                best = max(
                    contrast(bg, image.pixelColor(x, y))
                    for x in range(int(12 * scale), int(200 * scale))
                    for y in range(int((rect.top() + 4) * scale), int((rect.bottom() - 4) * scale))
                )
                self.assertGreaterEqual(best, 4.5)

        rows = {42: (1, "AzurPromilia"), 73: (2, "其他窗口")}
        with patch("game_connection.windows", return_value=rows):
            self.inspect(lambda: pick(self.page), check)

    def test_text_and_height_input(self):
        def check(dialog):
            edit = dialog.findChild(QLineEdit)
            self.assertTrue(edit.text())
            p = edit.palette()
            self.assertGreater(luminance(p.color(Role.Base)), 0.85)
            self.assertGreaterEqual(contrast(p.color(Role.Text), p.color(Role.Base)), 4.5)
            self.assertGreaterEqual(
                contrast(p.color(Role.HighlightedText), p.color(Role.Highlight)), 4.5
            )
            if spin := dialog.findChild(QDoubleSpinBox):
                self.assertEqual(spin.value(), 123.45)
            else:
                self.assertEqual(edit.text(), "默认方案")

        self.inspect(
            lambda: QInputDialog.getText(self.page, "重命名", "方案名", text="默认方案"),
            check,
        )
        self.inspect(
            lambda: QInputDialog.getDouble(self.page, "设置高度", "高度", 123.45, -1000, 1000, 2),
            check,
        )

    def test_unrelated_widget_and_custom_dialog_themes_unchanged(self):
        self.assertEqual(len(self.app.findChildren(_PromptStyle)), 1)
        self.assertEqual(self.app.palette().color(Role.Window).name(), "#0d1117")
        for dialog in (QDialog(self.page), QMessageBox(self.page)):
            custom = "QDialog {background:#102c35} QLabel {color:#f4f8f7}"
            dialog.setStyleSheet(custom)
            dialog.ensurePolished()
            self.assertEqual(dialog.styleSheet(), custom)
            self.assertEqual(dialog.palette().color(Role.Window).name(), "#102c35")
