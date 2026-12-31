"""Load the reader on request. Never replace a user's existing mod."""

import json
import os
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
        expected = {"main.lua", "reader.lua"}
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
        # Keep both scripts and the session lock. Never edit enabled.ini.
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
        self.owned = True
        self.installed = existing
        try:
            for name, data in files.items():
                if name not in self.installed:
                    _publish(self.folder / name, data)
                    self.installed[name] = data
        except OSError:
            self.close()
            raise

    def close(self):
        self.reloading = None
        if not self.owned:
            return
        try:
            if self.folder.exists() and not _redirected(self.folder):
                _remove_owned(self.folder, self.installed)
        finally:
            self.installed.clear()
            self.owned = False
            self.lock.unlock()


class Endpoint:
    """Publish a temporary reader. Register the manifest last."""

    manifest = f"""[mod]
api=azlua1
id=kibo.endpoint
name={APP_NAME} · 临时查询
version=0.1.0
description=只读查询
entry=main.lua
depends={READER_ID}
enabled=true
""".encode()

    def __init__(self, root=ROOT):
        self.folder = root / "mods/kibo.endpoint"
        self.source = None

    def publish(self, source):
        self.folder.mkdir()
        self.source = source
        try:
            _publish(self.folder / "main.lua", source)
            _publish(self.folder / "mod.ini", self.manifest)
        except OSError:
            self.close()
            raise

    def close(self):
        if self.source is None:
            return
        _remove_owned(self.folder, {"main.lua": self.source, "mod.ini": self.manifest})
        self.source = None
