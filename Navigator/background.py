"""Single worker, one outstanding request. Never dispatch to the desktop."""
import ctypes
from ctypes import wintypes
import threading
import math
import os
import time
import uuid

import win32api
import win32con
import win32process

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


class StopShortcut:
    """Latch a brief Ctrl+F5 even when the worker is waiting for a game reply."""

    def __init__(self):
        self.pressed = threading.Event()
        self.closed = threading.Event()
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._listen, name="Ctrl+F5", daemon=True)
        self.thread.start()
        self.ready.wait(.3)

    def _listen(self):
        user = ctypes.windll.user32
        # Register only for the lifetime of this background worker. If another
        # application owns the chord, leave it alone and sample the held keys.
        registered = user.RegisterHotKey(None, 1, 0x4002, win32con.VK_F5)  # NOREPEAT | CONTROL
        self.ready.set()
        msg = wintypes.MSG()
        try:
            while not self.closed.is_set():
                hot = registered and user.PeekMessageW(
                    ctypes.byref(msg), None, win32con.WM_HOTKEY, win32con.WM_HOTKEY, 1)
                if (hot and msg.wParam == 1) or (not registered and stop_pressed()):
                    self.pressed.set()
                    return
                self.closed.wait(.01)
        finally:
            if registered:
                user.UnregisterHotKey(None, 1)

    def close(self):
        self.closed.set()
        self.thread.join(.3)


KEYS = {n: chr(n) for n in range(65, 91)}
KEYS.update({n: "Digit" + chr(n) for n in range(48, 58)})
KEYS.update({n + 111: f"F{n}" for n in range(1, 13)})
KEYS.update({9: "Tab", 13: "Enter", 16: "LeftShift", 160: "LeftShift",
             17: "LeftCtrl", 162: "LeftCtrl", 18: "LeftAlt", 27: "Escape",
             32: "Space", "left": "lmb", "right": "rmb", "middle": "mmb", "mapdrag": "mapdrag"})


def set_taskbar_peek(hwnd, blocked):
    # DWMWA_DISALLOW_PEEK affects only this window's full-size hover preview.
    flag = ctypes.c_int(int(blocked))
    result = ctypes.windll.dwmapi.DwmSetWindowAttribute(
        ctypes.c_void_p(hwnd), 11, ctypes.byref(flag), ctypes.sizeof(flag)
    )
    if result:
        raise OSError(f"无法设置游戏窗口悬停预览 (0x{result & 0xffffffff:08X})")


class RunIsolation:
    """Own the window flag and a short-lived game-only input request for one run."""

    def __init__(self, folder=DATA / "routes"):
        self.marker = folder / "bg.active"
        self.pid = self.hwnd = None
        self.updated = None

    def start(self, pid):
        from game_connection import game_window

        self.close()
        if not pid:
            raise ValueError("未连接游戏")
        self.pid = int(pid)
        self.refresh()
        hwnd = game_window(self.pid)
        if not hwnd:
            raise OSError("未找到游戏窗口，无法关闭任务栏悬停预览")
        set_taskbar_peek(hwnd, True)
        self.hwnd = hwnd

    def refresh(self):
        if self.pid is None:
            return
        now = time.monotonic()
        if self.updated is not None and now - self.updated < 0.5:
            return
        from route_preview import write

        for attempt in range(3):
            try:
                write(self.marker, f"{self.pid} {time.time_ns() // 1_000_000}")
                break
            except PermissionError:
                # The game may briefly hold the heartbeat file open on Windows.
                if attempt == 2:
                    raise
                time.sleep(0.01)
        self.updated = now

    def close(self):
        if self.pid is None:
            return
        pid, hwnd = self.pid, self.hwnd
        self.pid = self.hwnd = self.updated = None
        try:
            self.marker.unlink(missing_ok=True)
        except OSError:
            pass  # Lua also expires the request if the app stops updating it.
        if hwnd:
            try:
                if win32process.GetWindowThreadProcessId(hwnd)[1] == pid:
                    set_taskbar_peek(hwnd, False)
            except (OSError, win32api.error):
                pass  # The game may have closed first.


class InputTimeout(RuntimeError):
    """A command expired in Lua or its acknowledgement did not arrive in time."""


class MotionLeaseTimeout(InputTimeout):
    """A movement heartbeat failed while no new key transition was requested."""

    def __init__(self, pid, reason):
        super().__init__(str(reason))
        self.pid = pid


class CameraFeedback:
    """Check the actual camera, independently of target or player movement."""

    def __init__(self):
        self.previous = None
        self.misses = self.resets = 0

    def recover(self, frame, log, *, flying=False):
        if not enabled or not frame.forward:
            return False
        x, y, z = frame.forward
        yaw = math.degrees(math.atan2(x, z))
        pitch = math.degrees(math.atan2(y, math.hypot(x,z)))
        previous = self.previous
        self.previous = frame.seq, yaw, pitch
        if previous is None or previous[0] == frame.seq:
            return False
        if (abs(math.remainder(yaw - previous[1], 360)) >= .6
                or flying and abs(pitch-previous[2]) >= .6):
            self.misses = 0
            return False
        self.misses += 1
        if self.misses < 3 or self.resets >= 2 or frame.locked:
            return False
        if channel.held and not (flying and frame.mounted and frame.in_battle is False
                and not frame.swimming and frame.walk_enabled is not False
                and frame.top_page in ("","pageMainCity") and (frame.mount_speed or 0)>2.
                and channel.held & {65,68,83,87}
                and channel.held <= {65,68,83,87,17,162,32}):
            return False
        channel.send("recenter")
        self.resets += 1
        self.previous = None
        self.misses = 0
        log(f"后台转向后镜头未移动 · 已重建虚拟鼠标，重新对准 {self.resets}/2")
        return True


class Channel:
    def __init__(self, folder=DATA / "routes"):
        self.folder = folder
        self.pid = None
        self.held = set()
        self.last = 0
        self.last_turn = float("-inf")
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

    def replace_keys(self, previous, desired):
        """Publish one movement state without dropping unrelated held buttons."""
        if (previous | desired) - KEYS.keys():
            raise RuntimeError("Lua 未映射移动按键")
        updated = (self.held - previous) | desired
        if updated != self.held:
            self.held = updated
            self.send("buttons")

    def heartbeat(self):
        if self.held and time.monotonic() - self.last > 0.25:
            pid = self.pid
            # Only a renewal of navigation keys may resume from a new
            # sample. Never retry clicks, key transitions, or mixed holds.
            motion = self.held <= {65, 68, 83, 87, 17, 162, 32}
            try:
                self.send("buttons")
            except InputTimeout as exc:
                if not motion:
                    raise
                raise MotionLeaseTimeout(pid, exc) from exc

    def resume_motion(self, held, side=0):
        """Refresh only the same active flight controls, without releasing direction."""
        if (not self.pid or held != self.held or not held
                or held - {65, 68, 83, 87, 17, 162, 32}):
            return False
        self.send("resume", (side > 0) - (side < 0))
        return True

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
                    if op == "turn":
                        # A mouse-only update never refreshes the keyboard.
                        self.last_turn = time.monotonic()
                    elif op in ("buttons", "resume"):
                        self.last = time.monotonic()
                    return
                if reply.startswith(tag + " ERR ") and reply.endswith("\n"):
                    error = reply[len(tag + " ERR "):].strip()
                    if error.endswith("Expired input"):
                        raise InputTimeout("Lua 后台输入请求已过期")
                    raise RuntimeError("Lua 后台输入失败 " + error)
                time.sleep(0.004)
            raise InputTimeout("Lua 后台输入无响应，请检查游戏是否仍在更新及 Lua 会话")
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

    def tap(code, previous, expected, message, page=None):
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
            if (frame.seq != previous.seq and frame.mode == expected
                    and (page is None or frame.top_page == page)):
                return frame
        raise RuntimeError(message)

    if before.top_page == "pageMainMenu":
        before = tap(27, before, "play", "未确认从暂停菜单返回大世界", "pageMainCity")
    if before.mode != "play" or before.top_page not in ("", "pageMainCity"):
        raise RuntimeError("请先回到大世界并关闭其他界面")
    opened = tap(ord("M"), before, "map", "未观察到地图打开，请检查 M 键绑定和后台输入兼容性。")
    tap(27, opened, "play", "已打开地图，未确认关闭，请检查游戏画面。")
