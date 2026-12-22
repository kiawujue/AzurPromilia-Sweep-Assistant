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

from portable import PREF, PROFILE, linked_root, live_status, locate, saved_root


class MissingRuntime(ValueError):
    """The process is valid, but no matching live session was found."""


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
    for folder in (PROFILE, PROFILE.parent, game_dir, game_dir.parent):
        yield locate(folder)
    for settings in dict.fromkeys(settings_directories()):
        yield settings.parent / "AzurLua"
        try:
            obj = json.loads((settings / "desktop.json").read_text("utf-8-sig"))
            if isinstance(obj, dict) and isinstance(obj.get("root"), str):
                root = Path(obj["root"])
                if root.is_absolute() and not root.drive.startswith("\\"):
                    yield root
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


def session_root(pid, fallback):
    path = executable(pid)
    if not path or path.name.lower() != "azurpromilia.exe":
        raise ValueError("无法确认所选窗口是蓝色星原，请选择正在运行的 AzurPromilia.exe。")
    checked = []

    def discover():
        for root in candidate_roots(path.parent, fallback):
            if root and root not in checked:
                checked.append(root)
                yield root

    failed = None
    for attempt in range(3):
        # Retry status.json if it was open for writing. Discover roots lazily so
        # the normal case never queries a manager or depends on it being open.
        if attempt:
            time.sleep(0.04)
        for root in checked if attempt else discover():
            if status := live_status(root, pid):
                if status.get("runtime") != "failed":
                    return root
                failed = root
    if failed:
        raise ValueError(runtime_failure(failed, pid))
    raise MissingRuntime(
        f"已找到蓝色星原（PID {pid}），但没有读到这个进程的 AzurLua 运行状态。\n"
        "请确认游戏已加载 AzurLua 并进入大世界，再点重试。"
        "如果运行目录在其他位置，可以手动选择。无需安装旧版只读模块。"
    )


def connect_root(parent, pid, fallback):
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    while True:
        try:
            return session_root(pid, fallback)
        except MissingRuntime as exc:
            box = QMessageBox(QMessageBox.Warning, "连接游戏", str(exc), parent=parent)
            retry = box.addButton("重试", QMessageBox.AcceptRole)
            choose = box.addButton("选择运行目录", QMessageBox.ActionRole)
            box.addButton("取消", QMessageBox.RejectRole)
            box.exec()
            clicked = box.clickedButton()
            if clicked is retry:
                continue
            if clicked is not choose:
                return None
        value = QFileDialog.getExistingDirectory(parent, "选择 AzurLua、管理器或游戏目录")
        if not value:
            return None
        root = locate(Path(value))
        if root and (status := live_status(root, pid)):
            if status.get("runtime") == "failed":
                raise ValueError(runtime_failure(root, pid))
            PREF.parent.mkdir(parents=True, exist_ok=True)
            PREF.write_text(str(root), encoding="utf8")
            return root
        QMessageBox.warning(parent, "运行目录不匹配", f"该目录未提供游戏进程 {pid} 的状态。")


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
