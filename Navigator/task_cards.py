"""Per-family card choices for a scheduled, capture-only map pass."""

from PySide6.QtCore import QSize, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QWidget, QCheckBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

import catch_rules as rules
import route_book as book
from catch_page import SpecialBar, Switch, centered
from multi_check import CheckDrag
from icons import portrait
from model import FORMS
from theme import ComboBox, icon, sync_scroll_widgets


class CardChoice(ComboBox):
    def __init__(self, card, local=False):
        super().__init__()
        if local:
            self.addItem("跟随全局", None)
        for key, name in rules.CARDS.items():
            self.addItem(name + "星结卡", key)
        if card == rules.RAINBOW:
            self.setPlaceholderText("请重新选卡")
        self.setCurrentIndex(self.findData(card))

    def wheelEvent(self, event):
        event.ignore()


class TaskCards(QWidget):
    changed = Signal()

    def __init__(self, parent, families, config):
        super().__init__(parent)
        self.setStyleSheet("""
            QFrame#specialBar {background:#edf5ff;border:1px solid #cbdff8;border-radius:10px}
            QTableWidget::item {border-bottom:1px solid #edf3fb}
            QComboBox {padding:4px 22px 4px 8px}
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        scope = QLabel("<b>全图捕捉</b> · 从当前地图开始，依次捕捉两张地图中已发现的特殊奇波。同族共用选卡设置。捕捉 BOSS 需开启「自动捕捉」中的全局开关。")
        scope.setObjectName("taskMeta")
        scope.setWordWrap(True)
        layout.addWidget(scope)
        self.auto = Switch("抓任意特殊奇波")
        bar = SpecialBar(self.auto)
        top = QHBoxLayout(bar)
        top.setContentsMargins(14, 12, 14, 12)
        copy = QVBoxLayout()
        copy.addWidget(QLabel("<b>抓任意特殊奇波</b>"))
        copy.addWidget(QLabel("开启后使用最高级常规卡。勾选「幻彩抓闪光」的种族仍用幻彩卡捕捉纯闪光。"))
        top.addLayout(copy, 1)
        top.addWidget(self.auto)
        layout.addWidget(bar)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索种族或进化形态")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search"), QLineEdit.LeadingPosition)
        controls.addWidget(self.search, 1)
        controls.addWidget(QLabel("全局用卡"))
        self.default = CardChoice(config["card"])
        controls.addWidget(self.default)
        self.grid = QTableWidget(len(families), 3)
        self.grid.setHorizontalHeaderLabels(["奇波种族", "幻彩抓闪光", "种族用卡"])
        self.grid.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.grid.horizontalHeader().setSectionResizeMode(1, QHeaderView.Fixed)
        self.grid.setColumnWidth(1, 118)
        self.grid.verticalHeader().hide()
        self.grid.verticalHeader().setDefaultSectionSize(44)
        self.grid.setIconSize(QSize(36, 36))
        self.grid.setShowGrid(False)
        self.grid.setSelectionMode(QTableWidget.NoSelection)
        self.grid.setEditTriggers(QTableWidget.NoEditTriggers)
        self.grid.setVerticalScrollMode(QTableWidget.ScrollPerPixel)
        sync_scroll_widgets(self.grid)
        layout.addWidget(self.grid, 1)
        self.choices = {}
        self.rainbow = {}
        self.rainbow_drag = CheckDrag(self.grid)
        selected = set(config.get("rainbow_families", []))
        self.original = config["overrides"]
        for i, pet in enumerate(sorted(families, key=lambda p: (FORMS[p]["dex"], p))):
            name = book.title(pet, book.FAMILY)
            chain = FORMS[pet]["chain"]
            item = QTableWidgetItem(QIcon(QPixmap.fromImage(portrait(pet))), name)
            item.setToolTip(" → ".join(FORMS[p]["name"] for p in chain))
            self.grid.setItem(i, 0, item)
            cards = {self.original.get(str(p)) for p in chain}
            choice = CardChoice(next(iter(cards)) if len(cards) == 1 else None, True)
            if len(cards) > 1:
                # A legacy task can assign different cards to members of one family.
                choice.addItem("保留原有分配", "legacy")
                choice.setCurrentIndex(choice.count() - 1)
            choice.setAccessibleName(name + "用卡")
            self.choices[pet] = choice
            self.grid.setCellWidget(i, 2, choice)
            check = QCheckBox()
            check.setAccessibleName(name + "幻彩抓闪光")
            check.setToolTip(f"{name}的纯闪光只用幻彩卡，缺卡暂停。闪光异色、闪光星彩按原设置用卡。")
            check.setChecked(pet in selected)
            check.toggled.connect(lambda: self.changed.emit())
            self.rainbow[pet] = check
            cell = centered(check)
            self.grid.setCellWidget(i, 1, cell)
            self.rainbow_drag.add(check, cell, pet)
            self.auto.toggled.connect(choice.setDisabled)
        self.search.textChanged.connect(self.filter)
        note = QLabel("沿已有路径逐站捕捉，连续站点直接走，换段时传送到下一段起点。只捕捉、不战斗，指定卡用完时停止。")
        note.setObjectName("hint")
        note.setWordWrap(True)
        layout.addWidget(note)
        self.auto.toggled.connect(self.default.setDisabled)
        self.auto.setChecked(config["auto"])
        self.auto.toggled.connect(lambda: self.changed.emit())
        for choice in (self.default, *self.choices.values()):
            choice.currentIndexChanged.connect(lambda: self.changed.emit())

    def filter(self, query):
        for i in range(self.grid.rowCount()):
            item = self.grid.item(i, 0)
            self.grid.setRowHidden(i, query.strip() not in (item.text() + " " + item.toolTip()))

    def config(self):
        # Keep the saved task compatible with the actor-based capture runner.
        overrides = self.original.copy()
        for family, choice in self.choices.items():
            card = choice.currentData()
            if card == "legacy":
                continue
            for pet in FORMS[family]["chain"]:
                if card is None:
                    overrides.pop(str(pet), None)
                else:
                    overrides[str(pet)] = card
        return {
            "auto": self.auto.isChecked(),
            "rainbow_families": sorted(p for p, box in self.rainbow.items() if box.isChecked()),
            "card": self.default.currentData(),
            "overrides": overrides,
        }
