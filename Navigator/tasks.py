"""Saved sweep queues. Waiting never creates an input worker."""

import json
from math import ceil
from time import monotonic, strftime, time

import pywintypes
import win32api
import win32con
import win32process
from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

import route_book as book
import sweep
from boss_settings import Policy
from dialog_style import dialog_parent
from launch import CANCEL, LOG, finished, last_message, reset_log, start
from model import DATA, WORLDS, located, nearest, same_site, target
from path_library import Library
from region_bosses import boss_for
from task_widgets import Queue, SavedTask, TargetGrid, avatar
from theme import ComboBox, icon
from tracker import EMPTY_SWEEP, SweepGroups


def library(world, mode, pet):
    file = sweep.drawing(world, pet, mode)
    legacy = file.with_name(f"sweep-{world}-{pet}-0.json") if mode == book.NAME else None
    return Library(file, legacy)


def resolve_task(app, item):
    w, m, p, key = item
    entry = app.book[w, m][p]
    policy = entry.policy
    if key is None:
        path = [leg.spot.line for leg in entry.legs]
        transfers = [leg.node for leg in entry.legs]
        tracks = {}
    else:
        excluded = {
            s.line
            for s in entry.spots
            if sweep.member_ids(s, None if m == book.FAMILY else p) <= entry.ignored
        }
        lib = library(w, m, p)
        if key not in lib.records:
            raise ValueError("用户路径已删除，请在该项重新选择路径")
        path, tracks, transfers = sweep.decode_user(lib.records[key]["data"], entry.spots, excluded)
    if not path:
        if any(policy.blocked(s) for s in entry.spots):
            raise ValueError("当前 BOSS 设置下没有可用站点，请检查该奇波的扫荡设置")
        raise ValueError("没有可用站点")
    ids = [x for x in path if type(x) is int]
    lookup = {s.line: s for s in entry.spots}
    for line in ids:
        spot = lookup[line]
        if not policy.blocked(spot):
            continue
        if key is not None:
            if not policy.include and boss_for(spot):
                raise ValueError(
                    "用户路径包含已禁用的 BOSS 站点，请勾选「扫荡 BOSS」或改用默认路径"
                )
            raise ValueError(
                "用户路径有站点位于 BOSS 范围内，请关闭「绕开其他 BOSS」或改用默认路径"
            )
        raise ValueError("默认路径包含被 BOSS 设置禁用的站点，请重新规划")
    nodes = app.pools[w]
    if transfers:
        if any(n is not None and n not in nodes for n in transfers):
            raise ValueError("传送点已失效")
        origin = transfers[0]
    else:
        origin = nearest(lookup[ids[0]], nodes).id
    return {
        "pet": p,
        "sweep": ids,
        "drawing": path,
        "origin": origin,
        "transfers": transfers or None,
        "family": m == book.FAMILY,
        "system": key is None,
        "avoid_boss": policy.avoid,
        "include_boss": policy.include,
        "recorded": key if tracks else None,
    }


def route_empty(host, lines, pet, policy, shared=()):
    frame = getattr(host, "frame", None)
    if not frame or not lines:
        return False
    spots = [located(target(line, host.catalog), frame) for line in lines]
    extras = [(located(target(line, host.catalog), frame), form) for line, form in shared]
    return SweepGroups(host.catalog, extras, policy).empty(spots, pet, frame)


def task_empty(host, args):
    policy = Policy(include=args["include_boss"], avoid=args["avoid_boss"])
    return route_empty(
        host, args["sweep"], None if args["family"] else args["pet"], policy, args["shared"]
    )


def shared_targets(host, items, index, args):
    w, _, pet, _ = items[index]
    policy = Policy(include=args.get("include_boss", True), avoid=args.get("avoid_boss", False))
    stops = [target(line, host.catalog) for line in args["sweep"]]
    extra = set()
    for i, item in enumerate(items):
        if i == index or item[0] != w:
            continue
        try:
            planned = resolve_task(host, item)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, OSError):
            # Invalid paths never expand the lock set. Report them at their own turn.
            continue
        for line in planned["sweep"]:
            other = target(line, host.catalog)
            # A queued boss may be exempt for its own task but not this one.
            if policy.blocked(other, pet=pet):
                continue
            # Different catalogue views can predict different compositions
            # for a remote site. The worker verifies the live group and slots.
            if any(
                same_site(s, other)
                or (
                    s.conditional
                    and other.conditional
                    and s.world == other.world
                    and s.object_id == other.object_id
                )
                for s in stops
            ):
                extra.add((line, None if planned["family"] else planned["pet"]))
    return list(extra)


STYLES = """
QFrame#taskPanel {background:white;border:1px solid #cddff1;border-radius:14px}
QFrame#taskFoot {background:#f4f8fe;border-radius:10px}
QLabel#taskHead {font:bold 17px 'Microsoft YaHei UI';color:#183453}
QLabel#taskTitle {font:bold 14px 'Microsoft YaHei UI';color:#183453}
QLabel#taskMeta {font:12px 'Microsoft YaHei UI';color:#58728e}
QLabel#taskIndex {font:bold 13px 'Segoe UI';color:#58728e}
QLabel#interval:disabled {color:#899db5}
QLabel#taskCount {background:#e9f2ff;color:#224e88;font-size:12px;
    padding:3px 9px;border-radius:8px}
QSpinBox {color:#183453;background:#f6f9ff;border:1px solid #cddff1;border-radius:8px;
    font:14px 'Microsoft YaHei UI';padding:6px 10px}
QSpinBox:focus {border-color:#2462ce}
QSpinBox:disabled {background:#e3eaf4;color:#7b8da4;border-color:#d5dfec}
QListWidget {border:0;background:white;outline:none;selection-color:#174fa9}
QListWidget#queue::item {background:#f6f9fe;border:1px solid #e3edf8;
    border-radius:10px;margin:3px 1px}
QListWidget#queue::item:hover {background:#edf5ff;border-color:#cddff1}
QListWidget#queue::item:selected {background:#e9f2ff;border-color:#bcd6fc}
QPushButton#taskMain {background:#2462ce;color:white;font-weight:bold}
QPushButton#taskMain:hover {background:#184faa}
QPushButton#taskMain:disabled {background:#e5edf7;color:#8197b1}
QPushButton#taskStop {background:#b04c38;color:white;font-weight:bold}
QPushButton#taskStop:hover {background:#9a3b28}
QPushButton#taskFold {color:#183453;padding:4px 0px;background:transparent;
    font:bold 17px 'Microsoft YaHei UI';text-align:left}
QPushButton#taskFold:hover {color:#2462ce}
QPushButton#taskCompact {font:13px 'Microsoft YaHei UI';padding:6px 9px}
QPushButton#taskIcon {background:transparent;border:0;padding:5px;border-radius:7px}
QPushButton#taskIcon:hover {background:#dae9fc}
QPushButton#taskDelete {background:transparent;border:0;color:#b04c38;padding:6px}
QPushButton#taskDelete:hover {background:#fdece8}
QPushButton#taskDelete:disabled {color:#96a6b9}
QComboBox#rowRoute {background:white;border:1px solid #d2e1f3;padding:5px 8px;
    border-radius:7px;font:13px 'Microsoft YaHei UI'}
QComboBox#rowRoute:hover {border-color:#87b3ef}
QComboBox#rowRoute[missing="true"] {color:#b04c38;border-color:#dfa689;background:#fffbf6}
"""


def row(layout, spacing=10):
    h = QHBoxLayout()
    h.setSpacing(spacing)
    layout.addLayout(h)
    return h


def label(text, style="taskMeta"):
    obj = QLabel(text)
    obj.setTextFormat(Qt.PlainText)
    obj.setObjectName(style)
    return obj


def mark(name, color="#58728e", size=16):
    obj = QLabel()
    obj.setPixmap(icon(name, color, size).pixmap(size, size))
    return obj


def button(layout, text, slot, symbol=None, style="", tip=""):
    b = QPushButton(text)
    b.setObjectName(style)
    if symbol:
        color = {"taskMain": "#ffffff", "taskDelete": "#b04c38"}.get(style, "#224e88")
        b.setIcon(icon(symbol, color, 16))
        b.setIconSize(QSize(16, 16))
    b.setCursor(Qt.PointingHandCursor)
    if tip:
        b.setToolTip(tip)
        b.setAccessibleName(tip)
    if not text:
        b.setFixedSize(30, 30)
    b.clicked.connect(slot)
    layout.addWidget(b)
    return b


def column(widget, pad=0, gap=10):
    box = QVBoxLayout(widget)
    box.setContentsMargins(pad, pad, pad, pad)
    box.setSpacing(gap)
    return box


class Choice(ComboBox):
    def __init__(self):
        super().__init__()
        self.setMinimumContentsLength(5)
        self.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.setCursor(Qt.PointingHandCursor)

    def wheelEvent(self, event):
        # Scrolling a long queue must never silently switch its route.
        event.ignore()


def chain_names(pet):
    return " → ".join(book.FORMS[n]["name"] for n in book.FORMS[pet]["chain"])


def target_label(pet, mode):
    return book.title(pet, mode) if pet in book.FORMS else "未知奇波"


def route_choices(obj, target, key):
    w, m, p = target
    warning = ""
    with QSignalBlocker(obj):
        obj.clear()
        obj.addItem(icon("route"), "默认路径", None)
        try:
            records = library(w, m, p).records
            for uid, r in records.items():
                obj.addItem(icon("record"), "用户路径 · " + r["name"], uid)
                obj.setItemData(obj.count() - 1, r["name"], Qt.ToolTipRole)
        except (OSError, ValueError, AttributeError, TypeError, KeyError):
            warning = "用户路径文件无法读取"
        i = obj.findData(key) if key is not None else 0
        if i < 0:
            obj.addItem(warning or "原路径已删除", key)
            i = obj.count() - 1
            obj.model().item(i).setEnabled(False)
            obj.setProperty("missing", True)
        else:
            obj.setProperty("missing", False)
        obj.setCurrentIndex(i)
        obj.setToolTip(warning or obj.currentText())
    return warning


class Tasks(QWidget):
    run_started = Signal(str)
    run_message = Signal(str, str)
    worker_started = Signal()
    worker_finished = Signal()
    run_finished = Signal(str, bool)

    def __init__(self, host, file=DATA / "tasks.json"):
        super().__init__(host)
        self.host = host
        self.file = file
        self.active = False
        self.dispatching = False
        self.launching = False
        self.worker = None
        self.phase = "idle"
        self.data = []
        self.index = -1
        self.items = []
        self.editing = None
        self.selected_routes = {}
        self.route_error = ""
        self.setStyleSheet(STYLES)
        outer = column(self, gap=0)
        body = row(outer, 12)
        self.left = QFrame()
        self.left.setObjectName("taskPanel")
        self.left.setMinimumWidth(218)
        self.left.setMaximumWidth(320)
        body.addWidget(self.left, 1)
        left = column(self.left, 14, 12)
        head = row(left)
        head.addWidget(label("我的任务", "taskHead"), 1)
        self.new_button = button(head, "新建", self.new, "plus", "taskCompact")
        self.list = QListWidget()
        self.list.setMinimumWidth(0)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setCursor(Qt.PointingHandCursor)
        self.list.setMouseTracking(True)
        self.list.setItemDelegate(SavedTask(self.list))
        self.list.currentRowChanged.connect(self.select)
        left.addWidget(self.list, 1)
        self.blank = label("还没有保存的任务")
        self.blank.setAlignment(Qt.AlignCenter)
        left.addWidget(self.blank, 1)
        self.delete_button = button(left, "删除任务", self.remove_task, "trash", "taskDelete")

        self.panel = QFrame()
        self.panel.setObjectName("taskPanel")
        body.addWidget(self.panel, 3)
        card = column(self.panel, 16)
        self.pages = QStackedWidget()
        card.addWidget(self.pages)
        self.main = QWidget()
        self.pages.addWidget(self.main)
        self.add_panel = QWidget()
        self.pages.addWidget(self.add_panel)
        self.build_form()
        self.build_picker()

        if file.exists():
            try:
                data = json.loads(file.read_text("utf8"))
                if not isinstance(data, list) or any(
                    not isinstance(t["name"], str)
                    or type(t["repeat"]) != bool
                    or type(t["interval"]) != int
                    or not isinstance(t["items"], list)
                    or any(
                        len(x) != 4
                        or not all(type(v) == int for v in x[:3])
                        or not isinstance(x[3], (str, type(None)))
                        for x in t["items"]
                    )
                    for t in data
                ):
                    raise ValueError("格式错误")
                self.data = data
            except (OSError, ValueError, TypeError, KeyError) as exc:
                self.reload(-1)
                self.status.setText(f"无法读取任务文件 · {exc}")
                self.left.setEnabled(False)
                self.save_button.setEnabled(False)
                self.form.setEnabled(False)
                self.run_button.setEnabled(False)
                return
        self.reload(0 if self.data else -1)

    def build_form(self):
        right = column(self.main, gap=12)
        self.form = QWidget()
        right.addWidget(self.form, 1)
        main = column(self.form, gap=12)
        settings = row(main, 14)
        self.name = QLineEdit()
        self.name.setPlaceholderText("给任务起个名字")
        self.name.setMaxLength(50)
        self.kind = Choice()
        self.kind.addItem(icon("clock"), "一次")
        self.kind.addItem(icon("repeat"), "循环")
        self.interval = QSpinBox()
        self.interval.setRange(0, 604800)
        self.interval.setValue(60)
        self.interval.setSuffix(" 秒")
        self.interval.setToolTip("每轮全部扫荡完成后，等待这段时间再开始下一轮")
        for title, widget in [
            ("任务名称", self.name),
            ("任务类型", self.kind),
            ("轮次间隔", self.interval),
        ]:
            field = QVBoxLayout()
            field.setSpacing(6)
            settings.addLayout(field, 2 if widget is self.name else 1)
            caption = label(title)
            if widget is self.interval:
                self.interval_label = caption
                caption.setObjectName("interval")
                caption.setToolTip(self.interval.toolTip())
            caption.setBuddy(widget)
            field.addWidget(caption)
            widget.setFixedHeight(37)
            widget.setAccessibleName(title)
            field.addWidget(widget)
        self.kind.currentIndexChanged.connect(self.change_kind)
        self.change_kind(0)
        self.name.textChanged.connect(self.dirty)
        self.interval.valueChanged.connect(self.dirty)
        self.kind.currentIndexChanged.connect(self.dirty)
        tools = row(main)
        self.fold = button(tools, "任务内容", self.toggle, "down", "taskFold")
        self.count = label("", "taskCount")
        tools.addWidget(self.count)
        tools.addStretch()
        self.add_button = button(tools, "添加扫荡", self.show_add, "plus")
        self.contents = QWidget()
        main.addWidget(self.contents, 1)
        content = column(self.contents)
        self.steps = Queue()
        content.addWidget(self.steps, 1)
        self.steps.itemDoubleClicked.connect(lambda item: self.edit(self.steps.row(item)))
        self.steps.moved.connect(self.reorder)
        self.step_keys = []
        for key, action in ((Qt.Key_Delete, self.remove), (Qt.Key_Return, self.edit)):
            shortcut = QShortcut(QKeySequence(key), self.steps)
            shortcut.setContext(Qt.WidgetShortcut)
            shortcut.activated.connect(action)
            self.step_keys.append(shortcut)
        self.empty = QFrame()
        self.empty.setObjectName("taskFoot")
        content.addWidget(self.empty, 1)
        empty = column(self.empty)
        empty.addStretch()
        art = QLabel()
        art.setAlignment(Qt.AlignCenter)
        art.setPixmap(avatar(500518, book.FAMILY))
        empty.addWidget(art)
        title = label("添加第一项扫荡", "taskTitle")
        title.setAlignment(Qt.AlignCenter)
        empty.addWidget(title)
        b = row(empty)
        b.addStretch()
        button(b, "选择奇波", self.show_add, "plus", "taskMain")
        b.addStretch()
        empty.addStretch()
        self.collapsed = QWidget()
        main.addWidget(self.collapsed, 1)
        bottom = row(right)
        self.status = label("")
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(0)
        bottom.addWidget(self.status, 1)
        self.save_button = button(bottom, "保存任务", self.save, "save", "taskMain")
        self.save_button.setEnabled(False)
        self.run_button = button(
            bottom, "启动任务", self.run, "play", "taskMain", "保存并启动当前任务"
        )

    def build_picker(self):
        layout = column(self.add_panel, gap=10)
        head = row(layout)
        self.heading = label("", "taskHead")
        head.addWidget(self.heading)
        self.matches = label("", "taskCount")
        head.addWidget(self.matches)
        head.addStretch()
        button(head, "取消", self.cancel_edit, "close", "taskCompact")
        self.escape = QShortcut(QKeySequence(Qt.Key_Escape), self.add_panel)
        self.escape.setContext(Qt.WidgetWithChildrenShortcut)
        self.escape.activated.connect(self.cancel_edit)
        filters = row(layout)
        self.world = Choice()
        self.world.setAccessibleName("区域")
        for k, v in WORLDS.items():
            self.world.addItem(icon("map"), v, k)
        self.mode = Choice()
        self.mode.addItem(icon("book"), "按名称", book.NAME)
        self.mode.addItem(icon("team"), "按种族", book.FAMILY)
        self.mode.setAccessibleName("选择方式")
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.find_target = QShortcut(QKeySequence.Find, self.add_panel)
        self.find_target.activated.connect(self.search.setFocus)
        self.find_target.activated.connect(self.search.selectAll)
        self.search.setToolTip("输入名称或进化形态筛选，按回车确认选择  ·  Ctrl+F")
        self.search.setPlaceholderText("搜索奇波名称、种族或进化形态")
        self.search.addAction(icon("search"), QLineEdit.LeadingPosition)
        for obj, weight in [(self.world, 5), (self.mode, 4), (self.search, 12)]:
            obj.setFixedHeight(37)
            filters.addWidget(obj, weight)
        self.pet = TargetGrid()
        self.pet.setAccessibleName("奇波图鉴")
        layout.addWidget(self.pet, 1)
        self.no_match = label("未找到匹配的奇波，换个名称或区域试试")
        self.no_match.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.no_match, 1)
        summary = QFrame()
        summary.setObjectName("taskFoot")
        layout.addWidget(summary)
        selected = QHBoxLayout(summary)
        selected.setContentsMargins(12, 7, 12, 7)
        self.preview = label("")
        self.preview.setFixedSize(80, 58)
        selected.addWidget(self.preview)
        details = QVBoxLayout()
        details.setSpacing(2)
        selected.addLayout(details, 1)
        self.chosen = label("", "taskTitle")
        details.addWidget(self.chosen)
        self.chain = label("")
        details.addWidget(self.chain)
        selected.addWidget(label("扫荡路径"))
        self.route = Choice()
        self.route.setAccessibleName("扫荡路径")
        self.route.setMinimumWidth(180)
        self.route.setMaximumWidth(340)
        selected.addWidget(self.route, 1)
        actions = row(layout)
        self.notice = label("")
        self.notice.setWordWrap(True)
        actions.addWidget(self.notice, 1)
        self.more = button(actions, "添加并继续", lambda: self.append(again=True), "plus")
        self.apply_button = button(actions, "添加扫荡", self.append, "check", "taskMain")
        self.search.textChanged.connect(self.targets)
        self.search.returnPressed.connect(self.append)
        self.mode.currentIndexChanged.connect(self.targets)
        self.world.currentIndexChanged.connect(self.targets)
        self.pet.currentRowChanged.connect(self.routes)
        self.pet.itemActivated.connect(lambda item: self.append())
        self.route.currentIndexChanged.connect(self.describe)

    def change_kind(self, i):
        self.interval.setEnabled(i == 1)
        self.interval_label.setEnabled(i == 1)

    def dirty(self):
        if not hasattr(self, "original"):
            return
        changed = self.draft() != self.original
        reason = self.save_error()
        self.save_button.setEnabled(changed and not reason and not self.active)
        self.save_button.setToolTip(reason or ("保存任务  ·  Ctrl+S" if changed else "尚未修改任务"))
        self.status.setText((reason or "修改尚未保存") if changed else "没有待保存的修改")

    def save_error(self):
        name = self.name.text().strip()
        if not name or not self.items:
            return "请填写名称并添加扫荡内容。"
        if any(i != self.index and t["name"] == name for i, t in enumerate(self.data)):
            return "任务名称重复"
        return ""

    def draft(self):
        return {
            "name": self.name.text().strip(),
            "repeat": bool(self.kind.currentIndex()),
            "interval": self.interval.value(),
            "items": self.items,
        }

    def can_leave(self):
        if self.draft() == self.original:
            return True
        if reason := self.save_error():
            return QMessageBox.question(
                dialog_parent(self), "任务未完成", f"{reason}\n要放弃这些修改吗？",
                QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Cancel,
            ) == QMessageBox.Discard
        answer = QMessageBox.question(
            dialog_parent(self),
            "任务尚未保存",
            "要保存对当前任务的修改吗？",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Save,
        )
        return answer == QMessageBox.Discard or (answer == QMessageBox.Save and self.save())

    def reload(self, i):
        with QSignalBlocker(self.list):
            self.list.clear()
            for t in self.data:
                item = QListWidgetItem(t["name"])
                first = t["items"][0][2] if t["items"] else 0
                item.setData(Qt.UserRole, (t["repeat"], len(t["items"]), first))
                item.setToolTip(t["name"])
                self.list.addItem(item)
        self.blank.setVisible(not self.data)
        self.list.setVisible(bool(self.data))
        self.load(i)

    def select(self, i):
        if i < 0 or i == self.index:
            return
        if self.can_leave():
            self.load(i)
        else:
            with QSignalBlocker(self.list):
                self.list.setCurrentRow(self.index)

    def new(self):
        if self.can_leave():
            self.load(-1)
            self.name.setFocus()

    def load(self, i):
        self.index = i
        with QSignalBlocker(self.list):
            self.list.setCurrentRow(i)
        self.delete_button.setEnabled(i >= 0)
        t = self.data[i] if i >= 0 else {"name": "", "repeat": False, "interval": 60, "items": []}
        self.items = t["items"].copy()
        self.name.setText(t["name"])
        self.kind.setCurrentIndex(int(t["repeat"]))
        self.interval.setValue(t["interval"])
        self.original = t
        self.cancel_edit()
        self.contents.show()
        self.render()
        self.dirty()
        self.status.setText("拖动调整顺序，双击可编辑" if self.items else "保存后可在左侧切换任务")

    def toggle(self):
        self.contents.setVisible(self.contents.isHidden())
        self.caption()

    def caption(self):
        folded = self.contents.isHidden()
        self.fold.setIcon(icon("up" if folded else "down", size=16))
        self.fold.setToolTip("展开任务内容" if folded else "收起任务内容")
        self.count.setText(f"{len(self.items)} 项")
        self.collapsed.setVisible(folded)

    def render(self, selected=None):
        if selected is None:
            selected = self.steps.currentRow()
        self.caption()
        self.steps.clear()
        self.steps.setVisible(bool(self.items))
        self.empty.setVisible(not self.items)
        for i, item in enumerate(self.items):
            self.render_step(i, item)
        if 0 <= selected < len(self.items):
            self.steps.setCurrentRow(selected)
            self.steps.scrollToItem(self.steps.currentItem())

    def render_step(self, i, item):
        w, m, p, key = item
        title = target_label(p, m)
        entry = QListWidgetItem()
        entry.setData(Qt.AccessibleTextRole, f"扫荡{title}")
        entry.setSizeHint(QSize(0, 78))
        self.steps.addItem(entry)
        widget = QWidget()
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(11, 5, 10, 5)
        layout.setSpacing(7)
        grip = mark("grip", "#8098b8")
        grip.setToolTip("拖动调整顺序")
        grip.setCursor(Qt.OpenHandCursor)
        layout.addWidget(grip)
        layout.addWidget(label(f"{i + 1:02}", "taskIndex"))
        image = label("")
        if p in book.FORMS:
            image.setPixmap(avatar(p, m))
        image.setFixedSize(80, 58)
        layout.addWidget(image)
        titlebox = QVBoxLayout()
        titlebox.setSpacing(4)
        titlebox.setAlignment(Qt.AlignVCenter)
        titlebox.addWidget(label("扫荡" + title, "taskTitle"))
        line = row(titlebox, 4)
        line.addWidget(mark("pin", size=14))
        line.addWidget(label(WORLDS.get(w, "未知区域")))
        line.addStretch()
        layout.addLayout(titlebox, 4)
        choice = Choice()
        choice.setObjectName("rowRoute")
        choice.setAccessibleName(f"第 {i + 1} 项的扫荡路径")
        route_choices(choice, item[:3], key)
        choice.setMinimumWidth(135)
        choice.setMaximumWidth(316)
        choice.activated.connect(lambda: self.set_route(i, choice))
        layout.addWidget(choice, 5)
        layout.addSpacing(4)
        button(layout, "编辑", lambda: self.edit(i), "edit", "taskCompact")
        up = button(layout, "", lambda: self.reorder(i, i - 1), "up", "taskIcon", "上移")
        down = button(layout, "", lambda: self.reorder(i, i + 1), "down", "taskIcon", "下移")
        up.setEnabled(i > 0)
        down.setEnabled(i < len(self.items) - 1)
        button(layout, "", lambda: self.remove(i), "trash", "taskDelete", "移除")
        self.steps.setItemWidget(entry, widget)

    def set_route(self, i, choice):
        item = [*self.items[i][:3], choice.currentData()]
        if item == self.items[i]:
            return
        try:
            resolve_task(self.host, item)
        except (OSError, ValueError, TypeError, IndexError, AttributeError, KeyError) as exc:
            self.status.setText(f"未更改路径 · {exc}")
            route_choices(choice, item[:3], self.items[i][3])
            return
        self.items[i] = item
        self.render(i)
        self.dirty()

    def show_add(self):
        self.open_picker(None)

    def edit(self, index=None):
        if index is None:
            index = self.steps.currentRow()
        if 0 <= index < len(self.items):
            self.open_picker(index)

    def open_picker(self, index):
        self.editing = index
        self.contents.show()
        self.caption()
        editing = index is not None
        if editing:
            world, mode, pet, key = self.items[index]
        else:
            world, mode, pet, key = self.host.world, self.host.mode, self.host.pet, None
        self.more.setVisible(not editing)
        self.heading.setText(f"编辑第 {index + 1} 项扫荡" if editing else "选择扫荡目标")
        self.apply_button.setText("完成编辑" if editing else "添加扫荡")
        self.pages.setCurrentWidget(self.add_panel)
        self.left.setEnabled(False)
        with QSignalBlocker(self.world), QSignalBlocker(self.mode), QSignalBlocker(self.search):
            self.world.setCurrentIndex(max(0, self.world.findData(world)))
            self.mode.setCurrentIndex(max(0, self.mode.findData(mode)))
            self.search.clear()
        self.selected_routes = {(world, mode, pet): key}
        self.targets(preferred=pet)
        self.search.setFocus()

    def cancel_edit(self):
        self.editing = None
        self.pages.setCurrentWidget(self.main)
        self.left.setEnabled(not self.active)

    def targets(self, *, preferred=None):
        world, mode = self.world.currentData(), self.mode.currentData()
        entries = self.host.book.get((world, mode), {})
        if preferred is None:
            previous = self.pet.currentData()
            if previous in book.FORMS:
                chain = book.FORMS[previous]["chain"]
                preferred = (
                    previous
                    if previous in entries
                    else next((n for n in reversed(chain) if n in entries), None)
                )
        query = self.search.text().strip().casefold()
        results = []
        for p in entries:
            form = book.FORMS[p]
            chain = form["chain"]
            title = book.title(p, mode)
            related = [book.title(chain[-1], book.FAMILY)]
            for n in chain:
                alias = book.FORMS[n]
                related.extend([alias["name"], alias["bwiki"] or "", str(alias["dex"]), str(n)])
            if query and not any(query in s.casefold() for s in related):
                continue
            rank = 0 if query == title else 1 if query in title else 2
            results.append((rank, form["dex"], p, title))
        selected = 0
        with QSignalBlocker(self.pet):
            self.pet.clear()
            for rank, _, p, title in sorted(results):
                tile = QListWidgetItem(title)
                tile.setData(Qt.UserRole, (p, mode))
                tile.setToolTip(f"{chain_names(p)}\n默认路径 · {len(entries[p].legs)} 处")
                if p == preferred and not query:
                    selected = self.pet.count()
                self.pet.addItem(tile)
            if results:
                self.pet.setCurrentRow(selected)
                self.pet.scrollToItem(self.pet.currentItem())
                if selected == 0:
                    self.pet.scrollToTop()
        self.matches.setText(f"{len(results)} 个")
        self.pet.setVisible(bool(results))
        self.no_match.setVisible(not results)
        self.routes()

    def routes(self):
        if self.pages.currentWidget() is not self.add_panel and not self.pet.count():
            return
        target = (self.world.currentData(), self.mode.currentData(), self.pet.currentData())
        if not target[-1]:
            self.preview.clear()
            self.chosen.setText("未选择奇波")
            self.chain.clear()
            self.route.clear()
            self.describe()
            return
        _, m, p = target
        self.preview.setPixmap(avatar(p, m))
        self.chosen.setText(book.title(p, m))
        self.chain.setText(chain_names(p))
        self.route_error = route_choices(self.route, target, self.selected_routes.get(target))
        self.describe()

    def describe(self):
        item = [c.currentData() for c in (self.world, self.mode, self.pet, self.route)]
        valid = False
        if item[2] is None:
            note = ""
        else:
            self.selected_routes[tuple(item[:3])] = item[3]
            self.route.setToolTip(self.route.currentText())
            try:
                plan = resolve_task(self.host, item)
                note = f"共 {len(plan['sweep'])} 处 · {WORLDS[item[0]]}"
                if self.route_error:
                    note = self.route_error
                valid = True
            except (ValueError, KeyError, IndexError, AttributeError, TypeError, OSError) as exc:
                note = f"路径不可用 · {exc}"
        self.notice.setText(note)
        self.notice.setStyleSheet("color:#58728e" if valid else "color:#b04c38")
        self.apply_button.setEnabled(valid)
        self.more.setEnabled(valid)

    def append(self, *, again=False):
        self.describe()
        if not self.apply_button.isEnabled():
            return
        item = [c.currentData() for c in (self.world, self.mode, self.pet, self.route)]
        if self.editing is None:
            i = len(self.items)
            self.items.append(item)
        else:
            i = self.editing
            self.items[i] = item
        self.render(i)
        self.dirty()
        if again:
            self.search.clear()
            self.search.setFocus()
            self.notice.setText(f"已加入{book.title(item[2], item[1])} · 共 {len(self.items)} 项")
        else:
            self.cancel_edit()
            self.steps.setFocus()

    def reorder(self, i, j):
        if i != j and 0 <= i < len(self.items) and 0 <= j < len(self.items):
            self.items.insert(j, self.items.pop(i))
            self.render(j)
            self.dirty()

    def remove(self, i=None):
        if i is None:
            i = self.steps.currentRow()
        if 0 <= i < len(self.items):
            self.items.pop(i)
            self.render(min(i, len(self.items) - 1))
            self.dirty()

    def commit(self, data, index):
        try:
            tmp = self.file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf8")
            tmp.replace(self.file)
        except OSError as exc:
            self.status.setText(str(exc))
            return False
        self.data = data
        self.reload(index)
        return True

    def remove_task(self):
        if (
            self.index < 0
            or QMessageBox.question(dialog_parent(self), "删除任务", "确认删除所选任务？") != QMessageBox.Yes
        ):
            return
        data = self.data.copy()
        data.pop(self.index)
        self.commit(data, 0 if data else -1)

    def save(self):
        if reason := self.save_error():
            self.status.setText(reason)
            return False
        if self.draft() == self.original:
            return True
        data = self.data.copy()
        i = self.index if self.index >= 0 else len(data)
        data[i : i + 1] = [self.draft()]
        if self.commit(data, i):
            self.status.setText("任务已保存")
            return True

    def record_event(self, message):
        try:
            with LOG.open("a", encoding="utf8") as out:
                out.write(f"{strftime('%H:%M:%S')}  定时任务  ·  {message}\n")
        except OSError as exc:
            self.run_message.emit("错误", f"无法写入定时任务日志 · {exc}")

    def run(self):
        if self.active:
            self.stop()
            return
        if not self.save():
            return
        try:
            reset_log()
        except OSError as exc:
            self.status.setText(f"无法初始化运行日志 · {exc}")
            return
        self.active = True
        self.left.setEnabled(False)
        self.save_button.setEnabled(False)
        self.form.setEnabled(False)
        title = f"定时任务 · {self.name.text().strip()} · {self.kind.currentText()}"
        self.run_started.emit(title)
        self.record_event(title)
        self.show_running(True)
        self.pos = 0
        self.round = 1
        self.skipped = 0
        self.dispatched = False
        self.task_started = time()
        self.due = 0
        self.phase = "sweep"
        self.stopping = False
        win32api.GetAsyncKeyState(win32con.VK_ESCAPE)
        self.tick()

    def show_running(self, on):
        self.run_button.setText("停止任务 · Esc" if on else "启动任务")
        self.run_button.setIcon(icon("stop" if on else "play", "#ffffff", 16))
        self.run_button.setToolTip("停止任务" if on else "保存并启动当前任务")
        self.run_button.setObjectName("taskStop" if on else "taskMain")
        self.run_button.style().unpolish(self.run_button)
        self.run_button.style().polish(self.run_button)

    def stop(self):
        if not self.active or self.stopping:
            return
        self.stopping = True
        if self.worker is not None or self.launching:
            CANCEL.touch()
        else:
            # An interval has no sweep worker left to handle the pause.
            try:
                self.worker = start(None, pause_only=True, task_started=self.task_started)
                self.worker_started.emit()
            except (RuntimeError, OSError, ValueError, pywintypes.error) as exc:
                self.finish(f"已停止任务，未确认游戏暂停 · {exc}")
                return
        self.status.setText("正在停止任务并暂停游戏…")

    def finish(self, text):
        self.active = False
        self.phase = "idle"
        self.left.setEnabled(True)
        self.dirty()
        self.form.setEnabled(True)
        failed = text.startswith(("任务中止", "无法")) or "未启动" in text or "未确认游戏暂停" in text
        self.record_event(text)
        self.run_finished.emit(text, failed)
        self.show_running(False)
        self.status.setText(text)

    def tick(self):
        # ShellExecuteEx can pump Qt timer events before it returns the process handle.
        if self.dispatching:
            return
        self.dispatching = True
        try:
            self.advance()
        finally:
            self.dispatching = False

    def menu_worker(self, phase):
        self.phase = phase
        pause = phase in ("pausing", "finishing")
        if phase == "finishing":
            self.status.setText("任务已执行完毕，正在暂停游戏…")
        elif pause:
            self.status.setText(f"第 {self.round - 1} 轮结束，正在暂停游戏…")
        else:
            self.status.setText("正在恢复游戏并重新检查奇波刷新状态…")
        self.launching = True
        try:
            if pause:
                self.worker = start(None, pause_only=True, scheduled=True, task_started=self.task_started)
            else:
                self.worker = start(None, resume_only=True, task_started=self.task_started)
            self.worker_started.emit()
            if self.stopping:
                CANCEL.touch()
        except (RuntimeError, OSError, ValueError, pywintypes.error) as exc:
            self.finish(f"无法{'暂停' if pause else '恢复'}游戏，任务已停止 · {exc}")
        finally:
            self.launching = False

    def next_item(self, *, empty=False):
        if empty:
            item = self.items[self.pos]
            message = f"第 {self.round} 轮 · {book.title(item[2], item[1])} 已无可扫荡点位"
            self.record_event(message)
            self.run_message.emit("跳过", message)
        self.skipped += int(empty)
        self.pos += 1
        if self.pos < len(self.items):
            return
        if not self.kind.currentIndex():
            status = "剩余子路径均已扫荡完成" if empty else "任务完成"
            self.completion_text = (
                f"{status} · 已执行 {self.pos - self.skipped} 项扫荡 · 已跳过 {self.skipped} 项"
            )
            if self.dispatched:
                self.menu_worker("finishing")
            else:
                self.finish(self.completion_text)
            return
        self.pos = self.skipped = 0
        self.round += 1
        self.menu_worker("pausing")

    def advance(self):
        if not self.active:
            return
        # The worker owns Esc during a sweep, including its own map navigation.
        if self.worker is None and win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8001:
            self.stop()
        if not self.active:
            return
        if self.stopping and self.worker is None:
            return
        if self.worker is not None:
            if not finished(self.worker):
                return
            code = win32process.GetExitCodeProcess(self.worker)
            self.worker_finished.emit()
            self.worker.Close()
            self.worker = None
            win32api.GetAsyncKeyState(win32con.VK_ESCAPE)
            empty = self.phase == "sweep" and code == EMPTY_SWEEP
            if self.stopping or (code and not empty):
                reason = last_message().split("  ·  ", 1)[-1] or "扫荡未完成"
                self.finish(("已停止任务 · " if self.stopping else "任务中止 · ") + reason)
                return
            if self.phase == "finishing":
                self.finish(self.completion_text + " · 游戏已暂停")
                return
            if self.phase == "pausing":
                self.phase = "waiting"
                self.due = monotonic() + self.interval.value()
                message = f"等待 {self.interval.value()} 秒后开始第 {self.round} 轮"
                self.record_event(message)
                self.run_message.emit("任务", message)
            elif self.phase == "resuming":
                # The parent read its frame before noticing that the worker
                # finished. Check the next UI poll, never the paused snapshot.
                self.phase = "refresh"
                self.due = monotonic() + 8
                return
            else:
                self.next_item(empty=empty)
                if not self.active or self.worker is not None:
                    return
        if self.phase == "waiting":
            left = self.due - monotonic()
            if left <= 0:
                self.menu_worker("resuming")
            else:
                self.status.setText(f"游戏已暂停 · 距第 {self.round} 轮还有 {ceil(left)} 秒 · Esc 停止")
            return
        if self.phase == "refresh":
            f = self.host.frame
            if not (f and f.mode == "play" and f.top_page != "pageMainMenu" and f.groups_ready):
                if monotonic() >= self.due:
                    self.stop()
                return
            self.phase = "sweep"
        # A single tick can discard consecutive empty tasks. End at the
        # current round boundary even if every task was empty.
        try:
            while True:
                item = self.items[self.pos]
                self.steps.setCurrentRow(self.pos)
                args = resolve_task(self.host, item)
                args["shared"] = shared_targets(self.host, self.items, self.pos, args)
                if not task_empty(self.host, args):
                    break
                self.next_item(empty=True)
                if not self.active or self.worker is not None:
                    return
            if self.host.frame and self.host.frame.top_page == "pageMainMenu":
                self.menu_worker("resuming")
                return
            if reason := self.host.ready_reason(item[0]):
                raise ValueError(reason)
            if item[0] != self.host.world:
                self.host.choose_world(item[0])
            self.launching = True
            try:
                message = f"第 {self.round} 轮 · {self.pos + 1}/{len(self.items)} · 扫荡{book.title(item[2], item[1])}"
                self.record_event(message)
                self.run_message.emit("进度", message)
                self.worker = start(args["sweep"][0], scheduled=True, task_started=self.task_started, **args)
                self.worker_started.emit()
                self.dispatched = True
            finally:
                self.launching = False
            if self.stopping:
                CANCEL.touch()
                return
            if not self.active:
                self.active = True
                self.form.setEnabled(False)
                self.stop()
                return
            self.status.setText(
                f"第 {self.round} 轮   ·   {self.pos + 1}/{len(self.items)}   ·   扫荡{book.title(item[2], item[1])}"
            )
        except (
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            RuntimeError,
            OSError,
            AttributeError,
            pywintypes.error,
        ) as exc:
            self.finish(f"第 {self.pos + 1} 项未启动 · {exc}")
