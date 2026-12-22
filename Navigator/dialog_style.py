"""Keep standard Qt prompts readable regardless of the desktop colour scheme."""

from PySide6.QtCore import QEvent, QObject, QSizeF, Qt, QTimer
from PySide6.QtWidgets import QDialog, QGraphicsItem, QMessageBox

# Applied to the prompt itself so a page's QWidget/QLabel rules cannot mix a
# dark foreground with a system dark background. Custom dialogs keep their theme.
STYLE = """
QDialog, QDialogButtonBox {
    background: #f7faff; color: #183453;
}
QLabel, QCheckBox {
    background: transparent; color: #183453;
}
QLineEdit, QAbstractSpinBox, QComboBox, QTextEdit, QPlainTextEdit, QAbstractItemView {
    background: white; color: #183453;
    selection-background-color: #225bbe; selection-color: white;
    border: 1px solid #98b4d9; border-radius: 6px; padding: 6px;
}
QLineEdit { placeholder-text-color: #58728e; }
QListView { alternate-background-color: #f1f6fd; outline: none; }
QListView::item { background: white; color: #183453; padding: 7px 9px; border-radius: 5px; }
QListView::item:hover { background: #dfedff; color: #123d77; }
QListView::item:selected, QListView::item:selected:!active {
    background: #2257bf; color: white;
}
QListView::item:disabled { background: #edf2fa; color: #455e79; }
QLineEdit:focus, QAbstractSpinBox:focus, QComboBox:focus, QTextEdit:focus, QPlainTextEdit:focus {
    border-color: #2462ce;
}
QAbstractSpinBox QLineEdit, QComboBox QLineEdit {
    border: none; padding: 0;
}
QPushButton {
    color: #183453; background: #e9f2ff; border: 1px solid #c5d8f1;
    border-radius: 7px; min-width: 60px; padding: 7px 13px;
}
QPushButton:hover { background: #d8e9ff; }
QPushButton:focus { border-color: #2462ce; }
QPushButton:default { color: white; background: #2257bf; border-color: #2257bf; }
QPushButton:default:hover { background: #174ba3; }
QPushButton:pressed { color: white; background: #194795; }
QPushButton:disabled, QLineEdit:disabled, QAbstractSpinBox:disabled, QComboBox:disabled {
    color: #47627f; background: #e8eff8; border-color: #cddff1;
}
"""


def _place_dialog(dialog):
    """Qt initially places embedded dialogs using desktop coordinates."""
    proxy = dialog.graphicsProxyWidget()
    if not proxy or not proxy.isVisible() or not proxy.scene():
        return
    size = dialog.property("preferredDialogSize")
    if size:
        proxy.resize(QSizeF(size))
    area = proxy.scene().views()[0].sceneRect().adjusted(10, 10, -10, -10)
    bounds = proxy.boundingRect()
    if bounds.isEmpty():
        return
    proxy.setScale(min(1, area.width() / bounds.width(), area.height() / bounds.height()))
    parent = proxy.parentItem()
    center = parent.mapFromScene(area.center()) if parent else area.center()
    proxy.setPos(center - bounds.center() * proxy.scale())
    if dialog.isModal():
        proxy.setPanelModality(QGraphicsItem.SceneModal)


class _PromptStyle(QObject):
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Polish and isinstance(obj, QDialog):
            if obj.graphicsProxyWidget() and obj.testAttribute(Qt.WA_Resized):
                obj.setProperty("preferredDialogSize", obj.size())
            if not obj.styleSheet():
                if isinstance(obj, QMessageBox):
                    obj.setOption(QMessageBox.Option.DontUseNativeDialog)
                obj.setStyleSheet(STYLE)
        elif event.type() == QEvent.Show and isinstance(obj, QDialog) and obj.graphicsProxyWidget():
            QTimer.singleShot(0, obj, lambda: _place_dialog(obj))
        return False


def install_dialog_style(app):
    if app.findChild(_PromptStyle) is None:
        app.installEventFilter(_PromptStyle(app))
