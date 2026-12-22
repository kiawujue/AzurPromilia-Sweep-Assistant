"""Detect an existing AzurLua runtime without starting a manager."""

import configparser
import json
import os
import runpy
import sys
from pathlib import Path

HOME = Path(__file__).resolve().parents[1]
PROFILE = Path(os.environ.get("KIBO_USER_DATA", HOME))
PREF = PROFILE / "AzurLua.txt"


def valid(root):
    return (root / "runtime/bootstrap.lua").is_file() and (root / "mods").is_dir()


def read_ini(path):
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    if b"\0" in raw[:12]:
        return raw.decode("utf-16-le")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("mbcs")


def linked_root(folder):
    # Follow the game's own configuration. Never rewrite the game installation.
    ini = folder / "azurlua-bootstrap.ini"
    try:
        if not ini.is_file() or ini.stat().st_size > 32768:
            return None
        parser = configparser.ConfigParser(interpolation=None)
        parser.read_string(read_ini(ini))
        section = next((s for s in parser.sections() if s.lower() == "loader"), "Loader")
        fields = parser[section]
        game = Path(fields["Game"].strip('"'))
        dll = Path(fields["Library"].strip('"'))
        if (
            fields.getboolean("Enabled")
            and game.is_absolute()
            and not game.drive.startswith(chr(92))
            and game.samefile(folder / "AzurPromilia.exe")
            and dll.is_absolute()
            and not dll.drive.startswith(chr(92))
            and dll.name.lower().startswith("azurluahost")
            and dll.suffix.lower() == ".dll"
            and dll.is_file()
            and valid(dll.parent)
        ):
            return dll.parent
    except (OSError, ValueError, KeyError, configparser.Error):
        pass
    return None


def locate(folder):
    for path in (folder, folder / "AzurPromilia_Game"):
        linked = linked_root(path)
        if linked:
            return linked
    return next(
        (p for p in (folder, folder / "AzurLua", folder / "data/AzurLua", folder / "AzurLuaModLoader")
         if valid(p)), None
    )


def saved_root():
    for file in dict.fromkeys((PREF, HOME / "AzurLua.txt")):
        try:
            path = Path(file.read_text("utf-8-sig").strip())
            if path.is_absolute() and not path.drive.startswith("\\") and valid(path):
                return path
        except (OSError, ValueError):
            continue
    return None


def live_status(root, pid):
    """Never bind a running game to another installation's cached status."""
    try:
        if not valid(root):
            return None
        data = json.loads((root / "status.json").read_text("utf-8-sig"))
        if isinstance(data, dict) and str(data.get("pid")) == str(pid):
            return data
    except (OSError, ValueError):
        pass
    return None


def detect():
    if os.environ.get("AZURLUA_ROOT"):
        return Path(os.environ["AZURLUA_ROOT"])
    if remembered := saved_root():
        return remembered
    import pywintypes
    import win32api
    import win32gui
    import win32process

    try:
        window = win32gui.FindWindow(None, "AzurPromilia")
        if window:
            pid = win32process.GetWindowThreadProcessId(window)[1]
            handle = win32api.OpenProcess(0x1000, False, pid)
            try:
                game = Path(win32process.GetModuleFileNameEx(handle, 0))
            finally:
                handle.Close()
            if game.name.lower() == "azurpromilia.exe" and (root := linked_root(game.parent)):
                return root
    except (OSError, pywintypes.error):
        pass
    for drive in win32api.GetLogicalDriveStrings().split(chr(0)):
        if drive and win32file_type(drive) == 3:
            for name in ("Games/AzurPromilia", "AzurPromilia"):
                if root := linked_root(Path(drive) / name / "AzurPromilia_Game"):
                    return root
    return locate(HOME) or HOME / "AzurLua"


def win32file_type(drive):
    import win32file

    return win32file.GetDriveType(drive)


if __name__ == "__main__":
    try:
        from userdata import DATA, initialize

        initialize(DATA, HOME / "Navigator")
        runpy.run_path(str(HOME / "Navigator/app.py"), run_name="__main__")
    except Exception:  # noqa: BLE001 - show startup errors from pythonw
        import ctypes
        import traceback

        ctypes.windll.user32.MessageBoxW(
            None, traceback.format_exc(), "蓝色星原·扫荡助手 · 启动失败", 16
        )
        sys.exit(1)
