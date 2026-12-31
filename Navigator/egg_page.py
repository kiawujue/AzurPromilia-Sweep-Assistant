"""Live two-map egg selection and sweep."""
from functools import lru_cache

import pywintypes
from PySide6.QtCore import Qt
from PySide6.QtGui import QIcon, QPixmap, QImage, QPainter, QColor
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QCheckBox, QGridLayout, QLabel, QTableWidgetItem

import background
import chests
import eggs
import launch
import route_preview
import safe_route
from catalogue_ui import StationDelegate
from chest_page import PickupPage
from model import WORLDS


NAME_COLORS = {
    "EggElement": "#8034bf",
    "EggRare": "#145ec8",
    "EggSpecial": "#cf2639",
}


def egg_check(kind):
    check = QCheckBox(eggs.TYPES[kind][0])
    check.setIcon(QIcon(QPixmap.fromImage(egg_icon(kind))))
    check.setCursor(Qt.PointingHandCursor)
    check.setChecked(True)
    if kind in NAME_COLORS:
        check.setStyleSheet(f"QCheckBox {{color: {NAME_COLORS[kind]};}}")
    return check


class EggNameDelegate(StationDelegate):
    """Centre a fixed-width icon and name block, with a shared text origin."""

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        width = option.decorationSize.width() + 8 + option.fontMetrics.horizontalAdvance("稀有普通蛋")
        option.rect.setLeft(option.rect.left() + max(0, (option.rect.width() - width) // 2))


@lru_cache(maxsize=4)
def egg_icon(kind):
    fill = eggs.TYPES[kind][1]
    source = f"""<svg viewBox="0 0 32 32" xmlns="http://www.w3.org/2000/svg">
    <path d="M16 2C9 2 4 13 4 19a12 11 0 0024 0C28 13 23 2 16 2Z"
          fill="{fill}" stroke="#244468" stroke-width="2.1"/>
    <g fill="#163965" opacity=".28"><circle cx="13" cy="21" r="4"/>
    <circle cx="21" cy="15" r="2.6"/><circle cx="20" cy="25" r="1.8"/></g>
    <path d="M10 14q1-4 4-6" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round"/>
    </svg>"""
    image = QImage(72, 72, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    QSvgRenderer(source.encode()).render(painter)
    painter.end()
    return image


class EggPage(PickupPage):
    item_name = "奇波蛋"

    def __init__(self, host):
        super().__init__(host)
        self.legend.setText("只显示已勾选且尚未拾取的奇波蛋   ·   蓝色编号先传送")
        self.go.setToolTip("从当前地图开始，依次拾取两张地图上已勾选的奇波蛋。")
        self.chart.egg_route = True
        self.chart.marker_image = lambda s: egg_icon(s.kind)
        self.list.setItemDelegateForColumn(1, EggNameDelegate(self.list))
        self.list.setColumnWidth(1, max(134, self.list.fontMetrics().horizontalAdvance("稀有普通蛋") + 52))
        self.status.setText("连接游戏后读取奇波蛋。")
        self.preview_legs = []
        self.plans = {}

    def add_filters(self, left):
        grid = QGridLayout()
        grid.setVerticalSpacing(8)
        grid.setHorizontalSpacing(8)
        grid.setColumnStretch(2, 1)
        grid.setColumnStretch(5, 1)
        self.checks, self.quantities = {}, {}
        for i, kind in enumerate(eggs.TYPES):
            row, col = i // 2, (i % 2) * 3
            check = self.checks[kind] = egg_check(kind)
            check.toggled.connect(self.changed)
            quantity = self.quantities[kind] = QLabel("—")
            quantity.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            quantity.setMinimumWidth(quantity.fontMetrics().horizontalAdvance("888"))
            grid.addWidget(check, row, col)
            grid.addWidget(quantity, row, col + 1)
        left.addLayout(grid)

    def types(self):
        return tuple(k for k, box in self.checks.items() if box.isChecked())

    def changed(self):
        self.signature = None
        self.plans.clear()
        self.tick()

    def refresh(self):
        if not self.running:
            self.changed()

    def start(self):
        h, f = self.host, self.host.frame
        if h.worker or self.running or (h.tasks and h.tasks.active):
            self.status.setText("请先停止当前任务")
            return
        try:
            kinds = eggs.validate(self.types())
            if not self.feed or not f or not self.feed.sample(f) or f.top_page not in ("pageMainCity", "pageMainMenu"):
                self.status.setText("请先连接游戏并返回大世界")
                return
            if reason := h.ready_reason(f.world):
                self.status.setText(reason)
                return
            self.select_world(f.world)
            h.worker = launch.start(None, egg_route=(self.feed.file.stem, kinds), avoid_boss=True)
        except (OSError, ValueError, RuntimeError, pywintypes.error) as exc:
            self.status.setText(str(exc))
            return
        self.running = True
        self.stop.setText(f"停止  {background.shortcut()}")
        self.stop.show()
        self.go.hide()
        for control in (*self.tabs.buttons(), *self.checks.values(), self.refresh_btn):
            control.setEnabled(False)
        h.running(True)

    def tick(self):
        h, f = self.host, self.host.frame
        if self.running and not h.worker:
            self.running = False
            self.plans.clear()
            self.signature = None
            self.stop.hide()
            self.go.show()
            for control in (*self.tabs.buttons(), *self.checks.values(), self.refresh_btn):
                control.setEnabled(True)
        if not self.running and getattr(h, "run_owner", None) is not None:
            if not self.by_world:
                for w in WORLDS:
                    cached = eggs.cached(w)
                    if cached is not None:
                        self.by_world[w] = cached
            self.render()
            self.status.setText("运行中，仅查看已读取的奇波蛋。")
            return
        connected = f and f.world in WORLDS and f.mode == "play" and f.top_page in ("pageMainCity", "pageMainMenu")
        try:
            if connected and not self.feed:
                self.feed = eggs.EggFeed().__enter__()
            sample = self.feed.sample(f) if connected else None
            if sample:
                self.by_world[f.world] = sample.active
                other = next(w for w in WORLDS if w != f.world)
                if sample.remote is not None:
                    self.by_world[other] = sample.remote
                elif not self.running:
                    self.by_world.pop(other, None)
                if self.running and self.world != f.world:
                    self.world = f.world
                    self.tabs.button(f.world).setChecked(True)
            self.render()
            kinds = self.types()
            have = any(eggs.selected(items, kinds) for items in self.by_world.values())
            self.go.setEnabled(bool(sample and kinds and not self.running and not h.worker
                                    and (have or len(self.by_world) < len(WORLDS))))
            if self.running:
                self.status.setText(h.message.text())
            elif not kinds:
                self.status.setText("请至少勾选一种奇波蛋。")
            elif not connected:
                self.status.setText("请连接游戏并返回大世界，自动读取奇波蛋。")
            elif sample:
                self.status.setText("一键扫荡两张地图。到点下坐骑，按 F 拾取，动画结束后自动关闭结果界面。")
            else:
                self.status.setText("正在读取奇波蛋…")
        except (OSError, ValueError, RuntimeError) as exc:
            self.go.setEnabled(False)
            self.status.setText(str(exc))

    def layout_for(self, world):
        active = eggs.selected(self.by_world.get(world, {}), self.types())
        prev = self.plans.get(world)
        if prev and (prev[0] == active or self.running and active.items() <= prev[0].items()):
            return prev
        plan = active, *eggs.route(world, active)
        self.plans[world] = plan
        return plan

    def overview_legs(self, world):
        from route_overview import egg_legs
        return egg_legs(*self.layout_for(world))

    def render(self):
        w, chart, f = self.world, self.chart, self.host.frame
        if chart.world != w:
            chart.set_world(w)
        chart.hero = chests.flight_feet(f) if f and f.world == w and f.mode == "play" else None
        chart.live_chest = route_preview.chest_chart_leg(w) if self.running else None
        chart.update()
        sig = (w, self.types(), self.running, tuple((m, frozenset(a.values())) for m,a in self.by_world.items()))
        if self.signature == sig:
            return
        total = 0
        for m, name in WORLDS.items():
            count = len(eggs.selected(self.by_world.get(m, {}), self.types()))
            total += count
            self.tabs.button(m).setText(f"{name}  ({count if m in self.by_world else '—'})")
        self.count.setText(f"待拾取 {total} 枚")
        self.source.setText("等待地图数据" if w not in self.by_world else "当前地图" if chart.hero else "地图缓存")
        current = self.by_world.get(w, {})
        for k, check in self.checks.items():
            count = sum(b.kind == k for b in current.values())
            number = str(count) if w in self.by_world else "—"
            self.quantities[k].setText(number)
            check.setAccessibleName(f"{eggs.TYPES[k][0]} {number}")
        active, legs, nodes = self.layout_for(w)
        self.preview_legs = legs
        numbers = chart.chest_numbers = chests.visit_numbers(legs)
        chart.route = [leg.spot for leg in legs]
        chart.transfers = {leg.spot.line: nodes[leg.node] for leg in legs if leg.node}
        chart.nodes = {n.id:n for n in chart.transfers.values()}
        chart.avoid_boss, chart.include_boss = True, False
        chart.detours, chart.tracks = {}, {}
        chart.ignored = set(active) - current.keys()
        chart.shape = chart.route_start = chart.selected = None
        previous = None
        for p in chart.route:
            origin = chart.transfers.get(p.line, previous)
            chart.detours[p.line] = safe_route.guide([origin,p], w, zones=chests.approach_zones(p))
            previous = p
        self.rows = chart.spots = [p for p in chart.route if p.line in current]
        self.list.clearSelection()
        self.list.setRowCount(len(self.rows))
        for i, p in enumerate(self.rows):
            transfer = p.line in chart.transfers
            for j, text in enumerate((str(numbers[p.line]),p.name,"传送" if transfer else "直达","待拾取")):
                item = QTableWidgetItem(text)
                if j == 1:
                    item.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                    item.setIcon(QIcon(QPixmap.fromImage(egg_icon(p.kind))))
                    item.setForeground(QColor(NAME_COLORS.get(p.kind, "#25405d")))
                else:
                    item.setTextAlignment(Qt.AlignCenter)
                    item.setForeground(QColor("#08775e" if j == 3 else "#1660b2" if transfer else "#25405d"))
                self.list.setItem(i,j,item)
        blocked = len(active)-len(legs)
        self.route_info.setText(f"{len(self.rows)} 处 · 传送 {sum(p.line in chart.transfers for p in self.rows)} 次"
                                + (f" · 绕开 BOSS 区 {blocked} 处" if blocked else ""))
        self.detail.setText("点击列表或地图图标定位" if self.rows else "当前地图没有符合条件的点位")
        chart.redraw()
        if not self.running:
            self.fit()
        self.signature = sig
