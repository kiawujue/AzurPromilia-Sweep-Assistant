"""Automatic task routes and the run log map share the worker geometry."""

from dataclasses import dataclass, replace
from datetime import date
from types import SimpleNamespace

from PySide6.QtCore import QSignalBlocker, QTimer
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

import boss_sweep
import daily_chests
import chests
import eggs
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
    block: int = 0


def ordinary(host, item, plan, world, *, mixed=False):
    w, mode, pet, _ = item
    ignored = host.book[w, mode][pet].ignored
    nodes = host.pools[w]
    frame = host.kibo.by_world.get(world)
    spots = [located(target(i, host.catalog), frame) for i in plan["sweep"]]
    ids = plan["transfers"] or [plan["origin"]]
    origins = {s.line: nodes[n] for s, n in zip(spots, ids) if n}
    form = None if plan["family"] else pet
    paths = sections(spots, origins, {})
    return [
        Leg(
            Stop("奇波扫荡", s, s.line, form, True, plan.get("include_boss", False)),
            origins.get(s.line),
            paths[s.line],
            automatic=True,
        )
        for s in spots
        if not sweep.member_ids(s, form) <= ignored
    ]


def boss_legs(host, world, types):
    """One independent approach per visit, just like the quota-driven worker."""
    frame = getattr(host, "frame", None)
    nodes = transfer_nodes(world, getattr(frame, "nodes", None) if frame and frame.world == world else None)
    legs = []
    for boss in boss_sweep.selected(world, types):
        data = boss_sweep.quota(boss, frame)
        if data is not None and not data[0]:
            continue
        spot = boss_sweep.site(boss)
        node = nodes[boss_sweep.departure(spot, nodes)]
        # Keep the departure fixed. Other stops may be inserted on this
        # approach, but a mixed-family optimisation must not ban its arena.
        legs.append(Leg(Stop("BOSS 扫荡", spot, spot.line, boss, True, True), node, [node, spot]))
    return legs


def egg_legs(active, legs, nodes):
    out, previous = [], None
    for leg in legs:
        point, node = leg.spot, nodes.get(leg.node)
        out.append(Leg(Stop("奇波蛋扫荡", point, point.line, active[point.line], True),
                       node, [node or previous, point], automatic=True))
        previous = point
    return out


def chest_board(host, world):
    page = host.chest_page
    history = chests.Daily().read()
    active, claimed = daily_chests.cached(world)
    if page and (active is None or page.running):
        active = page.by_world.get(world, {})
        claimed = getattr(page, "collected", {})
    history.update(claimed)
    return daily_chests.Board(world, chests.remaining(active or {}, history), history,
                              avoid=host.boss_settings.avoid)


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
    view = getattr(host.kibo, "display", {}).get(world)
    frame = host.kibo.by_world.get(world) or view
    if not frame:
        raise ValueError("等待特殊奇波数据")
    # A one-frame marker can vanish from the live slice after the next warp.
    # Keep it for routing only, without replacing live masks or coordinates.
    hints = view.markers if view else {}
    queue = getattr(host, "tasks", None)
    if queue and queue.active and hasattr(queue, "task_started"):
        hints = queue.special_markers()[str(world)]
    hints = tracker.special_hints(hints, frame)
    plans = tasks.capture_routes(host, world, items, mixed=mixed)
    nodes = host.pools[world]
    result = []
    for plan, index, station in tracker.special_stations(world, plans, host.catalog, frame, set(), hints):
        first, _ = tracker.capture_leg(plan, index)
        route = sweep.resolve(plan["drawing"], [target(i, host.catalog) for i in plan["sweep"]])
        spots = [s for s in route if isinstance(s, Spot)]
        origins = {s.line: nodes[n] for s, n in zip(spots, plan["transfers"] or [plan["origin"]]) if n}
        mode = tasks.book.FAMILY if plan["family"] else tasks.book.NAME
        shape = None if mixed else Shape(world, plan["pet"], mode, spots, origins)
        tracks = {}
        detours = (
            safe_route.preview(route, origins, tracks, shape, include_boss=plan["include_boss"])
            if not mixed and plan["avoid_boss"]
            else None
        )
        paths = sections(spots if mixed else route, origins, tracks, shape, detours=detours)
        dest = Stop("特殊奇波捕捉", station, station.object_id, None, True, plan.get("include_boss", False))
        # The worker may still need the bends of a skipped approach. Draw
        # them without recreating a clickable stop for the ignored point.
        pending = []
        node = origins.get(spots[first].line)
        for i in range(first, index + 1):
            s = spots[i]
            pending.extend(paths[s.line][1:] if pending else paths[s.line])
            if i != index and s.line in plan.get("ignored_stops", ()):
                continue
            stop = dest if i == index else Stop(dest.kind, s, s.object_id, None, dest.avoid, dest.include_boss)
            # Retain any required waypoints across a skipped station.
            automatic = bool(shape and shape.automatic and not shape.changed(shape.edges[i])
                             and len(pending) == len(paths[s.line]))
            result.append(Leg(stop, node, pending, None if i == index else dest.key,
                              automatic=automatic))
            node, pending = None, []
    return result


def schedule(host, items, world, *, mixed=False, boards=None):
    groups, notes = [], []
    block = 0
    for item in items:
        w, mode, _, config = item
        if mode == tasks.IDLE:
            block += 1
            continue
        try:
            if mode == tasks.BOSS:
                legs = boss_legs(host, world, config)
            elif mode == tasks.EGGS:
                items_by_id = eggs.cached(world)
                if items_by_id is None:
                    notes.append("等待奇波蛋点位")
                    continue
                active = eggs.selected(items_by_id, config)
                legs = egg_legs(active, *eggs.route(world, active))
            elif mode == tasks.CHESTS:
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
                legs = ordinary(host, item, tasks.resolve_task(host, item, mixed=mixed, items=items), world, mixed=mixed)
            else:
                continue
            if legs:
                if block and mixed:
                    for leg in legs:
                        leg.block = block
                groups.append(legs)
        except (ValueError, KeyError, OSError, IndexError, TypeError, RuntimeError) as exc:
            notes.append(str(exc))
    return groups, notes


def render(chart, groups, radius, edits=None, pins=None, nodes=None, *, single=False):
    from chest_page import chest_icon
    from icons import portrait, transfer_icon
    from route_view import display_legs

    chart.overview = []
    chart.native_paths = {}
    chart.leg_parts = []
    chart.is_mixed = bool(radius)
    chart.mixed_keys = set()
    chart.landing_paths = {}
    chart.route, chart.transfers, chart.nodes = [], {}, dict(nodes or transfer_nodes(chart.world))
    chart.selected = chart.node = None
    chart.tracks, chart.detours, chart.shape = {}, {}, None
    chart.ignored, chart.inactive, chart.dim_paths, chart.chest_numbers = set(), set(), [], {}
    labels = {}
    links = list(task_paths.layout(groups, radius, single=single, nodes=nodes))
    chart.links = links
    chart.air_legs = {i for i, link in enumerate(links) if link.generated}
    if links:
        chart.shape = task_paths.shape_for(chart.world, links, {}, nodes, single=single)
        if radius:
            chart.shape.mix_points = {i: link.stop.point for i, link in enumerate(links, 1)}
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
            if edge.knots[-1] in mixed:
                chart.mixed_keys.add(f"s{i-1}")
            for points, transfer in parts:
                chart.overview.append((points, transfer, edge.knots[-1] in mixed))

    def icon(p):
        if p.kind.startswith("Egg"):
            from egg_page import egg_icon
            return egg_icon(p.kind)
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


class Overview(QFrame):
    """A single map moves between task editing and the log without losing its viewport."""

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.enabled = False
        self.owner = self.page = 0
        self.feed = None
        self.chest_version = None
        self.egg_feed = self.egg_version = None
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
        self.game_charts = {}
        self.preview_check = QCheckBox("游戏内显示路径")
        bar.addWidget(self.preview_check)
        bar.addStretch()
        self.chart = Chart(host.waypoint)
        bar.addWidget(self.chart.cache_button())
        self.expand = QPushButton("放大")
        bar.addWidget(self.expand)
        self.mixing = QFrame()
        self.mix_tools = QHBoxLayout(self.mixing)
        self.mix_tools.setContentsMargins(0, 0, 0, 0)
        self.mix_tools.addStretch()
        layout.addWidget(self.mixing)
        self.mixing.hide()
        host.waypoint.cleared.connect(self.clear_selection)
        self.chart.labels = {}
        self.chart.picked.connect(self.select)
        self.expand.clicked.connect(self.chart.enlarge)
        layout.addWidget(self.chart, 1)
        self.status = QLabel()
        self.summary_text = ""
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

    def can_leave(self):
        return True

    def can_ignore(self):
        host, t = self.host, self.host.tasks
        return (
            self.page == self.owner == 2 and t is not None
            and t.sidebar.currentWidget() is t.panel and t.pages.currentWidget() is t.main
            and not (t.active or host.worker or getattr(host, "run_owner", None) is not None)
        )

    def selected_kibo(self):
        chart = self.chart
        if not self.can_ignore() or chart.selected is None:
            return None
        stop = chart.labels.get(chart.selected.line)
        if stop and stop.kind in ("奇波扫荡", "特殊奇波捕捉"):
            return stop

    def clear_selection(self):
        if self.chart.selected is not None:
            self.status.setText(self.summary_text)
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
        try:
            host.update_ignored(scope, [point], True)
        except (OSError, RuntimeError, ValueError) as exc:
            QMessageBox.warning(parent, "未更改忽略设置", str(exc))
            return
        self.delay.stop()
        self.clear_selection()
        self.refresh()
        self.status.setText(f"已忽略 {title} · 可在奇波扫荡的「{name}」中恢复")

    def select(self, i):
        if 0 <= i < len(self.chart.spots):
            spot = self.chart.spots[i]
            self.chart.selected = spot
            self.update_ignore_button()
            self.chart.center_on(spot)
            if spot.line < 0 and spot.kind in chests.TARGET_KINDS:
                status = "已领取" if spot.line in self.chart.ignored else "未刷新"
                self.status.setText(f"{spot.name} · {status}")
                self.chart.redraw()
                return
            stop = self.chart.labels.get(spot.line)
            label = f"第 {self.chart.visit_numbers[i]} 站 · {stop.kind if stop else '扫荡'} · {spot.title if spot.pet else spot.name}"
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
        running = getattr(self.host, "run_owner", None)
        if running is not None:
            self.owner = running
        self.update_ignore_button()
        self.game_cache.clear()
        self.preview_check.setVisible(page == 2)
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
        self.mixing.setVisible(page == 2)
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
            if self.owner == 8 and host.boss_page:
                world = host.boss_page.world
            if self.owner == 2 and host.tasks:
                world = next((t[0] for t in host.tasks.items if t[0] in WORLDS), world)
            self.chart.set_world(world)
            self.tabs.button(world).setChecked(True)
        self.delay.stop()
        self.refresh()

    def close_feed(self):
        if self.egg_feed:
            self.egg_feed.__exit__(None, None, None)
            self.egg_feed = None
        self.close_chest_feed()

    def close_chest_feed(self):
        if self.feed:
            self.feed.__exit__(None, None, None)
            self.feed = None

    def game_preview(self, world):
        if world not in self.game_cache:
            host, t = self.host, self.host.tasks
            radius = t.radius.value() if t.mixed.isChecked() else None
            groups, _ = schedule(host, t.execution_items, world, mixed=bool(radius))
            chart = SimpleNamespace(world=world, redraw=lambda: None)
            render(chart, groups, radius, nodes=host.pools[world], single=bool(radius))
            self.game_charts[world] = chart
            self.game_cache[world] = route_preview.schedule_geometry(chart)
        return self.game_cache[world]

    def queue(self):
        self.game_cache.clear()
        if self.page == 2 or (self.enabled and self.page == LOG_PAGE):
            self.delay.start()

    def observe(self, frame):
        queue = getattr(self.host, "tasks", None)
        if (queue and frame and frame.world in WORLDS and frame.groups_ready
                and any(item[1] == tasks.SPECIAL for item in queue.items)):
            view = self.host.kibo.display.get(frame.world)
            markers = view.markers if view else frame.markers
            version = None
            if queue.active:
                try:
                    version = queue.file.with_name("special-routes.json").stat().st_mtime_ns
                except OSError:
                    pass
            key = (frame.world, version, markers.copy(),
                   {obj: (view.groups.get(obj), view.born.get(obj)) for obj in markers} if view else {})
            if key != getattr(self, "rare_key", None):
                self.rare_key = key
                self.queue()
        if self.page not in (2, LOG_PAGE) or (self.isHidden() and not self.preview_check.isChecked()):
            return
        self.chart.hero = frame if frame and frame.world == self.chart.world else None
        self.chart.update()
        if self.chart.expanded:
            self.chart.expanded.hero = self.chart.hero
            self.chart.expanded.update()
        if getattr(self.host, "run_owner", None) not in (None, 2):
            return
        if self.owner != 2 or not self.host.tasks:
            return
        items = self.host.tasks.items
        types = next((i[3] for i in items if i[1] == tasks.BOSS), ())
        if types and frame and frame.world in WORLDS:
            key = frame.world, tuple((b, boss_sweep.quota(b, frame)) for b in boss_sweep.selected(frame.world, types))
            if key != getattr(self, "boss_key", None):
                self.boss_key = key
                self.queue()
        if any(item[1] == tasks.CHESTS for item in items):
            if self.page == 2 and not self.host.tasks.active and frame and frame.mode == "play":
                try:
                    if not self.feed:
                        self.feed = chests.ChestFeed().__enter__()
                    self.feed.sample(frame)
                except (OSError, RuntimeError, ValueError):
                    self.close_chest_feed()
            try:
                version = (DATA / "chest-overview.json").stat().st_mtime_ns
                if version != self.chest_version:
                    self.chest_version = version
                    self.queue()
            except OSError:
                pass
        else:
            self.close_chest_feed()
        need_eggs = any(item[1] == tasks.EGGS for item in items)
        preview_eggs = (need_eggs and self.page == 2 and not self.host.tasks.active
                       and frame and frame.mode == "play" and frame.world in WORLDS)
        if preview_eggs:
            try:
                if not self.egg_feed:
                    self.egg_feed = eggs.EggFeed().__enter__()
                self.egg_feed.sample(frame)
            except (OSError, RuntimeError, ValueError):
                if self.egg_feed:
                    self.egg_feed.__exit__(None, None, None)
                    self.egg_feed = None
        elif self.egg_feed:
            self.egg_feed.__exit__(None, None, None)
            self.egg_feed = None
        if need_eggs:
            try:
                version = eggs.OVERVIEW.stat().st_mtime_ns
                if version != self.egg_version:
                    self.egg_version = version
                    self.queue()
            except OSError:
                pass

    def refresh(self):
        if self.isHidden() or self.page not in (2, LOG_PAGE):
            return
        host, chart = self.host, self.chart
        # Multiple task families share this map, so no single family is exempt.
        chart.avoid_boss = host.boss_settings.avoid
        chart.include_boss = False
        world = chart.world
        boss_types = ()
        if self.owner == 8 and host.boss_page:
            boss_types = host.boss_page.types()
        if self.owner == 2 and host.tasks:
            boss_types = next((i[3] for i in host.tasks.items if i[1] == tasks.BOSS), ())
        chart.boss_filter = None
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
            groups, notes = schedule(host, host.tasks.execution_items, world,
                                     mixed=host.tasks.mixed.isChecked(), boards=boards)
            if host.tasks.mixed.isChecked():
                radius = host.tasks.radius.value()
        elif self.owner == 8 and boss_types:
            groups, notes = schedule(host, [[0, tasks.BOSS, 0, boss_types]], world)
        elif self.owner == 4:
            groups, notes = schedule(host, [[0, tasks.CHESTS, 0, None]], world, boards=boards)
        elif self.owner == 9 and host.egg_page:
            groups = [host.egg_page.overview_legs(world)]
        elif self.owner == 0 and host.chart.world == world:
            c = host.chart
            paths = sections(c.route, c.transfers, c.tracks, c.shape, detours=c.detours)
            groups = [
                [
                    Leg(
                        Stop("奇波扫荡", s, s.line, None, True, c.include_boss),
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
            count = render(
                chart,
                groups,
                radius,
                nodes=host.pools[world] if radius or self.page == 2 else None,
                single=bool(radius),
            )
            for board in boards:
                board.display(chart, (), overlay=True)
                if all(stop.kind == "野生宝箱" for stop in chart.labels.values()):
                    chart.chest_numbers.update({line:chart.visit_numbers[line-1] for line in chart.labels})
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
                self.game_charts[world] = chart
                self.game_cache[world] = route_preview.schedule_geometry(chart)
                host.queue_preview()
        if self.page == 2:
            self.mixing.setEnabled(not host.tasks.active)
        text = f"{len(chart.spots)} 处 · 蓝虚线飞行 · 绿虚线步行" if chart.spots else "当前地图暂无任务点位"
        if boss_types:
            boss_ids = {b.id for b in boss_sweep.selected(world, boss_types)}
            if self.owner == 8 or all(stop.kind == "BOSS 扫荡" for stop in chart.labels.values()):
                chart.boss_filter = boss_ids
                chart.avoid_boss = False
                chart.redraw()
            count_boss = sum(stop.kind == "BOSS 扫荡" for stop in chart.labels.values())
            text += f" · BOSS {count_boss} 处（按剩余次数循环）"
        if self.can_ignore() and any(
            s.kind in ("奇波扫荡", "特殊奇波捕捉") for s in chart.labels.values()
        ):
            text += " · 选中奇波点位后可忽略"
        extra = ""
        if radius:
            extra += f" · {radius} 米内混合连接 {count} 处（紫色虚线）"
        if notes:
            extra += " · " + notes[0]
        self.summary_text = text + extra
        if self.selected_kibo():
            i = chart.spots.index(chart.selected)
            text = f"第 {chart.visit_numbers[i]} 站 · {chart.selected.title}"
        self.status.setText(text + extra)
        self.status.setToolTip("\n".join(notes) or self.summary_text)
