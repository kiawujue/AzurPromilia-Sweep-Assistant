"""Boss-only catalogue, live daily budgets and a shared two-map run."""
from PySide6.QtCore import Qt, QSize, QSignalBlocker, QRect
from PySide6.QtGui import QColor, QIcon, QPixmap, QPainter
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QHeaderView, QListWidgetItem, QPushButton,
    QTableWidgetItem, QVBoxLayout, QWidget, QStyledItemDelegate, QStyle,
)
import pywintypes

import boss_sweep as bosses
from catalogue_ui import style_station_table
from chart import Chart
import launch
import model
from region_bosses import get_icon
from task_widgets import TargetGrid, box, text
from theme import icon, nav_icon


class BossTile(QStyledItemDelegate):
    def sizeHint(self, option, index):
        return self.parent().gridSize()

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
        rect = option.rect.adjusted(4, 4, -4, -4)
        selected = bool(option.state & QStyle.State_Selected)
        hover = option.state & QStyle.State_MouseOver
        box(painter, rect, "#dfedff" if selected else "#edf5ff" if hover else "#f6f9fe",
            "#2462ce" if selected else "#9dbde8" if hover else "#deeaf7")
        icon_rect = QRect(rect.center().x() - 28, rect.top() + 5, 56, 56)
        index.data(Qt.DecorationRole).paint(painter, icon_rect)
        text(painter, rect.adjusted(2, 61, -2, -2), index.data(), 12 if len(index.data()) > 7 else 13,
             "#174fa9" if selected else "#183453", selected, Qt.AlignCenter)
        painter.restore()


class BossPage(QWidget):
    def __init__(self, host, card, line, label, table):
        super().__init__()
        self.host = host
        self.world = host.frame.world if host.frame and host.frame.world in model.WORLDS else host.world
        self.signature = None
        self.rows = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        bar = line(layout)
        self.tabs = QButtonGroup(self)
        for world, name in model.WORLDS.items():
            tab = QPushButton(nav_icon("pin"), name)
            tab.setObjectName("region")
            tab.setCheckable(True)
            tab.setChecked(world == self.world)
            self.tabs.addButton(tab, world)
            bar.addWidget(tab)
        self.tabs.idClicked.connect(self.change_world)
        bar.addSpacing(10)
        self.checks = {}
        for key, name in bosses.TYPES.items():
            check = self.checks[key] = QCheckBox(name)
            check.setChecked(True)
            check.clicked.connect(self.refresh)
            check.setToolTip("同时选择两张地图的" + name)
            bar.addWidget(check)
        bar.addSpacing(10)
        preview = QCheckBox("游戏内显示路径")
        preview.setToolTip("预览当前地图的 BOSS 路线，扫荡时显示当前路段")
        preview.setChecked(host.preview_check.isChecked())
        preview.toggled.connect(host.preview_check.setChecked)
        host.preview_check.toggled.connect(preview.setChecked)
        preview.clicked.connect(host.toggle_preview)
        bar.addWidget(preview)
        bar.addStretch()
        self.summary = label("", "summary")
        bar.addWidget(self.summary)
        body = line(layout)
        layout.setStretchFactor(body, 1)
        left = card(body, 30)
        guide = line(left)
        guide.addWidget(label("BOSS 图鉴", "sub"))
        guide.addStretch()
        self.count = label("")
        guide.addWidget(self.count)
        self.grid = TargetGrid()
        self.grid.setItemDelegate(BossTile(self.grid))
        self.grid.setIconSize(QSize(62, 62))
        self.grid.setWordWrap(True)
        self.grid.setAccessibleName("BOSS 图鉴")
        self.grid.setStyleSheet("QListWidget {border:0;background:white}")
        left.addWidget(self.grid, 1)
        mid = card(body, 34)
        title = line(mid)
        title.addWidget(label("扫荡点位", "sub"))
        title.addStretch()
        self.start_button = QPushButton(icon("play", "white"), "一键扫荡")
        self.start_button.setObjectName("sweep")
        self.start_button.clicked.connect(self.start)
        title.addWidget(self.start_button)
        self.places = table(["BOSS", "类型", "今日剩余"])
        style_station_table(self.places)
        for col, width in [(1, 91), (2, 81)]:
            self.places.horizontalHeader().setSectionResizeMode(col, QHeaderView.Fixed)
            self.places.setColumnWidth(col, width)
        mid.addWidget(self.places, 1)
        note = label("精英和普通每点每日 5 次，约 1 分钟刷新。日常每点每日 1 次。")
        note.setWordWrap(True)
        mid.addWidget(note)
        right = card(body, 36)
        tools = line(right)
        tools.addWidget(label("地图", "sub"))
        tools.addStretch()
        self.chart = Chart(host.waypoint)
        host.waypoint.cleared.connect(self.clear_point_focus)
        self.chart.set_world(self.world)
        tools.addWidget(self.chart.cache_button())
        expand = QPushButton(icon("expand"), "")
        expand.setToolTip("放大地图")
        expand.clicked.connect(self.chart.enlarge)
        tools.addWidget(expand)
        right.addWidget(self.chart, 1)
        hint = label("切换地图只影响预览。进入对应地图后读取剩余次数和日常点位。")
        hint.setWordWrap(True)
        right.addWidget(hint)
        footer = line(layout)
        self.status = label("从当前地图开始，两图各走一遍后回到首站，循环至所选点位次数用完。")
        self.status.setWordWrap(True)
        footer.addWidget(self.status, 1)
        self.stop = QPushButton("停止扫荡")
        self.stop.setObjectName("stop")
        self.stop.clicked.connect(host.stop)
        footer.addWidget(self.stop)
        self.grid.currentRowChanged.connect(self.pick)
        self.grid.itemClicked.connect(lambda item: self.chart.pin_spot(self.grid.row(item)))
        self.places.cellClicked.connect(self.chart.pin_spot)
        self.places.currentCellChanged.connect(lambda i, *_: self.pick(i))
        self.chart.picked.connect(self.pick)
        self.running(False)

    def types(self):
        return [k for k, box in self.checks.items() if box.isChecked()]

    def change_world(self, world):
        self.world = world
        self.chart.set_world(world)
        self.refresh()

    def clear_point_focus(self):
        with QSignalBlocker(self.grid), QSignalBlocker(self.places):
            self.grid.selectionModel().clear()
            self.places.selectionModel().clear()

    def pick(self, index):
        if 0 <= index < len(self.rows):
            with QSignalBlocker(self.grid), QSignalBlocker(self.places):
                self.grid.setCurrentRow(index)
                self.places.selectRow(index)
            self.chart.selected = self.chart.spots[index]
            self.chart.center_on(self.chart.selected)

    def refresh(self):
        frame = self.host.frame
        self.chart.hero = frame if frame and frame.world == self.world else None
        types = self.types()
        self.start_button.setEnabled(bool(types) and not self.host.worker)
        self.summary.setText(f"两张地图 · 已选 {len(types)} 类")
        rows = sorted(bosses.selected(self.world, types), key=lambda b: list(bosses.TYPES).index(bosses.kind(b)))
        quotas = [bosses.quota(b, frame) for b in rows]
        signature = self.world, types, rows, quotas
        if signature == self.signature:
            self.chart.redraw()
            return
        self.signature = signature
        previous = self.chart.selected
        self.rows = rows
        self.chart.boss_filter = {b.id for b in rows}
        from route_overview import boss_legs, render
        legs = boss_legs(self.host, self.world, types)
        render(self.chart, [legs] if legs else [], None)
        # Preserve the filtered table order and keep exhausted portraits selectable.
        live = {p.object_id: p for p in self.chart.route}
        self.chart.spots = [live.get(b.object_id) or bosses.site(b) for b in rows]
        self.chart.selected = next((p for p in self.chart.spots
                                    if previous and p.object_id == previous.object_id), None)
        self.host.queue_preview()
        waiting = types == ["daily"] and (not self.chart.hero or not frame.daily_known)
        self.count.setText("入图后读取" if waiting and not rows else f"本图 {len(rows)} 处")
        with QSignalBlocker(self.grid), QSignalBlocker(self.places):
            self.grid.clear()
            self.places.clearSelection()
            self.places.setRowCount(len(rows))
            for i, (boss, data) in enumerate(zip(rows, quotas)):
                kind = bosses.kind(boss)
                image = QIcon(QPixmap.fromImage(get_icon(boss)))
                item = QListWidgetItem(image, boss.name, self.grid)
                item.setToolTip(boss.name + " · " + bosses.TYPES[kind])
                remaining = "待读取" if data is None else f"{data[0]} / {1 if kind == 'daily' else 5}"
                for col, value in enumerate((boss.name, bosses.TYPES[kind], remaining)):
                    cell = QTableWidgetItem(value)
                    cell.setTextAlignment(Qt.AlignCenter)
                    cell.setToolTip(value)
                    if col == 2 and data is not None:
                        cell.setForeground(QColor("#147961" if data[0] else "#8698ae"))
                        if data[0] and not data[1]:
                            cell.setToolTip("等待刷新")
                    self.places.setItem(i, col, cell)
            if self.chart.selected:
                index = self.chart.spots.index(self.chart.selected)
                self.grid.setCurrentRow(index)
                self.places.selectRow(index)
        self.chart.redraw()

    def running(self, on):
        self.stop.setVisible(on)
        for check in self.checks.values():
            check.setEnabled(not on)
        self.start_button.setEnabled(not on and bool(self.types()))
        if not on and self.host.overview.owner == 8 and self.host.run_log.recent:
            self.status.setText(self.host.run_log.recent[-1])

    def start(self):
        if self.host.worker or (self.host.tasks and self.host.tasks.active):
            return
        if reason := self.host.ready_reason(self.world):
            self.status.setText(reason)
            return
        try:
            self.host.worker = launch.start(None, boss_types=self.types())
        except (ValueError, OSError, RuntimeError, pywintypes.error) as exc:
            self.status.setText(str(exc))
            return
        self.host.begin_run(8, "BOSS 扫荡 · " + "、".join(bosses.TYPES[k] for k in self.types()))
        self.host.running(True)
        self.status.setText("正在扫荡两张地图，进度见运行日志。")
