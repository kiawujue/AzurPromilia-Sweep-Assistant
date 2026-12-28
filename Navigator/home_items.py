"""Offline BWiki item art and editable, reorderable home table."""

import json
from functools import lru_cache
from zipfile import ZipFile

from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QValidator,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QSpinBox,
    QStyledItemDelegate,
    QTableWidget,
)

from theme import ASSETS, sync_scroll_widgets

ARCHIVE = ASSETS.parent / "home_items.zip"
archive = ZipFile(ARCHIVE)
INDEX = json.loads(archive.read("items.json"))

COLORS = ("", "#a3abb4", "#68ae86", "#6aa4dc", "#a67de3", "#e9ad47")


@lru_cache(maxsize=512)
def art(name):
    if name.startswith("强效的") and name[3:] in INDEX:
        return art(name[3:])[0], 4
    pix = QPixmap()
    if name in INDEX:
        key, rarity, _ = INDEX[name]
        pix.loadFromData(archive.read(key))
        return pix, rarity
    return pix, 1


def draw_card(painter, rect, name, stars, size, material=False):
    pix, rarity = art(name)
    stars = stars or rarity
    c = QColor(COLORS[stars])
    painter.save()
    painter.setClipRect(rect, Qt.IntersectClip)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    width = min(size, rect.width() - 4, rect.height() - 4)
    x = rect.center().x() - width / 2
    y = rect.center().y() - width / 2
    area = QRectF(x, y, width, width)
    font = QFont(painter.font())
    font.setPixelSize(max(10, min(15, round(width * 0.17))))
    font.setWeight(QFont.DemiBold)
    painter.setFont(font)
    while (
        font.pixelSize() > 9
        and painter.fontMetrics().horizontalAdvance(name) > rect.width() - 6
    ):
        font.setPixelSize(font.pixelSize() - 1)
        painter.setFont(font)
    band = max(14, round(width * 0.21))
    split = width - band
    gradient = QLinearGradient(area.topLeft(), area.bottomRight())
    gradient.setColorAt(0, c.lighter(143))
    gradient.setColorAt(1, QColor("#fafaff"))
    painter.setBrush(gradient)
    painter.setPen(c.lighter(110))
    painter.drawRoundedRect(area, 5, 5)
    painter.setPen(QPen(QColor(255, 255, 255, 145), 1))
    painter.setBrush(Qt.NoBrush)
    painter.drawEllipse(
        QRectF(x + width * 0.1, y + width * 0.03, width * 0.80, width * 0.80)
    )
    if not pix.isNull():
        painter.drawPixmap(
            QRectF(x + (width - split) / 2, y, split, split), pix, QRectF(pix.rect())
        )
    elif material:
        # A neutral missing-image symbol, inside the same frame as all materials.
        painter.setPen(QPen(QColor("#677991"), 1.6))
        painter.save()
        painter.translate(x + width / 2, y + split / 2)
        painter.drawRoundedRect(QRectF(-14, -11, 28, 22), 3, 3)
        painter.drawEllipse(QRectF(4, -7, 5, 5))
        painter.drawLine(-13, 6, -5, -2)
        painter.drawLine(-5, -2, 7, 10)
        painter.restore()
    else:
        painter.setPen(QColor("#465672"))
        painter.drawText(QRectF(x, y, width, split - 2), Qt.AlignCenter, "图片暂无")
    painter.setPen(Qt.NoPen)
    painter.setBrush(QColor("#404751"))
    painter.drawRoundedRect(QRectF(x, y + split, width, band), 4, 4)
    painter.fillRect(QRectF(x, y + split, width, 4), QColor("#404751"))
    painter.fillRect(QRectF(x, y + split - 2, width, 2.5), c)
    painter.setPen(QColor("#536079"))
    painter.setBrush(Qt.white)
    radius = min(3, width * 0.032)
    for i in range(stars):
        painter.save()
        painter.translate(
            area.center().x() + (i - (stars - 1) / 2) * radius * 3.2, y + split - 1
        )
        painter.rotate(45)
        painter.drawRect(QRectF(-radius, -radius, 2 * radius, 2 * radius))
        painter.restore()
    # Outline the text so long names remain readable beyond the coloured square.
    path = QPainterPath()
    path.addText(0, 0, font, name)
    bounds = path.boundingRect()
    path.translate(
        area.center().x() - bounds.center().x(),
        y + split + band / 2 + 0.6 - bounds.center().y(),
    )
    painter.strokePath(
        path, QPen(QColor("#404751"), 2.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    )
    painter.fillPath(path, Qt.white)
    painter.restore()


class MaterialCard(QLabel):
    def __init__(self, name, stars=None):
        super().__init__()
        self.name = name
        self.stars = stars
        self.setFixedSize(118, 86)
        self.setAccessibleName(name)
        self.setToolTip(name if name in INDEX else name + " · 图鉴暂无原图")

    def paintEvent(self, event):
        with QPainter(self) as painter:
            draw_card(painter, self.rect(), self.name, self.stars, 80, True)


GRADE_COLORS = ("#61748c", "#218467", "#2672b9", "#8251b9", "#ae6617")


def draw_dish(painter, opt, name, title, grade):
    painter.save()
    painter.setClipRect(opt.rect)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    side = min(opt.rect.height() - 8, opt.rect.width() * 0.35)
    left = opt.rect.x() + max(1, (opt.rect.width() - side - 134) / 2)
    y = opt.rect.center().y() - side / 2
    area = QRectF(left, y, side, side)
    tone = QColor(GRADE_COLORS[grade - 1] if grade > 0 else "#577694")
    tint = QColor(tone)
    tint.setAlpha(26)
    if name.startswith("强效的"):
        tint = QColor("#e1d5fa")
    painter.setPen(Qt.NoPen)
    painter.setBrush(tint)
    painter.drawRoundedRect(area, 10, 10)
    pix = art(name)[0]
    if pix.isNull():
        painter.setPen(tone)
        font = QFont(opt.font)
        font.setPixelSize(max(7, min(11, int(side / 4))))
        painter.setFont(font)
        painter.drawText(area, Qt.AlignCenter, "图片暂无")
    else:
        painter.drawPixmap(area, pix, QRectF(pix.rect()))
    start = area.right() + 7
    room = opt.rect.right() - start
    font = QFont(opt.font)
    font.setBold(True)
    font.setPixelSize(14)
    painter.setFont(font)
    while (
        font.pixelSize() > 9 and painter.fontMetrics().horizontalAdvance(title) > room
    ):
        font.setPixelSize(font.pixelSize() - 1)
        painter.setFont(font)
    painter.setPen(QColor("#193a60"))
    painter.drawText(
        QRectF(start, opt.rect.center().y() - (10 if grade == -3 else 19), room, 20),
        Qt.AlignVCenter | Qt.AlignLeft,
        title,
    )
    if grade == -3:
        painter.restore()
        return
    font.setPixelSize(11)
    painter.setFont(font)
    painter.setPen(tone)
    text = (
        ("普通", "优质", "卓越", "完美", "臻品")[grade - 1]
        if grade > 0
        else "多品质 · 从高到低"
        if grade == -2
        else "全品质"
        if grade < 0
        else "固定品质"
    )
    painter.drawText(
        QRectF(start, opt.rect.center().y() + 1, room, 18),
        Qt.AlignVCenter | Qt.AlignLeft,
        text,
    )
    painter.restore()


class ItemCard(QStyledItemDelegate):
    def paint(self, painter, opt, index):
        super().paint(painter, opt, index)
        name = index.data(Qt.UserRole)
        dish = index.data(Qt.UserRole + 2)
        if dish:
            draw_dish(painter, opt, name, dish, index.data(Qt.UserRole + 3))
        elif name:
            draw_card(
                painter,
                opt.rect,
                name,
                index.data(Qt.UserRole + 1),
                opt.rect.height() - 4,
            )


class CheckCell(QStyledItemDelegate):
    def paint(self, painter, opt, index):
        from PySide6.QtWidgets import QStyle, QStyleOptionViewItem

        painter.save()
        view = QStyleOptionViewItem(opt)
        self.initStyleOption(view, index)
        view.features &= ~QStyleOptionViewItem.HasCheckIndicator
        style = opt.widget.style()
        style.drawControl(QStyle.CE_ItemViewItem, view, painter, opt.widget)
        view.rect.setSize(
            view.rect.size().boundedTo(QRectF(0, 0, 16, 16).toRect().size())
        )
        view.rect.moveCenter(opt.rect.center())
        view.state |= (
            QStyle.State_On
            if index.data(Qt.CheckStateRole) == Qt.Checked.value
            else QStyle.State_Off
        )
        style.drawPrimitive(
            QStyle.PE_IndicatorItemViewItemCheck, view, painter, opt.widget
        )
        painter.restore()


class Field(QSpinBox):
    def validate(self, text, pos):
        if self.minimum() > 0 and text.isascii() and text.isdecimal() and int(text) < self.minimum():
            # Keep a small first digit editable until the user commits it.
            return QValidator.Intermediate, text, pos
        return super().validate(text, pos)

    def fixup(self, text):
        if self.minimum() > 0 and text.isascii() and text.isdecimal() and int(text) < self.minimum():
            return str(self.minimum())
        return super().fixup(text)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.selectAll()

    def keyPressEvent(self, event):
        if self.minimum() == 0 and event.key() in (Qt.Key_Minus, Qt.Key_Delete):
            self.setValue(0)
            return
        super().keyPressEvent(event)

    def wheelEvent(self, event):
        event.ignore()


class StartAmount(Field):
    """Let a three-digit draft survive typing, then clamp on focus loss or Enter."""

    def validate(self, text, pos):
        if (
            text.isascii()
            and text.isdecimal()
            and len(text) <= 3
            and int(text) > self.maximum()
        ):
            return QValidator.Intermediate, text, pos
        return super().validate(text, pos)

    def fixup(self, text):
        if text.isascii() and text.isdecimal() and len(text) <= 3:
            return str(min(self.maximum(), max(self.minimum(), int(text))))
        return super().fixup(text)


class ItemTable(QTableWidget):
    moved = Signal(int, int)
    zoomed = Signal(int)

    def __init__(self):
        super().__init__()
        self.manual_order = True
        self.card_size = 62
        self.wheel_remainder = 0
        self.start = None
        self.check_delegate = CheckCell(self)
        self.marker = QFrame(self.viewport())
        self.marker.setStyleSheet("background:#256dd6;")
        self.marker.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.marker.hide()
        self.timer = QTimer(self, interval=85)
        self.timer.timeout.connect(self.autoscroll)
        self.setVerticalScrollMode(self.ScrollMode.ScrollPerPixel)
        sync_scroll_widgets(self)

    def wheelEvent(self, event):
        if not event.modifiers() & Qt.ControlModifier or self.columnCount() not in (
            3,
            4,
            6,
            7,
            8,
        ):
            return super().wheelEvent(event)
        event.accept()
        self.wheel_remainder += event.angleDelta().y() or event.pixelDelta().y() * 4
        steps = int(self.wheel_remainder / 120)
        self.wheel_remainder -= steps * 120
        size = max(38, min(118, self.card_size + steps * 6))
        if size == self.card_size:
            return
        y = event.position().y()
        bar = self.verticalScrollBar()
        anchor = (bar.value() + y) / self.row_height()
        self.card_size = size
        self.verticalHeader().setDefaultSectionSize(self.row_height())
        self.doItemsLayout()
        bar.setValue(round(anchor * self.row_height() - y))
        self.updateEditorGeometries()
        self.zoomed.emit(size)

    def row_height(self):
        return (
            max(42, self.card_size - 6)
            if self.columnCount() == 8
            else self.card_size + 4
        )

    def fit(self):
        if self.columnCount() == 7 and self.horizontalHeaderItem(6) and self.horizontalHeaderItem(6).text() == "低于起做":
            extra = max(0, self.viewport().width() - 560)
            for col, base in [(0, 46), (1, 76), (3, 70), (4, 65), (5, 64), (6, 82)]:
                self.setColumnWidth(col, base + int(extra * (0.05 if col == 0 else 0.12)))
            return
        if self.columnCount() != 6:
            return
        extra = max(0, self.viewport().width() - 480)
        for col, base in [(0, 46), (1, 77), (3, 70), (4, 70), (5, 78)]:
            self.setColumnWidth(col, base + int(extra * (0.07 if col == 0 else 0.18)))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def mousePressEvent(self, event):
        pos = event.position().toPoint()
        row = self.rowAt(pos.y())
        if (
            event.button() == Qt.LeftButton
            and self.columnCount() in (4, 6, 7, 8)
            and row >= 0
            and self.columnAt(pos.x()) == 0
        ):
            item = self.item(row, 0)
            item.setCheckState(
                Qt.Unchecked if item.checkState() == Qt.Checked else Qt.Checked
            )
            return
        super().mousePressEvent(event)
        if (
            event.button() == Qt.LeftButton
            and self.columnCount() in (4, 6, 7)
            and row >= 0
            and self.manual_order
            and self.columnAt(pos.x()) in (2, 3, 4)
        ):
            self.start = (row, pos)

    def mouseMoveEvent(self, event):
        if self.start is None or not event.buttons() & Qt.LeftButton:
            return super().mouseMoveEvent(event)
        pos = event.position().toPoint()
        if (pos - self.start[1]).manhattanLength() >= QApplication.startDragDistance():
            self.viewport().setCursor(Qt.ClosedHandCursor)
            self.ypos = pos.y()
            self.indicate()
            if not self.timer.isActive():
                self.timer.start()

    def autoscroll(self):
        bar = self.verticalScrollBar()
        if self.ypos < 24:
            bar.setValue(bar.value() - 32)
        elif self.ypos > self.viewport().height() - 24:
            bar.setValue(bar.value() + 32)
        self.indicate()

    def indicate(self):
        y = max(0, min(self.ypos, self.viewport().height() - 1))
        row = self.rowAt(y)
        if row < 0:
            row = self.rowCount() - 1
        self.target = row
        edge = self.rowViewportPosition(row)
        height = self.rowHeight(row)
        if y > edge + height // 2 or (y >= edge + (height-1)//2 and row > self.start[0]):
            edge += height
            self.target += 1
        if self.target > self.start[0]:
            self.target -= 1
        self.marker.setGeometry(
            0,
            min(self.viewport().height() - 3, max(0, edge)),
            self.viewport().width(),
            3,
        )
        self.marker.raise_()
        self.marker.show()

    def cancel_drag(self):
        self.timer.stop()
        self.start = None
        self.marker.hide()
        self.viewport().unsetCursor()

    def mouseReleaseEvent(self, event):
        moving = self.start and self.timer.isActive()
        if moving:
            src, dst = self.start[0], self.target
        self.cancel_drag()
        super().mouseReleaseEvent(event)
        if moving and src != dst:
            self.moved.emit(src, dst)

    def hideEvent(self, event):
        self.cancel_drag()
        super().hideEvent(event)
