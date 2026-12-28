"""Saved sweep queues. Waiting never creates an input worker."""

import json
from copy import deepcopy
from pathlib import Path
from uuid import uuid4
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
    QFileDialog,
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

import background
import catch_rules
import route_book as book
import sharing
import sweep
import task_paths
from boss_settings import Policy
from dialog_style import dialog_parent
from game_connection import game_window
from launch import CANCEL, LOG, finished, last_message, reset_log, start
from model import DATA, WORLDS, located, nearest, same_site, target
from path_library import Library
from region_bosses import boss_for
from catalogue_ui import rare_icon
from task_cards import TaskCards
from task_widgets import Queue, SavedTask, TargetGrid, avatar
from theme import STYLE, ComboBox, icon
from tracker import EMPTY_SWEEP, SweepGroups, scan_nodes, scanned_nodes


CHESTS = "chests"
SPECIAL = "special"
SCAN = "scan_maps"
IDLE = "idle"
FREQUENCY = {"follow": "跟随任务类型", "daily": "每日一次"}
TITLES = {CHESTS: "野生宝箱扫荡", SPECIAL: "特殊奇波捕捉", SCAN: "一键扫图", IDLE: "挂机"}
STEP_ICONS = {CHESTS: "chest", SPECIAL: "star", SCAN: "map", IDLE: "clock"}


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
    if mode == CHESTS:
        return item == [0, CHESTS, 0, None]
    if mode == SPECIAL:
        return (world == 0 or world in WORLDS) and pet == 0 and catch_rules.valid_task_cards(arg)
    return all(type(v) is int for v in item[:3]) and isinstance(arg, (str, type(None)))


def family_of(pet):
    return book.FORMS[pet]["chain"][-1] if pet in book.FORMS else pet


def validate_precision(task):
    if "precision" in task:
        options = task["precision"]
        if not isinstance(options, list) or len(options) != len(task["items"]) or any(type(v) is not bool for v in options):
            raise ValueError("精密导航设置无效")


def step_key(item):
    world, mode, pet, _ = item
    return mode if mode in TITLES else (world, family_of(pet))


def normalize_steps(items):
    """Migrate the picker without changing the original recording libraries."""
    seen, result = set(), []
    for item in items:
        key = step_key(item)
        if key != IDLE and key in seen:
            continue
        seen.add(key)
        if item[1] == SPECIAL:
            item = [0, SPECIAL, 0, item[3]]
        elif item[1] == book.NAME:
            # Form-specific recordings belong to a separate route library.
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


def library(world, mode, pet):
    file = sweep.drawing(world, pet, mode)
    legacy = file.with_name(f"sweep-{world}-{pet}-0.json") if mode == book.NAME else None
    return Library(file, legacy)


def task_document(host, task):
    """Bundle named routes and the directed edits, never absolute paths or local settings."""
    from system_path import Shape

    records = {}
    for i, item in enumerate(task["items"]):
        world, mode, pet, key = item
        if mode in TITLES:
            continue
        if key is not None:
            records[str(i)] = library(world, mode, pet).records[key]
            continue
        entry = host.book[world, mode][pet]
        if not entry.legs:
            continue
        legs = entry.legs
        spots = [leg.spot for leg in legs]
        ids = [leg.node for leg in legs]
        origins = {s.line: host.pools[world][n] for s, n in zip(spots, ids) if n}
        shape = Shape(world, pet, mode, spots, origins)
        lines = [s.line for s in spots]
        records[str(i)] = {"name": task["name"] + " · 默认路径", "data": {
            "schema": 3, "lines": lines, "transfers": ids, "automatic": True,
            "stations": sweep.coordinates(lines, spots), "edits": shape.edits(current_only=True),
        }}
    return {"format": "kibo.schedule", "version": 1, "task": deepcopy(task), "routes": records}


def unpack_task(host, doc, names):
    """Validate the entire document before staging new records under independent IDs."""
    if doc["format"] != "kibo.schedule" or doc["version"] != 1:
        raise ValueError("请选择助手导出的定时任务文件")
    task = deepcopy(doc["task"])
    if (type(task["repeat"]) is not bool or type(task["interval"]) is not int
            or not 0 <= task["interval"] <= 604800
            or type(task.get("rounds", 0)) is not int or not 0 <= task.get("rounds", 0) <= 999999
            or type(task.get("mixed", False)) is not bool
            or type(task.get("single", False)) is not bool
            or type(task.get("radius", 30)) is not int or not 1 <= task.get("radius", 30) <= 100
            or not isinstance(task["items"], list) or not task["items"]
            or not all(valid_step(item) for item in task["items"])
            or normalize_steps(task["items"]) != task["items"]):
        raise ValueError("任务设置或列表无效")
    validate_precision(task)
    task_paths.validate_edits(task.get("path_edits", {}))
    task_paths.validate_pins(task.get("pins", {}))
    task["name"] = sharing.unique_name(task["name"], names, 50)
    additions = []
    for i, item in enumerate(task["items"]):
        world, mode, pet, key = item
        if mode in TITLES:
            continue
        entry = host.book[world, mode][pet]
        record = doc["routes"].get(str(i))
        if record is None and key is None:
            continue
        data = record["data"]
        path, _, transfers = sweep.decode_user(data, entry.spots, set())
        if not path or any(n is not None and (type(n) is not int or n not in host.pools[world]) for n in transfers):
            raise ValueError("任务路径包含失效传送点")
        lib = library(world, mode, pet)
        existing = next((k for k, r in lib.records.items() if r["data"] == data), None)
        if existing:
            item[3] = existing
        else:
            item[3] = uuid4().hex
            name = sharing.unique_name(record["name"], (r["name"] for r in lib.records.values()), 40)
            additions.append((lib, item[3], {"name": name, "data": data}))
    return task, additions


def active_paths(host, items, edits, pins):
    """Exclude ignored stations without deleting geometry needed after recovery."""
    if not edits and not pins:
        return edits, pins
    hidden, visible = set(), set()
    for world, mode, pet, _ in items:
        if mode in TITLES:
            continue
        entry = host.book[world, mode][pet]
        form = None if mode == book.FAMILY else pet
        excluded = sweep.excluded_lines(entry.spots, form, entry.ignored)
        for spot in entry.spots:
            (hidden if spot.line in excluded else visible).add(f"{world}:k{spot.line}")
    hidden -= visible
    if not hidden:
        return edits, pins

    def affected(key):
        world, primary, ends = key.split(":")
        return any(f"{world}:{tag}" in hidden for tag in (primary, *ends.split(">")))

    lost = {key for key in edits if affected(key)}
    for key, value in edits.items():
        source = task_paths.source_of(value)
        if isinstance(source, str) and affected(source):
            lost.add(key)
    lost = task_paths.related(edits, lost)
    current = {key: value for key, value in edits.items() if key not in lost}
    kept = {base: batches for base, batches in pins.items() if base not in hidden
            and not any(base[:4] + tag in hidden for _, tags in batches for tag in tags)}
    return current, kept


def all_ignored(app, item):
    w, mode, pet, key = item
    entry = app.book[w, mode][pet]
    if not entry.ignored:
        return False
    form = None if mode == book.FAMILY else pet
    excluded = sweep.excluded_lines(entry.spots, form, entry.ignored)
    if key is not None and excluded:
        record = library(w, mode, pet).records.get(key)
        if record:
            data = record["data"]
            if isinstance(data, list) or "path" in data:
                lines = [x for x in (data if isinstance(data, list) else data["path"]) if type(x) is int]
            elif data.get("schema") == 2:
                lines = [line for section in data["sections"] for line in section["lines"]]
            else:
                lines = data.get("lines", [])
            return bool(lines) and set(lines) <= excluded
    return bool(entry.spots) and all(s.line in excluded for s in entry.spots)


def resolve_task(app, item, *, mixed=False):
    w, m, p, key = item
    entry = app.book[w, m][p]
    policy = entry.policy
    # Use the same source in preview and in the worker. Only the mixed
    # planner knows whether an actual cross-task insertion exists.
    if key is None:
        legs = entry.legs
        path = [leg.spot.line for leg in legs]
        transfers = [leg.node for leg in legs]
        tracks = {}
    else:
        excluded = sweep.excluded_lines(entry.spots, None if m == book.FAMILY else p, entry.ignored)
        lib = library(w, m, p)
        if key not in lib.records:
            raise ValueError("用户路径已删除，请在该项重新选择路径")
        path, tracks, transfers = sweep.decode_user(
            lib.records[key]["data"], entry.spots, excluded
        )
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
            selected = library(world, mode, pet).selected
            if selected:
                try:
                    add([world, mode, pet, selected])
                except (ValueError, KeyError, IndexError):
                    # A saved recording may reference an obsolete composition.
                    pass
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
            planned = resolve_task(host, item)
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
        self.path_edits = {}
        self.pins = {}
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
                    or type(t.get("radius", 30)) != int or not 1 <= t.get("radius", 30) <= 100
                    or not isinstance(t["items"], list)
                    or not all(valid_step(x) for x in t["items"])
                    for t in data
                ):
                    raise ValueError("格式错误")
                for task in data:
                    validate_precision(task)
                    task_paths.validate_edits(task.get("path_edits", {}))
                    task_paths.validate_pins(task.get("pins", {}))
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
        self.mixed = QCheckBox("混合扫荡")
        self.mixed.setToolTip("沿当前路线顺路执行后续任务，完成后返回原路线。按到路径的最近距离判断。")
        self.radius = QSpinBox()
        self.radius.setRange(1, 100)
        self.radius.setKeyboardTracking(False)
        self.radius.setValue(30)
        self.radius.setButtonSymbols(QSpinBox.NoButtons)
        self.radius.setAlignment(Qt.AlignCenter)
        self.radius.setFixedSize(58, 32)
        self.radius.setStyleSheet("QSpinBox {padding: 0 4px;} QSpinBox::up-button,QSpinBox::down-button {width:0; height:0;}")
        self.radius.setAccessibleName("混合扫荡距离（米）")
        self.radius.setToolTip("点位到途经路线的最大水平距离，另核对高度差")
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
        self.apply_button = button(actions, "添加任务", self.append, "check", "taskMain")
        self.card_config = catch_rules.task_cards()
        self.frequency.currentIndexChanged.connect(self.describe)
        self.step_type.currentIndexChanged.connect(self.change_step)
        self.search.textChanged.connect(self.targets)
        self.search.returnPressed.connect(self.append)
        self.world.currentIndexChanged.connect(self.change_step)
        self.pet.currentRowChanged.connect(self.routes)
        self.pet.itemActivated.connect(lambda item: self.append())
        self.route.currentIndexChanged.connect(self.describe)

    def change_step(self, *, preferred=None):
        kind = self.step_type.currentData()
        sweep_step = kind == "sweep"
        for widget in (self.search, self.summary, self.matches):
            widget.setVisible(sweep_step)
        self.find_target.setEnabled(sweep_step)
        self.world.setVisible(sweep_step)
        self.other.setVisible(kind in (CHESTS, SCAN, IDLE))
        self.idle_controls.setVisible(kind == IDLE)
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
        elif kind == CHESTS:
            self.other_icon.setPixmap(icon("chest", "#2462ce", 32).pixmap(32, 32))
            self.other_title.setText(TITLES[kind])
            self.other_note.setText(
                "从角色所在地图开始，依次扫荡两张地图的野生宝箱。\n沿用宝箱页的路径设置，跳过当天已领取的宝箱。"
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
        self.prune_edits()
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
            **({"precision": [self.precise(item) for item in self.items]} if self.precision else {}),
            **({"radius": self.radius.value()} if self.radius.value() != 30 else {}),
            **({"path_edits": self.path_edits} if self.path_edits else {}),
            **({"pins": self.pins} if self.pins else {}),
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
        self.path_edits = dict(t.get("path_edits", {}))
        self.pins = dict(t.get("pins", {}))
        self.name.setText(t["name"])
        self.kind.setCurrentIndex(int(t["repeat"]))
        self.interval.setValue(t["interval"])
        self.rounds.setValue(t.get("rounds", 0))
        self.mixed.setChecked(t.get("mixed", False))
        self.radius.setValue(t.get("radius", 30))
        self.precision = {step_key(item): enabled for item, enabled in zip(t["items"], t.get("precision", []))}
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
        for i, item in enumerate(self.items):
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
        line.addWidget(label("当前位置" if m == IDLE else "全部地图" if m == SPECIAL else "两张地图" if m in (CHESTS, SCAN) else WORLDS.get(w, "未知区域")))
        line.addStretch()
        layout.addLayout(titlebox, 4)
        if m in TITLES:
            detail = label(
                idle_text(key) if m == IDLE else
                FREQUENCY[key] if m == SCAN else
                card_summary(key) if m == SPECIAL else "全局路径 · 只领取今日宝箱"
            )
            detail.setWordWrap(True)
            layout.addWidget(detail, 5)
        else:
            choice = Choice()
            choice.setObjectName("rowRoute")
            choice.setAccessibleName(f"第 {i + 1} 项的扫荡路径")
            route_choices(choice, item[:3], key)
            choice.setMinimumWidth(110)
            choice.setMaximumWidth(316)
            choice.activated.connect(lambda: self.set_route(i, choice))
            layout.addWidget(choice, 5)
        precise = QCheckBox("精密导航")
        precise.setChecked(self.precise(item))
        precise.setAccessibleName(f"第 {i + 1} 项精密导航")
        precise.setToolTip("只对本项生效，不改变全局导航设置")
        precise.toggled.connect(lambda enabled: self.set_precise(item, enabled))
        layout.addWidget(precise)
        precise.setVisible(m != IDLE)
        button(layout, "编辑", lambda: self.edit(i), None, "taskCompact")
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
        self.selected_routes = {} if mode in TITLES else {(world, mode, pet): key}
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
            self.route.clear()
            self.describe()
            return
        _, m, p = target
        self.preview.setPixmap(avatar(p, m))
        self.chosen.setText(book.title(p, m))
        self.chain.setText(chain_names(p))
        self.route_error = route_choices(self.route, target, self.selected_routes.get(target))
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
        item = [self.world.currentData(), book.FAMILY, self.pet.currentData(), self.route.currentData()]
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
        kind = self.step_type.currentData()
        if kind == IDLE:
            item = [0, IDLE, 0, self.idle_seconds()]
        elif kind == SCAN:
            item = [0, SCAN, 0, self.frequency.currentData()]
        elif kind == CHESTS:
            item = [0, kind, 0, None]
        elif kind == SPECIAL:
            item = [0, kind, 0, self.card_config]
        else:
            item = [self.world.currentData(), book.FAMILY, self.pet.currentData(), self.route.currentData()]
        if kind != IDLE and any(step_key(old) == step_key(item) for i, old in enumerate(self.items) if i != self.editing):
            self.notice.setText("本任务已添加该项，请在列表中编辑。")
            return
        if self.editing is None:
            i = len(self.items)
            self.items.append(item)
        else:
            i = self.editing
            old = step_key(self.items[i])
            if old in self.precision:
                self.precision[step_key(item)] = self.precision.pop(old)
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
            if self.mixed.isChecked() or self.path_edits:
                before = self.link_keys(self.items, self.radius.value())
                after = self.link_keys(self.items[:i] + self.items[i+1:], self.radius.value())
                lost = (before.keys() - after.keys()) | self.orphans(self.items, self.items[:i] + self.items[i+1:])
                lost = task_paths.related(self.path_edits, lost)
                affected = sum(before.get(k, True) for k in lost)
                edited = len(lost & self.path_edits.keys())
                if affected or edited:
                    answer = QMessageBox.question(
                        dialog_parent(self), "移除任务项",
                        f"移除「{step_name(self.items[i])}」将影响 {affected} 段混合路径，"
                        f"其中需要删除的路径编辑共 {edited} 段。继续移除吗？",
                        QMessageBox.Yes | QMessageBox.Cancel, QMessageBox.Cancel,
                    )
                    if answer != QMessageBox.Yes:
                        return
            self.precision.pop(step_key(self.items[i]), None)
            self.items.pop(i)
            self.render(min(i, len(self.items) - 1))
            self.dirty()

    def precise(self, item):
        from userdata import STRICT_NAVIGATION
        return self.precision.get(step_key(item), STRICT_NAVIGATION.is_file())

    def set_precise(self, item, enabled):
        self.precision[step_key(item)] = bool(enabled)
        self.dirty()

    def link_keys(self, items, radius, snapshot=None, *, auto=False):
        from route_overview import schedule

        result = {}
        for world in WORLDS:
            groups, _ = schedule(self.host, items, world, mixed=True)
            pins = None if auto else self.pins
            result.update((link.key, link.mixed) for link in task_paths.layout(groups, radius, pins, snapshot, single=True, nodes=self.host.pools[world], edits=self.path_edits))
        return result

    def orphans(self, previous, items):
        """An offline chest or special target may have no current preview."""
        removed = set(map(step_key, previous)) - set(map(step_key, items))
        if not removed:
            return set()
        missing = set()
        modes = {"r": SPECIAL, "c": CHESTS, "m": SCAN}
        for key in self.path_edits:
            world, primary, endpoints = key.split(":")
            for tag in [primary, *endpoints.split(">")]:
                if tag.startswith("p"):
                    continue
                if tag.startswith("k"):
                    try:
                        owner = int(world), family_of(target(int(tag[1:]), self.host.catalog).pet)
                    except (KeyError, ValueError):
                        continue
                else:
                    owner = modes[tag[0]]
                if owner in removed:
                    missing.add(key)
                    break
        return missing

    def radius_decision(self, old, new, count):
        box = QMessageBox(dialog_parent(self))
        box.setIcon(QMessageBox.Warning)
        box.setWindowTitle("调整混合扫荡距离")
        box.setText(f"从 {old} 米改为 {new} 米将改变 {count} 段已编辑路径。")
        box.setInformativeText("保留会固定这些路段的连接顺序，其余路段按新距离规划。删除后将按新距离重新规划。")
        keep = box.addButton("保留编辑", QMessageBox.AcceptRole)
        remove = box.addButton("删除受影响的编辑", QMessageBox.DestructiveRole)
        box.addButton("取消", QMessageBox.RejectRole)
        box.setDefaultButton(keep)
        box.exec()
        return "keep" if box.clickedButton() is keep else "delete" if box.clickedButton() is remove else "cancel"

    def prune_edits(self):
        previous, old_radius = self.previous_layout
        radius = self.radius.value()
        if previous == self.items and old_radius == radius:
            return
        if self.path_edits:
            snapshot = {}
            old = self.link_keys(previous, old_radius, snapshot)
            new = self.link_keys(self.items, radius, auto=old_radius != radius)
            missing = (old.keys() - new.keys()) | self.orphans(previous, self.items)
            lost = task_paths.related(self.path_edits, missing) & self.path_edits.keys()
            if old_radius != radius and lost:
                choice = self.radius_decision(old_radius, radius, len(lost))
                if choice == "cancel":
                    with QSignalBlocker(self.radius):
                        self.radius.setValue(old_radius)
                    return
                if choice == "keep":
                    for key in task_paths.related(self.path_edits, lost, backwards=True):
                        base = task_paths.base_key(key)
                        if base in snapshot:
                            self.pins[base] = snapshot[base]
                    lost.clear()
            for key in lost:
                self.path_edits.pop(key, None)
            owners = set(map(task_paths.base_key, task_paths.related(self.path_edits, self.path_edits, backwards=True)))
            self.pins = {k: v for k, v in self.pins.items() if k in owners}
        self.previous_layout = deepcopy(self.items), radius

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
            self.list_status.setText("已导出任务和路径 · " + destination.name)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            self.list_status.setText(f"导出失败 · {exc}")

    def import_task(self):
        path, _ = QFileDialog.getOpenFileName(dialog_parent(self), "导入定时任务", "", "定时任务 (*.json)")
        if not path:
            return
        try:
            doc = json.loads(Path(path).read_text("utf-8-sig"))
            task, additions = unpack_task(self.host, doc, [t["name"] for t in self.data])
            written = []
            try:
                for lib, key, record in additions:
                    old = (lib, lib.records, lib.selected)
                    lib.commit({**lib.records, key: record}, lib.selected or key)
                    written.append(old)
                if not self.commit([*self.data, task], len(self.data)):
                    raise OSError(self.status.text())
            except Exception:
                for lib, records, selected in reversed(written):
                    lib.commit(records, selected)
                raise
            self.list_status.setText(f"已导入「{task['name']}」及其路径")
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
        detail = ""
        if self.mixed.isChecked() or self.path_edits:
            count = sum(self.link_keys(self.items, self.radius.value()).values())
            detail = f"\n该任务的混合路径将一并删除（当前 {count} 段，已编辑 {len(self.path_edits)} 段）。"
        if QMessageBox.question(dialog_parent(self), "删除任务", f"确认删除「{self.name.text()}」？{detail}",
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
            reset_log()
        except OSError as exc:
            self.status.setText(f"无法初始化运行日志 · {exc}")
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
        self.dispatched = False
        self.task_started = time()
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

    def idle_worker(self, phase):
        self.phase = phase
        self.status.setText("正在确认游戏暂停…" if phase == "idle_pause" else "挂机 · 正在处理家园…")
        self.launching = True
        try:
            self.worker = start(None, scheduled=True, task_started=self.task_started,
                                idle_pause=phase=="idle_pause", idle_home=phase=="idle_home")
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
        seconds = self.items[self.pos][3]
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

    def done_today(self, item):
        if item[1] == CHESTS:
            from chests import Daily

            return Daily(self.file.parent / "routes" / "chests").finished()
        if item[1] == SCAN and item[3] == "daily":
            path = self.file.with_name("map-scan-daily.json")
            return scan_nodes() <= scanned_nodes(path, date.today().isoformat())
        return False

    def mixed_plan(self, current=()):
        """Only later items in this round may interrupt the current task."""
        edits, pins = active_paths(self.host, self.items, self.path_edits, self.pins)
        plan = {
            "precision": {},
            "radius": self.radius.value(),
            "edits": edits,
            "pins": dict(pins),
            "round": [self.task_started, self.round],
            "avoid": self.host.boss_settings.avoid,
            "stops": [],
        }
        if edits or current:
            from route_overview import schedule

            plan["approaches"] = {}
            for w in WORLDS:
                if current and w != self.items[self.pos][0]:
                    continue
                groups, _ = schedule(self.host, self.items, w, mixed=True)
                snapshot = {}
                links = list(task_paths.layout(groups, plan["radius"], pins, snapshot, single=True, nodes=self.host.pools[w], edits=edits))
                shape = None
                for key in edits:
                    base = task_paths.base_key(key)
                    if base in snapshot:
                        plan["pins"].setdefault(base, snapshot[base])
                if links and any(task_paths.source_of(data) is not None for data in edits.values()):
                    shape = task_paths.shape_for(w, links, edits, self.host.pools[w], single=True)
                    plan["approaches"].update(task_paths.approaches(links, shape, edits))
                if current:
                    plan["visit_order"] = [
                        links[i].stop.ident for i in task_paths.visit_order(links, shape)
                        if links[i].stop.kind == "奇波扫荡" and links[i].stop.ident in current
                    ]
                    plan["planned_paths"] = {
                        l.key: [[p.x, p.y, p.z] for p in l.points] for l in links if l.planned
                    }
                    plan["chains"] = task_paths.worker_chains(links, set(current), edits, shape)
        for item in self.items[self.pos + 1:]:
            world, mode, pet, config = item
            if self.done_today(item):
                continue
            if mode == IDLE:
                break
            if mode in (SPECIAL,CHESTS,SCAN):
                kind = {SPECIAL:"特殊奇波捕捉", CHESTS:"野生宝箱", SCAN:"一键扫图"}[mode]
                plan["precision"][kind] = self.precise(item)
            if mode == SPECIAL:
                plan["special"] = {
                    "cards": config,
                    "routes": {str(w): capture_routes(self.host, w, self.items, mixed=self.mixed.isChecked()) for w in WORLDS},
                }
            elif mode == CHESTS:
                plan["chests"] = True
            elif mode == SCAN:
                plan["scan"] = config
            elif not all_ignored(self.host, item):
                args = resolve_task(self.host, item, mixed=True)
                form = None if args["family"] else pet
                ignored = self.host.book[world, mode][pet].ignored
                for line in args["sweep"]:
                    area = target(line, self.host.catalog)
                    if not sweep.member_ids(area, form) <= ignored:
                        plan["precision"][f"k{line}"] = self.precise(item)
                        plan["stops"].append([line, form, args["avoid_boss"], args["include_boss"]])
        return plan

    def next_item(self, *, empty=False, daily=False):
        if empty:
            item = self.items[self.pos]
            reason = "今日已完成" if daily else "已无可执行点位"
            message = f"第 {self.round} 轮 · {step_name(item)} {reason}"
            self.record_event(message)
            self.run_message.emit("跳过", message)
        self.skipped += int(empty)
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
            if self.dispatched:
                self.menu_worker("finishing")
            else:
                self.finish(self.completion_text)
            return
        self.pos = self.skipped = 0
        self.round += 1
        if all(item[1] == IDLE for item in self.items):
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
                self.due = monotonic() + 8
                return
            else:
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
                args = resolve_task(self.host, item, mixed=self.mixed.isChecked())
                args["combat_targets"] = []
                args["shared"] = shared_targets(
                    self.host, self.items, self.pos, args, combat=args["combat_targets"]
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
                args = {"special_task": {
                    "cards": config,
                    "markers": {str(w): view.markers for w, view in
                                getattr(getattr(self.host, "kibo", None), "display", {}).items() if view},
                    "routes": {str(w): capture_routes(self.host, w, self.items, mixed=self.mixed.isChecked()) for w in WORLDS},
                }}
            elif mode == SCAN:
                args = {"scan_maps": True, "daily_scan": config == "daily"}
            elif mode == CHESTS:
                args = {"chest_route": "scheduled", "avoid_boss": self.host.boss_settings.avoid}
            if self.mixed.isChecked():
                args["mixed"] = self.mixed_plan(args.get("sweep", ()))
                if mode in TITLES and args["mixed"]["stops"]:
                    args["combat_targets"] = list(scheduled_stops(self.host, self.items))
            if self.precision:
                args["precise"] = self.precise(item)
            first = None if mode in TITLES else args["sweep"][0]
            if (first is not None and self.pos + 1 < len(self.items)
                    and self.items[self.pos + 1][1] not in TITLES):
                args["next_sweep"] = True
            self.launching = True
            try:
                message = f"第 {self.round} 轮 · {self.pos + 1}/{len(self.items)} · {step_name(item)}"
                self.record_event(message)
                self.run_message.emit("进度", message)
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
