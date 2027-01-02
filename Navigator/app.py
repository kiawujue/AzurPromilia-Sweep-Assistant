import os
import subprocess
import sys
from time import monotonic
from weakref import WeakSet

import pywintypes
import win32process
from PySide6.QtCore import (
    QCoreApplication,
    QObject,
    QSignalBlocker,
    QEvent,
    QLockFile,
    QRectF,
    QSize,
    Qt,
    QTimer,
)
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPainter, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractSlider,
    QAbstractSpinBox,
    QComboBox,
    QScrollBar,
    QTabBar,
    QTextEdit,
    QPlainTextEdit,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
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

import background
import rotation
import route_book as book
import route_preview
import sweep_network
import sharing
import sweep
from boss_settings import Policy, Settings, has_boss
from bridge import Session
from catalogue_ui import (
    RARE_NAMES,
    PortraitTile,
    RareScrollHints,
    style_station_table,
    StationHeader,
    set_rarity,
)
from catch_page import CatchPage
from chart import Chart
from dialog_style import dialog_parent, install_dialog_style
from editor import Editor
from icons import portrait
from kibo_cache import KiboCache
from launch import CANCEL, ensure_admin, finished, start
from loading import Loading
from model import (
    APP_NAME,
    DAILY_BOSSES,
    daily_spots,
    BASE,
    DATA,
    FORMS,
    RARITIES,
    RARITY_ORDER,
    SPAWN_LABELS,
    STATE,
    WORLDS,
    ReaderTimeout,
    alive,
    game_pid,
    read,
    refresh_text,
    snapshot,
    spawn_groups,
    spawn_hint,
    spawn_summary,
    outside_window,
    status_for,
    sync_positions,
)
from multi_check import CheckDrag
from records import History
from region_bosses import boss_for
from run_log import RunLog
from scaled_window import ScaledWindow
from tasks import Tasks, route_empty
from theme import (
    ASSETS,
    HOME_PAGE,
    LOG_PAGE,
    TRICK_PAGE,
    STYLE,
    icon,
    nav_icon,
    paint_sky,
    spawn_icon,
    sync_scroll_widgets,
)
from waypoint import Waypoint

BOSS_SETTING = DATA / "routes" / "avoid-boss.json"


def label(text, style="hint"):
    a = QLabel(text)
    a.setObjectName(style)
    return a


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
    if rows and selected >= 0:
        t.setCurrentCell(selected, 0)
        t.selectRow(selected)
        t.scrollToItem(t.item(selected, 0), QAbstractItemView.PositionAtCenter)
    else:
        t.selectionModel().clear()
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


EGG_PAGE = 9


class RunView(QObject):
    """Lock configuration controls while keeping the page stack browsable."""

    controls = (QAbstractButton, QComboBox, QAbstractSpinBox, QLineEdit, QTextEdit, QPlainTextEdit)
    input_events = {QEvent.MouseButtonPress, QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick,
                    QEvent.KeyPress, QEvent.KeyRelease, QEvent.Shortcut, QEvent.ContextMenu,
                    QEvent.DragEnter, QEvent.DragMove, QEvent.Drop, QEvent.InputMethod}

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.locked = WeakSet()

    def start(self):
        QApplication.instance().installEventFilter(self)
        # Let the window see outside clicks before locked controls consume them.
        QApplication.instance().installEventFilter(self.host)
        for widget in self.host.stack.findChildren(QWidget):
            if isinstance(widget, self.controls):
                self.lock(widget)

    def finish(self):
        QApplication.instance().removeEventFilter(self)
        for widget in list(self.locked):
            try:
                widget.setEnabled(True)
            except RuntimeError:
                pass  # A refreshed table can already have deleted its old cells.
        self.locked.clear()

    def allowed(self, obj):
        host = self.host
        if isinstance(obj, (QScrollBar, QTabBar)):
            return True
        if not isinstance(obj, QAbstractButton):
            return False
        if obj is host.overview.preview_check:
            return True  # Shared with the live log. Only controls visibility.
        if isinstance(obj.parentWidget(), Chart) and obj is getattr(obj.parentWidget(), "cancel_pin", None):
            return True
        if obj.objectName() in ("stop", "region", "group"):
            return True
        if host.run_owner == 2 and host.tasks and obj is host.tasks.run_button:
            return True
        if host.run_owner == 1 and host.editor and obj in (host.editor.test_button, host.editor.defense_button):
            return True
        return False

    def protected(self, widget):
        stack = self.host.stack
        return stack.isAncestorOf(widget) and not stack.widget(LOG_PAGE).isAncestorOf(widget)

    def lock(self, widget):
        if widget.isEnabled() and self.protected(widget) and not self.allowed(widget):
            self.locked.add(widget)
            widget.setEnabled(False)

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind in (QEvent.Show, QEvent.EnabledChange):
            # Tabs, table controls and inventory rows are created lazily.
            if isinstance(obj, self.controls):
                self.lock(obj)
            return False
        if kind not in self.input_events:
            return False
        widget = obj.parent() if isinstance(obj, QShortcut) else obj
        if not isinstance(widget, QWidget) or not self.protected(widget):
            return False
        if self.allowed(widget):
            return False
        # The map and station list are navigation-only. Editing tables,
        # clickable cards and shortcuts are covered even without a button.
        parent = widget.parentWidget()
        if isinstance(widget, Chart) or isinstance(parent, Chart):
            return False
        if (widget.objectName() == "places" or parent and parent.objectName() == "places"):
            return kind in (QEvent.ContextMenu, QEvent.Drop, QEvent.Shortcut)
        return True


class App(QWidget):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        width = event.size().width()
        mode = "two_rows" if width < 1430 else "compact" if width < 1590 else "full"
        if not hasattr(self, "pages") or getattr(self, "_nav_mode", None) == mode:
            return
        self._nav_mode = mode
        grid = self.nav.layout()
        tabs = self.pages.buttons()
        columns = 5 if mode == "two_rows" else len(tabs)
        style = {"full": "", "compact": "font-size:13px;padding:8px 3px;",
                 "two_rows": "font-size:13px;padding:5px 3px;"}[mode]
        size = 20 if mode == "full" else 18
        for tab in tabs:
            grid.removeWidget(tab)
        for index, tab in enumerate(tabs):
            tab.setIconSize(QSize(size, size))
            tab.setStyleSheet("QPushButton#navTab {" + style + "}" if style else "")
            tab.ensurePolished()
            grid.addWidget(tab, *divmod(index, columns))
        grid.invalidate()
        self.nav.updateGeometry()

    def paintEvent(self, event):
        paint_sky(self)

    def __init__(self, history_path=None):
        super().__init__()
        install_dialog_style(QApplication.instance())
        self.setObjectName("root")
        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(1030, 600)
        geometry = QApplication.primaryScreen().availableGeometry()
        self.resize(min(1600, geometry.width() - 20), min(850, geometry.height() - 50))
        self.setWindowIcon(QIcon(str(ASSETS / "brand.svg")))
        self.setStyleSheet(STYLE)
        self.history = History(history_path)
        self.slot_versions = {}
        self.catalog = spawn_groups()
        self.daily_index = DAILY_BOSSES.copy()
        self.kibo = KiboCache(self.catalog, self.history)
        self.recovery_baseline = None
        self.pet = None
        self.session = Session()
        self.isolation = background.RunIsolation()
        self.route_publisher = route_preview.Publisher()
        self.waypoint = Waypoint()
        self.route_survey = sweep_network.Survey()
        self.connect_started = None
        self.frame = None
        self.live = {}
        self.worker = None
        self.spot = None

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
        self.wordmark = QWidget()
        self.wordmark.setLayout(wordmark)
        identity.addWidget(self.wordmark)
        self.nav = QFrame()
        self.nav.setObjectName("nav")
        buttons = QGridLayout(self.nav)
        buttons.setContentsMargins(5, 5, 5, 5)
        buttons.setHorizontalSpacing(3)
        buttons.setVerticalSpacing(1)
        self.pages = QButtonGroup(self)
        # Page IDs also identify the running task. Keep them independent of tab order.
        for index, title, glyph in (
            (0, "奇波扫荡", "compass"), (8, "BOSS扫荡", "monster"), (4, "宝箱扫荡", "chest"),
            (EGG_PAGE, "奇波蛋扫荡", "egg"), (HOME_PAGE, "家园中枢", "home"), (3, "自动捕捉", "target"),
            (1, "战斗方案", "swords"), (2, "定时任务", "clock"), (TRICK_PAGE, "奇波特技", "star"),
            (LOG_PAGE, "运行日志", "list"),
        ):
            tab = QPushButton(nav_icon(glyph), title)
            tab.setIconSize(QSize(20, 20))
            tab.setObjectName("navTab")
            tab.setCheckable(True)
            tab.setCursor(Qt.PointingHandCursor)
            self.pages.addButton(tab, index)
            buttons.addWidget(tab, 0, buttons.count())
        self.pages.button(0).setChecked(True)
        self.pages.idClicked.connect(self.switch_page)
        top.addWidget(self.nav, 0, 1)
        self.editor = None
        self.tasks = None
        self.catch_page = None
        self.boss_page = None
        self.chest_page = None
        self.egg_page = None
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
        self.run_owner = None
        self.run_view = RunView(self)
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
        self.worldbar.addSpacing(10)
        self.preview_check = QCheckBox("游戏内显示路径")
        self.preview_check.setChecked(route_preview.SETTING.is_file())
        self.preview_check.setCursor(Qt.PointingHandCursor)
        self.preview_check.setToolTip("显示当前路线。定时任务显示游戏所在地图的全部任务路线，紫色虚线为混合路段。")
        self.preview_check.clicked.connect(self.toggle_preview)
        box = self.overview.preview_check
        box.setToolTip(self.preview_check.toolTip())
        box.setChecked(self.preview_check.isChecked())
        self.preview_check.toggled.connect(box.setChecked)
        box.toggled.connect(self.preview_check.setChecked)
        box.clicked.connect(self.toggle_preview)
        self.worldbar.addWidget(self.preview_check)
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
        names.addWidget(self.title)
        self.spawn_spots = []
        self.spawn_badge = QLabel()
        self.spawn_badge.setFixedSize(22, 22)
        self.spawn_badge.hide()
        names.addWidget(self.spawn_badge)
        names.addStretch(1)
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
            "仅对当前图鉴项生效。勾选后允许经过并扫荡本族 BOSS，其他 BOSS 始终绕开。"
        )
        self.sweep_hint = label("")
        self.sweep_hint.setStyleSheet("color:#99531e;font-size:12px;")
        self.sweep_hint.setWordWrap(True)
        mid.addWidget(self.sweep_hint)

        self.places = table(["类型", "数量", "刷新状态", "稀有度", "路径类型", "忽略"], StationHeader)
        style_station_table(self.places)
        self.places.setIconSize(QSize(17, 17))
        self.places.setAccessibleName("扫荡点位")
        self.places.setToolTip("点击行在助手和游戏中标记点位 · 点击任意表头排序，再次点击反向排序")
        self.ignore_drag = CheckDrag(self.places, self.apply_ignores)
        self.places.setWordWrap(False)
        type_width = max(96, self.places.fontMetrics().horizontalAdvance("日常BOSS888")
                         + self.places.iconSize().width() + 18)
        fixed_widths = {0: type_width, 1: 44, 2: 63, 4: 62, 5: 39}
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
        tools = line(right)
        tools.setSpacing(5)
        tools.addWidget(label("地图", "sub"))
        tools.addStretch()
        self.chart = Chart(self.waypoint)
        self.chart.picked.connect(self.pick)
        self.waypoint.cleared.connect(self.clear_point_focus)

        def button(row, text, slot):
            b = QPushButton(text)
            row.addWidget(b)
            b.clicked.connect(slot)
            return b

        tools.addWidget(self.chart.cache_button())
        expand = button(tools, "", self.chart.enlarge)
        expand.setIcon(icon("expand"))
        expand.setAccessibleName("放大地图")
        expand.setToolTip("放大地图")
        expand.setStyleSheet("padding:7px;")
        right.addWidget(self.chart, 1)
        options = line(right)
        options.addWidget(label("系统固定路线 · 近处步行，远处飞行"))
        options.addStretch()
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
        QApplication.instance().installEventFilter(self)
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
        enabled = not self.worker
        visible = self.pet is not None and has_boss(self.world, self.pet)
        self.include_boss.setVisible(visible)
        self.include_boss.setEnabled(enabled and visible)
        self.include_boss.setChecked(visible and self.boss_policy.include)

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
        target = "扫荡本族 BOSS，绕开其他 BOSS" if policy.include else "绕开全部 BOSS"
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

    def sync_daily_bosses(self):
        if self.daily_index == DAILY_BOSSES or self.worker or (self.tasks and self.tasks.active):
            return
        changed = [w for w in WORLDS if self.daily_index.get(w, ()) != DAILY_BOSSES.get(w, ())]
        self.daily_index = DAILY_BOSSES.copy()
        if not changed:
            return
        for line, spot in list(self.catalog.items()):
            if spot.kind == "日常BOSS":
                self.kibo.sizes.pop((spot.world, spot.object_id, spot.group_id), None)
                del self.catalog[line]
        daily = daily_spots()
        self.catalog.update(daily)
        for s in daily.values():
            self.kibo.sizes[s.world, s.object_id, s.group_id] = 1
        self.precompute(changed)
        if self.world in changed:
            self.world_areas = [s for s in self.catalog.values() if s.world == self.world]
            self.filter()
        self.overview.queue()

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
            if word and word.lower() in "日常boss" and any(s.kind == "日常BOSS" for s in self.groups[pet]):
                return True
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
        elif (event.type() == QEvent.MouseButtonPress and event.button() == Qt.LeftButton
              and isinstance(watched, QWidget)):
            window = watched.window()
            if window is self or getattr(window, "map_waypoint", None) is self.waypoint:
                self.dismiss_outside_form(window, watched.mapTo(window, event.position().toPoint()))
        return super().eventFilter(watched, event)

    def dismiss_outside_form(self, window, pos):
        # The same click can propagate through several parents. Hit-test in
        # window coordinates, including when embedded in the scaled view.
        widget = window.childAt(pos)
        while widget and widget is not window:
            if isinstance(widget, (Chart, QHeaderView, QAbstractSlider, QTabBar, *RunView.controls)):
                return  # Charts distinguish dragging from clicking on release.
            if isinstance(widget, QAbstractItemView):
                if widget.indexAt(widget.viewport().mapFrom(window, pos)).isValid():
                    return
                break
            widget = widget.parentWidget()
        if self.waypoint.spot or any(c.selected is not None for c in self.findChildren(Chart)):
            self.waypoint.clear()
        focus = window.focusWidget()
        if focus and isinstance(focus, (QAbstractItemView, *RunView.controls)):
            focus.clearFocus()

    def clear_point_focus(self):
        with QSignalBlocker(self.places):
            self.places.selectionModel().clear()
        self.spot = None
        self.status_line.clear()
        self.composition.clear()
        self.sync_waypoint()

    def fit_catalogue(self):
        if not self.pets.isVisible() or not hasattr(self, "ids"):
            return
        # Reserve the scrollbar even when filtering to a single row.
        cols = max(3, min(5, (self.pets.width() - 8) // 71))
        if cols != self.pets.columnCount():
            self.populate_tiles(cols)
            self.update_status()

    def populate_tiles(self, cols):
        # Resize just the portrait grid without reloading the sweep.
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
        self.chart.family = self.mode == book.FAMILY
        self.ignore_file = book.ignore_file(self.world, self.mode, pet)
        self.ignored = self.entries[pet].ignored if pet else set()
        self.avatar.setVisible(bool(pet))
        if pet:
            self.avatar.setPixmap(
                QPixmap.fromImage(portrait(pet)).scaled(
                    42, 42, Qt.KeepAspectRatio, Qt.SmoothTransformation
                )
            )
        spots = self.groups[pet] if pet else []
        self.chart.spots = spots
        # Keep both day and night compositions, even if the route currently
        # displays only one of them for the selected evolution chain.
        self.spawn_spots = [
            s for s in self.catalog.values() if s.world == self.world and
            (s.chain[-1] == pet if self.mode == book.FAMILY else pet in s.forms)
        ] if pet else []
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

    def update_spawn_badge(self, frame):
        pads, details = spawn_summary(self.spawn_spots, frame)
        known = set(pads.values()) - {0}
        header = "mixed" if len(known) > 1 else next(iter(known), 0)
        self.spawn_badge.setVisible(bool(header))
        if header:
            title = "各点位刷新时段不同" if header == "mixed" else "刷新时段"
            self.spawn_badge.setPixmap(spawn_icon(header))
            self.spawn_badge.setToolTip(f"{title}（游戏内）\n{details}")
            self.spawn_badge.setAccessibleName(f"{title}，{details}")
        for i, s in enumerate(self.chart.spots):
            cell = self.places.item(i, 0)
            if cell is None:
                continue
            mode = pads.get(s.object_id or s.line, 0)
            if cell.data(Qt.UserRole) != mode:
                cell.setData(Qt.UserRole, mode)
                cell.setIcon(QIcon(spawn_icon(mode)) if mode else icon("clock", "#829396", 17))
            tip = f"{SPAWN_LABELS[mode]}刷新（游戏内）\n{details}" if mode else "刷新时段未知"
            if cell.toolTip() != tip:
                cell.setToolTip(tip)

    def excluded(self):
        return sweep.excluded_lines(self.groups.get(self.pet, []), self.target_pet, self.ignored)

    def on_ignore_click(self, checked):
        self.toggle_ignore(self.chart.spots[self.sender().property("index")], checked)

    def toggle_ignore(self, spot, checked):
        self.apply_ignores([spot], checked)

    def update_ignored(self, scope, changed, checked):
        if self.worker:
            raise RuntimeError("请先停止运行")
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
            self.preview()
        if self.overview:
            self.overview.queue()

    def apply_ignores(self, changed, checked):
        if self.worker:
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
        nodes = self.chart.nodes = self.pools[self.world]
        legs = self.entries[self.pet].legs if self.pet else []
        self.path = [leg.spot.line for leg in legs]
        self.transfers = [leg.node for leg in legs]
        self.chart.tracks = {}
        key = self.world, self.mode, self.pet
        changed = getattr(self, "displayed_path", None) != key
        if changed:
            self.displayed_path = key
            self.chart.reset()
            self.chart.fit_pending = True
        ordered = self.chart.route = [leg.spot for leg in legs]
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
                return "自动规划"
            return "—"

        def ignore_level(s):
            if s.line in ignored:
                return 2
            return int(bool(self.ignored & sweep.member_ids(s, self.target_pet)))

        def row_key(s):
            col = self.sort_column
            if col == 0:
                return (not s.members, bool(boss_for(s)), s.kind == "日常BOSS")
            if col == 1:
                return counts[s.line]
            if col in (2, 3):
                return self.status_rank(s)
            if col == 4:
                return ("自动规划", "系统忽略", "用户忽略", "已绕开", "不扫荡", "—").index(route_type(s))
            return ignore_level(s)

        # Stable ties retain route order. Sorting must never change self.path.
        rows = sorted(spots, key=lambda s: numbers.get(s.line, len(ordered) + 1),
                      reverse=self.sort_column == 0 and self.descending)
        self.chart.spots = sorted(rows, key=row_key, reverse=self.descending)
        self.chart.transfers = {leg.spot.line: nodes[leg.node] for leg in legs if leg.node is not None}
        self.chart.node = self.chart.transfers.get(ordered[0].line) if ordered else None
        self.chart.shape = None
        self.chart.native_paths = {}
        self.chart.hit_items = []
        self.chart.detours = {}
        self.avoid_error = ""
        self.route_note.setText(
            f"{len(ordered)} 处  ·  传送 {len(self.chart.transfers)} 次  ·  蓝虚线飞行  ·  绿虚线步行（35 米内）"
        )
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
                    ("日常BOSS" if s.kind == "日常BOSS" else "BOSS" if boss_for(s) else "群居" if s.members else "单点")
                    + str(numbers.get(s.line, "—")),
                    counts[s.line],
                    "未知",
                    "",
                    route_type(s),
                    "",
                )
                for s in self.chart.spots
            ],
            selected=0 if changed or self.spot is not None else -1,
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
            box.setEnabled(not self.worker)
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
            return ("未知", "待同步", "待确认", "未刷新", "未刷满", "已刷新", "已刷满").index(
                self.kibo.refresh_label(s, self.target_pet)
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
            self.chart.pin_spot(row)
            self.chart.center_on(spot)

    def choose_spot(self):
        i = self.places.currentRow()
        self.spot = self.chart.selected = (
            self.chart.spots[i] if 0 <= i < len(self.chart.spots) else None
        )
        self.update_status()

    def pick(self, i):
        if 0 <= i < len(self.chart.spots):
            self.places.selectRow(i)
            self.places.scrollToItem(self.places.item(i, 0), QAbstractItemView.PositionAtCenter)

    def update_status(self):
        f = self.kibo.display.get(self.world)
        self.update_spawn_badge(f)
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
            hint = spawn_hint(s, f)
            item.setText(self.kibo.refresh_label(s, self.target_pet))
            item.setToolTip(" · ".join(filter(None, (hint, self.observation_source(s, f)))))
            item.setForeground(
                QColor(
                    {"未刷新": "#bf493e", "未知": "#829396", "未刷满": "#aa6a08",
                     "待同步": "#829396", "待确认": "#829396"}.get(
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
            self.sweep_blocker(self.path) if not self.worker else ""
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
            else f"{'存活' if source == '现场' else '数量'} {n}/{sum(self.target_pet is None or p.pet == self.pet for p in s.sites)}"
        )
        if n is None and refresh_text(s, f, self.target_pet) == "未刷满":
            info = "部分成员状态未知"
        self.status_line.setText(
            "   ·   ".join(
                v
                for v in [self.kibo.refresh_label(s, self.target_pet), source, info, self.history.error]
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
        if outside_window(s, f):
            return "当前不在刷新时段"
        if f and s.object_id in f.inactive_groups and s.object_id in f.historical_groups:
            return "当前未激活"
        state = status_for(s, f)
        if not state:
            if not s.object_id:
                return "仅有地图坐标，无法读取刷新状态"
            return "候选组合待确认" if s.conditional else "等待游戏同步"
        if not self.kibo.is_current(s.world, s.object_id):
            return ("上次记录 " + self.history.stamp(s.world, s.object_id)).rstrip()
        if s.conditional and snapshot(s, f) and snapshot(s, f)[0] != s.group_id:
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
        self.run_owner = self.overview.owner = owner
        self.overview.close_feed()
        self.run_log.begin(title, worker=owner != 2)
        if background.enabled:
            try:
                self.isolation.start(self.game_pid)
            except (OSError, ValueError, pywintypes.error) as exc:
                self.run_log.add("提醒", f"后台输入隔离未完全启用 · {exc}")
        self.switch_page(LOG_PAGE)
        self.run_view.start()
        self.home_pending.clear()
        self.home_active = False
        eligible = owner in (2, 8, EGG_PAGE) or (owner == 0 and not title.startswith("测试路径"))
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
        if not f.refreshed_after(self.recovery_baseline[1]):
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
        self.run_owner = None
        self.run_view.finish()
        self.setWindowTitle(APP_NAME)

    def stop_from_log(self):
        if self.run_log.stopping:
            self.stop()
            return
        if self.tasks and self.tasks.active:
            self.tasks.stop()
        elif self.editor and self.editor.test_handle is not None:
            self.editor.stop_test()
        elif self.worker:
            self.stop()
            return
        self.run_log.stopping_notice()

    def switch_page(self, index):
        if index != 2 and not self.overview.can_leave():
            self.pages.button(2).setChecked(True)
            return
        page = self.stack.widget(index)
        if index == 8:
            if not self.boss_page:
                from boss_page import BossPage
                self.boss_page = BossPage(self, card, line, label, table)
                page.layout().addWidget(self.boss_page)
            self.boss_page.refresh()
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
        if index == EGG_PAGE:
            if self.egg_page is None:
                from egg_page import EggPage
                self.egg_page = EggPage(self)
                page.layout().addWidget(self.egg_page)
            self.egg_page.refresh()
        elif self.egg_page and not self.egg_page.running:
            self.egg_page.disconnect_feed()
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
        self.setWindowTitle(f"{APP_NAME}  ·  运行中，只读" if self.run_owner is not None and index != LOG_PAGE else APP_NAME)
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
        self.refresh_button.setEnabled(not self.worker)
        self.refresh_button.setText("刷新")

    def toggle_connection(self):
        if self.session.owned or self.frame is not None:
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
        self.clear_waypoint()
        try:
            self.route_survey.cancel()
            self.route_publisher.close()
            DAILY_BOSSES.clear()
            self.overview.close_feed()
            if self.home_page:
                self.home_page.stop_reader()
            if self.chest_page:
                self.chest_page.disconnect_feed()
            if self.egg_page:
                self.egg_page.disconnect_feed()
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
        for page in (self.chest_page, self.egg_page):
            if page:
                page.stop.setText(f"停止  {background.shortcut()}")

    def attach(self, _checked=False, *, resume_pid=None, use_background=False):
        from game_connection import game_window, resolve, session_root

        if (self.worker or (self.tasks and self.tasks.active)
                or (self.editor and self.editor.test_handle is not None)):
            self.message.setText("请先停止运行中的任务。")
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
        if not targets:
            ignored = self.excluded()
            available = [s for s in self.chart.spots if s.line not in ignored and s.y is not None]
            if available and all(self.boss_policy.blocked(s) for s in available):
                if not self.boss_policy.include and any(boss_for(s) for s in available):
                    return "本项无可用站点，可勾选「扫荡 BOSS」后重新规划"
                return "可用站点均在 BOSS 绕行范围内，已跳过"
            return (
                "已忽略全部可用位置，请取消部分勾选" if self.chart.ignored else "没有确认可走的路径"
            )
        if not self.chart.node:
            return "没有可用的传送起点"
        return ""

    def start_sweep(self, *, test_path=False):
        if self.worker:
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
                system=True,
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
        skip = self.run_log.active and self.run_log.stopping
        try:
            if skip:
                CANCEL.write_bytes(b"skip-pause")
            else:
                CANCEL.touch()
        except OSError as exc:
            self.run_log.add("错误", f"写入停止指令失败 · {exc}")
            return
        self.run_log.stopping_notice(skip=skip)
        self.message.setText("正在结束…" if skip else "正在停止并暂停游戏…")
        for page in (self.chest_page, self.egg_page):
            if page and page.running:
                page.stop.setText("正在结束…" if skip else "跳过暂停等待")

    def running(self, on):
        if on:
            self.route_survey.cancel()
        if on and self.egg_page and self.egg_page.running:
            self.begin_run(EGG_PAGE, "奇波蛋扫荡 · 两张地图")
        if on and self.chest_page and self.chest_page.running:
            self.begin_run(4, "测试路径 · 宝箱扫荡" if self.chest_page.testing else "宝箱扫荡 · 两张地图")
        if self.boss_page:
            self.boss_page.running(on)
        for widget in [
            self.pets,
            self.search,
            self.sweep_button,
            self.test_path_button,
            *self.views.buttons(),
            *self.tabs.buttons(),
        ]:
            widget.setEnabled(not on)
        self.sync_boss_controls()
        for box in self.ignore_boxes:
            box.setEnabled(not on)
        self.refresh_button.setEnabled(not on and self.refresh_deadline is None)
        self.go.setVisible(on)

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

    def clear_waypoint(self):
        self.waypoint.clear()
        self.waypoint.observe(None)

    def sync_waypoint(self):
        try:
            self.waypoint.sync(self.session.owned)
        except OSError as exc:
            self.message.setText(f"游戏内标记同步失败 · {exc}")

    def sync_preview(self):
        scheduled = self.tasks and self.tasks.active
        worker = self.tasks.worker if scheduled else self.worker
        visible = self.preview_check.isChecked()
        if not visible and self.route_publisher.header:
            self.route_publisher.close()
        try:
            page = self.run_owner if self.run_owner is not None else self.stack.currentIndex()
            chest = None
            if not scheduled:
                if self.egg_page and (page == EGG_PAGE or self.egg_page.running):
                    chest = self.egg_page
                elif self.chest_page and (page == 4 or self.chest_page.running):
                    chest = self.chest_page
            if not scheduled and (page == 8 or (page == LOG_PAGE and self.overview.owner == 8)):
                if worker is not None:
                    self.route_survey.cancel()
                    if visible:
                        self.route_publisher.update(self.chart, True)
                    return
                source = self.boss_page.chart if page == 8 else self.overview.chart
                if self.session.owned:
                    results = self.route_survey.step(source, self.frame)
                    if source.native_paths != results:
                        source.native_paths = results
                        source.redraw()
                else:
                    self.route_survey.cancel()
                if visible:
                    data, targets = route_preview.schedule_geometry(source)
                    self.route_publisher.update_schedule((sweep_network.decorate(data, source.native_paths), targets), False)
                return
            schedule = scheduled or (self.tasks and worker is None and (
                page == 2 or (page == LOG_PAGE and self.overview.owner == 2)
            ))
            mixed_schedule = bool(schedule and self.tasks.mixed.isChecked())
            results = {}
            if schedule:
                world = self.frame.world if self.frame else self.overview.chart.world
                data = self.overview.game_preview(world) if world in self.pools else ("", {})
            if (not self.session.owned or worker is not None
                    or (not visible and page not in (0, 2, 4, EGG_PAGE))):
                self.route_survey.cancel()
            else:
                source = self.overview.game_charts.get(world) if schedule else (chest.chart if chest else self.chart)
                if source is not None and not getattr(source, "editing", False):
                    results = self.route_survey.step(source, self.frame)
                    chart = self.overview.chart if schedule else source
                    if chart.world == source.world and chart.native_paths != results:
                        chart.native_paths = results
                        chart.redraw()
                else:
                    self.route_survey.cancel()
            if mixed_schedule and worker is not None:
                chart = self.overview.chart
                live = sweep_network.live_paths(self.frame.mixed_path) if self.frame and chart.world == world else {}
                if chart.native_paths != live:
                    chart.native_paths = live
                    chart.redraw()
            if not visible:
                return
            if schedule:
                if scheduled and not worker and data[0]:
                    data = data[0].partition("\nG nearby\n")[0], data[1]
                if worker is None:
                    data = sweep_network.decorate(data[0], results, native_only=mixed_schedule), data[1]
                self.route_publisher.update_schedule(data, worker is not None, mixed=mixed_schedule)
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
            if f.pin_error and self.waypoint.spot:
                self.state.setText("●  点位标记异常")
                self.state.setToolTip(f"游戏内标记未显示 · {f.pin_error}")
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
        self.waypoint.observe(self.frame)
        self.sync_waypoint()
        self.poll_home()
        self.sync_daily_bosses()
        self.kibo.observe(self.frame)
        if self.boss_page and self.stack.currentIndex() == 8:
            self.boss_page.refresh()
        self.overview.observe(self.frame)
        cached = self.kibo.by_world.get(self.frame.world) if self.frame else None
        self.live = cached.nodes if cached else {}
        self.history.observe(self.kibo.current)
        if (
            self.kibo.current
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
        for index, pickup in ((4, self.chest_page), (EGG_PAGE, self.egg_page)):
            if pickup and (self.stack.currentIndex() == index or pickup.running):
                pickup.tick()
                if self.stack.currentIndex() != index and not pickup.running:
                    pickup.disconnect_feed()
        if hasattr(self, "world_areas"):
            self.recover_sites()
            self.check_refresh()
            conditions = self.active_conditions()
            if (
                not self.worker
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
        self.isolation.close()
        if self.home_page:
            self.home_page.stop_reader()
        if self.trick_page:
            self.trick_page.disconnect_feed()
        self.timer.stop()
        self.preview_timer.stop()
        QApplication.instance().removeEventFilter(self)
        self.clear_waypoint()
        self.route_survey.cancel()
        self.route_publisher.close()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.history.flush()
        if self.chest_page:
            self.chest_page.disconnect_feed()
        if self.egg_page:
            self.egg_page.disconnect_feed()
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
