"""Startup and install tests run against local fixtures only."""
import hashlib
import json
import os
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

import game_connection as game
import portable
import runtime_setup as setup


class RuntimeLookup(TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.root = self.make("AzurLua")
        self.file = self.root / "status.json"

    def make(self, name):
        folder = self.base / name
        (folder / "mods").mkdir(parents=True)
        (folder / "runtime").mkdir()
        (folder / "runtime/bootstrap.lua").touch()
        return folder

    def test_missing_partial_reading_and_mismatch_are_distinct(self):
        self.assertEqual(game.probe([self.base / "absent"], 14), (None, "missing"))
        incomplete = self.base / "partial"
        incomplete.mkdir()
        (incomplete / "AzurLuaModManager.exe").touch()
        self.assertEqual(game.probe([incomplete], 14)[1], "incomplete")
        self.assertEqual(game.probe([self.root], 14)[1], "waiting")
        for value, reason in (
            ("{", "updating"), ("[]", "updating"),
            ('{"pid":15}', "other"), ('{"pid":14,"runtime":"loading"}', "starting"),
            ('{"pid":14,"runtime":"failed"}', "failed"),
            ('{"pid":"14","runtime":"ready"}', "ready"),
        ):
            self.file.write_text(value)
            self.assertEqual(game.probe([self.root], 14)[1], reason)
        with patch.object(game, "runtime_status", side_effect=PermissionError):
            self.assertEqual(game.probe([self.root], 14)[1], "access")

    def test_old_status_with_recycled_pid_cannot_connect(self):
        self.file.write_text('{"pid":14,"runtime":"ready"}')
        started = time.time()
        os.utime(self.file, (started - 30, started - 30))
        self.assertEqual(game.probe([self.root], 14, started), (self.root, "old"))
        other = self.make("data/AzurLua")
        (other / "status.json").write_text('{"pid":14,"runtime":"ready"}')
        self.assertEqual(game.probe(portable.runtime_dirs(self.base), 14, started), (other, "ready"))

    def test_standalone_install_before_any_manager_lookup(self):
        folder = self.make("Programs/AzurLuaModLoader")
        (folder / "status.json").write_text('{"pid":14,"runtime":"ready"}')
        with (patch.object(game, "executable", return_value=self.base / "game/AzurPromilia.exe"),
              patch.object(game, "process_started", return_value=1),
              patch.dict(os.environ, LOCALAPPDATA=str(self.base)),
              patch.object(game, "saved_root", return_value=None),
              patch.object(game, "settings_directories", side_effect=AssertionError)):
            self.assertEqual(game.session_root(14, None), folder)

    def dialog(self, *, restart=False, cancel=False):
        app = QApplication.instance() or QApplication([])
        error = game.MissingRuntime("等待", candidates=[self.root], cause="waiting", started=1)
        def update():
            self.file.write_text(json.dumps({"pid": 14, "runtime": "ready"}))
            if cancel:
                app.activeModalWidget().reject()
        guard = QTimer()
        guard.setSingleShot(True)
        guard.timeout.connect(lambda: app.activeModalWidget().reject() if app.activeModalWidget() else None)
        guard.start(3500)
        try:
            with (patch.object(game, "game_window", return_value=123),
                  patch.object(game, "process_started", return_value=2 if restart else 1)):
                QTimer.singleShot(160, update)
                return game.wait_runtime(None, 14, error)
        finally:
            guard.stop()

    def test_delayed_status_connects_without_user_click(self):
        self.assertEqual(self.dialog(), (self.root, None))

    def test_cancel_does_not_connect(self):
        self.assertEqual(self.dialog(cancel=True), (None, None))

    def test_restart_while_waiting_cannot_switch_process(self):
        with self.assertRaisesRegex(ValueError, "重新启动"):
            self.dialog(restart=True)


class SetupTest(TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(TemporaryDirectory()))
        self.file = self.base / "AzurLua-Setup.exe"
        data = b"MZ test data only"
        self.file.write_bytes(data)
        self.pin = hashlib.sha256(data).hexdigest()
        self.start = self.enterContext(patch.object(os, "startfile"))
        self.box = self.enterContext(patch("PySide6.QtWidgets.QMessageBox"))
        self.choice = self.enterContext(patch.object(setup, "select_package", return_value=(self.file, self.pin)))
        self.confirm = self.box.return_value.addButton.return_value
        self.box.return_value.clickedButton.return_value = self.confirm
        self.box.question.return_value = self.box.Yes
        self.enterContext(patch.object(setup, "PACKAGE", self.base / "absent.exe"))
        self.running = self.enterContext(patch.object(setup, "game_running", return_value=False))

    def test_no_launch_while_playing_or_after_restart(self):
        setup.setup_dialog(None, running=True)
        self.choice.assert_not_called()
        self.running.side_effect = [False, True]
        setup.setup_dialog(None)
        self.start.assert_not_called()

    def test_empty_or_mismatched_digest_or_cancel_never_launch(self):
        for digest in ("", "0" * 64, "bad", self.pin):
            self.choice.return_value = self.file, digest
            self.box.question.return_value = self.box.No
            setup.setup_dialog(None)
        self.start.assert_not_called()
        self.box.question.assert_called_once()

    def test_changed_after_user_confirmation_is_rejected(self):
        def replace(*args):
            self.file.write_bytes(b"MZ replacement")
            return self.box.Yes
        self.box.question.side_effect = replace
        setup.setup_dialog(None)
        self.start.assert_not_called()
        self.box.warning.assert_called_once()

    def test_open_verified_installer_only_after_confirmation(self):
        setup.setup_dialog(None)
        self.start.assert_called_once_with(self.file, "open", cwd=str(self.file.parent))

    def test_reject_wrong_file_type_and_source_archive(self):
        for name in ("unrelated.exe", "AzurLua-source.zip", "AzurLua.dll"):
            path = self.base / name
            path.write_bytes(self.file.read_bytes())
            with self.assertRaises(ValueError):
                setup.verify(path, self.pin)
        self.file.write_bytes(b"zip")
        with self.assertRaises(ValueError):
            setup.verify(self.file, hashlib.sha256(b"zip").hexdigest())
        self.start.assert_not_called()
