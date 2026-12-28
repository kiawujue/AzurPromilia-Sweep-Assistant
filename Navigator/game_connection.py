"""Select a running game's existing AzurLua session by its visible window."""

import json
import os
import re
import time
from pathlib import Path

import pywintypes
import win32api
import win32gui
import win32process

from portable import PREF, PROFILE, linked_root, runtime_dirs, runtime_status, saved_root, valid


class MissingRuntime(ValueError):
    """Keep the candidates so the open dialog can wait without rerunning WMI."""

    def __init__(self, message="", *, candidates=(), cause=None, started=None):
        super().__init__(message)
        self.candidates = tuple(candidates)
        self.cause = cause
        self.started = started


def process_started(pid):
    try:
        handle = win32api.OpenProcess(0x1000, False, pid)
        try:
            return win32process.GetProcessTimes(handle)["CreationTime"].timestamp()
        finally:
            handle.Close()
    except (OSError, pywintypes.error):
        return None


def local_root(root):
    return bool(root and root.is_absolute() and not root.drive.startswith("\\"))


def settings_directories():
    for key in ("APPDATA", "LOCALAPPDATA"):
        if base := os.environ.get(key):
            yield Path(base) / "AzurModToolbox"
    # Portable Toolbox stores its settings next to its launcher, while the
    # displayed executable is an extracted copy in LocalAppData.
    try:
        from win32com.client import GetObject

        service = GetObject("winmgmts:root\\cimv2")
        for process in service.ExecQuery(
            "SELECT CommandLine FROM Win32_Process WHERE Name='AzurModToolbox.exe'"
        ):
            match = re.search(r'--user-data-dir=(?:"([^"]+)"|(\S+))', process.CommandLine or "")
            if match:
                path = Path(match[1] or match[2])
                if path.is_absolute() and not path.drive.startswith("\\"):
                    yield path
    except (ImportError, OSError, AttributeError, pywintypes.com_error):
        return


def candidate_roots(game_dir, fallback):
    yield linked_root(game_dir)
    yield fallback
    yield saved_root()
    # Keep paths even if the runtime is still being initialized.
    for folder in (PROFILE, PROFILE.parent, game_dir, game_dir.parent):
        yield from runtime_dirs(folder)
    for key in ("LOCALAPPDATA", "APPDATA", "ProgramFiles", "ProgramFiles(x86)"):
        if env := os.environ.get(key):
            base = Path(env)
            if local_root(base):
                for name in ("AzurLua", "AzurLuaModLoader"):
                    yield base / name
                    if key == "LOCALAPPDATA":
                        yield base / "Programs" / name
    for settings in dict.fromkeys(settings_directories()):
        if not local_root(settings):
            continue
        yield settings.parent / "AzurLua"
        try:
            obj = json.loads((settings / "desktop.json").read_text("utf-8-sig"))
            if isinstance(obj, dict) and isinstance(obj.get("root"), str):
                root = Path(obj["root"])
                if local_root(root):
                    yield from runtime_dirs(root)
        except (OSError, ValueError):
            continue


def windows():
    rows = {}

    def collect(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd) or win32gui.GetWindow(hwnd, 4):
                return
            title = win32gui.GetWindowText(hwnd).strip()
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            if (
                title
                and pid
                and pid != os.getpid()
                and (pid not in rows or title == "AzurPromilia")
            ):
                rows[pid] = (hwnd, title)
        except pywintypes.error:
            pass  # Closed during enumeration.

    win32gui.EnumWindows(collect, None)
    return rows


def executable(pid):
    try:
        handle = win32api.OpenProcess(0x1000, False, pid)
        try:
            return Path(win32process.GetModuleFileNameEx(handle, 0))
        finally:
            handle.Close()
    except (OSError, pywintypes.error):
        return None


def game_window(pid):
    row = windows().get(pid)
    if row:
        path = executable(pid)
        if path and path.name.lower() == "azurpromilia.exe":
            return row[0]
    return None


def runtime_failure(root, pid):
    log = root / "logs" / f"azlua-{pid}.log"
    code = ""
    detail = ""
    try:
        with log.open("rb") as stream:
            stream.seek(max(0, stream.seek(0, os.SEEK_END) - 8192))
            tail = stream.read().decode("utf-8", errors="replace")
        matches = re.findall(r"\b(?:MH_ERROR|ERROR)_[A-Z0-9_]+\b", tail)
        if matches:
            code = f"（{matches[-1]}）"
        detail = f"\n日志文件：{log}"
    except OSError:
        pass
    return (
        f"游戏进程 {pid} 的 AzurLua 启动失败{code}。\n"
        "请完全退出游戏后重新启动，进入大世界再连接。"
        f"无需切换旧版只读模块。{detail}"
    )


def probe(roots, pid, started=None):
    """Choose a live session before considering a stale or failed installation."""
    evidence = {}
    checked = set()
    for root in roots:
        if not local_root(root) or root in checked:
            continue
        checked.add(root)
        try:
            state = runtime_status(root)
            if not state:
                if valid(root):
                    evidence.setdefault("updating", root)
                elif (root / "runtime/bootstrap.lua").is_file() or (
                    root / "AzurLuaModManager.exe"
                ).is_file():
                    evidence.setdefault("incomplete", root)
                continue
            status, changed = state
        except FileNotFoundError:
            evidence.setdefault("waiting", root)
            continue
        except (PermissionError, OSError):
            evidence.setdefault("access", root)
            continue
        except ValueError:
            evidence.setdefault("updating", root)
            continue
        if str(status.get("pid")) != str(pid):
            evidence.setdefault("other", root)
        elif started is not None and changed + 1 < started:
            evidence.setdefault("old", root)
        elif status.get("runtime") == "failed":
            evidence.setdefault("failed", root)
        elif status.get("runtime") not in ("ready", None):
            evidence.setdefault("starting", root)
        else:
            return root, "ready"
    for reason in ("failed", "starting", "updating", "old", "other", "waiting", "access", "incomplete"):
        if reason in evidence:
            return evidence[reason], reason
    return None, "missing"


def status_message(pid, reason, root):
    hints = {
        "missing": "在常用位置未找到 AzurLua。已安装可选择运行目录，首次使用请查看安装选项。",
        "incomplete": "找到不完整的 AzurLua。请确认所选目录包含 runtime/bootstrap.lua 和 mods。",
        "waiting": "已找到 AzurLua，尚未收到游戏状态。请确认已启用并重新启动了游戏。",
        "other": "已找到 AzurLua，但状态来自其他进程。请核对游戏窗口或选择对应的运行目录。",
        "old": "这份状态早于本次游戏启动。请等待更新或选择当前游戏对应的运行目录。",
        "access": "暂时无法读取运行目录。请检查访问权限或选择可读取的目录。",
        "updating": "运行状态文件暂时无法解析。请等待写入完成。",
        "starting": "AzurLua 正在启动。请等待加载完成后进入大世界。",
    }
    detail = f"\n{root}" if root else ""
    return f"已找到蓝色星原（PID {pid}）\n{hints[reason]}{detail}"


def session_root(pid, fallback):
    path = executable(pid)
    if not path or path.name.lower() != "azurpromilia.exe":
        raise ValueError("无法确认所选窗口是蓝色星原，请选择正在运行的 AzurPromilia.exe。")
    started = process_started(pid)
    checked = []

    def discover():
        for root in candidate_roots(path.parent, fallback):
            if local_root(root) and root not in checked:
                checked.append(root)
                yield root

    for attempt in range(3):
        if attempt:
            time.sleep(0.04)
        root, reason = probe(checked if attempt else discover(), pid, started)
        if reason == "ready":
            return root
    if reason == "failed":
        raise ValueError(runtime_failure(root, pid))
    raise MissingRuntime(
        status_message(pid, reason, root), candidates=checked, cause=reason, started=started
    )


WAIT_SECONDS = 20


def wait_runtime(parent, pid, error):
    """Retry on the Qt event loop. All buttons remain available during startup."""
    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtWidgets import QMessageBox

    box = QMessageBox(QMessageBox.Warning, "连接游戏", str(error), parent=parent)
    box.setTextFormat(Qt.PlainText)
    retry = box.addButton("重试", QMessageBox.AcceptRole)
    choose = box.addButton("选择运行目录", QMessageBox.ActionRole)
    install = None
    if error.cause in ("missing", "incomplete"):
        install = box.addButton("安装选项", QMessageBox.ActionRole)
    cancel = box.addButton("取消", QMessageBox.RejectRole)
    box.setEscapeButton(cancel)
    timer = None
    found = failure = None

    def check():
        nonlocal found, failure
        if (not game_window(pid) or
                (error.started is not None and process_started(pid) != error.started)):
            failure = "所选游戏进程已退出或已重新启动，请重新连接。"
            box.reject()
            return
        root, reason = probe(error.candidates, pid, error.started)
        if reason == "ready":
            found = root
            box.accept()
            return
        if reason == "failed":
            failure = runtime_failure(root, pid)
            box.reject()
            return
        box.setText(status_message(pid, reason, root))
        if install is not None:
            install.setVisible(reason in ("missing", "incomplete"))
        remaining = deadline - time.monotonic()
        if remaining > 0:
            box.setInformativeText(f"自动检测中，剩余 {int(remaining) + 1} 秒。就绪后会直接连接。")
        else:
            timer.stop()
            box.setInformativeText("自动检测已结束。可重试或选择其他目录。")

    if error.candidates:
        timer = QTimer(box)
        deadline = time.monotonic() + WAIT_SECONDS
        timer.timeout.connect(check)
        box.setInformativeText("正在自动检测，运行环境就绪后会直接连接。")
        timer.start(500)
    try:
        box.exec()
    finally:
        if timer is not None:
            timer.stop()
    if failure:
        raise ValueError(failure)
    if found:
        return found, None
    clicked = box.clickedButton()
    if clicked is retry:
        return None, "retry"
    if clicked is choose:
        return None, "choose"
    if install is not None and clicked is install:
        return None, "setup"
    return None, None


def connect_root(parent, pid, fallback):
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    while True:
        try:
            return session_root(pid, fallback)
        except MissingRuntime as exc:
            root, action = wait_runtime(parent, pid, exc)
            if action == "retry":
                continue
            if action == "setup":
                from runtime_setup import setup_dialog
                setup_dialog(parent, running=True)
                return None
            if action != "choose":
                return root
        value = QFileDialog.getExistingDirectory(parent, "选择 AzurLua、管理器或游戏目录")
        if not value:
            return None
        folder = Path(value)
        if not local_root(folder):
            QMessageBox.warning(parent, "选择运行目录", "请使用本地目录。")
            continue
        root, reason = probe(runtime_dirs(folder), pid, process_started(pid))
        if reason == "failed":
            raise ValueError(runtime_failure(root, pid))
        if reason == "ready":
            PREF.parent.mkdir(parents=True, exist_ok=True)
            PREF.write_text(str(root), encoding="utf8")
            return root
        QMessageBox.warning(parent, "运行目录不匹配", status_message(pid, reason, root))


def pick(parent):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (
        QDialog,
        QDialogButtonBox,
        QLabel,
        QListWidget,
        QListWidgetItem,
        QVBoxLayout,
    )

    dialog = QDialog(parent)
    dialog.setWindowTitle("选择游戏进程")
    dialog.resize(570, 430)
    layout = QVBoxLayout(dialog)
    label = QLabel("请选择蓝色星原游戏窗口。若游戏尚未打开，请启动后刷新列表。")
    label.setWordWrap(True)
    layout.addWidget(label)
    items = QListWidget()
    items.setSpacing(2)
    items.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    layout.addWidget(items)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    refresh = buttons.addButton("刷新", QDialogButtonBox.ActionRole)
    setup = buttons.addButton("AzurLua 安装选项", QDialogButtonBox.ActionRole)
    ok = buttons.button(QDialogButtonBox.Ok)
    ok.setText("连接")
    buttons.button(QDialogButtonBox.Cancel).setText("取消")
    layout.addWidget(buttons)

    def populate():
        items.clear()
        for pid, (_, title) in sorted(
            windows().items(), key=lambda row: row[1][1] != "AzurPromilia"
        ):
            item = QListWidgetItem(f"PID {pid}    ·    {title}", items)
            item.setToolTip(title)
            item.setData(Qt.UserRole, pid)
        ok.setEnabled(False)

    def show_setup():
        from runtime_setup import setup_dialog
        setup_dialog(dialog)
        populate()

    setup.clicked.connect(show_setup)
    refresh.clicked.connect(populate)
    items.currentRowChanged.connect(lambda row: ok.setEnabled(row >= 0))
    items.itemDoubleClicked.connect(dialog.accept)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    populate()
    if dialog.exec() and items.currentItem():
        return items.currentItem().data(Qt.UserRole)
    return None


def resolve(parent, fallback):
    choices = [pid for pid, (_, title) in windows().items() if title == "AzurPromilia"]
    if len(choices) == 1:
        pid = choices[0]
        if game_window(pid):
            root = connect_root(parent, pid, fallback)
            return (pid, root) if root else None
    while (pid := pick(parent)) is not None:
        if game_window(pid):
            root = connect_root(parent, pid, fallback)
            return (pid, root) if root else None
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.warning(
            parent, "选择游戏进程", "该窗口不是可用的蓝色星原游戏窗口，请重新选择。"
        )
    return None
