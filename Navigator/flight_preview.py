"""Map and altitude preview of a single, read-only flight query."""

import itertools
from dataclasses import replace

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

from airpath import RADIUS, LiveQuery, Query
from boss_avoid import zones_for
from chart import normalized, terrain
from dialog_style import dialog_parent
from model import MAPS, WORLDS, read
from system_path import Knot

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
        text(w - 205, 59, "┄┄  直线对照", 14, "#ff9797")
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
            p.setPen(QPen(QColor("#ff9797"), 2.2, Qt.DashLine))
            p.drawLine(coords[0], coords[-1])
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
            for i, pos in enumerate(coords[1:-1], 1):
                p.setBrush(QColor("#102c35"))
                p.setPen(QPen(QColor(GREEN if pts[i].status == "CLEAR" else AMBER), 2))
                p.drawEllipse(pos, thickness + 0.8, thickness + 0.8)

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
        text(w - 240, h - 124, f"{len(pts)} 个飞行点   /   最高 {max(v.y for v in pts):.1f} m", 14)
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
    def __init__(self, parent, spot, *, origin=None, zones=()):
        super().__init__(dialog_parent(parent))
        self.origin, self.zones = origin, zones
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
        self.apply = QPushButton("应用到草稿")
        self.apply.setVisible(origin is not None)
        self.apply.clicked.connect(self.accept)
        bar.addWidget(self.apply)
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
        self.apply.setEnabled(False)
        try:
            if self.origin is None:
                self.query = Query()
                self.query.begin(read(), self.plot.spot)
            else:
                self.query = LiveQuery(read(), self.plot.spot, self.zones, origin=self.origin)
                self.query.begin()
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
            plan = self.query.check() if self.origin is None else self.query.check(read())
            if plan is None:
                return
            self.plot.plan = plan
            self.plot.update()
            if len(plan.prefix()) < len(plan.points):
                self.note.setText("虚线部分尚未确认。靠近路段中间再计算，或让自动避障在沿途分段检查。")
            elif self.origin is not None:
                self.note.setText("应用后会替换这一段的中间顶点和手柄，保留两端站点。可撤销，保存后生效。")
                self.apply.setEnabled(True)
            else:
                self.note.setText("航线通过当前静态碰撞检查。仅预览空中段，不含起降和动态障碍。")
        except (OSError, ValueError) as exc:
            self.note.setText(str(exc))
        self.stop()

    def show_plan(self):
        try:
            self.begin()
            if self.exec() == QDialog.Accepted and self.apply.isEnabled():
                return self.plot.plan
        finally:
            self.stop()
            self.deleteLater()


def apply_corridor(shape, edge, plan):
    points = plan.prefix()
    if len(points) != len(plan.points) or len(points) < 2:
        raise ValueError("尚未确认整段地形，不能替换草稿")
    a, b = edge.knots[0], edge.knots[-1]
    shape.checkpoint()
    try:
        # These handles belong to the rebuilt leg only. Retain the handles
        # facing neighbouring legs, and the actual station objects.
        a.right = b.left = (0, 0)
        edge.knots = [a, *(Knot(p.x, p.y, p.z) for p in points), b]
        edge.rebuild()
        shape.validate()
    except ValueError:
        shape.undo()
        raise
    shape.clear_pick()


def generate(parent, chart, *, schedule=False):
    """Explicit, undoable edit of one leg. Never persist an automatic preview."""
    shape = chart.shape
    if not chart.editing or shape.cuts or shape.wires or shape.vertices:
        raise ValueError("请先完成连线编辑，再生成绕行")
    frame = read()
    if frame.mode != "play" or frame.world != chart.world:
        raise ValueError("请先在游戏内进入当前地图")
    candidates = []
    for i, edge in enumerate(shape.edges):
        end = edge.knots[-1]
        if shape.active and shape.active not in edge.knots[1:]:
            continue
        if schedule:
            stop = chart.links[i].stop
            if stop.kind not in ("奇波扫荡", "特殊奇波捕捉"):
                continue
            source = chart.originals.get(i + 1, (None, None))[1]
            if source and source[0][3] is not None:
                continue
            spot, avoid = stop.point, stop.avoid
        else:
            spot = next(s for s in chart.route if getattr(s, "line", None) == end.line)
            avoid = chart.avoid_boss
        start = edge.knots[0].point()
        if not edge.recorded and start.distance(end) > 0.05:
            candidates.append((start.distance(frame), i, edge, spot, avoid))
    if not candidates:
        raise ValueError("请选择要绕行的默认路径或混合路径终点")
    _, i, edge, spot, avoid = min(candidates)
    end = edge.knots[-1]
    dest = replace(spot, x=end.x, y=end.y, z=end.z, name=f"{spot.title} · 第 {i+1} 站")
    zones = zones_for(chart.world, spot.pet if getattr(chart, "include_boss", False) else None) if avoid else ()
    dialog = FlightPreview(parent, dest, origin=edge.knots[0].point(), zones=zones)
    plan = dialog.show_plan()
    if plan:
        apply_corridor(shape, edge, plan)
        return f"已生成前往第 {i+1} 站的绕行 · {plan.length:.1f} 米 · 可撤销，尚未保存"
