"""Keep the main window's client area at the design aspect ratio on Windows."""

from ctypes import wintypes

import win32gui
from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QTransform
from PySide6.QtWidgets import QFrame, QGraphicsScene, QGraphicsView

WIDTH, HEIGHT = 1420, 850
WM_SIZING = 0x0214


def constrain(rect, edge, frame, minimum):
    """Resize a WM_SIZING rectangle in physical pixels, keeping the opposite corner."""
    fw, fh = frame
    width = rect.right - rect.left - fw
    height = rect.bottom - rect.top - fh
    # WMSZ_LEFT/RIGHT, TOP, TOPLEFT/TOPRIGHT, BOTTOM, BOTTOMLEFT/BOTTOMRIGHT.
    if edge in (1, 2):
        scale = width / WIDTH
    elif edge in (3, 6):
        scale = height / HEIGHT
    else:
        scale = (width * WIDTH + height * HEIGHT) / (WIDTH**2 + HEIGHT**2)
    scale = max(scale, minimum)
    w, h = round(WIDTH * scale) + fw, round(HEIGHT * scale) + fh
    if edge in (1, 4, 7):
        rect.left = rect.right - w
    else:
        rect.right = rect.left + w
    if edge in (3, 4, 5):
        rect.top = rect.bottom - h
    else:
        rect.bottom = rect.top + h


class ScaledWindow(QGraphicsView):
    def __init__(self, content):
        super().__init__()
        self.content = content
        self.setWindowTitle(content.windowTitle())
        self.setWindowIcon(content.windowIcon())
        self.setWindowFlag(Qt.WindowMaximizeButtonHint, False)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setTransformationAnchor(QGraphicsView.NoAnchor)
        self.setBackgroundBrush(QColor("#e8f1fc"))
        self.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing
                            | QPainter.SmoothPixmapTransform)
        self.setScene(QGraphicsScene(self))
        self.setSceneRect(QRectF(0, 0, WIDTH, HEIGHT))
        content.setFixedSize(WIDTH, HEIGHT)
        self.proxy = self.scene().addWidget(content)
        self.proxy.setFocus()
        area = self.screen().availableGeometry()
        scale = min(1.0, (area.width() - 32) / WIDTH, (area.height() - 64) / HEIGHT)
        self.min_scale = min(0.55, scale)
        self.setMinimumSize(round(WIDTH * self.min_scale), round(HEIGHT * self.min_scale))
        self.resize(round(WIDTH * scale), round(HEIGHT * scale))
        self.correct = QTimer(self, singleShot=True)
        self.correct.timeout.connect(self.restore_ratio)

    def nativeEvent(self, event_type, message):
        msg = wintypes.MSG.from_address(int(message))
        if msg.message == WM_SIZING:
            x, y, r, b = win32gui.GetWindowRect(msg.hWnd)
            _, _, w, h = win32gui.GetClientRect(msg.hWnd)
            constrain(wintypes.RECT.from_address(msg.lParam), msg.wParam,
                      (r - x - w, b - y - h), self.min_scale * self.devicePixelRatioF())
            return True, 1
        return super().nativeEvent(event_type, message)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        size = self.viewport().size()
        scale = min(size.width() / WIDTH, size.height() / HEIGHT)
        self.setTransform(QTransform.fromScale(scale, scale))
        # Shell snapping, DPI changes and direct resize() calls bypass WM_SIZING.
        if abs(size.width() * HEIGHT - size.height() * WIDTH) > WIDTH + HEIGHT:
            self.correct.start(0)

    def restore_ratio(self):
        if self.isMinimized():
            return
        if self.isMaximized():
            self.showNormal()
        scale = min(self.width() / WIDTH, self.height() / HEIGHT)
        self.resize(round(WIDTH * scale), round(HEIGHT * scale))

    def closeEvent(self, event):
        # Let the existing page prompts and active-task guards veto closing.
        if not self.content.close():
            event.ignore()
            return
        super().closeEvent(event)
