"""Build editable task routes and the run log map from the same route libraries as the worker."""

import json
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import date
from types import SimpleNamespace

from PySide6.QtCore import QSignalBlocker, QTimer
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

import daily_chests
import chest_routes
import chests
import route_preview
import safe_route
import sweep
import task_paths
import tasks
import tracker
from chart import Chart
from dialog_style import dialog_parent
from mixed_sweep import Stop, sections
from model import DATA, WORLDS, Spot, located, target, transfer_nodes
from system_path import Shape
from theme import LOG_PAGE


@dataclass
class Leg:
    stop: Stop
    node: object
    points: list
    transit_to: tuple | None = None
    automatic: bool = False
    source: object = None


def ordinary(host, item, plan, world, *, mixed=False):
    w, mode, pet, key = item
    nodes = host.pools[w]
    frame = host.kibo.by_world.get(world)
    spots = [located(target(i, host.catalog), frame) for i in plan["sweep"]]
    route = sweep.resolve(plan["drawing"], spots)
    ids = plan["transfers"] or [plan["origin"]]
    origins = {s.line: nodes[n] for s, n in zip(spots, ids) if n}
    entry = host.book[w, mode][pet]
    ignored = entry.ignored
    form = None if plan["family"] else pet
    excluded = sweep.excluded_lines(entry.spots, form, ignored) if key is not None else set()
    shape = None
    tracks = {}
    if plan["system"]:
        shape = Shape(w, pet, mode, spots, origins)
    elif plan["recorded"]:
        data = tasks.library(w, mode, pet).records[key]["data"]
        _, tracks, _ = sweep.decode_user(data, spots, excluded)
    if shape and shape.error:
        raise ValueError(shape.error)
    detours = None
    if plan["avoid_boss"]:
        detours = safe_route.preview(route, origins, tracks, shape, include_boss=plan["include_boss"])
    paths = sections(route, origins, tracks, shape, detours=detours)
    automatic = key is None and (not shape or shape.automatic)
    if not mixed and key is not None:
        data = tasks.library(w, mode, pet).records[key]["data"]
        if plan["recorded"]:
            _, raw, transfers = sweep.decode_user(data, spots, excluded, raw=True)
            shape = sweep.recording_shape(spots, raw, transfers, data)
        else:
            raw = {line: SimpleNamespace(points=pts) for line, pts in sections(route, origins, {}).items()}
            shape = sweep.recording_shape(spots, raw, ids, {"schema": 3})
    return [
        Leg(
            Stop("奇波扫荡", s, s.line, form, plan["avoid_boss"]),
            origins.get(s.line),
            paths[s.line],
            automatic=automatic and (not shape or not shape.changed(shape.edges[i])),
            source=None if mixed else (item, shape),
        )
        for i, s in enumerate(spots)
        if not sweep.member_ids(s, form) <= ignored
    ]


def chest_board(host, world):
    page = host.chest_page
    history = chests.Daily().read()
    active, claimed = daily_chests.cached(world)
    if page and (active is None or page.running):
        active = page.by_world.get(world, {})
        claimed = getattr(page, "collected", {})
    history.update(claimed)
    return daily_chests.Board(world, chests.remaining(active or {}, history), history)


def chest_legs(host, world, *, mixed=False, boards=None):
    board = chest_board(host, world)
    avoid = host.boss_settings.avoid
    pending = {b.id:b for b in board.active.values()}
    pending.update(board.extra)
    legs = board.route(avoid)
    if boards is not None:
        boards.append(board)
    result = []
    previous = None
    for leg in legs:
        p = leg.spot
        node = board.nodes.get(leg.node)
        path = leg.recording.points if leg.recording else [node or previous, p]
        result.append(Leg(Stop("野生宝箱", p, p.line, pending[p.line], avoid), node, path,
                          automatic=not getattr(leg.recording, "edited", False)))
        previous = p
    return result


def special_legs(host, items, world, *, mixed=False):
    frame = host.kibo.by_world.get(world) or host.kibo.display.get(world)
    if not frame:
        raise ValueError("等待特殊奇波数据")
    plans = tasks.capture_routes(host, world, items, mixed=mixed)
    nodes = host.pools[world]
    result = []
    for plan, index, station in tracker.special_stations(world, plans, host.catalog, frame, set()):
        first, _ = tracker.capture_leg(plan, index)
        route = sweep.resolve(plan["drawing"], [target(i, host.catalog) for i in plan["sweep"]])
        spots = [s for s in route if isinstance(s, Spot)]
        origins = {s.line: nodes[n] for s, n in zip(spots, plan["transfers"] or [plan["origin"]]) if n}
        mode = tasks.book.FAMILY if plan["family"] else tasks.book.NAME
        shape = Shape(world, plan["pet"], mode, spots, origins) if plan["system"] else None
        tracks = {}
        if plan["recorded"]:
            data = tasks.library(world, mode, plan["pet"]).records[plan["recorded"]]["data"]
            entry = host.book[world, mode][plan["pet"]]
            excluded = sweep.excluded_lines(entry.spots, None if plan["family"] else plan["pet"], entry.ignored)
            _, tracks, _ = sweep.decode_user(data, spots, excluded)
        detours = (
            safe_route.preview(route, origins, tracks, shape, include_boss=plan["include_boss"])
            if plan["avoid_boss"]
            else None
        )
        paths = sections(route, origins, tracks, shape, detours=detours)
        dest = Stop("特殊奇波捕捉", station, station.object_id, None, plan["avoid_boss"])
        # The worker may still need the bends of a skipped approach. Draw
        # them without recreating a clickable stop for the ignored point.
        pending = []
        node = origins.get(spots[first].line)
        for i in range(first, index + 1):
            s = spots[i]
            pending.extend(paths[s.line][1:] if pending else paths[s.line])
            if i != index and s.line in plan.get("ignored_stops", ()):
                continue
            stop = dest if i == index else Stop(dest.kind, s, s.object_id, None, dest.avoid)
            # Retain any required waypoints across a skipped station.
            automatic = bool(shape and shape.automatic and not shape.changed(shape.edges[i])
                             and len(pending) == len(paths[s.line]))
            result.append(Leg(stop, node, pending, None if i == index else dest.key,
                              automatic=automatic))
            node, pending = None, []
    return result


def schedule(host, items, world, *, mixed=False, boards=None):
    groups, notes = [], []
    for item in items:
        w, mode, _, config = item
        try:
            if mode == tasks.CHESTS:
                legs = chest_legs(host, world, mixed=mixed, boards=boards)
            elif mode == tasks.SPECIAL:
                legs = special_legs(host, items, world, mixed=mixed)
            elif mode == tasks.SCAN:
                done = (
                    tracker.scanned_nodes(DATA / "map-scan-daily.json", date.today().isoformat())
                    if config == "daily"
                    else set()
                )
                legs = []
                for n in tracker.scan_order(transfer_nodes(world).values()):
                    if (world, n.id) not in done:
                        p = Spot(world, 0, n.name, "扫图", n.id, n.x, n.y, n.z)
                        legs.append(Leg(Stop("一键扫图", p, n.id, None, False), n, [n, p]))
            elif w == world and not tasks.all_ignored(host, item):
                legs = ordinary(host, item, tasks.resolve_task(host, item, mixed=mixed), world, mixed=mixed)
            else:
                continue
            if legs:
                groups.append(legs)
        except (ValueError, KeyError, OSError, IndexError, TypeError) as exc:
            notes.append(str(exc))
    return groups, notes


def render(chart, groups, radius, edits=None, pins=None, nodes=None, *, single=False):
    from chest_page import chest_icon
    from icons import portrait, transfer_icon
    from route_view import display_legs

    chart.overview = []
    chart.leg_parts = []
    chart.is_mixed = bool(radius)
    chart.landing_paths = {}
    chart.route, chart.transfers, chart.nodes = [], {}, dict(nodes or transfer_nodes(chart.world))
    chart.selected = chart.node = None
    chart.tracks, chart.detours, chart.shape = {}, {}, None
    chart.ignored, chart.inactive, chart.dim_paths, chart.chest_numbers = set(), set(), [], {}
    labels = {}
    links = list(task_paths.layout(groups, radius, pins, single=single, nodes=nodes, edits=edits))
    chart.links = links
    chart.air_legs = {i for i, link in enumerate(links) if link.generated}
    chart.originals = {}
    if not radius:
        sources = {id(leg.stop): (i, leg.source) for i, group in enumerate(groups) for leg in group}
        for i, link in enumerate(links, 1):
            if id(link.stop) in sources:
                chart.originals[i] = sources[id(link.stop)]
    if links:
        chart.shape = task_paths.shape_for(chart.world, links, edits or {}, nodes, single=single)
        if radius:
            owners = {id(leg.stop): i for i, group in enumerate(groups) for leg in group}
            chart.shape.mix_owners = {i: owners[id(link.stop)] for i, link in enumerate(links, 1)}
            chart.shape.mixed_stations = {i for i, link in enumerate(links, 1) if link.mixed}
        mixed = chart.shape.mixed_knots()
        for i, (link, edge) in enumerate(zip(links, chart.shape.edges), 1):
            chart.route.append(replace(link.stop.point, line=i))
            labels[i] = link.stop
            node = (nodes or {}).get(chart.shape.source_id(edge), link.node) if edge.transfer else None
            if node:
                chart.transfers[i] = node
                chart.nodes[node.id] = node
            original = None if chart.shape.changed(edge) else link.points
            parts = list(display_legs(edge, bool(node), original))
            chart.leg_parts.append(parts)
            for points, transfer in parts:
                chart.overview.append((points, transfer, edge.knots[-1] in mixed))

    def icon(p):
        if p.pet:
            return portrait(p.pet)
        return transfer_icon(False) if p.kind == "扫图" else chest_icon(p.kind)

    chart.marker_image = icon
    chart.spots = chart.route.copy()
    order = task_paths.visit_order(links, chart.shape)
    chart.route = [chart.spots[i] for i in order]
    chart.visit_numbers = {index: i for i, index in enumerate(order, 1)}
    chart.labels = labels
    chart.redraw()
    return sum(link.key.split(":")[1] != task_paths.tag(link.stop) for link in links)


def bind_originals(chart, shape):
    """Edit the real control points, never the sampled detours shown in preview."""
    native = {}
    for i, (owner, source) in chart.originals.items():
        shape.route_owners[i] = owner
        if not source or not source[1]:
            continue
        item, template = source
        if owner not in native:
            native[owner] = item, template, deepcopy(template.edges)
        edges = native[owner][2]
        line = chart.links[i - 1].stop.ident
        original = next((e for e in edges if e.knots[-1].line == line), None)
        if original is None:
            continue
        edge = shape.edges[i - 1]
        # Remap only after all original IDs have been resolved.
        edge.knots = original.knots
        edge.transfer = original.transfer
        edge.rebuild()
    for i, edge in enumerate(shape.edges, 1):
        edge.knots[-1].line = i
    shape.saved_geometry = shape.geometry()
    shape.refresh_pads()
    chart.original_edges = deepcopy(shape.edges)


def save_originals(host, chart, shape):
    """Translate overview line numbers back to each source's stable station IDs."""
    shape.apply_lines()
    shape.validate()
    groups = {}
    for i, (owner, source) in chart.originals.items():
        groups.setdefault(owner, []).append(i)
    changes = []

    def signature(e):
        return e.transfer, e.knots[0].line, [k.geometry() for k in e.knots]

    for indices in groups.values():
        if all(signature(shape.edges[i - 1]) == signature(chart.original_edges[i - 1]) for i in indices):
            continue
        source = chart.originals[indices[0]][1]
        if not source or not source[1]:
            raise ValueError("该任务没有可写入的原路径，请撤销这部分修改")
        item, template = source
        local = template.draft()
        ids = {i: chart.links[i - 1].stop.ident for i in indices}
        incoming = deepcopy([shape.edges[i - 1] for i in indices])
        lookup = {e.knots[-1].line: e for e in local.edges}
        rewired = False
        for i, edge in zip(indices, incoming):
            original = lookup[ids[i]]
            before = chart.original_edges[i - 1]
            rewired |= (
                edge.transfer != before.transfer
                or edge.knots[0].line != before.knots[0].line
                or (edge.transfer and edge.knots[0].geometry()[:3] != before.knots[0].geometry()[:3])
            )
            original.knots, original.transfer = edge.knots, edge.transfer
            original.rebuild()
        for k in {k for e in incoming for k in e.knots if k.line is not None}:
            k.line = ids[k.line]
        local.validate()
        if item is None:
            if rewired or any(local.original_position(e.knots[-1]) for e in local.edges):
                raise ValueError("宝箱原路线只支持调整途中顶点，请保留原点位和起点")
            changes.append(("chest", local, None, None))
            continue
        world, mode, pet, key = item
        lib = tasks.library(world, mode, pet)
        if (
            rewired
            or (key and not isinstance(lib.records[key]["data"], dict))
            or (key and lib.records[key]["data"].get("schema") not in (2, 3))
        ):
            if len(ids) != len(local.edges):
                raise ValueError("原路径含隐藏站点，无法改变站点顺序")
            data = task_paths.catalogue_document(local, pads=shape.pads)
            changes.append(("record", item, lib, data))
        elif key:
            changes.append(("record", item, lib, dict(lib.records[key]["data"], edits=local.edits())))
        else:
            local.edits()
            changes.append(("system", local, None, None))
    for kind, destination, lib, data in changes:
        if kind == "system":
            destination.save()
        elif kind == "chest":
            chest_routes.save_geometry(destination)
        else:
            key = destination[3]
            if key:
                lib.commit({**lib.records, key: dict(lib.records[key], data=data)}, lib.selected)
            else:
                # Default route files hold geometry only. A changed traversal
                # uses the same portable user-route format as the catalogue.
                lib.save(lib.default_name(), data)
                host.tasks.items[host.tasks.items.index(destination)] = [*destination[:3], lib.selected]
    host.shapes.clear()
    host.tasks.dirty()


class Overview(QFrame):
    """A single map moves between task editing and the log without losing its viewport."""

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.enabled = False
        self.owner = self.page = 0
        self.feed = None
        self.chest_version = None
        self.context = None
        self.setObjectName("card")
        self.hide()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        bar = QHBoxLayout()
        layout.addLayout(bar)
        self.tabs = QButtonGroup(self)
        for world, title in WORLDS.items():
            tab = QPushButton(title)
            tab.setObjectName("region")
            tab.setCheckable(True)
            self.tabs.addButton(tab, world)
            bar.addWidget(tab)
        self.tabs.idClicked.connect(self.choose)
        self.tabs.button(100).setChecked(True)
        self.game_cache = {}
        self.preview_check = QCheckBox("游戏内显示路径")
        bar.addWidget(self.preview_check)
        self.terrain_check = QCheckBox("自动避障")
        bar.addWidget(self.terrain_check)
        self.regenerate_button = QPushButton("重新生成")
        self.regenerate_button.clicked.connect(lambda: host.regenerate_path())
        bar.addWidget(self.regenerate_button)
        self.generate_button = QPushButton("生成绕行")
        self.generate_button.clicked.connect(lambda: host.generate_detour(schedule=True))
        self.generate_button.hide()
        bar.addWidget(self.generate_button)
        bar.addStretch()
        self.profile = QPushButton("放大高度")
        self.profile.clicked.connect(self.change_view)
        bar.addWidget(self.profile)
        self.pen = QPushButton("编辑路径")
        self.pen.clicked.connect(self.begin_edit)
        self.expand = QPushButton("放大")
        bar.addWidget(self.expand)
        self.mixing = QFrame()
        self.mix_tools = QHBoxLayout(self.mixing)
        self.mix_tools.setContentsMargins(0, 0, 0, 0)
        self.mix_tools.addStretch()
        self.mix_tools.addWidget(self.pen)
        layout.addWidget(self.mixing)
        self.mixing.hide()
        self.chart = Chart()
        self.chart.labels = {}
        self.chart.picked.connect(self.select)
        self.chart.edited.connect(self.changed)
        self.expand.clicked.connect(self.chart.enlarge)
        layout.addWidget(self.chart.combined(), 1)
        self.controls = QFrame()
        tools = QHBoxLayout(self.controls)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(4)
        self.commands = {}
        for text, action in [
            ("顶点编辑", "mode"),
            ("线编辑", "wire"),
            ("撤销", "undo"),
            ("删点", "delete"),
            ("重置", "reset"),
            ("取消", "cancel"),
            ("保存路径", "save"),
        ]:
            b = QPushButton(text)
            if action in ("mode", "wire"):
                b.setCheckable(True)
                b.setStyleSheet(
                    "QPushButton {padding:6px 5px} QPushButton:checked {background:#1666c5;color:white}"
                )
            b.clicked.connect(lambda checked=False, cmd=action: self.command(cmd))
            tools.addWidget(b)
            self.commands[action] = b
        self.commands["save"].setShortcut(QKeySequence.Save)
        self.controls.hide()
        layout.addWidget(self.controls)
        self.status = QLabel()
        self.status.setObjectName("hint")
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(0)
        footer = QHBoxLayout()
        footer.addWidget(self.status, 1)
        self.ignore_button = self.chart.point_button = QPushButton("忽略此点位")
        self.ignore_button.setObjectName("soft")
        self.status.setMinimumHeight(self.ignore_button.sizeHint().height())
        self.ignore_button.hide()
        self.ignore_button.clicked.connect(self.offer_ignore)
        footer.addWidget(self.ignore_button)
        layout.addLayout(footer)
        self.delay = QTimer(self)
        self.delay.setSingleShot(True)
        self.delay.setInterval(150)
        self.delay.timeout.connect(self.refresh)

    def change_view(self):
        self.chart.set_profile(not self.chart.profile)
        self.profile.setText("上下联动" if self.chart.profile else "放大高度")
        self.changed()

    def begin_edit(self):
        t = self.host.tasks
        if self.page != 2 or not t or t.active or self.chart.editing:
            return
        t.edit_task()
        self.original_edit = not t.mixed.isChecked()
        self.delay.stop()
        self.refresh()
        if not self.chart.shape:
            self.status.setText("请先添加任务，或切换到有路线的地图")
            return
        self.chart.shape = self.chart.shape.draft()
        self.chart.nodes = self.host.pools[self.chart.world]
        if self.original_edit:
            bind_originals(self.chart, self.chart.shape)
        self.commands["save"].setText("保存原路径" if self.original_edit else "保存路径")
        self.chart.overview = None
        self.chart.editing = True
        self.chart.set_profile(self.chart.profile)
        self.controls.show()
        self.terrain_check.show()
        self.generate_button.show()
        self.mixing.hide()
        t.sidebar.setEnabled(False)
        for b in self.tabs.buttons():
            b.setEnabled(False)
        self.chart.setFocus()
        self.changed()

    def changed(self):
        if self.chart.editing:
            self.game_cache.clear()
            self.host.queue_preview()
            shape = self.chart.shape
            self.chart.sync_visit_order()
            active = shape.active
            if (not active or not active.line or shape.drawing or not self.chart.selected
                    or self.chart.selected.line != active.line):
                self.chart.selected = None
            self.update_ignore_button()
            self.commands["undo"].setEnabled(bool(shape.history))
            self.commands["delete"].setEnabled(
                any(k.vertex for k in shape.selection)
            )
            for name in ("mode", "wire"):
                self.commands[name].setVisible(not self.chart.profile)
                self.commands[name].setChecked(shape.drawing == (name == "wire"))
            self.commands["save"].setEnabled(shape.modified() or bool(shape.vertices))
            self.status.setText(
                "上下拖动或双击输入高度 · Ctrl+Z 撤销"
                if self.chart.profile
                else (
                    shape.notice
                    or (
                        "单线模式 · 先删线再连接两端"
                        if shape.single
                        else "点线删除 · 依次点击两个端点连线 · 点空白取消"
                    )
                )
                if shape.drawing
                else "单击加点 · 拖空白框选 · 退格键删点 · Ctrl+Z 撤销"
            )
            if self.selected_kibo():
                self.status.setText(self.chart.selected.title)
            note, checking = self.host.terrain.observe(
                self.chart, self.host.frame, self.terrain_check.isChecked()
            )
            if note:
                self.status.setText(note)
            if checking:
                self.commands["save"].setEnabled(False)
            self.generate_button.setEnabled(not checking)
        self.chart.redraw()

    def command(self, action):
        if not self.chart.editing:
            return
        shape = self.chart.shape
        if action in ("mode", "wire"):
            shape.drawing = action == "wire"
            self.chart.set_profile(False)
            shape.clear_pick()
            self.changed()
            return
        if action in ("undo", "delete", "reset"):
            getattr(shape, action)()
            self.changed()
            return
        t = self.host.tasks
        if action == "save" and self.host.terrain.busy(self.chart, self.host.frame):
            self.status.setText("正在检查地形，请在自动修正完成后保存。")
            return
        if action == "save" and self.original_edit:
            try:
                save_originals(self.host, self.chart, shape)
                if t.name.text().strip() and not t.save():
                    self.status.setText(t.status.text())
                    return
            except (ValueError, OSError, KeyError) as exc:
                self.chart.redraw()
                self.status.setText(str(exc))
                return
        elif action == "save":
            try:
                updated = task_paths.save_links(self.chart.links, shape, t.path_edits)
            except ValueError as exc:
                self.chart.redraw()
                self.status.setText(str(exc))
                return
            previous, t.path_edits = t.path_edits, updated
            old_pins = t.pins
            owners = set(map(task_paths.base_key, task_paths.related(updated, updated, backwards=True)))
            t.pins = {k: v for k, v in t.pins.items() if k in owners}
            if not t.name.text().strip():
                t.dirty()
                t.status.setText("路径已加入草稿，请填写名称并保存任务")
            elif not t.save():
                t.path_edits = previous
                t.pins = old_pins
                self.status.setText(t.status.text())
                return
        if action == "save" and (warning := self.host.terrain.saved(self.chart)):
            t.status.setText(warning)
        self.host.terrain.close()
        self.chart.editing = False
        self.chart.set_profile(self.chart.profile)
        self.controls.hide()
        self.generate_button.hide()
        self.terrain_check.show()
        self.mixing.show()
        t.sidebar.setEnabled(True)
        for b in self.tabs.buttons():
            b.setEnabled(True)
        self.refresh()

    def can_leave(self):
        if not self.chart.editing:
            return True
        if self.chart.shape.modified():
            choice = QMessageBox.question(
                dialog_parent(self),
                "路径尚未保存",
                "保存原路径修改吗？" if self.original_edit else "保存当前混合路径及任务修改吗？",
                QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
                QMessageBox.Cancel,
            )
            if choice == QMessageBox.Cancel:
                return False
            if choice == QMessageBox.Save:
                self.command("save")
                return not self.chart.editing
        self.command("cancel")
        return True

    def can_ignore(self):
        host, t = self.host, self.host.tasks
        return (
            self.page == self.owner == 2 and t is not None
            and t.sidebar.currentWidget() is t.panel and t.pages.currentWidget() is t.main
            and not (t.active or host.worker or host.chart.editing)
            and host.draft is None
        )

    def selected_kibo(self):
        chart = self.chart
        if not self.can_ignore() or chart.selected is None:
            return None
        stop = chart.labels.get(chart.selected.line)
        if stop and stop.kind in ("奇波扫荡", "特殊奇波捕捉"):
            return stop

    def clear_selection(self):
        self.chart.selected = None
        self.update_ignore_button()
        self.chart.redraw()

    def update_ignore_button(self):
        visible = self.selected_kibo() is not None
        self.ignore_button.setVisible(visible)
        if self.chart.expanded:
            self.chart.expanded.point_button.setVisible(visible)

    def offer_ignore(self):
        stop = self.selected_kibo()
        if stop is None:
            return
        number = self.chart.visit_numbers[self.chart.spots.index(self.chart.selected)]
        host = self.host
        # Rendered lines are sequential display IDs. The original Stop retains
        # the catalogue identity even after mixed-route sorting and rewiring.
        point = stop.point
        form = stop.data if stop.kind == "奇波扫荡" else None
        mode = tasks.book.NAME if form is not None else tasks.book.FAMILY
        pet = form if form is not None else point.chain[-1]
        scope = point.world, mode, pet
        entry = host.book[point.world, mode].get(pet)
        if not entry:
            return
        name = tasks.book.title(pet, mode)
        title = f"{point.title} · 第 {number} 站"
        parent = dialog_parent(self.chart.expanded or self)
        box = QMessageBox(parent)
        box.setWindowTitle("忽略奇波点位")
        box.setText(f"忽略「{title}」？")
        box.setInformativeText(
            f"此点位将从{WORLDS[point.world]}的「{name}」路线中移除，"
            "相关任务会重新规划路线。可在奇波扫荡中取消忽略。"
        )
        confirm = box.addButton("确认忽略", QMessageBox.AcceptRole)
        cancel = box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        accepted = box.clickedButton() == confirm
        box.deleteLater()
        if not accepted or not self.can_ignore():
            return
        editing = self.chart.editing
        if editing and not self.can_leave():
            return
        try:
            host.update_ignored(scope, [point], True)
        except (OSError, RuntimeError, ValueError) as exc:
            QMessageBox.warning(parent, "未更改忽略设置", str(exc))
            return
        self.delay.stop()
        self.clear_selection()
        self.refresh()
        if editing and self.chart.shape:
            self.begin_edit()
        self.status.setText(f"已忽略 {title} · 可在奇波扫荡的「{name}」中恢复")

    def select(self, i):
        if 0 <= i < len(self.chart.spots):
            spot = self.chart.spots[i]
            self.chart.selected = spot
            self.update_ignore_button()
            if not self.chart.editing:
                self.chart.center_on(spot)
            if spot.line < 0 and spot.line in self.chart.chest_numbers:
                status = "已领取" if spot.line in self.chart.ignored else "未刷新"
                self.status.setText(f"宝箱 {self.chart.chest_numbers[spot.line]} · {status}")
                self.chart.redraw()
                return
            stop = self.chart.labels.get(spot.line)
            label = f"第 {self.chart.visit_numbers[i]} 站 · {stop.kind if stop else '扫荡'} · {spot.title if spot.pet else spot.name}"
            if self.chart.editing and self.chart.shape.drawing and self.chart.shape.pending:
                label = f"{spot.title} · {self.chart.shape.notice}"
            self.status.setText(label)
            self.chart.redraw()

    def choose(self, world):
        self.tabs.button(world).setChecked(True)
        self.chart.set_world(world)
        self.chart.fit_pending = True
        self.refresh()

    def toggle(self, enabled):
        self.enabled = enabled
        self.attach(self.host.stack.currentIndex())

    def attach(self, page):
        self.page = page
        self.update_ignore_button()
        self.game_cache.clear()
        self.regenerate_button.setVisible(page == 2 and not self.chart.editing)
        self.preview_check.setVisible(page == 2)
        self.terrain_check.setVisible(page == 2)
        host = self.host
        if page == 2:
            self.owner = 2
            t = host.tasks
            if self.mix_tools.indexOf(t.mixed) < 0:
                self.mix_tools.insertWidget(0, t.mixed)
                self.mix_tools.insertWidget(1, t.radius)
                self.mix_tools.insertWidget(2, t.radius_unit)
                t.sidebar.currentChanged.connect(self.clear_selection)
                t.pages.currentChanged.connect(self.clear_selection)
                t.mixed.clicked.connect(t.edit_task)
                t.radius.valueChanged.connect(lambda: t.edit_task() if not t.loading else None)
            self.mixing.setEnabled(not t.active)
        self.mixing.setVisible(page == 2 and not self.chart.editing)
        visible = page == 2 or (page == LOG_PAGE and self.enabled)
        button = host.run_log.map_toggle
        with QSignalBlocker(button):
            button.setChecked(self.enabled)
        button.setText("隐藏俯视图" if self.enabled else "显示俯视图")
        if not visible:
            self.hide()
            self.close_feed()
            self.delay.stop()
            return
        panel = host.tasks if page == 2 else host.run_log
        if panel.body.indexOf(self) < 0:
            panel.body.addWidget(self, 5)
        self.show()
        if self.context is None:
            world = host.world
            if self.owner == 2 and host.tasks:
                world = next((t[0] for t in host.tasks.items if t[0] in WORLDS), world)
            self.chart.set_world(world)
            self.tabs.button(world).setChecked(True)
        self.delay.stop()
        self.refresh()

    def close_feed(self):
        if self.feed:
            self.feed.__exit__(None, None, None)
            self.feed = None

    def game_preview(self, world):
        if world not in self.game_cache:
            if self.chart.editing and self.chart.world == world:
                chart = self.chart
            else:
                host, t = self.host, self.host.tasks
                radius = t.radius.value() if t.mixed.isChecked() else None
                groups, _ = schedule(host, t.items, world, mixed=bool(radius))
                chart = SimpleNamespace(world=world, redraw=lambda: None)
                edits, pins = tasks.active_paths(host, t.items, t.path_edits, t.pins) if radius else (None, None)
                render(chart, groups, radius, edits, pins, host.pools[world], single=bool(radius))
            self.game_cache[world] = route_preview.schedule_geometry(chart)
        return self.game_cache[world]

    def queue(self):
        self.game_cache.clear()
        if self.page == 2 or (self.enabled and self.page == LOG_PAGE):
            self.delay.start()

    def observe(self, frame):
        if self.page not in (2, LOG_PAGE) or (self.isHidden() and not self.preview_check.isChecked()):
            return
        self.chart.hero = frame if frame and frame.world == self.chart.world else None
        self.chart.update()
        if self.chart.expanded:
            self.chart.expanded.hero = self.chart.hero
            self.chart.expanded.update()
        if self.owner != 2 or not self.host.tasks:
            return
        items = self.host.tasks.items
        if any(item[1] == tasks.CHESTS for item in items):
            if self.page == 2 and not self.host.tasks.active and frame and frame.mode == "play":
                try:
                    if not self.feed:
                        self.feed = chests.ChestFeed().__enter__()
                    self.feed.sample(frame)
                except (OSError, RuntimeError, ValueError):
                    self.close_feed()
            try:
                version = (DATA / "chest-overview.json").stat().st_mtime_ns
                if version != self.chest_version:
                    self.chest_version = version
                    self.queue()
            except OSError:
                pass
        else:
            self.close_feed()
        if frame and (frame.world == self.chart.world or self.preview_check.isChecked()) and any(item[1] == tasks.SPECIAL for item in items):
            key = (frame.world, frame.markers.copy(), frame.rarities.copy())
            if key != getattr(self, "rare_key", None):
                self.rare_key = key
                self.queue()

    def refresh(self):
        if self.chart.editing or self.isHidden() or self.page not in (2, LOG_PAGE):
            return
        host, chart = self.host, self.chart
        # Multiple task families share this map, so no single family is exempt.
        chart.avoid_boss = host.boss_settings.avoid
        chart.include_boss = False
        world = chart.world
        chart.hero = host.frame if host.frame and host.frame.world == world else None
        context = (
            self.owner,
            world,
            host.tasks.index if self.owner == 2 and host.tasks else None,
        )
        selected = self.selected_kibo() if context == self.context else None
        if context != self.context:
            self.context = context
            chart.fit_pending = True
        radius = None
        boards = []
        notes = []
        if self.owner == 2 and host.tasks:
            groups, notes = schedule(host, host.tasks.items, world, mixed=host.tasks.mixed.isChecked(), boards=boards)
            if host.tasks.mixed.isChecked():
                radius = host.tasks.radius.value()
        elif self.owner == 4:
            groups, notes = schedule(host, [[0, tasks.CHESTS, 0, None]], world, boards=boards)
        elif self.owner == 0 and host.chart.world == world:
            c = host.chart
            paths = sections(c.route, c.transfers, c.tracks, c.shape, detours=c.detours)
            groups = [
                [
                    Leg(
                        Stop("奇波扫荡", s, s.line, None, c.avoid_boss),
                        c.transfers.get(s.line),
                        paths.get(s.line, []),
                    )
                    for s in c.route
                    if isinstance(s, Spot)
                ]
            ]
        else:
            groups = []
        try:
            t = host.tasks
            edits, pins = tasks.active_paths(host, t.items, t.path_edits, t.pins) if radius else (None, None)
            count = render(
                chart,
                groups,
                radius,
                edits,
                pins,
                host.pools[world] if radius or self.page == 2 else None,
                single=bool(radius),
            )
            for board in boards:
                board.display(chart, (), overlay=True)
                if all(stop.kind == "野生宝箱" for stop in chart.labels.values()):
                    numbers = board.live_numbers()
                    chart.chest_numbers.update({line:numbers[stop.ident] for line,stop in chart.labels.items()})
                if radius:
                    chart.dim_paths.extend(e.points for e in board.shape.edges
                                           if e.knots[-1].line in board.used_global)
                chart.redraw()
        except (ValueError, KeyError, TypeError, IndexError, OverflowError, OSError) as exc:
            notes.append(str(exc))
            count = render(chart, [], None)
        if selected:
            for spot in chart.spots:
                stop = chart.labels.get(spot.line)
                if stop and stop.key == selected.key and stop.data == selected.data:
                    chart.selected = spot
                    chart.redraw()
                    break
        self.update_ignore_button()
        if self.owner == 2:
            self.game_cache.pop(world, None)
            if self.preview_check.isChecked():
                self.game_cache[world] = route_preview.schedule_geometry(chart)
                host.queue_preview()
        if self.page == 2:
            self.mixing.setEnabled(not host.tasks.active)
            self.pen.setEnabled(bool(chart.shape))
            self.pen.setToolTip(
                "编辑当前任务的路线，自动开启混合扫荡" if chart.shape else "请先添加任务或切换地图"
            )
        text = f"{len(chart.spots)} 处 · 虚线为传送后路线" if chart.spots else "当前地图暂无任务点位"
        if self.selected_kibo():
            i = chart.spots.index(chart.selected)
            text = f"第 {chart.visit_numbers[i]} 站 · {chart.selected.title}"
        elif self.can_ignore() and any(
            s.kind in ("奇波扫荡", "特殊奇波捕捉") for s in chart.labels.values()
        ):
            text += " · 选中奇波点位后可忽略"
        if radius:
            text += f" · {radius} 米内混合连接 {count} 处（粉色）"
        if notes:
            text += " · " + notes[0]
        self.status.setText(text)
        self.status.setToolTip("\n".join(notes) or text)
