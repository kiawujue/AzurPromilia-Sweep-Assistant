"""Window-level integration of the responsive catalogue and page shortcuts."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QEvent, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import app
import model
import route_book
import tasks
from test_combat import state


class WindowTests(TestCase):
    def setUp(self):
        self.qt = QApplication.instance() or QApplication([])
        folder = Path(self.enterContext(TemporaryDirectory()))
        for name, value in [
            ("game_pid", lambda: 1),
            ("read", state),
            ("STATE", folder / "nav.txt"),
            ("BOSS_SETTING", folder / "boss.json"),
            ("Tasks", lambda host: tasks.Tasks(host, folder / "tasks.json")),
        ]:
            self.enterContext(patch.object(app, name, value))
        self.enterContext(patch.object(route_book, "CACHE", folder / "plans"))
        catalog = {
            k: v
            for k, v in model.spawn_groups().items()
            if v.object_id in (4500229, 4500030, 6100086)
        }
        self.enterContext(patch.object(app, "spawn_groups", return_value=catalog))
        self.u = app.App(folder / "history.json")
        self.u.timer.stop()
        self.u.setAttribute(Qt.WA_DontShowOnScreen, self.qt.platformName() != "offscreen")
        self.u.show()
        self.addCleanup(self.dispose)

    def dispose(self):
        self.u.hide()
        self.u.close()
        self.u.deleteLater()
        self.qt.sendPostedEvents(None, QEvent.DeferredDelete)

    def resize(self, width, height):
        self.u.resize(width, height)
        for _ in range(4):
            self.qt.processEvents()

    def test_connection_waits_for_new_reader_and_cleans_up(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ):
            root = Path(tmp)
            (root / "mods").mkdir()
            (root / "runtime").mkdir()
            (root / "runtime/bootstrap.lua").touch()
            status = root / "status.json"
            status.write_text('{"pid":42,"mods":[]}')
            u = self.u
            u.session = app.Session(root)
            with (
                patch("game_connection.resolve", return_value=(42, root)),
                patch.object(model, "ROOT", root),
                patch.object(app, "game_pid", model.game_pid),
                patch.object(app, "read", return_value=state()) as read,
            ):
                try:
                    u.attach()
                    read.assert_not_called()
                    self.assertIsNone(u.frame)
                    self.assertEqual(u.connect.text(), "连接中…")
                    self.assertTrue((u.session.folder / "mod.ini").is_file())
                    status.write_text(json.dumps({
                        "pid": 42, "mods": [{"id": model.READER_ID, "state": "running"}]
                    }))
                    u.poll()
                    read.assert_called_once()
                    self.assertIsNotNone(u.frame)
                    self.assertEqual(u.connect.text(), "已连接")
                    self.assertEqual(u.game_pid, 42)
                finally:
                    u.close()
            self.assertFalse(list((root / "mods").iterdir()))

    def test_reader_restarts_in_background_and_waits_for_live_data(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        (root / "mods").mkdir()
        (root / "runtime").mkdir()
        (root / "runtime/bootstrap.lua").touch()
        status = root / "status.json"
        session = self.u.session = app.Session(root)
        session.connect()
        self.addCleanup(session.close)
        self.enterContext(patch.dict(os.environ, KIBO_GAME_PID="42"))
        self.enterContext(patch.object(model, "ROOT", root))
        self.enterContext(patch.object(app, "game_pid", model.game_pid))
        failure = {"id": model.READER_ID, "state": "failed",
                   "message": "Lua callback exceeded its 100 ms execution budget"}
        status.write_text(json.dumps({"pid": 42, "runtime": "ready", "mods": [failure]}))
        with patch("bridge.time.monotonic", return_value=10):
            self.u.poll()
        self.assertEqual(self.u.connect.text(), "重载中…")
        self.assertIsNone(self.u.frame)
        self.assertFalse((session.folder / "mod.ini").exists())
        status.write_text('{"pid":42,"runtime":"ready","mods":[]}')
        os.utime(status, (status.stat().st_mtime + 1,)*2)
        with patch("bridge.time.monotonic", return_value=12):
            self.u.poll()
        self.assertIsNone(self.u.frame)
        self.assertTrue((session.folder / "mod.ini").exists())
        failure.update(state="running", message="")
        status.write_text(json.dumps({"pid": 42, "runtime": "ready", "mods": [failure]}))
        self.u.poll()
        self.assertIsNotNone(self.u.frame)
        self.assertEqual(self.u.connect.text(), "已连接")

    def test_sweep_buttons_fit_beside_long_family_name(self):
        u = self.u
        u.title.setText("乌尔·狼神降临族")
        self.resize(1030, 600)
        self.assertGreaterEqual(u.title.height(), u.title.heightForWidth(u.title.width()))
        for action in (u.test_path_button, u.sweep_button):
            self.assertTrue(action.isVisible())
            self.assertGreaterEqual(action.width(), action.sizeHint().width())
            self.assertTrue(action.parentWidget().rect().contains(action.geometry()))

    def test_resize_keeps_current_selection_and_system_editor(self):
        u = self.u
        self.resize(1420, 840)
        self.assertEqual(u.pets.columnCount(), 5)
        u.pets.setCurrentCell(*divmod(len(u.ids) - 1, 5))
        self.assertTrue(u.pen.isEnabled())
        u.pen.click()
        pet, shape = u.pet, u.chart.shape
        for width, cols in [(1030, 3), (1230, 4), (1420, 5)]:
            with self.subTest(width=width):
                self.resize(width, 600)
                self.assertEqual(u.pets.columnCount(), cols)
                self.assertEqual(u.pet, pet)
                self.assertIs(u.chart.shape, shape)
                self.assertTrue(u.chart.editing)
                self.assertEqual(
                    u.pets.currentRow() * cols + u.pets.currentColumn(), u.ids.index(pet)
                )
        u.cancel_system()

    def test_search_empty_state_and_task_exit_confirmation(self):
        u = self.u
        self.resize(1030, 600)
        u.search.setText("未收录奇波")
        self.assertTrue(u.no_matches.isVisible())
        self.assertFalse(u.pets.isVisible())
        self.assertFalse(u.sweep_button.isEnabled() and u.path)
        u.search.clear()
        self.assertTrue(u.pets.isVisible())
        self.assertFalse(u.no_matches.isVisible())
        u.pages.button(2).click()
        t = u.tasks
        t.name.setText("巡游")
        t.show_add()
        t.apply_button.click()
        self.assertTrue(t.items)
        with patch.object(app.QMessageBox, "question", return_value=app.QMessageBox.Cancel):
            self.assertFalse(u.close())
            self.assertTrue(u.isVisible())
        with patch.object(app.QMessageBox, "question", return_value=app.QMessageBox.Save):
            self.assertTrue(u.close())
            self.assertTrue(t.file.exists())

    def test_keyboard_search_and_navigation_are_scoped_to_the_visible_page(self):
        u = self.u
        self.resize(1230, 680)
        if self.qt.platformName() != "offscreen":
            self.qt.setActiveWindow(u)
        u.pages.button(0).setFocus()
        QTest.keyClick(u, Qt.Key_F, Qt.ControlModifier)
        self.assertTrue(u.search.hasFocus())
        for index in range(6):
            self.assertTrue(u.pages.button(index).shortcut().isEmpty())
            QTest.keyClick(u.search, Qt.Key_1 + index, Qt.ControlModifier)
            self.assertEqual(u.stack.currentIndex(), 0)
        QTest.mouseClick(u.pages.button(2), Qt.LeftButton)
        QTest.qWait(135)
        self.assertEqual(u.stack.currentIndex(), 2)
        t = u.tasks
        t.show_add()
        t.world.setFocus()
        QTest.keyClick(t.world, Qt.Key_F, Qt.ControlModifier)
        self.assertTrue(t.search.hasFocus())
        QTest.keyClick(t.search, Qt.Key_Escape)
        self.assertIs(t.pages.currentWidget(), t.main)
