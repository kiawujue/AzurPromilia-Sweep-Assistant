"""Calibrated local world maps with a shared transform for terrain and overlays."""

from functools import lru_cache
from math import hypot

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

from boss_avoid import HEIGHT as BOSS_HEIGHT
from boss_avoid import RADIUS as BOSS_RADIUS
from boss_avoid import same_family, zones_for
from dialog_style import dialog_parent
from icons import portrait, transfer_icon
from model import (BASE, BOSSES, BOSS_MAP_PINS, DAILY_BOSSES, MAPS, NODE_LANDINGS,
                   WORLDS, Spot, landing_node, waypoints)
from region_bosses import REGION_BOSSES, boss_for, get_icon
from route_book import highest
from route_view import MIXED_COLOR, RouteView


# Building icons stay on the map pins. Route geometry uses landing nodes.
_TRANSFER_MARKERS = waypoints()

# Outline, ring and portrait background. Teleport bosses keep their original
# red badge, including the aqua highlight when used as a transfer.
_TELEPORT_BADGE = ("#551726", "#ff7560", "#411f2a")
_REGION_BADGE = ("#653408", "#ffb627", "#75430e")
_DAILY_BADGE = ("#34465c", "#ffffff", "#dce6f0")


@lru_cache(maxsize=1)
def terrain(world):
    image = QImage(str(BASE / "maps" / MAPS[world][0]))
    if image.isNull():
        return (image,)
    return (
        image.scaledToWidth(512, Qt.SmoothTransformation),
        image.scaledToWidth(1024, Qt.SmoothTransformation),
        image.scaledToWidth(2048, Qt.SmoothTransformation),
        image,
    )


def normalized(world, x, z):
    _, cx, cz, size = MAPS[world]
    return QPointF(0.5 + (x - cx) / size, 0.5 - (z - cz) / size)


class LocateButton(QAbstractButton):
    """A separate hit target so locating cannot add or drag a route vertex."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedSize(32, 32)
        self.setAccessibleName("定位到玩家")
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        bg = "#0759a8" if self.isDown() else "#106ca2" if self.underMouse() and self.isEnabled() else "#da082029"
        p.setBrush(QColor(bg))
        p.drawRoundedRect(QRectF(0, 0, 32, 32), 8, 8)
        p.setPen(QPen(QColor("#ffffff" if self.isEnabled() else "#8598a2"), 1.8))
        p.setBrush(Qt.NoBrush)
        center = QPointF(16, 16)
        p.drawEllipse(center, 7.5, 7.5)
        for d in (QPointF(0, 1), QPointF(0, -1), QPointF(-1, 0), QPointF(1, 0)):
            p.drawLine(center + d * 7.5, center + d * 11)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#62eaff" if self.isEnabled() else "#8598a2"))
        p.drawEllipse(center, 3, 3)
        p.end()

    def enterEvent(self, event):
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.update()
        super().leaveEvent(event)


class Chart(QWidget, RouteView):
    edited = Signal()
    picked = Signal(int)

    def __init__(self, waypoint=None):
        super().__init__()
        self.init_view()
        self.setMinimumSize(295, 235)
        self.setFocusPolicy(Qt.StrongFocus)
        self.world = 100
        self.pet = None
        self.marker_image = None
        self.chest_numbers = {}
        self.live_chest = None
        self.inactive = set()
        self.dim_paths = []
        self.landing_paths = {}
        self.route_start = None
        self.family = False
        self.points = []
        self.spots = []
        self.hover = []
        self.boss_hit_radii = {}
        self.boss_hits = []
        self.transfer_hits = []
        self.boss_filter = None
        self.landing_hits = []
        self.avoid_boss = False
        self.include_boss = True
        self.numbers = []
        self.locate_button = LocateButton(self)
        self.locate_button.clicked.connect(self.locate_player)
        self.selected = self.node = self.hero = None
        self.waypoint = waypoint
        if waypoint is not None:
            self.cancel_pin = QPushButton("取消标记", self)
            self.cancel_pin.setFixedSize(82, 27)
            self.cancel_pin.setFocusPolicy(Qt.NoFocus)
            self.cancel_pin.setCursor(Qt.PointingHandCursor)
            self.cancel_pin.setStyleSheet(
                "QPushButton {background:#16304e;color:#ffdf75;border:0;border-radius:7px;"
                "font:600 13px 'Microsoft YaHei UI';padding:0} QPushButton:hover {background:#26547a}"
            )
            self.cancel_pin.clicked.connect(waypoint.clear)
            waypoint.changed.connect(self.refresh_pin)
            self.picked.connect(self.pin_spot)
            self.refresh_pin()
        self.nodes = {}
        self.transfers = {}
        self.tracks = {}
        self.trace = []
        self.ignored = set()
        self.route = []
        self.overview = None
        self.native_paths = {}
        self.is_mixed = False
        self.mixed_keys = set()
        self.leg_parts = []
        self.fit_pending = False
        self.expanded = None
        self.elevation = None
        self.compact = False
        self.hover_knot = None
        self.profile_markers = []
        self.press = None
        self.reset()
        self.setCursor(Qt.OpenHandCursor)
        self.setMouseTracking(True)
        self.boss_icon = QImage(str(BASE / "maps/boss.png"))
        self.help_text = "点击头像或编号标记，单击空白处取消，滚轮缩放，拖动地图，左键双击还原全图。"
        self.setToolTip(self.help_text)

    def pin_spot(self, index):
        if self.waypoint is None or self.editing or not 0 <= index < len(self.spots):
            return
        spot = self.spots[index]
        number = self.chest_numbers.get(spot.line)
        if number is None:
            stops = (s for s in self.route if hasattr(s, "line"))
            number = next((i for i, s in enumerate(stops, 1) if s.line == spot.line), None)
        self.waypoint.select(spot, number)

    def refresh_pin(self):
        spot = self.waypoint.spot
        self.cancel_pin.setVisible(spot is not None)
        if spot:
            self.cancel_pin.setToolTip(f"{WORLDS[spot.world]} · {self.waypoint.name} · {self.waypoint.distance()}")
        else:
            self.selected = None
        self.update()

    def reset(self):
        self.fit_pending = False
        self.xzoom = 1
        self.xoffset = 0
        self.zoom = 1.0
        self.pan = QPointF()
        if self.elevation:
            self.elevation.reset()
        self.update()

    def set_world(self, world):
        if self.world != world:
            self.hero = None
        self.world = world
        self.reset()

    @property
    def hero(self):
        return self._hero

    @hero.setter
    def hero(self, frame):
        self._hero = frame
        available = frame is not None
        self.locate_button.setEnabled(available)
        self.locate_button.setToolTip("定位到玩家" if available else "当前地图没有玩家位置")

    def set_profile(self, on):
        super().set_profile(on)
        self.locate_button.setVisible(not on)
        if self.elevation:
            self.elevation.setVisible(not on)
            self.sync_view(self.elevation)

    def combined(self):
        """Map and height profile are independent viewports on the same draft."""
        if self.elevation:
            return self.splitter
        self.splitter = split = QSplitter(Qt.Vertical)
        split.setChildrenCollapsible(False)
        split.setHandleWidth(6)
        split.setStyleSheet("QSplitter::handle:vertical { background:#b2c7de; margin:1px 0; }"
                            "QSplitter::handle:vertical:hover { background:#4484c7; }")
        self.setMinimumHeight(150)
        self.elevation = lower = Chart()
        lower.compact = True
        lower.map_view = self
        lower.setMinimumHeight(122)
        lower.setAccessibleName("路径高度图")
        lower.set_profile(True)
        lower.picked.connect(self.picked.emit)
        lower.edited.connect(self.profile_changed)
        split.addWidget(self)
        split.addWidget(lower)
        split.setSizes([490, 176])
        self.sync_view(lower)
        lower.setVisible(not self.profile)
        return split

    def profile_changed(self):
        k = self.shape.active if self.shape and self.editing else None
        if k and not self.profile:
            box = self.bounds()
            pt = box.topLeft() + normalized(self.world, k.x, k.z) * box.width()
            if not self.rect().adjusted(15, 15, -15, -15).contains(pt.toPoint()):
                self.center_position(k.x, k.z, self.zoom)
        # Elevation and map share the selection. Repaint even when the
        # selected vertex was already in view underneath a station icon.
        self.update()
        self.edited.emit()

    def highlight(self, knot):
        peer = self.map_view if self.compact else self.elevation
        if peer is None or knot is self.hover_knot:
            return
        self.hover_knot = peer.hover_knot = knot
        self.update()
        peer.update()

    def leaveEvent(self, event):
        self.highlight(None)
        super().leaveEvent(event)

    def dragging(self):
        return bool(self.drag or (self.elevation and self.elevation.drag)
                    or (self.expanded and self.expanded.dragging()))

    def locate_player(self):
        if self.hero is not None and not self.profile:
            self.fit_pending = False
            self.center_position(self.hero.x, self.hero.z, self.zoom)

    @property
    def showing_detours(self):
        return self.avoid_boss and super().showing_detours

    def sync_visit_order(self):
        """Renumber by traversal without reordering the edges used as save keys."""
        points = {p.line: p for p in self.route if hasattr(p, "line")}
        lines = [self.shape.edges[i].knots[-1].line for i in self.shape.visit_indices()]
        self.route = [points[line] for line in lines]
        numbers = {line: n for n, line in enumerate(lines, 1)}
        self.visit_numbers = {i: numbers[s.line] for i, s in enumerate(self.spots) if s.line in numbers}
        return numbers

    def redraw(self):
        self.update()
        if self.elevation:
            self.sync_view(self.elevation)
        if self.expanded:
            self.sync_view(self.expanded)

    def sync_view(self, view):
        if view.world != self.world:
            view.set_world(self.world)
        changed = view.editing != self.editing or view.shape is not self.shape
        if changed:
            view.hover_knot = self.hover_knot = None
        for attr in (
            "shape", "editing", "spots", "selected", "node", "nodes", "transfers",
            "avoid_boss", "include_boss", "boss_filter", "detours", "tracks", "trace", "ignored",
            "hero", "chest_numbers", "inactive", "dim_paths", "landing_paths",
            "route_start", "marker_image", "route", "overview", "leg_parts", "pet", "family", "native_paths", "is_mixed", "mixed_keys",
        ):
            setattr(view, attr, getattr(self, attr))
        if view.compact:
            if changed:
                view.set_profile(True)
            active = self.shape.active if self.editing and self.shape else None
            if not view.drag:
                if active and active is not getattr(view, "last_active", None):
                    view.focus_knot = active
                    view.focus_line = None
                elif self.selected and self.selected is not getattr(view, "last_selected", None):
                    view.focus_line = self.selected.line
            view.last_active, view.last_selected = active, self.selected
        view.redraw()

    def cache_button(self):
        button = QPushButton("清空路径缓存")
        button.setObjectName("soft")
        button.setCursor(Qt.PointingHandCursor)
        button.setToolTip("清理固定奇波、普通和精英 BOSS 的飞行与步行路径，可选当前地图或全部地图。")
        button.clicked.connect(self.clear_paths)
        return button

    def clear_paths(self):
        import path_cache
        parent = dialog_parent(self)
        world = self.world
        box = QMessageBox(parent)
        box.setWindowTitle("清空路径缓存")
        box.setText(f"清空「{WORLDS[world]}」还是全部地图的路径缓存？")
        box.setInformativeText("仅清理固定奇波、普通和精英 BOSS 的系统飞行与步行路径。"
                               "下次预览或扫荡会重新生成，已保存的任务和忽略设置会保留。")
        current = box.addButton("当前地图", QMessageBox.AcceptRole)
        all_maps = box.addButton("全部地图", QMessageBox.DestructiveRole)
        cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        choice = box.clickedButton()
        box.deleteLater()
        if choice not in (current, all_maps):
            return
        worlds = tuple(WORLDS) if choice == all_maps else (world,)
        try:
            path_cache.clear(worlds)
        except path_cache.ERRORS as error:
            QMessageBox.warning(parent, "未能清空路径缓存", str(error))
            return
        for chart in QApplication.allWidgets():
            if isinstance(chart, Chart) and chart.world in worlds:
                chart.native_paths = {}
                chart.redraw()
        title = "全部地图" if choice == all_maps else WORLDS[world]
        QMessageBox.information(parent, "路径缓存", f"已清空{title}的路径缓存。")

    def enlarge(self):
        dlg = QDialog(dialog_parent(self))
        dlg.map_waypoint = self.waypoint
        dlg.setWindowTitle(WORLDS[self.world] + "  ·  区域分布")
        dlg.setStyleSheet("QDialog {background:#edf4fd;} QLabel {color:#2d4c75;padding:4px;}")
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(9, 9, 9, 6)
        self.expanded = Chart(self.waypoint)
        self.expanded.set_world(self.world)
        self.expanded.fit_pending = True
        self.expanded.picked.connect(self.picked.emit)
        self.expanded.edited.connect(self.edited.emit)
        self.redraw()
        tools = QHBoxLayout()
        layout.addLayout(tools)
        tools.addWidget(QLabel("地图"))
        tools.addStretch()
        tools.addWidget(self.expanded.cache_button())
        if hasattr(self, "point_button"):
            source = self.point_button
            button = self.expanded.point_button = QPushButton(source.text())
            button.setVisible(not source.isHidden())
            button.clicked.connect(source.click)
            tools.addWidget(button)
        if self.editing:
            if hasattr(self.shape, "drawing"):
                modes = QButtonGroup(dlg)
                def switch_tool(index):
                    self.shape.drawing = bool(index)
                    self.shape.clear_pick()
                    self.expanded.edit_changed()
                modes.idClicked.connect(switch_tool)
                for index, title in enumerate(("顶点编辑", "线编辑")):
                    tool = QPushButton(title)
                    tool.setCheckable(True)
                    tool.setChecked(index == int(self.shape.drawing))
                    modes.addButton(tool, index)
                    tools.addWidget(tool)
            tools.addWidget(QLabel("框选后按退格键删顶点 · Ctrl+Z 撤销"))
            finish = QPushButton("返回编辑")
            finish.clicked.connect(dlg.accept)
            tools.addWidget(finish)
            self.expanded.setFocus()
        layout.addWidget(self.expanded, 1)
        layout.addWidget(
            QLabel(
                "滚轮缩放   ·   俯视图右键或中键拖动   ·   左键双击还原   ·   Esc 关闭       底图 Azur Promilia Wiki"
            )
        )
        self.redraw()
        size = self.screen().availableGeometry()
        edge = int(min(size.width(), size.height()) * 0.84)
        dlg.resize(edge, edge + 36)
        try:
            dlg.exec()
        finally:
            self.expanded = None
            dlg.deleteLater()
            self.update()

    def center_on(self, spot):
        self.fit_pending = False
        if self.profile:
            self.focus_line = spot.line
            self.update()
            return
        if self.shape:
            spot = next((e.knots[-1] for e in self.shape.edges if e.knots[-1].line == spot.line), spot)
        self.center_position(spot.x, spot.z, 4)

    def center_position(self, x, z, minimum):
        p = normalized(self.world, x, z)
        w, h = self.width(), self.height()
        side = max(1, min(w, h))
        # Zoom only as far as needed to keep the map edges outside the viewport.
        needed = (
            max(w / max(0.01, 2 * min(p.x(), 1 - p.x())), h / max(0.01, 2 * min(p.y(), 1 - p.y())))
            / side
        )
        self.zoom = max(self.zoom, min(64 if self.editing else 16, max(minimum, needed)))
        self.pan = (QPointF(0.5, 0.5) - p) * (side * self.zoom)
        self.update()

    def resizeEvent(self, event):
        self.locate_button.move(self.width() - self.locate_button.width() - 8, 8)
        if self.waypoint is not None:
            self.cancel_pin.move(self.width() - self.cancel_pin.width() - 8, self.height() - 35)
        # Layout changes (especially the edit toolbar) must not move the route out of view.
        old = event.oldSize()
        new = event.size()
        if old.width() > 0 and old.height() > 0:
            self.pan = self.pan * (min(new.width(), new.height()) / min(old.width(), old.height()))
            self.xoffset *= max(1, new.width() - 70) / max(1, old.width() - 70)
        super().resizeEvent(event)

    def bounds(self):
        w, h = self.width(), self.height()
        side = min(w, h) * self.zoom

        def limit(value, span):
            reach = max(0, (side - span) / 2)
            return min(reach, max(-reach, value))

        self.pan = QPointF(limit(self.pan.x(), w), limit(self.pan.y(), h))
        return QRectF((w - side) / 2 + self.pan.x(), (h - side) / 2 + self.pan.y(), side, side)

    def scale_at(self, point, factor):
        center = QPointF(self.width() / 2, self.height() / 2)
        anchor = point - center
        new = min(64.0, max(1.0, self.zoom * factor))
        self.pan = anchor - (anchor - self.pan) * (new / self.zoom)
        self.fit_pending = False
        self.zoom = new
        self.bounds()
        self.update()

    def wheelEvent(self, event):
        factor = 1.3 ** (event.angleDelta().y() / 120)
        if self.profile:
            self.scale_profile(event.position().x(), factor)
        else:
            self.scale_at(event.position(), factor)
        event.accept()

    def keyPressEvent(self, event):
        if self.editing:
            if event.key() == Qt.Key_Shift and not event.isAutoRepeat():
                self.mirror_handle()
                return
            if event.key() == Qt.Key_Z and event.modifiers() & Qt.ControlModifier:
                self.shape.undo()
            elif event.key() == Qt.Key_Backspace:
                self.shape.delete()
            else:
                return super().keyPressEvent(event)
            self.drag = None
            self.marquee = None
            self.edit_changed()
            return
        super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self.wiring():
            return
        if event.button() != Qt.LeftButton:
            self.mousePressEvent(event)
            return
        if self.profile:
            self.enter_height(event.position())
            return
        if self.editing and self.hit(event.position()):
            return
        self.press = None
        self.setCursor(Qt.OpenHandCursor)
        self.reset()

    def boss_at(self, pos):
        for center, r, boss in reversed(self.boss_hits):
            delta = pos - center
            if hypot(delta.x(), delta.y()) <= r:
                return boss

    def boss_hint(self, pos):
        if self.profile:
            return ""
        for point, node in self.landing_hits:
            delta = pos - point
            if hypot(delta.x(), delta.y()) <= 8:
                if node.id in NODE_LANDINGS:
                    marker = _TRANSFER_MARKERS[self.world][node.id]
                    distance = hypot(marker.x - node.x, marker.z - node.z)
                    return f"{marker.name} · 传送落点\n距建筑 {distance:.1f} 米"
                boss = REGION_BOSSES[node.id]
                return f"{boss.name} · 传送落点\n距首领 {boss.dist(node):.1f} 米"
        boss = self.boss_at(pos)
        if not boss:
            return ""
        daily = boss in DAILY_BOSSES.get(self.world, ())
        text = f"{boss.name} · 日常BOSS" if daily else f"{boss.name} · 地区首领"
        if boss.id in BOSS_MAP_PINS:
            text += " · 可传送"
        if self.avoid_boss:
            if self.include_boss and same_family(boss, self.pet):
                text += "\n与扫荡目标同族，可直接经过"
            else:
                text += (
                    f"\n自动绕开其他 BOSS · 绕行半径 {BOSS_RADIUS:g} 米"
                    f"\n高出首领 {BOSS_HEIGHT:g} 米可直飞"
                )
        return text

    def chest_hint(self, pos):
        if not self.chest_numbers:
            return ""
        for hits, radius in ((self.numbers, 10), (self.hover, 13)):
            for center, index in reversed(hits):
                delta = pos - center
                if index < len(self.spots) and hypot(delta.x(), delta.y()) <= radius:
                    spot = self.spots[index]
                    if spot.line in self.chest_numbers and spot.kind in ("ChestSilver", "ChestEnemies", "EggPlain", "EggElement", "EggRare", "EggSpecial"):
                        return f"{spot.name}{self.chest_numbers[spot.line]}"
        return ""

    def event(self, event):
        if event.type() == QEvent.ToolTip:
            pos = QPointF(event.pos())
            text = self.chest_hint(pos) or self.boss_hint(pos)
            if text:
                QToolTip.showText(event.globalPos(), text, self)
                return True
        return super().event(event)

    def mousePressEvent(self, event):
        if self.press is not None or self.drag:
            return
        # A right click on a vertex is a delete only once released without a drag.
        pan = event.button() == Qt.RightButton or (not self.profile and event.button() == Qt.MiddleButton)
        if not pan and self.route_press(event):
            return
        if pan or event.button() == Qt.LeftButton:
            self.press = event.position()
            self.pan_button = event.button()
            self.pan_moved = False
            self.start_pan = self.pan
            self.start_offset = self.xoffset
            self.setCursor(Qt.ClosedHandCursor)

    def pan_to(self, pos):
        delta = pos - self.press
        if delta.manhattanLength() > 5:
            self.pan_moved = True
        if self.pan_moved:
            if self.profile:
                self.scroll_profile(self.start_offset - delta.x())
                return
            self.pan = self.start_pan + delta
            self.update()

    def mouseMoveEvent(self, event):
        if self.route_move(event):
            return
        if self.press is not None:
            self.pan_to(event.position())
        elif self.compact or (self.elevation and not self.profile):
            pos = event.position()
            items = self.profile_markers if self.compact else self.hit_items
            nearest = min(items, key=lambda item: (item[0]-pos).manhattanLength(), default=None)
            self.highlight(nearest[1] if nearest and (nearest[0]-pos).manhattanLength() < 12 else None)

    def mouseReleaseEvent(self, event):
        if self.drag:
            if self.drag[0] == "box" and event.button() == Qt.LeftButton:
                self.finish_box(event)
            self.drag = None
            self.marquee = None
            self.update()
            return
        if self.press is None or event.button() != self.pan_button:
            return
        self.setCursor(Qt.OpenHandCursor)
        self.pan_to(event.position())
        self.press = None
        if self.pan_moved:
            return
        if event.button() == Qt.RightButton and self.editing:
            self.route_press(event)
            return
        if event.button() != Qt.LeftButton:
            return
        for center, index in reversed(self.numbers):
            delta = event.position() - center
            if hypot(delta.x(), delta.y()) <= 10:
                self.picked.emit(index)
                return
        distances = sorted(
            (hypot(p.x() - event.position().x(), p.y() - event.position().y()), i)
            for p, i in self.hover
        )
        if distances and distances[0][0] <= self.boss_hit_radii.get(distances[0][1], 13):
            hits = list(dict.fromkeys(i for d, i in distances if d <= distances[0][0] + 2))
            current = self.spots.index(self.selected) if self.selected in self.spots else -1
            i = hits[(hits.index(current) + 1) % len(hits)] if current in hits else hits[0]
            self.picked.emit(i)
        elif self.waypoint is not None and not self.editing and not self.profile:
            pos = event.position()
            for center, node in self.landing_hits:
                delta = pos - center
                if hypot(delta.x(), delta.y()) <= 8:
                    self.pin_node(node, "落点")
                    return
            boss = self.boss_at(pos)
            if boss:
                self.waypoint.select(boss)
                return
            for center, radius, node in reversed(self.transfer_hits):
                delta = pos - center
                if hypot(delta.x(), delta.y()) <= radius:
                    self.pin_node(node, "传送点")
                    return
            self.waypoint.clear()

    def pin_node(self, node, kind):
        name = (node.name or "传送点") + ("落点" if kind == "落点" else "")
        self.waypoint.select(Spot(self.world, 0, name, kind, node.id, node.x, node.y, node.z))

    def fit_path(self):
        self.fit_pending = False
        points = list(self.transfers.values())
        if self.overview:
            points.extend(v for path, _, _ in self.overview for v in path)
        if self.marker_image:
            points.extend(self.spots)
        if (
            getattr(self, "route_start", None)
            and self.route
            and self.route[0].line not in self.transfers
        ):
            points.append(self.route_start)
        for alt in getattr(self.shape, "alternatives", {}).values():
            points.extend(alt.points)
        if self.showing_detours:
            points.extend(v for v in self.route if hasattr(v, "line"))
            for _, leg in self.detour_legs():
                points.extend(leg)
        else:
            points.extend(self.route)
            if self.shape:
                for edge in self.shape.edges:
                    points.extend(edge.points)
            for track in self.tracks.values():
                points.extend(track.points)
        if not points:
            return
        coords = [normalized(self.world, p.x, p.z) for p in points]
        xs = [v.x() for v in coords]
        ys = [v.y() for v in coords]
        mid = QPointF((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)
        side = min(self.width(), self.height())
        self.zoom = min(12, max(1, 0.78 / max(max(xs) - min(xs), max(ys) - min(ys), 0.05)))
        self.pan = (QPointF(0.5, 0.5) - mid) * (self.zoom * side)

    def paintEvent(self, _):
        if self.fit_pending:
            self.fit_path()
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        w, h = self.width(), self.height()
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0, 0, w, h), 12, 12)
        p.setClipPath(clip)
        self.boss_hits = []
        self.transfer_hits = []
        self.landing_hits = []
        if self.profile:
            self.paint_profile(p)
            self.paint_marquee(p)
            p.end()
            return
        p.fillRect(self.rect(), QColor("#dbe9fa"))
        self.hover = []
        self.boss_hit_radii = {}
        self.numbers = []
        box = self.bounds()
        side = box.width()
        levels = terrain(self.world)
        image = next(
            (v for v in levels if v.width() >= side * self.devicePixelRatioF()),
            levels[-1],
        )
        if image.isNull():
            p.setPen(Qt.white)
            p.drawText(self.rect(), Qt.AlignCenter, "底图缺失，请检查 maps 目录")
            p.end()
            return
        p.drawImage(box, image)
        k = side / MAPS[self.world][3]

        def xy(a):
            return box.topLeft() + normalized(self.world, a.x, a.z) * side

        def pen(color, width=1):
            p.setPen(QPen(QColor(color), width))

        def dot(q, r, c):
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(c))
            p.drawEllipse(q, r, r)

        p.save()
        p.setClipRect(box, Qt.IntersectClip)
        transfer_ids = {n.id for n in self.transfers.values()}
        bosses = [b for b in REGION_BOSSES.values() if b.world == self.world]
        daily = DAILY_BOSSES.get(self.world, ())
        bosses.extend(daily)
        if self.boss_filter is not None:
            bosses = [b for b in bosses if b.id in self.boss_filter]
        if self.avoid_boss:
            # The danger radius scales with the terrain, unlike the portrait badges.
            p.save()
            p.setPen(QPen(QColor("#ef7766"), 1.5, Qt.DashLine))
            p.setBrush(QColor(239, 74, 50, 42))
            for zone in zones_for(self.world, self.pet if self.include_boss else None):
                radius = zone.radius * k
                p.drawEllipse(xy(zone), radius, radius)
            p.restore()
        previous = getattr(self, "route_start", None)
        detours = self.showing_detours
        alternatives = getattr(self.shape, "alternatives", {})
        running_old = set()
        if alternatives and not self.live_chest:
            for edge in self.shape.edges:
                if edge.key not in alternatives:
                    continue
                if detours and not self.shape.changed(edge):
                    # The detour layer paints the old route; retain today's
                    # direct option as the editable, full-opacity reference.
                    running_old.add(edge.knots[-1].line)
                    self.paint_leg(p, xy, edge.points, edge.transfer)
                    continue
                alt = alternatives[edge.key]
                p.save()
                p.setOpacity(0.32)
                self.paint_leg(p, xy, alt.points, alt.transfer)
                p.restore()
        if not self.editing and not self.live_chest and not hasattr(self, "daily_legs"):
            p.save()
            p.setPen(QPen(QColor(14, 31, 46, 148), 2.3))
            for routes in self.landing_paths.values():
                for path in routes:
                    p.drawPolyline(QPolygonF([xy(v) for v in path]))
            p.setPen(QPen(QColor(37, 48, 61, 160), 2.6))
            for path in self.dim_paths:
                p.drawPolyline(QPolygonF([xy(v) for v in path]))
            p.restore()
        pending = getattr(self.shape, "awaiting_terrain", ())
        native = self.native_paths if not (self.editing or self.live_chest or self.trace) else {}
        if native:
            p.save()
            for key, item in native.items():
                if not item:
                    continue
                air, walk, _ = item
                for path, color, width in ((air, "#268fff", 3.5), (walk, "#29f581", 2.0)):
                    if path:
                        if key == "live_mixed" or key in self.mixed_keys:
                            color = MIXED_COLOR
                        p.setPen(QPen(QColor(color), width, Qt.DashLine))
                        p.drawPolyline(QPolygonF([xy(q) for q in path]))
            p.restore()
        if self.live_chest:
            points, transfer, waiting, *continuation = self.live_chest
            self.paint_leg(p, xy, points, transfer, pending=waiting)
            for guide in continuation:
                self.paint_leg(p, xy, guide, False, pending=True)
        elif self.overview is not None:
            waiting = {id(path) for i, parts in enumerate(self.leg_parts, 1)
                       if i in pending for path, _ in parts}
            # The map keeps each planned segment until the game returns
            # usable corners. A pending or empty query is not a polyline.
            replaced = {id(path) for i, parts in enumerate(self.leg_parts)
                        if (item := native.get(f"s{i}")) and (item[0] or item[1])
                        for path, _ in parts}
            replaced.update(id(path) for key, paths in getattr(self, "daily_parts", {}).items()
                            if key in native for path in paths)
            for path, transfer, inserted in self.overview:
                if not self.is_mixed and id(path) not in replaced:
                    self.paint_leg(p, xy, path, transfer, mixed=inserted, pending=id(path) in waiting)
        elif detours:
            self.segments = []
            self.hit_items = []
            for line, points in self.detour_legs():
                if str(line) in native:
                    continue
                p.save()
                if line in running_old:
                    p.setOpacity(0.32)
                self.paint_leg(p, xy, points, line in self.transfers, pending=line in pending)
                p.restore()
        elif self.trace:
            path = QPolygonF([xy(v) for v in self.trace])
            for color, width in [("#18374e", 4), ("#ffe483", 2)]:
                pen(color, width)
                p.drawPolyline(path)
        elif self.shape:
            self.paint_curves(p, xy)
        for point in [] if self.overview is not None or detours or self.trace or self.shape else self.route:
            if str(getattr(point, "line", None)) in native:
                previous = point
                continue
            node = self.transfers.get(getattr(point, "line", None))
            track = self.tracks.get(getattr(point, "line", None))
            if self.marker_image and hasattr(track, "knots"):
                self.paint_leg(p, xy, track.points, track.transfer)
            elif track:
                path = QPolygonF([xy(v) for v in track.points])
                if node:
                    p.setPen(QPen(QColor("#86fff1"), 2, Qt.DashLine))
                    p.drawLine(xy(node), path[0])
                for color, width in [("#18374e", 4), ("#ffe483", 2)]:
                    pen(color, width)
                    p.drawPolyline(path)
            elif node:
                # A warp interrupts the polyline. Only draw its final approach.
                for color, width in [("#103944", 4), ("#86fff1", 2)]:
                    p.setPen(QPen(QColor(color), width, Qt.DashLine))
                    p.drawLine(xy(node), xy(point))
            elif previous is not None:
                for color, width in [("#932f21", 4), ("#ffe483", 2)]:
                    pen(color, width)
                    p.drawLine(xy(previous), xy(point))
            previous = point
        markers = _TRANSFER_MARKERS[self.world]
        pins = {n.id: n for n in self.nodes.values()}
        pins.update((n.id, n) for n in self.transfers.values())
        for n in pins.values():
            if n.id in BOSSES or (n.id in NODE_LANDINGS and n.id not in markers):
                continue
            marker = markers.get(n.id, n)
            q = xy(marker)
            size = (37 if side >= 600 else 25) + (5 if n.id in transfer_ids else 0)
            icon = transfer_icon("简易" in n.name)
            center = q - QPointF(0, size * 0.29)
            self.transfer_hits.append((center, size * .46, marker))
            dot(center, size * 0.44, "#cfdbfcff" if n.id in transfer_ids else "#9c123139")
            if n.id in transfer_ids:
                pen("#8ffdf0", 2)
                p.setBrush(Qt.NoBrush)
                p.drawEllipse(center, size * 0.46, size * 0.46)
            p.drawImage(QRectF(center.x() - size / 2, center.y() - size / 2, size, size), icon)
            p.setOpacity(1)
        boss_pins = {}
        for boss in bosses:
            q = xy(boss)
            active = boss.id in transfer_ids
            r = (15 if side >= 600 else 10) + (3 if active else 0)
            center = q - QPointF(0, r)
            self.boss_hits.append((center, r + 2, boss))
            boss_pins[boss.id] = (center, r + 2)
            teleport = boss.id in BOSS_MAP_PINS
            outline, ring, background = (
                _TELEPORT_BADGE if teleport else _DAILY_BADGE if boss in daily else _REGION_BADGE
            )
            dot(center, r + 2, "#87fff0" if active else outline)
            dot(center, r if teleport else r + 1, ring)
            dot(center, r - 1, background)
            p.drawImage(
                QRectF(center.x() - r, center.y() - r, 2 * r, 2 * r),
                get_icon(boss) if boss.pet else self.boss_icon,
            )
            dot(q, 2.5, ring)
            p.setOpacity(1)

        # Every badge is anchored to one world point. Screen-space collision
        # avoidance would move it to different sides of that point on zoom.
        order = {}
        for point in self.route:
            if hasattr(point, "line"):
                order[point.line] = len(order) + 1
            elif not detours:
                dot(xy(point), 4, "#fff8cd")
        order.update(self.chest_numbers)
        points = list(enumerate(self.spots))
        anchors = {e.knots[-1].line: e.knots[-1] for e in self.shape.edges} if self.shape else {}
        direct_landings = self.transfers
        if self.shape and hasattr(self.shape, "drawing") and not hasattr(self.shape, "active_paths"):
            direct_landings = {
                e.knots[-1].line for e in self.shape.edges
                if e.transfer and len(e.knots) == 2 and (e.key, 0) not in self.shape.cuts
            }
        if self.family:
            points.sort(key=lambda pair: pair[1].chain.index(highest(pair[1])))
        p.setFont(QFont("Segoe UI", 8, 700))
        offset_text = ""
        chest_label = None

        def number_badge(center, index, line, dimmed=False):
            self.numbers.append((center, index))
            dot(center, 9, "#fffdf4")
            dot(center, 8, "#596879" if dimmed else "#1764bb" if line in direct_landings else "#075f59")
            pen("#ffffff")
            p.drawText(QRectF(center.x() - 9, center.y() - 9, 18, 18), Qt.AlignCenter, str(order[line]))

        for i, spot in points:
            q = xy(anchors.get(spot.line, spot))
            selected = spot == self.selected
            boss = boss_for(spot) if isinstance(spot, Spot) and (spot.pet or spot.kind == "精英BOSS") else None
            if boss and boss.id in boss_pins and spot.line not in self.ignored:
                # A boss has one portrait. Attach the visit number and hit target to it.
                center, radius = boss_pins[boss.id]
                self.hover.append((center, i))
                self.boss_hit_radii[i] = radius
                if selected:
                    p.setBrush(Qt.NoBrush)
                    pen("#ffffff", 1.5)
                    p.drawEllipse(center, radius + 2, radius + 2)
                if spot.line in order:
                    offset = (radius + 2) * .75
                    number_badge(center + QPointF(offset, -offset), i, spot.line)
                continue
            self.hover.append((q, i))
            collected = self.marker_image and spot.line in self.ignored
            if spot.line in self.ignored and not collected:
                dot(q, 7, "#ffe897" if selected else "#e3e7e8")
                dot(q, 5, "#384b53")
                pen("#d7e0de", 1.5)
                p.drawLine(q - QPointF(3, 0), q + QPointF(3, 0))
                continue
            face = (
                self.marker_image(spot)
                if self.marker_image
                else portrait(highest(spot) if self.family else self.pet)
            )
            anchor = anchors.get(spot.line)
            focused = self.shape and (self.shape.active is anchor if self.editing else selected)
            if anchor and (focused or getattr(self.shape, "originals", None)):
                origin = self.shape.original_position(anchor)
                if origin:
                    source = xy(origin)
                    p.save()
                    p.setPen(QPen(QColor("#fff1a8"), 2 if focused else 1, Qt.DashLine))
                    p.drawLine(source, q)
                    p.setOpacity(0.48)
                    dot(source, 14, "#16304e")
                    dot(source, 12, "#ffffe5")
                    if not face.isNull():
                        p.drawImage(QRectF(source.x() - 11, source.y() - 11, 22, 22), face)
                    p.restore()
                    if focused:
                        offset_text = (
                            f"距图鉴 {origin.distance(anchor):.1f} m  ·  水平 {origin.flat(anchor):.1f} m"
                            f"  ·  高差 {anchor.y - origin.y:+.1f} m"
                        )
            dot(q, 13 if selected else 11, "#ffba24" if selected else "#523c20")
            dot(q, 10, "#fffdf0")
            if not face.isNull():
                p.drawImage(QRectF(q.x() - 9, q.y() - 9, 18, 18), face)
            else:
                dot(q, 4, "#cc8b20")
            if spot.line in self.inactive or collected:
                dot(q, 11, "#a0111a26")
            if collected:
                badge = q + QPointF(-10, 10)
                dot(badge, 7, "#566779")
                pen("#ffffff", 1.6)
                p.drawLine(badge - QPointF(4, 0), badge + QPointF(4, 0))
            if spot.line in order and not collected:
                near = min(
                    (other for other in self.spots if other.line != spot.line),
                    key=lambda v: (spot.dist(v), v.line),
                    default=spot,
                )
                center = q + QPointF(
                    10 if spot.x >= near.x else -10, -10 if spot.z >= near.z else 10
                )
                number_badge(center, i, spot.line, collected or spot.line in self.inactive)
                if selected and spot.line in self.chest_numbers and spot.kind in ("ChestSilver", "ChestEnemies", "EggPlain", "EggElement", "EggRare", "EggSpecial"):
                    chest_label = (q, f"{spot.name}{order[spot.line]}")
        for node in pins.values():
            if node.id in markers and node.id in NODE_LANDINGS:
                node = landing_node(node)
            elif node.id not in BOSSES or BOSSES[node.id].world != self.world:
                continue
            q = xy(node)
            self.landing_hits.append((q, node))
            p.setBrush(QColor("#70ffed"))
            pen("#123d46", 1.8)
            p.drawPolygon(
                QPolygonF([q + QPointF(dx, dy) for dx, dy in ((0, -7), (7, 0), (0, 7), (-7, 0))])
            )
            dot(q, 2.5, "#10464f")
        pin = self.waypoint.spot if self.waypoint is not None else None
        if chest_label and pin != self.selected:
            q, name = chest_label
            p.save()
            p.setFont(QFont("Microsoft YaHei UI", 9, 600))
            width = p.fontMetrics().horizontalAdvance(name) + 16
            rect = QRectF(q.x()-width/2, q.y()-46 if q.y() >= 48 else q.y()+22, width, 23)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("#16304e"))
            p.drawRoundedRect(rect, 6, 6)
            pen("#ffffff")
            p.drawText(rect, Qt.AlignCenter, name)
            p.restore()
        if self.shape and not self.live_chest and not detours and self.overview is None:
            self.paint_controls(p, xy)
        if self.hover_knot and not self.drag:
            pen("#fffac7", 2.5)
            p.setBrush(Qt.NoBrush)
            p.drawEllipse(xy(self.hover_knot), 11, 11)
        if self.hero:
            q = xy(self.hero)
            dot(q, 13, "#5548bfff")
            dot(q, 8, "#10315b")
            dot(q, 6, "#ffffff")
            dot(q, 4.5, "#009fff")
            if self.hero.forward:
                x, _, z = self.hero.forward
                if hypot(x, z) > 0.1:
                    facing = QPointF(x, -z) / hypot(x, z)
                    side_vec = QPointF(-facing.y(), facing.x())
                    pen("#ffffff", 1.2)
                    p.setBrush(QColor("#007bda"))
                    p.drawPolygon(QPolygonF([
                        q + facing * 18, q + facing * 9 - side_vec * 5, q + facing * 9 + side_vec * 5
                    ]))
        self.paint_marquee(p)
        if pending:
            p.setFont(QFont("Microsoft YaHei UI", 9))
            note = f"橙色虚线 · {len(pending)} 段待靠近后复查"
            rect = QRectF(8, 42, p.fontMetrics().horizontalAdvance(note) + 18, 26)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(8, 32, 41, 218))
            p.drawRoundedRect(rect, 7, 7)
            p.setPen(QColor("#ffd391"))
            p.drawText(rect, Qt.AlignCenter, note)
        if offset_text:
            p.setFont(QFont("Microsoft YaHei UI", 9))
            width = p.fontMetrics().horizontalAdvance(offset_text) + 18
            rect = QRectF(w - width - 48, 8, width, 26)
            p.setPen(Qt.NoPen)
            p.setBrush(QColor(8, 32, 41, 218))
            p.drawRoundedRect(rect, 7, 7)
            p.setPen(QColor("#fff1a8"))
            p.drawText(rect, Qt.AlignCenter, offset_text)
        p.restore()
        if pin and pin.world == self.world:
            q = xy(pin)
            if self.rect().contains(q.toPoint()):
                p.setBrush(Qt.NoBrush)
                for color, width in (("#16304e", 5), ("#ffdf75", 2.5)):
                    pen(color, width)
                    p.drawEllipse(q, 18, 18)
                p.setFont(QFont("Microsoft YaHei UI", 9, 600))
                caption = f"{self.waypoint.name}  ·  {self.waypoint.distance()}"
                caption = p.fontMetrics().elidedText(caption, Qt.ElideMiddle, w - 28)
                width = p.fontMetrics().horizontalAdvance(caption) + 16
                left = max(6, min(q.x() - width / 2, w - width - 6))
                rect = QRectF(left, q.y() - 53 if q.y() >= 90 else q.y() + 24, width, 25)
                p.setPen(Qt.NoPen)
                p.setBrush(QColor("#16304e"))
                p.drawRoundedRect(rect, 7, 7)
                pen("#ffdf75")
                p.drawText(rect, Qt.AlignCenter, caption)
        step = next((v for v in (5, 10, 20, 50, 100, 200, 500, 1000) if v * k >= 38), 1000)
        p.setFont(QFont("Segoe UI", 9, 600))
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(8, 32, 41, 190))
        p.drawRoundedRect(QRectF(8, h - 29, step * k + 62, 22), 6, 6)
        p.drawRoundedRect(QRectF(8, 8, 26, 26), 7, 7)
        pen("#ffffff", 1.5)
        p.drawText(QRectF(8, 8, 26, 26), Qt.AlignCenter, "N")
        p.drawLine(QPointF(16, h - 16), QPointF(16 + step * k, h - 16))
        for x in (16, 16 + step * k):
            p.drawLine(QPointF(x, h - 20), QPointF(x, h - 15))
        p.drawText(QPointF(22 + step * k, h - 14), f"{step} m")
        p.end()
