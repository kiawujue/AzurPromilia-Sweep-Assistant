from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import os

import background
import bridge
import tracker


class BackgroundTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.channel = background.Channel(self.root)
        self.channel.bind(123)
        self.rows = []
        self.reply = " OK"
        replace = os.replace

        def respond(src, dst):
            replace(src, dst)
            row = dst.read_text("ascii").split()
            self.rows.append(row)
            (self.root / "bg.ack").write_text(row[0] + self.reply, "utf8")

        self.enterContext(patch.object(background.os, "replace", respond))

    def test_held_input(self):
        c = self.channel
        c.key(87, True)
        c.key("left", True)
        c.send("point", 70, 50, 800, 600)
        c.key(87, False)
        c.key("left", False)
        self.assertEqual([r[4] for r in self.rows], ["W", "W,lmb", "W,lmb", "lmb", "-"])
        self.assertEqual(self.rows[2][5:], ["70", "50", "800", "600"])
        self.assertFalse((self.root / "bg.cmd").exists())

    def test_map_drag_does_not_press_left_mouse(self):
        c = self.channel
        c.send("point", 80, 90, 800, 600)
        c.key("mapdrag", True)
        c.send("point", 110, 140, 800, 600)
        c.key("mapdrag", False)
        self.assertEqual([r[4] for r in self.rows], ["-", "mapdrag", "mapdrag", "-"])
        self.assertFalse(c.held)

    def test_error_disables_input(self):
        self.reply = " ERR unsupported\n"
        with self.assertRaisesRegex(RuntimeError, "unsupported"):
            self.channel.key(87, True)
        self.assertFalse(self.channel.held)
        with self.assertRaises(RuntimeError):
            self.channel.send("turn", 1, 2)
        self.assertEqual(len(self.rows), 1)
        self.assertTrue(self.channel.failed)
        self.channel.bind(123)
        self.assertFalse(self.channel.failed)

    def test_wrong_ack(self):
        self.reply = " old"
        with self.assertRaisesRegex(RuntimeError, "无响应"):
            self.channel.send("probe")
        self.assertIsNone(self.channel.pid)
        self.assertFalse((self.root / "bg.cmd").exists())

    def test_check_map(self):
        frames = [SimpleNamespace(mode=mode, seq=i, top_page="")
                  for i, mode in enumerate(("play", "map", "play"))]
        with (patch.object(background, "Channel", return_value=self.channel),
              patch("model.game_pid", return_value=123), patch("model.read", side_effect=frames)):
            background.check_map()
        self.assertEqual([r[4] for r in self.rows], ["-", "M", "-", "Escape", "-"])

    def test_guard_does_not_need_focus(self):
        d = object.__new__(tracker.Driver)
        d.h, d.pid, d.deadline = 99, 123, float("inf")
        with (patch.object(background, "enabled", True),
              patch.object(d, "check_stop"), patch.object(d, "check_daily_popup"),
              patch.object(tracker.win32process, "GetWindowThreadProcessId", return_value=(1, 123)),
              patch.object(background.channel, "heartbeat") as beat):
            d.guard()
            beat.assert_called_once()

    def test_only_ctrl_f5_stops_background(self):
        keys = background.win32con
        with patch.object(background,"enabled",True), patch.object(background.win32api, "GetAsyncKeyState") as key:
            for pressed, expected in [
                ({keys.VK_ESCAPE},False), ({keys.VK_F5},False), ({keys.VK_CONTROL},False),
                ({keys.VK_CONTROL,keys.VK_F5},True)
            ]:
                key.side_effect=lambda vk: 0x8000 if vk in pressed else 0
                self.assertEqual(background.stop_pressed(),expected)

    def test_input_uses_only_background_channel(self):
        from combat import Inputs
        from travel import Travel
        from unittest.mock import Mock
        driver = object.__new__(tracker.Driver)
        driver.guard=Mock()
        driver.spot=None
        driver.check_daily_popup=Mock()
        with (
            patch.object(background, "enabled", True),
            patch.object(background, "channel",self.channel),
            patch.object(tracker.api,"mouse_event",side_effect=AssertionError("desktop mouse")),
            patch.object(tracker.api,"keybd_event",side_effect=AssertionError("desktop key")),
            patch.object(tracker.api,"SetCursorPos",side_effect=AssertionError("desktop cursor")),
            patch.object(tracker.gui,"SetForegroundWindow",side_effect=AssertionError("focus")),
        ):
            driver.focus_game()
            driver.move(SimpleNamespace(width=800,height=600),50,40)
            driver.scroll_interaction(1)
            mover=Travel(driver,Mock())
            mover.keys([87])
            mover.keys()
            controls=Inputs(driver)
            controls.turn(1,2)
            controls.press("left")
            controls.clear()
            self.assertEqual([r[3] for r in self.rows],
                             ["probe","point","wheel","buttons","buttons","turn","buttons","buttons"])
            self.assertFalse(self.channel.held)

    def test_session(self):
        (self.root / "mods").mkdir()
        (self.root / "runtime").mkdir()
        (self.root / "runtime/bootstrap.lua").touch()
        session = bridge.Session(self.root)
        try:
            session.connect()
            self.assertNotIn("KiboBackground",(session.folder / "reader.lua").read_text("utf8"))
            session.close()
            session.connect(background=True)
            lua = (session.folder / "reader.lua").read_text("utf8")
            self.assertIn("KiboBackground", lua)
            self.assertNotIn("__PROFILE__", lua)
        finally:
            session.close()
        self.assertFalse(session.folder.exists())
