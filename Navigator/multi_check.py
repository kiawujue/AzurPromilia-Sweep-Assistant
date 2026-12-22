"""Click anywhere in a checkbox cell, or paint one state across a list."""

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtWidgets import QAbstractItemView


class CheckDrag(QObject):
    def __init__(self, owner, commit=None):
        super().__init__(owner)
        self.view = owner if isinstance(owner, QAbstractItemView) else None
        self.area = self.view.viewport() if self.view else owner
        self.commit = commit
        self.cells = {}
        self.last = None
        self.changes = {}
        self.scroll = QTimer(self)
        self.scroll.setInterval(100)
        self.scroll.timeout.connect(self.scroll_step)
        self.area.installEventFilter(self)

    def add(self, box, cell=None, key=None):
        for widget in (box, cell):
            if widget is not None:
                self.cells[widget] = box, key
                widget.setCursor(Qt.PointingHandCursor)
                widget.installEventFilter(self)

    def clear(self):
        self.scroll.stop()
        self.last = None
        self.changes.clear()
        for widget in self.cells:
            widget.removeEventFilter(self)
        self.cells.clear()

    def paint_at(self, point):
        item = self.cells.get(self.area.childAt(point))
        if not item:
            return
        box, key = item
        if box.isEnabled() and box.checkState() != self.state:
            self.changes[box] = key
            box.setCheckState(self.state)

    def move_to(self, point):
        # Sparse mouse events during a fast swipe must still hit intermediate cells.
        delta = point - self.last
        steps = 1 + max(abs(delta.x()), abs(delta.y())) // 5
        for i in range(1, steps + 1):
            self.paint_at(self.last + delta * (i / steps))
        self.last = point
        if (
            self.view
            and 0 <= point.x() < self.area.width()
            and not self.area.rect().contains(point)
        ):
            if not self.scroll.isActive():
                self.scroll.start()
        else:
            self.scroll.stop()

    def scroll_step(self):
        down = self.last.y() >= self.area.height()
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.value() + (1 if down else -1) * bar.singleStep())
        self.paint_at(QPoint(self.last.x(), self.area.height() - 1 if down else 0))

    def finish(self):
        self.scroll.stop()
        self.last = None
        keys = list(self.changes.values())
        self.changes.clear()
        if keys and self.commit:
            self.commit(keys, self.state == Qt.Checked)

    def eventFilter(self, obj, event):
        # Qt may still deliver child events while the Python owner is being collected.
        if not getattr(self, "cells", None):
            return False
        kind = event.type()
        if (
            kind in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick)
            and event.button() == Qt.LeftButton
        ):
            point = self.area.mapFromGlobal(event.globalPosition().toPoint())
            item = self.cells.get(self.area.childAt(point))
            if not item or not item[0].isEnabled():
                return False
            box, _ = item
            box.setFocus(Qt.MouseFocusReason)
            self.state = Qt.Unchecked if box.checkState() == Qt.Checked else Qt.Checked
            self.last = point
            self.paint_at(point)
            return True
        if self.last is None:
            return False
        if kind == QEvent.MouseMove and event.buttons() & Qt.LeftButton:
            self.move_to(self.area.mapFromGlobal(event.globalPosition().toPoint()))
            return True
        if kind == QEvent.MouseButtonRelease and event.button() == Qt.LeftButton:
            self.move_to(self.area.mapFromGlobal(event.globalPosition().toPoint()))
            self.finish()
            return True
        if kind in (QEvent.WindowDeactivate, QEvent.UngrabMouse) or (
            kind == QEvent.Hide and obj is self.area
        ):
            self.finish()
        return False
