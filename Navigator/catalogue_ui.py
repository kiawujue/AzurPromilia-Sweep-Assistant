"""Rarity styling for the portrait grid and its station list."""

from functools import lru_cache

from PySide6.QtCore import QEvent, QObject, QPoint, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHeaderView,
    QLabel,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
)

from model import RARITIES
from theme import ASSETS, icon

RARE_NAMES = frozenset((*RARITIES[1:], "特殊"))


@lru_cache(maxsize=1)
def rare_icon():
    pix = QPixmap(str(ASSETS / "rare.png")).scaledToWidth(48, Qt.SmoothTransformation)
    pix.setDevicePixelRatio(2)
    return pix


class StationHeader(QHeaderView):
    """Draw the active direction below the label without reserving text width."""

    def __init__(self, parent):
        super().__init__(Qt.Horizontal, parent)
        self.setSortIndicatorShown(False)
        self.setHighlightSections(False)

    def paintSection(self, painter, rect, index):
        painter.save()
        super().paintSection(painter, rect, index)
        painter.restore()
        if index == self.sortIndicatorSection():
            x, y = rect.center().x(), rect.bottom() - 5
            d = 1 if self.sortIndicatorOrder() == Qt.AscendingOrder else -1
            painter.save()
            painter.setPen(QPen(QColor("#426da4"), 1.5))
            painter.drawLine(x - 4, y + d, x, y - 2 * d)
            painter.drawLine(x, y - 2 * d, x + 4, y + d)
            painter.restore()


class PortraitTile(QFrame):
    def __init__(self):
        super().__init__()
        self.setObjectName("tile")
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.badge = QLabel(self)
        self.badge.setPixmap(rare_icon())
        self.badge.setFixedSize(24, 24)
        self.badge.hide()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.badge.move(self.width() - self.badge.width() - 3, 3)

    def set_highlight(self, rare, selected):
        self.badge.setVisible(rare)
        if rare:
            self.badge.raise_()
            background = "qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #ffdc7b,stop:1 #fff5d8)"
            border = "2px solid #b37408" if selected else "1px solid #e9bd55"
        elif selected:
            background, border = "#e2efff", "2px solid #3276d9"
        else:
            background = "qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #f0f6ff,stop:1 #fbfdff)"
            border = "1px solid #dee9f6"
        self.setStyleSheet(
            f"QFrame#tile{{margin:2px;border-radius:12px;background:{background};border:{border};}}"
        )


def set_rarity(table, row, value):
    cell = table.item(row, 3)
    rare = value in RARE_NAMES
    if cell.text() != value:
        cell.setText(value)
        cell.setForeground(QColor("#7d91ab" if value == "未知" else "#354f70"))
    if (cell.data(Qt.BackgroundRole) is not None) != rare:
        font = table.font()
        font.setBold(rare)
        if rare:
            font.setLetterSpacing(QFont.AbsoluteSpacing, 0.8)
        cell.setFont(font)
        for column in range(table.columnCount()):
            table.item(row, column).setData(Qt.BackgroundRole, QColor("#fff0c1") if rare else None)
    return rare


@lru_cache(maxsize=20)
def rarity_glyphs(word, font):
    path = QPainterPath()
    path.addText(0, 0, font, word)
    bounds = path.boundingRect()
    gradient = QLinearGradient(0, bounds.top(), 0, bounds.bottom())
    if word == "闪光":
        gradient.setColorAt(0, QColor("#ffc004"))
        gradient.setColorAt(0.45, QColor("#ffdc57"))
        gradient.setColorAt(0.92, QColor("#ffffff"))
    else:
        gradient.setColorAt(0, QColor("#aa24df"))
        gradient.setColorAt(1, QColor("#1163d9"))
    return path, gradient


def paint_rarity(painter, rect, font, value):
    painter.save()
    painter.setClipRect(rect, Qt.IntersectClip)
    painter.setRenderHint(QPainter.Antialiasing)
    metrics = QFontMetricsF(font)
    width = metrics.horizontalAdvance(value)
    center = rect.center()
    painter.translate(center.x(), center.y())
    scale = min(1, (rect.width() - 4) / width)
    painter.scale(scale, scale)
    painter.translate(-width / 2, (metrics.ascent() - metrics.descent()) / 2)
    # Each two-character component keeps its own gradient in compound rarities.
    for i in range(0, len(value), 2):
        word = value[i : i + 2]
        path, gradient = rarity_glyphs(word, font)
        if word == "闪光":
            pen = QPen(QColor("#995900"), 1.25)
            pen.setJoinStyle(Qt.RoundJoin)
            painter.strokePath(path, pen)
        painter.fillPath(path, gradient)
        painter.translate(metrics.horizontalAdvance(word), 0)
    painter.restore()


class StationDelegate(QStyledItemDelegate):
    def paint(self, painter, option, index):
        # Qt normally substitutes HighlightedText for every selected cell.
        selected = option.state & QStyle.State_Selected
        hover = option.state & QStyle.State_MouseOver
        base = index.data(Qt.BackgroundRole)
        if base is not None:
            color = "#ffda79" if selected else "#ffe7a5" if hover else base
        else:
            color = "#dfedff" if selected else "#edf5ff" if hover else "#ffffff"
        painter.fillRect(option.rect, QColor("#edf3fb"))
        painter.fillRect(option.rect.adjusted(0, 0, 0, -1), QColor(color))
        if index.column() == 3 and base is not None and index.data() != "特殊":
            paint_rarity(painter, option.rect, index.data(Qt.FontRole), index.data())
            return
        text = QStyleOptionViewItem(option)
        text.state &= ~(QStyle.State_Selected | QStyle.State_HasFocus | QStyle.State_MouseOver)
        if index.column() == 0 and index.data(Qt.DecorationRole) is not None:
            # Centre the icon and type as a pair, even in a wide BOSS column.
            width = text.fontMetrics.horizontalAdvance(index.data()) + text.decorationSize.width() + 16
            inset = max(0, (text.rect.width() - width) // 2)
            text.rect = text.rect.adjusted(inset, 0, -inset, 0)
        super().paint(painter, text, index)


def style_station_table(table):
    """Use the same row highlight without replacing status colours or icons."""
    table.setObjectName("places")
    table.setItemDelegate(StationDelegate(table))
    table.setCursor(Qt.PointingHandCursor)
    table.setMouseTracking(True)
    table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)


def scroll_marker(page, up):
    pix = QPixmap(48, 72)
    pix.setDevicePixelRatio(2)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setPen(QColor("#ebc567"))
    painter.setBrush(QColor("#fff9e9"))
    painter.drawRoundedRect(1, 1, 22, 34, 11, 11)
    painter.drawPixmap(0, 11 if up else 1, rare_icon())
    arrow = icon("up" if up else "down", "#905700", 20)
    arrow.paint(painter, 2, -2 if up else 18, 20, 20)
    painter.end()
    marker = QLabel(page)
    marker.setAttribute(Qt.WA_TransparentForMouseEvents)
    marker.setPixmap(pix)
    marker.setFixedSize(24, 36)
    marker.hide()
    return marker


class RareScrollHints(QObject):
    """Anchor the markers in the gap beside the bar, outside clickable cells."""

    def __init__(self, table, page, offset):
        super().__init__(table)
        self.table = table
        self.offset = offset
        self.rows = []
        self.up = scroll_marker(page, True)
        self.down = scroll_marker(page, False)
        bar = table.verticalScrollBar()
        bar.valueChanged.connect(self.sync)
        bar.rangeChanged.connect(self.sync)
        for widget in (bar, table.viewport(), table, table.parentWidget()):
            widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() in (QEvent.Resize, QEvent.Move, QEvent.Show, QEvent.Hide):
            self.sync()
        return False

    def set_rows(self, rows):
        if rows != self.rows:
            self.rows = rows
            self.sync()

    def sync(self):
        table = self.table
        bar = table.verticalScrollBar()
        if not self.rows or not bar.isVisible() or bar.maximum() == 0:
            self.up.hide()
            self.down.hide()
            return
        # Rows arrive in display order. Only the two extremes can affect the hints.
        top = table.rowViewportPosition(self.rows[0]) + self.offset
        bottom = table.rowViewportPosition(self.rows[-1]) + self.offset
        anchor = bar.mapTo(self.up.parentWidget(), QPoint(bar.width(), 0))
        self.up.move(anchor)
        self.down.move(anchor.x(), anchor.y() + bar.height() - self.down.height())
        self.up.setVisible(top < 0)
        self.down.setVisible(bottom >= table.viewport().height())
