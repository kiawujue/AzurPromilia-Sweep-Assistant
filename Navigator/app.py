import os
import subprocess
import sys
from pathlib import Path
from time import monotonic

import pywintypes
import win32api
import win32con
import win32gui
import win32process
from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QLockFile,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import airpath
import terrain_routes
from terrain_editor import TerrainEditor, Regeneration
import background
import rotation
import route_book as book
import route_preview
import safe_route
import sharing
import sweep
import task_paths
from boss_settings import Policy, Settings, has_boss
from bridge import Session
from catalogue_ui import (
    RARE_NAMES,
    PortraitTile,
    RareScrollHints,
    StationDelegate,
    StationHeader,
    set_rarity,
)
from catch_page import CatchPage
from chart import Chart
from dialog_style import dialog_parent, install_dialog_style
from editor import Editor
from following import XYZ
from icons import portrait
from kibo_cache import KiboCache
from launch import CANCEL, ensure_admin, finished, start
from loading import Loading
from model import (
    APP_NAME,
    BASE,
    DATA,
    FORMS,
    RARITIES,
    RARITY_ORDER,
    STATE,
    WORLDS,
    ReaderTimeout,
    alive,
    game_pid,
    nearest,
    read,
    refresh_text,
    snapshot,
    spawn_groups,
    status_for,
    sync_positions,
)
from multi_check import CheckDrag
from path_library import Capture, Library
from records import History
from region_bosses import boss_for
from run_log import RunLog
from scaled_window import ScaledWindow
from system_path import Shape
from tasks import Tasks, route_empty
from theme import (
    ASSETS,
    HOME_PAGE,
    LOG_PAGE,
    TRICK_PAGE,
    STYLE,
    ComboBox,
    icon,
    nav_icon,
    paint_sky,
    sync_scroll_widgets,
)
from userdata import (
    HEIGHT_RANGE,
    STRICT_HEIGHT_FILE,
    STRICT_NAVIGATION,
    read_strict_height,
)

BOSS_SETTING = DATA / "routes" / "avoid-boss.json"


def label(text, style="hint"):
    a = QLabel(text)
    a.setObjectName(style)
    return a


class HeightInput(QDoubleSpinBox):
    def sizeHint(self):
        size = super().sizeHint()
        metrics = self.lineEdit().fontMetrics()
        # Leave room for both arrow buttons and the widest accepted decimal.
        digits = max(metrics.horizontalAdvance(str(i)) for i in range(10))
        width = 3 * digits + metrics.horizontalAdvance(self.locale().decimalPoint())
        size.setWidth(max(size.width(), width + 56, 94))
        size.setHeight(max(size.height(), metrics.height() + 16))
        return size

    def minimumSizeHint(self):
        return self.sizeHint()

    def textFromValue(self, value):
        return self.locale().toString(value, "f", 0 if float(value).is_integer() else 1)


def line(parent):
    box = QHBoxLayout()
    box.setSpacing(10)
    parent.addLayout(box)
    return box


def card(parent, weight):
    frame = QFrame()
    frame.setObjectName("card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(13, 14, 13, 13)
    layout.setSpacing(10)
    parent.addWidget(frame, weight)
    return layout


def table(columns, header_type=None):
    t = QTableWidget(0, len(columns))
    if header_type:
        t.setHorizontalHeader(header_type(t))
    t.setHorizontalHeaderLabels(columns)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    sync_scroll_widgets(t)
    t.setShowGrid(False)
    t.verticalHeader().hide()
    t.verticalHeader().setDefaultSectionSize(40)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    t.horizontalHeader().setMinimumSectionSize(28)
    return t


def fill(t, rows, selected=0):
    t.blockSignals(True)
    t.setRowCount(len(rows))
    for i, row in enumerate(rows):
        for j, val in enumerate(row):
            item = QTableWidgetItem(str(val))
            item.setTextAlignment(Qt.AlignCenter)
            t.setItem(i, j, item)
    if rows:
        t.setCurrentCell(selected, 0)
        t.selectRow(selected)
        t.scrollToItem(t.item(selected, 0), QAbstractItemView.PositionAtCenter)
    t.blockSignals(False)


def group_avatar(forms):
    # Overlap the three portraits slightly to fit the five-column catalogue.
    pix = QPixmap(140, 104)
    pix.setDevicePixelRatio(2)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.SmoothPixmapTransform)
    size = 42 if len(forms) == 2 else 34
    for i, pet in enumerate(forms):
        if len(forms) == 4:
            x, y = 5 + 29 * (i % 2), -2 + 23 * (i // 2)
            size = 30
        else:
            x = round(i * (70 - size) / max(1, len(forms) - 1))
            y = (52 - size) // 2 + (4 if i % 2 else -4)
        painter.drawImage(QRectF(x, y, size, size), portrait(pet))
    painter.end()
    return pix


class App(QWidget):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        compact = event.size().width() < 1200
        if hasattr(self, "pages") and getattr(self, "_compact_nav", None) != compact:
            self._compact_nav = compact
            for tab in self.pages.buttons():
                tab.setIconSize(QSize(0, 0) if compact else QSize(20, 20))
                tab.setStyleSheet("QPushButton#navTab {font-size:13px;padding:8px 3px;}" if compact else "")

    def paintEvent(self, event):
        paint_sky(self)

    def __init__(self, history_path=None):
        super().__init__()
        install_dialog_style(QApplication.instance())
        self.setObjectName("root")
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(1030, 600)
        geometry = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1420, geometry.width() - 20), min(850, geometry.height() - 50))
        self.setWindowIcon(QIcon(str(ASSETS / "brand.svg")))
        self.setStyleSheet(STYLE)
        self.history = History(history_path)
        self.slot_versions = {}
        self.catalog = spawn_groups()
        self.kibo = KiboCache(self.catalog, self.history)
        self.recovery_baseline = None
        self.pet = None
        self.session = Session()
        self.isolation = background.RunIsolation()
        self.route_publisher = route_preview.Publisher()
        self.terrain = TerrainEditor()
        self.survey = Regeneration()
        self.connect_started = None
        self.frame = None
        self.live = {}
        self.worker = None
        self.spot = None

        self.capture = None
        self.saved_path = []
        self.path = []
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 11, 16, 12)
        outer.setSpacing(11)
        top = QGridLayout()
        top.setHorizontalSpacing(10)
        top.setColumnStretch(0, 1)
        top.setColumnStretch(2, 1)
        outer.addLayout(top)
        identity = QHBoxLayout()
        identity.setSpacing(8)
        top.addLayout(identity, 0, 0, Qt.AlignLeft)
        brand = QLabel()
        brand.setPixmap(self.windowIcon().pixmap(QSize(50, 50), self.devicePixelRatioF()))
        identity.addWidget(brand)
        wordmark = QVBoxLayout()
        wordmark.setSpacing(0)
        wordmark.addWidget(label(APP_NAME, "brandTitle"))
        wordmark.addWidget(label("AZUR PROMILIA", "brandNote"))
        identity.addLayout(wordmark)
        self.nav = QFrame()
        self.nav.setObjectName("nav")
        buttons = QHBoxLayout(self.nav)
        buttons.setContentsMargins(5, 5, 5, 5)
        buttons.setSpacing(3)
        self.pages = QButtonGroup(self)
        for index, (title, glyph) in enumerate(
            zip(
                ("奇波扫荡", "战斗方案", "定时任务", "自动捕捉", "野生宝箱", "家园中枢", "奇波特技", "运行日志"),
                ("compass", "swords", "clock", "target", "chest", "home", "star", "list"),
            )
        ):
            tab = QPushButton(nav_icon(glyph), title)
            tab.setIconSize(QSize(20, 20))
            tab.setObjectName("navTab")
            tab.setCheckable(True)
            tab.setCursor(Qt.PointingHandCursor)
            self.pages.addButton(tab, index)
            buttons.addWidget(tab)
        self.pages.button(0).setChecked(True)
        self.pages.idClicked.connect(self.switch_page)
        top.addWidget(self.nav, 0, 1)
        self.editor = None
        self.tasks = None
        self.catch_page = None
        self.chest_page = None
        self.home_page = None
        self.trick_page = None
        self.refresh_deadline = None
        self.stack = QStackedWidget()
        outer.addWidget(self.stack, 1)
        for _ in self.pages.buttons():
            page = QWidget()
            self.stack.addWidget(page)
            layout = QVBoxLayout(page)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(10)
        self.run_log = RunLog(self.stack.widget(LOG_PAGE))
        self.home_active = False
        self.home_pending = []
        self.home_reading = []
        self.run_log.home_stop.connect(lambda n: self.queue_home(f"第 {n} 站结束"))
        self.stack.widget(LOG_PAGE).layout().addWidget(self.run_log)
        self.run_log.stop.clicked.connect(self.stop_from_log)
        from route_overview import Overview

        self.overview = Overview(self)
        self.run_log.map_toggle.clicked.connect(self.overview.toggle)
        outer = self.stack.widget(0).layout()
        session = QFrame()
        session.setObjectName("session")
        details = QHBoxLayout(session)
        details.setContentsMargins(12, 5, 12, 5)
        status = QVBoxLayout()
        status.setSpacing(1)
        details.addLayout(status, 1)
        self.state = label("正在检查连接", "connection")
        self.state.setMaximumWidth(158)
        self.state.setTextFormat(Qt.PlainText)
        status.addWidget(self.state)
        self.active_plan = label("", "activePlan")
        self.active_plan.setTextFormat(Qt.PlainText)
        status.addWidget(self.active_plan)
        try:
            self.show_plan_name(rotation.load_book().active)
        except (OSError, ValueError):
            self.active_plan.setText("战斗方案读取失败")
        self.connect = QPushButton("连接游戏")
        self.disconnect_pending = False
        self.connect.clicked.connect(self.toggle_connection)
        self.connect.setCursor(Qt.PointingHandCursor)
        details.addWidget(self.connect)
        self.connect.setToolTip("自动识别蓝色星原进程，未识别时手动选择窗口")
        self.reconnect = None
        top.addWidget(session, 0, 2, Qt.AlignRight)
        self.worldbar = line(outer)
        self.tabs = QButtonGroup(self)
        for w, name in WORLDS.items():
            tab = QPushButton(nav_icon("pin"), name)
            tab.setObjectName("region")
            tab.setCheckable(True)
            tab.setCursor(Qt.PointingHandCursor)
            self.worldbar.addWidget(tab)
            self.tabs.addButton(tab, w)
        self.tabs.idClicked.connect(self.choose_world)
        self.boss_settings = Settings(BOSS_SETTING)
        self.avoid_check = QCheckBox("绕开其他 BOSS")
        self.avoid_check.setCursor(Qt.PointingHandCursor)
        self.avoid_check.setToolTip(
            "对两张地图生效。勾选「扫荡 BOSS」时只绕开其他种族，否则连本族 BOSS 一起绕开。"
        )
        self.avoid_check.clicked.connect(self.set_avoidance)
        self.worldbar.addSpacing(10)
        self.worldbar.addWidget(self.avoid_check)
        self.preview_check = QCheckBox("游戏内显示路径")
        self.preview_check.setChecked(route_preview.SETTING.is_file())
        self.preview_check.setCursor(Qt.PointingHandCursor)
        self.preview_check.setToolTip("显示当前路线。定时任务显示游戏所在地图的全部任务路线，粉色为混合路段。")
        self.preview_check.clicked.connect(self.toggle_preview)
        box = self.overview.preview_check
        box.setToolTip(self.preview_check.toolTip())
        box.setChecked(self.preview_check.isChecked())
        self.preview_check.toggled.connect(box.setChecked)
        box.toggled.connect(self.preview_check.setChecked)
        box.clicked.connect(self.toggle_preview)
        self.worldbar.addWidget(self.preview_check)
        self.strict_check = QCheckBox("精密导航")
        self.strict_check.setChecked(STRICT_NAVIGATION.is_file())
        self.strict_check.setCursor(Qt.PointingHandCursor)
        self.strict_check.setToolTip("沿路线升降，右侧可调整允许的高度误差。下次任务生效。")
        self.strict_check.clicked.connect(self.toggle_strict)
        self.worldbar.addWidget(self.strict_check)
        self.height_inputs = []
        self.strict_height = read_strict_height()
        self.add_height_input(self.worldbar, self.strict_check)
        self.preview_timer = QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.timeout.connect(self.sync_preview)
        self.worldbar.addStretch()
        self.summary = label("", "summary")
        self.worldbar.addWidget(self.summary)
        body = line(outer)
        body.setSpacing(12)
        outer.setStretchFactor(body, 1)
        left = card(body, 30)
        guide = line(left)
        book_icon = QLabel()
        book_icon.setPixmap(
            icon("book", "#2462ce", 21).pixmap(QSize(21, 21), self.devicePixelRatioF())
        )
        guide.addWidget(book_icon)
        guide.addWidget(label("奇波图鉴", "sub"))
        guide.addStretch()
        self.refresh_button = QPushButton(icon("refresh"), "刷新")
        self.refresh_button.setShortcut(QKeySequence("F5"))
        self.refresh_button.setToolTip("重新读取奇波数据  ·  F5")
        self.refresh_button.setStyleSheet("padding:5px 14px")
        self.refresh_button.clicked.connect(self.request_refresh)
        guide.addWidget(self.refresh_button)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索名称或物种 ID")
        self.search.addAction(icon("search", "#6685ab"), QLineEdit.LeadingPosition)
        self.find_pet = QShortcut(QKeySequence.Find, self.stack.widget(0))
        self.find_pet.activated.connect(self.search.setFocus)
        self.find_pet.activated.connect(self.search.selectAll)
        self.search.setToolTip("查找奇波  ·  Ctrl+F")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter)
        left.addWidget(self.search)
        modes = line(left)
        modes.setSpacing(4)
        self.views = QButtonGroup(self)
        for index, name in [(book.NAME, "名称"), (book.FAMILY, "种族")]:
            button = QPushButton(name)
            button.setCheckable(True)
            button.setStyleSheet("padding:6px 4px")
            self.views.addButton(button, index)
            modes.addWidget(button)
        self.views.button(0).setChecked(True)
        self.by_name = self.views.button(book.NAME)
        self.by_family = self.views.button(book.FAMILY)
        self.by_family.setToolTip("合并同一进化链，重复位置只扫荡一次")
        self.views.idClicked.connect(self.refresh_view)

        self.pets = table([""] * 5)
        self.pets.horizontalHeader().hide()
        self.pets.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.pets.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.pets.setObjectName("pets")
        self.pets.setMinimumWidth(250)
        self.pets.setMouseTracking(True)
        self.pets.setAccessibleName("奇波图鉴")
        self.pets.setCursor(Qt.PointingHandCursor)
        self.pets.horizontalHeader().setMinimumSectionSize(28)
        self.pets.verticalHeader().setDefaultSectionSize(100)
        self.pets.currentCellChanged.connect(self.choose_pet)
        self.pets.viewport().installEventFilter(self)
        self.reflow = QTimer(self)
        self.reflow.setSingleShot(True)
        self.reflow.timeout.connect(self.fit_catalogue)
        left.addWidget(self.pets, 1)
        self.pet_hints = RareScrollHints(self.pets, self.stack.widget(0), offset=15)
        self.no_matches = label("没有匹配的奇波，试试其他名称。")
        self.no_matches.setWordWrap(True)
        self.no_matches.setAlignment(Qt.AlignCenter)
        left.addWidget(self.no_matches, 1)
        mid = card(body, 33)
        names = line(mid)
        names.setSpacing(6)
        self.avatar = QLabel()
        self.avatar.setFixedSize(48, 48)
        self.avatar.setObjectName("guideAvatar")
        self.avatar.setAlignment(Qt.AlignCenter)
        names.addWidget(self.avatar)
        self.title = label("", "sub")
        self.title.setWordWrap(True)
        names.addWidget(self.title, 1)
        self.test_path_button = QPushButton("测试路径")
        self.test_path_button.setToolTip("按当前路径依次经过所有站点，包括已清空的站点。不战斗、不捕捉，Esc 停止。")
        self.test_path_button.clicked.connect(lambda: self.start_sweep(test_path=True))
        names.addWidget(self.test_path_button)
        self.sweep_button = QPushButton(icon("play", "white"), "一键扫荡")
        self.sweep_button.setObjectName("sweep")
        self.sweep_button.clicked.connect(self.start_sweep)
        names.addWidget(self.sweep_button)
        modes = line(mid)
        self.evolution = label("")
        self.evolution.setWordWrap(True)
        modes.addWidget(self.evolution, 1)
        self.include_boss = QCheckBox("扫荡 BOSS")
        self.include_boss.setCursor(Qt.PointingHandCursor)
        self.include_boss.clicked.connect(self.change_boss_policy)
        modes.addWidget(self.include_boss)
        self.include_boss.setToolTip(
            "仅对当前图鉴项生效。勾选后扫荡匹配的 BOSS 站点，并允许经过本族 BOSS 范围。"
        )
        self.sweep_hint = label("")
        self.sweep_hint.setStyleSheet("color:#99531e;font-size:12px;")
        self.sweep_hint.setWordWrap(True)
        mid.addWidget(self.sweep_hint)

        self.places = table(["类型", "数量", "刷新状态", "稀有度", "路径类型", "忽略"], StationHeader)
        self.places.setObjectName("places")
        self.places.setItemDelegate(StationDelegate(self.places))
        self.places.setCursor(Qt.PointingHandCursor)
        self.places.setMouseTracking(True)
        self.places.setAccessibleName("扫荡点位")
        self.places.setToolTip("点击行定位到地图 · 点击任意表头排序，再次点击反向排序")
        self.places.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.ignore_drag = CheckDrag(self.places, self.apply_ignores)
        fixed_widths = {0: 61, 1: 44, 2: 63, 4: 62, 5: 39}
        for col, width in fixed_widths.items():
            self.places.horizontalHeader().setSectionResizeMode(col, QHeaderView.Fixed)
            self.places.setColumnWidth(col, width)
        # Leave the stretch column space for four bold glyphs even with the scrollbar.
        self.places.setMinimumWidth(sum(fixed_widths.values()) + 68 + 8)
        self.sort_column = 0
        self.descending = False
        header = self.places.horizontalHeader()
        header.setSectionsClickable(True)
        header.setSortIndicator(0, Qt.AscendingOrder)
        header.sectionClicked.connect(self.sort_places)
        self.places.itemSelectionChanged.connect(self.choose_spot)
        self.places.cellClicked.connect(self.locate_spot)
        mid.addWidget(self.places)
        self.place_hints = RareScrollHints(self.places, self.stack.widget(0), offset=20)
        self.status_line = label("")
        self.status_line.setWordWrap(True)
        mid.addWidget(self.status_line)
        self.composition = label("")
        self.composition.setWordWrap(True)
        mid.addWidget(self.composition)

        right = card(body, 37)
        exchange = line(right)
        self.import_route_button = QPushButton("导入路径")
        self.export_route_button = QPushButton("导出路径")
        self.import_route_button.setToolTip("自动识别地图、奇波及名称或种族类别，新增为用户路径")
        self.export_route_button.setToolTip("仅导出图鉴当前选中奇波的当前路径")
        self.import_route_button.clicked.connect(self.import_route)
        self.export_route_button.clicked.connect(self.export_route)
        for control in (self.import_route_button, self.export_route_button):
            control.setStyleSheet("padding:6px 10px;")
            exchange.addWidget(control)
        exchange.addStretch()
        tools = line(right)
        tools.setSpacing(5)
        self.map_views = QButtonGroup(self)
        for i, title in enumerate(("上下联动", "放大高度")):
            view = QPushButton(nav_icon("mountain" if i else "map"), title)
            view.setStyleSheet("padding:6px 8px;")
            view.setCheckable(True)
            tools.addWidget(view)
            self.map_views.addButton(view, i)
        self.map_views.button(0).setChecked(True)
        self.map_views.idClicked.connect(self.change_map)
        tools.addStretch()
        self.shapes = {}
        self.chart = Chart()
        self.chart.picked.connect(self.pick)

        def button(row, text, slot):
            b = QPushButton(text)
            row.addWidget(b)
            b.clicked.connect(slot)
            return b

        self.pen = button(tools, "编辑路径", self.begin_system_edit)
        self.pen.setToolTip("编辑默认路径或已录制的用户路径")
        self.pen.setStyleSheet("padding:6px 8px;")
        self.pen.setIcon(icon("edit"))
        expand = button(tools, "", self.chart.enlarge)
        expand.setIcon(icon("expand"))
        expand.setAccessibleName("放大地图")
        expand.setToolTip("放大地图")
        expand.setStyleSheet("padding:7px;")
        self.chart.edited.connect(self.update_system_edit)
        right.addWidget(self.chart.combined(), 1)
        self.pen_bar = QWidget()
        self.pen_bar.setStyleSheet("QPushButton {padding:7px 6px;}")
        pen_tools = QHBoxLayout(self.pen_bar)
        pen_tools.setSpacing(4)
        pen_tools.setContentsMargins(0, 0, 0, 0)
        self.wire_mode = button(pen_tools, "顶点编辑", lambda: self.toggle_wiring(False))
        self.line_mode = button(pen_tools, "线编辑", lambda: self.toggle_wiring(True))
        for mode_button in (self.wire_mode, self.line_mode):
            mode_button.setCheckable(True)
            mode_button.setStyleSheet("QPushButton:checked {background:#1666c5;color:white}")
        self.undo_curve = button(pen_tools, "撤销", self.undo_system)
        self.remove_curve = button(pen_tools, "删点", self.delete_vertex)
        button(pen_tools, "重置", self.reset_system).setToolTip(
            "恢复默认路线或录制原轨迹，保存后生效"
        )
        pen_tools.addStretch()
        button(pen_tools, "取消", self.cancel_system)
        self.save_system_button = button(pen_tools, "保存", self.save_system)
        self.save_system_button.setObjectName("sweep")
        self.save_system_button.setShortcut(QKeySequence.Save)
        self.save_system_button.setEnabled(False)
        right.addWidget(self.pen_bar)
        self.pen_bar.hide()
        options = line(right)
        self.system = QRadioButton("默认路径")
        self.use = QRadioButton("用户路径")
        options.addWidget(self.system)
        options.addWidget(self.use)
        self.system.setChecked(True)
        self.system.toggled.connect(self.preview)
        options.addStretch()
        self.terrain_check = QCheckBox("自动避障")
        self.terrain_check.setChecked(not airpath.DISABLED.is_file())
        self.terrain_check.setCursor(Qt.PointingHandCursor)
        self.terrain_check.setToolTip(
            "在生成或编辑路径时检查地形，自动添加绕行顶点、抬高或降低。"
            "任务执行时仅跟随已生成的路线，不再检查净空。"
            "Ctrl+Z 可同时撤销编辑和自动修正。已生成的路线保持不变，需要更新时点击重新生成。"
        )
        self.terrain_check.clicked.connect(self.toggle_terrain)
        toggle = self.overview.terrain_check
        toggle.setChecked(self.terrain_check.isChecked())
        toggle.setToolTip(self.terrain_check.toolTip())
        self.terrain_check.toggled.connect(toggle.setChecked)
        toggle.toggled.connect(self.terrain_check.setChecked)
        toggle.clicked.connect(self.toggle_terrain)
        options.addWidget(self.terrain_check)
        self.regenerate_button = button(options, "重新生成", self.regenerate_path)
        self.regenerate_button.setToolTip("使用当前地图已加载的地形重新生成附近的系统路径。覆盖前会提示。")
        self.generate_button = button(options, "生成绕行", self.generate_detour)
        hint = "选择终点，或默认从离角色最近的起点计算。预览后可应用到草稿，支持撤销。"
        self.generate_button.setToolTip(hint)
        self.generate_button.hide()
        self.overview.generate_button.setToolTip(hint)
        self.record_button = button(options, "录制路径", self.start_capture)
        self.record_button.setIcon(icon("record", "#275db7"))
        self.record_button.setToolTip("沿实地轨迹录制新路径，按 F7 标记到站")
        self.hotkey = QTimer(self)
        self.hotkey.timeout.connect(self.check_mark)
        self.saved_panel = QWidget()
        saved = QHBoxLayout(self.saved_panel)
        saved.setContentsMargins(0, 0, 0, 0)
        saved.addWidget(label("已存路径"))
        self.picker = ComboBox()
        self.picker.setMinimumContentsLength(3)
        self.picker.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.picker.activated.connect(self.switch_record)
        saved.addWidget(self.picker, 1)
        button(saved, "重命名", self.rename_path)
        button(saved, "删除", self.delete_path).setStyleSheet("color:#a34132;padding:8px 10px;")
        right.addWidget(self.saved_panel)
        self.actions = QWidget()
        self.actions.setStyleSheet("QPushButton {padding:6px 6px;} QLineEdit {padding:6px 5px;}")
        actions = QHBoxLayout(self.actions)
        actions.setContentsMargins(0, 0, 0, 0)
        self.route_name = QLineEdit()
        self.route_name.setMinimumWidth(56)
        self.route_name.setPlaceholderText("路径名，如世界等级 5")
        self.route_name.setMaxLength(40)
        actions.addWidget(self.route_name, 1)
        self.mark_button = button(actions, "标记到站 F7", self.mark_station)
        button(actions, "撤销", self.undo)
        button(actions, "取消", self.cancel)
        self.save_record = button(actions, "保存路径", self.save_path)
        self.save_record.setShortcut(QKeySequence.Save)
        self.save_record.setObjectName("primary")
        self.save_record.setEnabled(False)
        self.route_name.textChanged.connect(self.update_record_button)
        self.route_name.returnPressed.connect(self.save_record.click)
        right.addWidget(self.actions)
        self.actions.hide()
        self.route_note = label("")
        self.route_note.setWordWrap(True)
        self.route_note.setStyleSheet("font-size:12px")
        right.addWidget(self.route_note)
        bottom = line(outer)
        self.message = label("按地图编号依次扫荡，未刷新时保持骑乘经过。")
        self.message.setWordWrap(True)
        bottom.addWidget(self.message, 1)
        self.go = button(bottom, "停止扫荡", self.stop)
        self.go.setObjectName("stop")
        self.go.hide()
        self.stop_hint = label("Esc  停止扫荡")
        bottom.addWidget(self.stop_hint)
        for control in self.findChildren(QPushButton) + self.findChildren(QRadioButton):
            control.setCursor(Qt.PointingHandCursor)
        self.world = 100
        self.poll()
        self.computed_conditions = {}
        self.book = {}
        self.pools = {}
        self.precompute()
        self.choose_world(self.frame.world if self.frame and self.frame.world in WORLDS else 100)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.poll)
        self.timer.start(225)

    def solve(self, heading, work):
        timer = getattr(self, "timer", None)
        if timer:
            timer.stop()
        try:
            return Loading(self if self.isVisible() else None, heading).solve(work)
        finally:
            if timer:
                timer.start()

    @property
    def boss_policy(self):
        return self.entries[self.pet].policy if self.pet else Policy(avoid=self.boss_settings.avoid)

    def sync_boss_controls(self):
        enabled = not self.worker and self.draft is None and not self.chart.editing
        visible = self.pet is not None and has_boss(self.world, self.pet)
        self.include_boss.setVisible(visible)
        self.include_boss.setEnabled(enabled and visible)
        self.include_boss.setChecked(visible and self.boss_policy.include)
        self.avoid_check.setEnabled(enabled)
        self.avoid_check.setChecked(self.boss_settings.avoid)

    def set_avoidance(self, enabled):
        if self.worker or self.draft is not None or self.chart.editing:
            self.sync_boss_controls()
            return
        if enabled == self.boss_settings.avoid:
            return
        # The global switch changes both maps. Revert the whole plan set on
        # solver or disk errors so queued tasks use the same policy as the UI.
        old = self.book.copy(), self.pools.copy(), self.computed_conditions.copy()
        try:
            self.precompute(settings=self.boss_settings.with_avoidance(enabled))
            self.boss_settings.set_avoidance(enabled)
        except (RuntimeError, OSError, ValueError) as exc:
            self.book, self.pools, self.computed_conditions = old
            self.sync_boss_controls()
            self.message.setText(f"未更改全局绕行设置 · {exc}")
            return
        self.entries = self.book[self.world, self.mode]
        self.groups = {p: entry.spots for p, entry in self.entries.items()}
        self.ignored = self.entries[self.pet].ignored if self.pet else set()
        self.sync_boss_controls()
        self.preview()
        self.message.setText(
            "两张地图均已开启「绕开其他 BOSS」。只有勾选「扫荡 BOSS」的图鉴项可经过本族 BOSS。"
            if enabled
            else "已为两张地图关闭「绕开其他 BOSS」。"
        )

    def recompute_item(self, ignored, policy, *, scope=None):
        # The task map may show another world or family than the catalogue.
        world, mode, pet = scope or (self.world, self.mode, self.pet)
        spots = self.book[world, mode][pet].spots
        target, nodes = None if mode == book.FAMILY else pet, self.pools[world]
        name = book.title(pet, mode)

        def recompute(report):
            report(0, 1, name)
            entry = book.compute(spots, target, ignored, nodes, policy=policy)
            report(1, 1, f"{name} · {len(entry.legs)} 站")
            return entry

        return self.solve("正在重新规划扫荡路径", recompute)

    def change_boss_policy(self):
        policy = Policy(include=self.include_boss.isChecked(), avoid=self.boss_settings.avoid)
        if (
            self.include_boss.isHidden()
            or not self.pet
            or self.worker
            or self.draft is not None
            or self.chart.editing
        ):
            self.sync_boss_controls()
            return
        if policy == self.boss_policy:
            return
        key = self.world, self.mode, self.pet
        try:
            entry = self.recompute_item(self.ignored, policy)
            self.boss_settings.set(*key, policy)
        except (RuntimeError, OSError, ValueError) as exc:
            self.sync_boss_controls()
            self.message.setText(f"未更改 BOSS 设置 · {exc}")
            return
        self.entries[self.pet] = entry
        self.sync_boss_controls()
        self.preview()
        target = (
            "扫荡本族 BOSS"
            if policy.include
            else "绕开全部 BOSS"
            if policy.avoid
            else "跳过本族 BOSS 站点"
        )
        self.message.setText(f"{book.title(self.pet, self.mode)} · {target}")

    def precompute(self, worlds=WORLDS, *, settings=None):
        cached = [self.kibo.by_world[w] for w in worlds if w in self.kibo.by_world]
        if len(cached) > 1:
            for w in worlds:
                self.precompute([w], settings=settings)
            return
        catalog, frame = self.catalog, cached[0] if cached else None
        entries, pools = book.prepare(
            catalog,
            frame,
            worlds=worlds,
            existing=self.book,
            solve=self.solve,
            settings=self.boss_settings if settings is None else settings,
        )
        self.book.update(entries)
        self.pools.update(pools)
        for w in worlds:
            self.computed_conditions[w] = self.active_conditions(
                [s for s in catalog.values() if s.world == w]
            )

    @property
    def mode(self):
        return self.views.checkedId()

    @property
    def target_pet(self):
        return None if self.mode == book.FAMILY else self.pet

    def choose_world(self, w):
        self.world = w
        self.chart.set_world(w)
        self.tabs.button(w).setChecked(True)
        self.world_areas = [s for s in self.catalog.values() if s.world == w]
        self.conditions = self.active_conditions()
        if self.conditions != self.computed_conditions.get(w):
            self.precompute([w])
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.filter()

    def active_conditions(self, areas=None):
        return {
            (s.object_id, st[0], frame.born.get(s.object_id))
            for s in (self.world_areas if areas is None else areas)
            if (s.conditional or s.roaming)
            and (frame := self.kibo.by_world.get(s.world))
            and (st := snapshot(s, frame))
        }

    def refresh_view(self):
        if self.pet:
            chain = FORMS[self.pet]["chain"]
            if self.mode == book.FAMILY:
                self.pet = chain[-1]
            else:
                self.pet = next(
                    (k for k in reversed(chain) if k in self.book[self.world, book.NAME]), None
                )
        self.filter()

    def filter(self):
        self.invalid_lines = book.read_ignored(book.invalid_file(self.world))
        word = self.search.text().strip()
        self.entries = self.book[self.world, self.mode]
        self.groups = {pet: entry.spots for pet, entry in self.entries.items()}

        def matches(pet):
            forms = FORMS[pet]["chain"] if self.mode == book.FAMILY else [pet]
            return word in book.title(pet, self.mode) or any(
                word in str(k) or word in FORMS[k]["name"] or word in (FORMS[k]["bwiki"] or "")
                for k in forms
            )

        self.ids = [k for k in sorted(self.groups) if matches(k)]

        self.pets.setVisible(bool(self.ids))
        self.no_matches.setVisible(not self.ids)
        self.populate_tiles(self.pets.columnCount())
        self.choose_pet()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Resize and watched is self.pets.viewport():
            self.reflow.start(0)
        return super().eventFilter(watched, event)

    def fit_catalogue(self):
        if not self.pets.isVisible() or not hasattr(self, "ids"):
            return
        # Reserve the scrollbar even when filtering to a single row.
        cols = max(3, min(5, (self.pets.width() - 8) // 72))
        if cols != self.pets.columnCount():
            self.populate_tiles(cols)
            self.update_status()

    def populate_tiles(self, cols):
        # Resize only the portrait grid. Never reload the sweep, deselect a
        # recorded route or drop an in-progress system edit during a resize.
        self.pets.blockSignals(True)
        self.pets.clearContents()
        self.pets.setColumnCount(cols)
        self.pets.setRowCount((len(self.ids) + cols - 1) // cols)
        self.tiles = {}
        for i, pet in enumerate(self.ids):
            tile = PortraitTile()
            layout = QVBoxLayout(tile)
            layout.setSpacing(0)
            layout.setContentsMargins(2, 5, 2, 4)
            pic = QLabel()
            pic.setAlignment(Qt.AlignCenter)
            forms = FORMS[pet]["chain"]
            if self.mode == book.FAMILY and len(forms) > 1:
                pic.setPixmap(group_avatar(forms).scaledToWidth(128, Qt.SmoothTransformation))
            else:
                pic.setPixmap(
                    QPixmap.fromImage(portrait(pet)).scaled(
                        50, 50, Qt.KeepAspectRatio, Qt.SmoothTransformation
                    )
                )
            layout.addWidget(pic)
            name = QLabel()
            name.setStyleSheet("font-size:12px")
            name.setAlignment(Qt.AlignCenter)
            name.setWordWrap(True)
            layout.addWidget(name)
            self.pets.setItem(*divmod(i, cols), QTableWidgetItem())
            self.pets.setCellWidget(*divmod(i, cols), tile)
            self.tiles[pet] = (tile, name)
        i = self.ids.index(self.pet) if self.pet in self.ids else 0
        self.pets.setCurrentCell(*divmod(i, cols))
        if self.ids:
            self.pets.scrollToItem(self.pets.item(*divmod(i, cols)))
        self.pets.blockSignals(False)

    def choose_pet(self):
        i = self.pets.currentRow() * self.pets.columnCount() + self.pets.currentColumn()
        if i >= len(self.ids) and self.ids:
            self.pets.setCurrentCell(*divmod(len(self.ids) - 1, self.pets.columnCount()))
            return
        pet = self.ids[i] if 0 <= i < len(self.ids) else None
        self.pet = self.chart.pet = pet
        self.sync_boss_controls()
        self.saved_path = []
        self.path_file = sweep.drawing(self.world, pet, self.views.checkedId())
        self.chart.family = self.mode == book.FAMILY
        self.ignore_file = book.ignore_file(self.world, self.mode, pet)
        self.ignored = self.entries[pet].ignored if pet else set()
        self.load_user_path(select=True)
        self.avatar.setVisible(bool(pet))
        if pet:
            self.avatar.setPixmap(
                QPixmap.fromImage(portrait(pet)).scaled(
                    42, 42, Qt.KeepAspectRatio, Qt.SmoothTransformation
                )
            )
        spots = self.groups[pet] if pet else []
        self.chart.spots = spots
        form = FORMS.get(pet)
        self.title.setText(book.title(pet, self.mode) if form else "未找到奇波")
        if form:
            chain = " → ".join(FORMS[k]["name"] for k in form["chain"])
            self.evolution.setText(
                f"{form['stage']}   ·   {chain}"
                + ("   ·   野外捕捉待核实" if form["capture"] == "待核实" else "")
            )
        else:
            self.evolution.clear()

        self.preview()

    def excluded(self):
        return sweep.excluded_lines(self.groups.get(self.pet, []), self.target_pet, self.ignored)

    def load_user_path(self, select=False):
        self.path_error = ""
        self.saved_path = []
        self.tracks = {}
        self.recorded_transfers = []
        legacy = (
            self.path_file.with_name(f"sweep-{self.world}-{self.pet}-0.json")
            if self.mode == book.NAME
            else None
        )
        self.library = None
        self.picker.clear()
        try:
            self.library = Library(self.path_file, legacy)
            for key, r in self.library.records.items():
                self.picker.addItem(r["name"], key)
            if key := self.library.selected:
                self.picker.setCurrentIndex(self.picker.findData(key))
                self.saved_path, self.tracks, self.recorded_transfers = sweep.decode_user(
                    self.library.records[key]["data"],
                    self.groups.get(self.pet, []),
                    self.excluded(),
                    raw=True,
                )
                if any(n and n not in self.pools[self.world] for n in self.recorded_transfers):
                    raise ValueError("传送点已失效")
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            IndexError,
            OverflowError,
            AttributeError,
        ):
            self.saved_path = []
            self.path_error = (
                "当前路径与点位不匹配，已停用。请切换记录或重新录制。"
                if self.library
                else "无法读取路径文件，请检查文件后重试。"
            )
        self.saved_panel.setVisible(bool(self.picker.count()) and self.draft is None)
        self.picker.setToolTip(self.picker.currentText())
        self.use.setToolTip(self.path_error)
        self.use.setEnabled(bool(self.saved_path))
        if not self.saved_path:
            self.system.setChecked(True)
        elif select:
            self.use.setChecked(True)

    def on_ignore_click(self, checked):
        self.toggle_ignore(self.chart.spots[self.sender().property("index")], checked)

    def toggle_ignore(self, spot, checked):
        self.apply_ignores([spot], checked)

    def update_ignored(self, scope, changed, checked):
        if self.worker or self.draft is not None or self.chart.editing:
            raise RuntimeError("请先停止运行或结束路径编辑")
        world, mode, pet = scope
        entries = self.book[world, mode]
        current = entries[pet]
        target = None if mode == book.FAMILY else pet
        keys = set().union(*(sweep.member_ids(s, target) for s in changed))
        if not keys:
            raise ValueError("该点位不属于当前任务")
        updated = current.ignored | keys if checked else current.ignored - keys
        entry = self.recompute_item(updated, current.policy, scope=scope)
        path = book.ignore_file(world, mode, pet)
        path.parent.mkdir(exist_ok=True)
        book.remember_manual(path, keys, updated)
        sharing.write_json(path, sorted(updated))
        entries[pet] = entry
        if scope == (self.world, self.mode, self.pet):
            self.ignored = updated
            self.load_user_path()
            self.preview()
        if self.overview:
            self.overview.queue()

    def apply_ignores(self, changed, checked):
        if self.worker or self.draft is not None or self.chart.editing:
            return
        try:
            self.update_ignored((self.world, self.mode, self.pet), changed, checked)
        except (OSError, RuntimeError, ValueError) as e:
            self.message.setText(f"未更改忽略设置 · {e}")
            self.preview()
        else:
            name = book.title(self.pet, self.mode)
            self.message.setText(
                ("已忽略" if checked else "已恢复") + f"{len(changed)} 个位置 · {name}路径已更新"
            )
        self.places.selectRow(self.chart.spots.index(changed[-1]))

    def preview(self):
        spots = self.groups.get(self.pet, [])
        ignored = self.excluded()
        manual = book.read_ignored(self.ignore_file.with_name("manual-" + self.ignore_file.name))
        self.system_ignored = {
            s.line for s in spots if s.line in ignored and s.line in self.invalid_lines
            and not sweep.member_ids(s, self.target_pet) <= manual
        }
        policy = self.boss_policy
        blocked = {s.line for s in spots if policy.blocked(s)}
        skipped = {s.line for s in spots if not policy.include and boss_for(s)}
        self.chart.avoid_boss = policy.avoid
        self.chart.include_boss = policy.include
        self.chart.ignored = ignored | blocked
        editing = self.draft is not None
        user = editing or self.use.isChecked()
        nodes = self.chart.nodes = self.pools[self.world]
        if user:
            self.path = self.draft if editing else self.saved_path
            self.transfers = self.recorded_transfers if self.tracks and not editing else None
        else:
            legs = self.entries[self.pet].legs if self.pet else []
            self.path = [leg.spot.line for leg in legs]
            self.transfers = [leg.node for leg in legs]
        self.chart.trace = self.capture.points if self.capture else []
        self.chart.tracks = self.tracks if user and not editing else {}
        key = (
            self.world,
            self.mode,
            self.pet,
            user,
            editing,
            self.picker.currentData() if user else None,
        )
        if getattr(self, "displayed_path", None) != key:
            self.displayed_path = key
            self.chart.reset()
            self.chart.fit_pending = not editing
        lookup = {s.line: s for s in spots}
        self.chart.route = [lookup[v] if type(v) == int else XYZ(v[0], 0, v[1]) for v in self.path]
        ordered = [s for s in self.chart.route if hasattr(s, "line")]
        included = {s.line for s in ordered}
        numbers = {s.line: i for i, s in enumerate(ordered, 1)}
        counts = {
            s.line: sum(self.target_pet is None or p.pet == self.pet for p in s.sites)
            for s in spots
        }
        def route_type(s):
            if s.line in skipped:
                return "不扫荡"
            if s.line in blocked:
                return "已绕开"
            if s.line in ignored:
                return "系统忽略" if s.line in self.system_ignored else "用户忽略"
            if s.line in included:
                return "用户路径" if user else "默认路径"
            return "—"

        def ignore_level(s):
            if s.line in ignored:
                return 2
            return int(bool(self.ignored & sweep.member_ids(s, self.target_pet)))

        def row_key(s):
            col = self.sort_column
            if col == 0:
                return (not s.members, bool(boss_for(s)))
            if col == 1:
                return counts[s.line]
            if col in (2, 3):
                return self.status_rank(s)
            if col == 4:
                return ("默认路径", "用户路径", "系统忽略", "用户忽略", "已绕开", "不扫荡", "—").index(route_type(s))
            return ignore_level(s)

        # Stable ties retain route order. Sorting must never change self.path.
        rows = sorted(spots, key=lambda s: numbers.get(s.line, len(ordered) + 1),
                      reverse=self.sort_column == 0 and self.descending)
        self.chart.spots = sorted(rows, key=row_key, reverse=self.descending)
        if self.chart.tracks:
            self.chart.transfers = {s.line: nodes[n] for s, n in zip(ordered, self.transfers) if n}
        elif user:
            first = (
                (self.capture.node if self.capture else nearest(ordered[0], nodes))
                if ordered
                else None
            )
            self.chart.transfers = {ordered[0].line: first} if first else {}
        else:
            self.chart.transfers = {
                leg.spot.line: nodes[leg.node] for leg in legs if leg.node is not None
            }
        self.chart.node = self.chart.transfers.get(ordered[0].line) if ordered else None
        self.export_route_button.setEnabled(
            bool(self.path) and not self.worker and not editing and not self.chart.editing
        )
        if not self.chart.editing:
            self.chart.shape = None
            if ordered and not user:
                group = (self.world, self.pet, self.mode)
                entry = self.entries[self.pet]
                cached = self.shapes.get(group)
                if not cached or cached[0] is not entry:
                    self.shapes[group] = (entry, Shape(*group, ordered, self.chart.transfers))
                self.chart.shape = self.shapes[group][1]
            elif ordered and self.chart.tracks:
                self.chart.shape = sweep.recording_shape(
                    ordered, self.tracks, self.transfers,
                    self.library.records[self.library.selected]["data"],
                )
            elif ordered and user and not editing and self.chart.node:
                from types import SimpleNamespace
                from mixed_sweep import sections

                paths = sections(sweep.resolve(self.path, spots), self.chart.transfers, {})
                tracks = {line: SimpleNamespace(points=points) for line, points in paths.items()}
                self.chart.shape = sweep.recording_shape(ordered, tracks, [self.chart.node.id], {"schema": 3})
            self.chart.hit_items = []
            self.pen.setEnabled(
                bool(self.chart.shape) and not self.worker and not self.chart.shape.error
            )
        self.chart.detours = {}
        self.avoid_error = ""
        if user and not editing and included & skipped:
            self.avoid_error = "用户路径包含已关闭的 BOSS 站点，请勾选「扫荡 BOSS」或切换路径"
        elif policy.avoid and self.path and not editing and not self.chart.editing:
            try:
                route = sweep.resolve(self.path, spots)
                self.chart.detours = safe_route.preview(
                    route,
                    self.chart.transfers,
                    self.chart.tracks,
                    self.chart.shape,
                    include_boss=policy.include,
                )
            except ValueError as exc:
                self.avoid_error = str(exc)
        self.route_note.setText(
            f"录制中 · {self.capture.node.name} 出发 · 已标记 {len(ordered)} 站 · 仅保存到最后一站"
            if self.capture
            else f"{'用户' if user else '默认'}路径  ·  {len(ordered)} 处  ·  传送 {len(self.chart.transfers)} 次  ·  蓝色编号先传送"
        )
        error = self.avoid_error or self.path_error or (self.chart.shape and self.chart.shape.error)
        self.update_record_button()
        if self.chart.editing:
            self.update_system_edit()
        elif error and not editing:
            self.route_note.setText(error)
            self.route_note.setStyleSheet("color:#a04926;font-size:13px")
        else:
            self.route_note.setStyleSheet("font-size:12px")
        self.ignore_drag.clear()
        for row in range(self.places.rowCount()):
            if widget := self.places.cellWidget(row, 5):
                widget.hide()
                self.places.removeCellWidget(row, 5)
        fill(
            self.places,
            [
                (
                    ("BOSS" if boss_for(s) else "群居" if s.members else "单点")
                    + str(numbers.get(s.line, "—")),
                    counts[s.line],
                    "未知",
                    "",
                    route_type(s),
                    "",
                )
                for s in self.chart.spots
            ],
        )
        self.ignore_boxes = []
        for row, spot in enumerate(self.chart.spots):
            container = QWidget()
            layout = QHBoxLayout(container)
            layout.setContentsMargins(0, 0, 0, 0)
            box = QCheckBox()
            box.setObjectName("ignore")
            box.setCursor(Qt.PointingHandCursor)
            box.setAccessibleName(f"忽略第 {row + 1} 行")
            box.setToolTip("系统忽略，确认刷新后自动恢复" if spot.line in self.system_ignored
                           else "用户忽略，仅手动取消勾选后恢复" if spot.line in ignored
                           else "手动忽略该点位并更新路径")
            if spot.line in ignored:
                box.setChecked(True)
            elif self.ignored & sweep.member_ids(spot, self.target_pet):
                box.setCheckState(Qt.PartiallyChecked)
            box.setEnabled(not editing and not self.worker and not self.chart.editing)
            box.setProperty("index", row)
            box.clicked.connect(self.on_ignore_click)
            layout.addWidget(box, 0, Qt.AlignCenter)
            self.places.setCellWidget(row, 5, container)
            self.ignore_drag.add(box, container, spot)
            self.ignore_boxes.append(box)
            if spot.line not in numbers:
                continue
            number = numbers[spot.line]
            node = self.chart.transfers.get(spot.line)
            self.places.item(row, 4).setToolTip(
                f"第 {number} 站 · 传送至{node.name}后前往"
                if node
                else f"第 {number} 站 · 沿路径前往"
            )
        self.choose_spot()
        self.queue_preview()

    def status_rank(self, station):
        s = self.kibo.display_spot(station, self.target_pet)
        if self.sort_column == 2:
            return ("未知", "未刷新", "未刷满", "已刷新", "已刷满").index(
                refresh_text(s, self.kibo.display.get(self.world), self.target_pet)
            )
        value = self.kibo.catalogue_rarity(s, self.target_pet)
        if value == "特殊":
            return 0.5
        return RARITY_ORDER.index(RARITIES.index(value)) if value in RARITIES else -1

    def sort_places(self, column):
        if not 0 <= column < self.places.columnCount():
            return
        selected = self.spot
        self.descending = not self.descending if self.sort_column == column else False
        self.sort_column = column
        self.places.horizontalHeader().setSortIndicator(
            column, Qt.DescendingOrder if self.descending else Qt.AscendingOrder
        )
        self.places.horizontalHeader().viewport().update()
        self.resort_places(selected)

    def resort_places(self, selected):
        self.preview()
        if selected in self.chart.spots:
            self.places.selectRow(self.chart.spots.index(selected))

    def locate_spot(self, row, column):
        if column != 5 and 0 <= row < len(self.chart.spots):
            spot = self.chart.spots[row]
            if self.chart.editing:
                shape = self.chart.shape
                shape.select([edge.knots[-1] for edge in shape.edges if edge.knots[-1].line == spot.line])
                self.update_system_edit()
            self.chart.center_on(spot)

    def choose_spot(self):
        i = self.places.currentRow()
        self.spot = self.chart.selected = (
            self.chart.spots[i] if 0 <= i < len(self.chart.spots) else None
        )
        self.update_status()

    def change_map(self, index):
        self.map_views.button(index).setChecked(True)
        self.chart.set_profile(bool(index))
        if self.chart.editing:
            self.chart.setFocus()
            self.update_system_edit()

    def finish_wiring(self):
        try:
            self.chart.shape.apply_lines()
        except ValueError as exc:
            self.chart.shape.notice = str(exc)
            self.update_system_edit()
            return False
        return True

    def toggle_wiring(self, drawing):
        shape = self.chart.shape
        shape.drawing = drawing
        shape.clear_pick()
        self.chart.set_profile(False)
        self.update_system_edit()

    def begin_system_edit(self):
        if (
            self.worker
            or self.draft is not None
            or not self.chart.shape
            or self.chart.shape.error
        ):
            return
        self.chart.shape = task_paths.catalogue_draft(self.chart.shape, self.chart.nodes, self.chart.transfers)
        self.chart.editing = True
        self.chart.set_profile(self.chart.profile)
        self.chart.setFocus()
        self.message.setText("点位和顶点可接多条支线，沿原路返回分叉处继续扫荡。改接站点或传送点后保存为用户路径。")
        self.pen_bar.show()
        self.running(False)
        self.update_system_edit()

    def update_system_edit(self):
        shape = self.chart.shape
        if not self.chart.editing or not shape:
            return
        numbers = self.chart.sync_visit_order()
        for row, spot in enumerate(self.chart.spots):
            if spot.line in numbers:
                kind = "BOSS" if boss_for(spot) else "群居" if spot.members else "单点"
                self.places.item(row, 0).setText(f"{kind}{numbers[spot.line]}")
                self.places.item(row, 4).setToolTip(f"第 {numbers[spot.line]} 站")
        self.wire_mode.setVisible(not self.chart.profile)
        self.line_mode.setVisible(not self.chart.profile)
        self.wire_mode.setChecked(not shape.drawing)
        self.line_mode.setChecked(shape.drawing)
        self.undo_curve.setEnabled(bool(shape.history))
        self.save_system_button.setEnabled(shape.modified() or bool(shape.vertices))
        self.save_system_button.setToolTip(
            "保存路径  ·  Ctrl+S" if self.save_system_button.isEnabled()
            else "请检查曲线范围和高度" if shape.modified() else "尚未修改路径"
        )
        self.remove_curve.setEnabled(any(k.vertex for k in shape.selection))
        self.route_note.setStyleSheet("color:#205fc2;font-size:13px")
        self.route_note.setText(
            "上下拖动站点或顶点，双击输入高度。蓝点为传送起点。"
            if self.chart.profile
            else (shape.notice or "点线删除 · 依次点击两个端点连线 · 点空白取消")
            if shape.drawing
            else "单击加点 · 拖空白框选 · 退格键删点 · Ctrl 单侧手柄 · Shift 对称手柄"
        )
        note, checking = self.terrain.observe(self.chart, self.frame, self.terrain_check.isChecked())
        if note:
            self.route_note.setText(note)
        if checking:
            self.save_system_button.setEnabled(False)
            self.save_system_button.setToolTip(note)
        self.generate_button.setEnabled(not checking)
        self.chart.redraw()
        self.queue_preview()

    def undo_system(self):
        self.chart.shape.undo()
        self.update_system_edit()

    def delete_vertex(self):
        self.chart.shape.delete()
        self.update_system_edit()

    def reset_system(self):
        self.chart.shape.reset()
        self.update_system_edit()
        self.message.setText(
            "已在草稿中恢复默认曲线和高度。点击保存生效，取消可放弃。"
            if self.chart.shape.modified() else "当前路径已是默认曲线和高度。"
        )

    def cancel_system(self):
        self.terrain.close()
        self.chart.editing = False
        self.save_system_button.setEnabled(False)
        self.chart.set_profile(self.chart.profile)
        self.pen_bar.hide()
        self.running(False)
        self.preview()
        self.message.setText("已取消路径编辑。")

    def save_system(self):
        if not self.chart.editing:
            return
        if self.terrain.busy(self.chart, self.frame):
            self.message.setText("正在检查地形，请在自动修正完成后保存。")
            return
        shape = self.chart.shape
        if not self.finish_wiring():
            return
        if not shape.modified():
            self.cancel_system()
            self.message.setText("已排除未连接任何点位的顶点和线段，原路径未改变。")
            return
        rewired = any(shape.source_id(e) != shape.sources[e.key] for e in shape.edges)
        custom = rewired or (self.use.isChecked() and not self.tracks)
        try:
            if custom:
                if not self.library:
                    raise ValueError("路径库暂时不可用，请检查路径文件")
                document = task_paths.catalogue_document(shape)
                key = self.library.selected if self.use.isChecked() else None
                data = self.library.records[key]["data"] if key else None
                if not isinstance(data, dict) or data.get("schema") != 3:
                    key = None
                name = self.library.records[key]["name"] if key else self.library.default_name()
                self.library.save(name, document, key)
            else:
                shape.save(self.library)
        except (ValueError, OSError) as exc:
            self.message.setText(str(exc))
            return
        if not custom and not shape.originals:
            self.shapes.pop((self.world, self.pet, self.mode), None)
        warning = self.terrain.saved(self.chart)
        if custom:
            self.load_user_path(select=True)
        self.cancel_system()
        self.message.setText(f"已保存并选中用户路径「{name}」，定时任务可选择此路径。" if custom
                             else "路径已保存，一键扫荡和定时任务均会使用。")
        if warning:
            self.message.setText(warning)

    def pick(self, i):
        if 0 <= i < len(self.chart.spots):
            self.places.selectRow(i)
            self.places.scrollToItem(self.places.item(i, 0), QAbstractItemView.PositionAtCenter)

    def export_route(self):
        try:
            doc = sharing.route_document(self)
            title = f"{WORLDS[self.world]}-{doc['category']}-{doc['title']}-{doc['name']}"
            path, _ = QFileDialog.getSaveFileName(
                dialog_parent(self), "导出当前扫荡路径", sharing.filename(title), "扫荡路径 (*.json)"
            )
            if not path:
                return
            local = [self.path_file, rotation.FILE, self.ignore_file]
            if self.chart.shape and self.chart.shape.file:
                local.append(self.chart.shape.file)
            if Path(path).resolve() in {p.resolve() for p in local}:
                raise ValueError("请选择其他文件，避免覆盖本地设置")
            sharing.write_json(path, doc)
            self.message.setText(f"已导出{doc['category']}路径 · {doc['title']} · {doc['name']}")
        except (OSError, ValueError) as exc:
            QMessageBox.warning(dialog_parent(self), "无法导出路径", str(exc))

    def import_route(self):
        path, _ = QFileDialog.getOpenFileName(dialog_parent(self), "导入扫荡路径", "", "扫荡路径 (*.json)")
        if not path:
            return
        try:
            world, mode, pet, name = sharing.import_route(path, self.book, self.pools)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            QMessageBox.warning(dialog_parent(self), "未导入路径", str(exc))
            return
        self.views.button(mode).setChecked(True)
        self.pet = pet
        self.choose_world(world)
        category = "种族" if mode == book.FAMILY else "名称"
        self.message.setText(f"已导入 · {WORLDS[world]} · {category} · {book.title(pet, mode)} · {name}")

    def switch_record(self, index):
        try:
            self.library.commit(self.library.records, self.picker.itemData(index))
        except OSError as e:
            self.message.setText(str(e))
            self.picker.setCurrentIndex(self.picker.findData(self.library.selected))
            return
        self.load_user_path(select=True)
        self.preview()

    def rename_path(self):
        key = self.library.selected
        record = self.library.records[key]
        name, ok = QInputDialog.getText(dialog_parent(self), "重命名", "路径名", text=record["name"])
        if ok:
            try:
                self.library.save(name, record["data"], key)
                self.picker.setItemText(self.picker.currentIndex(), name.strip())
                self.picker.setToolTip(name.strip())
            except (OSError, ValueError) as e:
                self.message.setText(str(e))

    @property
    def draft(self):
        return self.capture.lines if self.capture else None

    def undo(self):
        if self.draft:
            self.draft.pop()
            self.capture.cuts.pop()
            self.preview()

    def start_capture(self):
        if not self.library or not self.pet:
            return
        try:
            self.capture = Capture(self.frame, self.world, self.pools[self.world])
        except ValueError as e:
            self.message.setText(str(e))
            return
        self.f7_down = False
        self.timer.setInterval(90)
        self.hotkey.start(25)
        self.change_map(0)
        self.route_name.setText(self.library.default_name())
        self.running(False)
        self.preview()
        self.route_name.setFocus()
        self.route_name.selectAll()
        self.message.setText("沿路线移动，在每个目标附近按 F7 标记到站。")

    def check_mark(self):
        down = bool(win32api.GetAsyncKeyState(win32con.VK_F7) & 0x8000)
        if down and not self.f7_down and self.capture:
            try:
                if (
                    win32process.GetWindowThreadProcessId(win32gui.GetForegroundWindow())[1]
                    == self.game_pid
                ):
                    self.mark_station()
            except pywintypes.error:
                pass
        self.f7_down = down

    def mark_station(self):
        try:
            self.capture.observe(self.frame)
            self.capture.mark([s for s in self.chart.spots if s.line not in self.chart.ignored])
        except ValueError as e:
            self.message.setText(str(e))
            return
        self.message.setText(f"已标记第 {len(self.draft)} 站。继续移动或保存路径。")
        self.preview()

    def cancel(self):
        self.hotkey.stop()
        self.timer.setInterval(225)
        self.capture = None
        self.running(False)
        self.preview()
        self.message.setText("按地图编号依次扫荡，未刷新时保持骑乘经过。")

    def update_record_button(self):
        reason = "请先标记到站"
        if self.draft:
            try:
                self.library.check_name(self.route_name.text())
                sweep.validate_drawing(self.draft, self.groups[self.pet], self.excluded())
                reason = ""
            except ValueError as exc:
                reason = str(exc)
        self.save_record.setEnabled(not reason)
        self.save_record.setToolTip(reason or "保存路径  ·  Ctrl+S")

    def save_path(self):
        if not self.capture:
            return
        try:
            spots = self.groups[self.pet]
            sweep.validate_drawing(self.draft, spots, self.excluded())
            data = self.capture.document()
            data["stations"] = sweep.coordinates(self.draft, spots)
            sweep.decode_user(data, spots, self.excluded())
            self.library.save(self.route_name.text(), data)
        except (OSError, ValueError) as e:
            self.message.setText(str(e))
            return
        self.load_user_path(select=True)
        self.cancel()
        self.message.setText(f"已保存用户路径「{self.picker.currentText()}」。")

    def update_status(self):
        f = self.kibo.display.get(self.world)
        if self.sort_column in (2, 3):
            ranks = [self.status_rank(s) for s in self.chart.spots]
            if ranks != sorted(ranks, reverse=self.descending):
                self.resort_places(self.spot)
                return
        unit = "个种族" if self.mode == book.FAMILY else "种奇波"
        recent = self.kibo.current if self.kibo.is_current(self.world) else None
        live = sum(self.kibo.is_current(self.world, obj) for obj in recent.groups) if recent else 0
        saved = len(f.groups) - live if f else 0
        note = (
            f" · 本次 {live} 组 · 历史 {saved} 组"
            if live and saved
            else " · 上次记录"
            if saved
            else ""
        )
        tooltip = f"本次读取 {live} 组，沿用上次记录 {saved} 组。到站后重新核实。"
        if f and f.markers:
            confirmed = {
                obj for obj, codes in f.rarities.items()
                if obj in f.groups and any(
                    bit == "1" and code in "12345"
                    for bit, code in zip(f.groups[obj][1], codes)
                )
            }
            count = len(confirmed | f.markers.keys())
            note = f" · 特殊 {count} 处" + (f" · 已读 {live} 组" if recent else " · 上次记录")
            tooltip += (
                f"\n已记录特殊点位 {len(f.markers)} 处，合并当前点位并去重后共 {count} 处。"
                "未加载区域可能还有特殊奇波。"
            )
        self.summary.setText(f"{len(self.groups)} {unit}{note}")
        self.summary.setToolTip(tooltip)
        rare_tiles = []
        for index, (pet, (tile, name)) in enumerate(self.tiles.items()):
            target = None if self.mode == book.FAMILY else pet
            spots = [self.kibo.display_spot(s, target) for s in self.groups[pet]
                     if s.line not in self.invalid_lines
                     or not sweep.member_ids(s, target) <= self.entries[pet].ignored]
            counts = [alive(s, f, target) for s in spots]
            has_rare = bool(f) and any(
                (s.object_id in f.rarities or s.object_id in f.markers)
                and self.kibo.catalogue_rarity(s, target) in RARE_NAMES
                for s in spots
            )
            if has_rare:
                rare_tiles.append(index // self.pets.columnCount())
            previous = sum(
                n is not None and not self.kibo.is_current(self.world, s.object_id)
                for s, n in zip(spots, counts)
            )
            missing = counts.count(None)
            n = sum(v or 0 for v in counts)
            value = str(n) if n or None not in counts else "?"
            color = "#14814d" if n else "#cb4139" if value == "0" else "#72888c"
            selected = pet == self.pet
            key = (value, selected, previous, missing, has_rare)
            if getattr(tile, "key", None) == key:
                continue
            tile.key = key
            info = [f"本次读取 {len(spots) - previous - missing} 处"]
            if previous:
                info.append(f"上次记录 {previous} 处")
            if missing:
                info.append(f"待同步 {missing} 处，未计入数量")
            cell = self.pets.item(*divmod(index, self.pets.columnCount()))
            cell.setToolTip(book.title(pet, self.mode) + " · " + " · ".join(info))
            cell.setData(Qt.AccessibleTextRole, f"{book.title(pet, self.mode)}，数量 {value}")
            tile.set_highlight(has_rare, selected)
            name.setText(f'{book.title(pet, self.mode)}<b style="color:{color}">({value})</b>')
        self.pet_hints.set_rows(rare_tiles)
        rare_places = []
        invalid = self.system_ignored
        for i, station in enumerate(self.chart.spots):
            s = self.kibo.display_spot(station, self.target_pet)
            item = self.places.item(i, 2)
            if station.line in invalid:
                item.setText("无效点位")
                item.setToolTip("重新确认存活后自动恢复，也可手动取消忽略")
                item.setForeground(QColor("#aa6a08"))
                set_rarity(self.places, i, "未知")
                self.places.item(i, 3).setToolTip(item.toolTip())
                continue
            item.setText(refresh_text(s, f, self.target_pet))
            item.setToolTip(self.observation_source(s, f))
            item.setForeground(
                QColor(
                    {"未刷新": "#bf493e", "未知": "#829396", "未刷满": "#aa6a08"}.get(
                        item.text(), "#087d72"
                    )
                )
            )
            rarity = self.kibo.catalogue_rarity(s, self.target_pet)
            if set_rarity(self.places, i, rarity):
                rare_places.append(i)
            self.places.item(i, 3).setToolTip(f"{rarity} · {item.toolTip()}")
        self.place_hints.set_rows(rare_places)
        if bool(rare_places) != bool(self.avatar.property("rare")):
            self.avatar.setProperty("rare", bool(rare_places))
            self.avatar.style().polish(self.avatar)
        self.chart.hero = self.frame if self.frame and self.frame.world == self.world else None
        self.chart.redraw()
        self.sweep_hint.setText(
            self.sweep_blocker(self.path) if not self.worker and self.draft is None else ""
        )
        self.sweep_hint.setVisible(bool(self.sweep_hint.text()))
        s = self.spot
        if not s:
            self.status_line.clear()
            self.composition.clear()
            return
        s = self.kibo.display_spot(s, self.target_pet)
        state = status_for(s, f)
        n = alive(s, f, self.target_pet)
        source = self.observation_source(s, f)
        info = (
            self.history.previous(s)
            if n is None
            else f"存活 {n}/{sum(self.target_pet is None or p.pet == self.pet for p in s.sites)}"
        )
        if n is None and refresh_text(s, f, self.target_pet) == "未刷满":
            info = "部分成员状态未知"
        self.status_line.setText(
            "   ·   ".join(
                v
                for v in [refresh_text(s, f, self.target_pet), source, info, self.history.error]
                if v
            )
        )
        rate = next((p.rate for p in s.sites if self.target_pet is None or p.pet == self.pet), "")
        origin = "Wiki 点位" if rate == "100%" else ("Wiki " + rate if rate else "游戏配置")
        if s.conditional and not state:
            origin += " · 候选"
        if s.y is None:
            pos = "仅平面坐标"
        elif s.members:
            pos = "群居中心"
        elif s.exact:
            pos = "成员出生点"
        elif s.capacity > 1:
            pos = "暂用组中心"
        else:
            pos = "配置点"
        details = "、".join(
            f"{FORMS[k]['name']} × {sum(p.pet == k for p in s.sites)}" for k in s.forms
        )
        self.composition.setText(f"{details}   ·   {pos}   ·   {origin}")
        self.composition.setToolTip(
            f"地图对象 {s.object_id or '未知'}  组合 {s.group_id or '未知'}。Wiki 概率仅作点位参考。"
        )

    def observation_source(self, s, f):
        state = status_for(s, f)
        if not state:
            if not s.object_id:
                return "仅有地图坐标，无法读取刷新状态"
            return "候选组合待确认" if s.conditional else "等待游戏同步"
        if not self.kibo.is_current(s.world, s.object_id):
            return ("上次记录 " + self.history.stamp(s.world, s.object_id)).rstrip()
        if s.conditional and snapshot(s, f)[0] != s.group_id:
            return "当前为其他组合"
        return "现场" if state[2] == "L" else "客户端缓存"

    def show_plan_name(self, name):
        text = "当前方案 · " + name
        self.active_plan.setText(
            self.active_plan.fontMetrics().elidedText(text, Qt.ElideRight, 146)
        )
        self.active_plan.setToolTip(text)

    def ensure_home(self):
        if self.home_page is None:
            from home_page import HomePage

            self.home_page = HomePage(session=self.session)
            self.stack.widget(HOME_PAGE).layout().addWidget(self.home_page)
        return self.home_page

    def queue_home(self, reason):
        if self.home_active:
            self.home_pending.append(reason)

    def poll_home(self):
        if not self.home_active:
            return
        page, f = self.home_page, self.frame
        # The scheduled idle worker owns both the game UI and its stock reader.
        if self.tasks and self.tasks.active and self.tasks.phase in ("idle_pause", "idle_home", "idling"):
            self.home_pending.clear()
            self.home_reading.clear()
            if page.reader:
                page.stop_reader()
            return
        if not page.cfg["master"]:
            self.home_pending.clear()
            self.home_active = False
            page.stop_reader()
            return
        if not page.reader:
            self.home_reading.clear()
        if not (f and f.mode == "play" and f.in_battle is False
                and f.top_page in ("", "pageMainCity", "pageMainMenu")):
            if page.reader:
                self.home_pending[:0] = self.home_reading
                self.home_reading = []
                page.stop_reader()
            return
        if self.home_pending and not page.reader:
            reasons, self.home_pending = self.home_pending, []
            self.home_reading = reasons
            page.refresh_inventory()
            for reason in reasons:
                self.run_log.add("任务", f"家园检测 · {reason}" if page.reader else page.feedback.text())

    def begin_run(self, owner, title):
        self.overview.owner = owner
        self.overview.close_feed()
        self.run_log.begin(title, worker=owner != 2)
        if background.enabled:
            try:
                self.isolation.start(self.game_pid)
            except (OSError, ValueError, pywintypes.error) as exc:
                self.run_log.add("提醒", f"后台输入隔离未完全启用 · {exc}")
        for tab in self.pages.buttons():
            tab.setEnabled(self.pages.id(tab) in (owner, LOG_PAGE))
        self.switch_page(LOG_PAGE)
        self.home_pending.clear()
        self.home_active = False
        eligible = owner == 2 or (owner == 0 and not title.startswith("测试路径"))
        if eligible and (self.home_page is not None or (DATA / "home_preview.json").exists()):
            self.home_active = self.ensure_home().cfg["master"]
            self.queue_home("启动")

    def recover_sites(self):
        f = self.kibo.current
        if not f or self.worker or (self.tasks and self.tasks.worker):
            self.recovery_baseline = None
            return
        if not self.recovery_baseline or self.recovery_baseline[0] != f.world:
            self.recovery_baseline = f.world, f.seq
            return
        if self.draft is not None or self.chart.editing or not f.refreshed_after(self.recovery_baseline[1]):
            return
        self.recovery_baseline = f.world, f.seq
        try:
            restored = book.restore_invalid(f, self.catalog)
        except (OSError, ValueError) as exc:
            self.message.setText(f"恢复无效点位失败 · {exc}")
            return
        if restored:
            self.precompute([f.world])
            self.overview.queue()
            if f.world == self.world:
                self.conditions = self.active_conditions()
                self.filter()
            self.message.setText(f"{WORLDS[f.world]} · 已确认存活，恢复 {len(restored)} 处自动忽略的点位")

    def sync_invalid_sites(self):
        self.run_log.drain(final=True)
        if getattr(self.run_log, "ignores_changed", False):
            self.run_log.ignores_changed = False
            self.precompute()
            self.filter()
            self.overview.queue()

    def end_run(self, message=None, failed=False):
        self.isolation.close()
        self.sync_invalid_sites()
        if self.home_active and self.home_page.reader and (failed or self.home_pending):
            self.home_page.stop_reader()
        if not failed:
            self.poll_home()
        self.home_active = False
        self.home_pending.clear()
        self.run_log.finish(message, failed)
        for tab in self.pages.buttons():
            tab.setEnabled(True)

    def stop_from_log(self):
        if self.tasks and self.tasks.active:
            self.tasks.stop()
        elif self.editor and self.editor.test_handle is not None:
            self.editor.stop_test()
        elif self.worker:
            self.stop()
        self.run_log.stop.setEnabled(False)

    def switch_page(self, index):
        if index != 2 and not self.overview.can_leave():
            self.pages.button(2).setChecked(True)
            return
        if index != 4 and self.chest_page and self.chest_page.busy():
            self.pages.button(4).setChecked(True)
            self.chest_page.status.setText("请先保存或取消宝箱路径")
            return
        if self.editor and self.editor.test_handle is not None and index not in (1, LOG_PAGE):
            self.pages.button(1).setChecked(True)
            self.editor.info.setText("请先停止测试")
            return
        page = self.stack.widget(index)
        if index == 1:
            if not self.editor:
                self.editor = Editor(page, self.frame)
                self.editor.test_started.connect(lambda title: self.begin_run(1, title))
                self.editor.test_finished.connect(lambda failed: self.end_run(failed=failed))
                self.editor.active_changed.connect(self.show_plan_name)
                self.editor.save_button.setShortcut(QKeySequence.Save)
                page.layout().addWidget(self.editor)
            self.editor.set_frame(self.frame)
        if index == 2:
            if not self.tasks:
                self.tasks = Tasks(self)
                self.tasks.home_interval.connect(self.queue_home)
                self.tasks.run_started.connect(lambda title: self.begin_run(2, title))
                self.tasks.run_message.connect(self.run_log.add)
                self.tasks.worker_started.connect(self.run_log.attach)
                self.tasks.worker_finished.connect(self.sync_invalid_sites)
                self.tasks.run_finished.connect(self.end_run)
                self.tasks.save_button.setShortcut(QKeySequence.Save)
                page.layout().addWidget(self.tasks)
            if not self.tasks.active:
                self.tasks.render()
                self.tasks.routes()
        if index == 3:
            if not self.catch_page:
                self.catch_page = CatchPage(page)
                page.layout().addWidget(self.catch_page)
            self.catch_page.set_frame(self.frame)
        if index == 4:
            if not self.chest_page:
                from chest_page import ChestPage

                self.chest_page = ChestPage(self)
                page.layout().addWidget(self.chest_page)
            self.chest_page.refresh()
        elif self.chest_page and not self.chest_page.running:
            self.chest_page.disconnect_feed()
        if index == HOME_PAGE:
            self.ensure_home()
        if index == TRICK_PAGE:
            if self.trick_page is None:
                from trick_page import TrickPage

                self.trick_page = TrickPage(self)
                page.layout().addWidget(self.trick_page)
            self.trick_page.tick()
        elif self.trick_page and not self.trick_page.running:
            self.trick_page.disconnect_feed()
        self.stack.setCurrentIndex(index)
        self.overview.attach(index)
        self.pages.button(index).setChecked(True)
        self.queue_preview()

    def request_refresh(self):
        self.refresh_world = self.world
        self.refresh_seq = self.kibo.current.seq if self.kibo.is_current(self.world) else None
        self.refresh_deadline = monotonic() + 5
        self.refresh_button.setEnabled(False)
        self.refresh_button.setText("刷新中…")
        self.message.setText("正在等待游戏更新奇波数据…")
        self.poll()

    def check_refresh(self):
        if self.refresh_deadline is None:
            return
        f = self.kibo.current
        if self.world != self.refresh_world:
            self.message.setText("已切换地图，取消本次刷新。")
        elif self.kibo.is_current(self.world) and (
            self.refresh_seq is None
            or f.refreshed_after(self.refresh_seq)
        ):
            kept = len(self.kibo.display[self.world].groups) - sum(
                self.kibo.is_current(self.world, obj) for obj in f.groups
            )
            note = f" · 另有 {kept} 组沿用上次记录" if kept else ""
            self.message.setText(f"刷新完成 · 已读取 {len(f.groups)} 个奇波组{note}")
            for tile, _ in self.tiles.values():
                tile.key = None
        elif monotonic() >= self.refresh_deadline:
            self.message.setText("未收到新数据，请检查连接，进入所选大世界并关闭游戏地图。")
        else:
            return
        self.refresh_deadline = None
        self.refresh_button.setEnabled(not self.worker and self.draft is None)
        self.refresh_button.setText("刷新")

    def delete_path(self):
        key = self.library.selected
        if not key:
            return
        if (
            QMessageBox.question(
                dialog_parent(self),
                "删除用户路径",
                f"删除「{self.picker.currentText()}」？引用此路径的定时任务需要重新选择路径。",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return
        try:
            self.library.delete(key)
        except OSError as exc:
            self.message.setText(str(exc))
            return
        self.system.setChecked(True)
        self.load_user_path()
        self.preview()
        self.message.setText("用户路径已删除，当前使用默认路径。")

    def toggle_connection(self):
        if self.session.owned or self.frame is not None:
            if self.capture or (self.chest_page and self.chest_page.busy()):
                self.message.setText("请先结束路径录制或编辑。")
                return
            self.disconnect_pending = True
            if self.tasks and self.tasks.active:
                self.tasks.stop()
            if self.worker:
                CANCEL.touch()
            if self.editor and self.editor.test_handle is not None:
                self.editor.stop_test()
            self.finish_disconnect()
            return
        choice = QMessageBox(dialog_parent(self))
        choice.setWindowTitle("连接游戏")
        choice.setText("选择运行模式")
        choice.setInformativeText(
            "前台模式需要游戏保持焦点，按 Esc 停止。\n"
            "后台模式使用 Lua 输入，请勿最小化游戏，按 Ctrl+F5 停止并暂停游戏。"
        )
        front = choice.addButton("前台模式", QMessageBox.AcceptRole)
        back = choice.addButton("后台模式", QMessageBox.ActionRole)
        choice.addButton("取消", QMessageBox.RejectRole)
        choice.setDefaultButton(front)
        choice.exec()
        if choice.clickedButton() is front:
            self.attach()
        elif choice.clickedButton() is back and self.confirm_background():
            self.attach(use_background=True)

    def confirm_background(self):
        warning = QMessageBox(dialog_parent(self))
        warning.setIcon(QMessageBox.Warning)
        warning.setWindowTitle("后台模式风险提示")
        warning.setText("使用后台模式会提高账号风险。")
        warning.setInformativeText(
            "任务期间会暂时忽略游戏内的手动键鼠输入，并关闭任务栏悬停大图预览。"
            "按 Ctrl+F5 停止任务后恢复。请评估风险后再决定是否连接。"
        )
        proceed = warning.addButton("继续使用后台模式", QMessageBox.AcceptRole)
        cancel = warning.addButton("取消", QMessageBox.RejectRole)
        warning.setDefaultButton(cancel)
        warning.setEscapeButton(cancel)
        warning.exec()
        return warning.clickedButton() is proceed

    def finish_disconnect(self):
        self.connect.setEnabled(False)
        self.connect.setText("断开中…")
        if (self.worker or (self.tasks and self.tasks.active)
                or (self.editor and self.editor.test_handle is not None)):
            return
        self.disconnect_pending = False
        self.isolation.close()
        try:
            self.route_publisher.close()
            if self.chest_page:
                self.chest_page.disconnect_feed()
            if self.trick_page:
                self.trick_page.disconnect_feed(reset=True)
            self.session.close()
        except OSError as exc:
            self.message.setText(f"断开时清理会话失败 · {exc}")
        else:
            self.message.setText("已断开游戏连接")
        os.environ.pop("KIBO_GAME_PID", None)
        self.frame = self.game_pid = self.connect_started = None
        self.live = {}
        self.kibo.current = None
        self.kibo.by_world.clear()
        self.set_input_mode(False)
        self.state.setText("●  未连接")
        self.state.setToolTip("")
        self.connect.setText("连接游戏")
        self.connect.setToolTip("选择前台模式或后台模式")
        self.connect.setEnabled(True)

    def set_input_mode(self, enabled):
        background.enabled = enabled
        self.stop_hint.setText(f"{background.shortcut()}  停止扫荡")
        self.test_path_button.setToolTip(f"沿路径经过所有站点，不战斗、不捕捉，{background.shortcut()} 停止。")
        if self.chest_page:
            self.chest_page.stop.setText(f"停止  {background.shortcut()}")

    def attach(self, _checked=False, *, resume_pid=None, use_background=False):
        from game_connection import game_window, resolve, session_root

        if (self.worker or self.capture or (self.tasks and self.tasks.active)
                or (self.editor and self.editor.test_handle is not None)
                or (self.chest_page and self.chest_page.busy())):
            self.message.setText("请先停止运行中的任务或录制。")
            return
        try:
            if resume_pid is None:
                selected = resolve(dialog_parent(self), self.session.root)
            elif game_window(resume_pid):
                selected = (resume_pid, session_root(resume_pid, self.session.root))
            else:
                raise ValueError("所选游戏进程已退出，请重新连接。")
            if not selected:
                return
            pid, root = selected
            if root != self.session.root:
                # Modules bind their state files at import. Reopen only after a clean close.
                if dialog_parent(self).close():
                    self.reconnect = (pid, root, use_background)
                return
            self.session.connect(background=use_background)
            self.set_input_mode(use_background)
            os.environ["KIBO_GAME_PID"] = str(pid)
            self.connect_started = monotonic()
            self.message.setText(f"已选择游戏进程 {pid}，等待 AzurLua 返回数据。")
            self.poll()
        except (OSError, ValueError, pywintypes.error) as e:
            self.message.setText(str(e))
            QMessageBox.warning(dialog_parent(self), "连接游戏", str(e))

    def ready_reason(self, world, *, test_path=False):
        if not self.frame or self.frame.world not in WORLDS or self.frame.mode != "play":
            return "请连接游戏并返回大世界"
        if test_path:
            return ""
        try:
            reason = rotation.blocker(self.frame, rotation.load())
        except (OSError, ValueError) as e:
            return str(e)
        if reason:
            return reason
        if not self.frame.groups_ready:
            return "等待读取刷新数据"
        return ""

    def sweep_blocker(self, targets, *, test_path=False):
        if reason := self.ready_reason(self.world, test_path=test_path):
            return reason
        if self.avoid_error:
            return self.avoid_error
        if not targets:
            ignored = self.excluded()
            available = [s for s in self.chart.spots if s.line not in ignored and s.y is not None]
            if available and all(self.boss_policy.blocked(s) for s in available):
                if not self.boss_policy.include and any(boss_for(s) for s in available):
                    return "本项无可用站点，可勾选「扫荡 BOSS」后重新规划"
                return "可用站点均在 BOSS 绕行范围内，可关闭「绕开其他 BOSS」后重新规划"
            return (
                "已忽略全部可用位置，请取消部分勾选" if self.chart.ignored else "没有确认可走的路径"
            )
        if self.chart.shape and self.chart.shape.error:
            return self.chart.shape.error
        if not self.chart.node:
            return "没有可用的传送起点"
        return ""

    def start_sweep(self, *, test_path=False):
        if self.worker or self.draft is not None or self.chart.editing:
            return
        try:
            lines = [line for line in self.path if type(line) is int]
            if not test_path and route_empty(self, lines, self.target_pet, self.boss_policy):
                self.message.setText("本项所有子路径均已扫荡完成，无需重复扫荡。")
                return
            if reason := self.sweep_blocker(self.path, test_path=test_path):
                self.message.setText(reason)
                return
            route = sweep.validate_drawing(self.path, self.chart.spots, self.excluded())
            ids = [s.line for s in route if hasattr(s, "line")]
            self.worker = start(
                ids[0],
                self.pet,
                sweep=ids,
                test_path=test_path,
                drawing=self.path,
                origin=self.chart.node.id,
                transfers=self.transfers,
                family=self.mode == book.FAMILY,
                recorded=self.library.selected if self.chart.tracks else None,
                system=self.system.isChecked(),
                avoid_boss=self.boss_policy.avoid,
                include_boss=self.boss_policy.include,
            )
        except LookupError:
            self.message.setText("路径中的点位已变化，请刷新图鉴后重试。")
            return
        except (OSError, ValueError, RuntimeError, pywintypes.error) as e:
            self.message.setText(str(e))
            return
        self.go.setText("停止测试" if test_path else "停止扫荡")
        self.begin_run(0, f"{'测试路径' if test_path else '一键扫荡'} · {book.title(self.pet, self.mode)}")
        self.running(True)
        action = "测试路径中 · 不战斗、不捕捉" if test_path else "扫荡中"
        self.message.setText(f"{action} · {background.shortcut()} 停止")

    def stop(self):
        CANCEL.touch()
        self.message.setText(f"正在{self.go.text()}…")

    def running(self, on):
        if on:
            self.survey.cancel()
            self.terrain.cancel_request()
        if on and self.chest_page and self.chest_page.running:
            self.begin_run(4, "野生宝箱 · 两图扫荡")
        self.strict_check.setEnabled(not on)
        for field in self.height_inputs:
            field.setEnabled(not on)
        if self.chest_page:
            self.chest_page.strict_check.setEnabled(not on)
        editing = self.draft is not None or self.chart.editing
        self.nav.setEnabled(not editing)
        self.import_route_button.setEnabled(not on and not editing)
        self.export_route_button.setEnabled(not on and not editing and bool(self.path))
        self.pen.setEnabled(
            not on and not editing and bool(self.chart.shape) and not self.chart.shape.error
        )
        self.pen.setVisible(not self.chart.editing)
        for widget in [
            self.pets,
            self.search,
            self.sweep_button,
            self.test_path_button,
            self.system,
            self.record_button,
            self.saved_panel,
            *self.views.buttons(),
            *self.tabs.buttons(),
        ]:
            widget.setEnabled(not on and not editing)
        self.sync_boss_controls()
        for box in self.ignore_boxes:
            box.setEnabled(not on and not editing)
        self.use.setEnabled(not on and not editing and bool(self.saved_path))
        self.refresh_button.setEnabled(not on and not editing and self.refresh_deadline is None)
        self.go.setVisible(on)
        self.actions.setVisible(self.draft is not None)
        self.record_button.setVisible(not editing)
        self.generate_button.setVisible(self.chart.editing and self.system.isChecked())
        self.terrain_check.setVisible(self.draft is None)
        self.saved_panel.setVisible(not editing and bool(self.picker.count()))
        self.mark_button.setVisible(bool(self.capture))

    def add_height_input(self, bar, check):
        field = HeightInput()
        field.setDecimals(1)
        field.setRange(*HEIGHT_RANGE)
        field.setSingleStep(0.1)
        field.setKeyboardTracking(False)
        field.setStyleSheet(
            "QDoubleSpinBox {padding: 3px 22px 3px 5px;}"
            "QDoubleSpinBox QLineEdit {border: none; border-radius: 0; padding: 0; margin: 0;}"
        )
        field.lineEdit().setTextMargins(0, 0, 0, 0)
        field.setAlignment(Qt.AlignCenter)
        field.setAccessibleName("精密导航高度误差（米）")
        field.setToolTip("允许上下偏离路线的高度，支持一位小数")
        field.setValue(self.strict_height)
        field.setEnabled(self.strict_check.isEnabled())
        field.valueChanged.connect(self.save_strict_height)
        self.height_inputs.append(field)
        group = QHBoxLayout()
        group.setSpacing(4)
        bar.addLayout(group)
        for widget in (field, QLabel("米")):
            group.addWidget(widget)
            if not check.isChecked():
                widget.hide()
            check.toggled.connect(widget.setVisible)

    def save_strict_height(self, value):
        try:
            STRICT_HEIGHT_FILE.parent.mkdir(parents=True, exist_ok=True)
            sharing.write_json(STRICT_HEIGHT_FILE, value)
            self.strict_height = value
        except OSError as exc:
            status = self.chest_page.status if self.chest_page and self.stack.currentIndex() == 4 else self.message
            status.setText(f"无法保存精密导航误差 · {exc}")
        for field in self.height_inputs:
            with QSignalBlocker(field):
                field.setValue(self.strict_height)

    def toggle_strict(self, enabled):
        try:
            if enabled:
                STRICT_NAVIGATION.parent.mkdir(parents=True, exist_ok=True)
                STRICT_NAVIGATION.touch()
            else:
                STRICT_NAVIGATION.unlink(missing_ok=True)
        except OSError as exc:
            self.strict_check.setChecked(not enabled)
            self.message.setText(f"无法保存精密导航设置 · {exc}")

    def toggle_terrain(self, enabled):
        try:
            if enabled:
                airpath.DISABLED.unlink(missing_ok=True)
            else:
                route_preview.write(airpath.DISABLED, "1")
        except OSError as exc:
            self.terrain_check.setChecked(not enabled)
            self.message.setText(f"无法保存自动避障设置 · {exc}")
            return
        for world in WORLDS:
            if any(terrain_routes.passages(world).values()):
                self.precompute([world])
        self.shapes.clear()
        self.overview.game_cache.clear()
        if self.chest_page:
            self.chest_page.signature = None
            if self.chest_page.chart.editing:
                self.chest_page.changed()
            elif self.stack.currentIndex() == 4:
                self.chest_page.render()
        if self.chart.editing:
            self.update_system_edit()
        elif self.overview.chart.editing:
            self.overview.changed()
        else:
            self.preview()
            self.overview.queue()
        self.queue_preview()

    def generation_page(self):
        page = self.stack.currentIndex()
        if page == 4 and self.chest_page:
            return self.chest_page.chart, self.chest_page.status
        if page == 2:
            return self.overview.chart, self.overview.status
        return self.chart, self.route_note

    def regenerate_path(self):
        chart, status = self.generation_page()
        if self.survey.owner is not None:
            status.setText("正在重新生成，请等待本次完成")
            return
        if (self.worker or (self.tasks and self.tasks.active) or self.draft is not None
                or chart.editing or (self.chest_page and (self.chest_page.running or self.chest_page.busy()))):
            status.setText("请先结束任务、录制或路径编辑")
            return
        if not self.terrain_check.isChecked():
            status.setText("请先开启自动避障")
            return
        try:
            jobs = self.survey.prepare(chart, self.frame)
        except (ValueError, OSError) as exc:
            status.setText(str(exc))
            return
        existing = sum(terrain_routes.known(chart.world, a, b) for _, _, a, b, _ in jobs)
        if existing and QMessageBox.question(
            dialog_parent(self), "确认覆盖系统路径",
            f"将重新生成附近 {len(jobs)} 段系统路径，其中 {existing} 段已有路径可能被覆盖。"
            "只保存通过检测的结果。确认碰撞且无法绕行的系统路段将停用。保留手动编辑和录制路径。是否继续？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            status.setText("已取消，原路径未修改")
            return
        self.survey.begin(chart, jobs)
        status.setText(f"正在重新生成附近 {len(jobs)} 段路径")

    def generate_detour(self, *, schedule=False):
        from flight_preview import generate

        chart = self.overview.chart if schedule else self.chart
        status = self.overview.status if schedule else self.route_note
        if not chart.editing or self.worker or (self.tasks and self.tasks.active):
            return
        try:
            message = generate(self, chart, schedule=schedule)
            if message:
                chart.edited.emit()
                status.setText(message)
        except (OSError, ValueError) as exc:
            status.setText(f"无法生成绕行 · {exc}")

    def queue_preview(self):
        # Throttle without postponing updates until a drag ends.
        if self.preview_check.isChecked() and not self.preview_timer.isActive():
            self.preview_timer.start(75)

    def toggle_preview(self, enabled):
        try:
            if enabled:
                route_preview.write(route_preview.SETTING, "1")
            else:
                route_preview.SETTING.unlink(missing_ok=True)
        except OSError as exc:
            self.preview_check.setChecked(not enabled)
            self.message.setText(f"无法保存路径显示设置 · {exc}")
        self.sync_preview()

    def sync_preview(self):
        scheduled = self.tasks and self.tasks.active
        worker = self.tasks.worker if scheduled else self.worker
        if not self.preview_check.isChecked():
            if self.route_publisher.header:
                self.route_publisher.close()
            return
        try:
            chest = self.chest_page if self.chest_page and not scheduled and (
                self.stack.currentIndex() == 4 or self.chest_page.running
            ) else None
            page = self.stack.currentIndex()
            if scheduled or (self.tasks and worker is None and (
                page == 2 or (page == LOG_PAGE and self.overview.owner == 2)
            )):
                world = self.frame.world if self.frame else self.overview.chart.world
                data = self.overview.game_preview(world) if world in self.pools else ("", {})
                self.route_publisher.update_schedule(data, worker is not None)
            elif chest and (worker is None or chest.running):
                self.route_publisher.update(chest.chart, chest.running, chest=True)
            else:
                self.route_publisher.update(self.chart, worker is not None)
            if self.frame and self.frame.preview_error:
                (chest.status if chest else self.message).setText(f"游戏内路径未显示 · {self.frame.preview_error}")
        except (OSError, ValueError, TypeError, IndexError, KeyError, AttributeError) as exc:
            self.route_publisher.close()
            self.message.setText(f"路径预览暂不可用 · {exc}")

    def poll(self):
        self.run_log.drain()
        try:
            self.isolation.refresh()
        except OSError as exc:
            self.message.setText(f"后台输入隔离更新失败 · {exc}")
        try:
            self.session.poll_recovery()
            self.game_pid = game_pid()
            f = read()
            self.frame = f
            if self.connect_started is not None:
                self.message.setText(f"游戏已连接 · PID {self.game_pid}")
                self.connect_started = None
            mode_name = "后台" if background.enabled else "前台"
            self.state.setText(f"●  {mode_name} · {WORLDS.get(f.world, f.world)}")
            if self.state.styleSheet():
                self.state.setStyleSheet("")
            self.connect.setEnabled(True)
            self.connect.setText("已连接")
            self.connect.setToolTip(f"{mode_name}模式 · 点击断开连接")
            self.state.setToolTip(f"游戏已连接 · PID {self.game_pid}")
        except (ValueError, OSError, KeyError, IndexError) as e:
            self.frame = None
            self.live = {}
            if isinstance(e, ReaderTimeout) and self.session.owned:
                try:
                    self.session.recover_timeout(e.pid)
                    if self.session.reloading is not None:
                        self.connect_started = monotonic()
                except (OSError, ValueError) as error:
                    e = error
            waiting = os.environ.get("KIBO_GAME_PID") and not isinstance(e, OSError)
            self.state.setText("●  等待游戏数据" if waiting else "●  未连接")
            self.state.setToolTip(str(e))
            if not self.state.styleSheet():
                self.state.setStyleSheet("color:#976005")
            self.connect.setEnabled(True)
            self.connect.setText("断开连接" if self.session.owned else "连接游戏")
            if self.connect_started is not None:
                if monotonic() - self.connect_started < 5:
                    self.connect.setEnabled(False)
                    self.connect.setText("连接中…")
                else:
                    self.connect_started = None
                    reason = str(e) if not isinstance(e, OSError) else "未收到游戏数据，请进入大世界"
                    self.message.setText(f"连接尚未完成 · {reason}")
                    self.message.setToolTip(f"{reason}\n运行目录：{self.session.root}")
            if self.session.reloading is not None:
                self.connect.setEnabled(False)
                self.connect.setText("重载中…")
                self.state.setText("●  Lua 超时，正在恢复读取")
        self.poll_home()
        if self.capture:
            try:
                self.capture.observe(self.frame)
            except ValueError as e:
                self.message.setText(str(e))
        self.kibo.observe(self.frame)
        self.overview.observe(self.frame)
        executing = (self.worker or (self.tasks and self.tasks.active)
                     or (self.chest_page and self.chest_page.running))
        # Navigation and idle previews only read saved geometry.
        if self.survey.owner is not None:
            chart, status = self.generation_page()
            if (executing or not self.terrain_check.isChecked() or self.draft is not None
                    or self.chart.editing or self.overview.chart.editing
                    or (self.chest_page and self.chest_page.busy())):
                self.survey.cancel()
            elif self.survey.tick(chart, self.frame):
                if self.survey.changed or self.survey.collisions:
                    self.precompute([chart.world])
                    self.shapes.clear()
                    self.overview.game_cache.clear()
                    if self.chest_page:
                        self.chest_page.signature = None
                        if self.stack.currentIndex() == 4:
                            self.chest_page.render()
                    if self.stack.currentIndex() == 0:
                        self.preview()
                    self.overview.queue()
                    self.queue_preview()
                status.setText(f"重新生成完成，更新 {self.survey.changed}/{self.survey.total} 段。"
                               f"因碰撞停用 {len(self.survey.collisions)} 条系统路径。")
            elif self.survey.owner is not None:
                status.setText(f"正在重新生成路径 {self.survey.total - len(self.survey.queue)}/{self.survey.total}")
            else:
                status.setText("重新生成已停止，请在同一地图保持连接并脱战")
        if executing:
            self.terrain.cancel_request()
        else:
            self.terrain.tick(self.frame)
        cached = self.kibo.by_world.get(self.frame.world) if self.frame else None
        self.live = cached.nodes if cached else {}
        self.history.observe(self.kibo.current)
        if (
            self.kibo.current
            and self.draft is None
            and not self.chart.editing
            and not self.worker
            and not (self.tasks and self.tasks.worker)
        ):
            w = self.frame.world
            try:
                version = STATE.with_name(f"slots{w}.txt").stat().st_mtime_ns
                if version != self.slot_versions.get(w):
                    if sync_positions(w):
                        self.catalog = spawn_groups()
                        if hasattr(self, "computed_conditions"):
                            self.computed_conditions.pop(w, None)
                        if hasattr(self, "world_areas") and w == self.world:
                            self.world_areas = [s for s in self.catalog.values() if s.world == w]
                            self.conditions = None
                    self.slot_versions[w] = version
            except (ValueError, IndexError, OSError):
                pass
        if self.worker:
            if self.run_log.recent:
                self.message.setText(self.run_log.recent[-1])
                self.message.setToolTip("\n".join(self.run_log.recent))
            if finished(self.worker):
                failed = bool(win32process.GetExitCodeProcess(self.worker))
                self.worker.Close()
                self.worker = None
                self.end_run(failed=failed)
                if self.run_log.recent:
                    self.message.setText(self.run_log.recent[-1])
                self.running(False)

        if self.trick_page and (self.stack.currentIndex() == TRICK_PAGE or self.trick_page.running):
            self.trick_page.tick()
            if self.stack.currentIndex() != TRICK_PAGE and not self.trick_page.running:
                self.trick_page.disconnect_feed()
        if self.editor and self.stack.currentIndex() == 1:
            self.editor.set_frame(self.frame)
        if self.catch_page and self.stack.currentIndex() == 3:
            self.catch_page.set_frame(self.frame)
        if self.chest_page and (self.stack.currentIndex() == 4 or self.chest_page.running):
            self.chest_page.tick()
            if self.stack.currentIndex() != 4 and not self.chest_page.running:
                self.chest_page.disconnect_feed()
        if hasattr(self, "world_areas"):
            self.recover_sites()
            self.check_refresh()
            conditions = self.active_conditions()
            if (
                not self.worker
                and self.draft is None
                and not self.chart.editing
                and self.kibo.is_current(self.world)
                and not (self.tasks and self.tasks.worker)
                and conditions != self.conditions
            ):
                self.precompute([self.world])
                self.conditions = conditions
                self.refresh_view()
            self.update_status()
            if self.tasks and self.tasks.active:
                self.tasks.tick()
            self.sync_preview()

        if self.disconnect_pending:
            self.finish_disconnect()

    def closeEvent(self, event):
        if not self.overview.can_leave():
            event.ignore()
            return
        self.overview.close_feed()
        if self.editor and self.editor.test_handle is not None:
            self.editor.stop_test()
            event.ignore()
            return
        if self.tasks and self.tasks.active:
            self.tasks.stop()
            if self.tasks.worker is not None:
                event.ignore()
                return
        if self.worker:
            self.stop()
            event.ignore()
            return
        if self.isVisible() and self.tasks and not self.tasks.can_leave():
            event.ignore()
            return
        if self.isVisible() and self.editor and not self.editor.confirm_leave():
            event.ignore()
            return
        if (
            self.chart.editing
            and self.chart.shape.modified()
            and QMessageBox.question(
                dialog_parent(self),
                "未保存的路径修改",
                "放弃本次修改并退出？",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            event.ignore()
            return
        if self.chest_page and self.chest_page.busy():
            if self.chest_page.modified() and QMessageBox.question(
                dialog_parent(self), "未保存的宝箱路径", "放弃本次修改并退出？"
            ) != QMessageBox.Yes:
                event.ignore()
                return
            self.chest_page.poll.stop()
        self.isolation.close()
        if self.home_page:
            self.home_page.stop_reader()
        if self.trick_page:
            self.trick_page.disconnect_feed()
        self.hotkey.stop()
        self.timer.stop()
        self.preview_timer.stop()
        self.survey.close()
        self.terrain.close()
        self.route_publisher.close()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.history.flush()
        if self.chest_page:
            self.chest_page.disconnect_feed()
        try:
            self.session.close()
        except OSError as exc:
            QMessageBox.warning(dialog_parent(self), "清理临时会话", f"会话文件暂时无法清理，下次连接时会重新检查。\n{exc}")
        event.accept()


if __name__ == "__main__":
    ensure_admin()
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    install_dialog_style(app)
    lock = QLockFile(str(BASE / "app.lock"))
    if not lock.tryLock(100):
        QMessageBox.information(None, APP_NAME, "程序已经在运行。")
        sys.exit(0)
    pending = os.environ.pop("KIBO_GAME_PID", "")
    try:
        u = App(DATA / "refresh.json")
    except (OSError, ValueError, RuntimeError) as e:
        QMessageBox.critical(None, f"{APP_NAME} · 默认路径加载失败", str(e))
        sys.exit(1)
    window = ScaledWindow(u)
    window.show()
    if "--connect" in sys.argv:
        resume_background = os.environ.pop("KIBO_RESUME_BACKGROUND", "") == "1"
        QTimer.singleShot(0, lambda: u.attach(
            resume_pid=int(pending) if pending.isdecimal() else None,
            use_background=resume_background,
        ))
    result = app.exec()
    if u.reconnect:
        pid, root, use_background = u.reconnect
        lock.unlock()
        env = dict(os.environ, AZURLUA_ROOT=str(root), KIBO_GAME_PID=str(pid),
                   KIBO_RESUME_BACKGROUND=str(int(use_background)))
        subprocess.Popen([sys.executable, "-B", str(BASE / "portable.py"), "--connect"], env=env)
    sys.exit(result)
