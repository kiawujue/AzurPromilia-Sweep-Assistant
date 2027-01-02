"""Saved sweep queues. Waiting never creates an input worker."""

import json
from copy import deepcopy
from pathlib import Path
from datetime import date
from math import ceil
from time import monotonic, strftime, time

import pywintypes
import win32api
import win32con
import win32gui
import win32process
from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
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

import background
import catch_rules
import route_book as book
import sharing
import sweep
import task_paths
from boss_settings import Policy
from catch_page import TaskRulePicker
from dialog_style import dialog_parent
from game_connection import game_window
from launch import CANCEL, LOG, finished, last_message, reset_log, start
from model import DATA, WORLDS, located, same_site, target
from mixed_sweep import departure_runs, map_order
from catalogue_ui import rare_icon
from task_cards import TaskCards
from task_widgets import Queue, SavedTask, TargetGrid, avatar
from theme import STYLE, ComboBox, icon
from recovery import DEFERRED_SWEEP
from records import SpecialRoutes, special_hints
from tracker import EMPTY_SWEEP, SweepGroups, scan_nodes, scanned_nodes


import boss_sweep
import eggs

BOSS = "boss_sweep"
CHESTS = "chests"
EGGS = "eggs"
SPECIAL = "special"
SCAN = "scan_maps"
IDLE = "idle"
MAX_MIXED_RADIUS = 500
FREQUENCY = {"follow": "跟随任务类型", "daily": "每日一次"}
TITLES = {BOSS: "BOSS 扫荡", CHESTS: "宝箱扫荡", EGGS: "奇波蛋扫荡", SPECIAL: "特殊奇波捕捉", SCAN: "一键扫图", IDLE: "挂机"}
STEP_ICONS = {BOSS: "monster", CHESTS: "chest", EGGS: "egg", SPECIAL: "star", SCAN: "map", IDLE: "clock"}


def idle_text(seconds):
    if not seconds:
        return "永久挂机"
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def valid_step(item):
    if not isinstance(item, list) or len(item) != 4:
        return False
    world, mode, pet, arg = item
    if mode == IDLE:
        return world == pet == 0 and type(arg) is int and 0 <= arg <= 2147483647
    if mode == SCAN:
        return world == pet == 0 and isinstance(arg, str) and arg in FREQUENCY
    if mode == BOSS:
        try:
            return world == pet == 0 and isinstance(arg, list) and bool(boss_sweep.validate(arg))
        except ValueError:
            return False
    if mode == EGGS:
        return (world == pet == 0 and isinstance(arg, list) and bool(arg)
                and all(isinstance(k, str) and k in eggs.TYPES for k in arg) and len(set(arg)) == len(arg))
    if mode == CHESTS:
        return item == [0, CHESTS, 0, None]
    if mode == SPECIAL:
        return (world == 0 or world in WORLDS) and pet == 0 and catch_rules.valid_task_cards(arg)
    return all(type(v) is int for v in item[:3]) and isinstance(arg, (str, type(None)))


def family_of(pet):
    return book.FORMS[pet]["chain"][-1] if pet in book.FORMS else pet


def step_key(item):
    world, mode, pet, _ = item
    return mode if mode in TITLES else (world, family_of(pet))


def normalize_steps(items):
    """Preserve scheduled actions and discard legacy route selectors."""
    seen, result = set(), []
    for item in items:
        key = step_key(item)
        if key != IDLE and key in seen:
            continue
        seen.add(key)
        if item[1] == SPECIAL:
            item = [0, SPECIAL, 0, item[3]]
        elif item[1] not in TITLES:
            item = [item[0], book.FAMILY, family_of(item[2]), None]
        result.append(item)
    return result


def step_name(item):
    return TITLES.get(item[1]) or "扫荡" + target_label(item[2], item[1])


def card_summary(config):
    count = len(set(config.get("rainbow_families", [])))
    extra = f" · {count} 个种族幻彩抓闪光" if count else ""
    if config["auto"]:
        return "最高级常规卡" + (extra or " · 不使用幻彩")
    families = {book.FORMS[int(p)]["chain"][-1] for p in config["overrides"]}
    return f"全局用卡 · {catch_rules.NAMES[config['card']]}   /   {len(families)} 个种族单独设置{extra}"


def automatic_task(task):
    result = deepcopy(task)
    result.pop("path_edits", None)
    result.pop("pins", None)
    result.pop("precision", None)
    for item in result["items"]:
        if item[1] not in TITLES:
            item[3] = None
    return result


def task_document(host, task):
    """Export the schedule without personal paths or map-specific geometry."""
    return {"format": "kibo.schedule", "version": 1, "task": automatic_task(task), "routes": {}}


def unpack_task(host, doc, names):
    """Older exports may include recordings. Import the scheduled actions only."""
    if doc["format"] != "kibo.schedule" or doc["version"] != 1:
        raise ValueError("请选择助手导出的定时任务文件")
    task = deepcopy(doc["task"])
    if (type(task["repeat"]) is not bool or type(task["interval"]) is not int
            or not 0 <= task["interval"] <= 604800
            or type(task.get("rounds", 0)) is not int or not 0 <= task.get("rounds", 0) <= 999999
            or type(task.get("mixed", False)) is not bool
            or type(task.get("single", False)) is not bool
            or not catch_rules.valid_ids(task.get("capture_rules", []))
            or type(task.get("radius", 30)) is not int or not 1 <= task.get("radius", 30) <= MAX_MIXED_RADIUS
            or not isinstance(task["items"], list) or not task["items"]
            or not all(valid_step(item) for item in task["items"])
            or len(normalize_steps(task["items"])) != len(task["items"])):
        raise ValueError("任务设置或列表无效")
    task = automatic_task(task)
    task["items"] = normalize_steps(task["items"])
    task["name"] = sharing.unique_name(task["name"], names, 50)
    for world, mode, pet, _ in task["items"]:
        if mode not in TITLES and pet not in host.book.get((world, mode), {}):
            raise ValueError("任务包含无效的地图或奇波")
    return task, []


def all_ignored(app, item):
    w, mode, pet, _ = item
    entry = app.book[w, mode][pet]
    if not entry.ignored:
        return False
    form = None if mode == book.FAMILY else pet
    excluded = sweep.excluded_lines(entry.spots, form, entry.ignored)
    return bool(entry.spots) and all(s.line in excluded for s in entry.spots)


def resolve_task(app, item, *, mixed=False, items=()):
    w, m, p, _ = item
    entry = app.book[w, m][p]
    policy = entry.policy
    legs = entry.legs
    types = next((i[3] for i in items if i[1] == BOSS), ())
    reserved = {l.spot.line for l in legs if boss_sweep.owns(l.spot, types)}
    if reserved:
        # Removing a boss may remove the departure for a whole run.
        # Replan without changing the user's standalone catalogue policy.
        remaining = [l.spot for l in legs if l.spot.line not in reserved]
        # A normal family spawn can lie inside its own boss arena (猪古力).
        # Never drop that spawn when transferring combat ownership.
        restricted = Policy(include=False, avoid=policy.avoid)
        if not any(restricted.blocked(s) for s in remaining):
            policy = restricted
        legs = sweep.system_path(remaining, app.pools[w], avoid_boss=policy.avoid,
                                 include_boss=policy.include)
    if mixed:
        legs = map_order(legs)
    path = [leg.spot.line for leg in legs]
    transfers = [leg.node for leg in legs]
    if not path and not reserved:
        if any(policy.blocked(s) for s in entry.spots):
            raise ValueError("当前 BOSS 设置下没有可用站点，请检查该奇波的扫荡设置")
        raise ValueError("没有可用站点")
    ids = [x for x in path if type(x) is int]
    lookup = {s.line: s for s in entry.spots}
    for line in ids:
        spot = lookup[line]
        if not policy.blocked(spot):
            continue
        raise ValueError("默认路径包含被 BOSS 设置禁用的站点，请重新规划")
    nodes = app.pools[w]
    if transfers:
        if any(n is not None and n not in nodes for n in transfers):
            raise ValueError("传送点已失效")
        origin = transfers[0]
    else:
        origin = None
    return {
        "pet": p,
        "sweep": ids,
        "drawing": path,
        "origin": origin,
        "transfers": transfers or None,
        "family": m == book.FAMILY,
        "system": True,
        "avoid_boss": policy.avoid,
        "include_boss": policy.include,
    }


def capture_routes(host, world, items, *, mixed=False):
    """Freeze existing paths only. The worker chooses live stations after loading the map."""
    routes = []
    seen = set()
    # Special capture can reach a family via a fallback name route. Keep
    # ignored stations out of that fallback as well as the family plan.
    hidden = {
        (family, spot.object_id)
        for family, entry in host.book[world, book.FAMILY].items() if entry.ignored
        for spot in entry.spots if sweep.member_ids(spot, None) <= entry.ignored
    }

    def add(item):
        key = tuple(item)
        if key not in seen and not all_ignored(host, item):
            seen.add(key)
            plan = resolve_task(host, item, mixed=mixed)
            if item[3] is not None:
                w, mode, pet, _ = item
                entry = host.book[w, mode][pet]
                form = None if mode == book.FAMILY else pet
                plan["ignored_stops"] = [
                    s.line for s in entry.spots if sweep.member_ids(s, form) <= entry.ignored
                ]
            if hidden and not plan["family"]:
                ignored = set(plan.get("ignored_stops", ()))
                for line in plan["sweep"]:
                    spot = target(line, host.catalog)
                    if (spot.chain[-1], spot.object_id) in hidden:
                        ignored.add(line)
                if ignored:
                    plan["ignored_stops"] = sorted(ignored)
            routes.append(plan)

    for item in items:
        if item[0] == world and item[1] not in TITLES:
            add(item)
    for mode in (book.NAME, book.FAMILY):
        for pet, entry in host.book[world, mode].items():
            if not entry.legs:
                continue
            add([world, mode, pet, None])
    if not routes:
        raise ValueError(f"{WORLDS[world]}没有可用的图鉴路径")
    return routes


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


def scheduled_stops(host, items, *, world=None, skip=None):
    """All selected sweep slots, independent of mixed-route insertion distance."""
    for i, item in enumerate(items):
        if i == skip or (world is not None and item[0] != world) or item[1] in TITLES:
            continue
        try:
            planned = resolve_task(host, item, items=items)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, OSError):
            # Invalid paths never expand the lock set. Report them at their own turn.
            continue
        form = None if planned["family"] else planned["pet"]
        for line in planned["sweep"]:
            other = target(line, host.catalog)
            if item[3] is not None:
                if sweep.member_ids(other, form) <= host.book[item[0], item[1]][item[2]].ignored:
                    continue
            yield line, form, planned.get("avoid_boss", False), planned.get("include_boss", True)


def shared_targets(host, items, index, args, *, combat=None):
    w, _, pet, _ = items[index]
    policy = Policy(include=args.get("include_boss", True), avoid=args.get("avoid_boss", False))
    stops = [target(line, host.catalog) for line in args["sweep"]]
    extra = set()
    for row in scheduled_stops(host, items, world=w, skip=index):
        line, form, _, _ = row
        other = target(line, host.catalog)
        # A queued boss may be exempt for its own task but not this one.
        if policy.blocked(other, pet=pet):
            continue
        if combat is not None:
            combat.append(row)
        # Only co-located tasks expand the initial pull. Other scheduled
        # slots become eligible solely after joining the actual battle.
        if any(same_site(s, other) or (
            s.conditional and other.conditional and s.world == other.world
            and s.object_id == other.object_id
        ) for s in stops):
            extra.add((line, form))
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


class Tasks(QWidget):
    idle_home_seconds = 60
    home_interval = Signal(str)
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
        self._special_followup = None
        self._special_seen = {}
        self.editing = None
        self.setStyleSheet(STYLES if host.styleSheet() else STYLE + STYLES)
        outer = column(self, gap=0)
        body = row(outer, 12)
        self.body = body
        self.sidebar = QStackedWidget()
        body.addWidget(self.sidebar, 6)
        self.left = QFrame()
        self.left.setObjectName("taskPanel")
        self.left.setMinimumWidth(218)
        self.sidebar.addWidget(self.left)
        left = column(self.left, 14, 12)
        head = row(left)
        head.addWidget(label("我的任务", "taskHead"), 1)
        self.import_button = button(head, "导入", self.import_task, "down", "taskCompact")
        self.export_button = button(head, "导出", self.export_task, "up", "taskCompact")
        self.new_button = button(head, "新建", self.new, "plus", "taskCompact")
        self.list = QListWidget()
        self.list.setMinimumWidth(0)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        self.list.setCursor(Qt.PointingHandCursor)
        self.list.setMouseTracking(True)
        self.list.setItemDelegate(SavedTask(self.list))
        self.list.currentRowChanged.connect(self.select)
        self.list.itemDoubleClicked.connect(lambda _: self.edit_task())
        left.addWidget(self.list, 1)
        self.blank = label("还没有保存的任务")
        self.blank.setAlignment(Qt.AlignCenter)
        left.addWidget(self.blank, 1)
        self.list_status = label("")
        self.list_status.setWordWrap(True)
        left.addWidget(self.list_status)
        actions = row(left)
        self.delete_button = button(actions, "删除任务", self.remove_task, "trash", "taskDelete")
        actions.addStretch()
        self.edit_button = button(actions, "编辑任务", self.edit_task, "edit")
        self.start_saved = button(actions, "启动任务", self.run, "play", "taskMain")

        self.panel = QFrame()
        self.panel.setObjectName("taskPanel")
        self.sidebar.addWidget(self.panel)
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
                    or type(t.get("rounds", 0)) is not int or not 0 <= t.get("rounds", 0) <= 999999
                    or type(t.get("mixed", False)) != bool
                    or type(t.get("single", False)) is not bool
                    or not catch_rules.valid_ids(t.get("capture_rules", []))
                    or type(t.get("radius", 30)) != int or not 1 <= t.get("radius", 30) <= MAX_MIXED_RADIUS
                    or not isinstance(t["items"], list)
                    or not all(valid_step(x) for x in t["items"])
                    for t in data
                ):
                    raise ValueError("格式错误")
                self.data = [automatic_task(t) for t in data]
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
        self.rounds = QSpinBox()
        self.rounds.setRange(0, 999999)
        self.rounds.setSpecialValueText("∞")
        self.rounds.setToolTip("完成指定轮数后停止，输入 0 表示无限循环")
        for title, widget in [
            ("任务名称", self.name),
            ("任务类型", self.kind),
            ("轮次间隔", self.interval),
            ("循环轮数", self.rounds),
        ]:
            field = QVBoxLayout()
            field.setSpacing(6)
            settings.addLayout(field, 2 if widget is self.name else 1)
            caption = label(title)
            if widget in (self.interval, self.rounds):
                if widget is self.interval:
                    self.interval_label = caption
                else:
                    self.rounds_label = caption
                caption.setObjectName("interval")
                caption.setToolTip(widget.toolTip())
            caption.setBuddy(widget)
            field.addWidget(caption)
            widget.setFixedHeight(37)
            widget.setAccessibleName(title)
            field.addWidget(widget)
        self.kind.currentIndexChanged.connect(self.change_kind)
        self.change_kind(0)
        self.name.textChanged.connect(self.dirty)
        self.interval.valueChanged.connect(self.dirty)
        self.rounds.valueChanged.connect(self.dirty)
        self.kind.currentIndexChanged.connect(self.dirty)
        tools = row(main)
        self.fold = button(tools, "任务内容", self.toggle, "down", "taskFold")
        self.count = label("", "taskCount")
        tools.addWidget(self.count)
        tools.addStretch()
        self.rule_button = button(tools, "应用捕捉规则", self.pick_capture_rules, "target", "taskCompact")
        self.rule_button.setToolTip("勾选的规则只用于本任务的扫荡目标，优先于全局规则。其他奇波仍按全局设置处理。")
        self.mixed = QCheckBox("混合扫荡")
        self.mixed.setToolTip("按手动任务顺序优先选择包含当前目标的路线，从传送点起依次处理沿途目标。挂机前后分开规划。")
        self.radius = QSpinBox()
        self.radius.setRange(1, MAX_MIXED_RADIUS)
        self.radius.setKeyboardTracking(False)
        self.radius.setValue(30)
        self.radius.setButtonSymbols(QSpinBox.NoButtons)
        self.radius.setAlignment(Qt.AlignCenter)
        self.radius.setFixedSize(58, 32)
        self.radius.setStyleSheet("QSpinBox {padding: 0 4px;} QSpinBox::up-button,QSpinBox::down-button {width:0; height:0;}")
        self.radius.setAccessibleName("混合扫荡距离（米）")
        self.radius.setToolTip(f"点位到途经路线的水平距离上限（1–{MAX_MIXED_RADIUS} 米）\n飞行时高差只计入耗时，步行时高差不超过 10 米")
        self.radius_unit = QLabel("米")
        self.radius_unit.setBuddy(self.radius)
        self.mixed.toggled.connect(self.dirty)
        self.radius.valueChanged.connect(self.dirty)
        tools.addWidget(self.mixed)
        tools.addWidget(self.radius)
        tools.addWidget(self.radius_unit)
        self.add_button = button(tools, "添加任务", self.show_add, "plus")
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
        title = label("添加第一项任务", "taskTitle")
        title.setAlignment(Qt.AlignCenter)
        empty.addWidget(title)
        b = row(empty)
        b.addStretch()
        button(b, "添加任务", self.show_add, "plus", "taskMain")
        b.addStretch()
        empty.addStretch()
        self.collapsed = QWidget()
        main.addWidget(self.collapsed, 1)
        bottom = row(right)
        self.status = label("")
        self.status.setWordWrap(True)
        self.status.setMinimumWidth(0)
        bottom.addWidget(self.status, 1)
        self.back = button(bottom, "返回列表", self.back_to_list)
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
        self.step_type = Choice()
        self.step_type.setAccessibleName("任务类型")
        self.step_type.setMinimumWidth(172)
        self.step_type.addItem(icon("book"), "奇波扫荡", "sweep")
        for kind, name in TITLES.items():
            self.step_type.addItem(icon(STEP_ICONS[kind]), name, kind)
        head.addWidget(self.step_type)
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
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.find_target = QShortcut(QKeySequence.Find, self.add_panel)
        self.find_target.activated.connect(self.search.setFocus)
        self.find_target.activated.connect(self.search.selectAll)
        self.search.setToolTip("输入名称或进化形态筛选，按回车确认选择  ·  Ctrl+F")
        self.search.setPlaceholderText("搜索种族或进化形态")
        self.search.addAction(icon("search"), QLineEdit.LeadingPosition)
        for obj, weight in [(self.world, 5), (self.search, 12)]:
            obj.setFixedHeight(37)
            filters.addWidget(obj, weight)
        self.pet = TargetGrid()
        self.pet.setAccessibleName("奇波图鉴")
        layout.addWidget(self.pet, 1)
        self.no_match = label("未找到匹配的奇波，换个名称或区域试试")
        self.no_match.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.no_match, 1)
        self.other = QFrame()
        self.other.setObjectName("taskFoot")
        layout.addWidget(self.other, 1)
        info = column(self.other, 22, 14)
        info.addStretch()
        self.other_icon = QLabel()
        self.other_icon.setAlignment(Qt.AlignCenter)
        info.addWidget(self.other_icon)
        self.other_title = label("", "taskHead")
        self.other_note = label("")
        self.other_note.setWordWrap(True)
        for widget in (self.other_title, self.other_note):
            widget.setAlignment(Qt.AlignCenter)
            info.addWidget(widget)
        self.boss_checks = {}
        for key, name in boss_sweep.TYPES.items():
            check = self.boss_checks[key] = QCheckBox(name)
            check.setChecked(True)
            check.clicked.connect(self.describe)
            info.addWidget(check, 0, Qt.AlignCenter)
        from egg_page import egg_check
        self.egg_filters = QWidget()
        grid = QGridLayout(self.egg_filters)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(20)
        self.egg_checks = {}
        for i, key in enumerate(eggs.TYPES):
            check = self.egg_checks[key] = egg_check(key)
            check.clicked.connect(self.describe)
            grid.addWidget(check, i // 2, i % 2)
        info.addWidget(self.egg_filters, 0, Qt.AlignCenter)
        self.frequency = Choice()
        self.frequency.setAccessibleName("扫图频率")
        for value, title in FREQUENCY.items():
            self.frequency.addItem(title, value)
        self.frequency.setMinimumWidth(200)
        info.addWidget(self.frequency, 0, Qt.AlignCenter)
        self.idle_controls = QFrame()
        controls = QHBoxLayout(self.idle_controls)
        self.idle_mode = Choice()
        self.idle_mode.setAccessibleName("挂机模式")
        self.idle_mode.addItem("指定时间", False)
        self.idle_mode.addItem("永久", True)
        controls.addWidget(self.idle_mode)
        self.idle_fields = []
        for unit, maximum in (("小时", 596523), ("分", 59), ("秒", 59)):
            field = QSpinBox()
            field.setAccessibleName("挂机" + unit)
            field.setRange(0, maximum)
            field.setSuffix(" " + unit)
            field.setMinimumWidth(110 if unit == "小时" else 80)
            field.valueChanged.connect(self.describe)
            controls.addWidget(field)
            self.idle_fields.append(field)
        self.idle_mode.currentIndexChanged.connect(self.describe)
        info.addWidget(self.idle_controls, 0, Qt.AlignCenter)
        info.addStretch()
        self.cards_area = QFrame()
        self.cards_layout = column(self.cards_area, 0)
        layout.addWidget(self.cards_area, 1)
        self.cards = None
        summary = self.summary = QFrame()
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
        actions = row(layout)
        self.notice = label("")
        self.notice.setWordWrap(True)
        actions.addWidget(self.notice, 1)
        self.more = button(actions, "添加并继续", lambda: self.append(again=True), "plus")
        self.apply_button = button(actions, "添加任务", self.append, "check", "taskMain")
        self.card_config = catch_rules.task_cards()
        self.frequency.currentIndexChanged.connect(self.describe)
        self.step_type.currentIndexChanged.connect(self.change_step)
        self.search.textChanged.connect(self.targets)
        self.search.returnPressed.connect(self.append)
        self.world.currentIndexChanged.connect(self.change_step)
        self.pet.currentRowChanged.connect(self.routes)
        self.pet.itemActivated.connect(lambda item: self.append())

    def change_step(self, *, preferred=None):
        kind = self.step_type.currentData()
        sweep_step = kind == "sweep"
        for widget in (self.search, self.summary, self.matches):
            widget.setVisible(sweep_step)
        self.find_target.setEnabled(sweep_step)
        self.world.setVisible(sweep_step)
        self.other.setVisible(kind in (BOSS, CHESTS, EGGS, SCAN, IDLE))
        self.idle_controls.setVisible(kind == IDLE)
        for check in self.boss_checks.values():
            check.setVisible(kind == BOSS)
        self.egg_filters.setVisible(kind == EGGS)
        self.frequency.setVisible(kind == SCAN)
        self.cards_area.setVisible(kind == SPECIAL)
        if sweep_step:
            self.targets(preferred=preferred)
            return
        self.pet.hide()
        self.no_match.hide()
        if kind == IDLE:
            self.other_icon.setPixmap(icon("clock", "#2462ce", 32).pixmap(32, 32))
            self.other_title.setText("挂机时间")
            self.other_note.setText("确认游戏暂停后开始计时。开启家园自动化后，按家园中枢设置的间隔收获。")
        elif kind == SCAN:
            self.other_icon.setPixmap(icon("map", "#2462ce", 32).pixmap(32, 32))
            self.other_title.setText(TITLES[kind])
            self.other_note.setText(
                "从当前地图开始，依次传送到两张地图的星脉节点、简易节点和 BOSS 传送点。\n每站刷新图鉴后立即前往下一站。"
            )
        elif kind == BOSS:
            self.other_icon.setPixmap(icon(STEP_ICONS[BOSS], "#2462ce", 32).pixmap(32, 32))
            self.other_title.setText(TITLES[kind])
            self.other_note.setText("依次扫荡两张地图，再从首站循环。精英和普通每点每日 5 次，日常 1 次。")
        elif kind == EGGS:
            self.other_icon.setPixmap(icon("egg", "#2462ce", 32).pixmap(32, 32))
            self.other_title.setText(TITLES[kind])
            self.other_note.setText("飞往两张地图上勾选的奇波蛋，到达附近下坐骑拾取。")
        elif kind == CHESTS:
            self.other_icon.setPixmap(icon("chest", "#2462ce", 32).pixmap(32, 32))
            self.other_title.setText(TITLES[kind])
            self.other_note.setText(
                "从角色所在地图开始，依次扫荡两张地图的日常宝箱和宝箱怪。\n沿用宝箱扫荡页的路径设置，跳过当天已领取的宝箱。"
            )
        else:
            self.show_cards()
        self.describe()

    def show_cards(self):
        if self.cards is not None:
            self.cards_layout.removeWidget(self.cards)
            self.cards.hide()
            self.cards.deleteLater()
        families = {family for world in WORLDS for family in self.host.book[world, book.FAMILY]}
        # Include alternate rolls and merge shared evolution chains across maps.
        families.update(spot.chain[-1] for spot in getattr(self.host, "catalog", {}).values()
                        if spot.world in WORLDS)
        self.cards = TaskCards(self.cards_area, families, self.card_config)
        self.cards_layout.addWidget(self.cards)
        self.cards.changed.connect(self.update_cards)

    def update_cards(self):
        self.card_config = self.cards.config()
        self.describe()

    def change_kind(self, i):
        self.rounds.setEnabled(i == 1)
        self.rounds_label.setEnabled(i == 1)
        self.interval.setEnabled(i == 1)
        self.interval_label.setEnabled(i == 1)

    def dirty(self):
        if not hasattr(self, "original") or getattr(self, "loading", False):
            return
        if hasattr(self.host, "overview"):
            self.host.overview.queue()
        changed = self.draft() != self.original
        reason = self.save_error()
        self.save_button.setEnabled(changed and not reason and not self.active)
        self.save_button.setToolTip(reason or ("保存任务  ·  Ctrl+S" if changed else "尚未修改任务"))
        self.status.setText((reason or "修改尚未保存") if changed else "没有待保存的修改")

    def save_error(self):
        name = self.name.text().strip()
        if not name or not self.items:
            return "请填写名称并添加任务内容。"
        keys = [step_key(item) for item in self.items if item[1] != IDLE]
        if len(set(keys)) != len(keys):
            return "任务中有重复项，请移除后再保存。"
        if any(i != self.index and t["name"] == name for i, t in enumerate(self.data)):
            return "任务名称重复"
        return ""

    def draft(self):
        return {
            "name": self.name.text().strip(),
            "repeat": bool(self.kind.currentIndex()),
            "interval": self.interval.value(),
            **({"rounds": self.rounds.value()} if self.rounds.value() else {}),
            **({"mixed": True} if self.mixed.isChecked() else {}),
            **({"radius": self.radius.value()} if self.radius.value() != 30 else {}),
            **({"capture_rules": list(self.capture_ids)} if self.capture_ids else {}),
            "items": self.items,
        }

    def pick_capture_rules(self):
        try:
            available = catch_rules.load()
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))
            return
        dialog = TaskRulePicker(self, available, self.capture_ids,
                                stock_source=lambda: self.host.frame.cards if self.host.frame else {})
        if dialog.exec() == QDialog.Accepted:
            self.set_capture_rules(dialog.selected())
            self.dirty()
        dialog.deleteLater()

    def set_capture_rules(self, ids):
        self.capture_ids = list(ids)
        self.rule_button.setText("应用捕捉规则" + (f" · {len(ids)}" if ids else ""))

    def capture_args(self):
        return {"capture_rules": self.capture_ids.copy()} if self.capture_ids else {}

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
            self.edit_task()
            self.name.setFocus()

    def edit_task(self):
        if not self.active:
            self.sidebar.setCurrentWidget(self.panel)
            if hasattr(self.host, "overview"):
                self.host.overview.queue()

    def back_to_list(self):
        if self.active or not self.can_leave():
            return
        self.load(self.index if self.index >= 0 else (0 if self.data else -1))
        self.sidebar.setCurrentWidget(self.left)
        if hasattr(self.host, "overview"):
            self.host.overview.queue()

    def load(self, i):
        self.loading = True
        self.index = i
        with QSignalBlocker(self.list):
            self.list.setCurrentRow(i)
        self.delete_button.setEnabled(i >= 0)
        for b in (self.edit_button, self.start_saved, self.export_button):
            b.setEnabled(i >= 0)
        self.list_status.setText("双击任务可编辑，右侧显示所选任务路线。" if i >= 0 else "新建任务或导入任务文件。")
        t = self.data[i] if i >= 0 else {"name": "", "repeat": False, "interval": 60, "items": []}
        self.items = normalize_steps(t["items"])
        self.set_capture_rules(t.get("capture_rules", []))
        self.name.setText(t["name"])
        self.kind.setCurrentIndex(int(t["repeat"]))
        self.interval.setValue(t["interval"])
        self.rounds.setValue(t.get("rounds", 0))
        self.mixed.setChecked(t.get("mixed", False))
        self.radius.setValue(t.get("radius", 30))
        self.original = {k: v for k, v in t.items() if k != "single"}
        if not self.original.get("rounds"):
            self.original.pop("rounds", None)
        self.previous_layout = deepcopy(self.items), self.radius.value()
        self.loading = False
        self.cancel_edit()
        self.contents.show()
        self.render()
        self.dirty()
        if self.items != t["items"]:
            self.status.setText("已更新旧任务设置，重复项保留首项。保存时备份旧配置。")
            self.save_button.setEnabled(not self.save_error())
        else:
            self.status.setText("拖动调整顺序，双击可编辑" if self.items else "填写名称并添加任务内容")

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
        for i, item in enumerate(self.execution_items):
            self.render_step(i, item)
        if 0 <= selected < len(self.items):
            self.steps.setCurrentRow(selected)
            self.steps.scrollToItem(self.steps.currentItem())

    def render_step(self, i, item):
        w, m, p, key = item
        title = step_name(item)
        entry = QListWidgetItem()
        entry.setData(Qt.AccessibleTextRole, title)
        entry.setSizeHint(QSize(0, 78))
        self.steps.addItem(entry)
        widget = QWidget()
        layout = QHBoxLayout(widget)
        layout.setContentsMargins(11, 5, 10, 5)
        layout.setSpacing(4)
        grip = mark("grip", "#8098b8")
        grip.setToolTip("拖动调整顺序")
        grip.setCursor(Qt.OpenHandCursor)
        layout.addWidget(grip)
        layout.addWidget(label(f"{i + 1:02}", "taskIndex"))
        image = label("")
        if m in TITLES:
            image.setAlignment(Qt.AlignCenter)
            image.setPixmap(rare_icon() if m == SPECIAL else icon(STEP_ICONS[m], "#2462ce", 32).pixmap(32, 32))
        elif p in book.FORMS:
            image.setPixmap(avatar(p, m))
        image.setFixedSize(40, 40)
        if not image.pixmap().isNull():
            pix = image.pixmap()
            image.setAlignment(Qt.AlignCenter)
            image.setPixmap(pix.scaled(image.size() * pix.devicePixelRatio(), Qt.KeepAspectRatio, Qt.SmoothTransformation))
        layout.addWidget(image)
        titlebox = QVBoxLayout()
        titlebox.setSpacing(4)
        titlebox.setAlignment(Qt.AlignVCenter)
        caption = label(title, "taskTitle")
        caption.setToolTip(title)
        caption.setText(caption.fontMetrics().elidedText(title, Qt.ElideRight, 110))
        titlebox.addWidget(caption)
        line = row(titlebox, 4)
        line.addWidget(mark("pin", size=14))
        line.addWidget(label("当前位置" if m == IDLE else "全部地图" if m == SPECIAL else "两张地图" if m in (BOSS, CHESTS, EGGS, SCAN) else WORLDS.get(w, "未知区域")))
        line.addStretch()
        layout.addLayout(titlebox, 4)
        if m in TITLES:
            detail = label(
                "、".join(boss_sweep.TYPES[k] for k in key) if m == BOSS else
                "、".join(eggs.TYPES[k][0] for k in key) if m == EGGS else
                idle_text(key) if m == IDLE else
                FREQUENCY[key] if m == SCAN else
                card_summary(key) if m == SPECIAL else "自动选路 · 只领取今日宝箱"
            )
            detail.setWordWrap(True)
            layout.addWidget(detail, 5)
        else:
            layout.addWidget(label("自动规划"), 5)
        button(layout, "编辑", lambda: self.edit(i), None, "taskCompact")
        up = button(layout, "", lambda: self.reorder(i, i - 1), "up", "taskIcon", "上移")
        down = button(layout, "", lambda: self.reorder(i, i + 1), "down", "taskIcon", "下移")
        up.setEnabled(i > 0)
        down.setEnabled(i < len(self.items) - 1)
        button(layout, "", lambda: self.remove(i), "trash", "taskDelete", "移除")
        self.steps.setItemWidget(entry, widget)

    def show_add(self):
        self.open_picker(None)

    def edit(self, index=None):
        if index is None:
            index = self.steps.currentRow()
        if 0 <= index < len(self.items):
            self.open_picker(index)

    def refresh_types(self):
        self.taken = {step_key(item) for i, item in enumerate(self.items) if i != self.editing}
        self.taken.discard(IDLE)
        for kind in TITLES:
            option = self.step_type.model().item(self.step_type.findData(kind))
            option.setEnabled(kind not in self.taken)
            option.setToolTip("本任务已添加，可在列表中编辑" if kind in self.taken else "")

    def open_picker(self, index):
        self.edit_task()
        self.editing = index
        self.refresh_types()
        self.contents.show()
        self.caption()
        editing = index is not None
        if editing:
            world, mode, pet, key = self.items[index]
        else:
            world, mode, pet, key = self.host.world, book.FAMILY, family_of(self.host.pet), None
        self.more.setVisible(not editing)
        self.heading.setText(f"编辑第 {index + 1} 项" if editing else "添加任务")
        self.apply_button.setText("完成编辑" if editing else "添加任务")
        with QSignalBlocker(self.frequency):
            self.frequency.setCurrentIndex(self.frequency.findData(key if mode == SCAN else "follow"))
        for k, box in self.boss_checks.items():
            box.setChecked(mode != BOSS or k in key)
        for k, box in self.egg_checks.items():
            box.setChecked(mode != EGGS or k in key)
        seconds = key if mode == IDLE else 300
        with QSignalBlocker(self.idle_mode):
            self.idle_mode.setCurrentIndex(int(seconds == 0))
        for field, value in zip(self.idle_fields, (seconds // 3600, seconds // 60 % 60, seconds % 60)):
            with QSignalBlocker(field):
                field.setValue(value)
        self.card_config = key if mode == SPECIAL else catch_rules.task_cards()
        with QSignalBlocker(self.step_type):
            self.step_type.setCurrentIndex(max(0, self.step_type.findData(mode)))
        self.pages.setCurrentWidget(self.add_panel)
        self.left.setEnabled(False)
        with QSignalBlocker(self.world), QSignalBlocker(self.search):
            self.world.setCurrentIndex(max(0, self.world.findData(world)))
            self.search.clear()
        self.change_step(preferred=pet)
        if mode not in TITLES:
            self.search.setFocus()

    def cancel_edit(self):
        self.editing = None
        self.pages.setCurrentWidget(self.main)
        self.left.setEnabled(not self.active)

    def targets(self, *, preferred=None):
        world, mode = self.world.currentData(), book.FAMILY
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
            if (world, p) in self.taken:
                continue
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
        self.no_match.setText("没有可添加的种族，已添加的种族可在任务列表中编辑。"
                              if not query else "没有匹配的可选种族，已添加的种族不会重复显示。")
        self.matches.setText(f"{len(results)} 个种族")
        self.pet.setVisible(bool(results))
        self.no_match.setVisible(not results)
        self.routes()

    def routes(self):
        if self.pages.currentWidget() is not self.add_panel and not self.pet.count():
            return
        target = (self.world.currentData(), book.FAMILY, self.pet.currentData())
        if not target[-1]:
            self.preview.clear()
            self.chosen.setText("未选择奇波")
            self.chain.clear()
            self.describe()
            return
        _, m, p = target
        self.preview.setPixmap(avatar(p, m))
        self.chosen.setText(book.title(p, m))
        self.chain.setText(chain_names(p))
        self.describe()

    def idle_seconds(self):
        if self.idle_mode.currentData():
            return 0
        return sum(field.value() * factor for field, factor in zip(self.idle_fields, (3600, 60, 1)))

    def describe(self):
        kind = self.step_type.currentData()
        key = kind if kind in TITLES else (self.world.currentData(), self.pet.currentData())
        if key in getattr(self, "taken", set()):
            self.notice.setText("本任务已添加该项，请在列表中编辑。")
            self.notice.setStyleSheet("color:#b04c38")
            self.apply_button.setEnabled(False)
            self.more.setEnabled(False)
            return
        if kind == IDLE:
            permanent = self.idle_mode.currentData()
            for field in self.idle_fields:
                field.setVisible(not permanent)
            seconds = self.idle_seconds()
            valid = permanent or 0 < seconds <= 2147483647
            self.notice.setText("永久挂机直至手动停止，后续任务不会执行。" if permanent else
                                f"挂机 {idle_text(seconds)} 后继续下一项" if valid else "请填写有效的挂机时长，最少 1 秒")
            self.notice.setStyleSheet("color:#58728e" if valid else "color:#b04c38")
            self.apply_button.setEnabled(valid)
            self.more.setEnabled(valid)
            return
        if kind in TITLES:
            if kind == SCAN:
                note = ("跳过今天已扫过的传送点和 BOSS 点，包含跟随任务类型的扫图记录。午夜重置。"
                        if self.frequency.currentData() == "daily" else "每轮执行一次扫图")
            elif kind in (BOSS, EGGS):
                checks = self.egg_checks if kind == EGGS else self.boss_checks
                valid = any(box.isChecked() for box in checks.values())
                if kind == EGGS:
                    self.notice.setText("仅拾取所选类型，已拾取的点位自动跳过" if valid else "请至少选择一种奇波蛋")
                else:
                    self.notice.setText("按游戏剩余次数循环扫荡" if valid else "请至少选择一种 BOSS")
                self.notice.setStyleSheet("color:#58728e" if valid else "color:#b04c38")
                self.apply_button.setEnabled(valid)
                self.more.setEnabled(valid)
                return
            elif kind == CHESTS:
                note = "两图宝箱今日已领完时自动跳过"
            else:
                if not catch_rules.valid_task_cards(self.card_config):
                    self.notice.setText("请重新选择全局用卡")
                    self.apply_button.setEnabled(False)
                    self.more.setEnabled(False)
                    return
                note = card_summary(self.card_config)
            self.notice.setText(note)
            self.notice.setStyleSheet("color:#58728e")
            self.apply_button.setEnabled(True)
            self.more.setEnabled(True)
            return
        item = [self.world.currentData(), book.FAMILY, self.pet.currentData(), None]
        valid = False
        if item[2] is None:
            note = ""
        else:
            try:
                plan = resolve_task(self.host, item, items=self.items)
                note = (f"共 {len(plan['sweep'])} 处 · {WORLDS[item[0]]}" if plan["sweep"]
                        else "该点位已由 BOSS 扫荡负责")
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
        kind = self.step_type.currentData()
        if kind == IDLE:
            item = [0, IDLE, 0, self.idle_seconds()]
        elif kind == SCAN:
            item = [0, SCAN, 0, self.frequency.currentData()]
        elif kind == BOSS:
            item = [0, BOSS, 0, [k for k, box in self.boss_checks.items() if box.isChecked()]]
        elif kind == EGGS:
            item = [0, EGGS, 0, [k for k, box in self.egg_checks.items() if box.isChecked()]]
            if not item[3]:
                return
        elif kind == CHESTS:
            item = [0, kind, 0, None]
        elif kind == SPECIAL:
            item = [0, kind, 0, self.card_config]
        else:
            item = [self.world.currentData(), book.FAMILY, self.pet.currentData(), None]
        if kind != IDLE and any(step_key(old) == step_key(item) for i, old in enumerate(self.items) if i != self.editing):
            self.notice.setText("本任务已添加该项，请在列表中编辑。")
            return
        if self.editing is None:
            i = len(self.items)
            self.items.append(item)
        else:
            i = self.editing
            self.items[i] = item
        self.render(i)
        self.dirty()
        if again:
            self.refresh_types()
            with QSignalBlocker(self.search):
                self.search.clear()
            with QSignalBlocker(self.step_type):
                self.step_type.setCurrentIndex(0)
            self.change_step()
            self.search.setFocus()
            self.notice.setText(f"已加入{step_name(item)} · 共 {len(self.items)} 项")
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

    def export_task(self):
        if self.index < 0:
            return
        path, _ = QFileDialog.getSaveFileName(
            dialog_parent(self), "导出定时任务", sharing.filename(self.name.text()), "定时任务 (*.json)"
        )
        if not path:
            return
        try:
            destination = Path(path).resolve()
            if destination == self.file.resolve() or (DATA / "routes").resolve() in destination.parents:
                raise ValueError("请选择其他文件，避免覆盖本机任务或路径")
            sharing.write_json(destination, task_document(self.host, self.draft()))
            self.list_status.setText("已导出任务 · " + destination.name)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self.list_status.setText(f"导出失败 · {exc}")

    def import_task(self):
        path, _ = QFileDialog.getOpenFileName(dialog_parent(self), "导入定时任务", "", "定时任务 (*.json)")
        if not path:
            return
        try:
            doc = json.loads(Path(path).read_text("utf-8-sig"))
            task, _ = unpack_task(self.host, doc, [t["name"] for t in self.data])
            if not self.commit([*self.data, task], len(self.data)):
                raise OSError(self.status.text())
            self.list_status.setText(f"已导入「{task['name']}」 · 路线将自动规划")
        except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError) as exc:
            self.list_status.setText(f"导入失败 · {exc}")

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
        if self.index < 0:
            return
        if QMessageBox.question(dialog_parent(self), "删除任务", f"确认删除「{self.name.text()}」？",
                                QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel) != QMessageBox.Yes:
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
        if self.index >= 0 and normalize_steps(self.original["items"]) != self.original["items"]:
            try:
                backup = self.file.with_suffix(f".{strftime('%Y%m%d-%H%M%S')}.bak")
                with backup.open("xb") as out:
                    out.write(self.file.read_bytes())
            except OSError as exc:
                self.status.setText(f"旧任务备份失败 · {exc}")
                return False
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
            if self.capture_ids:
                catch_rules.for_task(catch_rules.load(), self.capture_ids)
            reset_log()
        except (OSError, ValueError) as exc:
            self.status.setText(f"任务未启动 · {exc}")
            return
        self.active = True
        self.sidebar.setCurrentWidget(self.panel)
        self.back.setEnabled(False)
        self.left.setEnabled(False)
        self.save_button.setEnabled(False)
        self.form.setEnabled(False)
        title = f"定时任务 · {self.name.text().strip()} · {self.kind.currentText()}"
        if self.kind.currentIndex() and self.rounds.value():
            title += f" {self.rounds.value()} 轮"
        self.run_started.emit(title)
        self.record_event(title)
        self.show_running(True)
        self.pos = 0
        self.round = 1
        self.skipped = 0
        self.deferred = 0
        self.dispatched = False
        self.task_started = time()
        self._special_followup = None
        self._special_seen = {}
        self.due = 0
        self.phase = "sweep"
        self.stopping = False
        win32api.GetAsyncKeyState(win32con.VK_F5 if background.enabled else win32con.VK_ESCAPE)
        self.tick()

    def focus_idle_game(self):
        # Idle tasks have no input worker to restore the game on entry.
        if background.enabled:
            return
        pid = getattr(self.host, "game_pid", None)
        if not pid:
            return
        try:
            hwnd = game_window(pid)
            if hwnd and win32process.GetWindowThreadProcessId(hwnd)[1] == pid:
                if win32gui.IsIconic(hwnd):
                    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                if win32gui.GetForegroundWindow() != hwnd:
                    win32gui.SetForegroundWindow(hwnd)
                if win32gui.GetForegroundWindow() == hwnd:
                    return
        except (pywintypes.error, OSError, RuntimeError):
            pass
        self.run_message.emit("提醒", "挂机已启动，未能切到游戏前台，请手动切换到游戏窗口")

    def show_running(self, on):
        self.run_button.setText(f"停止任务 · {background.shortcut()}" if on else "启动任务")
        self.run_button.setIcon(icon("stop" if on else "play", "#ffffff", 16))
        self.run_button.setToolTip("停止任务" if on else "保存并启动当前任务")
        self.run_button.setObjectName("taskStop" if on else "taskMain")
        self.run_button.style().unpolish(self.run_button)
        self.run_button.style().polish(self.run_button)

    def stop(self):
        if not self.active or self.stopping:
            return
        self.stopping = True
        if self.phase in ("idling", "waiting") and self.worker is None and all(item[1] == IDLE for item in self.items) and self.items:
            self.finish("已停止挂机")
            return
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
        self.back.setEnabled(True)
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

    def pause_roster(self):
        # The pause worker has its own process. It cannot see the sweep's
        # in-memory list of selected slots when a delayed attack lands.
        rows = list(scheduled_stops(self.host, self.execution_items))
        return {**self.capture_args(), **({"combat_targets": rows} if rows else {})}

    def idle_worker(self, phase):
        self.phase = phase
        self.status.setText("正在确认游戏暂停…" if phase == "idle_pause" else "挂机 · 正在处理家园…")
        self.launching = True
        try:
            self.worker = start(None, scheduled=True, task_started=self.task_started,
                                idle_pause=phase=="idle_pause", idle_home=phase=="idle_home",
                                **self.pause_roster())
            self.worker_started.emit()
            if self.stopping:
                CANCEL.touch()
        except (RuntimeError, OSError, ValueError, pywintypes.error) as exc:
            self.finish(f"挂机操作未启动 · {exc}")
        finally:
            self.launching = False

    def check_idle_home(self):
        self.home_return_phase = self.phase
        if getattr(self.host, "home_active", False) and self.host.home_page.cfg["master"]:
            self.idle_home_seconds = self.host.home_page.cfg.get("idle_seconds", 60)
            self.host.home_page.stop_reader()
            self.idle_worker("idle_home")
        self.next_home_check = monotonic() + self.idle_home_seconds

    def begin_idle(self):
        seconds = self.execution_items[self.pos][3]
        self.phase = "idling"
        self.due = monotonic() + seconds if seconds else None
        message = f"第 {self.round} 轮 · {self.pos + 1}/{len(self.items)} · 已暂停游戏 · {idle_text(seconds)}"
        self.status.setText(message)
        self.record_event(message)
        self.run_message.emit("任务", message)
        self.check_idle_home()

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
                self.worker = start(None, pause_only=True, scheduled=True, task_started=self.task_started,
                                    **self.pause_roster())
            else:
                self.worker = start(None, resume_only=True, task_started=self.task_started)
            self.worker_started.emit()
            if self.stopping:
                CANCEL.touch()
        except (RuntimeError, OSError, ValueError, pywintypes.error) as exc:
            self.finish(f"无法{'暂停' if pause else '恢复'}游戏，任务已停止 · {exc}")
        finally:
            self.launching = False

    def done_today(self, item):
        if item[1] == CHESTS:
            from chests import Daily

            return Daily(self.file.parent / "routes" / "chests").finished()
        if item[1] == SCAN and item[3] == "daily":
            path = self.file.with_name("map-scan-daily.json")
            return scan_nodes() <= scanned_nodes(path, date.today().isoformat())
        return False

    @property
    def execution_items(self):
        return self.items

    def special_scope(self):
        items = self.execution_items
        start = max((i + 1 for i in range(self.pos) if items[i][1] == IDLE), default=0)
        end = next((i for i in range(self.pos, len(items)) if items[i][1] == IDLE), len(items))
        return next((i for i in range(start, end) if items[i][1] == SPECIAL), None)

    def special_markers(self):
        views = getattr(getattr(self.host, "kibo", None), "display", {})
        radar = SpecialRoutes(self.file.parent / "special-routes.json", [self.task_started, self.round])
        result = {}
        for world in WORLDS:
            hints = radar.hints.get(world, {})
            view = views.get(world)
            if view:
                hints = special_hints(view.markers | hints, view)
            result[str(world)] = hints
        return result

    def special_plan(self, config, markers):
        return {
            "cards": config, "markers": markers,
            "routes": {str(w): capture_routes(self.host, w, self.execution_items, mixed=self.mixed.isChecked())
                       for w in WORLDS},
        }

    def check_new_specials(self, empty):
        """If the capture row already ran, finish newly discovered routes before advancing."""
        index = self.special_scope()
        if index is None or index > self.pos:
            return False
        markers = self.special_markers()
        previous = self._special_seen
        self._special_seen = markers
        if index == self.pos:
            return False
        pending = {}
        for world, rows in markers.items():
            seen = previous.get(world, {})
            new = {obj: data for obj, data in rows.items()
                   if obj not in seen or (data and data != seen[obj])}
            if new:
                pending[world] = new
        if not pending:
            return False
        config = self.execution_items[index][3]
        plan = self.special_plan(config, pending)
        plan["only_new"] = True
        count = sum(map(len, pending.values()))
        message = f"特殊奇波捕捉 · 追加复核本轮新发现的 {count} 处点位"
        self.record_event(message)
        self.run_message.emit("进度", message)
        self.launching = True
        try:
            self.worker = start(None, scheduled=True, task_started=self.task_started, special_task=plan)
            self._special_followup = empty
            self.worker_started.emit()
            if self.stopping:
                CANCEL.touch()
        finally:
            self.launching = False
        return True

    def round_paths(self):
        """Reuse generated paths until a discovery changes the itinerary."""
        from route_overview import schedule
        revision = self.task_started, self.round
        if self.special_scope() is not None:
            revision += (self.special_markers(),)
        if getattr(self, "_planned_round", None) != revision:
            mixed = self.mixed.isChecked()
            radius = self.radius.value() if mixed else None
            plans = {}
            for world, nodes in self.host.pools.items():
                groups, _ = schedule(self.host, self.execution_items, world, mixed=mixed)
                links = task_paths.layout(groups, radius, single=mixed, nodes=nodes)
                plans[str(world)] = {
                    str(link.stop.point.line): [[p.x, p.y, p.z] for p in link.points]
                    for link in links if link.generated and len(link.points) >= 2
                }
            self._round_paths = plans
            self._planned_round = revision
        return self._round_paths

    def mixed_plan(self, current=()):
        """Special sightings stay eligible throughout the block between idle steps."""
        items = self.execution_items
        end = next((i for i in range(self.pos + 1, len(items)) if items[i][1] == IDLE), len(items))
        plan = {
            "radius": self.radius.value(),
            "edits": {},
            "pins": {},
            "round": [self.task_started, self.round],
            "avoid": self.host.boss_settings.avoid,
            "stops": [],
        }
        special = self.special_scope()
        if special is not None and special != self.pos:
            plan["special"] = self.special_plan(items[special][3], self.special_markers())
            if special < self.pos:
                plan["special"]["seen"] = self._special_seen
        if items[self.pos][1] in (CHESTS, EGGS) and self.pos + 1 < end:
            from route_overview import schedule

            # Keep the exact, ordered departures from the map. Only identities
            # cross the process boundary. The worker must find each live object.
            plan["pickup_runs"] = {}
            kind = "野生宝箱" if items[self.pos][1] == CHESTS else "奇波蛋扫荡"
            for w, nodes in self.host.pools.items():
                groups, _ = schedule(self.host, items[self.pos:end], w, mixed=True)
                links = task_paths.layout(groups, plan["radius"], single=True, nodes=nodes)
                plan["pickup_runs"][str(w)] = [
                    [run[0].node.id, [task_paths.tag(link.stop) for link in run]]
                    for run in departure_runs(links) if run[0].node and any(l.stop.kind == kind for l in run)
                ]
        if current:
            from route_overview import schedule

            plan["approaches"] = {}
            w = items[self.pos][0]
            start = max((i + 1 for i in range(self.pos) if items[i][1] == IDLE), default=0)
            groups, _ = schedule(self.host, items[start:end], w, mixed=True)
            links = task_paths.layout(groups, plan["radius"], single=True, nodes=self.host.pools[w])
            current = set(current)

            def owned(link):
                return link.stop.kind == "奇波扫荡" and link.stop.ident in current

            # Select entire departures. Filtering individual links would lose
            # stops between the pad and the first station owned by this row.
            selected = [link for run in departure_runs(links) if any(map(owned, run)) for link in run]
            plan["visit_order"] = [link.stop.ident for link in selected if owned(link)]
            plan["chains"] = task_paths.worker_chains(selected, current, {})
        for item in items[self.pos + 1:end]:
            world, mode, pet, config = item
            if self.done_today(item):
                continue
            if mode == BOSS:
                plan["boss_types"] = list(boss_sweep.validate(config))
            elif mode == SPECIAL:
                continue
            elif mode == EGGS:
                plan["egg_types"] = list(eggs.validate(config))
            elif mode == CHESTS:
                plan["chests"] = True
            elif mode == SCAN:
                plan["scan"] = config
            elif not all_ignored(self.host, item):
                args = resolve_task(self.host, item, mixed=True, items=items)
                form = None if args["family"] else pet
                ignored = self.host.book[world, mode][pet].ignored
                for line in args["sweep"]:
                    area = target(line, self.host.catalog)
                    if not sweep.member_ids(area, form) <= ignored:
                        plan["stops"].append([line, form, args["avoid_boss"], args["include_boss"]])
        return plan

    def next_item(self, *, empty=False, daily=False, deferred=False):
        if empty:
            item = self.execution_items[self.pos]
            reason = "今日已完成" if daily else "已无可执行点位"
            message = f"第 {self.round} 轮 · {step_name(item)} {reason}"
            self.record_event(message)
            self.run_message.emit("跳过", message)
        self.skipped += int(empty or deferred)
        if deferred:
            self.deferred += 1
        self.pos += 1
        if self.pos < len(self.items):
            return
        limit = self.rounds.value()
        if not self.kind.currentIndex() or (limit and self.round >= limit):
            status = "剩余子路径均已扫荡完成" if empty else "任务完成"
            if self.kind.currentIndex():
                status = f"已完成 {self.round} 轮 · 最后一轮"
            self.completion_text = (
                f"{status} · 已执行 {self.pos - self.skipped} 项任务 · 已跳过 {self.skipped} 项"
            )
            if getattr(self, "deferred", 0):
                self.completion_text = f"本次运行结束 · 累计 {self.deferred} 项未完成，已保留待处理状态"
            if self.dispatched and not deferred:
                self.menu_worker("finishing")
            else:
                self.finish(self.completion_text)
            return
        self.pos = self.skipped = 0
        self.round += 1
        if deferred or all(item[1] == IDLE for item in self.items):
            self.begin_interval()
        else:
            self.menu_worker("pausing")

    def begin_interval(self):
        self.phase = "waiting"
        now = monotonic()
        if getattr(self.host, "home_active", False):
            self.idle_home_seconds = self.host.home_page.cfg.get("idle_seconds", 60)
        self.next_home_check = now + self.idle_home_seconds
        self.due = now + self.interval.value()
        message = f"等待 {self.interval.value()} 秒后开始第 {self.round} 轮"
        self.record_event(message)
        self.run_message.emit("任务", message)
        self.status.setText(message)

    def advance(self):
        if not self.active:
            return
        # The worker owns Esc during a sweep, including its own map navigation.
        if self.worker is None and background.stop_pressed():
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
            background.reset_shortcut()
            if not self.stopping and self.phase == "sweep" and code == DEFERRED_SWEEP:
                self._special_followup = None
                message = f"第 {self.round} 轮第 {self.pos + 1} 项未完成 · {last_message()}"
                self.record_event(message)
                self.run_message.emit("跳过", message)
                previous = self.round
                self.next_item(deferred=True)
                if self.active and self.round == previous and self.pos < len(self.items):
                    if self.items[self.pos][1] == IDLE:
                        self.begin_idle()
                    else:
                        self.menu_worker("resuming")
                return
            empty = self.phase == "sweep" and code == EMPTY_SWEEP
            if self.stopping or (code and not empty):
                reason = last_message().split("  ·  ", 1)[-1] or "扫荡未完成"
                self.finish(("已停止任务 · " if self.stopping else "任务中止 · ") + reason)
                return
            if self.phase == "idle_pause":
                self.begin_idle()
                return
            if self.phase == "idle_home":
                self.phase = self.home_return_phase
                self.next_home_check = monotonic() + self.idle_home_seconds
                return
            if self.phase == "finishing":
                self.finish(self.completion_text + " · 游戏已暂停")
                return
            if self.phase == "pausing":
                self.begin_interval()
                return
            elif self.phase == "resuming":
                # The parent read its frame before noticing that the worker
                # finished. Check the next UI poll, never the paused snapshot.
                self.phase = "refresh"
                self.refresh_retries = 0
                self.due = monotonic() + 8
                return
            else:
                if self._special_followup is not None:
                    empty, self._special_followup = self._special_followup, None
                else:
                    try:
                        if self.check_new_specials(empty):
                            return
                    except (OSError, ValueError, TypeError, KeyError, RuntimeError, pywintypes.error) as exc:
                        self.finish(f"特殊奇波追加复核未启动 · {exc}")
                        return
                self.next_item(empty=empty)
                if not self.active or self.worker is not None:
                    return
        if self.phase == "idling":
            now = monotonic()
            if self.due is None or now < self.due:
                if now >= self.next_home_check:
                    self.home_interval.emit("挂机")
                    self.check_idle_home()
                    if self.worker is not None or not self.active:
                        return
                remaining = "永久挂机" if self.due is None else "挂机剩余 " + idle_text(ceil(self.due - now))
                self.status.setText(f"{remaining} · {background.shortcut()} 停止")
                return
            self.phase = "sweep"
            self.next_item()
            if not self.active or self.worker is not None or self.phase == "waiting":
                return
        if self.phase == "waiting":
            now = monotonic()
            left = self.due - now
            if left <= 0 or now >= self.next_home_check:
                self.home_interval.emit("轮次到期" if left <= 0 else "轮次等待")
            if left > 0 and now >= self.next_home_check:
                self.check_idle_home()
                if self.worker is not None or not self.active:
                    return
            if left <= 0:
                try:
                    if all(self.done_today(item) for item in self.items):
                        self.due = monotonic() + self.interval.value()
                        self.status.setText("今日任务均已完成，保持暂停，等待下一轮检查")
                        return
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    self.finish(f"无法读取每日任务记录 · {exc}")
                    return
                if all(item[1] == IDLE for item in self.items):
                    self.phase = "sweep"
                else:
                    self.menu_worker("resuming")
            else:
                self.status.setText(f"轮次等待 · 距第 {self.round} 轮还有 {ceil(left)} 秒 · {background.shortcut()} 停止")
            return
        if self.phase in ("sweep", "refresh") and getattr(self.host.frame, "network_wait", False) is True:
            self.menu_worker("resuming")
            return
        if self.phase == "refresh":
            f = self.host.frame
            if not (f and f.mode == "play" and f.top_page != "pageMainMenu" and f.groups_ready):
                if monotonic() >= self.due:
                    if getattr(self, "refresh_retries", 0) < 2:
                        self.refresh_retries = getattr(self, "refresh_retries", 0) + 1
                        self.due = monotonic() + 8
                        self.record_event(f"恢复游戏后刷新数据尚未就绪 · 继续等待 {self.refresh_retries}/2")
                    else:
                        self.record_event("恢复游戏后连续 3 次未收到完整刷新数据")
                        self.stop()
                return
            self.phase = "sweep"
        # A single tick can discard consecutive empty tasks. End at the
        # current round boundary even if every task was empty.
        try:
            items = self.execution_items
            while True:
                item = items[self.pos]
                self.steps.setCurrentRow(self.pos)
                if self.done_today(item):
                    self.next_item(empty=True, daily=True)
                    if not self.active or self.worker is not None:
                        return
                    continue
                if item[1] in TITLES:
                    break
                if all_ignored(self.host, item):
                    self.next_item(empty=True)
                    if not self.active or self.worker is not None:
                        return
                    continue
                args = resolve_task(self.host, item, mixed=self.mixed.isChecked(), items=items)
                if not args["sweep"]:
                    self.next_item(empty=True)
                    if not self.active or self.worker is not None or self.phase != "sweep":
                        return
                    continue
                args["combat_targets"] = []
                args["shared"] = shared_targets(
                    self.host, items, self.pos, args, combat=args["combat_targets"]
                )
                if not task_empty(self.host, args):
                    break
                self.next_item(empty=True)
                if not self.active or self.worker is not None:
                    return
            if item[1] == IDLE:
                self.focus_idle_game()
                frame = getattr(self.host, "frame", None)
                if frame and frame.in_battle is False and frame.top_page == "pageMainMenu":
                    self.begin_idle()
                else:
                    self.idle_worker("idle_pause")
                return
            if self.host.frame and self.host.frame.top_page == "pageMainMenu":
                self.menu_worker("resuming")
                return
            world, mode, _, config = item
            if mode in TITLES:
                world = self.host.frame.world if self.host.frame else self.host.world
            if mode in (SPECIAL, SCAN):
                reason = self.host.ready_reason(world, test_path=True)
            else:
                reason = self.host.ready_reason(world)
            if reason:
                raise ValueError(reason)
            if world != self.host.world:
                self.host.choose_world(world)
            if mode == SPECIAL:
                args = {"special_task": self.special_plan(config, self.special_markers())}
            elif mode == SCAN:
                args = {"scan_maps": True, "daily_scan": config == "daily"}
            elif mode == BOSS:
                args = {"boss_types": config}
            elif mode == EGGS:
                args = {"egg_route": ("scheduled", eggs.validate(config)), "avoid_boss": True}
            elif mode == CHESTS:
                args = {"chest_route": "scheduled", "avoid_boss": self.host.boss_settings.avoid}
            if hasattr(self.host, "kibo") and hasattr(self.host, "catalog"):
                args["itinerary"] = self.round_paths()
                if self.special_scope() is not None:
                    args["itinerary"] = dict(args["itinerary"], special_round=[self.task_started, self.round])
            if self.mixed.isChecked():
                args["mixed"] = self.mixed_plan(args.get("sweep", ()))
                if mode in TITLES and args["mixed"]["stops"]:
                    args["combat_targets"] = list(scheduled_stops(self.host, items))
            first = None if mode in TITLES else args["sweep"][0]
            if (first is not None and self.pos + 1 < len(self.items)
                    and items[self.pos + 1][1] not in TITLES):
                args["next_sweep"] = True
            self.launching = True
            try:
                message = f"第 {self.round} 轮 · {self.pos + 1}/{len(self.items)} · {step_name(item)}"
                self.record_event(message)
                self.run_message.emit("进度", message)
                if mode != SPECIAL or self.mixed.isChecked():
                    args.update(self.capture_args())
                self.worker = start(first, scheduled=True, task_started=self.task_started, **args)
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
            self.status.setText(message)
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
