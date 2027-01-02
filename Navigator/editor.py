"""Editable role transitions and a mandatory, single-condition final loop."""

import json
from dataclasses import asdict, replace
from functools import lru_cache
from pathlib import Path

import pywintypes
import win32api
import win32con
import win32process
from PySide6.QtCore import (
    QEvent,
    QItemSelectionModel,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QIcon,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QListView,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

import background
import launch
import rotation as rot
import sharing
from dialog_style import dialog_parent
from model import BASE
from multi_check import CheckDrag
from theme import ComboBox, icon, sync_scroll_widgets
from tracker import TEST_PLAN

STYLE = """
QWidget#editor {background:transparent}
QFrame#battleCard {background:#ffffff; border:1px solid #cddff1; border-radius:14px}
QFrame#battleLine {background:#dce8f5; border:none}
QLabel,QCheckBox {font:13px 'Microsoft YaHei UI';color:#183453;background:transparent}
QCheckBox::indicator:unchecked {background:#fff;border:1px solid #91acce;border-radius:4px;width:14px;height:14px}
QLabel#head {font:bold 17px 'Microsoft YaHei UI';color:#183453}
QLabel#note {color:#58728e;font-size:12px}
QLabel#stepCount {background:#eaf3fe;color:#315d98;font:bold 12px 'Microsoft YaHei UI';border-radius:9px;padding:2px 8px}
QLabel#actorName {color:#365474;font-size:12px}
QPushButton {font:13px 'Microsoft YaHei UI';color:#224e88;background:#e9f2ff;border:none;border-radius:8px;padding:7px 11px}
QPushButton:hover {background:#d6e8ff;color:#174fa9}
QPushButton:pressed {background:#c3dbff}
QPushButton#test {background:#e9f2ff;color:#224e88;font-weight:600}
QPushButton#save {background:#2462ce;color:white;font-weight:bold;padding:8px 16px}
QPushButton#save:hover {background:#184faa}
QPushButton#cut {color:#a74a38;background:transparent;font-size:12px;padding:3px 6px}
QPushButton#cut:hover,QPushButton#deleteStep:hover {background:#ffe8e4;color:#913621}
QPushButton#tool,QPushButton#deleteStep {padding:0;border-radius:6px;background:transparent}
QPushButton#tool:hover,QPushButton#test:hover {background:#d6e8ff}
QPushButton#addStep {padding:0 0 5px 0;border:1px solid #b7d3fa;border-radius:6px;font:bold 18px 'Segoe UI';color:#2462ce;background:#eff6ff}
QPushButton#addStep:hover {color:#ffffff;background:#2462ce}
QPushButton:disabled,QPushButton#save:disabled,QPushButton#test:disabled {background:#f1f5fa;color:#91a5be}
QTableWidget {border:0;outline:0;background:white;selection-background-color:#eaf3ff}
QTableWidget::item {border:0;padding:0}
QTableWidget::item:hover {background:#f4f9ff}
QTableWidget::item:selected {background:#f4f9ff;border-left:3px solid #3680db}
QComboBox,QSpinBox,QDoubleSpinBox {color:#183453;font:13px 'Microsoft YaHei UI';background:#ffffff;
    border:1px solid #cddff1;border-radius:7px;padding:4px 7px;min-height:19px}
QComboBox:hover,QSpinBox:hover,QDoubleSpinBox:hover {border-color:#96b9e6}
QComboBox:focus,QSpinBox:focus,QDoubleSpinBox:focus {border-color:#2462ce}
QComboBox::drop-down {border:none;width:20px}
QComboBox::down-arrow {image:none}
QSpinBox,QDoubleSpinBox {padding:4px 1px;background:#f5f9ff}
QSpinBox:disabled,QDoubleSpinBox:disabled {background:#e8edf4;color:#8190a6;border-color:#e1e8f1}
QWidget#step {border-bottom:1px solid #e9f0f9}
QWidget#transition {background:#e5f0ff;border-radius:7px}
QLabel#roleTitle {font:bold 14px 'Microsoft YaHei UI';color:#174d90}
QLabel#number {font:bold 12px 'Segoe UI';color:#58728e}
QLabel#emptyText {font:15px 'Microsoft YaHei UI';color:#58728e}
"""


HERO_DIR = BASE / "maps" / "heroes"


def load_portraits():
    """Each key is the same configId used by the Lua HERO row, not a slot."""
    try:
        data = json.loads((HERO_DIR / "index.json").read_text("utf8"))
        return {
            int(role): (item["name"], tuple(item["face"])) for role, item in data["heroes"].items()
        }
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        # A partial install should not make the plan editor inaccessible.
        return {}


PORTRAITS = load_portraits()


def role_label(role, fallback):
    info = PORTRAITS.get(role)
    return info[0] if info else rot.ROLES.get(role, fallback)


@lru_cache(maxsize=128)
def avatar(role, size=36, slot=None):
    """Frame faces consistently, including saved roles without local artwork."""
    image = QPixmap(str(HERO_DIR / f"{role}.webp"))
    pix = QPixmap(size * 2, size * 2)
    pix.setDevicePixelRatio(2)
    pix.fill(Qt.transparent)
    painter = QPainter(pix)
    painter.setRenderHints(QPainter.Antialiasing | QPainter.SmoothPixmapTransform)
    circle = QPainterPath()
    circle.addEllipse(QRectF(0, 0, size, size))
    painter.fillPath(circle, QColor("#dbeaff"))
    if image.isNull():
        painter.drawPixmap(0, 0, icon("team", "#4774ad", size - 8).pixmap(size, size))
    else:
        painter.setClipPath(circle)
        # Wiki images are busts. Use each face's square in source pixels.
        info = PORTRAITS.get(role)
        if info:
            x, y, span = info[1]
            source = QRectF(x, y, span, span)
        else:
            span = min(image.width(), image.height())
            source = QRectF((image.width() - span) / 2, 0, span, span)
        painter.drawPixmap(QRectF(0, 0, size, size), image, source)
        painter.setClipping(False)
    if slot is not None:
        badge = QRectF(size - 18, size - 18, 17, 17)
        painter.setBrush(QColor("#2462ce"))
        painter.setPen(QPen(QColor("white"), 1.5))
        painter.drawEllipse(badge)
        font = painter.font()
        font.setPixelSize(11)
        font.setBold(True)
        painter.setFont(font)
        painter.drawText(badge, Qt.AlignCenter, str(slot))
    painter.end()
    return pix


def entry_checkbox():
    box = QCheckBox("仅入场技就绪时等待")
    box.setToolTip("仅当切入角色的入场技在切人前已冷却完毕，才执行此处设置的等待。")
    return box


class NoWheel:
    def wheelEvent(self, event):
        event.ignore()


class Seconds(NoWheel, QDoubleSpinBox):
    def textFromValue(self, value):
        return f"{value:.2f}".rstrip("0").rstrip(".")

    def __init__(self, low, high, value):
        super().__init__()
        self.setDecimals(2)
        self.setFixedWidth(56)
        self.setRange(low, high)
        self.setSingleStep(0.05)
        self.setKeyboardTracking(False)
        self.setButtonSymbols(QSpinBox.NoButtons)
        self.setValue(value)
        self.setAlignment(Qt.AlignCenter)


class Count(NoWheel, QSpinBox):
    def __init__(self, value):
        super().__init__()
        self.setRange(1, 99)
        self.setFixedWidth(40)
        self.setKeyboardTracking(False)
        self.setButtonSymbols(QSpinBox.NoButtons)
        self.setValue(value)
        self.setAlignment(Qt.AlignCenter)


class Choice(NoWheel, ComboBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(QPen(QColor("#52749b"), 1.6))
        x, y = self.width() - 13, self.height() // 2
        p.drawLine(x - 4, y - 2, x, y + 2)
        p.drawLine(x, y + 2, x + 4, y - 2)
        p.end()

    def __init__(self, items, selected=None, icons=False):
        super().__init__()
        view = QListView()
        self.setView(view)
        view.setStyleSheet("""
            QListView { background:#ffffff;color:#183453;outline:0;border:1px solid #cddff1;
                selection-background-color:#2462ce;selection-color:#ffffff; }
            QListView::item { min-height:32px;padding:3px 10px;color:#183453;background:#ffffff; }
            QListView::item:hover { background:#eaf3fe;color:#224e88; }
            QListView::item:selected { background:#2462ce;color:white; }
        """)
        pal = view.palette()
        for attr, color in [
            (QPalette.Text, "#183453"),
            (QPalette.Base, "#ffffff"),
            (QPalette.Highlight, "#2462ce"),
            (QPalette.HighlightedText, "#ffffff"),
        ]:
            pal.setColor(attr, QColor(color))
        view.setPalette(pal)
        self.setIconSize(QSize(24, 24))
        for key, name in items.items():
            if icons:
                self.addItem(QIcon(avatar(key)), name, key)
            else:
                self.addItem(name, key)
        if selected is not None:
            self.setCurrentIndex(self.findData(selected))


def button(layout, label, slot):
    btn = QPushButton(label)
    btn.setAutoDefault(False)
    btn.setDefault(False)
    btn.setCursor(Qt.PointingHandCursor)
    btn.clicked.connect(slot)
    layout.addWidget(btn)
    return btn


def bar(body):
    row = QHBoxLayout()
    row.setSpacing(7)
    body.addLayout(row)
    return row


def tool(layout, name, hint, slot, *, danger=False):
    btn = button(layout, "", slot)
    btn.setIcon(icon(name, "#b04c38" if danger else "#426894", 16))
    btn.setIconSize(QSize(16, 16))
    btn.setObjectName("deleteStep" if danger else "tool")
    btn.setToolTip(hint)
    btn.setAccessibleName(hint)
    btn.setFixedSize(26, 26)
    return btn


def card(parent, *, stretch=0, padding=14):
    frame = QFrame()
    frame.setObjectName("battleCard")
    box = QVBoxLayout(frame)
    box.setContentsMargins(padding, padding, padding, padding)
    box.setSpacing(8)
    parent.addWidget(frame, stretch)
    return box


def heading(layout, name, title):
    img = QLabel()
    img.setPixmap(icon(name, "#2462ce", 19).pixmap(19, 19))
    img.setFixedWidth(19)
    layout.addWidget(img)
    label = QLabel(title)
    label.setObjectName("head")
    layout.addWidget(label)
    return label


def divider(layout):
    line = QFrame()
    line.setObjectName("battleLine")
    line.setFixedHeight(1)
    layout.addWidget(line, 1 if isinstance(layout, QHBoxLayout) else 0)


class Sequence(QTableWidget):
    def __init__(self, editor, loop=False):
        super().__init__(0, 1)
        self.editor = editor
        self.loop = loop
        self.rows = []
        self.numbers = []
        self.add_buttons = []
        self.controls = {}
        self.entry_drag = CheckDrag(self)
        self.horizontalHeader().hide()
        self.pending = self.drag_idx = None
        self.marker = QWidget(self.viewport())
        self.marker.setStyleSheet("background:#2462ce")
        self.marker.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.marker.hide()
        self.hold_timer = QTimer(self)
        self.hold_timer.setSingleShot(True)
        self.hold_timer.timeout.connect(self.begin_drag)
        self.scroll_timer = QTimer(self)
        self.scroll_timer.timeout.connect(self.update_marker)
        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(42)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.setShowGrid(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        sync_scroll_widgets(self)
        self.currentCellChanged.connect(self.update_tools)
        self.itemSelectionChanged.connect(self.activate_selection)

    def wheelEvent(self, event):
        # Both portions grow with their rows. The sequence owns the only scroll bar.
        event.ignore()

    def tools(self, layout):
        self.move_up = tool(layout, "up", "上移选中动作", lambda: self.editor.active_sequence.move(-1))
        self.move_down = tool(layout, "down", "下移选中动作", lambda: self.editor.active_sequence.move(1))
        self.switch = button(layout, "切换角色", self.add_switch)
        self.switch.setIcon(icon("team"))
        self.switch.setToolTip("在选中动作之后切入下一位编队成员，可在新行改选角色")

    def activate_selection(self):
        if self.selectedIndexes():
            self.editor.active_sequence = self
            other = self.editor.main if self.loop else self.editor.loop
            other.clearSelection()
            self.update_tools()

    def update_tools(self):
        if self is not self.editor.active_sequence:
            return
        i = self.index()
        tools = self.editor.main
        tools.move_up.setEnabled(i > 0)
        tools.move_down.setEnabled(0 <= i < len(self.rows) - 1)

    def add_button(self, layout, i, *, footer=False):
        if footer:
            divider(layout)
        add = button(layout, "+", lambda: self.insert(i))
        if i >= 0:
            self.add_buttons.append(add)
        add.setObjectName("addStep")
        add.setFixedSize(68 if footer else 26, 23 if footer else 26)
        hint = "添加第一个动作" if i < 0 else f"在第 {i + 1} 步后添加同一角色的动作"
        add.setToolTip(hint)
        add.setAccessibleName(hint)
        if footer:
            divider(layout)

    def update_marker(self):
        if self.drag_idx is None:
            return
        y = self.drag_y
        scroll = self.editor.sequence_scroll
        bar = scroll.verticalScrollBar()
        top = self.viewport().mapTo(scroll.viewport(), self.viewport().rect().topLeft()).y()
        pointer = top + y
        if pointer < 18 or pointer > scroll.viewport().height() - 18:
            previous = bar.value()
            bar.setValue(previous + (-10 if pointer < 18 else 10))
            self.drag_y = y = y + bar.value() - previous
        self.drop_idx = sum(
            self.rowViewportPosition(r) + self.rowHeight(r) // 2 < y for r in self.rows
        )
        edge = self.rows[min(self.drop_idx, len(self.rows) - 1)]
        py = self.rowViewportPosition(edge)
        if self.drop_idx == len(self.rows):
            py += self.rowHeight(edge)
        self.marker.setGeometry(0, max(0, py - 2), self.viewport().width(), 3)
        self.marker.raise_()
        self.marker.show()

    def begin_drag(self):
        if self.pending is not None:
            self.drag_idx = self.pending
            self.pending = None
            self.viewport().setCursor(Qt.ClosedHandCursor)
            self.scroll_timer.start(35)
            self.update_marker()

    def drag_event(self, obj, event):
        kind = event.type()
        row = self.controls[obj][0]
        if kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
            self.selectRow(row)
            self.pending = self.rows.index(row)
            self.drag_y = obj.mapTo(self.viewport(), event.position().toPoint()).y()
            self.hold_timer.start(260)
            return True
        if kind == QEvent.MouseMove and self.pending is not None:
            y = obj.mapTo(self.viewport(), event.position().toPoint()).y()
            if abs(y - self.drag_y) >= 6:
                self.hold_timer.stop()
                self.begin_drag()
        if kind == QEvent.MouseMove and self.drag_idx is not None:
            self.drag_y = obj.mapTo(self.viewport(), event.position().toPoint()).y()
            self.update_marker()
            return True
        if kind in (QEvent.MouseButtonRelease, QEvent.UngrabMouse):
            self.hold_timer.stop()
            self.pending = None
            if self.drag_idx is not None:
                src = self.drag_idx
                self.drag_idx = None
                self.scroll_timer.stop()
                self.marker.hide()
                self.viewport().unsetCursor()
                dst = self.drop_idx - int(self.drop_idx > src)
                if kind == QEvent.MouseButtonRelease and dst != src:
                    self.reorder(src, dst)
                return True
        return False

    def reorder(self, src, dst):
        rows = self.steps()
        rows.insert(dst, rows.pop(src))
        self.replace_steps(rows, dst)

    def eventFilter(self, obj, event):
        if (
            obj in self.controls
            and not isinstance(obj, (QComboBox, QSpinBox, QDoubleSpinBox))
            and self.drag_event(obj, event)
        ):
            return True
        if event.type() == QEvent.FocusIn and obj in self.controls:
            row, col = self.controls[obj]
            # Selecting an editor must not commit its value or steal the keyboard focus.
            self.selectionModel().setCurrentIndex(
                self.model().index(row, col),
                QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows,
            )
        return super().eventFilter(obj, event)

    def add_transition(self, i, step):
        row = self.rowCount()
        self.insertRow(row)
        self.setRowHeight(row, 38)
        banner = QWidget()
        banner.setObjectName("transition")
        layout = QHBoxLayout(banner)
        layout.setContentsMargins(10, 3, 7, 3)
        layout.setSpacing(8)
        pic = QLabel()
        pic.setPixmap(avatar(step.role, 30))
        layout.addWidget(pic)
        title = QLabel(self.editor.switch_text(step.role))
        title.setObjectName("roleTitle")
        layout.addWidget(title)
        layout.addStretch()
        layout.addWidget(QLabel("切人后等待"))
        wait = Seconds(0, 30, step.switch_delay)
        layout.addWidget(wait)
        layout.addWidget(QLabel("秒"))
        check = entry_checkbox()
        check.setChecked(step.entry_only)
        layout.addWidget(check)
        self.entry_drag.add(check)
        self.transition_titles.append((title, step.role))
        self.entry_checks[row + 1] = check
        self.delays[row + 1] = wait
        wait.valueChanged.connect(self.editor.update_save)
        check.toggled.connect(self.editor.update_save)
        cut = button(layout, "删除后续", lambda: self.editor.cut(i))
        cut.setObjectName("cut")
        cut.setToolTip("删除从此处起的全部动作，包括末尾循环")
        self.setCellWidget(row, 0, banner)

    def add_action(self, i, step, tail):
        row = self.rowCount()
        self.rows.append(row)
        self.insertRow(row)
        self.setRowHeight(row, 72 if tail else 44)
        pane = QWidget()
        body = QVBoxLayout(pane)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        line = QWidget()
        line.setObjectName("step")
        line.setFixedHeight(42 if tail else 44)
        body.addWidget(line)
        layout = QHBoxLayout(line)
        layout.setContentsMargins(6, 4, 5, 4)
        layout.setSpacing(5)
        handle = QLabel()
        handle.setPixmap(icon("grip", "#7f9cbe", 16).pixmap(16, 16))
        grip = QLabel(f"{i + 1:02d}")
        self.numbers.append(grip)
        grip.setObjectName("number")
        grip.setFixedWidth(22)
        for label in (handle, grip):
            label.setCursor(Qt.OpenHandCursor)
            label.setToolTip("拖动行号调整动作顺序")
            layout.addWidget(label)
        role = Choice(self.editor.roles, step.role, True) if not self.loop else None
        if role:
            role.setFixedWidth(121)
            layout.addWidget(role)
            role.currentIndexChanged.connect(lambda: self.change_role(i))
        action = Choice(rot.ACTIONS, step.action)
        action.setFixedWidth(124)
        layout.addWidget(action)
        hold = Seconds(0.05, 8, step.hold)
        count = Count(step.count)
        interval = Seconds(0.08, 30, step.interval)
        interval.setToolTip("相邻两次普攻按下的时间差，最短 0.08 秒")
        delay = Seconds(0, 30, step.delay)
        delay.setToolTip("动作结束后等待的秒数")
        params = []
        for name, box in [("时长", hold), ("间隔", interval), ("次数", count)]:
            text = self.editor.note(name)
            layout.addWidget(text)
            layout.addWidget(box)
            unit = self.editor.note("秒") if box is not count else None
            if unit:
                layout.addWidget(unit)
            params.append((text, box, unit))
        space = QWidget()
        layout.addWidget(space, 1)
        layout.addWidget(self.editor.note("等待"))
        layout.addWidget(delay)
        layout.addWidget(self.editor.note("秒"))
        tool(layout, "copy", "复制这一步", lambda: self.copy_step(i))
        tool(layout, "trash", "删除这一步", lambda: self.remove(i), danger=True)
        if tail:
            # Keep the group footer in its final action cell. Row indices and
            # drag/drop calculations always refer to real steps and switches.
            layout.addSpacing(32)
            footer = bar(body)
            footer.setContentsMargins(12, 2, 12, 5)
            self.add_button(footer, i, footer=True)
        else:
            self.add_button(layout, i)
        self.setCellWidget(row, 0, pane)
        self.fields[row] = (role, action, hold, count, delay, interval)
        for obj in (pane, line, handle, grip, space, *self.fields[row]):
            if obj is not None:
                self.controls[obj] = (row, 0)
                obj.installEventFilter(self)

        def update():
            key = action.currentData()
            for group, visible in zip(
                params,
                (key == "heavy", key == "attack", key in ("heavy", "attack")),
            ):
                for obj in group:
                    if obj:
                        obj.setVisible(visible)

        update()
        action.currentIndexChanged.connect(update)
        action.currentIndexChanged.connect(self.editor.update_save)
        for box in (hold, count, delay, interval):
            box.valueChanged.connect(self.editor.update_save)

    def populate(self, steps, selected=0):
        self.entry_drag.clear()
        self.controls.clear()
        self.rows.clear()
        self.numbers.clear()
        self.add_buttons.clear()
        self.fields = {}
        self.delays = {}
        self.entry_checks = {}
        self.transition_titles = []
        self.setRowCount(0)
        if not self.loop:
            self.switch.setEnabled(len(self.editor.roles) > 1 and bool(steps))
        if not steps:
            self.setRowCount(1)
            self.setRowHeight(0, 70)
            pane = QWidget()
            layout = QVBoxLayout(pane)
            layout.setContentsMargins(8, 6, 8, 6)
            layout.addWidget(
                self.editor.note(
                    "添加循环动作" if self.loop else "添加起始动作，或直接从下方循环开始"
                ),
                0,
                Qt.AlignCenter,
            )
            self.add_button(bar(layout), -1, footer=True)
            self.setCellWidget(0, 0, pane)
        for i, step in enumerate(steps):
            if not self.loop and (not i or step.role != steps[i - 1].role):
                self.add_transition(i, step)
            tail = i + 1 == len(steps) or (not self.loop and steps[i + 1].role != step.role)
            self.add_action(i, step, tail)
        self.setFixedHeight(self.verticalHeader().length())
        if steps:
            row = self.rows[max(0, min(selected, len(steps) - 1))]
            self.selectRow(row)
        self.update_tools()
        self.editor.number_actions()
        self.editor.update_save()

    def steps(self):
        result = []
        for row in self.rows:
            role, action, hold, count, delay, interval = self.fields[row]
            ident = self.editor.loop_role.currentData() if self.loop else role.currentData()
            wait = self.delays.get(row)
            switch = wait.value() if wait else 0.0
            entry_only = self.entry_checks[row].isChecked() if wait else False
            if self.loop and not result:
                switch = self.editor.loop_delay.value()
                entry_only = self.editor.loop_entry.isChecked()
            result.append(
                rot.Step(
                    ident,
                    action.currentData(),
                    hold.value(),
                    delay.value(),
                    count.value() if action.currentData() in ("heavy", "attack") else 1,
                    interval.value(),
                    switch,
                    entry_only,
                )
            )
        return result

    def change_role(self, i):
        self.populate(self.steps(), i)
        self.editor.update_loop()

    def index(self):
        return self.rows.index(self.currentRow()) if self.currentRow() in self.rows else -1

    def replace_steps(self, steps, index):
        other = self.editor.main if self.loop else self.editor.loop
        if len(steps) + len(other.rows) > 100:
            self.editor.info.setText("动作序列与末尾循环合计最多 100 步")
            return
        if not self.loop:
            old = self.steps()
            waits = {}
            for j, s in enumerate(old):
                if not j or s.role != old[j - 1].role:
                    waits.setdefault(s.role, []).append((s.switch_delay, s.entry_only))
            for j, s in enumerate(steps):
                options = waits.get(s.role)
                first = not j or steps[j - 1].role != s.role
                delay, enabled = options.pop(0) if first and options else (0.0, False)
                steps[j] = replace(s, switch_delay=delay, entry_only=enabled)
        self.populate(steps, index)
        self.editor.update_loop()
        scroll = self.editor.sequence_scroll
        scroll.widget().layout().activate()
        scroll.ensureWidgetVisible(self.cellWidget(max(0, self.currentRow()), 0), 0, 12)

    def insert(self, index=None):
        rows = self.steps()
        i = self.index() if index is None else index
        if i < 0:
            i = len(rows) - 1
        role = (
            rows[i].role
            if rows
            else (
                self.editor.loop_role.currentData() if self.loop else next(iter(self.editor.roles))
            )
        )
        rows.insert(i + 1, rot.Step(role, "q"))
        self.replace_steps(rows, i + 1)

    def add_switch(self):
        rows = self.steps()
        i = self.index() if self.editor.active_sequence is self else -1
        if i < 0:
            i = len(rows) - 1
        ids = list(self.editor.roles)
        role = (
            ids[(ids.index(rows[i].role) + 1) % len(ids)] if rows else next(iter(self.editor.roles))
        )
        rows.insert(i + 1, rot.Step(role, "q"))
        self.replace_steps(rows, i + 1)

    def copy_step(self, index=None):
        rows = self.steps()
        i = self.index() if index is None else index
        if i >= 0:
            rows.insert(i + 1, rows[i])
            self.replace_steps(rows, i + 1)

    def move(self, offset):
        rows = self.steps()
        i = self.index()
        if i >= 0 and 0 <= i + offset < len(rows):
            rows.insert(i + offset, rows.pop(i))
            self.replace_steps(rows, i + offset)

    def remove(self, index=None):
        rows = self.steps()
        i = self.index() if index is None else index
        if i >= 0:
            rows.pop(i)
            self.replace_steps(rows, i)
        elif not self.loop and self.currentRow() + 1 in self.rows:
            self.editor.cut(self.rows.index(self.currentRow() + 1))


class Editor(QWidget):
    active_changed = Signal(str)
    test_started = Signal(str)
    test_finished = Signal(bool)

    def __init__(self, parent, frame, path=rot.FILE):
        super().__init__(parent)
        self.path = path
        self.party = {h.role: h for h in frame.team} if frame else {}
        self.setObjectName("editor")
        self.roles = {}
        self.setWindowTitle("战斗方案")
        screen = parent.screen() if parent else QGuiApplication.primaryScreen()
        self.resize(1120, min(760, screen.availableGeometry().height() - 55))
        self.setStyleSheet(STYLE)
        self.test_handle = None
        self.testing_defense = False
        self.monitor = QTimer(self)
        self.monitor.setInterval(20)
        self.monitor.timeout.connect(self.check_test)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        self.sidebar = card(layout)
        self.sidebar.parentWidget().setFixedWidth(222)
        self.build_library()
        self.build_party()
        self.sidebar.addStretch()
        mount = bar(self.sidebar)
        mount.addWidget(QLabel("召唤坐骑"))
        mount.addStretch()
        self.mount_mode = Choice({"hold": "长按空格", "repeat": "连续按空格"})
        self.mount_mode.setToolTip(
            "起飞前松开方向键，等待落地并恢复行动。长按模式直接按住空格。\n"
            "连续按空格会轻点两次，第三次按住。保存方案后，下次扫荡生效。"
        )
        mount.addWidget(self.mount_mode)
        self.build_defense()
        column = QVBoxLayout()
        column.setSpacing(12)
        layout.addLayout(column, 1)
        self.empty = QFrame()
        self.empty.setObjectName("battleCard")
        empty_layout = QVBoxLayout(self.empty)
        empty_layout.setSpacing(12)
        empty_layout.addStretch()
        mark = QLabel()
        mark.setPixmap(icon("team", "#6495d5", 50).pixmap(50, 50))
        empty_layout.addWidget(mark, 0, Qt.AlignCenter)
        empty_layout.addWidget(self.title("此方案还没有角色"), 0, Qt.AlignCenter)
        help_text = QLabel("连接游戏后，套用当前编队即可开始编排动作。")
        help_text.setObjectName("emptyText")
        empty_layout.addWidget(help_text, 0, Qt.AlignCenter)
        self.empty_apply = button(empty_layout, "套用当前编队", self.apply_party)
        self.empty_apply.setObjectName("save")
        empty_layout.setAlignment(self.empty_apply, Qt.AlignCenter)
        empty_layout.addStretch()
        column.addWidget(self.empty, 1)
        self.content = QWidget()
        column.addWidget(self.content, 1)
        self.build_sequences()
        self.build_footer(column)
        self.check_drag = CheckDrag(self)
        for check in (self.defend, self.auto_break, self.loop_entry):
            self.check_drag.add(check)
        self.kind.currentIndexChanged.connect(self.update_loop)
        self.loop_role.currentIndexChanged.connect(self.update_loop)
        for check in (self.defend, self.auto_break, self.loop_entry):
            check.toggled.connect(self.update_save)
        for choice in (self.mount_mode, self.loop_role, self.kind, self.partner):
            choice.currentIndexChanged.connect(self.update_save)
        for box in (self.counter_time, self.break_time, self.loop_delay, self.timer):
            box.valueChanged.connect(self.update_save)
        try:
            self.display_book(rot.load_book(path))
        except (OSError, ValueError) as exc:
            self.display_book(rot.PlanBook(rot.DEFAULT_NAME, {rot.DEFAULT_NAME: None}))
            self.info.setText(f"方案读取失败，原文件保留 · {exc}")

    def build_library(self):
        self.library = QWidget()
        self.sidebar.addWidget(self.library)
        box = QVBoxLayout(self.library)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        header = bar(box)
        heading(header, "book", "方案管理")
        header.addStretch()
        self.add_plan = button(header, "新建", self.new_plan)
        self.add_plan.setIcon(icon("plus"))
        self.add_plan.setToolTip("建立空白方案，点击「套用当前编队」后再编辑动作")
        self.selector = Choice({})
        self.selector.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.selector.currentIndexChanged.connect(self.select_plan)
        self.selector.setFixedHeight(36)
        box.addWidget(self.selector)
        actions = bar(box)
        self.copy_plan = button(actions, "另存为", self.save_as)
        self.copy_plan.setIcon(icon("copy"))
        self.rename_button = button(actions, "重命名", self.rename_plan)
        self.rename_button.setIcon(icon("edit"))
        self.delete_button = tool(actions, "trash", "删除方案", self.delete_plan, danger=True)
        for btn in (self.copy_plan, self.rename_button):
            btn.setIconSize(QSize(15, 15))
            btn.setStyleSheet("padding:6px;")
        files = bar(box)
        self.import_button = button(files, "导入方案", self.import_plan)
        self.export_button = button(files, "导出方案", self.export_plan)
        self.import_button.setToolTip("新增并选用文件中的战斗方案，同名自动编号")
        self.export_button.setToolTip("导出当前方案，包含编辑中的动作和设置")

    def build_party(self):
        self.sidebar.addStretch()
        divider(self.sidebar)
        self.sidebar.addStretch()
        self.party_title = heading(bar(self.sidebar), "team", "当前编队")
        self.sidebar.addStretch()
        self.party_label = self.note("")
        self.party_label.setAlignment(Qt.AlignCenter)
        self.party_label.setFixedHeight(66)
        self.sidebar.addWidget(self.party_label)
        self.party_grid = QWidget()
        team = QHBoxLayout(self.party_grid)
        team.setContentsMargins(0, 0, 0, 0)
        team.setSpacing(4)
        self.portraits = []
        for _ in range(3):
            tile = QWidget()
            box = QVBoxLayout(tile)
            box.setContentsMargins(0, 0, 0, 0)
            box.setSpacing(3)
            image = QLabel()
            label = QLabel()
            label.setObjectName("actorName")
            box.addWidget(image, 0, Qt.AlignCenter)
            box.addWidget(label, 0, Qt.AlignCenter)
            self.portraits.append((tile, image, label))
            team.addWidget(tile, 1)
        self.sidebar.addWidget(self.party_grid)
        self.sidebar.addStretch()
        self.apply_button = button(self.sidebar, "套用当前编队", self.apply_party)
        self.apply_button.setIcon(icon("refresh"))
        self.apply_button.setToolTip("保留仍在队的角色及其动作。离队角色优先由原槽位的队员接替。")

    def build_defense(self):
        self.sidebar.addStretch()
        divider(self.sidebar)
        self.sidebar.addStretch()
        heading(bar(self.sidebar), "shield", "防御设置")
        self.sidebar.addStretch()
        self.defend = QCheckBox("自动闪避与格挡")
        self.defend.setToolTip(
            "Lua 预判敌方技能，格挡或闪避后自动左键反击。下一段攻击到来时优先防御。"
        )
        self.sidebar.addWidget(self.defend)
        self.counter_time = Seconds(0.15, 30, rot.DEFAULT.counter_time)
        self.counter_time.setToolTip("确认反击动作后按此时间等待，未触发反击时提前恢复出招。")
        self.counter_time.setEnabled(False)
        self.defend.toggled.connect(self.counter_time.setEnabled)
        timing = bar(self.sidebar)
        timing.addSpacing(18)
        timing.addWidget(self.note("反击时间"))
        timing.addStretch()
        timing.addWidget(self.counter_time)
        timing.addWidget(self.note("秒"))
        self.auto_break = QCheckBox("自动破防（F）")
        self.auto_break.setToolTip(
            "破防按钮亮起时优先按一次 F，松开后按下方设置等待。正式战斗与防御测试均生效。"
        )
        self.sidebar.addStretch()
        self.sidebar.addWidget(self.auto_break)
        self.break_time = Seconds(0, 30, rot.DEFAULT.break_time)
        self.auto_break.toggled.connect(self.break_time.setEnabled)
        timing = bar(self.sidebar)
        timing.addSpacing(18)
        timing.addWidget(self.note("破防后等待"))
        timing.addStretch()
        timing.addWidget(self.break_time)
        timing.addWidget(self.note("秒"))
        self.sidebar.addStretch()
        self.defense_button = button(
            self.sidebar, "测试格挡与闪避", lambda: self.test_plan(defense_only=True)
        )
        self.defense_button.setIcon(icon("play"))
        self.defense_button.setObjectName("test")
        self.defense_button.setToolTip(
            "用当前角色测试 60 秒。自行引敌，格挡或闪避后自动左键反击。"
            "勾选自动破防时优先按 F。不会锁敌、切人或执行其他动作。"
        )

    def build_sequences(self):
        body = QVBoxLayout(self.content)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(12)
        main = card(body, stretch=1)
        toolbar = bar(main)
        heading(toolbar, "list", "动作序列")
        self.step_count = QLabel()
        self.step_count.setObjectName("stepCount")
        toolbar.addWidget(self.step_count)
        toolbar.addStretch()
        toolbar.addWidget(self.note("拖动行号排序"))
        self.main = Sequence(self)
        self.active_sequence = self.main
        self.main.tools(toolbar)
        self.sequence_scroll = QScrollArea()
        self.sequence_scroll.setFrameShape(QFrame.NoFrame)
        self.sequence_scroll.setWidgetResizable(True)
        self.sequence_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.sequence_scroll.setStyleSheet("QScrollArea {background:white}")
        main.addWidget(self.sequence_scroll, 1)
        timeline = QWidget()
        timeline.setObjectName("timeline")
        timeline.setStyleSheet("QWidget#timeline {background:white}")
        rows = QVBoxLayout(timeline)
        rows.setContentsMargins(0, 0, 0, 0)
        rows.setSpacing(0)
        rows.addWidget(self.main)
        self.loop_start = QWidget()
        self.loop_start.setObjectName("transition")
        loopbar = QHBoxLayout(self.loop_start)
        loopbar.setContentsMargins(10, 4, 7, 4)
        loopbar.setSpacing(7)
        mark = QLabel()
        mark.setPixmap(icon("repeat", "#2462ce", 18).pixmap(18, 18))
        loopbar.addWidget(mark)
        repeat = QLabel("循环")
        repeat.setObjectName("roleTitle")
        loopbar.addWidget(repeat)
        rows.addWidget(self.loop_start)
        self.loop_role = Choice(self.roles, rot.XIAOYU, True)
        self.loop_role.setFixedWidth(126)
        loopbar.addWidget(self.loop_role)
        self.transition = self.note("")
        loopbar.addWidget(self.transition)
        self.loop_wait_label = self.note("切人后等待（秒）")
        self.loop_delay = Seconds(0, 30, 0)
        loopbar.addWidget(self.loop_wait_label)
        loopbar.addWidget(self.loop_delay)
        self.loop_entry = entry_checkbox()
        loopbar.addWidget(self.loop_entry)
        loopbar.addStretch()
        self.loop = Sequence(self, True)
        rows.addWidget(self.loop)
        end = bar(rows)
        end.setContentsMargins(10, 4, 10, 4)
        end.addWidget(QLabel("循环结束条件"))
        self.kind = Choice({"timer": "倒计时（秒）", "cooldown": "星协技就绪"})
        self.kind.setFixedWidth(124)
        end.addWidget(self.kind)
        self.timer = Seconds(0.1, 180, 10)
        self.timer.setFixedWidth(68)
        end.addWidget(self.timer)
        self.partner = Choice({})
        self.partner.setFixedWidth(134)
        end.addWidget(self.partner)
        end.addStretch()
        end.addWidget(self.note("满足条件后回到第一步"))
        rows.addStretch()
        self.sequence_scroll.setWidget(timeline)

    def number_actions(self):
        """Keep editor indices local to each phase and display one continuous sequence."""
        start = len(self.main.rows)
        for number, (label, add) in enumerate(zip(self.loop.numbers, self.loop.add_buttons), start + 1):
            label.setText(f"{number:02d}")
            hint = f"在第 {number} 步后添加同一角色的循环动作"
            add.setToolTip(hint)
            add.setAccessibleName(hint)
        self.step_count.setText(f"{start + len(self.loop.rows)} 步")

    def build_footer(self, column):
        footer = card(column, padding=10)
        bottom = bar(footer)
        self.test_button = button(bottom, "测试当前方案", self.test_plan)
        self.test_button.setObjectName("test")
        self.test_button.setIcon(icon("play"))
        self.test_button.setToolTip(
            "中键锁敌，距离过远时会冲刺接近并实际出招。不会保存修改。"
        )
        self.info = self.note("锁敌、冲刺接近并实际出招")
        self.info.setTextFormat(Qt.PlainText)
        self.info.setMinimumWidth(0)
        self.info.setWordWrap(True)
        bottom.addWidget(self.info, 1)
        self.reset_button = button(bottom, "恢复默认", self.reset_draft)
        button(bottom, "撤销更改", self.reject)
        self.save_button = button(bottom, "保存方案", self.commit)
        self.save_button.setIcon(icon("save", "white"))
        self.save_button.setObjectName("save")
        self.save_button.setEnabled(False)

    def display_book(self, book, *, reload=True):
        self.book = book
        with QSignalBlocker(self.selector):
            self.selector.clear()
            for name, item in book.plans.items():
                self.selector.addItem(name, name)
                self.selector.setItemData(
                    self.selector.count() - 1,
                    name if item else f"{name} · 未套用编队",
                    Qt.ToolTipRole,
                )
            self.selector.setCurrentIndex(self.selector.findData(book.active))
            self.selector.setToolTip(book.active)
        self.delete_button.setEnabled(len(book.plans) > 1)
        self.delete_button.setToolTip(
            "至少保留一个方案" if len(book.plans) == 1 else "删除当前方案"
        )
        if reload:
            self.roles.clear()
            with QSignalBlocker(self.loop_role):
                self.loop_role.clear()
            if book.current is None:
                self.main.populate([])
                self.loop.populate([])
                self.partner.clear()
                self.defend.setChecked(False)
                self.counter_time.setValue(rot.DEFAULT.counter_time)
                self.auto_break.setChecked(rot.DEFAULT.auto_break)
                self.break_time.setValue(rot.DEFAULT.break_time)
                self.mount_mode.setCurrentIndex(self.mount_mode.findData(rot.DEFAULT.mount_mode))
                self.set_configured(False)
                self.info.setText("空白方案 · 请先套用当前编队，编辑后保存")
            else:
                self.populate(book.current)
                self.info.setText("已选用「" + book.active + "」 · 下次扫荡生效")
            self.baseline = self.draft()
        self.update_save()
        self.active_changed.emit(book.active)

    def set_configured(self, configured):
        self.configured = configured
        self.empty.setVisible(not configured)
        self.content.setVisible(configured)
        for control in (
            self.defend,
            self.auto_break,
            self.mount_mode,
            self.test_button,
            self.reset_button,
            self.copy_plan,
            self.defense_button,
        ):
            control.setEnabled(configured)
        self.counter_time.setEnabled(configured and self.defend.isChecked())
        self.break_time.setEnabled(configured and self.auto_break.isChecked())
        self.show_party()

    def draft(self):
        return self.plan() if self.configured else None

    def update_save(self):
        if not hasattr(self, "baseline"):
            return
        valid = False
        reason = "请先套用当前编队"
        if self.test_handle is not None:
            reason = "请等待测试结束"
        elif self.configured:
            plan = self.plan()
            try:
                rot.validate(plan)
                valid = True
                reason = "" if plan != self.baseline else "尚未修改方案"
            except ValueError as exc:
                reason = str(exc)
        self.save_button.setEnabled(not reason)
        self.copy_plan.setEnabled(valid)
        self.export_button.setEnabled(valid)
        self.save_button.setToolTip(reason or "保存方案  ·  Ctrl+S")

    def persist(self, change, *, reload=True):
        try:
            updated = change()
            if rot.load_book(self.path) != self.book:
                raise ValueError("方案文件在编辑期间已改变，请先重新载入，避免覆盖其他修改")
            rot.save_book(updated, self.path)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(dialog_parent(self), "未保存方案", str(exc))
            return False
        self.display_book(updated, reload=reload)
        return True

    def confirm_leave(self):
        if self.draft() == self.baseline:
            return True
        if not self.save_button.isEnabled():
            return QMessageBox.question(
                dialog_parent(self), "方案未完成",
                f"{self.save_button.toolTip()}。要放弃这些修改吗？",
                QMessageBox.Discard | QMessageBox.Cancel, QMessageBox.Cancel,
            ) == QMessageBox.Discard
        choice = QMessageBox.question(
            dialog_parent(self),
            "尚未保存",
            f"要保存对「{self.book.active}」的修改吗？"
            + ("保存将覆盖这个方案的原内容。" if self.book.current else ""),
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
            QMessageBox.Cancel,
        )
        if choice == QMessageBox.Save:
            return self.commit(confirmed=True)
        return choice == QMessageBox.Discard

    def select_plan(self, index):
        name = self.selector.itemData(index)
        if not name or name == self.book.active:
            return
        with QSignalBlocker(self.selector):
            self.selector.setCurrentIndex(self.selector.findData(self.book.active))
        if self.test_handle is None and self.confirm_leave():
            self.persist(lambda: self.book.select(name))

    def ask_name(self, title, initial=""):
        name, ok = QInputDialog.getText(dialog_parent(self), title, "方案名称（1–32 个字符）", text=initial)
        return name.strip() if ok else None

    def export_plan(self):
        path, _ = QFileDialog.getSaveFileName(
            dialog_parent(self), "导出战斗方案", sharing.filename("战斗方案-" + self.book.active),
            "战斗方案 (*.json)",
        )
        if not path:
            return
        try:
            if Path(path).resolve() == Path(self.path).resolve():
                raise ValueError("请选择其他文件，避免覆盖本地方案库")
            name = self.book.active
            single = rot.PlanBook(name, {name: rot.validate(self.plan())})
            sharing.write_json(path, {"schema": 3, **asdict(single)})
            self.info.setText(f"已导出「{name}」")
        except (OSError, ValueError) as exc:
            QMessageBox.warning(dialog_parent(self), "无法导出方案", str(exc))

    def import_plan(self):
        path, _ = QFileDialog.getOpenFileName(dialog_parent(self), "导入战斗方案", "", "战斗方案 (*.json)")
        if not path:
            return
        try:
            if not Path(path).is_file():
                raise ValueError("所选文件不存在")
            source = rot.load_book(path)
            if not source.current:
                raise ValueError("所选方案没有动作，请先套用编队")
            name = sharing.unique_name(source.active, self.book.plans, 32)
            self.book.add(name, source.current)
        except (OSError, ValueError, OverflowError, RecursionError) as exc:
            QMessageBox.warning(dialog_parent(self), "未导入方案", str(exc))
            return
        if self.confirm_leave() and self.persist(lambda: self.book.add(name, source.current)):
            self.info.setText(f"已导入并选用「{name}」")

    def new_plan(self):
        name = self.ask_name("新建空白方案")
        if name is None:
            return
        try:
            self.book.add(name)
        except ValueError as exc:
            QMessageBox.warning(dialog_parent(self), "无法新建方案", str(exc))
            return
        if self.confirm_leave():
            self.persist(lambda: self.book.add(name))

    def rename_plan(self):
        name = self.ask_name("重命名方案", self.book.active)
        if (
            name is not None
            and name != self.book.active
            and self.persist(lambda: self.book.rename(name), reload=False)
        ):
            self.info.setText(f"已重命名为「{self.book.active}」")

    def confirm_overwrite(self, name):
        return (
            QMessageBox.question(
                dialog_parent(self),
                "覆盖已有方案",
                f"确定用当前编辑内容覆盖「{name}」吗？原方案内容将被替换。",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        )

    def save_as(self):
        name = self.ask_name("另存战斗方案")
        if name is None:
            return
        same = next((k for k in self.book.plans if k.casefold() == name.casefold()), None)
        if same is not None:
            if self.confirm_overwrite(same):
                self.persist(lambda: self.book.select(same).update(self.plan()))
        else:
            self.persist(lambda: self.book.add(name, self.plan()))

    def delete_plan(self):
        if len(self.book.plans) <= 1:
            return
        if (
            QMessageBox.question(
                dialog_parent(self),
                "删除方案",
                f"确定删除「{self.book.active}」及其未保存的修改吗？此操作无法撤销。",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            self.persist(self.book.remove)

    def title(self, text):
        label = QLabel(text)
        label.setObjectName("head")
        return label

    def note(self, text):
        label = QLabel(text)
        label.setObjectName("note")
        label.setWordWrap(False)
        return label

    def switch_text(self, role):
        h = self.party.get(role)
        key = f" ({h.slot})" if h else " (1~3)"
        return f"切人{key}   →   {self.roles.get(role, rot.name(role))}"

    def update_loop(self):
        current = self.loop_role.currentData()
        previous = self.partner.currentData()
        self.partner.clear()
        for ident, name in self.roles.items():
            if ident != current:
                self.partner.addItem(QIcon(avatar(ident)), name, ident)
        if self.partner.findData(previous) >= 0:
            self.partner.setCurrentIndex(self.partner.findData(previous))
        timer = self.kind.currentData() == "timer"
        self.timer.setVisible(timer)
        self.partner.setVisible(not timer)
        steps = self.main.steps()
        changed = not steps or steps[-1].role != current
        self.transition.setText(
            self.switch_text(current).split("   →")[0] if changed else "接续当前角色"
        )
        self.loop_wait_label.setVisible(changed)
        self.loop_delay.setVisible(changed)
        self.loop_entry.setVisible(changed)

    def set_frame(self, frame):
        previous = {role: hero.slot for role, hero in self.party.items()}
        self.party = {h.role: h for h in frame.team} if frame else {}
        if previous != {role: hero.slot for role, hero in self.party.items()}:
            # Refresh live slot numbers without rebuilding or editing the draft.
            for title, role in self.main.transition_titles:
                title.setText(self.switch_text(role))
            current = self.loop_role.currentData()
            if current and not self.loop_entry.isHidden():
                self.transition.setText(self.switch_text(current).split("   →")[0])
        self.show_party()

    def show_party(self):
        active = bool(self.party) and self.test_handle is None
        self.apply_button.setEnabled(active)
        self.empty_apply.setEnabled(active)
        # Route loading can temporarily hide the live team. Keep the applied
        # lineup visible then, but never present it as a live or usable party.
        roster = sorted((h.slot, h.role) for h in self.party.values())
        if not roster and self.configured:
            roster = list(enumerate(self.applied_party, 1))
        visible = self.configured and bool(roster)
        self.party_title.setText("方案编队" if visible and not self.party else "当前编队")
        self.party_label.setVisible(not visible)
        self.party_grid.setVisible(visible)
        if not visible:
            self.party_label.setText("等待套用编队" if self.party else "请连接游戏读取编队")
            return
        if roster == getattr(self, "portraits_key", None):
            return
        self.portraits_key = roster
        for i, (tile, image, label) in enumerate(self.portraits):
            tile.setVisible(i < len(roster))
            if i < len(roster):
                slot, role = roster[i]
                image.setPixmap(avatar(role, 50, slot))
                label.setText(role_label(role, f"{slot} 号位"))
                tile.setToolTip(f"{slot} 号位 · {label.text()}")

    def apply_party(self):
        if not self.party:
            return
        slots = tuple(sorted(self.party, key=lambda r: self.party[r].slot))
        if not self.configured:
            self.populate(self.initial_plan(slots))
            self.info.setText("已套用当前编队 · 请编辑动作并保存方案")
            return
        plan = self.plan()
        roles = rot.required(plan)
        if len(roles) > len(self.party) or not plan.loop:
            self.info.setText("请先检查方案角色数量和末尾循环")
            return
        # Keep character identity even when the party order differs from the
        # rotation. Reserve these bindings before assigning any replacements.
        mapping = {role: role for role in roles if role in self.party}
        remaining = [role for role in slots if role not in mapping]
        for old, new in zip(plan.party, slots):
            if old in roles and old not in mapping and new in remaining:
                mapping[old] = new
                remaining.remove(new)
        # Older plans have no saved slots. Only their missing characters need
        # the original first-appearance fallback.
        for role in (*plan.party, *roles):
            if role in roles and role not in mapping:
                mapping[role] = remaining.pop(0)

        def remap(steps):
            return tuple(replace(step, role=mapping[step.role]) for step in steps)

        end = plan.end
        if end.kind == "cooldown":
            end = replace(end, value=mapping[end.value])
        updated = replace(plan, steps=remap(plan.steps), loop=remap(plan.loop), end=end, party=slots)
        if (updated.steps, updated.loop, updated.end) != (plan.steps, plan.loop, plan.end):
            replacements = "、".join(
                f"{role_label(old, str(old))} → {role_label(new, str(new))}"
                for old, new in mapping.items() if old != new
            )
            if QMessageBox.question(
                dialog_parent(self), "确认替换动作序列中的角色",
                f"套用编队会覆盖当前动作序列或循环条件中的角色设置。\n{replacements}\n"
                "动作顺序和时间参数保留。确定继续吗？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            ) != QMessageBox.Yes:
                return
        self.populate(updated)
        changes = sum(old != new for old, new in mapping.items())
        self.info.setText(
            f"已替换 {changes} 名离队角色，请核对动作和结束条件后保存"
            if changes
            else "已更新编队槽位，原有动作和结束条件保持不变，保存后生效"
        )

    @staticmethod
    def initial_plan(slots):
        return rot.Plan((), (rot.Step(slots[0], "attack"),), rot.End("timer", 10), party=slots)

    def reset_draft(self):
        self.populate(self.initial_plan(self.applied_party) if self.applied_party else rot.DEFAULT)
        self.info.setText("已恢复初始动作 · 保存后生效")

    def include(self, ident):
        if ident not in self.roles:
            h = self.party.get(ident)
            self.roles[ident] = role_label(
                ident, f"{h.slot} 号位" if h else f"已存角色 {len(self.roles) + 1}"
            )
            self.loop_role.addItem(QIcon(avatar(ident)), self.roles[ident], ident)

    def populate(self, plan):
        self.applied_party = plan.party
        self.set_configured(True)
        with QSignalBlocker(self.loop_role):
            self.roles.clear()
            self.loop_role.clear()
            for ident in (*self.applied_party, *rot.required(plan)):
                self.include(ident)
        self.defend.setChecked(plan.defend)
        self.counter_time.setValue(plan.counter_time)
        self.auto_break.setChecked(plan.auto_break)
        self.break_time.setValue(plan.break_time)
        self.mount_mode.setCurrentIndex(self.mount_mode.findData(plan.mount_mode))
        self.main.populate(plan.steps)
        with QSignalBlocker(self.loop_role), QSignalBlocker(self.kind):
            self.loop_role.setCurrentIndex(self.loop_role.findData(plan.loop[0].role))
            self.kind.setCurrentIndex(self.kind.findData(plan.end.kind))
        self.loop_delay.setValue(plan.loop[0].switch_delay)
        self.loop_entry.setChecked(plan.loop[0].entry_only)
        self.loop.populate(plan.loop)
        if self.main.rows:
            self.main.selectRow(self.main.rows[0])
        self.sequence_scroll.verticalScrollBar().setValue(0)
        self.update_loop()
        if plan.end.kind == "timer":
            self.timer.setValue(plan.end.value)
        else:
            self.partner.setCurrentIndex(self.partner.findData(plan.end.value))
        self.update_save()

    def plan(self):
        kind = self.kind.currentData()
        value = self.timer.value() if kind == "timer" else self.partner.currentData()
        return rot.Plan(
            tuple(self.main.steps()),
            tuple(self.loop.steps()),
            rot.End(kind, value),
            self.defend.isChecked(),
            self.counter_time.value(),
            self.auto_break.isChecked(),
            self.applied_party,
            self.mount_mode.currentData(),
            self.break_time.value(),
        )

    def cut(self, index):
        message = (
            "切人不能单独删除。确定删除从此处开始的所有动作吗？循环动作也会删除，循环起点会保留。"
        )
        if (
            QMessageBox.question(
                dialog_parent(self),
                "删除后续动作",
                message,
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            == QMessageBox.Yes
        ):
            self.main.populate(self.main.steps()[:index], max(0, index - 1))
            self.loop.populate([])
            self.update_loop()
            self.info.setText("末尾循环需要至少一个动作。取消编辑可放弃本次改动。")

    def test_plan(self, *, defense_only=False):
        if self.test_handle is not None:
            self.stop_test()
            return
        try:
            if defense_only:
                self.test_handle = launch.start(
                    None,
                    defense_test=True,
                    counter_time=self.counter_time.value(),
                    auto_break=self.auto_break.isChecked(),
                    break_time=self.break_time.value(),
                )
            else:
                rot.save(self.plan(), TEST_PLAN)
                self.test_handle = launch.start(None)
        except (OSError, ValueError, RuntimeError, pywintypes.error) as exc:
            if not defense_only:
                TEST_PLAN.unlink(missing_ok=True)
            self.info.setText("无法测试 · " + str(exc)[:55])
            return
        self.testing_defense = defense_only
        self.test_started.emit("格挡与闪避测试" if defense_only else "战斗方案测试")
        self.library.setEnabled(False)
        self.apply_button.setEnabled(False)
        self.defend.setEnabled(False)
        self.auto_break.setEnabled(False)
        self.break_time.setEnabled(False)
        self.counter_time.setEnabled(False)
        self.content.setEnabled(False)
        self.save_button.setEnabled(False)
        self.reset_button.setEnabled(False)
        self.test_button.setEnabled(not defense_only)
        self.defense_button.setEnabled(defense_only)
        active = self.defense_button if defense_only else self.test_button
        active.setText(f"停止测试 · {background.shortcut()}")
        active.setIcon(icon("stop", "#b04c38"))
        self.info.setText(
            f"请自行引敌 · 测试防御与反击，{background.shortcut()} 停止" if defense_only else "等待锁定"
        )
        self.monitor.start()

    def stop_test(self):
        launch.CANCEL.touch()
        self.info.setText("正在停止测试…")

    def reject(self):
        if self.test_handle is not None:
            self.stop_test()
            return
        try:
            self.display_book(rot.load_book(self.path))
            self.info.setText("已恢复保存的方案")
        except (OSError, ValueError) as exc:
            self.info.setText(str(exc))

    def check_test(self):
        if self.test_handle is None:
            return
        if (background.stop_pressed() if background.enabled
                else win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8000):
            self.stop_test()
        done = launch.finished(self.test_handle)
        if done or not launch.CANCEL.exists():
            line = launch.last_message()
            if line:
                self.info.setText(line.split("  ·  ", 1)[-1][:55])
                self.info.setToolTip(line)
        if done:
            self.monitor.stop()
            self.test_finished.emit(bool(win32process.GetExitCodeProcess(self.test_handle)))
            self.test_handle.Close()
            self.test_handle = None
            if not self.testing_defense:
                TEST_PLAN.unlink(missing_ok=True)
            self.testing_defense = False
            self.library.setEnabled(True)
            self.show_party()
            self.defend.setEnabled(True)
            self.auto_break.setEnabled(True)
            self.break_time.setEnabled(self.auto_break.isChecked())
            self.counter_time.setEnabled(self.defend.isChecked())
            self.defense_button.setText("测试格挡与闪避")
            self.defense_button.setIcon(icon("play"))
            self.test_button.setIcon(icon("play"))
            self.defense_button.setEnabled(True)
            self.test_button.setEnabled(True)
            self.content.setEnabled(True)
            self.reset_button.setEnabled(True)
            self.update_save()
            self.test_button.setText("测试当前方案")

    def commit(self, *, confirmed=False):
        if not self.configured or self.test_handle is not None:
            return False
        if (
            not confirmed
            and self.path.exists()
            and self.book.current is not None
            and self.draft() != self.baseline
            and not self.confirm_overwrite(self.book.active)
        ):
            return False
        if not self.persist(lambda: self.book.update(self.plan()), reload=False):
            return False
        self.baseline = self.plan()
        self.update_save()
        self.info.setText(f"已保存「{self.book.active}」 · 下次扫荡生效")
        return True
