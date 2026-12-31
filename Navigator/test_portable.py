"""Portable profiles and selection of a preconfigured game session."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QListWidget

import bridge
import game_connection as connection
import model
import portable
from userdata import initialize


class PortableTests(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))

    def runtime(self, name, pid):
        root = self.folder / name
        (root / "runtime").mkdir(parents=True)
        (root / "runtime/bootstrap.lua").touch()
        (root / "mods").mkdir()
        (root / "status.json").write_text(json.dumps({"pid": pid, "mods": []}))
        return root

    def test_migrate_once_without_overwrites(self):
        dest = self.folder / "中文 路径" / "UserData"
        dest.parent.mkdir()
        old = self.folder / "legacy"
        src = self.folder / "source"
        (old / "routes/chests").mkdir(parents=True)
        (old / "routes/chests/today.json").write_text("[]")
        (old / "routes/ignored-100-123.json").write_text("[7]")
        (old / "routes/system-100-123.json").write_text("{}")
        (old / "routes/air-routes-v1-100.json").write_text("{}")
        (old / "rotation.json").write_text("1")
        src.mkdir()
        (src / "rotation.json").write_text("2")
        (src / "tasks.json").write_text("3")
        (src / "kibo.json").touch()
        initialize(dest, old, src)
        self.assertEqual((dest / "rotation.json").read_text(), "1")
        self.assertEqual((dest / "tasks.json").read_text(), "3")
        self.assertEqual((dest / "routes/chests/today.json").read_text(), "[]")
        self.assertEqual((dest / "routes/ignored-100-123.json").read_text(), "[7]")
        self.assertFalse((dest / "routes/system-100-123.json").exists())
        self.assertFalse((dest / "routes/air-routes-v1-100.json").exists())
        self.assertFalse((dest / "kibo.json").exists())
        (dest / "rotation.json").write_text("4")
        (dest / "tasks.json").unlink()
        initialize(dest, src)
        self.assertEqual((dest / "rotation.json").read_text(), "4")
        self.assertFalse((dest / "tasks.json").exists())

    def test_wrong_pid_rejected(self):
        status = {"pid": 16, "mods": [{"id": model.READER_ID, "state": "running"}]}
        (self.folder / "status.json").write_text(json.dumps(status))
        with (
            patch.object(model, "ROOT", self.folder),
            patch.dict(os.environ, KIBO_GAME_PID="12"),
            self.assertRaisesRegex(ValueError, "不匹配"),
        ):
            model.game_pid()

    def test_game_pid_waits_for_a_complete_runtime_update(self):
        status = json.dumps({"pid": 42, "mods": [{"id": model.READER_ID, "state": "running"}]})
        with (
            patch.dict(os.environ, KIBO_GAME_PID="42"),
            patch.object(Path, "read_text", side_effect=[PermissionError(), FileNotFoundError(), '{"pid":', status]) as read,
            patch.object(model.time, "sleep") as wait,
        ):
            self.assertEqual(model.game_pid(), 42)
        self.assertEqual(read.call_count, 4)
        self.assertEqual(wait.call_count, 3)

    def test_game_pid_never_reuses_a_previous_pid_when_locked(self):
        status = json.dumps({"pid": 42, "mods": [{"id": model.READER_ID, "state": "active"}]})
        with (
            patch.dict(os.environ, KIBO_GAME_PID="42"),
            patch.object(Path, "read_text", side_effect=[status] + [PermissionError()] * 4),
            patch.object(model.time, "sleep"),
        ):
            self.assertEqual(model.game_pid(), 42)
            with self.assertRaises(PermissionError):
                model.game_pid()

    def test_game_pid_rejects_a_changed_session_immediately_after_unlock(self):
        with (
            patch.dict(os.environ, KIBO_GAME_PID="42"),
            patch.object(Path, "read_text", side_effect=[PermissionError(), '{"pid": 43}']) as read,
            patch.object(model.time, "sleep"),
            self.assertRaisesRegex(ValueError, "不匹配"),
        ):
            model.game_pid()
        self.assertEqual(read.call_count, 2)

    def test_single_match(self):
        root = self.runtime("运行目录", 42)
        with (
            patch.object(connection, "windows", return_value={42: (9, "AzurPromilia")}),
            patch.object(connection, "executable", return_value=self.folder / "AzurPromilia.exe"),
            patch.object(connection, "linked_root", return_value=root),
            patch.object(connection, "pick", side_effect=AssertionError),
        ):
            self.assertEqual(connection.resolve(None, self.folder), (42, root))

    def test_quoted_game_config(self):
        root = self.runtime("中文 路径", 42)
        game = self.folder / "AzurPromilia.exe"
        host = root / "AzurLuaHost.0.2.dll"
        game.touch()
        host.touch()
        ini = self.folder / "azurlua-bootstrap.ini"
        for codec in ("utf-16", "utf-16-le", "utf-8-sig", "utf-8"):
            with self.subTest(codec=codec):
                ini.write_text(
                    f'[loader]\nEnabled=1\nGame="{game}"\nLibrary="{host}"\n', encoding=codec
                )
                self.assertEqual(portable.linked_root(self.folder), root)

    def test_portable_settings_found_even_when_game_link_is_stale(self):
        stale = self.runtime("old", 11)
        active = self.runtime("工具/data/AzurLua", 42)
        settings = active.parent / "settings"
        settings.mkdir()
        with (
            patch.object(connection, "executable", return_value=self.folder / "AzurPromilia.exe"),
            patch.object(connection, "linked_root", return_value=stale),
            patch.object(connection, "saved_root", return_value=None),
            patch.object(connection, "PROFILE", self.folder / "assistant"),
            patch.object(connection, "settings_directories", return_value=[settings]),
        ):
            self.assertEqual(connection.session_root(42, stale), active)
            with self.assertRaisesRegex(connection.MissingRuntime, "PID 15"):
                connection.session_root(15, stale)

    def test_legacy_module_optional_and_untouched(self):
        root = self.runtime("Lua", 42)
        legacy = root / "mods/kibo.navigator"
        legacy.mkdir()
        (legacy / "mod.ini").write_text("enabled=false")
        with patch.object(model, "ROOT", root), patch.dict(os.environ, KIBO_GAME_PID="42"):
            session = bridge.Session(root)
            session.connect()
            try:
                session.connect()
                self.assertEqual(session.folder.name, model.READER_ID)
                self.assertEqual(model.STATE.parent.name, model.READER_ID)
                self.assertTrue((session.folder / "reader.lua").is_file())
                self.assertIn(f"id={model.READER_ID}\n", session.manifest.decode())
                self.assertIn(f"depends={model.READER_ID}\n", bridge.Endpoint.manifest.decode())
                with self.assertRaisesRegex(ValueError, "等待"):
                    model.game_pid()
                status = {"pid": 42, "mods": [{"id": model.READER_ID, "state": "running"}]}
                (root / "status.json").write_text(json.dumps(status))
                self.assertEqual(model.game_pid(), 42)
            finally:
                session.close()
        self.assertFalse(session.folder.exists())
        self.assertEqual((legacy / "mod.ini").read_text(), "enabled=false")

    def test_failed_runtime_reports_log_without_loading_reader(self):
        root = self.runtime("Lua", 42)
        (root / "status.json").write_text('{"pid":42,"runtime":"failed","mods":[]}')
        (root / "logs").mkdir()
        (root / "logs/azlua-42.log").write_text(
            "BOOTSTRAP_FAILED Update hook create: MH_ERROR_MEMORY_ALLOC"
        )
        with (
            patch.object(connection, "executable", return_value=self.folder / "AzurPromilia.exe"),
            patch.object(connection, "candidate_roots", return_value=[root]),
            self.assertRaisesRegex(ValueError, "MH_ERROR_MEMORY_ALLOC") as error,
        ):
            connection.connect_root(None, 42, root)
        self.assertIn("azlua-42.log", str(error.exception))
        self.assertFalse(list((root / "mods").iterdir()))

    def test_failed_directory_does_not_hide_running_session(self):
        stale = self.runtime("old", 42)
        (stale / "status.json").write_text('{"pid":42,"runtime":"failed"}')
        live = self.runtime("new", 42)
        with (
            patch.object(connection, "executable", return_value=self.folder / "AzurPromilia.exe"),
            patch.object(connection, "candidate_roots", return_value=[stale, live]),
        ):
            self.assertEqual(connection.session_root(42, stale), live)

    def test_manual_directory_saved_only_after_pid_validation(self):
        tool = self.folder / "管理器"
        root = self.runtime("管理器/data/AzurLua", 42)
        pref = self.folder / "UserData/AzurLua.txt"
        for pid in (99, 42):
            with (
                self.subTest(pid=pid),
                patch.object(connection, "PREF", pref),
                patch.object(connection, "session_root", side_effect=connection.MissingRuntime()),
                patch("PySide6.QtWidgets.QMessageBox") as message,
                patch("PySide6.QtWidgets.QFileDialog.getExistingDirectory", return_value=str(tool)),
            ):
                choose, cancel = object(), object()
                box = message.return_value
                box.addButton.side_effect = [object(), choose, cancel] * 2
                box.clickedButton.side_effect = [choose, cancel]
                result = connection.connect_root(None, pid, self.folder)
                if pid == 42:
                    self.assertEqual(result, root)
                    self.assertEqual(pref.read_text("utf8"), str(root))
                else:
                    self.assertIsNone(result)
                    self.assertFalse(pref.exists())

    def test_reader_reclaims_only_its_own_unchanged_files(self):
        root = self.runtime("Lua", 42)
        session = bridge.Session(root)
        session.folder.mkdir()
        script = session.folder / "main.lua"
        script.write_bytes(b"-- custom")
        with self.assertRaisesRegex(ValueError, "未覆盖"):
            session.connect()
        session.close()
        self.assertEqual(script.read_bytes(), b"-- custom")
        script.write_bytes((bridge.SOURCE / "main.lua").read_bytes())
        session.connect()
        try:
            self.assertTrue((session.folder / "mod.ini").is_file())
            self.assertTrue((session.folder / "reader.lua").is_file())
        finally:
            session.close()
        self.assertFalse(list((root / "mods").iterdir()))

    def failed_reader(self):
        root = self.runtime("timeout", 42)
        self.enterContext(patch.dict(os.environ, KIBO_GAME_PID="42"))
        self.enterContext(patch.object(model, "ROOT", root))
        status = root / "status.json"
        failure = {
            "id": model.READER_ID, "state": "failed",
            "message": "Lua callback exceeded its 100 ms execution budget",
        }
        status.write_text(json.dumps({"pid": 42, "runtime": "ready", "mods": [failure]}))
        session = bridge.Session(root)
        session.connect()
        self.addCleanup(session.close)
        return session, status

    def test_reader_timeout_requires_matching_pid_and_specific_failure(self):
        session, status = self.failed_reader()
        with self.assertRaises(model.ReaderTimeout) as error:
            model.game_pid()
        self.assertEqual(error.exception.pid, 42)
        for old, new in (("failed", "disabled"), ("failed", "stop_failed"),
                         ("Lua callback exceeded its", "unknown"), ("42", "79")):
            original = status.read_text()
            status.write_text(original.replace(old, new))
            with self.assertRaises(ValueError) as error:
                model.game_pid()
            self.assertNotIsInstance(error.exception, model.ReaderTimeout)
            status.write_text(original)
        self.assertTrue((session.folder / "mod.ini").exists())

    def test_reload_never_replaces_custom_files_or_follows_a_pid_change(self):
        session, status = self.failed_reader()
        script = session.folder / "main.lua"
        script.write_bytes(b"-- user edit")
        with self.assertRaisesRegex(ValueError, "已变更"):
            session.recover_timeout(42)
        self.assertEqual(script.read_bytes(), b"-- user edit")
        script.write_bytes(session.installed["main.lua"])
        with patch("bridge.time.monotonic", return_value=0):
            session.recover_timeout(42)
        status.write_text('{"pid":55,"runtime":"ready","mods":[]}')
        os.utime(status, (status.stat().st_mtime+1,)*2)
        with patch("bridge.time.monotonic", return_value=2), self.assertRaisesRegex(ValueError, "游戏进程"):
            session.poll_recovery()
        self.assertFalse((session.folder / "mod.ini").exists())

    def test_reader_timeout_retries_are_bounded_and_do_not_touch_enabled_list(self):
        session, status = self.failed_reader()
        enabled = session.root / "enabled.ini"
        enabled.write_text("other=1\nkibo.sweep.session=1")
        for delay in (0, 7):
            with patch("bridge.time.monotonic", return_value=delay):
                session.recover_timeout(42)
                with self.assertRaisesRegex(ValueError, "等待"):
                    session.poll_recovery()
            self.assertFalse((session.folder / "mod.ini").exists())
            with patch("bridge.time.monotonic", return_value=delay+2):
                with self.assertRaisesRegex(ValueError, "更新运行状态"):
                    session.poll_recovery()
                os.utime(status, (status.stat().st_mtime+1,)*2)
                session.poll_recovery()
            self.assertEqual((session.folder / "mod.ini").read_bytes(), session.manifest)
        with patch("bridge.time.monotonic", return_value=15), self.assertRaisesRegex(ValueError, "连续超时"):
            session.recover_timeout(42)
        self.assertEqual(enabled.read_text(), "other=1\nkibo.sweep.session=1")

    def test_stopped_reader_produces_recoverable_interruption(self):
        path = self.folder / "nav.txt"
        with patch.object(model, "STATE", path):
            for text in ("STOP", "WAIT"):
                path.write_text(text)
                with self.assertRaises(model.StaleSnapshot):
                    model.read_snapshot()

    def test_publication_failure_rolls_back_only_session_files(self):
        root = self.runtime("Lua", 42)
        session = bridge.Session(root)
        publish = bridge._publish

        def fail_manifest(path, data):
            if path.name == "mod.ini":
                raise PermissionError("locked")
            publish(path, data)

        with patch.object(bridge, "_publish", fail_manifest), self.assertRaises(PermissionError):
            session.connect()
        self.assertFalse(list((root / "mods").iterdir()))
        self.assertFalse(session.owned)

    def test_multiple_matches_and_no_match(self):
        with patch.object(connection, "pick", return_value=None) as pick:
            for windows in ({}, {12: (4, "AzurPromilia"), 13: (5, "AzurPromilia")}):
                with patch.object(connection, "windows", return_value=windows):
                    self.assertIsNone(connection.resolve(None, self.folder))
            self.assertEqual(pick.call_count, 2)

    def test_wrong_window_rejected(self):
        with (
            patch.object(connection, "executable", return_value=self.folder / "other.exe"),
            self.assertRaises(ValueError),
        ):
            connection.session_root(89, self.folder)

    def test_manual_dialog_selection(self):
        qt = QApplication.instance() or QApplication([])

        def select():
            dialog = qt.activeModalWidget()
            dialog.findChild(QListWidget).setCurrentRow(0)
            dialog.accept()

        with patch.object(connection, "windows", return_value={87: (1, "蓝色星原")}):
            QTimer.singleShot(25, select)
            self.assertEqual(connection.pick(None), 87)
