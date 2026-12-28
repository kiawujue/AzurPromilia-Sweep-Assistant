"""Two-map daily chest list and editable routes."""

from datetime import date
from functools import lru_cache
from pathlib import Path
from time import monotonic

import pywintypes
import win32api
import win32con
import win32gui
import win32process
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QImage, QKeySequence, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import daily_chests
import chest_routes
import chests
import background
import launch
import route_preview
import safe_route
import sharing
from chart import Chart
from dialog_style import dialog_parent
from model import WORLDS, transfer_nodes
from theme import ComboBox, icon


@lru_cache(maxsize=8)
def chest_icon(kind):
    trim = {
        "ChestSilver": "#d7f3ff",
        "ChestIron": "#a8bddb",
        "ChestGold": "#ffd76d",
        "ChestWooden": "#efb079",
    }.get(kind, "#ffe7ae")
    body = {"ChestGold": "#ad5a12", "ChestWooden": "#92441a", "ChestIron": "#345273"}.get(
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


class ChestPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.world = host.frame.world if host.frame and host.frame.world in WORLDS else 100
        self.feed = None
        self.daily = chests.Daily()
        self.day = date.today()
        self.by_world = {}
        self.saved = {}
        self.collected = {}
        self.run_layouts = {}
        self.signature = None
        self.live_at = 0
        self.running = False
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
            box.clicked.connect(apply)
            bar.addWidget(box)
            return box

        self.preview_check = shared_toggle(host.preview_check, host.toggle_preview)
        if hasattr(host, "terrain_check"):
            self.terrain_check = shared_toggle(host.terrain_check, host.toggle_terrain)
        self.strict_check = shared_toggle(host.strict_check, host.toggle_strict)
        self.strict_check.setEnabled(host.strict_check.isEnabled())
        host.add_height_input(bar, self.strict_check)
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
        title.addWidget(label("野生宝箱", "sub"))
        title.addStretch()
        self.source = label("等待读取")
        title.addWidget(self.source)
        self.list = QTableWidget(0, 4)
        self.list.setHorizontalHeaderLabels(["编号", "宝箱", "前往方式", "状态"])
        self.list.verticalHeader().hide()
        self.list.verticalHeader().setDefaultSectionSize(44)
        self.list.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.list.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.list.setColumnWidth(0, 52)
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
        head.addWidget(label("宝箱路线", "sub"))
        self.route_info = label("默认路径")
        head.addWidget(self.route_info)
        head.addStretch()
        self.scan_ground = QCheckBox("实时扫图")
        self.scan_ground.setChecked(True)
        self.scan_ground.setToolTip("点击重新生成时先密集扫描已加载的宝箱周围地面和顶棚，寻找贴地骑乘通道。导航期间不扫图。")
        head.addWidget(self.scan_ground)
        self.regenerate_btn = QPushButton("重新生成")
        self.regenerate_btn.setToolTip("检查附近的系统宝箱路径。覆盖已有路径前会提示，任务运行中不可生成。")
        self.regenerate_btn.clicked.connect(lambda: self.host.regenerate_path())
        head.addWidget(self.regenerate_btn)
        self.import_btn = QPushButton("导入路径")
        self.export_btn = QPushButton("导出路径")
        self.import_btn.clicked.connect(self.import_route)
        self.export_btn.clicked.connect(self.export_route)
        head.addWidget(self.import_btn)
        head.addWidget(self.export_btn)
        fit = QPushButton(icon("expand"), "完整路线")
        fit.clicked.connect(self.fit)
        head.addWidget(fit)
        self.chart = Chart()
        self.chart.scan_ground = self.scan_ground.isChecked()
        self.scan_ground.toggled.connect(lambda enabled: setattr(self.chart, "scan_ground", enabled))
        options = QHBoxLayout()
        right.addLayout(options)
        title = "传送半径"
        options.addWidget(label(title))
        self.pad_radius = field = QSpinBox()
        field.setRange(0, 2000)
        field.setButtonSymbols(QSpinBox.NoButtons)
        field.setFixedSize(62, 30)
        field.setAlignment(Qt.AlignCenter)
        field.setStyleSheet("QSpinBox {padding:0 4px;} QSpinBox::up-button,QSpinBox::down-button {width:0;height:0;}")
        field.setAccessibleName(title)
        field.setToolTip("按水平距离连接范围内的宝箱或已验证的洞口，两图共用。没有可用入口时自动补接最近的可用传送点。")
        field.setKeyboardTracking(False)
        field.setValue(daily_chests.read_pad_radius())
        field.valueChanged.connect(self.change_pad_radius)
        options.addWidget(field)
        options.addWidget(label("米"))
        options.addSpacing(12)
        options.addStretch()
        self.chart.marker_image = lambda s: chest_icon(s.kind)
        self.chart.help_text = "点击宝箱或编号定位，滚轮缩放，拖动地图，双击还原。"
        self.chart.setToolTip(self.chart.help_text)
        self.chart.picked.connect(self.focus_row)
        right.addWidget(self.chart.combined(), 1)
        self.route_bar(right)
        right.addWidget(label("暗色宝箱未刷新   ·   减号表示已领取   ·   暗线未生效   ·   蓝色编号先传送"))
        self.status = label("两张地图按今日领取记录自动跳过已领取的宝箱。", "summary")
        self.status.setMinimumWidth(0)
        self.status.setWordWrap(True)
        outer.addWidget(self.status)
        for b in self.findChildren(QPushButton):
            b.setCursor(Qt.PointingHandCursor)
        self.go.setEnabled(False)

    def route_bar(self, right):
        self.capture = None
        self.poll = QTimer(self)
        self.poll.timeout.connect(self.check_mark)
        self.tools = QWidget()
        row = QHBoxLayout(self.tools)
        row.setContentsMargins(0, 0, 0, 0)
        right.addWidget(self.tools)

        def button(text, slot):
            b = QPushButton(text)
            b.clicked.connect(slot)
            row.addWidget(b)
            return b

        self.view = button("放大高度", self.change_view)
        self.picker = ComboBox()
        self.picker.setMinimumWidth(110)
        self.picker.activated.connect(self.choose)
        row.addWidget(self.picker, 1)
        self.edit_btn = button("编辑当天", self.edit)
        self.old_btn = button("编辑旧路径", lambda: self.edit(old=True))
        self.old_btn.setToolTip("淡色线为旧连续路径。当天路段未手动修改时沿用旧路径，缺失宝箱仅作为途经点。")
        self.old_btn.hide()
        self.record_btn = button("录制路径", self.record)
        self.record_btn.setToolTip("在本图传送点附近开始，到宝箱旁按 F7。未录制的宝箱由系统补齐。")
        self.picker.setToolTip("每张地图单独选择。先走录制段，其余宝箱使用默认路径。")
        self.delete_btn = button("删除", self.delete)
        for b in (self.edit_btn, self.record_btn, self.delete_btn):
            b.setEnabled(False)
        self.draft_bar = QWidget()
        row = QHBoxLayout(self.draft_bar)
        row.setContentsMargins(0, 0, 0, 0)
        right.addWidget(self.draft_bar)
        self.name = QLineEdit()
        self.name.setMaxLength(40)
        row.addWidget(self.name, 1)
        self.vertex_mode = button("顶点编辑", lambda: self.set_wiring(False))
        self.line_mode = button("线编辑", lambda: self.set_wiring(True))
        for mode in (self.vertex_mode,self.line_mode):
            mode.setCheckable(True)
            mode.hide()
        self.switch = button("放大高度", self.change_view)
        self.versions = ComboBox()
        self.versions.setAccessibleName("旧路径历史版本")
        self.versions.setToolTip("选择版本载入编辑区，保存时会新增一个版本。重置可恢复最初的连续路径。")
        self.versions.activated.connect(self.restore_version)
        self.versions.setMinimumWidth(155)
        row.addWidget(self.versions)
        self.mark_btn = button("标记 F7", self.mark)
        self.undo_btn = button("撤销", self.undo)
        self.remove_btn = button("删点", lambda: self.adjust("delete"))
        self.reset_btn = button("重置", lambda: self.adjust("reset"))
        row.addStretch()
        self.save_button = button("保存", self.save)
        self.save_button.setObjectName("primary")
        self.save_button.setShortcut(QKeySequence.Save)
        self.save_button.setEnabled(False)
        self.name.textChanged.connect(self.update_save)
        self.name.returnPressed.connect(self.save_button.click)
        button("取消", self.cancel)
        self.draft_bar.hide()
        self.chart.edited.connect(self.changed)

    def busy(self):
        return self.chart.editing or self.capture is not None

    def modified(self):
        if self.capture:
            return bool(self.capture.lines)
        return self.chart.editing and self.chart.shape.modified()

    def update_save(self):
        reason = "尚未修改路径"
        if self.capture:
            reason = "请先标记宝箱"
            if self.capture.lines:
                try:
                    self.book.check_name(self.name.text())
                    reason = ""
                except ValueError as exc:
                    reason = str(exc)
        elif self.chart.editing:
            if hasattr(self.chart.shape, "save_network") and self.modified():
                reason = ""
            elif self.chart.shape.can_save():
                reason = ""
            elif self.modified():
                reason = "请检查曲线范围和高度"
        self.save_button.setEnabled(not reason)
        self.save_button.setToolTip(reason or "保存路径  ·  Ctrl+S")

    def set_wiring(self, drawing):
        shape = self.chart.shape
        shape.drawing = drawing
        shape.clear_pick()
        self.chart.set_profile(False)
        self.chart.setFocus()
        self.changed()

    def change_view(self):
        self.chart.set_profile(not self.chart.profile)
        for b in (self.view, self.switch):
            b.setText("上下联动" if self.chart.profile else "放大高度")
        self.changed()

    def changed(self):
        self.update_save()
        if self.chart.editing:
            self.undo_btn.setEnabled(bool(self.chart.shape.history))
            shape = self.chart.shape
            self.remove_btn.setEnabled(any(v.vertex for v in shape.selection))
            for button,drawing in ((self.vertex_mode,False),(self.line_mode,True)):
                button.setVisible(hasattr(shape,"save_network") and not self.chart.profile)
                button.setChecked(getattr(shape,"drawing",None) == drawing)
            mode = "编辑旧路径" if self.chart.shape.editing_old else "编辑当天路径"
            if self.board:
                mode = "编辑直连" if self.chart.shape.shortcut else "编辑宝箱路线"
            self.status.setText(mode + " · " + (getattr(shape,"notice","") or self.chart.toolTip()) + "  保存后生效。")
            if hasattr(self.host, "terrain"):
                note, checking = self.host.terrain.observe(
                    self.chart, self.host.frame, self.host.terrain_check.isChecked()
                )
                if note:
                    self.status.setText(note)
                if checking:
                    self.save_button.setEnabled(False)
                    self.save_button.setToolTip(note)
        self.chart.redraw()
        self.host.queue_preview()

    def choose(self, index):
        if self.board:
            self.delete_btn.setEnabled(bool(self.picker.itemData(index)))
            return
        try:
            self.book.commit(self.book.records, self.picker.itemData(index))
            self.signature = None
            self.tick()
        except (ValueError, OSError) as e:
            self.status.setText(str(e))

    def import_route(self):
        if self.busy() or self.running:
            return
        file, _ = QFileDialog.getOpenFileName(dialog_parent(self), "导入野生宝箱路径", "", "路径文件 (*.json)")
        if not file:
            return
        try:
            w = self.world
            if self.board:
                import json
                doc = json.loads(Path(file).read_text("utf8"))
                daily_chests.Board(w, {}, {}, data=doc)
                daily_chests.filename(w).parent.mkdir(parents=True, exist_ok=True)
                sharing.write_json(daily_chests.filename(w), doc)
                self.signature = None
                self.render()
                self.status.setText("已导入全局路径和直连路线")
                return
            boxes = {b.id: b for b in self.saved.values() if b.world == w}
            boxes.update(self.by_world.get(w, {}))
            name = chest_routes.import_document(
                Path(file), w, chest_routes.library(w), boxes, transfer_nodes(w)
            )
            self.signature = None
            self.render()
            self.status.setText(f"已导入并选中「{name}」")
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError) as exc:
            self.status.setText(f"无法导入宝箱路径 · {str(exc) or '路径数据无效'}")

    def export_route(self):
        if self.busy() or self.running:
            return
        try:
            doc = dict(self.board.doc, name="全局和直连") if self.board else chest_routes.document(self.world, chest_routes.library(self.world), self.chart)
            title = sharing.filename(f"{WORLDS[self.world]}-野生宝箱-{doc['name']}")
            file, _ = QFileDialog.getSaveFileName(dialog_parent(self), "导出野生宝箱路径", title, "路径文件 (*.json)")
            if file:
                sharing.write_json(file if file.lower().endswith(".json") else file + ".json", doc)
                self.status.setText(f"已导出「{doc['name']}」")
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.status.setText(f"无法导出宝箱路径 · {exc}")

    def delete(self):
        selected = self.picker.currentData() if self.board else self.book.selected
        if not selected or selected == "system":
            return
        if (
            QMessageBox.question(dialog_parent(self), "删除路径", f"删除「{self.picker.currentText()}」？")
            != QMessageBox.Yes
        ):
            return
        try:
            if self.board:
                doc = daily_chests.read(self.world)
                doc["links"].pop(self.picker.currentData(), None)
                sharing.write_json(daily_chests.filename(self.world), doc)
            else:
                self.book.delete(self.book.selected)
            self.refresh()
        except OSError as e:
            self.status.setText(str(e))

    def toggle_draft(self, on):
        self.pad_radius.setEnabled(not on and not self.running)
        self.tools.setVisible(not on)
        self.draft_bar.setVisible(on)
        for b in self.tabs.buttons() + [self.refresh_btn, self.go, self.import_btn, self.export_btn]:
            b.setEnabled(not on)
        for b in (self.switch, self.remove_btn, self.reset_btn):
            b.setVisible(self.chart.editing)
        self.versions.setVisible(bool(self.chart.editing and self.chart.shape.editing_old))
        self.mark_btn.setVisible(bool(self.capture))
        self.name.setVisible(bool(self.capture))
        self.undo_btn.setEnabled(True)

    def edit(self, *, old=False, pair=None):
        if not self.chart.shape or self.host.worker:
            return
        if self.board:
            name = self.picker.currentData()
            if pair is None:
                pair = tuple(map(int,name.split(">"))) if name else ()
            if pair:
                from chest_graph import ShortcutGraph
                shape = ShortcutGraph(self.board.build(*pair))
            else:
                shape = self.chart.shape.draft()
            if shape.shortcut and shape.shortcut not in self.board.links:
                shape.saved_geometry = None
                shape.fresh_shortcut = True
            self.chart.shape = shape
            self.chart.overview = None
        else:
            self.chart.shape = self.chart.shape.old_draft() if old else self.chart.shape.draft()
        if old:
            self.versions.clear()
            self.versions.addItem("旧路径历史版本", None)
            versions = self.chart.shape.versions
            for i in reversed(range(len(versions))):
                self.versions.addItem(f"版本 {i + 1} · {versions[i]['time'][5:16]}", i)
            self.versions.setEnabled(bool(versions))
        self.chart.editing = True
        self.chart.setFocus()
        self.chart.set_profile(self.chart.profile)
        self.toggle_draft(True)
        self.changed()

    def restore_version(self, index):
        version = self.versions.itemData(index)
        if version is not None and self.chart.editing and self.chart.shape.editing_old:
            self.chart.shape.restore_version(version)
            self.versions.setCurrentIndex(0)
            self.chart.set_profile(self.chart.profile)
            self.changed()

    def adjust(self, action):
        getattr(self.chart.shape, action)()
        self.changed()

    def undo(self):
        if self.capture:
            if self.capture.lines:
                self.capture.lines.pop()
                self.capture.cuts.pop()
                self.record_info()
        else:
            self.adjust("undo")

    def record_info(self):
        self.update_save()
        self.undo_btn.setEnabled(bool(self.capture.lines))
        self.status.setText(
            f"录制中 · 已标记 {len(self.capture.lines)} 个 · 在宝箱 8 米内按 F7 标记，保存至最后一个标记。"
        )

    def record(self):
        if self.board:
            from PySide6.QtWidgets import QInputDialog
            text, ok = QInputDialog.getText(dialog_parent(self), "新建直连",
                f"输入起点和终点编号（1 至 {len(self.board.boxes)}），例如 1-3")
            if ok:
                try:
                    a,b = map(int,text.split("-"))
                    if not 1 <= a < b <= len(self.board.boxes):
                        raise ValueError()
                    self.edit(pair=(self.rows[a-1].line,self.rows[b-1].line))
                except ValueError:
                    self.status.setText("请按从小到大的顺序输入两个有效编号，例如 1-3")
            return
        if self.host.worker:
            return
        try:
            self.capture = chest_routes.Recording(
                self.host.frame,
                self.world,
                transfer_nodes(self.world),
                chests.remaining(self.by_world.get(self.world, {}), self.saved),
            )
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        if self.chart.profile:
            self.change_view()
        self.chart.shape = None
        self.chart.detours = {}
        self.chart.trace = self.capture.points
        self.chart.route = []
        self.chart.tracks = {}
        self.chart.transfers = {}
        self.chart.nodes = {self.capture.node.id: self.capture.node}
        self.name.setText(self.book.default_name())
        self.toggle_draft(True)
        self.down = False
        self.poll.start(25)
        self.host.timer.setInterval(90)
        self.record_info()

    def check_mark(self):
        down = bool(win32api.GetAsyncKeyState(win32con.VK_F7) & 0x8000)
        if down and not self.down and self.capture:
            try:
                if (
                    win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1]
                    == self.host.game_pid
                ):
                    self.mark()
            except pywintypes.error:
                pass
        self.down = down

    def mark(self):
        try:
            self.capture.observe(self.host.frame)
            self.capture.checkpoint()
            self.record_info()
        except ValueError as exc:
            self.status.setText(str(exc))

    def save(self):
        if not self.modified():
            return
        if self.chart.editing and hasattr(self.host, "terrain") and self.host.terrain.busy(self.chart, self.host.frame):
            self.status.setText("请在地形检查通过后保存。")
            return
        try:
            if self.capture:
                self.book.save(self.name.text(), self.capture.document())
            else:
                if hasattr(self.chart.shape,"save_network"):
                    self.chart.shape.save_network()
                else:
                    chest_routes.save_geometry(self.chart.shape)
        except (OSError, ValueError) as exc:
            self.chart.redraw()
            self.status.setText(str(exc))
            return
        warning = self.host.terrain.saved(self.chart) if hasattr(self.host, "terrain") else None
        self.cancel()
        self.status.setText(warning or "路径已保存，扫荡时自动匹配今日路线。")

    def cancel(self):
        if self.chart.editing and hasattr(self.host, "terrain") and self.host.terrain.chart is self.chart:
            self.host.terrain.close()
        if self.capture:
            self.poll.stop()
            self.host.timer.setInterval(225)
        self.capture = None
        self.chart.editing = False
        self.update_save()
        self.chart.trace = []
        self.chart.set_profile(self.chart.profile)
        self.toggle_draft(False)
        self.signature = None
        self.status.setText("已退出路径编辑")
        self.tick()

    def disconnect_feed(self):
        if self.feed:
            self.feed.__exit__(None, None, None)
            self.feed = None
        self.live_at = 0

    def refresh(self):
        if self.running:
            return
        self.signature = None
        self.live_at = 0
        self.status.setText("正在读取两张地图的宝箱…")
        self.tick()

    def select_world(self, world):
        self.world = world
        self.tabs.button(world).setChecked(True)
        self.signature = None
        self.render()

    def fit(self):
        self.chart.fit_pending = True
        self.chart.update()

    def focus_row(self, i):
        if 0 <= i < len(self.rows):
            self.list.selectRow(i)
            self.list.scrollToItem(self.list.item(i, 0))
            s = self.rows[i]
            self.chart.selected = s
            if not self.chart.editing:
                self.chart.center_on(s)
            self.detail.setText(f"宝箱{self.chart.chest_numbers[s.line]}   ·   X {s.x:.1f}   Y {s.y:.1f}   Z {s.z:.1f}")

    def start(self):
        if (
            self.busy()
            or self.host.worker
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
            if reason := self.host.ready_reason(f.world):
                self.status.setText(reason)
                return
            self.select_world(f.world)
            layouts = {}
            for w, active in (() if self.board else self.by_world.items()):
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
                None, chest_route=self.feed.file.stem, avoid_boss=self.host.boss_settings.avoid
            )
            self.run_layouts = layouts
        except (OSError, ValueError, RuntimeError, pywintypes.error) as exc:
            self.status.setText(str(exc))
            return
        self.tools.setEnabled(False)
        self.running = True
        self.import_btn.setEnabled(False)
        self.export_btn.setEnabled(False)
        for tab in self.tabs.buttons():
            tab.setEnabled(False)
        self.host.running(True)
        self.stop.show()
        self.go.hide()
        self.refresh_btn.setEnabled(False)
        self.status.setText(f"野生宝箱扫荡中 · {background.shortcut()} 停止")

    def tick(self):
        f = self.host.frame
        if self.running:
            self.status.setText(self.host.message.text())
            if not self.host.worker:
                self.tools.setEnabled(True)
                self.running = False
                self.run_layouts.clear()
                for tab in self.tabs.buttons():
                    tab.setEnabled(True)
                self.import_btn.setEnabled(True)
                self.export_btn.setEnabled(True)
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
        connected = (f and f.world in WORLDS and f.mode == "play"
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
            if not sample and not self.busy():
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
                elif sample.remote is not None and self.saved and not self.daily.finished():
                    self.daily.set_finished(True)
            if self.busy():
                self.chart.hero = f if connected and f.world == self.world else None
                if self.capture:
                    self.capture.observe(f)
                self.chart.update()
                return
            self.render()
            valid = bool(connected and self.feed and monotonic() - self.live_at < 1.5)
            self.go.setEnabled(
                valid and (self.left_count() > 0 or len(self.by_world) < len(WORLDS))
            )
            if not self.running and self.status.text().startswith(
                ("正在读取", "请连接游戏", "请先连接游戏")
            ):
                if sample:
                    self.status.setText("一键扫荡两张地图，已领取的宝箱今日自动跳过。")
                elif not connected:
                    self.status.setText("请连接游戏并返回大世界，自动读取宝箱。")
        except (ValueError, OSError, RuntimeError) as exc:
            self.go.setEnabled(False)
            self.status.setText(str(exc))

    def left_count(self):
        return sum(len(chests.remaining(b, self.saved)) for b in self.by_world.values())

    def change_pad_radius(self):
        try:
            daily_chests.save_pad_radius(self.pad_radius.value())
            self.signature = None
            self.render()
        except (OSError, ValueError) as exc:
            self.status.setText(f"传送半径设置失败 · {exc}")

    def render_daily(self, active, avoid):
        w, chart = self.world, self.chart
        path = daily_chests.filename(w)
        sig = (w, frozenset(active.values()), frozenset(self.saved.values()), avoid,
               path.stat().st_mtime_ns if path.exists() else None)
        self.pad_radius.setEnabled(not self.running and not self.host.worker)
        self.record_btn.setEnabled(True)
        if sig == self.signature:
            return
        same_world = self.board and self.board.world == w
        selected = getattr(chart.selected, "line", None) if same_world else None
        shortcut = self.picker.currentData() if same_world else None
        chart.avoid_boss = avoid
        chart.include_boss = False
        board = daily_chests.Board(w,active,self.saved)
        self.preview_legs = board.route(avoid)
        self.board = board
        self.record_btn.setText("新建直连")
        self.record_btn.setToolTip("按编号添加两个宝箱之间的路线，仅在它们连续待领取时生效")
        self.picker.setToolTip("选择要编辑的路线，扫荡时自动使用生效的直连")
        self.edit_btn.setText("编辑路径")
        self.edit_btn.setToolTip("编辑当前地图上的路线，修改后按今日待领宝箱重新规划")
        self.edit_btn.setEnabled(True)
        self.picker.clear()
        self.picker.addItem("宝箱路线", "")
        for name in board.links:
            a,b = map(int,name.split(">"))
            state = "生效" if name in board.used else "未生效"
            self.picker.addItem(f"直连 {board.numbers[a]} → {board.numbers[b]} · {state}",name)
        index = self.picker.findData(shortcut) if shortcut else -1
        if index > 0:
            self.picker.setCurrentIndex(index)
        self.delete_btn.setEnabled(index > 0)
        from chest_graph import ChestGraph
        chart.shape = ChestGraph(board,self.preview_legs)
        chart.detours, chart.tracks = {}, {}
        chart.selected = chart.route_start = None
        board.display(chart,self.preview_legs)
        self.rows = chart.spots
        self.update_rows()
        row = next((i for i, s in enumerate(self.rows) if s.line == selected), None)
        if row is not None:
            # Background terrain refinements must not pan away from the user's view.
            chart.selected = self.rows[row]
            self.list.selectRow(row)
        elif board.fallback:
            self.detail.setText(f"{len(board.fallback)} 处超出连通范围，已用备用路线补接")
        else:
            self.detail.setText("点击列表或地图图标定位 · 未实测点的高度为估算值")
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
        self.record_btn.setEnabled(bool(active) and bool(chart.hero))
        boxes = {b.id: b for b in saved}
        boxes.update(active)
        if daily_chests.supports(w, transfer_nodes(w)):
            return self.render_daily(active, avoid)
        sig = (w, frozenset(boxes.values()), avoid)
        claimed = {b.id for b in saved}
        if self.signature == sig:
            if claimed != chart.ignored:
                chart.ignored = claimed
                self.update_rows()
                chart.redraw()
            return
        nodes = transfer_nodes(w)
        self.book = chest_routes.library(w)
        self.picker.clear()
        for key, item in self.book.records.items():
            self.picker.addItem(item["name"] if key == "system" else "用户 · " + item["name"], key)
        self.picker.setCurrentIndex(self.picker.findData(self.book.selected))
        system = self.book.selected == "system"
        self.delete_btn.setEnabled(not system)
        self.edit_btn.setEnabled(False)
        legs, origin = chests.route_layout(
            w, boxes, nodes, avoid, frozen=self.run_layouts.get(w)
        )
        self.preview_legs = legs
        chart.shape = chest_routes.geometry(w, legs, nodes, origin) if system and legs else None
        if chart.shape and chart.shape.error:
            raise ValueError(chart.shape.error)
        self.edit_btn.setEnabled(bool(chart.shape))
        self.old_btn.setVisible(bool(chart.shape and chart.shape.alternatives))
        self.edit_btn.setToolTip("已编辑的当天路段优先使用，未编辑的路段沿用淡色旧路径。")
        execution = chart.shape.execution_edges() if chart.shape else []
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
                    execution[index].points
                    if chart.shape
                    else chart.tracks[point.line].points
                    if point.line in chart.tracks
                    else [origin, point],
                    w,
                    zones=chests.approach_zones(point),
                )
            prev = point
        self.rows = list(chart.route)
        numbers = self.daily.numbers(w, self.rows)
        chart.chest_numbers = numbers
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
            values = (
                str(numbers[s.line]),
                s.name,
                "—" if inactive or done else "录制"
                if s.line in chart.tracks
                else "传送"
                if transferred
                else "直达",
                "已领取" if done else "未刷新" if inactive else "待领取",
            )
            for j, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setTextAlignment(Qt.AlignCenter)
                if j == 1:
                    item.setIcon(QIcon(QPixmap.fromImage(chest_icon(s.kind))))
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
                item.setToolTip(f"宝箱{numbers[s.line]}   ·   X {s.x:.1f}   Y {s.y:.1f}   Z {s.z:.1f}")
                if self.board and s.line in self.board.estimated:
                    item.setToolTip(item.toolTip() + " · 高度估算")
                self.list.setItem(i, j, item)
        self.route_info.setText(
            f"待领 {len(self.rows) - len(chart.ignored) - len(chart.inactive)}/{len(self.rows)} · 传送 {len(chart.transfers)} 次"
        )
