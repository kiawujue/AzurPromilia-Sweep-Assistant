"""Live skill tasks and a preview of the next single-team Abyss run."""

from functools import cmp_to_key
from time import monotonic

import pywintypes
from PySide6.QtCore import QCollator, QLocale, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import background
import launch
from catalogue_ui import StationHeader
from icons import portrait
from theme import TRICK_PAGE, ComboBox, icon, sync_scroll_widgets
from tricks import PREPARATION, Feed, fill_empty, lineup, pending, with_party


def label(text, style="hint"):
    item = QLabel(text)
    item.setObjectName(style)
    item.setTextFormat(Qt.PlainText)
    return item


def card(layout, width=None):
    frame = QFrame()
    frame.setObjectName("card")
    if width:
        frame.setFixedWidth(width)
    layout.addWidget(frame, 0 if width else 1)
    panel = QVBoxLayout(frame)
    panel.setContentsMargins(19, 17, 19, 17)
    panel.setSpacing(12)
    return panel


class TaskTable(QTableWidget):
    def resizeEvent(self, event):
        super().resizeEvent(event)
        # Leave room for both the portrait and the name in the stretch column.
        width = self.viewport().width()
        for col, (minimum, share) in enumerate(
            ((72, 0.115), (108, 0.19), (140, 0.20), (84, 0.13)), 1
        ):
            self.setColumnWidth(col, max(minimum, round(width * share)))


class TrickPage(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.feed = self.sample = None
        self.updated = self.started = 0
        self.running = False
        self.tasks = {}
        self.party = {}
        self.rows = []
        self.sort_column = -1
        self.descending = False
        collator = QCollator(QLocale("zh_CN"))
        collator.setNumericMode(True)
        # QCollator.sortKey can disagree with Chinese collation on Windows.
        self.text_key = cmp_to_key(collator.compare)
        self.error = ""
        outer = QHBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(12)
        left = card(outer)
        head = QHBoxLayout()
        left.addLayout(head)
        head.addWidget(label("奇波特技", "title"))
        self.summary = label("等待图鉴数据", "summary")
        head.addWidget(self.summary)
        head.addStretch()
        self.refresh = QPushButton(icon("refresh"), "刷新图鉴")
        self.refresh.setShortcut(QKeySequence("F5"))
        self.refresh.clicked.connect(self.reload)
        head.addWidget(self.refresh)

        filters = QHBoxLayout()
        left.addLayout(filters)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索奇波名称或图鉴编号")
        self.search.addAction(icon("search"), QLineEdit.LeadingPosition)
        self.search.textChanged.connect(self.render)
        self.find = QShortcut(QKeySequence.Find, self)
        self.find.activated.connect(self.search.setFocus)
        filters.addWidget(self.search, 1)
        self.scope = ComboBox()
        self.scope.addItems(["未完成", "可出战", "已完成", "全部图鉴"])
        self.scope.currentIndexChanged.connect(self.render)
        filters.addWidget(self.scope)

        self.table = TaskTable(0, 5)
        self.table.setAccessibleName("图鉴特技任务")
        header = StationHeader(self.table)
        self.table.setHorizontalHeader(header)
        self.table.setHorizontalHeaderLabels(
            ["奇波", "图鉴编号", "任务进度", "小屋位置", "状态"]
        )
        header.setSectionsClickable(True)
        header.setSortIndicator(-1, Qt.AscendingOrder)
        header.sectionClicked.connect(self.sort_by)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.NoSelection)
        self.table.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.setShowGrid(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(49)
        self.table.setIconSize(QSize(38, 38))
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        sync_scroll_widgets(self.table)
        left.addWidget(self.table, 1)
        self.empty = label("连接游戏后自动读取图鉴和奇波小屋，无需打开图鉴或标定截图。")
        self.empty.setAlignment(Qt.AlignCenter)
        left.addWidget(self.empty, 1)
        self.range_info = label("")
        left.addWidget(self.range_info)

        right = card(outer, 364)
        right.addWidget(label("本次编队", "sub"))
        self.queue = label("")
        right.addWidget(self.queue)
        self.slots = []
        for number in range(1, 4):
            row = QHBoxLayout()
            right.addLayout(row)
            num = label(str(number), "summary")
            row.addWidget(num)
            pic = label("")
            pic.setAlignment(Qt.AlignCenter)
            pic.setFixedSize(49, 49)
            pic.setObjectName("guideAvatar")
            row.addWidget(pic)
            title = label("", "member")
            title.setStyleSheet("font-weight:600;font-size:14px")
            row.addWidget(title, 1)
            score = label("")
            row.addWidget(score)
            self.slots.append((pic, title, score))

        self.strategy = label(
            "每轮优先刷剩余次数最少的 3 种奇波。没有候补时保留原队，继续刷未完成的任务。"
        )
        self.strategy.setWordWrap(True)
        right.addWidget(self.strategy)
        right.addStretch()
        right.addWidget(label("深渊准备", "sub"))
        guide = label(
            "打开只需 1 个编队的深渊选角页，选好 3 名角色，停在「开始挑战」前。"
        )
        guide.setWordWrap(True)
        right.addWidget(guide)
        details = label(
            "助手会更换奇波，逐个确认特技施放后重试本间。换队时会重置当前挑战进度。"
        )
        details.setWordWrap(True)
        right.addWidget(details)
        self.status = label("")
        self.status.setWordWrap(True)
        self.status.setMinimumHeight(49)
        self.status.setStyleSheet(
            "background:#eef5ff;color:#215899;padding:9px;border-radius:8px"
        )
        right.addWidget(self.status)
        self.start = QPushButton(icon("play", "#ffffff"), "开始刷特技")
        self.start.setObjectName("primary")
        self.start.setMinimumHeight(44)
        self.start.clicked.connect(self.launch)
        right.addWidget(self.start)
        self.stop = QPushButton(icon("stop", "#ffffff"), "停止")
        self.stop.setObjectName("stop")
        self.stop.setMinimumHeight(44)
        self.stop.clicked.connect(host.stop_from_log)
        right.addWidget(self.stop)
        self.render()

    def reload(self):
        self.disconnect_feed()
        self.error = ""
        self.render()
        self.tick()

    def disconnect_feed(self, reset=False):
        if self.feed:
            try:
                self.feed.close()
            except OSError as exc:
                self.error = f"清理特技读取模块失败 · {exc}"
            self.feed = None
        self.sample = None
        self.party = {}
        self.updated = 0
        if reset:
            self.tasks = {}
            self.render()

    def tick(self):
        if not self.running and getattr(self.host, "run_owner", None) is not None:
            return
        if self.running and not self.host.worker:
            self.running = False
            self.render()
        if not self.host.session.owned:
            self.error = "请先点击右上角「连接游戏」。"
            if self.feed or self.tasks:
                self.disconnect_feed(reset=True)
            self.controls()
            return
        try:
            if not self.feed:
                self.feed = Feed(self.host.session.root)
                self.started = monotonic()
            sample = self.feed.read()
            if sample:
                self.error = ""
                self.updated = monotonic()
                previous, self.sample = self.sample, sample
                if sample.page == PREPARATION:
                    self.party = {
                        t.slot: t.species for t in sample.tasks.values() if t.slot
                    }
                elif sample.skills:
                    self.party = {i: q.species for i, q in sample.skills.items()}
                elif self.running and self.party:
                    sample.tasks = with_party(sample.tasks, self.party)
                else:
                    self.party = {}
                if self.tasks != sample.tasks:
                    self.tasks = sample.tasks
                    self.render()
                elif (
                    not previous
                    or previous.pets != sample.pets
                    or previous.page != sample.page
                    or previous.blocker() != sample.blocker()
                ):
                    self.preview()
            elif monotonic() - (self.updated or self.started) > 5:
                self.error = "正在等待游戏同步图鉴，请检查 AzurLua 连接。"
        except (OSError, ValueError) as exc:
            self.error = str(exc)
        self.controls()

    def sort_by(self, column):
        self.descending = column == self.sort_column and not self.descending
        self.sort_column = column
        self.table.horizontalHeader().setSortIndicator(
            column, Qt.DescendingOrder if self.descending else Qt.AscendingOrder
        )
        self.render()
        self.table.scrollToTop()

    def sort_rows(self):
        if self.sort_column < 0:
            return
        key = (
            lambda t: self.text_key(t.name),
            lambda t: self.text_key(t.number),
            lambda t: (t.count / t.goal, t.count),
            lambda t: t.box,
            lambda t: self.text_key(t.status),
        )[self.sort_column]
        self.rows.sort(key=key, reverse=self.descending)
        # Keep empty cells below known values in either direction.
        if self.sort_column == 2:
            self.rows.sort(key=lambda t: t.count < 0)
        elif self.sort_column == 3:
            self.rows.sort(key=lambda t: not t.box)

    def render(self):
        text = self.search.text().strip().casefold()
        scope = self.scope.currentIndex()
        self.rows = sorted(
            (
                t
                for t in self.tasks.values()
                if (
                    not text
                    or text in t.name.casefold()
                    or text in t.number.casefold()
                    or text in str(t.species)
                )
                and (not t.done, t.ready, t.done, True)[scope]
            ),
            key=lambda t: (
                not t.ready,
                t.done,
                t.count < 0,
                t.priority,
            ),
        )
        self.sort_rows()
        self.table.setUpdatesEnabled(False)
        self.table.setRowCount(0)
        self.table.setRowCount(len(self.rows))
        for n, task in enumerate(self.rows):
            values = [
                task.name,
                task.number,
                task.progress,
                task.position,
                task.status,
            ]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setIcon(QIcon(QPixmap.fromImage(portrait(task.species))))
                else:
                    item.setTextAlignment(Qt.AlignCenter)
                if col == 1:
                    item.setToolTip(f"奇波 ID · {task.species}")
                if col == 4:
                    item.setForeground(
                        QColor(
                            "#137a64"
                            if task.done
                            else "#205dbe"
                            if task.ready
                            else "#788ca3"
                        )
                    )
                self.table.setItem(n, col, item)
            if task.count >= 0:
                bar = QProgressBar()
                bar.setRange(0, task.goal)
                bar.setValue(min(task.count, task.goal))
                bar.setFormat(task.progress)
                bar.setAlignment(Qt.AlignCenter)
                color = "#ccefe4" if task.done else "#cee2ff"
                bar.setStyleSheet(
                    "QProgressBar{background:#f2f6fc;border:0;margin:10px 9px;"
                    "border-radius:6px;color:#214873;font-weight:600}"
                    f"QProgressBar::chunk{{border-radius:6px;background:{color}}}"
                )
                self.table.setCellWidget(n, 2, bar)
        self.table.setUpdatesEnabled(True)
        self.table.setVisible(bool(self.rows))
        self.empty.setVisible(not self.rows)
        self.empty.setText(
            "没有符合筛选条件的任务"
            if self.tasks
            else "连接游戏后自动读取图鉴和奇波小屋，无需打开图鉴或标定截图。"
        )
        all_tasks = list(self.tasks.values())
        self.summary.setText(
            f"图鉴 {len(all_tasks)}   ·   已完成 {sum(t.done for t in all_tasks)}"
            f"   ·   可出战 {sum(t.ready for t in all_tasks)}"
            if all_tasks
            else "等待图鉴数据"
        )
        self.preview()

    def preview(self):
        # Search, filtering and sorting only change the table, never the run.
        todo = pending(self.tasks)
        self.targets = [t.species for t in todo]
        self.range_info.setText(
            f"显示 {len(self.rows)} 项   ·   点击表头可排序   ·   列表显示不影响自动编队"
        )
        self.queue.setText(
            f"待刷 {len(todo)} 种奇波  ·  还需释放 {sum(t.goal - t.count for t in todo)} 次"
        )
        team = (
            lineup(self.sample, todo) if self.sample else dict(enumerate(todo[:3], 1))
        )
        if self.running and self.party and self.sample.page != PREPARATION:
            team = {i: self.tasks.get(species) for i, species in self.party.items()}
        self.fill_error = ""
        helpers = {}
        if not self.running and self.sample and not self.sample.blocker() and todo:
            try:
                helpers = fill_empty(self.sample, team)
            except ValueError as exc:
                self.fill_error = str(exc)
        for i, (pic, title, score) in enumerate(self.slots, 1):
            task = team.get(i) or helpers.get(i) or self.tasks.get(self.party.get(i))
            if task:
                pic.setPixmap(
                    QPixmap.fromImage(portrait(task.species)).scaled(
                        46, 46, Qt.KeepAspectRatio, Qt.SmoothTransformation
                    )
                )
                title.setText(task.name)
                score.setText(
                    "补位"
                    if i in helpers
                    else "已完成 · 留队"
                    if task.done
                    else task.progress
                )
            else:
                pic.clear()
                title.setText("保留原奇波" if todo else "暂无任务")
                score.clear()
        self.controls()

    def blocker(self):
        if self.error:
            return self.error
        if not self.sample or monotonic() - self.updated > 1.5:
            return "正在读取图鉴和编队…"
        if reason := self.sample.blocker():
            return reason
        if not self.targets:
            return "暂无可出战的未完成任务。"
        if self.fill_error:
            return self.fill_error
        if (
            self.host.worker
            or (self.host.tasks and self.host.tasks.active)
        ):
            return "请先结束其他任务。"
        return ""

    def controls(self):
        reason = self.blocker()
        self.start.setEnabled(not self.running and not reason)
        self.stop.setVisible(self.running)
        self.start.setVisible(not self.running)
        self.stop.setText(f"停止运行   {background.shortcut()}")
        self.refresh.setEnabled(not self.running)
        if self.running:
            self.status.setText(self.host.message.text()[-80:] or "正在刷特技")
        else:
            mode = "后台" if background.enabled else "前台"
            self.status.setText(
                reason
                or f"单编队已就绪  ·  {mode}模式  ·  {background.shortcut()} 停止"
            )

    def launch(self):
        self.tick()
        if self.running or self.blocker():
            return
        try:
            self.host.worker = launch.start(None, tricks=True)
        except (ValueError, OSError, RuntimeError, pywintypes.error) as exc:
            self.status.setText(str(exc))
            return
        self.running = True
        self.host.message.setText("正在核对图鉴和单编队关卡…")
        self.render()
        self.host.go.setText("停止刷特技")
        self.host.running(True)
        self.host.begin_run(
            TRICK_PAGE,
            f"奇波特技 · {len(self.targets)} 种奇波 · {background.shortcut()} 停止",
        )
