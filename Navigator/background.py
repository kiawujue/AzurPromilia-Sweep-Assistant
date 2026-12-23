"""Single worker, one outstanding request. Never dispatch to the desktop."""
import os
import time
import uuid

import win32api
import win32con

from userdata import DATA

# Set explicitly by the connected window and by each worker at startup.
enabled = False


def shortcut():
    return "Ctrl+F5" if enabled else "Esc"


def stop_pressed():
    if enabled:
        f5 = win32api.GetAsyncKeyState(win32con.VK_F5)
        return bool(f5 & 0x8001 and win32api.GetAsyncKeyState(win32con.VK_CONTROL) & 0x8000)
    return bool(win32api.GetAsyncKeyState(win32con.VK_ESCAPE) & 0x8001)


def reset_shortcut():
    win32api.GetAsyncKeyState(win32con.VK_F5 if enabled else win32con.VK_ESCAPE)


KEYS = {n: chr(n) for n in range(65, 91)}
KEYS.update({n: "Digit" + chr(n) for n in range(48, 58)})
KEYS.update({n + 111: f"F{n}" for n in range(1, 13)})
KEYS.update({9: "Tab", 13: "Enter", 16: "LeftShift", 160: "LeftShift",
             17: "LeftCtrl", 162: "LeftCtrl", 18: "LeftAlt", 27: "Escape",
             32: "Space", "left": "lmb", "right": "rmb", "middle": "mmb", "mapdrag": "mapdrag"})


class Channel:
    def __init__(self, folder=DATA / "routes"):
        self.folder = folder
        self.pid = None
        self.held = set()
        self.last = 0
        self.failed = False

    def bind(self, pid):
        self.folder.mkdir(exist_ok=True, parents=True)
        self.pid = int(pid)
        self.failed = False
        self.held.clear()

    def key(self, code, down):
        if code not in KEYS:
            raise RuntimeError(f"Lua 未映射按键 {code}")
        if not down and code not in self.held:
            return
        if not self.pid:
            raise RuntimeError("Lua 后台输入未连接或已停止")
        (self.held.add if down else self.held.discard)(code)
        self.send("buttons")

    def heartbeat(self):
        if self.held and time.monotonic() - self.last > 0.25:
            self.send("buttons")

    def send(self, op, *args):
        if not self.pid:
            raise RuntimeError("Lua 后台输入未连接或已停止")
        tag = uuid.uuid4().hex
        keys = ",".join(sorted({KEYS[k] for k in self.held})) or "-"
        row = [tag, str(self.pid), str(time.time_ns() // 1000000), op, keys]
        row.extend(str(int(v)) for v in args)
        tmp = self.folder / (tag + ".tmp")
        cmd = self.folder / "bg.cmd"
        ack = self.folder / "bg.ack"
        try:
            tmp.write_text(" ".join(row), "ascii")
            end = time.monotonic() + 0.85
            while True:
                try:
                    os.replace(tmp, cmd)
                    break
                except PermissionError:
                    if time.monotonic() >= end:
                        raise
                    time.sleep(0.005)
            while time.monotonic() < end:
                try:
                    reply = ack.read_text("utf-8-sig")
                except (OSError, UnicodeError):
                    reply = ""
                if reply == tag + " OK":
                    self.last = time.monotonic()
                    return
                if reply.startswith(tag + " ERR ") and reply.endswith("\n"):
                    raise RuntimeError("Lua 后台输入失败 " + reply[37:].strip())
                time.sleep(0.004)
            raise RuntimeError("Lua 后台输入无响应，请检查游戏是否仍在更新及 Lua 会话")
        except (OSError, RuntimeError):
            self.failed = True
            self.pid = None
            self.held.clear()
            raise
        finally:
            for file in (tmp, cmd):
                try:
                    file.unlink(missing_ok=True)
                except OSError:
                    pass


channel = Channel()


def check_map():
    """Manual test. Only close a map we observed opening after the test key."""
    from model import game_pid, read

    ch = Channel()
    pid = game_pid()
    ch.bind(pid)
    ch.send("probe")
    before = read()
    if before.mode != "play" or before.top_page not in ("", "pageMainCity"):
        raise RuntimeError("请先回到大世界并关闭其他界面")

    def tap(code, previous, expected, message):
        if game_pid() != pid:
            raise RuntimeError("游戏进程已变化")
        ch.key(code, True)
        try:
            time.sleep(0.12)
        finally:
            ch.key(code, False)
        end = time.monotonic() + 2
        while time.monotonic() < end:
            time.sleep(0.07)
            try:
                frame = read()
            except (OSError, ValueError):
                continue
            if frame.seq != previous.seq and frame.mode == expected:
                return frame
        raise RuntimeError(message)

    opened = tap(ord("M"), before, "map", "未观察到地图打开，请检查 M 键绑定和后台输入兼容性。")
    tap(27, opened, "play", "已打开地图，未确认关闭，请检查游戏画面。")
