"""Map pen gestures and distance/elevation projection shared by both map sizes."""

import itertools
from math import hypot

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPen, QPolygonF
from PySide6.QtWidgets import QInputDialog

import sweep
import terrain_routes
from dialog_style import dialog_parent
from model import MAPS
from system_path import Knot


MIXED_COLOR = "#ff98f1"


def display_legs(edge, transfer, original=None):
    """Only the first curve leaves the landing. Later knots are normal flight."""
    points = edge.points if original is None else original
    if not transfer or len(points) < 3:
        yield points, transfer
        return
    # Raw paths can contain skipped stops even when the editor simplified
    # them into one straight edge. Preserve the first curve's samples only
    # when the displayed path actually starts with that curve.
    split = 1
    if edge is not None:
        first = edge.samples[0]
        if len(first) <= len(points) and all(
            (p.x, p.y, p.z) == (q.x, q.y, q.z)
            for p, (_, q) in zip(points, first)
        ):
            split = len(first) - 1
    yield points[:split + 1], True
    if split < len(points) - 1:
        yield points[split:], False


def length(v):
    return hypot(v.x(), v.y())


def nearest_line(pos, segments):
    best = None
    limit = 9
    for a, b, edge, index, t, u, y, h in segments:
        d = b - a
        dist2 = QPointF.dotProduct(d, d)
        if not dist2:
            continue
        r = min(1, max(0, QPointF.dotProduct(pos - a, d) / dist2))
        gap = length(pos - (a + d * r))
        if gap <= limit:
            limit = gap
            best = edge, index, t + (u - t) * r, y + (h - y) * r
    return best


def disk(p, pos, r, color):
    p.setBrush(QColor(color))
    p.setPen(Qt.NoPen)
    p.drawEllipse(pos, r, r)


class RouteView:
    def init_view(self):
        self.shape = None
        self.detours = {}
        self.editing = False
        self.profile = False
        self.drag = None
        self.marquee = None
        self.last_handle = None
        self.hit_items = []
        self.segments = []
        self.xzoom = 1
        self.xoffset = 0
        self.focus_line = self.focus_knot = None
        self.yrange = None

    def set_profile(self, on):
        if on and not self.profile and self.editing and self.shape:
            self.focus_knot = self.shape.active
        if not on or not self.editing:
            self.focus_knot = None
        if not on:
            self.focus_line = None
        self.profile = on
        self.drag = self.press = None
        self.marquee = None
        self.hit_items = []
        self.yrange = None
        self.setToolTip(
            "横轴为累计水平距离，纵轴为高度。滚轮横向缩放，拖动空白平移。"
            "编辑时拖空白框选，右键或中键平移，上下拖动调整高度，双击输入高度。"
            if on
            else "单线模式 · 点线删除，连接两端，不允许分支。"
            if self.wiring() and self.shape.single
            else "点线删除，依次点击两个端点连线，点空白取消。"
            if self.wiring()
            else "拖动空白框选，单击加点，退格键删选中顶点，右键或中键拖动平移。手柄 Ctrl 单侧，Shift 对称，右键单击删顶点。"
            if self.editing
            else self.help_text
        )
        self.update()

    def edit_changed(self):
        self.update()
        self.edited.emit()

    def mirror_handle(self):
        if not self.last_handle or self.profile:
            return
        k, side = self.last_handle
        if k is not self.shape.active or k.left == tuple(-v for v in k.right):
            return
        if not self.drag or not self.drag[3]:
            self.shape.checkpoint()
        k.move_handle(side, *getattr(k, side))
        self.shape.update()
        self.edit_changed()

    @property
    def showing_detours(self):
        return bool(self.detours) and not self.editing

    def detour_legs(self):
        # Route order defines station numbers. Each polyline already starts at
        # the previous stop or the actual warp landing, never at the boss pin.
        for stop in self.route:
            line = getattr(stop, "line", None)
            if points := self.detours.get(line):
                yield line, points

    @staticmethod
    def paint_leg(p, xy, points, transfer, *, mixed=False, pending=False):
        path = QPolygonF([xy(v) for v in points])
        if pending:
            p.setPen(QPen(QColor("#f5ad51"), 2.6, Qt.DashLine))
            p.drawPolyline(path)
            return
        style = Qt.DashLine if transfer else Qt.SolidLine
        if mixed:
            for color, width in (("#412052", 5), (MIXED_COLOR, 2.8)):
                p.setPen(QPen(QColor(color), width, style))
                p.drawPolyline(path)
            return
        p.setPen(QPen(QColor("#173d47"), 4))
        p.drawPolyline(path)
        p.setPen(QPen(QColor("#86fff1" if transfer else "#ffe483"), 2.4, style))
        p.drawPolyline(path)

    def wiring(self):
        return self.editing and not self.profile and getattr(self.shape, "drawing", False)

    def paint_curves(self, p, xy):
        self.segments = []
        pending = getattr(self.shape, "awaiting_terrain", ())
        if self.editing and hasattr(self.shape, "lines"):
            mixed = self.shape.mixed_knots()
            for a, b, edge, i in self.shape.lines():
                part = edge.samples[i] if edge else self.shape.wire_curve(i).samples[0]
                if (a, b) in getattr(self.shape, "unchecked", ()):
                    p.setPen(QPen(QColor("#b5c4d4"), 2.6, Qt.DashLine))
                    p.drawPolyline(QPolygonF([xy(v) for _, v in part]))
                elif edge and edge.knots[-1].line in pending:
                    self.paint_leg(p, xy, [v for _, v in part], False, pending=True)
                elif a in mixed or b in mixed:
                    self.paint_leg(p, xy, [v for _, v in part], a.warp or b.warp, mixed=True)
                elif edge:
                    points = [v for _, v in part]
                    active = getattr(self.shape,"active_paths",None)
                    if (active is not None and not self.shape.changed(edge)
                            and frozenset(points[:2]) not in active):
                        p.setPen(QPen(QColor(37,48,61,165),2.6))
                        p.drawPolyline(QPolygonF([xy(v) for v in points]))
                    else:
                        self.paint_leg(p, xy, points, edge.transfer and i == 0)
                else:
                    p.setPen(QPen(QColor("#103f49"), 5))
                    p.drawPolyline(QPolygonF([xy(v) for _, v in part]))
                    p.setPen(QPen(QColor("#56ffb5"), 3))
                    p.drawPolyline(QPolygonF([xy(v) for _, v in part]))
                for (t, u), (s, v) in itertools.pairwise(part):
                    self.segments.append((xy(u), xy(v), edge, i, t, s, u.y, v.y))
            return
        for edge in self.shape.edges:
            for path, transfer in display_legs(edge, edge.transfer):
                self.paint_leg(p, xy, path, transfer, pending=edge.knots[-1].line in pending)
            if self.editing:
                for i, part in enumerate(edge.samples):
                    for (t, a), (u, b) in itertools.pairwise(part):
                        self.segments.append((xy(a), xy(b), edge, i, t, u, a.y, b.y))

    def paint_controls(self, p, xy):
        self.hit_items = []
        # A vertical launch has the station's XZ. Keep the portrait visible.
        stations = {(k.x, k.z) for edge in self.shape.edges
                    for k in (edge.knots[0], edge.knots[-1]) if k.warp or k.line is not None}

        def overlaps(k):
            return k.vertex and (k.x, k.z) in stations and k not in getattr(self.shape, "selection", ())

        if self.wiring():
            knots = dict.fromkeys(k for e in self.shape.edges for k in e.knots)
            connected = {k for a,b,_,_ in self.shape.lines() for k in (a,b)}
            for k in [*self.shape.extra_pads, *knots, *self.shape.vertices]:
                if k.vertex and k not in connected and k not in self.shape.vertices:
                    continue
                if overlaps(k):
                    continue
                pt = xy(k)
                self.hit_items.append((pt, k, "vertex"))
                if k.vertex or k.warp:
                    disk(p, pt, 7, "#12343e")
                    disk(p, pt, 5, "#86fff1" if k.warp else "#ffac52")
                if k in self.shape.selection or k in self.shape.gaps:
                    p.setBrush(Qt.NoBrush)
                    p.setPen(QPen(QColor("#fa4646" if k in self.shape.gaps else "#00eaff"), 3))
                    p.drawEllipse(pt, 13, 13)
            return
        if self.editing:
            for k in getattr(self.shape, "vertices", ()):
                pos = xy(k)
                disk(p, pos, 6, "#12343e")
                disk(p, pos, 4, "#ffac52")
                self.hit_items.append((pos, k, "vertex"))
        for edge in self.shape.edges:
            if self.editing and self.shape.movable_stops:
                end = edge.knots[-1]
                if end.line is not None:
                    self.hit_items.append((xy(end), end, "vertex"))
            for k in edge.knots[1:-1]:
                if overlaps(k):
                    continue
                pos = xy(k)
                disk(p, pos, 6, "#12343e")
                disk(p, pos, 4, "#ffac52" if self.editing else "#ffe483")
                self.hit_items.append((pos, k, "vertex"))
        k = self.shape.active
        if not self.editing:
            return
        for selected in self.shape.selection:
            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor("#17deff"), 2.5))
            p.drawEllipse(
                xy(selected), 9 if selected.vertex else 15, 9 if selected.vertex else 15
            )
        if not k or (not k.vertex and not self.shape.movable_stops):
            return
        center = xy(k)
        for side in ("left", "right"):
            pt = xy(k.point(side))
            delta = pt - center
            minimum = 15 if k.vertex else 26
            if length(delta) < minimum:
                pt = center + (
                    delta * (minimum / length(delta))
                    if length(delta) > 0.01
                    else QPointF(minimum if side == "right" else -minimum, 0)
                )
            p.setPen(QPen(QColor("#17344a"), 3))
            p.drawLine(center, pt)
            p.setPen(QPen(QColor("#ffffff"), 1.4))
            p.drawLine(center, pt)
            disk(p, pt, 5, "#193c58")
            disk(p, pt, 3.5, "#97eeff")
            self.hit_items.append((pt, k, side))
        if k.vertex:
            disk(p, center, 7, "#ffffff")
            disk(p, center, 5, "#ff883d")

    def paint_marquee(self, p):
        if self.marquee is not None:
            p.setPen(QPen(QColor("#85edff"), 1.5, Qt.DashLine))
            p.setBrush(QColor(36, 155, 248, 50))
            p.drawRect(self.marquee)

    def hit(self, pos):
        return min(
            (item for item in reversed(self.hit_items) if length(pos - item[0]) <= 9),
            # Vertical takeoff and landing knots project onto the station.
            # Keep the station selectable here; height view separates them.
            key=lambda item: (length(pos - item[0]), item[2] == "vertex" and item[1].vertex),
            default=None,
        )

    def route_press(self, event):
        pos = event.position()
        item = self.hit(pos)
        if self.editing and not self.profile and not item:
            for center, index in reversed(self.numbers):
                if length(pos - center) <= 10:
                    line = self.spots[index].line
                    item = next((hit for hit in self.hit_items if hit[1].line == line), None)
                    break
        if self.wiring() and event.button() in (Qt.LeftButton, Qt.RightButton):
            shape = self.shape
            # A task station can also be selected for its point action when
            # its two connections are full. Do not intercept a second endpoint.
            select_station = (event.button() == Qt.LeftButton and item and item[1].line
                              and hasattr(self, "point_button") and shape.pending is None)
            if event.button() == Qt.RightButton:
                shape.clear_pick()
            elif item:
                shape.connect(item[1])
            elif found := nearest_line(pos, self.segments):
                shape.cut(*found[:2])
            else:
                shape.clear_pick()
                self.drag = ("box", None, pos, False)
            self.edit_changed()
            if select_station:
                self.select_line(item[1].line)
            return True
        if self.editing and event.button() == Qt.RightButton and item:
            self.shape.select([item[1]])
            self.shape.delete()
            self.edit_changed()
            return True
        if self.profile and event.button() == Qt.MiddleButton:
            self.drag = ("pan", None, pos.x() + self.xoffset, False)
            return True
        if event.button() != Qt.LeftButton:
            return False
        if self.editing and item:
            pt, k, side = item
            if k in self.shape.selection:
                self.shape.active = k
            else:
                self.shape.select([k])
            if k.line:
                self.select_line(k.line)
            self.drag = (side, k, pos - pt, False)
            self.edit_changed()
            return True
        if self.profile and not self.editing:
            if item and item[1].line:
                self.select_line(item[1].line)
            else:
                self.drag = ("pan", None, pos.x() + self.xoffset, False)
            return True
        if self.editing:
            if not self.profile and any(length(pos - pt) < 11 for pt, _ in self.hover):
                return False
            found = None if self.profile else nearest_line(pos, self.segments)
            if found:
                edge, i, t, y = found
                if 0.001 < t < 0.999:
                    if hasattr(self.shape, "insert_on_line"):
                        k = self.shape.insert_on_line(edge, i, t, y)
                    else:
                        self.shape.checkpoint()
                        k = edge.insert(i, t, y)
                    self.shape.select([k])
                    self.drag = ("vertex", k, QPointF(), True)
                    self.edit_changed()
                return True
            self.shape.select([])
            self.drag = ("box", None, pos, False)
            self.edit_changed()
            return True
        return False

    def finish_box(self, event):
        _, _, pos, moved = self.drag
        if moved or (event.position() - pos).manhattanLength() >= 5:
            self.route_move(event)
            return
        if self.profile or self.wiring():
            return
        if hasattr(self.shape, "place"):
            box = self.bounds()
            if box.contains(pos):
                _, cx, cz, size = MAPS[self.world]
                rel = (pos - box.center()) / box.width()
                self.shape.place(cx + size * rel.x(), cz - size * rel.y())
                self.edit_changed()

    def select_line(self, line):
        for i, s in enumerate(self.spots):
            if s.line == line:
                self.picked.emit(i)
                break

    def route_move(self, event):
        if not self.drag:
            return False
        side, k, offset, started = self.drag
        if side == "pan":
            self.scroll_profile(offset - event.position().x())
            return True
        if side == "box":
            if not started:
                if (event.position() - offset).manhattanLength() < 5:
                    return True
                self.drag = (side, k, offset, True)
            self.marquee = QRectF(offset, event.position()).normalized()
            self.shape.select(
                [
                    v
                    for pt, v, role in self.hit_items
                    if role in ("vertex", "height") and self.marquee.contains(pt)
                ],
                self.shape.active,
            )
            self.edit_changed()
            return True
        if not started:
            self.shape.checkpoint()
            self.drag = (side, k, offset, True)
        pos = event.position() - offset
        moved = self.shape.selection
        if side == "height":
            lo, hi = self.yrange
            y = hi - (pos.y() - self.plot.top()) * (hi - lo) / self.plot.height()
            dy = round(max(lo, min(hi, y)), 1) - k.y
            for v in moved:
                v.y += dy
        else:
            box = self.bounds()
            _, cx, cz, size = MAPS[self.world]
            rel = (pos - box.center()) / box.width()
            x = cx + max(-0.5, min(0.5, rel.x())) * size
            z = cz - max(-0.5, min(0.5, rel.y())) * size
            if side == "vertex":
                dx = max(
                    cx - size / 2 - min(v.x for v in moved),
                    min(x - k.x, cx + size / 2 - max(v.x for v in moved)),
                )
                dz = max(
                    cz - size / 2 - min(v.z for v in moved),
                    min(z - k.z, cz + size / 2 - max(v.z for v in moved)),
                )
                for v in moved:
                    v.x += dx
                    v.z += dz
            else:
                mods = event.modifiers()
                single = bool(mods & Qt.ControlModifier) and not mods & Qt.ShiftModifier
                k.move_handle(side, x - k.x, z - k.z, single=single)
                self.last_handle = k, side
                moved = {k}
        self.shape.update(moved)
        self.edit_changed()
        return True

    def enter_height(self, pos):
        self.drag = None
        item = self.hit(pos)
        if self.editing and item:
            k = item[1]
            value, ok = QInputDialog.getDouble(
                dialog_parent(self), "设置高度", "高度（米）", k.y, -10000, 10000, 2
            )
            if ok and value != k.y:
                self.shape.checkpoint()
                moved = self.shape.selection if k in self.shape.selection else {k}
                delta = value - k.y
                for v in moved:
                    v.y += delta
                self.shape.update(moved)
                self.edit_changed()
        else:
            self.xzoom = 1
            self.xoffset = 0
            self.update()

    def profile_offset(self, value):
        # Allow either endpoint to reach the center while editing.
        margin = self.plot.width() / 2 if self.editing else 0
        return max(-margin, min(value, self.plot.width() * (self.xzoom - 1) + margin))

    def scroll_profile(self, value):
        self.xoffset = self.profile_offset(value)
        self.update()

    def scale_profile(self, x, factor):
        if not hasattr(self, "plot"):
            return
        u = x - self.plot.left()
        new = min(64, max(1, self.xzoom * factor))
        offset = (self.xoffset + u) * new / self.xzoom - u
        self.xzoom = new
        self.scroll_profile(offset)

    def profile_parts(self):
        cruise = {} if self.editing else terrain_routes.cruise_paths(
            self.shape, self.detours if self.showing_detours else None)
        if self.showing_detours:
            for line, points in self.detour_legs():
                points = cruise.get(line, points)
                part = [(v, None) for v in points[:-1]]
                if line in self.transfers:
                    v = points[0]
                    part[:1] = [(v, Knot(v.x, v.y, v.z, warp=True))]
                v = points[-1]
                part.append((v, Knot(v.x, v.y, v.z, line=line)))
                yield part
            return
        if self.shape:
            for edge in self.shape.profile_edges() if hasattr(self.shape,"profile_edges") else self.shape.edges:
                line = edge.knots[-1].line
                if line in cruise:
                    points = cruise[line]
                    part = [(points[0], edge.knots[0] if edge.transfer else None)]
                    part.extend((p, Knot(p.x, p.y, p.z)) for p in points[1:-1])
                    end = points[-1]
                    part.append((end, Knot(end.x, end.y, end.z, line=line)))
                    yield part
                    continue
                part = [(edge.knots[0], edge.knots[0] if edge.transfer else None)]
                for i, section in enumerate(edge.samples):
                    part.extend((p, None) for t, p in section[1:-1])
                    part.append((edge.knots[i + 1], edge.knots[i + 1]))
                yield part
            return
        if self.trace:
            yield [(p, None) for p in self.trace]
            return
        route = self.route
        if not route:
            return
        path = [v.line if hasattr(v, "line") else [v.x, v.z] for v in route]
        try:
            route = sweep.resolve(path, self.spots)
        except ValueError:
            return
        part = []
        for v in route:
            line = getattr(v, "line", None)
            node = self.transfers.get(line)
            if node:
                if part:
                    yield part
                part = [(node, Knot(node.x, node.y, node.z, warp=True))]
            if line in self.tracks:
                samples = self.tracks[line].points
                part.extend((p, None) for p in samples[:-1])
                v = samples[-1]
            part.append((v, Knot(v.x, v.y, v.z, line=line)))
        if part:
            yield part

    def paint_profile(self, p):
        self.hit_items = []
        self.profile_markers = []
        self.hover = []
        self.numbers = []
        compact = getattr(self, "compact", False)
        top, bottom = (29, 25) if compact else (40, 43)
        self.plot = box = QRectF(44, top, self.width() - 66, max(1, self.height() - top - bottom))
        p.fillRect(self.rect(), QColor("#122b4e"))
        font = QFont("Microsoft YaHei UI")
        font.setPixelSize(12 if compact else 13)
        p.setFont(font)
        p.setPen(QColor("#c3e1e5"))
        p.drawText(QPointF(12, 19), "高度 Y (m)")
        if not compact:
            p.drawText(QPointF(self.width() - 112, self.height() - 8), "累计距离 (m)")
        total = 0.0
        sections = []
        pending_spans = []
        unchecked = getattr(self.shape, "unchecked", ()) if self.editing else ()
        heights = []
        for part in self.profile_parts():
            prev = None
            points = []
            spans = []
            last_knot, start = None, 0
            for v, k in part:
                if prev:
                    total += hypot(v.x - prev.x, v.z - prev.z)
                anchor = k or (v if not points and isinstance(v, Knot) else None)
                if unchecked and anchor:
                    if (last_knot, anchor) in unchecked or (anchor, last_knot) in unchecked:
                        spans.append((start, len(points) + 1))
                    last_knot, start = anchor, len(points)
                points.append((total, v.y, k))
                heights.append(v.y)
                prev = v
            sections.append(points)
            pending_spans.append(spans)
        if not heights:
            p.drawText(self.rect(), Qt.AlignCenter, "暂无路线")
            return
        hovered = getattr(self, "hover_knot", None)
        scale = box.width() * self.xzoom / max(total, 1)
        if self.focus_knot is not None or self.focus_line is not None:
            for part in sections:
                for d, y, k in part:
                    if k is None:
                        continue
                    match = k is self.focus_knot
                    if self.focus_line is not None:
                        match = k.line == self.focus_line
                    if match:
                        if compact:
                            span = max(20, part[-1][0] - part[0][0])
                            self.xzoom = min(64, max(1, 0.8 * total / span))
                            scale = box.width() * self.xzoom / max(total, 1)
                            d = (part[0][0] + part[-1][0]) / 2
                        self.xoffset = d * scale - box.width() / 2
            self.focus_line = self.focus_knot = None
        self.xoffset = self.profile_offset(self.xoffset)
        if compact and self.xzoom > 1:
            left, right = self.xoffset / scale, (self.xoffset + box.width()) / scale
            visible = [y for part in sections for d, y, _ in part if left <= d <= right]
            # Include both intersections even if a long straight section has
            # neither endpoint on screen. Never join across separate warps.
            for part in sections:
                for (a, ya, _), (b, yb, _) in itertools.pairwise(part):
                    for bound in (left, right):
                        if a < bound < b:
                            visible.append(ya + (yb-ya) * (bound-a) / (b-a))
            heights = visible or heights
        if compact and not (self.editing and self.shape.active):
            p.setPen(QColor("#b4dce7"))
            p.drawText(QRectF(80, 1, self.width() - 94, 24), Qt.AlignRight | Qt.AlignVCenter,
                       f"当前高度 {hovered.y:.2f} m" if hovered
                       else f"{min(heights):.1f} – {max(heights):.1f} m    ·    全程水平 {total:.0f} m")
        origin = self.shape.original_position(self.shape.active) if self.editing and self.shape.active else None
        if origin:
            heights.append(origin.y)
        if not self.drag or self.yrange is None:
            padding = max(6 if compact else 10, (max(heights) - min(heights)) * 0.16)
            self.yrange = (min(heights) - padding, max(heights) + padding)
        lo, hi = self.yrange
        for i in range(5):
            x = box.left() + box.width() * i / 4
            y = box.bottom() - box.height() * i / 4
            p.setPen(QPen(QColor("#34537a"), 1))
            p.drawLine(QPointF(box.left(), y), QPointF(box.right(), y))
            p.drawLine(QPointF(x, box.top()), QPointF(x, box.bottom()))
            p.setPen(QColor("#a4c8d0"))
            if compact and box.height() < 90 and i % 2:
                continue
            p.drawText(
                QRectF(0, y - 9, 42, 18),
                Qt.AlignRight | Qt.AlignVCenter,
                f"{lo + (hi - lo) * i / 4:.0f}",
            )
            distance = (x - box.left() + self.xoffset) / scale
            if distance < 0 or distance > total + 1e-6:
                continue
            p.drawText(
                QRectF(x - 25, box.bottom() + 5, 50, 16),
                Qt.AlignCenter,
                f"{distance:.0f}",
            )
        p.save()
        p.setClipRect(box.adjusted(-12, -6 if compact else -22, 12, 6 if compact else 10))
        markers = []
        order = {
            v.line: i
            for i, v in enumerate((s for s in self.route if hasattr(s, "line")), 1)
        }
        order.update(getattr(self, "chest_numbers", {}))
        mixed = self.shape.mixed_knots() if hasattr(self.shape, "mixed_knots") else set()
        pending = getattr(self.shape, "awaiting_terrain", ())
        for part, spans in zip(sections, pending_spans):
            poly = QPolygonF()
            for d, y, k in part:
                pt = QPointF(
                    box.left() + scale * d - self.xoffset,
                    box.bottom() - (y - lo) * box.height() / (hi - lo),
                )
                poly.append(pt)
                if k and box.left() - 4 <= pt.x() <= box.right() + 4:
                    markers.append((pt, k))
            if len(poly) > 1:
                color = MIXED_COLOR if part[-1][2] in mixed else "#68e2c1"
                p.setPen(QPen(QColor(color), 2.2))
                if part[-1][2] and part[-1][2].line in pending:
                    p.setPen(QPen(QColor("#f5ad51"), 2.2, Qt.DashLine))
                p.drawPolyline(poly)
                for start, stop in spans:
                    line = QPolygonF([poly[j] for j in range(start, stop)])
                    p.setPen(QPen(QColor("#122b4e"), 3.5))
                    p.drawPolyline(line)
                    p.setPen(QPen(QColor("#b5c4d4"), 2.2, Qt.DashLine))
                    p.drawPolyline(line)
        labels = []
        self.profile_markers = markers
        reserved = [QRectF(pt.x()-4, pt.y()-4, 8, 8) for pt, _ in markers] if compact else []
        for pt, k in markers:
            if k.warp:
                disk(p, pt, 3 if compact else 4, "#6abcdc")
                continue
            active = (self.editing and k in self.shape.selection) or k is hovered
            selected = k.line and self.selected and k.line == self.selected.line
            if compact and active:
                p.setPen(QPen(QColor("#a6f1f7"), 1, Qt.DashLine))
                p.drawLine(QPointF(pt.x(), box.top()), QPointF(pt.x(), box.bottom()))
            if origin and k is self.shape.active:
                old = QPointF(pt.x(), box.bottom() - (origin.y - lo) * box.height() / (hi - lo))
                p.setPen(QPen(QColor("#ffdc87"), 1.6, Qt.DashLine))
                p.drawLine(old, pt)
                disk(p, old, 7, "#8affd18a")
            disk(
                p,
                pt,
                6 if active or selected else 3.5 if compact and k.vertex else 5,
                "#ffffff" if active or selected else "#122f38",
            )
            disk(p, pt, 2.5 if compact and k.vertex and not active else 4,
                 "#ffa448" if k.vertex or active else "#79e6c8")
            if self.editing or k.line:
                self.hit_items.append((pt, k, "height"))
            if k.line:
                p.setPen(QColor("#f4fffd"))
                text = str(order[k.line])
                width = p.fontMetrics().horizontalAdvance(text) + 4
                for off in (-15, 15, -32, 32):
                    label = QRectF(pt.x() - width / 2, pt.y() + off - 8, width, 16)
                    if (not compact or label.top() >= box.top()-4) and label.bottom() <= box.bottom() + 5 and not any(
                        label.intersects(old) for old in itertools.chain(labels, reserved)
                    ):
                        break
                else:
                    if compact and not (active or selected):
                        continue
                labels.append(label)
                p.drawText(label, Qt.AlignCenter, text)
        p.restore()
        if self.editing and self.shape.active:
            p.setPen(QColor("#ffd18a"))
            p.drawText(
                QRectF(85, 1 if compact else 4, self.width() - 100, 22),
                Qt.AlignRight | Qt.AlignVCenter,
                f"当前高度 {self.shape.active.y:.2f} m"
                + (f"  ·  高差 {self.shape.active.y - origin.y:+.2f} m" if origin else ""),
            )
