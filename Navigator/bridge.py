"""Load the reader on request. Never replace a user's existing mod."""

import json
import os
import re
from contextlib import contextmanager, suppress
from uuid import uuid4
import stat
import time
from tempfile import NamedTemporaryFile

from model import APP_NAME, BASE, DATA, READER_ID, ROOT
from portable import valid

SOURCE = BASE / "kibo.navigator"


def _publish(path, data):
    # Publish a closed, flushed file. In particular the host must never parse
    # a partially written manifest while enumerating the registry.
    with NamedTemporaryFile(dir=path.parent, delete=False, suffix=".tmp") as out:
        try:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        except OSError:
            out.close()
            os.unlink(out.name)
            raise
    try:
        os.rename(out.name, path)
    except OSError:
        os.unlink(out.name)
        raise


def _redirected(path):
    if os.name == "nt":
        return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    return path.is_symlink()


def _remove_owned(folder, installed):
    for name in sorted(installed, key=lambda key: key != "mod.ini"):
        file = folder / name
        for attempt in range(4):
            try:
                if (
                    file.is_file()
                    and not _redirected(file)
                    and file.read_bytes() == installed[name]
                ):
                    file.unlink()
                break
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.025)
    if folder.is_dir() and not any(folder.iterdir()):
        folder.rmdir()


class Session:
    manifest = f"""[mod]
api=azlua1
id={READER_ID}
name={APP_NAME} · 临时会话
version=0.1.0
description=连接游戏时由助手加载，退出时自动清理
entry=main.lua
enabled=true
""".encode()

    def __init__(self, root=ROOT):
        from PySide6.QtCore import QLockFile

        self.root = root
        self.folder = root / "mods" / READER_ID
        self.lock = QLockFile(str(self.folder.parent / f".{READER_ID}.lock"))
        self.lock.setStaleLockTime(0)
        self.installed = {}
        self.owned = False
        self.reloading = None
        self.restarts = []

    def _check_reader(self, manifest):
        if not self.owned or not self.lock.isLocked() or _redirected(self.folder):
            raise ValueError("没有本次会话的读取模块，未自动重载")
        expected = {"main.lua", "reader.lua", "feeds.lua"}
        if manifest:
            expected.add("mod.ini")
        if set(self.installed) != expected or {p.name for p in self.folder.iterdir()} != expected:
            raise ValueError("临时会话目录已变更，未自动重载")
        for name, data in self.installed.items():
            file = self.folder / name
            if _redirected(file) or not file.is_file() or file.read_bytes() != data:
                raise ValueError("临时会话文件已变更，未自动重载")

    def recover_timeout(self, pid):
        """Called only for a confirmed callback timeout of the selected game."""
        now = time.monotonic()
        self.restarts = [t for t in self.restarts if now - t < 60]
        if self.reloading is not None or (self.restarts and now - self.restarts[-1] < 6):
            return
        if len(self.restarts) >= 2:
            raise ValueError("Lua 读取连续超时，已暂停自动重载，请检查运行日志")
        self._check_reader(manifest=True)
        status = self.root / "status.json"
        stamp = status.stat()
        if time.time() - stamp.st_mtime > 5:
            raise ValueError("AzurLua 状态已过期，未自动重载")
        # The host clears a fault on its next registry scan without this ID.
        # Keep the scripts and the session lock. Never edit enabled.ini.
        (self.folder / "mod.ini").unlink()
        del self.installed["mod.ini"]
        self.reloading = (pid, now, stamp.st_mtime_ns)
        self.restarts.append(now)

    def poll_recovery(self):
        if self.reloading is None:
            return
        pid, started, stamp = self.reloading
        elapsed = time.monotonic() - started
        if elapsed < 1.25:
            raise ValueError("Lua 读取超时，等待临时会话停止")
        if elapsed >= 10:
            self.reloading = None
            raise ValueError("未确认 AzurLua 恢复，请重新连接游戏")
        status = self.root / "status.json"
        if status.stat().st_mtime_ns <= stamp:
            raise ValueError("等待 AzurLua 更新运行状态")
        current = json.loads(status.read_text("utf-8-sig"))
        if (
            str(current.get("pid")) != str(pid)
            or os.environ.get("KIBO_GAME_PID") != str(pid)
            or current.get("runtime") != "ready"
        ):
            self.reloading = None
            raise ValueError("游戏进程或运行状态已变化，取消自动重载")
        self._check_reader(manifest=False)
        _publish(self.folder / "mod.ini", self.manifest)
        self.installed["mod.ini"] = self.manifest
        self.reloading = None

    def connect(self, *, background=False, dynamic_preview=False):
        if self.reloading is not None:
            raise ValueError("正在自动重载助手读取模块")
        if not valid(self.root):
            raise ValueError("AzurLua 运行目录不完整，缺少 runtime 或 mods。")
        files = {name: (SOURCE / name).read_bytes() for name in ("main.lua", "reader.lua")}
        # Only the session copy knows the portable profile's absolute path.
        folder = json.dumps((DATA / "routes").resolve().as_posix() + "/", ensure_ascii=False)
        folder = folder.replace("]", r"\093")  # Keep the outer Lua long string intact.
        overlay = (BASE / "route_preview.lua").read_text("utf8").replace("__PROFILE__", folder)
        overlay = overlay.replace("-- WAYPOINT", (BASE / "waypoint.lua").read_text("utf8"))
        if background:
            controller = (BASE / "background.lua").read_text("utf8").replace("__PROFILE__", folder)
            overlay = controller + "\n" + overlay
        if dynamic_preview and background:
            raise ValueError("动态预览不能接管移动")
        session = "dynamic_preview.lua" if dynamic_preview else "airpath_session.lua"
        planner = (BASE / session).read_text("utf8").replace("__PROFILE__", folder)
        planner = planner.replace("-- AIR_QUERY", (BASE / "airpath.lua").read_text("utf-8-sig"))
        if dynamic_preview:
            planner = planner.replace("-- DRIVE_MODULE", (BASE / "route_drive.lua").read_text("utf8"))
        else:
            planner = planner.replace("-- FIXED_SWEEP", (BASE / "fixed_sweep.lua").read_text("utf8"))
            planner = planner.replace("-- NETWORK_MODULE", (BASE / "sweep_network.lua").read_text("utf8"))
        planner = planner.replace("-- FOLLOW_MODULE", (BASE / "route_follow.lua").read_text("utf8"))
        if dynamic_preview:
            overlay = overlay.replace("-- DYNAMIC_PREVIEW", planner)
        else:
            overlay = overlay.replace("-- DYNAMIC_PREVIEW", """
                local active=rawget(_G,'KiboAirPath')
                if active and active.world==world and active.fixed and active.fixed.rows then
                    pcall(function()
                        local status=folder..'preview.status'
                        if S.IO.File.Exists(status) and S.IO.File.Exists(active.file)
                                and S.IO.File.ReadAllText(active.file)==active.data then
                            v.liveHeader=S.IO.File.ReadAllText(status):gsub('^(%d+) %S+ ', '%1 fixed:end ')
                            liveRows=active.fixed.rows
                        end
                    end)
                end
            """)
            overlay += "\n" + planner
        overlay = (BASE / "flight_lane.lua").read_text("utf8") + "\n" + overlay
        files["reader.lua"] = files["reader.lua"].replace(b"__PROFILE__", folder.encode("utf8"))
        files["reader.lua"] = files["reader.lua"].replace(b"-- ROUTE_PREVIEW", overlay.encode("utf8"))
        files["feeds.lua"] = feed_source(self.root)
        files["mod.ini"] = self.manifest
        if not self.owned and not self.lock.tryLock(0):
            if self.lock.error() == self.lock.LockError.PermissionError:
                raise ValueError(f"当前账户没有运行目录的写入权限。\n{self.folder.parent}")
            raise ValueError("另一个助手正在使用此运行目录，请先关闭它。")
        try:
            # Only reclaim exact files from an interrupted copy of this build.
            # Never adopt external modules, modified files or directory links.
            existing = {}
            if self.folder.exists():
                conflict = f"助手会话目录中有其他文件，未覆盖。\n{self.folder}"
                if not self.folder.is_dir() or _redirected(self.folder):
                    raise ValueError(conflict)
                for path in self.folder.iterdir():
                    if (
                        path.name not in files
                        or _redirected(path)
                        or not path.is_file()
                        or path.read_bytes() != files[path.name]
                    ):
                        raise ValueError(conflict)
                    existing[path.name] = files[path.name]
            else:
                self.folder.mkdir()
        except (OSError, ValueError):
            if not self.owned:
                self.lock.unlock()
            raise
        fresh = not self.owned
        self.owned = True
        self.installed = existing
        try:
            if fresh:
                _reset_feeds(self.root)
                _retire_scanners(self.root)
            for name, data in files.items():
                if name not in self.installed:
                    _publish(self.folder / name, data)
                    self.installed[name] = data
        except (OSError, ValueError):
            self.close()
            raise

    def close(self):
        self.reloading = None
        if not self.owned:
            return
        try:
            if self.folder.exists() and not _redirected(self.folder):
                _remove_owned(self.folder, self.installed)
            # Leave foreign control files untouched even on a failed connect.
            with suppress(ValueError):
                _reset_feeds(self.root)
        finally:
            self.installed.clear()
            self.owned = False
            self.lock.unlock()


def _lua(name):
    return (BASE / (name + ".lua")).read_text("utf-8-sig")


def _scanner(kind):
    code = _lua("chest_scan")
    if kind == "egg":
        return ("local config=(function()\n" + _lua("egg_scan") + "\nend)()\n"
                "return (function(...)\n" + code + "\nend)(config)")
    return code


def _retire_scanners(root):
    """Remove only byte-identical standalone scanners from the previous release."""
    for kind, name, detail in (
        ("chest", "野外宝箱识别", "只读野外宝箱与互动提示"),
        ("egg", "奇波蛋识别", "只读大世界奇波蛋、交互提示与拾取结果"),
    ):
        reader_id = f"kibo.{kind}scan"
        manifest = (f"[mod]\napi=azlua1\nid={reader_id}\nname={name}\nversion=0.1.0\n"
                    f"description={detail}\nentry=main.lua\nenabled=true\n").encode()
        folder = root / "mods" / reader_id
        try:
            if not folder.is_dir() or _redirected(folder):
                continue
            files = list(folder.iterdir())
            if {p.name for p in files} != {"main.lua", "mod.ini"} or any(
                    _redirected(p) or not p.is_file() for p in files):
                continue
            code = (folder / "main.lua").read_bytes()
            match = re.match(rb"local output='([0-9a-f]{32}\.txt)'\n", code)
            if not match or (folder / "mod.ini").read_bytes() != manifest:
                continue
            wrapper = _lua("skill_bridge").replace("kibo.skillscan", reader_id)
            legacy = (f"local output='{match[1].decode()}'\nlocal keep=1\nlocal script=[==[\n"
                      + _scanner(kind) + "\n]==]\n" + wrapper).encode()
            if code == legacy:
                _remove_owned(folder, {"main.lua": legacy, "mod.ini": manifest})
        except OSError:
            # An inaccessible old module must not prevent a new session.
            continue


def _control(root):
    return root / "state" / f".{READER_ID}.feeds"


_READERS = {"catch": "catch_reader", "labels": "map_labels", "homebuttons": "home_labels",
            "tricks": "trick_reader", "flight": "airpath"}
_SKILLS = {"skills", "defense", "feedback", "recordfeedback"}
_CHANNELS = set(_READERS) | _SKILLS | {"stock", "workstock", "chest", "egg"}


def feed_source(root):
    """Only package known scripts. Requests contain identifiers and numbers, never Lua."""
    sources = {key: _lua(name) for key, name in _READERS.items()}
    sources.update(chest=_scanner("chest"), egg=_scanner("egg"),
                   inventory=_lua("home_inventory"),
                   enemy=_lua("enemy_skill").replace("-- DAMAGE_DATA", _lua("skill_data")))
    lines = []
    for key, body in sources.items():
        if "]====]" in body:
            raise ValueError(f"Invalid Lua delimiter in {key}")
        lines.append(f"    {key}=[====[\n{body}\n]====],")
    path = json.dumps(_control(root).resolve().as_posix(), ensure_ascii=False).replace("]", r"\093")
    return _lua("session_feeds").replace("__CONTROL__", path).replace(
        "-- FEED_SOURCES", "\n".join(lines)).encode()


@contextmanager
def _requests(control):
    # Preview pages and the sweep worker can be in different processes.
    from PySide6.QtCore import QLockFile

    control.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(control) + ".lock")
    if not lock.tryLock(1500):
        raise ValueError("临时会话正在更新采样请求，请稍后重试")
    try:
        if control.is_symlink() or (control.exists() and _redirected(control)):
            raise ValueError("临时会话请求文件已重定向")
        old = control.read_bytes() if control.exists() else b""
        rows = old.decode("ascii").splitlines()
        if any(not re.fullmatch(r"[a-z]+ [0-9a-f]{32}(?: [-.0-9]+)*", row)
               or row.split()[0] not in _CHANNELS for row in rows):
            raise ValueError("临时会话请求文件内容异常，未覆盖")
        yield rows
        data = "".join(row + "\n" for row in rows).encode("ascii")
        if data != old:
            # Windows may briefly deny replacement during XLua's ReadAllText.
            tmp = None
            try:
                if data:
                    with NamedTemporaryFile(dir=control.parent, delete=False) as out:
                        tmp = out.name
                        out.write(data)
                for attempt in range(8):
                    try:
                        if tmp:
                            os.replace(tmp, control)
                            tmp = None
                        else:
                            control.unlink(missing_ok=True)
                        break
                    except PermissionError:
                        if attempt == 7:
                            raise
                        time.sleep(.015)
            finally:
                if tmp:
                    os.unlink(tmp)
    finally:
        lock.unlock()


def _reset_feeds(root):
    if _control(root).exists():
        with _requests(_control(root)) as rows:
            rows.clear()


class Endpoint:
    """A subscription inside the session. Closing one never unloads the reader."""

    def __init__(self, root=ROOT):
        self.control = _control(root)
        self.token = uuid4().hex
        self.file = root / "state" / READER_ID / (self.token + ".txt")
        self.request = None

    def subscribe(self, kind, *numbers):
        if self.request or kind not in _CHANNELS or len(numbers) != (6 if kind == "flight" else 0):
            raise ValueError("无效或重复的临时会话请求")
        args = "".join(f" {v:.6f}" for v in numbers)
        if args and not re.fullmatch(r"(?: -?\d+\.\d{6}){6}", args):
            raise ValueError("飞行查询参数无效")
        request = kind + " " + self.token + args
        with _requests(self.control) as rows:
            busy = {row.split()[0] for row in rows}
            if (kind in _SKILLS and busy & _SKILLS) or (kind in {"flight", "tricks", "catch"} and kind in busy):
                raise ValueError("临时会话中已有同类查询，请等待其结束")
            if kind == "tricks":
                self.file = self.file.with_name("tricks.txt")
                self.file.unlink(missing_ok=True)
            rows.append(request)
        self.request = request

    def close(self):
        if not self.request:
            return
        with _requests(self.control) as rows:
            if self.request in rows:
                rows.remove(self.request)
                # An in-progress write must not prevent unsubscription.
                with suppress(PermissionError):
                    self.file.unlink(missing_ok=True)
        self.request = None
