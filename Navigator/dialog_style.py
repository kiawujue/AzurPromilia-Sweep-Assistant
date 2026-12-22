"""Keep standard Qt prompts readable regardless of the desktop colour scheme."""

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QDialog, QMessageBox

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


def dialog_parent(widget):
    """Own dialogs on the real window, outside the scaled graphics scene.

    On Windows an embedded modal dialog can clip the entire view to its
    own backing store, even after the dialog closes.
    """
    if widget is not None:
        proxy = widget.window().graphicsProxyWidget()
        if proxy and proxy.scene():
            views = proxy.scene().views()
            if views:
                return views[0].window()
    return widget


class _PromptStyle(QObject):
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Polish and isinstance(obj, QDialog) and not obj.styleSheet():
            if isinstance(obj, QMessageBox):
                obj.setOption(QMessageBox.Option.DontUseNativeDialog)
            obj.setStyleSheet(STYLE)
        return False


def install_dialog_style(app):
    if app.findChild(_PromptStyle) is None:
        app.installEventFilter(_PromptStyle(app))
