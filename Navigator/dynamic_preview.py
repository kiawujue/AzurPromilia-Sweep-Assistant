"""Game-only route test. The panel reports state and owns the session lease."""
import json
import os
from pathlib import Path
import time
import traceback
import win32gui
import win32process
from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout, QLabel, QPushButton
import airpath
import bridge
import model
import route_preview as view


def foreground(pid):
    try:
        hwnd = win32gui.GetForegroundWindow()
        return bool(hwnd and win32process.GetWindowThreadProcessId(hwnd)[1] == pid)
    except Exception:
        return False


def lock_id():
    file = model.BASE / "app.lock"
    return file.read_bytes() if file.exists() else b""


def main():
    app = QApplication([])
    w = QWidget()
    w.setWindowTitle("双路线导航测试 · 新芽山谷")
    w.setAttribute(Qt.WA_ShowWithoutActivating)
    w.setMinimumWidth(345)
    layout = QVBoxLayout(w)
    layout.setContentsMargins(20, 18, 20, 18)
    layout.setSpacing(12)
    layout.addWidget(QLabel("<b>双路线导航测试</b>　仅游戏前台主界面有效"))
    layout.addWidget(QLabel("F 固定起点或恢复跟随　V 记录当前位置为终点"))
    layout.addWidget(QLabel("单击 Tab 开始，再点取消　Esc 或手动移动停止"))
    layout.addWidget(QLabel("固定时沿原路线前进，跟随时动态重算。"))
    layout.addWidget(QLabel("蓝色虚线为骑乘飞行，绿色虚线为地面步行。"))
    status = QLabel("正在连接游戏")
    status.setWordWrap(True)
    layout.addWidget(status)
    stop = QPushButton("停止并关闭测试")
    stop.clicked.connect(w.close)
    layout.addWidget(stop)
    report = os.environ.get("ROUTE_PREVIEW_STATUS")

    def display(message):
        status.setText(message)
        if report:
            Path(report).write_text(message, encoding="utf8")

    handle = bridge.Session()
    pub = None
    before = lock_id()
    try:
        if any(p.exists() for p in (handle.folder, view.CONTROL, view.COMPARISON,
                                     airpath.SWEEP, airpath.REQUEST, view.FOLDER / "bg.active")):
            raise ValueError("已有活动会话，未启动预览")
        info = json.loads((model.ROOT / "status.json").read_text(encoding="utf-8-sig"))
        if info.get("runtime") != "ready" or time.time() - (model.ROOT / "status.json").stat().st_mtime > 6:
            raise ValueError("等待游戏进入大世界")
        os.environ["KIBO_GAME_PID"] = str(info["pid"])
        handle.connect(dynamic_preview=True)
        pub = view.Publisher()
        last = time.monotonic()
        origin = os.environ.pop("ROUTE_PREVIEW_START", "-")
        pid = int(info["pid"])

        def tick():
            nonlocal last
            try:
                if lock_id() != before or (report and Path(report + ".stop").exists()):
                    w.close()
                    return
                model.game_pid()
                # The writer truncates and replaces a snapshot on a game tick.
                # A partial read must not tear down the in-game route overlay.
                for attempt in range(4):
                    try:
                        raw = model.STATE.read_text("utf-8-sig")
                        if time.time() - model.STATE.stat().st_mtime > 1.5:
                            raise ValueError("等待读取角色位置")
                        f = model.parse(raw)
                        break
                    except (OSError, ValueError, IndexError):
                        if attempt == 3:
                            raise
                        time.sleep(.005)
                active = foreground(pid) and f.mode=="play" and f.top_page=="pageMainCity"
                pub.publish("100\nG live", ("front" if active else "away")+"_"+origin)
                last = time.monotonic()
                row = next((line for line in raw.splitlines() if line.startswith("DYNAMIC\t")), "")
                if f.preview_error:
                    msg = f.preview_error
                elif f.world != 100 or f.mode != "play":
                    msg = "回到新芽山谷后自动恢复"
                elif row:
                    _, xyz, air, walk, na, nw = row.split("\t")
                    ctrl = next((line.split("\t") for line in raw.splitlines() if line.startswith("DRIVE\t")), None)
                    follow = "固定起点" if ctrl and ctrl[3]=="1" else "跟随脚下"
                    def detail(label, count):
                        return label if count == "-1" else f"{label}　{count} 个拐点"
                    msg = f"{follow} {xyz}\n{detail(air,na)}\n{detail(walk,nw)}"
                    if ctrl:
                        msg += f"\n地面终点 {ctrl[5]}\n{ctrl[6]}"
                        if ctrl[7] != "-":
                            msg += "\n" + ctrl[7]
                else:
                    msg = "等待读取起点"
                display(msg)
            except (OSError, ValueError, IndexError) as exc:
                if pub.header:
                    pub.close()
                display(str(exc))
                if time.monotonic() - last > 12:
                    w.close()

        timer = QTimer(w)
        timer.timeout.connect(tick)
        timer.start(125)
        w.showMinimized()
        return app.exec()
    except Exception:
        display(traceback.format_exc())
        raise
    finally:
        if pub:
            pub.close()
        handle.close()


if __name__ == "__main__":
    main()
