"""Sweep capture rules, target selection and live Starlink card inventory."""

from dataclasses import replace
from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QIcon,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import catch_rules as rules
from dialog_style import dialog_parent
from icons import portrait
from model import FORMS, RARITIES, RARITY_ORDER
from multi_check import CheckDrag
from theme import icon, sync_scroll_widgets

TARGET_GROUPS = {"普通": (0,), "特殊": tuple(k for k in RARITY_ORDER if k != 0)}
SPECIAL_LABELS = "、".join(RARITIES[k] for k in TARGET_GROUPS["特殊"])


def target_groups(targets):
    return tuple(dict.fromkeys((pet, "特殊" if rarity else "普通") for pet, rarity in targets))


def expanded_targets(groups):
    # Live matching and the pure-shiny card preference need exact rarity codes.
    return tuple((pet, rarity) for pet, group in groups for rarity in TARGET_GROUPS[group])


STYLE = """
QFrame#capturePanel, QFrame#specialBar {
    background:white; border:1px solid #cddff1; border-radius:14px;
}
QFrame#specialBar {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #ffffff,stop:1 #f4f9ff);
}
QFrame#specialBar[active="true"] {
    background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #f6faff,stop:1 #dfedff);
    border-color:#97bdf6;
}
QDialog {background:white}
QLabel, QCheckBox, QTableWidget, QPushButton, QLineEdit {
    font:13px 'Microsoft YaHei UI'; color:#183453;
}
QLabel {background:transparent;border:none}
QLabel#captureTitle {font-size:17px;font-weight:bold}
QLabel#captureHint {color:#58728e}
QLabel#captureStrong, QCheckBox#specialCheck {font-size:14px;font-weight:bold}
QLabel#captureSub {color:#58728e;font-size:12px}
QLabel#captureInfo {color:#2462ce;font-weight:bold}
QLabel#captureNote {color:#b04c38}
QLabel#captureBadge {color:#174fa9;background:#dfedff;border-radius:7px;padding:4px 8px;font-size:12px}
QLabel#captureGood {color:#087963;font-weight:bold}
QLabel#stockCount {font:bold 16px 'Segoe UI';color:#183453}
QLabel#stockCount[empty="true"] {color:#b04c38}
QFrame#stockLine {border:1px solid transparent;border-radius:9px;}
QFrame#stockLine[preferred="true"] {background:#f0f6ff;border:1px solid #c9dcfb}
QFrame#stockLine:hover {background:#f6f9ff}
QPushButton {background:#e9f2ff;padding:8px 12px;border:none;border-radius:8px;color:#224e88;font-weight:bold}
QPushButton:hover, QPushButton:focus {background:#dceaff}
QPushButton:checked {background:#dfedff;color:#174fa9}
QPushButton#primary {background:#2462ce;color:white}
QPushButton#primary:hover,QPushButton#primary:focus {background:#184faa}
QPushButton:disabled,QPushButton#primary:disabled {background:#eef3f8;color:#8398b0}
QPushButton#capturePick, QFrame#capturePreview {background:#f5f9ff;border:1px solid #e3edf8;border-radius:8px;padding:0}
QPushButton#capturePick:hover,QPushButton#capturePick:focus {background:#eaf3ff;border-color:#98bdf2}
QPushButton#capturePick:pressed {background:#dfedff}
QPushButton#captureRemove {color:#b04c38;background:transparent;padding:7px}
QPushButton#captureRemove:hover,QPushButton#captureRemove:focus {background:#ffefeb}
QLineEdit{background:white;border:1px solid #cddff1;border-radius:8px;padding:8px;
    placeholder-text-color:#647f99;selection-background-color:#2462ce;selection-color:white}
QLineEdit:focus{border-color:#2462ce}
QTableWidget {border:0;background:white;outline:0;gridline-color:transparent}
QTableWidget::item {border:none;border-bottom:1px solid #f0f4fa;padding-left:4px}
QTableWidget::item:hover {background:#f0f6ff}
QHeaderView::section {border:none;background:#eff5fd;color:#466686;font-weight:bold;padding:8px 2px}
QCheckBox:disabled {color:#8095af}
QCheckBox#captureCard {spacing:12px;border-radius:8px;padding:4px 10px;border:1px solid #e3edf8;background:white}
QCheckBox#captureCard:checked {background:#edf5ff;color:#174fa9;border-color:#c4dbfc}
QCheckBox#captureCard:hover, QCheckBox#captureCard:focus {border-color:#8db8f6}
QWidget#captureCell[active="true"] {background:#edf5ff}
QWidget#captureCell:hover {background:#dfedff}
"""

# Original thumbnail palette, in gameplay grade order (IDs are non-monotonic).
GRADE_COLORS = dict(
    zip(
        rules.NAMES,
        (
            "#6887a2",
            "#22a17d",
            "#1baeba",
            "#3674db",
            "#7354d6",
            "#b051c5",
            "#ec6597",
            "#ed8947",
            "#dcaa34",
            "#6ac5f6",
        ),
        strict=True,
    )
)


@lru_cache(maxsize=10)
def card_image(card):
    """Small, scalable card backs with a four-point compass ornament."""
    image = QPixmap(96, 96)
    image.fill(Qt.transparent)
    with QPainter(image) as p:
        p.setRenderHint(QPainter.Antialiasing)
        p.translate(48, 48)
        p.rotate(14)
        base = QColor(GRADE_COLORS[card])
        paint = QLinearGradient(-27, -36, 26, 36)
        paint.setColorAt(0, base.lighter(150))
        paint.setColorAt(0.49, base)
        paint.setColorAt(1, base.darker(150))
        if card == rules.RAINBOW:
            paint.setColorAt(0.2, QColor("#51dcca"))
            paint.setColorAt(0.48, QColor("#79a5ff"))
            paint.setColorAt(0.75, QColor("#e982ea"))
            paint.setColorAt(1, QColor("#efad66"))
        p.setPen(QPen(base.darker(140), 3))
        p.setBrush(paint)
        p.drawRoundedRect(QRectF(-27, -37, 54, 74), 6, 6)
        p.setPen(QPen(QColor("#ffefc5"), 2))
        p.drawRoundedRect(QRectF(-22, -32, 44, 64), 3, 3)
        p.setBrush(base.darker(124))
        p.drawEllipse(QPointF(0, 0), 16, 16)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#fff7d4"))
        star = [(0, -26), (5, -5), (20, 0), (5, 5), (0, 26), (-5, 5), (-20, 0), (-5, -5)]
        p.drawPolygon(QPolygonF([QPointF(x, y) for x, y in star]))
        for x in (-15, 15):
            for y in (-25, 25):
                p.drawEllipse(QPointF(x, y), 2.3, 2.3)
    image.setDevicePixelRatio(3)
    return image


def avatars(ids, size=40, *, width=0):
    portraits = [portrait(k) for k in ids if k in FORMS]
    stride = size * 4 // 5
    used = size + max(0, len(portraits) - 1) * stride
    width = max(width, used)
    pix = QPixmap(width * 2, size * 2)
    pix.fill(Qt.transparent)
    with QPainter(pix) as p:
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        for j, image in enumerate(portraits):
            p.drawImage(QRectF(width - used + j * stride * 2, 0, size * 2, size * 2), image)
    pix.setDevicePixelRatio(2)
    return pix


def set_flag(widget, key, on):
    if widget.property(key) != on:
        widget.setProperty(key, on)
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()


def label(text, style="captureHint"):
    obj = QLabel(text)
    obj.setObjectName(style)
    return obj


def picture(pixmap):
    obj = QLabel()
    obj.setPixmap(pixmap)
    return obj


def button(text, fun, style="select", glyph=None):
    obj = QPushButton(text)
    obj.setObjectName(style)
    obj.setCursor(Qt.PointingHandCursor)
    obj.setAutoDefault(False)
    if glyph:
        obj.setIcon(icon(glyph, "#fff" if style == "primary" else "#315b88"))
    obj.clicked.connect(fun)
    return obj


def table(headings):
    obj = QTableWidget(0, len(headings))
    sync_scroll_widgets(obj)
    obj.setHorizontalHeaderLabels(headings)
    obj.verticalHeader().hide()
    obj.setSelectionMode(QAbstractItemView.NoSelection)
    obj.setEditTriggers(QAbstractItemView.NoEditTriggers)
    obj.setShowGrid(False)
    obj.setFocusPolicy(Qt.NoFocus)
    return obj


def centered(box, *, check=False, fill=False):
    w = QWidget()
    row = QHBoxLayout(w)
    row.setContentsMargins(4, 5, 4, 5)
    if fill:
        row.addWidget(box)
    else:
        row.addWidget(box, 0, Qt.AlignCenter)
    if check:
        w.setObjectName("captureCell")
        w.setAttribute(Qt.WA_StyledBackground)
        set_flag(w, "active", box.isChecked())
        box.toggled.connect(lambda on: set_flag(w, "active", on))
    return w


def footer(dialog, layout, status):
    actions = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    ok = actions.button(QDialogButtonBox.Ok)
    ok.setText("确定")
    ok.setObjectName("primary")
    ok.setIcon(icon("check", "#ffffff", 16))
    ok.setDefault(True)
    actions.button(QDialogButtonBox.Cancel).setText("取消")
    for item in actions.buttons():
        item.setCursor(Qt.PointingHandCursor)
    actions.accepted.connect(dialog.accept)
    actions.rejected.connect(dialog.reject)
    row = QHBoxLayout()
    row.addWidget(status, 1)
    row.addWidget(actions)
    layout.addLayout(row)


class Targets(QDialog):
    def __init__(self, parent, selected, name=""):
        super().__init__(dialog_parent(parent))
        self.setStyleSheet(STYLE)
        self.setWindowTitle("选择捕捉目标")
        area = self.screen().availableGeometry()
        self.resize(min(620, area.width() - 32), min(608, area.height() - 64))
        box = QVBoxLayout(self)
        box.setContentsMargins(18, 16, 18, 16)
        box.setSpacing(12)
        name_row = QHBoxLayout()
        name_row.addWidget(label("规则名称", "captureStrong"))
        self.rule_name = QLineEdit(name)
        self.rule_name.setAccessibleName("规则名称")
        self.rule_name.setPlaceholderText("选填，留空时按捕捉目标显示")
        self.rule_name.setClearButtonEnabled(True)
        name_row.addWidget(self.rule_name, 1)
        box.addLayout(name_row)
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索种族或任一进化形态")
        self.search.addAction(icon("search"), QLineEdit.LeadingPosition)
        bar.addWidget(self.search, 1)
        self.only_selected = button("只看已选", self.filter_rows)
        self.only_selected.setCheckable(True)
        bar.addWidget(self.only_selected)
        bar.addWidget(button("清空选择", self.clear))
        box.addLayout(bar)
        hint = label(f"特殊包含{SPECIAL_LABELS}。\n可拖动连续勾选，点击列名可批量切换当前列表。")
        hint.setWordWrap(True)
        box.addWidget(hint)
        groups = set(target_groups(selected))
        if set(expanded_targets(groups)) != set(selected):
            warning = label("旧规则只选了部分特殊类型。确认目标后，所选「特殊」将包含全部非普通类型。", "captureNote")
            warning.setWordWrap(True)
            box.addWidget(warning)
        self.grid = table(["奇波种族", *TARGET_GROUPS])
        header = self.grid.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.setSectionResizeMode(0, QHeaderView.Fixed)
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self.toggle_column)
        for col, group in enumerate(TARGET_GROUPS, 1):
            self.grid.horizontalHeaderItem(col).setToolTip(
                "选择或取消当前列表中的" + group + "奇波"
            )
        self.grid.setColumnWidth(0, 222)
        self.grid.setIconSize(QSize(92, 36))
        box.addWidget(self.grid, 1)
        self.no_results = label("没有符合条件的种族，试试其他名称或取消「只看已选」。")
        self.no_results.setAlignment(Qt.AlignCenter)
        box.addWidget(self.no_results, 1)
        self.checks = {}
        self.drag = CheckDrag(self.grid, lambda *_: self.filter_rows())
        self.names = []
        self.families = sorted(
            rules.FAMILIES, key=lambda p: (not any(k == p for k, _ in selected), FORMS[p]["dex"], p)
        )
        self.grid.setRowCount(len(self.families))
        for i, p in enumerate(self.families):
            name = rules.FAMILIES[p]
            chain = " → ".join(FORMS[k]["name"] for k in FORMS[p]["chain"] if k in FORMS)
            self.names.append(name + " " + chain)
            title = QTableWidgetItem(QIcon(avatars(FORMS[p]["chain"], 36, width=92)), name)
            title.setToolTip(chain)
            self.grid.setItem(i, 0, title)
            self.grid.setRowHeight(i, 50)
            for j, group in enumerate(TARGET_GROUPS, 1):
                cell = QCheckBox()
                tip = group + name
                cell.setAccessibleName(tip)
                cell.setToolTip(tip)
                cell.setChecked((p, group) in groups)
                self.checks[p, group] = cell
                self.grid.setCellWidget(i, j, centered(cell, check=True))
                self.drag.add(cell, self.grid.cellWidget(i, j))
                cell.toggled.connect(self.update_count)
                cell.clicked.connect(self.filter_rows)
        self.search.textChanged.connect(self.filter_rows)
        self.count = label("", "captureInfo")
        self.update_count()
        self.filter_rows()
        footer(self, box, self.count)
        self.search.setFocus()

    def toggle_column(self, column):
        if not column:
            return
        group = self.grid.horizontalHeaderItem(column).text()
        cells = [
            self.checks[p, group]
            for i, p in enumerate(self.families)
            if not self.grid.isRowHidden(i)
        ]
        value = not all(c.isChecked() for c in cells)
        for c in cells:
            c.setChecked(value)
        self.filter_rows()

    def clear(self):
        for c in self.checks.values():
            c.setChecked(False)
        self.filter_rows()

    def update_count(self):
        chosen = [key for key, cell in self.checks.items() if cell.isChecked()]
        self.count.setText(f"已选 {len({p for p, _ in chosen})} 个种族 · {len(chosen)} 项")

    def filter_rows(self):
        keyword = self.search.text().strip()
        show_selected = self.only_selected.isChecked()
        selected = {p for p, _ in self.selected()}
        visible = 0
        for i, n in enumerate(self.names):
            hide = keyword not in n or (show_selected and self.families[i] not in selected)
            self.grid.setRowHidden(i, hide)
            visible += int(not hide)
        self.grid.setVisible(visible > 0)
        self.no_results.setVisible(not visible)

    def selected(self):
        return expanded_targets(key for key, cell in self.checks.items() if cell.isChecked())


class Cards(QDialog):
    def __init__(self, parent, selected):
        super().__init__(dialog_parent(parent))
        self.setStyleSheet(STYLE)
        self.setWindowTitle("选择星结卡")
        self.setMinimumWidth(440)
        box = QVBoxLayout(self)
        box.setContentsMargins(18, 16, 18, 16)
        height = self.screen().availableGeometry().height()
        compact = height < 610
        box.setSpacing(3 if compact else 6)
        bar = QHBoxLayout()
        bar.addWidget(label("常规星结卡", "captureTitle"))
        bar.addStretch()
        bar.addWidget(button("全选", lambda: self.select_all(rules.CARDS)))
        stocked = button(
            "仅选有库存", lambda: self.select_all(k for k in rules.CARDS if parent.stock.get(k, 0))
        )
        stocked.setEnabled(bool(parent.stock))
        bar.addWidget(stocked)
        bar.addWidget(button("清空", lambda: self.select_all(())))
        box.addLayout(bar)
        box.addWidget(label("从上到下依次使用，按住左键拖动可连续选择。"))
        # Keep the actions visible even on short, high-DPI desktops.
        rows = box
        if height < 520:
            scroll = QScrollArea()
            scroll.setFrameShape(QFrame.NoFrame)
            scroll.setWidgetResizable(True)
            panel = QWidget()
            panel.setStyleSheet("QWidget#cardList {background:white}")
            panel.setObjectName("cardList")
            rows = QVBoxLayout(panel)
            rows.setContentsMargins(0, 0, 0, 0)
            rows.setSpacing(box.spacing())
            scroll.setWidget(panel)
            box.addWidget(scroll, 1)
            self.resize(440, height - 64)
        self.checks = {}
        self.drag = CheckDrag(self)
        self.count = label("", "captureInfo")
        for k, name in rules.CARDS.items():
            c = QCheckBox(name + "的星结卡")
            c.setObjectName("captureCard")
            c.setIcon(QIcon(card_image(k)))
            icon_size = 22 if compact else 28
            c.setIconSize(QSize(icon_size, icon_size))
            c.setChecked(k in selected)
            n = parent.stock.get(k)
            c.setAccessibleName(f"{name}的星结卡，库存{n if n is not None else '未知'}")
            inner = QHBoxLayout(c)
            inner.setContentsMargins(0, 0, 12, 0)
            inner.addStretch()
            count = label(
                f"库存  {n if n is not None else '—'}", "captureNote" if n == 0 else "captureHint"
            )
            count.setAttribute(Qt.WA_TransparentForMouseEvents)
            inner.addWidget(count)
            self.checks[k] = c
            rows.addWidget(c)
            self.drag.add(c)
            c.toggled.connect(self.update_count)
        box.addWidget(
            label(
                "全局捕捉已开启。单项常规卡用于普通奇波，任务选中的规则按此处选卡。"
                if parent.any_special
                else "勾选「幻彩抓闪光」后，纯闪光只用幻彩卡，缺卡按 Esc 暂停。"
            )
        )
        self.update_count()
        footer(self, box, self.count)

    def select_all(self, keys):
        selected = set(keys)
        for k, c in self.checks.items():
            c.setChecked(k in selected)

    def update_count(self):
        self.count.setText(f"已选 {len(self.selected())} 种")

    def selected(self):
        return tuple(k for k, c in self.checks.items() if c.isChecked())


class SpecialBar(QFrame):
    """Forward clicks on the title, description or blank space to the switch."""

    def __init__(self, switch):
        super().__init__()
        self.switch = switch
        self.setObjectName("specialBar")

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.switch.click()
            event.accept()
        else:
            super().mouseReleaseEvent(event)


class Switch(QCheckBox):
    """A switch still participates in CheckDrag and keyboard input."""

    def __init__(self, name):
        super().__init__()
        self.setAccessibleName(name)
        self.setFixedSize(40, 24)
        self.setCursor(Qt.PointingHandCursor)

    def hitButton(self, point):
        return self.rect().contains(point)

    def paintEvent(self, event):
        with QPainter(self) as p:
            p.setRenderHint(QPainter.Antialiasing)
            color = "#2462ce" if self.isChecked() else "#94abc4"
            if not self.isEnabled():
                color = "#d7e1ed"
            elif self.underMouse():
                color = "#184faa" if self.isChecked() else "#6585a8"
            p.setPen(QPen(QColor("#184faa"), 1) if self.hasFocus() else Qt.NoPen)
            p.setBrush(QColor(color))
            p.drawRoundedRect(QRectF(1, 1, 38, 22), 11, 11)
            p.setPen(Qt.NoPen)
            p.setBrush(Qt.white)
            p.drawEllipse(QPointF(28 if self.isChecked() else 12, 12), 8, 8)


class PickLabel(QLabel):
    def __init__(self, text, style):
        super().__init__(text)
        self.setObjectName(style)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)

    def paintEvent(self, event):
        rect = self.contentsRect()
        text = self.fontMetrics().elidedText(self.text(), Qt.ElideRight, rect.width())
        with QPainter(self) as painter:
            painter.setPen(self.palette().windowText().color())
            painter.drawText(rect, self.alignment(), text)


def pick_button(title, detail, graphic, tooltip, slot):
    if slot is None:
        btn = QFrame()
        btn.setObjectName("capturePreview")
    else:
        btn = button("", slot, "capturePick")
    btn.setToolTip(tooltip)
    btn.setAccessibleName(tooltip.replace("\n", "，"))
    btn.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
    row = QHBoxLayout(btn)
    row.setContentsMargins(8, 4, 9, 4)
    row.setSpacing(7)
    row.addWidget(picture(graphic))
    lines = QVBoxLayout()
    lines.setSpacing(2)
    lines.addWidget(PickLabel(title, "captureStrong"))
    lines.addWidget(PickLabel(detail, "captureSub"))
    row.addLayout(lines, 1)
    if slot is not None:
        row.addWidget(picture(icon("edit", "#587ca9", 15).pixmap(15, 15)))
    for child in btn.findChildren(QLabel):
        child.setAttribute(Qt.WA_TransparentForMouseEvents)
    return centered(btn, fill=True)


def target_cell(rule, slot):
    if not rule.targets:
        return pick_button(
            rule.name or ("未命名规则" if slot is None else "选择种族"),
            "尚未设置目标" if slot is None else "点击选择目标",
            icon("target", size=29).pixmap(29, 29),
            (rule.name + "\n" if rule.name else "") + ("尚未设置目标" if slot is None else "编辑规则名称和捕捉目标"),
            slot,
        )
    families = list(dict.fromkeys(k for k, _ in rule.targets))
    groups = target_groups(rule.targets)
    names = "\n".join(group + rules.FAMILIES[p] for p, group in groups)
    title = rules.FAMILIES[families[0]] if len(families) == 1 else f"{len(families)} 个种族"
    kinds = {group for _, group in groups}
    detail = "+".join(group for group in TARGET_GROUPS if group in kinds)
    if len(groups) != len(families) * len(kinds):
        detail = f"混选 {len(groups)} 项"
    if set(expanded_targets(groups)) != set(rule.targets):
        detail = "旧规则 · 部分特殊"
        names = "\n".join(rules.target_name(v) for v in rule.targets)
    if rule.name:
        names = rule.name + "\n" + names
        prefix = title if len(families) == 1 else f"{len(families)}族"
        title, detail = rule.name, prefix + " · " + detail
    image = avatars(families[:2] if rule.name else families[:3], 32 if len(families) > 1 else 42)
    return pick_button(title, detail, image, names, slot)


def card_cell(rule, stock, any_special, slot):
    chosen = [k for k in rules.CARDS if k in rule.cards]
    card = next((k for k in chosen if stock.get(k)), None)
    tooltip = " → ".join(rules.CARDS[k] for k in chosen)
    kinds = {kind for _, kind in rule.targets}
    protect_shiny = rules.SHINY in kinds and rule.rainbow
    if any_special and kinds and 0 not in kinds and not (protect_shiny and kinds == {rules.SHINY}):
        best = rules.best_card(stock)
        detail = f"先用{rules.CARDS[best]}卡" if best else "缺少常规卡" if stock else "等待库存"
        graphic = card_image(best) if best else icon("star", size=25).pixmap(25, 25)
        return pick_button(
            "纯闪光用幻彩卡" if protect_shiny else "跟随全局设置",
            ("其他特殊 · " if protect_shiny else "") + detail, graphic, "原选卡顺序 · " + (tooltip or "未选择"), slot
        )
    if protect_shiny and kinds == {rules.SHINY}:
        return pick_button(
            "仅用幻彩卡",
            "缺卡按 Esc 暂停",
            card_image(rules.RAINBOW),
            "纯闪光只用幻彩卡，缺卡按 Esc 暂停游戏。" + ("" if slot is None else "点击可配置其他目标使用的常规卡。"),
            slot,
        )
    if not chosen:
        if slot is None:
            return pick_button("未选常规卡", "暂无常规卡", icon("star", size=25).pixmap(25, 25),
                               "请在自动捕捉中配置星结卡", None)
        return pick_button(
            "选择星结卡", "暂无常规卡", icon("plus", size=25).pixmap(25, 25), "选择常规星结卡", slot
        )
    title = (
        "全部常规卡"
        if len(chosen) == len(rules.CARDS)
        else " → ".join(rules.CARDS[k] for k in chosen[:2])
    )
    if 2 < len(chosen) < len(rules.CARDS):
        title = f"已选 {len(chosen)} 种卡"
    detail = f"先用{rules.CARDS[card]}卡" if card else "所选卡已用完" if stock else "等待库存"
    if slot is None and protect_shiny and 0 not in kinds:
        return pick_button("纯闪光用幻彩卡", "其他特殊 · " + detail, card_image(card or chosen[0]),
                           "纯闪光只用幻彩卡，其他特殊按下列顺序用卡\n" + tooltip, None)
    if any_special and kinds - {0}:
        detail = "仅普通奇波使用"
    elif protect_shiny:
        detail = "仅其他目标使用"
        tooltip = "纯闪光只用幻彩卡，缺卡按 Esc 暂停游戏。\n其他目标使用 " + tooltip
    return pick_button(title, detail, card_image(card or chosen[0]), tooltip, slot)


def rainbow_cell(rule, stock, index, *, read_only=False):
    """Pure shiny protection stays selectable even when every card is depleted."""
    box = QCheckBox()
    box.setAccessibleName(f"第 {index + 1} 项使用幻彩卡抓闪光")
    box.setChecked(rule.rainbow)
    shiny = any(k == rules.SHINY for _, k in rule.targets)
    box.setEnabled(not read_only and (rule.rainbow or shiny))
    if read_only:
        box.setFocusPolicy(Qt.NoFocus)
        box.setStyleSheet("QCheckBox::indicator:disabled {background:white;border-color:#9db6d2}"
                          "QCheckBox::indicator:checked:disabled {background:#2462ce;border-color:#2462ce}")
    if not shiny:
        text, tip = ("不适用" if read_only else "先选特殊"), "幻彩卡仅用于纯闪光。"
    else:
        count = stock.get(rules.RAINBOW)
        text = "等待库存" if count is None else f"剩余 {count} 张"
        if count == 0:
            text = "缺卡按 Esc 暂停" if rule.rainbow else ("剩余 0 张" if read_only else "0 张 · 可预选")
        tip = "启用本规则后，纯闪光优先于全局设置，只用幻彩卡，缺卡按 Esc 暂停。其他特殊仍用常规卡。"
    cell = QWidget()
    layout = QVBoxLayout(cell)
    layout.setContentsMargins(2, 4, 2, 4)
    layout.setSpacing(3)
    layout.setAlignment(Qt.AlignCenter)
    layout.addWidget(box, 0, Qt.AlignCenter)
    hint = label(text, "captureSub")
    hint.setAttribute(Qt.WA_TransparentForMouseEvents)
    layout.addWidget(hint, 0, Qt.AlignCenter)
    cell.setToolTip(tip)
    box.setToolTip(tip)
    return cell, box


class TaskRulePicker(QDialog):
    """Select references only. Editing or enabling global rows stays on CatchPage."""

    def __init__(self, parent, available, selected, *, stock_source=None):
        super().__init__(dialog_parent(parent))
        self.setStyleSheet(STYLE)
        self.setWindowTitle("应用捕捉规则")
        area = self.screen().availableGeometry()
        height = max(300, min(640, 190 + 72 * len(available)))
        self.resize(min(1060, area.width() - 32), min(height, area.height() - 64))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 16)
        layout.setSpacing(12)
        layout.addWidget(label("应用捕捉规则", "captureTitle"))
        help_text = label("勾选的规则只对本任务的扫荡目标优先生效，全局未开启也可选。其他奇波仍按全局设置处理。「特殊奇波捕捉」单独寻路和用卡。")
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        self.available = available
        self.checks = {}
        self.grid = table(["应用", "规则名称与目标", "星结卡优先级", "幻彩抓闪光", "全局状态"])
        layout.addWidget(self.grid, 1)
        self.grid.verticalHeader().setDefaultSectionSize(72)
        header = self.grid.horizontalHeader()
        for i in (1, 2):
            header.setSectionResizeMode(i, QHeaderView.Stretch)
        for i, width in ((0, 54), (3, 116), (4, 84)):
            header.setSectionResizeMode(i, QHeaderView.Fixed)
            self.grid.setColumnWidth(i, width)
        for i, rule in enumerate(available):
            self.grid.insertRow(i)
            box = QCheckBox()
            box.setAccessibleName(rule.name or f"规则 {i + 1}")
            box.setChecked(rule.uid in selected)
            self.checks[rule.uid] = box
            self.grid.setCellWidget(i, 0, centered(box, check=True))
            self.grid.setCellWidget(i, 1, target_cell(rule, None))
            state = label("已开启" if rule.enabled else "未开启", "captureGood" if rule.enabled else "captureHint")
            self.grid.setCellWidget(i, 4, centered(state))
            box.toggled.connect(self.update_count)
        self.stock_source = stock_source
        self.stock = None
        self.refresh_stock()
        if stock_source and available:
            timer = QTimer(self)
            timer.timeout.connect(self.refresh_stock)
            timer.start(500)
        self.grid.setVisible(bool(available))
        if not available:
            empty = label("请先在「自动捕捉」中创建捕捉规则，无需开启。")
            empty.setAlignment(Qt.AlignCenter)
            layout.addWidget(empty, 1)
        if set(selected) - self.checks.keys():
            layout.addWidget(label("部分规则已删除或不在本机，确定后将移除失效的引用。", "captureNote"))
        self.status = label("")
        self.status.setWordWrap(True)
        footer(self, layout, self.status)
        self.update_count()

    def refresh_stock(self):
        stock = self.stock_source() if self.stock_source else {}
        if self.stock == stock:
            return
        self.stock = stock.copy()
        for i, rule in enumerate(self.available):
            # Selected task rows have their own priority even when global specials are on.
            self.grid.setCellWidget(i, 2, card_cell(rule, self.stock, False, None))
            cell, _ = rainbow_cell(rule, self.stock, i, read_only=True)
            self.grid.setCellWidget(i, 3, cell)

    def selected(self):
        return [uid for uid, check in self.checks.items() if check.isChecked()]

    def update_count(self):
        self.status.setText(f"本任务已选 {len(self.selected())} 条" if self.selected() else "仅使用全局设置")

    def accept(self):
        try:
            rules.for_task(self.available, self.selected())
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        super().accept()


class CatchPage(QWidget):
    def __init__(self, parent=None, path=rules.FILE):
        super().__init__(parent)
        self.setObjectName("catchPage")
        self.setStyleSheet(STYLE)
        self.path = path
        self.stock = {}
        self.removed = None
        panes = QHBoxLayout(self)
        panes.setContentsMargins(0, 0, 0, 0)
        panes.setSpacing(12)
        main = QVBoxLayout()
        main.setSpacing(12)
        panes.addLayout(main, 4)
        scope = label("<b>自动捕捉适用于奇波、BOSS 和宝箱扫荡。</b> 勾选宝箱怪后，匹配的宝箱会保持骑乘，开箱后捕捉。全图捕捉请在「定时任务」中添加「特殊奇波捕捉」。")
        scope.setWordWrap(True)
        main.addWidget(scope)
        self.special_check = Switch("抓任意特殊奇波")
        self.special_bar = SpecialBar(self.special_check)
        row = QHBoxLayout(self.special_bar)
        row.setContentsMargins(16, 14, 16, 14)
        row.setSpacing(12)
        row.addWidget(picture(icon("star", "#c99740", 29).pixmap(29, 29)))
        description = QVBoxLayout()
        description.setSpacing(4)
        description.addWidget(label("抓任意特殊奇波", "captureTitle"))
        subtitle = label("附近特殊奇波默认用最高级常规卡。已启用的「幻彩抓闪光」优先。")
        subtitle.setWordWrap(True)
        description.addWidget(subtitle)
        row.addLayout(description, 1)
        self.special_card = label("", "captureBadge")
        row.addWidget(self.special_card)
        self.special_check.setObjectName("specialCheck")
        self.special_check.clicked.connect(
            lambda checked: self.commit(self.items, any_special=checked)
        )
        row.addWidget(self.special_check)
        main.addWidget(self.special_bar)

        panel = QFrame()
        panel.setObjectName("capturePanel")
        main.addWidget(panel, 1)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(14, 14, 14, 12)
        layout.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(label("捕捉规则", "captureTitle"))
        self.boss_check = QCheckBox("捕捉 BOSS")
        self.boss_check.setToolTip("全局生效。仅在目标 BOSS 点位捕捉可捕捉的 BOSS，优先使用已配置规则，未配置时使用最高级常规卡。")
        self.boss_check.clicked.connect(lambda checked: self.commit(self.items, catch_boss=checked))
        head.addWidget(self.boss_check)
        head.addWidget(label("保护血量", "captureStrong"))
        self.protection_box = QSpinBox()
        self.protection_box.setRange(1, 100)
        self.protection_box.setSuffix("%")
        self.protection_box.setMinimumWidth(108)
        self.protection_box.setKeyboardTracking(False)
        self.protection_box.setToolTip("仅比较最后一管的剩余百分比。低于此值时只用循环位普攻或重击。")
        head.addWidget(self.protection_box)
        self.count = label("", "captureHint")
        head.addWidget(self.count)
        head.addStretch()
        self.undo_button = button("撤销删除", self.undo_remove)
        head.addWidget(self.undo_button)
        self.add_button = button("新建捕捉项", self.add, "primary", "plus")
        head.addWidget(self.add_button)
        layout.addLayout(head)

        self.grid = table(["规则名称与目标", "星结卡优先级", "幻彩抓闪光", "操作", "自动捕捉"])
        self.drag = CheckDrag(self.grid, self.apply_checks)
        h = self.grid.horizontalHeader()
        for i in (0, 1):
            h.setSectionResizeMode(i, QHeaderView.Stretch)
        for i, width in ((2, 116), (3, 56), (4, 84)):
            h.setSectionResizeMode(i, QHeaderView.Fixed)
            self.grid.setColumnWidth(i, width)
        self.grid.verticalHeader().setDefaultSectionSize(72)
        layout.addWidget(self.grid, 1)
        self.empty = QWidget()
        no_rules = QVBoxLayout(self.empty)
        no_rules.addStretch()
        no_rules.addWidget(picture(avatars([500002, 500518, 500001], 56)), 0, Qt.AlignCenter)
        no_rules.addWidget(label("暂无单独的捕捉规则", "captureStrong"), 0, Qt.AlignCenter)
        no_rules.addWidget(label("新建捕捉项，为不同种族和稀有度指定星结卡。"), 0, Qt.AlignCenter)
        no_rules.addStretch()
        layout.addWidget(self.empty, 1)

        self.status = label("", "captureNote")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        help_row = QHBoxLayout()
        help_row.addWidget(picture(icon("shield", "#58728e", 16).pixmap(16, 16)))
        hint = label(
            "BOSS 最后一管低于保护血量时仅用循环位普攻或重击。狂暴期间不投卡。",
            "captureSub",
        )
        hint.setToolTip(
            "最后一管之前按完整方案压血。单管 BOSS 从第一管开始判断保护血量。\n"
            "进入保护阶段禁用 Q、E、R 和破防，只用循环位普攻或重击。未配置这两种动作时使用普攻。\n"
            "达到该 BOSS 的捕捉线后停手瞄准。无法读取捕捉线时停止压血与投卡。\n"
            "狂暴期间不投卡。仅在狂暴中连续三次锁定失败后，暂停锁定，只格挡、闪避，不反击。\n"
            "捕捉时不反击。技能或狂暴禁捕时等待解除，已发出的技能仍可能造成伤害。\n"
            "单项的幻彩卡仅用于纯闪光，优先于「抓任意特殊奇波」。"
        )
        hint.setWordWrap(True)
        help_row.addWidget(hint, 1)
        layout.addLayout(help_row)
        self.build_stock(panes)
        self.error = ""
        try:
            saved = rules.load(path)
        except (OSError, ValueError) as exc:
            self.error = str(exc)
            saved = []
            self.add_button.setEnabled(False)
        self.catch_boss = getattr(saved, "catch_boss", False)
        self.any_special = getattr(saved, "any_special", False)
        self.items = list(saved)
        self.boss_protection = getattr(saved, "boss_protection", rules.DEFAULT_BOSS_PROTECTION)
        self.protection_box.setValue(self.boss_protection)
        self.protection_box.setEnabled(not self.error)
        self.protection_box.valueChanged.connect(self.save_protection)
        self.render()

    def save_protection(self, value):
        try:
            rules.save(self.items, self.path, any_special=self.any_special, boss_protection=value, catch_boss=self.catch_boss)
        except (OSError, ValueError) as exc:
            self.protection_box.blockSignals(True)
            self.protection_box.setValue(self.boss_protection)
            self.protection_box.blockSignals(False)
            self.render(str(exc))
            return
        self.boss_protection = value

    def set_frame(self, frame):
        cards = frame.cards if frame else {}
        if cards != self.stock:
            self.stock = cards.copy()
            if self.drag.last is None:
                self.render()

    def commit(self, items, note="", *, any_special=None, catch_boss=None):
        if catch_boss is None:
            catch_boss = self.catch_boss
        if any_special is None:
            any_special = self.any_special
        try:
            rules.save(items, self.path, any_special=any_special, boss_protection=self.boss_protection, catch_boss=catch_boss)
        except (OSError, ValueError) as exc:
            self.render(str(exc))
            return
        self.removed = None
        self.items = items
        self.catch_boss = catch_boss
        self.any_special = any_special
        self.render(note)
        return True

    def add(self):
        self.commit([*self.items, rules.Rule()])
        self.grid.scrollToBottom()

    def remove(self, i):
        before = self.items
        if self.commit(before[:i] + before[i + 1 :]):
            self.removed = before
            self.undo_button.show()

    def undo_remove(self):
        if self.removed is not None:
            self.commit(self.removed)

    def update_item(self, i, **changes):
        self.apply_updates([(i, changes)])

    def apply_checks(self, keys, checked):
        self.apply_updates([(i, {field: checked}) for i, field in keys])

    def apply_updates(self, updates):
        items = self.items.copy()
        note = ""
        for i, changes in updates:
            value = replace(items[i], **changes)
            reason = value.reason(self.stock, items[:i] + items[i + 1 :]) if value.enabled else ""
            if reason:
                note = note or reason
                value = replace(value, enabled=False)
            items[i] = value
        self.commit(items, note)

    def pick(self, i, kind):
        rule = self.items[i]
        dlg = Targets(self, rule.targets, rule.name) if kind == "targets" else Cards(self, rule.cards)
        if dlg.exec() == QDialog.Accepted:
            selected = dlg.selected()
            if kind == "targets":
                name = dlg.rule_name.text().strip()
                if set(selected) == set(rule.targets):
                    # Renaming works offline and must not revalidate card inventory.
                    if name != rule.name:
                        items = self.items.copy()
                        items[i] = replace(rule, name=name)
                        self.commit(items)
                else:
                    rainbow = rule.rainbow and any(k == rules.SHINY for _, k in selected)
                    self.update_item(i, targets=selected, name=name, rainbow=rainbow)
            else:
                self.update_item(i, cards=selected)
        dlg.deleteLater()

    def build_stock(self, panes):
        panel = QFrame()
        panel.setObjectName("capturePanel")
        panel.setMinimumWidth(214)
        panel.setMaximumWidth(306)
        panes.addWidget(panel, 1)
        counts = QVBoxLayout(panel)
        counts.setContentsMargins(14, 15, 14, 12)
        counts.setSpacing(3)
        head = QHBoxLayout()
        head.addWidget(label("星结卡库存", "captureTitle"))
        head.addStretch()
        self.stock_state = label("", "captureSub")
        head.addWidget(self.stock_state)
        counts.addLayout(head)
        counts.addSpacing(5)
        self.counts = {}
        self.stock_rows = {}
        self.priority_marks = {}
        for grade, (k, name) in enumerate(rules.NAMES.items(), 1):
            row = QFrame()
            row.setObjectName("stockLine")
            usage = "仅用于单独配置的纯闪光目标" if k == rules.RAINBOW else f"常规卡第 {grade} 级"
            row.setToolTip(f"{name}的星结卡 · {usage}")
            inner = QHBoxLayout(row)
            inner.setContentsMargins(6, 2, 10, 2)
            inner.setSpacing(6)
            inner.addWidget(picture(card_image(k)))
            inner.addWidget(label(name, "captureStrong"))
            mark = label("首选", "captureInfo")
            inner.addWidget(mark)
            inner.addStretch()
            number = label("", "stockCount")
            inner.addWidget(number)
            self.counts[k] = number
            self.priority_marks[k] = mark
            self.stock_rows[k] = row
            counts.addWidget(row, 1)

    def update_stock(self, card):
        self.stock_state.setText("已同步" if self.stock else "未连接")
        for k in rules.NAMES:
            n = self.stock.get(k)
            number = self.counts[k]
            number.setText(f"{n:,}" if n is not None else "—")
            set_flag(number, "empty", n == 0)
            preferred = card == k and self.any_special
            set_flag(self.stock_rows[k], "preferred", preferred)
            self.priority_marks[k].setVisible(preferred)

    def render(self, note=""):
        card = rules.best_card(self.stock)
        self.boss_check.setChecked(self.catch_boss)
        self.boss_check.setEnabled(not self.error)
        self.special_check.setChecked(self.any_special)
        self.special_check.setEnabled(not self.error and (self.any_special or card is not None))
        self.special_bar.setCursor(
            Qt.PointingHandCursor if self.special_check.isEnabled() else Qt.ArrowCursor
        )
        self.special_bar.setToolTip(
            "开启需要背包内有常规星结卡。纯闪光优先按已启用的幻彩规则捕捉，缺幻彩卡时暂停。"
        )
        set_flag(self.special_bar, "active", self.any_special)
        self.special_card.setText(
            f"首选 · {rules.CARDS[card]}卡"
            if card is not None
            else "缺少常规卡"
            if self.stock
            else "等待库存"
        )
        self.update_stock(card)
        self.count.setText(f"已开启 {sum(r.enabled for r in self.items)} / {len(self.items)} 项")
        self.undo_button.setVisible(self.removed is not None)
        self.empty.setVisible(not self.items)
        self.grid.setVisible(bool(self.items))
        self.drag.clear()
        scroll = self.grid.verticalScrollBar().value()
        self.grid.setRowCount(0)
        self.grid.setRowCount(len(self.items))
        reasons = []
        for i, r in enumerate(self.items):
            title = r.name or f"第 {i + 1} 项"
            self.grid.setCellWidget(i, 0, target_cell(r, lambda _, j=i: self.pick(j, "targets")))
            self.grid.setCellWidget(
                i,
                1,
                card_cell(r, self.stock, self.any_special, lambda _, j=i: self.pick(j, "cards")),
            )
            cell, rainbow = rainbow_cell(r, self.stock, i)
            rainbow.clicked.connect(lambda checked, j=i: self.update_item(j, rainbow=checked))
            self.grid.setCellWidget(i, 2, cell)
            self.drag.add(rainbow, cell, (i, "rainbow"))
            remove = button("", lambda _, j=i: self.remove(j), "captureRemove")
            remove.setIcon(icon("trash", "#b04c38"))
            remove.setIconSize(QSize(18, 18))
            remove.setToolTip(f"删除{title}")
            remove.setAccessibleName(remove.toolTip())
            self.grid.setCellWidget(i, 3, centered(remove))
            reason = r.reason(self.stock, self.items[:i] + self.items[i + 1 :])
            enable = Switch(f"{title}自动捕捉")
            enable.setChecked(r.enabled)
            enable.setEnabled(r.enabled or not reason)
            enable.setToolTip(reason or "下一个扫荡站点自动生效")
            enable.clicked.connect(lambda checked, j=i: self.update_item(j, enabled=checked))
            cell = centered(enable)
            cell.setToolTip(enable.toolTip())
            self.grid.setCellWidget(i, 4, cell)
            self.drag.add(enable, cell, (i, "enabled"))
            if reason:
                reasons.append(f"{title} · {reason}")
        self.grid.verticalScrollBar().setValue(scroll)
        warning = self.error or note
        if not self.stock:
            status = "等待游戏背包数据"
        elif self.any_special and card is None:
            status = "常规卡已用完，遇到需要常规卡的目标将暂停扫荡"
            warning = warning or status
        elif reasons:
            status = ("单项设置 · " if self.any_special else "") + reasons[0]
            warning = warning or status
        elif self.any_special:
            status = "全局捕捉已开启 · 纯闪光优先按幻彩规则捕捉，其他特殊奇波默认使用最高级常规卡"
        elif not self.items:
            status = "可直接开启「抓任意特殊奇波」，无需新建捕捉项。"
        else:
            status = "更改自动保存，下一个扫荡站点生效。按住左键拖动可连续勾选。"
        self.status.setStyleSheet("color:#b04c38" if warning else "color:#58728e")
        self.status.setText(warning or status)
