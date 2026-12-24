"""List widgets for the schedule editor. All portraits come from the local atlas."""

from functools import lru_cache

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QFrame,
    QListView,
    QListWidget,
    QStyle,
    QStyledItemDelegate,
)

import route_book as book
from icons import portrait
from theme import icon, sync_scroll_widgets


@lru_cache(maxsize=384)
def avatar(pet, mode):
    """Use the evolution portraits together for a family, and one otherwise."""
    forms = book.FORMS.get(pet, {}).get("chain", [pet]) if mode == book.FAMILY else [pet]
    image = QPixmap(160, 116)
    image.setDevicePixelRatio(2)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    for i, form in enumerate(forms):
        if len(forms) == 1:
            rect = QRectF(11, 0, 58, 58)
        elif len(forms) >= 4:
            rect = QRectF(7 + 33 * (i % 2), 25 * (i // 2), 33, 33)
        else:
            size = 48 if len(forms) == 2 else 38
            x = (80 - size) * i / (len(forms) - 1)
            y = (58 - size) / 2 + (6 if i % 2 else -6)
            rect = QRectF(x, y, size, size)
        painter.drawImage(rect, portrait(form))
    painter.end()
    return image


def box(painter, rect, fill, edge=None, radius=10):
    painter.setPen(QPen(QColor(edge), 1.5) if edge else Qt.NoPen)
    painter.setBrush(QColor(fill))
    painter.drawRoundedRect(QRectF(rect), radius, radius)


def text(painter, area, value, size, color, bold=False, align=Qt.AlignLeft):
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(size)
    font.setBold(bold)
    painter.setFont(font)
    painter.setPen(QColor(color))
    value = painter.fontMetrics().elidedText(value, Qt.ElideRight, area.width())
    painter.drawText(area, align | Qt.AlignVCenter, value)


class Tile(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return self.parent().gridSize()

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        active = option.state & QStyle.State_Selected
        hover = option.state & QStyle.State_MouseOver
        rect = option.rect.adjusted(4, 4, -4, -4)
        box(
            painter,
            rect,
            "#dfedff" if active else "#edf5ff" if hover else "#f6f9fe",
            "#2462ce" if active else "#9dbde8" if hover else "#deeaf7",
        )
        pet, mode = index.data(Qt.UserRole)
        painter.drawPixmap(rect.center().x() - 40, rect.top() + 5, avatar(pet, mode))
        if active:
            x, y = rect.right() - 20, rect.top() + 3
            box(painter, QRect(x, y, 18, 18), "#2462ce", radius=9)
            icon("check", "#ffffff", 14).paint(painter, x + 2, y + 2, 14, 14)
        text(
            painter,
            rect.adjusted(4, 64, -4, -5),
            index.data(),
            13,
            "#174fa9" if active else "#183453",
            bool(active),
            Qt.AlignCenter,
        )
        painter.restore()


class TargetGrid(QListWidget):
    def __init__(self):
        super().__init__()
        self.setViewMode(QListView.IconMode)
        self.setMovement(QListView.Static)
        self.setResizeMode(QListView.Adjust)
        self.setUniformItemSizes(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setMouseTracking(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setItemDelegate(Tile(self))
        self.setGridSize(QSize(112, 100))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Size tiles independently of scrollbar visibility. Otherwise a change
        # in the last row can keep toggling the bar and triggering another resize.
        available = self.maximumViewportSize().width() - self.verticalScrollBar().sizeHint().width()
        # Qt wraps the last icon when its right edge exactly hits the viewport.
        width = available - 1
        if width > 0:
            size = QSize(width // max(1, width // 112), 100)
            if self.gridSize() != size:
                self.setGridSize(size)
                if self.currentItem():
                    self.scrollToItem(self.currentItem())

    def currentData(self):
        item = self.currentItem()
        return item.data(Qt.UserRole)[0] if item else None


class SavedTask(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return QSize(180, 72)

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        active = option.state & QStyle.State_Selected
        hover = option.state & QStyle.State_MouseOver
        r = option.rect.adjusted(1, 3, -2, -3)
        if active or hover:
            box(painter, r, "#dfedff" if active else "#eff6fe", "#bcd6fc" if active else None)
        repeat, count, first = index.data(Qt.UserRole)
        x, y = r.x() + 10, r.y() + 12
        box(painter, QRect(x, y, 42, 42), "#ffffff" if active else "#edf4ff", radius=12)
        if first:
            painter.drawImage(QRectF(x + 1, y + 1, 40, 40), portrait(first))
        else:
            icon("list").paint(painter, x + 12, y + 12, 18, 18)
        text(
            painter,
            r.adjusted(63, 10, -8, -33),
            index.data(),
            14,
            "#174fa9" if active else "#183453",
            True,
        )
        icon("repeat" if repeat else "clock", "#58728e", 14).paint(painter, x + 53, y + 25, 14, 14)
        mode = "循环" if repeat else "一次"
        text(painter, r.adjusted(82, 33, -5, -9), f"{mode}  ·  {count} 项", 12, "#58728e")
        painter.restore()


class Queue(QListWidget):
    """Retain editable row controls when dragging a step in the schedule."""

    moved = Signal(int, int)

    def __init__(self):
        super().__init__()
        self.setObjectName("queue")
        sync_scroll_widgets(self)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        self.setMouseTracking(True)
        self.marker = QFrame(self.viewport())
        self.marker.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.marker.setStyleSheet("background:#2462ce;border-radius:1px")
        self.marker.hide()
        self.origin = None

    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Refit embedded rows when the shared overview takes back its half of the page.
        self.updateEditorGeometries()

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        pos = event.position().toPoint()
        self.origin = pos if event.button() == Qt.LeftButton and self.itemAt(pos) else None

    def mouseMoveEvent(self, event):
        if self.origin is None or not event.buttons() & Qt.LeftButton:
            return super().mouseMoveEvent(event)
        pos = event.position().toPoint()
        distance = (pos - self.origin).manhattanLength()
        if self.marker.isHidden() and distance < QApplication.startDragDistance():
            return
        bar = self.verticalScrollBar()
        if pos.y() < 12:
            bar.setValue(bar.value() - 16)
        if pos.y() > self.viewport().height() - 12:
            bar.setValue(bar.value() + 16)
        index = self.indexAt(pos).row()
        if index < 0:
            index = 0 if pos.y() < 0 else self.count() - 1
        bounds = self.visualItemRect(self.item(index))
        below = pos.y() > bounds.center().y()
        self.target = index + int(below)
        y = bounds.bottom() if below else bounds.top()
        self.marker.setGeometry(0, max(0, y - 1), self.viewport().width(), 3)
        self.marker.raise_()
        self.marker.show()

    def mouseReleaseEvent(self, event):
        drag = not self.marker.isHidden()
        self.marker.hide()
        self.origin = None
        src = self.currentRow()
        super().mouseReleaseEvent(event)
        if drag and event.button() == Qt.LeftButton:
            self.moved.emit(src, self.target - int(self.target > src))
