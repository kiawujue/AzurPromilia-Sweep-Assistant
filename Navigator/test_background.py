from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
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

    def test_steering_never_releases_forward_or_other_inputs(self):
        from travel import Travel

        with (patch.object(background, "enabled", True),
              patch.object(background, "channel", self.channel)):
            mover = Travel(Mock(), Mock())
            self.channel.key("left", True)
            mover.keys({87, 68})
            mover.keys({87, 65})
            mover.keys({87, 65})
            mover.keys({87})
            mover.clear()
        self.assertEqual([r[4] for r in self.rows], [
            "lmb", "D,W,lmb", "A,W,lmb", "W,lmb", "lmb",
        ])

    def test_ground_shift_never_starts_with_direction_or_after_forced_release(self):
        from combat import Inputs
        from travel import Travel
        import win32con as vk

        w, shift = ord("W"), vk.VK_SHIFT
        with (patch.object(background, "enabled", True),
              patch.object(background, "channel", self.channel)):
            driver = Mock()
            mover = Travel(driver, Mock())
            mover.keys({w, shift})
            self.assertEqual(mover.held, {w})
            driver.guard.side_effect = mover.clear
            mover.keys({w, shift})
            self.assertEqual(mover.held, {w})
            mover.clear()

            inputs = Inputs(Mock())
            inputs.press(w)
            inputs.driver.guard.side_effect = inputs.clear
            inputs.press(shift)
            self.assertFalse(inputs.held)
        self.assertEqual([r[4] for r in self.rows], ["W", "-", "W", "-", "W", "-"])

    def test_map_drag_does_not_press_left_mouse(self):
        c = self.channel
        c.send("point", 80, 90, 800, 600)
        c.key("mapdrag", True)
        c.send("point", 110, 140, 800, 600)
        c.key("mapdrag", False)
        self.assertEqual([r[4] for r in self.rows], ["-", "mapdrag", "mapdrag", "-"])
        self.assertFalse(c.held)

    def test_route_and_lock_recover_stalled_camera(self):
        from aiming import Aim
        from travel import Travel

        def frame(seq, moved=False):
            return SimpleNamespace(seq=seq, x=0, y=0, z=0, locked=False, mounted=False,
                                   forward=(1, 0, 0) if moved else (0, 0, 1))

        target = SimpleNamespace(x=5, y=0, z=0, entity=17, pet=10)
        with patch.object(background, "enabled", True), patch.object(background, "channel", self.channel):
            driver = Mock()
            mover = Travel(driver, Mock())
            mover.next = lambda f: frame(f.seq + 1, driver.turn.call_count >= 4)
            self.assertEqual(mover.align_route(frame(0), target).forward, (1, 0, 0))
            aim = Aim()
            turn = Mock()
            for i in range(5):
                self.assertFalse(aim.aligned(frame(i), target, turn, Mock()))
            self.assertTrue(aim.aligned(frame(5, True), target, turn, Mock()))
            self.assertEqual(turn.call_count, 4)
            self.assertEqual([r[3] for r in self.rows], ["recenter", "recenter"])

    def test_walk_accepts_feedback_on_last_camera_turn(self):
        from travel import Travel

        target = SimpleNamespace(x=5, y=0, z=0)
        frame = SimpleNamespace(seq=1, x=0, y=0, z=0, locked=False, mounted=False, forward=(0, 0, 1))
        aligned = SimpleNamespace(**dict(vars(frame), seq=3, forward=(1, 0, 0)))
        with patch.object(background, "enabled", True), patch.object(background, "channel", self.channel):
            mover = Travel(Mock(), Mock())
            mover.walking_corridor = True
            mover.next = Mock(side_effect=[frame, aligned])
            self.assertIs(mover.align_route(frame, target, attempts=1), aligned)
            self.assertEqual(mover.camera_retry_at, 0)

    def test_camera_reset_requires_fresh_samples_and_idle_mouse(self):
        with patch.object(background, "enabled", True), patch.object(background, "channel", self.channel):
            feedback = background.CameraFeedback()
            f = SimpleNamespace(seq=1, forward=(0, 0, 1), locked=False)
            for _ in range(8):
                self.assertFalse(feedback.recover(f, Mock()))
            self.channel.held = {"left", ord("W")}
            for f.seq in range(2, 9):
                self.assertFalse(feedback.recover(f, Mock()))
            self.channel.held.remove("left")
            for f.seq in range(9, 30):
                feedback.recover(f, Mock())
            self.assertFalse(self.rows)
            self.channel.held.clear()
            for f.seq in range(30, 50):
                feedback.recover(f, Mock())
            self.assertEqual([r[3:5] for r in self.rows], [["recenter", "-"]] * 2)

    def test_resume_motion_requires_exact_directional_hold_without_other_actions(self):
        c = self.channel
        for held in ({84}, {87, 84}, {87, "left"}, {16,87}, set()):
            c.held = set(held)
            self.assertFalse(c.resume_motion(held))
        c.held = {87,17}
        self.assertFalse(c.resume_motion({87}))
        self.assertTrue(c.resume_motion({87,17}))
        self.assertEqual(c.held, {87,17})
        self.assertEqual([row[3:5] for row in self.rows], [["resume","LeftCtrl,W"]])
        c.held = {32}
        self.assertTrue(c.resume_motion({32}))
        self.assertEqual(self.rows[-1][3:5], ["resume","Space"])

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

    def background_driver(self):
        driver = object.__new__(tracker.Driver)
        driver.pid = 123
        driver.guard = Mock()
        driver.pause = Mock()
        self.enterContext(patch.object(background, "enabled", True))
        self.enterContext(patch.object(background, "channel", self.channel))
        self.enterContext(patch.object(tracker, "log"))
        clock = self.enterContext(patch.object(background, "time"))
        ticks = iter(range(1000))
        clock.monotonic.side_effect = lambda: next(ticks) / 10
        clock.time_ns.side_effect = lambda: 1_000_000_000 * (1 + len(self.rows))
        return driver

    def test_interval_resume_retries_timeout_and_expiry_before_one_escape(self):
        driver = self.background_driver()
        self.reply = " old"

        def after_wait(delay):
            if len(self.rows) == 1:
                self.reply = " ERR reader.lua:216: Expired input\n"
            else:
                self.reply = " OK"

        driver.pause.side_effect = after_wait
        # Resume runs inside Driver.wait. Exercise the real menu confirmation
        # and the subsequent fresh group scan, mocking only the game frames.
        world = next(iter(tracker.WORLDS))
        frames = [
            SimpleNamespace(seq=seq, top_page="pageMainMenu" if seq < 3 else "pageMainCity",
                            mode="play", world=world, scene=world, groups_ready=True, groups={1: ()})
            for seq in (1, 2, 3, 13)
        ]
        with patch.object(tracker, "read", side_effect=frames) as reader:
            tracker.resume_interval(driver)
        self.assertEqual([r[3] for r in self.rows], ["probe"] * 3 + ["buttons"] * 2)
        self.assertEqual([r[4] for r in self.rows], ["-", "-", "-", "Escape", "-"])
        self.assertEqual({r[1] for r in self.rows}, {"123"})
        self.assertEqual(len({r[0] for r in self.rows}), 5)
        self.assertEqual(len({r[2] for r in self.rows[:3]}), 3)
        self.assertFalse(self.channel.failed)
        self.assertFalse(self.channel.held)
        self.assertEqual(reader.call_count, 4)

    def test_probe_retry_exhaustion_disables_channel_without_escape(self):
        driver = self.background_driver()
        self.reply = " old"
        with self.assertRaisesRegex(RuntimeError, "连续 5 次"):
            tracker.resume_interval(driver)
        self.assertEqual([r[3] for r in self.rows], ["probe"] * 5)
        self.assertTrue(self.channel.failed)
        self.assertIsNone(self.channel.pid)
        self.assertFalse((self.root / "bg.cmd").exists())

    def test_cancel_or_window_change_disarms_probe_retry(self):
        driver = self.background_driver()
        self.reply = " old"
        driver.guard.side_effect = [None, RuntimeError("游戏窗口已变化")]
        with self.assertRaisesRegex(RuntimeError, "游戏窗口已变化"):
            driver.focus_game()
        self.assertTrue(self.channel.failed)
        self.assertEqual(len(self.rows), 1)
        self.channel.bind(123)
        driver.guard.side_effect = None
        driver.pause.side_effect = RuntimeError("用户已停止")
        with self.assertRaisesRegex(RuntimeError, "用户已停止"):
            driver.focus_game()
        self.assertTrue(self.channel.failed)
        self.assertEqual(len(self.rows), 2)

    def test_bad_probe_and_unconfirmed_key_are_never_replayed(self):
        driver = self.background_driver()
        self.reply = " ERR Wrong process\n"
        with self.assertRaisesRegex(RuntimeError, "Wrong process"):
            driver.focus_game()
        self.channel.bind(123)
        self.reply = " old"
        with self.assertRaises(background.InputTimeout):
            driver.key(27)
        self.assertEqual([r[3] for r in self.rows], ["probe", "buttons"])
        self.assertTrue(self.channel.failed)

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

    def test_motion_heartbeat_waits_for_new_position_without_replaying_keys(self):
        from travel import Travel

        d = self.background_driver()
        d.h, d.deadline, d.spot, d.reset_at = 1230, float("inf"), SimpleNamespace(world=100), None
        d.check_stop = Mock()
        mover = Travel(d, Mock())
        mover.keys({87, 17})
        del d.guard
        self.channel.last -= 1
        self.reply = " old"
        original = self.channel.bind

        def resume(pid):
            original(pid)
            self.reply = " OK"

        stale = SimpleNamespace(seq=2, top_page="pageMainCity", world=100)
        current = SimpleNamespace(seq=3, top_page="pageMainCity", world=100)
        with (patch.object(tracker.win32process, "GetWindowThreadProcessId", return_value=(10, 123)),
              patch.object(self.channel, "bind", resume),
              patch.object(tracker, "read", side_effect=[stale, stale, current]),
              patch.object(tracker.water, "observe")):
            result = d.wait(after=1)
        self.assertIs(result, current)
        self.assertFalse(mover.held)
        self.assertEqual(d.interrupted, 1)
        self.assertFalse(self.channel.failed)
        self.assertEqual([r[3:5] for r in self.rows], [
            ["buttons", "LeftCtrl,W"], ["buttons", "LeftCtrl,W"], ["probe", "-"]])

    def test_motion_disconnect_stays_disarmed_if_stopped_or_window_replaced(self):
        d = self.background_driver()
        d.h, d.deadline = 1230, float("inf")
        d.check_stop = Mock()
        self.channel.held = {87}
        self.channel.last = -2
        self.reply = " old"
        with self.assertRaises(background.MotionLeaseTimeout) as timeout:
            self.channel.heartbeat()
        with patch.object(tracker.win32process, "GetWindowThreadProcessId", return_value=(10, 456)):
            with self.assertRaisesRegex(RuntimeError, "游戏窗口已变化"):
                d.reconnect_motion(timeout.exception)
        d.check_stop.side_effect = RuntimeError("用户已停止")
        with self.assertRaisesRegex(RuntimeError, "用户已停止"):
            d.reconnect_motion(timeout.exception)
        self.assertTrue(self.channel.failed)
        self.assertEqual(len(self.rows), 1)

    def test_chord_or_click_heartbeat_timeout_must_abort(self):
        self.background_driver()
        self.reply = " old"
        for code in (27, 70, 16, "left", "mapdrag"):
            self.channel.bind(123)
            self.channel.held = {code, 87}
            self.channel.last = -2
            with self.assertRaises(background.InputTimeout) as timeout:
                self.channel.heartbeat()
            self.assertNotIsInstance(timeout.exception, background.MotionLeaseTimeout)
            self.assertTrue(self.channel.failed)
        self.assertEqual(len(self.rows), 5)

    def test_short_background_stop_latched_between_driver_polls(self):
        import ctypes
        def tap(ptr, *args):
            ptr._obj.wParam = 1
            return 1
        user = Mock()
        user.PeekMessageW.side_effect = tap
        d = object.__new__(tracker.Driver)
        with (patch.object(background,"enabled",True),patch.object(ctypes.windll,"user32",user),
              patch.object(background.win32api, "GetAsyncKeyState",return_value=0)):
            watch = background.StopShortcut()
            try:
                d.stop_event = watch.pressed
                self.assertTrue(d.stop_event.wait(.4))
                with self.assertRaisesRegex(RuntimeError, "用户已停止"):
                    d.check_stop()
            finally:
                watch.close()
            user.UnregisterHotKey.assert_called_once_with(None,1)
            self.assertFalse(watch.thread.is_alive())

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

    def test_run_isolation_is_scoped_to_game_window_and_restores_on_stop(self):
        guard = background.RunIsolation(self.root)
        with (patch("game_connection.game_window", return_value=999),
              patch.object(background.win32process, "GetWindowThreadProcessId", return_value=(1, 123)),
              patch.object(background, "set_taskbar_peek") as peek):
            guard.refresh()
            self.assertFalse(guard.marker.exists())
            guard.start(123)
            self.assertEqual(guard.marker.read_text().split()[0], "123")
            peek.assert_called_once_with(999, True)
            guard.refresh()
            guard.close()
            guard.close()
            self.assertEqual([c.args for c in peek.call_args_list], [(999, True), (999, False)])
            self.assertFalse(guard.marker.exists())

    def test_run_isolation_does_not_modify_reused_window(self):
        guard = background.RunIsolation(self.root)
        with (patch("game_connection.game_window", return_value=999),
              patch.object(background.win32process, "GetWindowThreadProcessId", return_value=(1, 456)),
              patch.object(background, "set_taskbar_peek") as peek):
            guard.start(123)
            guard.close()
            peek.assert_called_once_with(999, True)
            self.assertFalse(guard.marker.exists())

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
