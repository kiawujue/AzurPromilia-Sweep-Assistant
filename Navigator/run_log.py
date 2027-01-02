"""Live run summary and read-only replay of the last run on startup."""

import re
from collections import deque
from html import escape
from time import strftime

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
)

from launch import LOG
from theme import icon

REPLAY_BYTES = 2 * 1024 * 1024
REPLAY_EVENTS = 1000

COLORS = {
    "任务": "#235fb7", "进度": "#235fb7", "传送": "#235fb7", "战斗": "#235fb7",
    "捕捉": "#235fb7", "成功": "#08744e", "跳过": "#b45a08", "恢复": "#b45a08",
    "提醒": "#b45a08", "错误": "#c23245", "特殊": "#823dc1",
}


def important(text):
    """Whitelist high-level events. Keep the original diagnostics on disk."""
    if text.startswith("BOSS 扫荡 · "):
        return ("提醒" if "未确认" in text else "成功"), text
    if text.startswith(("BOSS 第", "精英BOSS · ", "普通BOSS · ", "日常BOSS · ")) or "已确认消耗次数" in text:
        return "进度", text
    if text.startswith(("家园 · BOSS 扫荡", "家园 · 奇波蛋扫荡")) or " · 复核上轮剩余次数" in text:
        return "任务", text
    if text.startswith("等待 ") and " 刷新 · " in text:
        return "进度", text
    if text.endswith(("本次不再尝试", "下一轮确认次数")):
        return "提醒", text
    if text.startswith("特技结束"):
        return "成功", text
    if text.startswith("特技施放"):
        return "战斗", text
    if text.startswith("特技恢复"):
        return "恢复", text
    if text.startswith(("特技选宠", "特技挑战", "特技进度", "特技换队")):
        return "进度", text
    if text.startswith(("混合扫荡", "串点复核")):
        return "进度", text
    if text.startswith(("停止 · ", "停止  ·  ")):
        return ("任务" if "用户已停止" in text else "错误", text)
    if text.startswith(("两图宝箱扫荡结束", "两图奇波蛋扫荡结束")):
        return ("提醒" if re.search(r"未确认或跳过 [1-9]\d* 个", text) else "成功", text)
    if text.startswith(("扫荡结束", "路径测试完成", "扫荡测试结束", "防御测试结束")):
        return ("提醒" if "受阻跳过" in text else "成功", text)
    if text.startswith(("开始扫荡", "开始测试路径", "防御测试 60 秒", "本轮结束", "游戏已恢复",
                        "已停止任务", "已恢复游戏")):
        return "任务", text
    if text.startswith(("指定节点", "最近节点")):
        return "传送", "前往 " + text.split("  ", 1)[-1].split("#", 1)[0].strip()
    if text.startswith(("跨图前往", "已跨图到达", "从地图 ")):
        return "传送", text.split("，")[0]
    if re.match(r"^(扫荡|测试路径|宝箱|奇波蛋) \d+/\d+", text):
        return "进度", text.split(" · 距离")[0]
    if text.startswith("已确认奇波蛋 #"):
        return "成功", text
    if text.startswith(("奇波蛋 #", "奇波蛋 · ")):
        return ("提醒" if "跳过" in text or "未确认" in text else "进度", text)
    if " · 奇波蛋扫荡 " in text or " · 宝箱扫荡 " in text or " · 野生宝箱 " in text:
        return "进度", text
    if " · 待复查宝箱 " in text:
        return "提醒", text
    if " · 已确认领取 " in text:
        return ("提醒" if not text.endswith("未确认或跳过 0 个") else "成功", text)
    if text.startswith("未确认宝箱 #"):
        return "错误", text.split("，")[0]
    if text.startswith("宝箱 #") and "宝箱怪" in text:
        return "捕捉", text
    if text.startswith("已确认宝箱 #") or re.match(r"宝箱 #\d+ 按 F 后已从", text):
        return "成功", text.split(" · ")[0]
    if text.startswith(("途中发现", "捕捉 ")):
        name = text.split(" · ")[0]
        if any(word in name for word in ("闪光", "异色", "星彩")):
            return "特殊", name.replace("捕捉 ", "发现并优先捕捉 ")
        return "捕捉", name
    if text.startswith(("已确认捕获", "途中目标已确认捕获")):
        return "成功", re.sub(r" · #\d+", "", text)
    if text.startswith("狂暴中连续锁定失败") or (text.startswith("BOSS #") and "狂暴" in text
                                             and "连续锁定失败" not in text):
        return "提醒", text
    if text.startswith(("捕捉后目标已离场", "游戏暂不允许捕捉", "目标技能或狂暴", "游戏确认血量过高")):
        return "提醒", text
    if text.startswith("战斗中发现"):
        return "特殊" if any(k in text for k in ("闪光", "异色", "星彩")) else "捕捉", text
    if text.startswith(("战斗中重新瞄准", "调整投卡位置", "同站分散成员", "当前分组已清空",
                        "复核投卡结果", "已瞄准 #", "捕捉目标 #")):
        return "捕捉", text
    if text.startswith("投出"):
        return "捕捉", text.split(" · ")[0]
    if text.startswith("Lua 已确认进入战斗"):
        return "战斗", "进入战斗"
    if text.startswith(("已确认脱战", "现场已无交战目标", "离站复核 · 战斗状态 False")):
        return "战斗", "战斗结束"
    if text.startswith(("本站任务目标已清空", "刷新后确认已清空", "离站复核 · 已确认本站清空",
                        "捕捉结束 · 本站已清空")):
        return "成功", "本站已清理"
    if text.startswith("无效点位"):
        return "跳过", text
    if "未确认本站存活实体" in text:
        return "跳过", "未发现本站目标，继续下一站"
    if "未确认游戏暂停" in text or "暂停自动防御" in text:
        return "错误", text
    if (re.search(r"跳过(第|本站|本项|本段剩余点位|本段移动|战斗)", text)
            or text.startswith(("未刷新或状态未知", "目标已消失", "保持骑乘，未计入",
                               "现场没有可锁定", "现场有目标但连续", "游荡奇波出生位置",
                               "分散成员位于绕行范围", "回传重走两次仍受阻"))
            or (text.startswith("宝箱 #") and ("跳过" in text or "仍受阻" in text))
            or "今日列表已全部领取" in text):
        return "跳过", text
    if text.startswith(("捕捉偏离点位", "捕捉回位", "二段跳后已脱离阻挡")):
        return "恢复", text
    if text.startswith("步行受阻"):
        return "恢复", "步行受阻，尝试二段跳"
    if text.startswith("玩家水平移动受阻"):
        return "恢复", "移动受阻，尝试" + text.split(" · ")[-1]
    if text.startswith(("爬升避障成功", "恢复沿线飞行", "后退爬升结束")):
        return "恢复", "已恢复沿线飞行"
    if "重走" in text or text.startswith(("游戏暂时失焦", "前台和数据已恢复", "月卡处理完成", "凌晨 4 点月卡处理")):
        return "恢复", text
    return None


class RunLog(QFrame):
    home_stop = Signal(str)

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("card")
        self.active = self.following = self.stopping = False
        self.count = self.offset = 0
        self.last = None
        self.recent = deque(maxlen=30)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 16, 20, 14)
        head = QHBoxLayout()
        outer.addLayout(head)
        title = QLabel("运行日志")
        title.setObjectName("sub")
        head.addWidget(title)
        self.state = QLabel("尚未运行")
        self.state.setObjectName("summary")
        self.state.setTextFormat(Qt.PlainText)
        head.addWidget(self.state)
        head.addStretch()
        self.map_toggle = QPushButton("显示俯视图")
        self.map_toggle.setCheckable(True)
        head.addWidget(self.map_toggle)
        self.follow = QCheckBox("自动滚动")
        self.follow.setChecked(True)
        head.addWidget(self.follow)
        self.copy = QPushButton(icon("copy"), "复制日志")
        self.copy.clicked.connect(lambda: QApplication.clipboard().setText(self.view.toPlainText()))
        self.copy.setEnabled(False)
        head.addWidget(self.copy)
        self.stop = QPushButton(icon("stop", "#ffffff"), "停止运行")
        self.stop.setObjectName("stop")
        self.stop.hide()
        head.addWidget(self.stop)
        self.view = QTextEdit()
        self.view.setReadOnly(True)
        self.view.setUndoRedoEnabled(False)
        self.view.setPlaceholderText("开始扫荡、定时任务或测试后，这里会显示本次运行的重要消息。")
        self.view.setStyleSheet("QTextEdit {background:#f6f9fe;color:#25405d;border:1px solid #dbe6f3;"
                                "border-radius:10px;padding:12px;font-size:14px;}")
        self.body = QHBoxLayout()
        outer.addLayout(self.body, 1)
        self.body.addWidget(self.view, 4)
        self.footer = QLabel("仅保留本次运行的消息，下次启动任务时自动清空。")
        self.footer.setObjectName("hint")
        outer.addWidget(self.footer)
        self.restore()

    def restore(self):
        # Never feed past commands to the scheduler, home monitor or live status bar.
        try:
            with LOG.open("rb") as source:
                start = max(0, source.seek(0, 2) - REPLAY_BYTES)
                source.seek(start)
                data = source.read(REPLAY_BYTES)
        except OSError:
            return
        if start:
            data = data.partition(b"\n")[2]
        events = deque(maxlen=REPLAY_EVENTS)
        for row in data.decode("utf-8-sig", errors="replace").splitlines():
            prefix, sep, text = row.partition("  ·  ")
            if not sep or not re.fullmatch(r"\d{2}:\d{2}:\d{2}  .+", prefix):
                continue
            text = text.strip()
            if not text or text.startswith("@"):
                continue
            event = important(text)
            if not event and prefix.endswith("定时任务"):
                event = ("任务", text)
            if event:
                events.append((*event, prefix[:8]))
        if events:
            for event in events:
                self.add(*event)
            self.state.setText("上次运行")
            self.footer.setText(f"已恢复上次运行的最近 {self.count} 条重要消息  ·  新任务开始时自动清空")

    def begin(self, title, *, worker=True):
        self.ignores_changed = False
        self.view.clear()
        self.recent.clear()
        self.offset = 0
        self.count = 0
        self.last = None
        self.active = True
        self.following = False
        self.stopping = False
        self.stop.setText("停止运行")
        self.stop.setEnabled(True)
        self.stop.show()
        self.state.setText("运行中")
        self.add("任务", title)
        if worker:
            self.attach()

    def stopping_notice(self, *, skip=False):
        if not self.active:
            return
        self.stopping = True
        self.state.setText("正在结束" if skip else "正在停止")
        self.stop.setText("正在结束…" if skip else "跳过暂停等待")
        self.stop.setEnabled(not skip)
        self.add("任务", "已请求跳过暂停等待，游戏可能仍在运行" if skip else
                 "已发出停止指令，正在释放按键并尝试暂停游戏")

    def attach(self):
        self.following = True

    def drain(self, *, final=False):
        if not self.following:
            return
        try:
            with LOG.open("rb") as source:
                source.seek(self.offset)
                data = source.read()
        except OSError:
            return
        if not final:
            data = data[:data.rfind(b"\n") + 1]
        self.offset += len(data)
        for row in data.decode("utf8", errors="replace").splitlines():
            prefix, _, text = row.partition("  ·  ")
            if text.startswith("@home-stop ") and text[11:].isdigit():
                self.home_stop.emit(text[11:])
                continue
            self.recent.append(row)
            if prefix.endswith("定时任务"):
                # The scheduler already emitted this event directly to the UI.
                continue
            event = important(text.strip())
            if event:
                if text.strip().startswith("无效点位") and "忽略" in text:
                    self.ignores_changed = True
                self.add(*event, stamp=prefix[:8])
        if final:
            self.following = False

    def add(self, kind, message, stamp=None):
        if self.last == (kind, message):
            return
        self.last = kind, message
        self.count += 1
        bar = self.view.verticalScrollBar()
        position = bar.value()
        color = COLORS[kind]
        self.view.append(
            f'<p style="margin:0 0 8px 0"><span style="color:#627891">{escape(stamp or strftime("%H:%M:%S"))}</span>'
            f'&nbsp;&nbsp;&nbsp;<span style="color:{color}"><b>{kind}</b>&nbsp;&nbsp;{escape(message)}</span></p>'
        )
        bar.setValue(bar.maximum() if self.follow.isChecked() else position)
        self.copy.setEnabled(True)
        self.footer.setText(f"共 {self.count} 条重要消息  ·  重启后可查看上次运行记录")

    def finish(self, message=None, failed=False):
        self.drain(final=True)
        if message and not (self.last and self.last[1] in message):
            self.add("错误" if failed else "任务", message)
        elif not message and self.last and self.last[0] != "错误" and "停止" not in self.last[1] and (
            failed or not self.last[1].startswith(("BOSS 扫荡 · ", "扫荡结束", "路径测试完成", "扫荡测试结束", "两图宝箱扫荡结束", "两图奇波蛋扫荡结束", "防御测试结束", "特技结束"))
        ):
            self.add("错误" if failed else "任务", "运行异常结束" if failed else "运行结束")
        self.active = False
        self.following = False
        self.state.setText("已结束")
        self.stop.hide()
