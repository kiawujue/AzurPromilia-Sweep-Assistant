"""Two-map daily chest list and editable routes."""

from datetime import date
from functools import lru_cache
from time import monotonic

import pywintypes
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import daily_chests
import chests
import background
import launch
import route_preview
import safe_route
import sharing
from catalogue_ui import style_station_table
from chart import Chart
from model import RARITIES, WORLDS, transfer_nodes
from theme import icon


@lru_cache(maxsize=8)
def chest_icon(kind):
    trim = {
        "ChestSilver": "#d7f3ff",
        "ChestIron": "#a8bddb",
        "ChestGold": "#ffd76d",
        "ChestWooden": "#efb079",
        "ChestEnemies": "#ff9d80",
    }.get(kind, "#ffe7ae")
    body = {"ChestGold": "#ad5a12", "ChestWooden": "#92441a", "ChestIron": "#345273",
            "ChestEnemies": "#982e37"}.get(
        kind, "#3769ac"
    )
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">
    <path d="M2 14Q2 5 10 5H22Q30 5 30 14V25Q30 27 28 27H4Q2 27 2 25Z" fill="{body}" stroke="#142f54" stroke-width="2"/>
    <path fill="{trim}" d="M3 13Q4 6 10 6H22Q28 6 29 13ZM3 15H29V18H3ZM6 18H9V25H6ZM23 18H26V25H23ZM3 24H29V26H3Z"/>
    <path d="M9 6L8 13M23 6L24 13" stroke="{body}" stroke-width="2"/>
    <path d="M12 14H20V20L16 23L12 20Z" fill="#ffcb55" stroke="#66401c" stroke-width="1.6"/>
    <path d="M16 16V19" stroke="#69432b" stroke-width="2"/>
    </svg>"""
    image = QImage(80, 80, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    return image


def label(text, name="hint"):
    widget = QLabel(text)
    widget.setObjectName(name)
    return widget


def card(parent, weight):
    frame = QFrame()
    frame.setObjectName("card")
    box = QVBoxLayout(frame)
    box.setContentsMargins(15, 15, 15, 13)
    box.setSpacing(10)
    parent.addWidget(frame, weight)
    return box


class PickupPage(QWidget):
    item_name = "宝箱"

    def add_filters(self, left):
        pass

    def __init__(self, host):
        super().__init__()
        self.host = host
        self.world = host.frame.world if host.frame and host.frame.world in WORLDS else 100
        self.feed = None
        self.daily = chests.Daily() if self.item_name == "宝箱" else None
        self.day = date.today()
        self.by_world = {}
        self.saved = {}
        self.collected = {}
        self.run_layouts = {}
        self.run_numbers = {}
        self.signature = None
        self.live_at = 0
        self.running = False
        self.testing = False
        self.board = None
        self.rows = []
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)
        bar = QHBoxLayout()
        outer.addLayout(bar)
        self.tabs = QButtonGroup(self)
        for w, name in WORLDS.items():
            btn = QPushButton(icon("pin"), name)
            btn.setObjectName("region")
            btn.setCheckable(True)
            btn.setChecked(w == self.world)
            self.tabs.addButton(btn, w)
            bar.addWidget(btn)
        self.tabs.idClicked.connect(self.select_world)
        def shared_toggle(source, apply):
            box = QCheckBox(source.text())
            box.setToolTip(source.toolTip())
            box.setCursor(Qt.PointingHandCursor)
            box.setChecked(source.isChecked())
            source.toggled.connect(box.setChecked)
            box.toggled.connect(source.setChecked)
            box.clicked.connect(lambda checked: apply(checked))
            bar.addWidget(box)
            return box

        self.preview_check = shared_toggle(host.preview_check, host.toggle_preview)
        bar.addStretch()
        self.count = label("等待连接", "summary")
        bar.addWidget(self.count)
        self.refresh_btn = QPushButton(icon("refresh"), "刷新")
        self.refresh_btn.clicked.connect(self.refresh)
        bar.addWidget(self.refresh_btn)
        self.go = QPushButton(icon("compass", "#ffffff"), "一键扫荡")
        self.go.setObjectName("primary")
        self.go.setToolTip(
            "按俯视图路线依次拾取，先扫荡所在地图，再传送至另一张地图。整段已领取则跳过。"
        )
        self.go.clicked.connect(self.start)
        bar.addWidget(self.go)
        self.stop = QPushButton(f"停止  {background.shortcut()}")
        self.stop.setObjectName("stop")
        self.stop.clicked.connect(host.stop)
        self.stop.hide()
        bar.addWidget(self.stop)
        body = QHBoxLayout()
        body.setSpacing(12)
        outer.addLayout(body, 1)
        left = card(body, 36)
        title = QHBoxLayout()
        left.addLayout(title)
        title.addWidget(label(self.item_name + "扫荡", "sub"))
        title.addStretch()
        self.source = label("等待读取")
        title.addWidget(self.source)
        self.add_filters(left)
        self.list = QTableWidget(0, 4)
        style_station_table(self.list)
        self.list.setHorizontalHeaderLabels(["编号", self.item_name, "前往方式", "状态"])
        self.list.verticalHeader().hide()
        self.list.verticalHeader().setDefaultSectionSize(44)
        self.list.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.list.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.list.setColumnWidth(0, 52)
        self.list.horizontalHeader().setSectionResizeMode(1, QHeaderView.Fixed)
        self.list.setColumnWidth(1, max(124, self.list.fontMetrics().horizontalAdvance("日常宝箱888") + 42))
        self.list.setWordWrap(False)
        self.list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.list.setIconSize(QSize(24, 24))
        self.list.setShowGrid(False)
        self.list.cellClicked.connect(lambda row, _: self.focus_row(row))
        self.list.cellActivated.connect(lambda row, _: self.focus_row(row))
        left.addWidget(self.list, 1)
        self.detail = label("点击列表或地图图标定位")
        left.addWidget(self.detail)
        right = card(body, 64)
        head = QHBoxLayout()
        right.addLayout(head)
        head.addWidget(label(self.item_name + "路线", "sub"))
        self.route_info = label("系统动态规划")
        head.addWidget(self.route_info)
        head.addStretch()
        self.chart = Chart(getattr(host, "waypoint", None))
        head.addWidget(self.chart.cache_button())
        if self.item_name == "宝箱":
            self.test_path_button = QPushButton("测试路径")
            self.test_path_button.setToolTip("只测试所选地图的宝箱路线。有步行路径时先下坐骑，不开箱、不战斗。")
            self.test_path_button.clicked.connect(lambda: self.start(test_path=True))
            self.test_path_button.setEnabled(False)
            head.addWidget(self.test_path_button)
        fit = QPushButton(icon("expand"), "完整路线")
        fit.clicked.connect(self.fit)
        head.addWidget(fit)
        if self.chart.waypoint is not None:
            self.chart.waypoint.cleared.connect(self.clear_point_focus)
        self.chart.marker_image = lambda s: chest_icon(s.kind)
        self.chart.help_text = f"点击{self.item_name}或编号标记，单击空白处取消，滚轮缩放，拖动地图，双击还原。"
        self.chart.setToolTip(self.chart.help_text)
        self.chart.picked.connect(self.focus_row)
        right.addWidget(self.chart, 1)
        self.legend = label("未刷新的宝箱已隐藏   ·   减号表示已领取   ·   蓝色编号先传送")
        right.addWidget(self.legend)
        self.status = label("两张地图按今日领取记录自动跳过已领取的宝箱。", "summary")
        self.status.setMinimumWidth(0)
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        for b in self.findChildren(QPushButton):
            b.setCursor(Qt.PointingHandCursor)
        self.go.setEnabled(False)

    def disconnect_feed(self):
        if self.feed:
            self.feed.__exit__(None, None, None)
            self.feed = None
        self.live_at = 0

    def select_world(self, world):
        self.world = world
        self.tabs.button(world).setChecked(True)
        self.signature = None
        self.render()

    def fit(self):
        self.chart.fit_pending = True
        self.chart.update()

    def clear_point_focus(self):
        if self.chart.selected is not None or self.list.selectedIndexes():
            self.detail.setText("点击列表或地图图标定位")
        self.list.selectionModel().clear()

    def focus_row(self, i):
        if 0 <= i < len(self.rows):
            self.chart.pin_spot(i)
            self.list.selectRow(i)
            self.list.scrollToItem(self.list.item(i, 0))
            s = self.rows[i]
            self.chart.selected = s
            self.chart.center_on(s)
            self.detail.setText(f"{s.name}{self.chart.chest_numbers.get(s.line, '')}   ·   X {s.x:.1f}   Y {s.y:.1f}   Z {s.z:.1f}")


class ChestPage(PickupPage):
    def refresh(self):
        if self.running:
            return
        self.signature = None
        self.live_at = 0
        self.status.setText("正在读取两张地图的宝箱…")
        self.tick()

    def start(self, *, test_path=False):
        if (
            self.host.worker
            or self.running
            or (self.host.tasks and self.host.tasks.active)
        ):
            self.status.setText("请先停止当前任务")
            return
        f = self.host.frame
        if (not self.feed or not f or f.top_page not in ("pageMainCity", "pageMainMenu")
                or not self.feed.sample(f)):
            self.status.setText("请先连接游戏并返回大世界")
            return
        try:
            reason = (self.host.ready_reason(f.world, test_path=True) if test_path
                      else self.host.ready_reason(f.world))
            if reason:
                self.status.setText(reason)
                return
            layouts = {}
            if test_path:
                self.render()
                active = chests.remaining(self.by_world.get(self.world, {}), self.saved)
                legs = list(chests.pending_legs(self.preview_legs, active))
                if not legs:
                    self.status.setText("所选地图没有可测试的宝箱路线")
                    return
                layouts[self.world] = chests.freeze_layout(self.world, active, legs, self.chart.route_start)
                numbers = chests.visit_numbers(legs)
                layouts[self.world]["numbers"] = {str(k): numbers[k] for k in active if k in numbers}
            else:
                self.select_world(f.world)
            for w, active in (() if test_path or self.board else self.by_world.items()):
                boxes = {b.id: b for b in self.saved.values() if b.world == w}
                boxes.update(chests.remaining(active, self.saved))
                if not boxes:
                    continue
                if w == self.world:
                    legs, start = self.preview_legs, self.chart.route_start
                else:
                    legs, start = chests.route_layout(
                        w, boxes, transfer_nodes(w), self.host.boss_settings.avoid,
                    )
                layouts[w] = chests.freeze_layout(w, boxes, legs, start)
            sharing.write_json(self.feed.file.with_suffix(".route.json"), layouts)
            self.host.worker = launch.start(
                None, chest_route=self.feed.file.stem, avoid_boss=self.host.boss_settings.avoid,
                **({"test_path": True} if test_path else {})
            )
            self.run_layouts = layouts
            self.run_numbers = {self.world: chests.visit_numbers(chests.pending_legs(
                self.preview_legs, chests.remaining(self.by_world.get(self.world, {}), self.saved)))}
        except (OSError, ValueError, RuntimeError, pywintypes.error) as exc:
            self.status.setText(str(exc))
            return
        self.running = True
        self.testing = test_path
        self.test_path_button.setEnabled(False)
        for tab in self.tabs.buttons():
            tab.setEnabled(False)
        self.host.running(True)
        self.stop.setText(f"停止  {background.shortcut()}")
        self.stop.show()
        self.go.hide()
        self.refresh_btn.setEnabled(False)
        action = "宝箱路径测试中 · 不开箱" if test_path else "宝箱扫荡中"
        self.status.setText(f"{action} · {background.shortcut()} 停止")

    def tick(self):
        f = self.host.frame
        if self.running:
            self.status.setText(self.host.message.text())
            if not self.host.worker:
                self.running = False
                self.testing = False
                self.run_layouts.clear()
                self.run_numbers.clear()
                for tab in self.tabs.buttons():
                    tab.setEnabled(True)
                self.stop.hide()
                self.go.show()
                self.refresh_btn.setEnabled(True)
                self.signature = None
        if self.day != date.today():
            self.day = date.today()
            self.by_world.clear()
            self.collected.clear()
            self.live_at = 0
            self.signature = None
        browsing = not self.running and getattr(self.host, "run_owner", None) is not None
        connected = (not browsing and f and f.world in WORLDS and f.mode == "play"
                     and f.top_page in ("pageMainCity", "pageMainMenu"))
        try:
            if connected and not self.feed:
                self.feed = chests.ChestFeed().__enter__()
            sample = self.feed.sample(f) if connected and self.feed else None
            if sample:
                self.live_at = monotonic()
                self.collected.update(sample.collected or {})
                for ident in sample.active:
                    self.collected.pop((f.world, ident), None)
                if sample.remote is not None:
                    for b in sample.remote.values():
                        self.collected.pop((b.world, b.id), None)
                if not self.running and sample.complete:
                    # Record manual pickups only after seeing this chest active today.
                    previous = self.by_world.get(f.world, {})
                    for ident in sample.complete & previous.keys():
                        self.daily.mark(previous[ident])
                self.by_world[f.world] = sample.active
                other = next(w for w in WORLDS if w != f.world)
                if sample.remote is not None:
                    self.by_world[other] = sample.remote
                if self.running and self.world != f.world:
                    self.world = f.world
                    self.tabs.button(f.world).setChecked(True)
                    self.signature = None
            if not sample:
                for world in WORLDS:
                    if world not in self.by_world:
                        active, claimed = daily_chests.cached(world)
                        if active is not None:
                            self.by_world[world] = active
                            self.collected.update(claimed)
            self.saved = {**self.collected, **self.daily.read()}
            if sample and not self.running:
                if self.left_count():
                    if self.daily.finished():
                        self.daily.set_finished(False)
                elif (sample.remote is not None and self.saved and not self.daily.finished()
                      and not any((w,k) not in self.saved and chests.in_boss_zone(b)
                                  for w,boxes in self.by_world.items() for k,b in boxes.items())):
                    self.daily.set_finished(True)
            self.render()
            valid = bool(connected and self.feed and monotonic() - self.live_at < 1.5)
            self.go.setEnabled(
                valid and (self.left_count() > 0 or len(self.by_world) < len(WORLDS))
            )
            self.test_path_button.setEnabled(bool(valid and not self.running and not self.host.worker
                                                   and chests.remaining(self.by_world.get(self.world, {}), self.saved)
                                                   and self.preview_legs))
            if not self.running and self.status.text().startswith(
                ("正在读取", "请连接游戏", "请先连接游戏")
            ):
                if sample:
                    self.status.setText("两张地图只扫荡日常宝箱和宝箱怪，自动跳过今日已领取的点位。")
                elif not connected:
                    self.status.setText("请连接游戏并返回大世界，自动读取宝箱。")
        except (ValueError, OSError, RuntimeError) as exc:
            self.go.setEnabled(False)
            self.test_path_button.setEnabled(False)
            self.status.setText(str(exc))

    def left_count(self):
        return sum(len(chests.remaining(b, self.saved)) for b in self.by_world.values())

    def render_daily(self, active, avoid):
        w, chart = self.world, self.chart
        sig = (w, frozenset((b, b.rarity) for b in active.values()), frozenset(self.saved.values()), avoid,
               chests.zones_for(w))
        if sig == self.signature:
            return
        same_world = self.board and self.board.world == w
        selected = getattr(chart.selected, "line", None) if same_world else None
        chart.avoid_boss = avoid
        chart.include_boss = False
        board = daily_chests.Board(w,active,self.saved,avoid=avoid)
        self.preview_legs = board.route(avoid)
        self.board = board
        from chest_graph import ChestGraph
        chart.shape = ChestGraph(board,self.preview_legs)
        chart.detours, chart.tracks = {}, {}
        chart.selected = chart.route_start = None
        board.display(chart, self.preview_legs,
                      run_numbers=self.run_numbers.setdefault(w, {}) if self.running else None)
        self.rows = chart.spots
        self.list.clearSelection()
        self.update_rows()
        row = next((i for i, s in enumerate(self.rows) if s.line == selected), None)
        if row is not None:
            # Background terrain refinements must not pan away from the user's view.
            chart.selected = self.rows[row]
            self.list.selectRow(row)
        elif board.fallback:
            self.detail.setText(f"{len(board.fallback)} 处超出连通范围，已用备用路线补接")
        else:
            self.detail.setText("蓝虚线为飞行路线 · 绿虚线为近距离步行路线 · 红色宝箱为宝箱怪")
        chart.redraw()
        self.signature = sig

    def render(self):
        w = self.world
        chart = self.chart
        f = self.host.frame
        if chart.world != w:
            chart.set_world(w)
        chart.hero = f if f and f.world == w and f.mode == "play" else None
        chart.live_chest = route_preview.chest_chart_leg(w) if self.running else None
        if chart.live_chest and chart.hero:
            chart.hero = chests.flight_feet(chart.hero)
        chart.update()
        for wid, name in WORLDS.items():
            n = (
                len(chests.remaining(self.by_world[wid], self.saved))
                if wid in self.by_world
                else "—"
            )
            self.tabs.button(wid).setText(f"{name}  ({n})")
        self.count.setText(f"待领取 {self.left_count()}   ·   今日已领 {len(self.saved)}")
        self.source.setText(
            "等待地图数据" if w not in self.by_world else ("当前地图" if chart.hero else "地图缓存")
        )
        active = chests.remaining(self.by_world.get(w, {}), self.saved)
        saved = [b for b in self.saved.values() if b.world == w]
        avoid = self.host.boss_settings.avoid
        boxes = {b.id: b for b in saved}
        boxes.update(active)
        if daily_chests.supports(w, transfer_nodes(w)):
            return self.render_daily(active, avoid)
        sig = (w, frozenset((b, b.rarity) for b in boxes.values()), frozenset(active), avoid)
        claimed = {b.id for b in saved}
        if self.signature == sig:
            if claimed != chart.ignored:
                chart.ignored = claimed
                self.update_rows()
                chart.redraw()
            return
        nodes = transfer_nodes(w)
        legs, origin = chests.route_layout(
            w, boxes, nodes, avoid, frozen=self.run_layouts.get(w)
        )
        self.preview_legs = legs
        chart.shape = None
        chart.tracks = {l.spot.line: l.recording for l in legs if l.recording}
        chart.route = [leg.spot for leg in legs]
        chart.transfers = {leg.spot.line: nodes[leg.node] for leg in legs if leg.node is not None}
        chart.nodes = {n.id: n for n in chart.transfers.values()}
        chart.avoid_boss = avoid
        chart.include_boss = False
        chart.detours = {}
        prev = origin
        chart.route_start = origin
        for index, point in enumerate(chart.route):
            origin = chart.transfers.get(point.line, prev)
            if avoid and origin:
                chart.detours[point.line] = safe_route.guide(
                    chart.tracks[point.line].points
                    if point.line in chart.tracks
                    else [origin, point],
                    w,
                    zones=chests.approach_zones(point),
                )
            prev = point
        numbers = chests.visit_numbers(chests.pending_legs(legs, active))
        if self.running:
            fixed = self.run_numbers.setdefault(w, {})
            for ident in numbers:
                numbers[ident] = fixed.setdefault(ident, len(fixed) + 1)
        chart.chest_numbers = numbers
        self.rows = sorted(chart.route, key=lambda s: numbers.get(s.line, float("inf")))
        chart.spots = self.rows
        chart.ignored = claimed
        chart.selected = None
        self.list.clearSelection()
        self.update_rows()
        self.detail.setText("点击列表或地图图标定位" if self.rows else "当前地图暂无可显示的宝箱")
        self.signature = sig
        chart.redraw()
        self.fit()

    def update_rows(self):
        chart = self.chart
        numbers = chart.chest_numbers
        self.list.setRowCount(len(self.rows))
        for i, s in enumerate(self.rows):
            done = s.line in chart.ignored
            inactive = s.line in chart.inactive
            transferred = s.line in chart.transfers
            box = self.board.active.get(s.line) if self.board else None
            if box is None:
                box = self.by_world.get(self.world, {}).get(s.line)
            rarity = ""
            if box and box.kind == "ChestEnemies":
                rarity = RARITIES[box.rarity] if box.rarity is not None else "待同步"
            values = (
                str(numbers.get(s.line, "—")),
                f"{s.name}{numbers.get(s.line, '')}",
                "—" if s.line not in numbers else "传送"
                if transferred
                else "直达",
                "已领取" if done else "BOSS 范围" if inactive and chests.in_boss_zone(s)
                else "未刷新" if inactive else "未入路线" if s.line not in numbers else rarity or "待领取",
            )
            for j, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignCenter)
                if j == 1:
                    item.setIcon(QIcon(QPixmap.fromImage(chest_icon(s.kind))))
                if rarity:
                    item.setToolTip(f"宝箱怪 · 稀有度{rarity} · {'已领取' if done else '待领取'}")
                item.setForeground(
                    QColor(
                        "#8695ad"
                        if done or inactive
                        else "#1660b2"
                        if transferred and j in (0, 2)
                        else "#08775e"
                        if j == 3
                        else "#25405d"
                    )
                )
                item.setToolTip(f"{values[1]}   ·   X {s.x:.1f}   Y {s.y:.1f}   Z {s.z:.1f}")
                if self.board and s.line in self.board.estimated:
                    item.setToolTip(item.toolTip() + " · 高度估算")
                self.list.setItem(i, j, item)
        self.route_info.setText(
            f"待领 {len(self.rows) - len(chart.ignored) - len(chart.inactive)}/{len(self.rows)} · 传送 {len(chart.transfers)} 次"
        )
