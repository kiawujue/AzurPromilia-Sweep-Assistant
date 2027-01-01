"""Detect an existing AzurLua runtime without starting a manager."""

import configparser
import json
import os
import runpy
import sys
import tempfile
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


def runtime_dirs(folder):
    """All local layouts, including multiple side-by-side portable installs."""
    for path in (folder, folder / "AzurPromilia_Game"):
        if root := linked_root(path):
            yield root
    yield from (folder, folder / "AzurLua", folder / "data/AzurLua", folder / "AzurLuaModLoader")


def locate(folder):
    return next((path for path in runtime_dirs(folder) if valid(path)), None)


def saved_root():
    for file in dict.fromkeys((PREF, HOME / "AzurLua.txt")):
        try:
            path = Path(file.read_text("utf-8-sig").strip())
            if path.is_absolute() and not path.drive.startswith("\\") and valid(path):
                return path
        except (OSError, ValueError):
            continue
    return None


def runtime_status(root):
    """Read a status document. Callers still have to match the game process."""
    if not valid(root):
        return None
    file = root / "status.json"
    with file.open("rb") as stream:
        # The same file may be replaced while we read it. Use its own timestamp.
        stat = os.fstat(stream.fileno())
        if stat.st_size > 4 * 1024 * 1024:
            return None
        data = json.loads(stream.read(4 * 1024 * 1024 + 1).decode("utf-8-sig"))
        return (data, stat.st_mtime) if isinstance(data, dict) else None


def live_status(root, pid):
    """Never bind a running game to another installation's cached status."""
    try:
        result = runtime_status(root)
        if result and str(result[0].get("pid")) == str(pid):
            return result[0]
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


def check():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        os.environ["AZURLUA_ROOT"] = str(root / "data/AzurLua")
        profile = Path(os.environ["KIBO_USER_DATA"])
        assert profile.name == "UserData" and profile.parent != HOME
        if "KIBO_CHECK_DIR" in os.environ:
            assert profile.parent == Path(os.environ["KIBO_CHECK_DIR"])
        # Running --check manually must never touch the actual profile.
        os.environ["KIBO_USER_DATA"] = str(root / "UserData")
        from userdata import DATA, initialize

        initialize(DATA)
        from PySide6.QtWidgets import QApplication
        from scipy.optimize import milp

        import app
        import catch_page
        import boss_page, egg_page
        import chest_page
        import editor
        import model
        import tasks
        import terrain_routes
        import tracker
        import trick_run
        import tricks

        q = QApplication([])
        assert model.spawn_groups() and model.transfer_nodes(100)
        assert all(terrain_routes.atlas(w) for w in model.WORLDS)
        assert model.ROOT == root / "data/AzurLua"
        assert all(
            Path(m.__file__).resolve().is_relative_to(HOME)
            for m in (app, tracker, boss_page, egg_page, chest_page, tasks, editor, catch_page, model, tricks, trick_run)
        )
        assert q and milp
        assert not any((HOME / "Navigator" / name).exists() for name in (
            "tasks.json", "rotation.json", "catch_rules.json", "refresh.json", "map-scan-daily.json"
        ))
        import catch_rules
        import rotation
        import sweep

        assert rotation.FILE == DATA / "rotation.json"
        assert catch_rules.FILE == DATA / "catch_rules.json"
        assert tracker.LOG.parent == DATA and tracker.CANCEL.parent == DATA
        assert sweep.drawing(100, 1, 0).parent == DATA / "routes"
        content = app.App()
        window = app.ScaledWindow(content)
        window.show()
        assert window.windowTitle() == "蓝色星原·扫荡助手"
        for page in (8, 4, app.EGG_PAGE, 5, 3, 1, 2, app.TRICK_PAGE, app.LOG_PAGE, 0):
            content.switch_page(page)
            q.processEvents()
            assert content.stack.currentIndex() == page
            if page == 8:
                assert content.boss_page is not None and content.pages.button(page).text() == "BOSS扫荡"
            if page == app.EGG_PAGE:
                assert content.egg_page is not None and content.pages.button(page).text() == "奇波蛋扫荡"
            if page == app.TRICK_PAGE:
                from icons import portrait

                assert content.pages.button(page).text() == "奇波特技"
                assert content.trick_page.table.columnCount() == 5
                assert all(not portrait(pet).isNull() for pet in tricks.DEX_NUMBERS)
                assert not content.trick_page.start.isEnabled()
                assert content.pages.button(page + 1).text() == "运行日志"
            if page == 3:
                for picker in (catch_page.Targets, catch_page.Cards):
                    dialog = picker(content.catch_page, ())
                    dialog.open()
                    q.processEvents()
                    assert dialog.parentWidget() is window and dialog.isModal()
                    assert dialog.graphicsProxyWidget() is None
                    dialog.reject()
                    dialog.deleteLater()
        window.close()
        assert not any(Path(p).is_absolute() and not Path(p).is_relative_to(HOME) for p in sys.path)
        import bridge

        lua = root / "data/AzurLua"
        (lua / "runtime").mkdir(parents=True)
        (lua / "runtime/bootstrap.lua").touch()
        (lua / "mods").mkdir()
        game = root / "AzurPromilia.exe"
        game.touch()
        host = lua / "AzurLuaHost.dll"
        host.touch()
        (root / "azurlua-bootstrap.ini").write_text(
            f"[Loader]\nEnabled=1\nGame={game}\nLibrary={host}\n", encoding="utf16"
        )
        assert linked_root(root) == lua
        for background in (False, True):
            session = bridge.Session(lua)
            session.connect(background=background)
            try:
                assert session.folder.name == model.READER_ID
                assert (session.folder / "mod.ini").read_bytes() == session.manifest
                reader = (session.folder / "reader.lua").read_bytes()
                assert (b"local name='KiboBackground'" in reader) == background
                assert b"airpath.request" in reader and b"P.SphereCast" in reader
                assert b"waypoint.status" in reader and b"function v.updatePin" in reader
                assert b"-- AIR_QUERY" not in reader
                assert b"__PROFILE__" not in reader
                assert not (lua / "mods/kibo.navigator").exists()
                feed = tricks.Feed(lua)
                try:
                    assert b"13081" in (session.folder / "feeds.lua").read_bytes()
                finally:
                    feed.close()
                assert not feed.endpoint.control.exists()
            finally:
                session.close()
            assert not session.folder.exists()


if __name__ == "__main__":
    if "--check" in sys.argv:
        check()
    else:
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
