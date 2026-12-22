"""Map and altitude preview of a single, read-only flight query."""

import itertools

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from airpath import RADIUS, Query
from chart import normalized, terrain
from dialog_style import dialog_parent
from model import MAPS, WORLDS, read

GREEN = "#62ffbb"
AMBER = "#ffc564"


class FlightPlot(QWidget):
    def __init__(self, spot):
        super().__init__()
        self.spot = spot
        self.plan = None
        self.setMinimumSize(580, 410)

    def paintEvent(self, event):
        painter = QPainter(self)
        try:
            self.draw(painter)
        finally:
            painter.end()

    def draw(self, p):
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor("#102c35"))
        if self.plan is None:
            p.setPen(Qt.white)
            p.drawText(self.rect(), Qt.AlignCenter, "飞行路线预览")
            return
        plan = self.plan
        pts = plan.points
        w, h = self.width(), self.height()
        world = self.spot.world

        def text(x, y, s, size=14, color="#e8f7f5", bold=False):
            font = QFont("Microsoft YaHei UI")
            font.setPixelSize(size)
            font.setBold(bold)
            p.setFont(font)
            p.setPen(QColor(color))
            p.drawText(QPointF(x, y), s)

        text(22, 32, f"{WORLDS[world]}  /  {self.spot.name}   ·   飞行净空", 19, bold=True)
        text(
            22,
            59,
            f"航程 {plan.length:.1f} m     净空半径 {RADIUS:g} m     起点连续通过 {plan.confirmed:.1f} m",
            14,
        )
        text(w - 205, 32, "━━  已检查", 14, GREEN)
        text(w - 106, 32, "┄┄  待验证", 14, AMBER)
        box = QRectF(18, 76, w - 36, h - 228)
        xs = [v.x for v in pts]
        zs = [v.z for v in pts]
        cx = (min(xs) + max(xs)) / 2
        cz = (min(zs) + max(zs)) / 2
        scale = min(
            (box.width() - 124) / max(max(xs) - min(xs), 25),
            (box.height() - 64) / max(max(zs) - min(zs), 25),
        )

        def xy(v):
            return box.center() + QPointF((v.x - cx) * scale, (cz - v.z) * scale)

        p.save()
        clip = QPainterPath()
        clip.addRoundedRect(box, 10, 10)
        p.setClipPath(clip)
        side = MAPS[world][3] * scale
        corner = box.center() - normalized(world, cx, cz) * side
        p.drawImage(QRectF(corner.x(), corner.y(), side, side), terrain(world)[-1])
        p.fillRect(box, QColor(4, 19, 26, 75))
        text(34, 102, "N ↑", 16, bold=True)

        def trace(coords, thickness):
            for i, (a, b) in enumerate(itertools.pairwise(coords), 1):
                ok = pts[i].status == "CLEAR"
                p.setPen(QPen(QColor("#08232c"), thickness + 3, Qt.SolidLine, Qt.RoundCap))
                p.drawLine(a, b)
                p.setPen(
                    QPen(
                        QColor(GREEN if ok else AMBER),
                        thickness,
                        Qt.SolidLine if ok else Qt.DashLine,
                        Qt.RoundCap,
                    )
                )
                p.drawLine(a, b)

        coords = list(map(xy, pts))
        for i, (a, b) in enumerate(itertools.pairwise(coords), 1):
            if pts[i].status == "CLEAR":
                p.setPen(
                    QPen(QColor(50, 255, 175, 55), 2 * RADIUS * scale, Qt.SolidLine, Qt.RoundCap)
                )
                p.drawLine(a, b)
        trace(coords, 3.5)
        for i, title in ((0, "起点"), (-1, "目标上空")):
            q = coords[i]
            p.setPen(QPen(Qt.white, 2))
            p.setBrush(QColor("#087d72" if not i else "#c06112"))
            p.drawEllipse(q, 6, 6)
            length = 46 if not i else 72
            left = q.x() + 12 if q.x() + length + 14 < box.right() else q.x() - length - 12
            p.fillRect(QRectF(left, q.y() - 13, length, 26), QColor("#102c35"))
            text(left + 8, q.y() + 5, title, 14, bold=True)
        p.restore()
        low, high = min(a.y for a in pts), max(a.y for a in pts)
        high = max(high, low + 6)
        text(22, h - 124, "飞行高度 Y", 14, bold=True)
        text(w - 240, h - 124, f"原始 {plan.raw_count} 点   /   {plan.narrow} 段净空不足", 14)
        for y, v in ((h - 104, high), (h - 42, low)):
            text(22, y + 5, f"{v:.1f}", 13, "#a5cbce")
            p.setPen(QPen(QColor("#34505c"), 1))
            p.drawLine(76, y, w - 22, y)
        dist = 0
        profile = []
        for i, v in enumerate(pts):
            if i:
                dist += v.distance(pts[i - 1])
            profile.append(
                QPointF(
                    76 + (w - 98) * dist / max(0.01, plan.length),
                    h - 42 - 62 * (v.y - low) / (high - low),
                )
            )
        trace(profile, 2.6)
        text(74, h - 15, "0 m", 13)
        text(w - 89, h - 15, f"{plan.length:.1f} m", 13)


class FlightPreview(QDialog):
    def __init__(self, parent, spot):
        super().__init__(dialog_parent(parent))
        self.setWindowTitle("飞行避障预览  ·  " + spot.name)
        self.setStyleSheet(
            "QDialog{background:#102c35} QLabel{color:#d6eae8;background:transparent;font-size:13px}"
        )
        self.resize(820, min(745, self.screen().availableGeometry().height() - 90))
        self.plot = FlightPlot(spot)
        layout = QVBoxLayout(self)
        layout.addWidget(self.plot, 1)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.note = QLabel()
        self.note.setWordWrap(True)
        bar.addWidget(self.note, 1)
        self.retry = QPushButton("重新计算")
        self.retry.clicked.connect(self.begin)
        bar.addWidget(self.retry)
        close = QPushButton("关闭")
        close.clicked.connect(self.reject)
        bar.addWidget(close)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.query = None

    def begin(self):
        self.plot.plan = None
        self.plot.update()
        self.note.setText("正在查询游戏空中路线并检查坐骑净空，请原地停留…")
        self.retry.setEnabled(False)
        self.query = Query()
        try:
            self.query.begin(read(), self.plot.spot)
            self.timer.start(140)
        except (OSError, ValueError) as exc:
            self.note.setText(str(exc))
            self.stop()

    def stop(self):
        self.timer.stop()
        if self.query:
            self.query.close()
            self.query = None
        self.retry.setEnabled(True)

    def poll(self):
        try:
            plan = self.query.check()
            if plan is None:
                return
            self.plot.plan = plan
            self.plot.update()
            self.note.setText(
                "仅预览两端上空之间的航线，不含起降。虚线区域需要靠近后重新计算。"
                if plan.confirmed < plan.length
                else "航线通过当前静态碰撞检查。仅预览空中段，不含起降和动态障碍。"
            )
        except (OSError, ValueError) as exc:
            self.note.setText(str(exc))
        self.stop()

    def show_plan(self):
        try:
            self.begin()
            self.exec()
        finally:
            self.stop()
            self.deleteLater()
