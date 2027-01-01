from contextvars import copy_context
from dataclasses import replace
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import model
import recovery
import tasks
import tracker
import world_map as wm
from test_demo import opened, SPOT


class MapRecoveryTests(TestCase):
    def setUp(self):
        self.big = replace(opened(), top_page=wm.BIG)
        self.area = replace(self.big, top_page=wm.AREA, mode="busy", seq=11)
        self.done = replace(self.big, scene=101, seq=12)
        self.driver = Mock()
        self.labels = Mock()
        labels = patch.object(wm, "MapLabels", return_value=self.labels)
        self.start_labels = labels
        self.log = Mock()

    def select(self, frames):
        it = iter(frames)
        def wait(predicate, *args, **options):
            frame = next(it)
            if isinstance(frame, Exception):
                raise frame
            self.assertTrue(predicate(frame))
            return frame
        self.driver.wait.side_effect = wait
        with self.start_labels:
            return wm.select_world(self.driver, self.big, 101, self.log)

    def test_missed_world_map_click_then_late_transition(self):
        result = self.select([self.big, wm.MapTimeout("迟到"), self.area, self.done])
        self.assertIs(result, self.done)
        self.assertEqual([c.args[-1] for c in self.labels.choose.call_args_list],
                         ["世界地图", model.WORLDS[101]])
        self.driver.key.assert_not_called()
        self.labels.close.assert_called_once()

    def test_missing_area_label_reopens_only_the_confirmed_selector(self):
        self.labels.choose.side_effect = [wm.MapTimeout("无按钮"), None, None]
        self.assertIs(self.select([self.area, self.area, self.big, self.area, self.done]), self.done)
        self.driver.key.assert_called_once_with(27)

    def test_target_loaded_after_timeout_no_duplicate_click(self):
        self.assertIs(self.select([self.area, wm.MapTimeout("加载慢"), self.done]), self.done)
        self.labels.choose.assert_called_once()
        self.driver.key.assert_not_called()

    def test_unknown_page_never_clicked_and_bounded(self):
        with self.assertRaisesRegex(wm.MapTimeout, "连续 3 次"):
            self.select([wm.MapTimeout("弹窗")] * 3)
        self.driver.key.assert_not_called()
        self.labels.choose.assert_not_called()
        self.labels.close.assert_called_once()

    def test_stop_propagates_immediately(self):
        with self.assertRaisesRegex(RuntimeError, "停止"):
            self.select([RuntimeError("停止")])
        self.assertEqual(self.driver.wait.call_count, 1)
        self.labels.close.assert_called_once()

    def test_small_jitter_allowed_but_fresh_frame_required(self):
        labels = wm.MapLabels()
        labels.sample = Mock(side_effect=[(1, (900, 400)), (1, (900, 400)), (2, (901, 401)),
                                          (3, (910, 410))])
        self.driver.click.side_effect = lambda f, p, verify: verify(f)
        with self.assertRaisesRegex(wm.MapTimeout, "坐标已变化"):
            labels.choose(self.driver, self.area, "新芽山谷")
        self.assertEqual(labels.sample.call_count, 4)
        self.assertEqual(self.driver.pause.call_count, 3)

    def test_retry_position_only_before_transfer(self):
        driver = object.__new__(tracker.Driver)
        driver.release_inputs = Mock()
        driver.key = Mock()
        driver.wait = Mock(side_effect=[self.big, replace(self.big, mode="play", top_page=wm.CITY)])
        driver._locate_and_transfer = Mock(side_effect=[recovery.MapPositionError("拖动"), self.done])
        with patch.object(tracker, "log"):
            self.assertIs(driver.transfer_from_map(SPOT, self.big, 5), self.done)
        driver.key.assert_called_once_with(ord("M"))
        driver._locate_and_transfer = Mock(side_effect=RuntimeError("传送已发送"))
        with self.assertRaisesRegex(RuntimeError, "传送已发送"):
            driver.transfer_from_map(SPOT, self.big, 5)
        driver._locate_and_transfer.assert_called_once()


class RecoveryTests(TestCase):
    def test_manual_stop_has_no_retry_advice_and_uncertain_reward_requires_review(self):
        self.assertEqual(recovery.stop_message(RuntimeError("用户已停止")), "用户已停止")
        self.assertIn("核对背包", recovery.stop_message(RuntimeError("宝箱领取未确认")))
        self.assertIn("写入权限", recovery.stop_message(PermissionError()))

    def test_changed_detail_does_not_send_escape_to_a_different_node(self):
        d = self.driver()
        d.key, d.pause = Mock(), Mock()
        source = replace(opened(), top_page=wm.BIG, selected=123, detail=True, in_battle=False)
        samples = iter([[replace(source,seq=11)],
                        [replace(source,seq=12,selected=555),replace(source,seq=13,selected=555)]])
        def wait(predicate, **options):
            for f in next(samples):
                if predicate(f):
                    return f
            raise options["timeout_error"]()
        d.wait = wait
        with patch.object(tracker,"log"), self.assertRaises(recovery.MapPositionError):
            d.close_map_detail(source)
        d.key.assert_called_once_with(27)

    def test_network_protocol_all_modes(self):
        for mode in ("map", "play", "busy"):
            data = f"1\nP\t100\t0\t0\t0\t1280\t720\t{mode}\nNETTIP\nNETWAIT\nNETCHECK\nEND\t100"
            f = model.parse(data)
            self.assertTrue(f.network_wait and f.network_checked and f.network_tip)
            self.assertIsNone(f.network_retry)
            self.assertFalse(model.parse(data.replace("NETTIP\n", "")).network_wait)

    def driver(self):
        d = object.__new__(tracker.Driver)
        d.release_inputs, d.check_stop, d.h, d.pid, d.spot = Mock(), Mock(), 12, 34, SPOT
        return d

    def test_wait_releases_keys_and_requires_three_fresh_clear_frames(self):
        d = self.driver()
        f = replace(opened(), mode="play", top_page="pageMainCity", network_checked=True)
        lost = replace(f, network_wait=True, network_tip=True)
        frames = [lost, f, f, model.StaleSnapshot(), replace(f, seq=11),
                  replace(f, seq=12), replace(f, seq=13)]
        with (patch.object(tracker, "read", side_effect=frames) as read,
              patch.object(tracker.win32process, "GetWindowThreadProcessId", return_value=(1,34)),
              patch.object(tracker.background, "enabled", False),
              patch.object(tracker, "log"), patch.object(tracker, "wall_time") as wall):
            wall.monotonic.side_effect = [1] * (1 + len(frames)) + [101]
            ctx = copy_context()
            result = ctx.run(d.check_network, lost)
            self.assertEqual(ctx.run(recovery.clock._excluded.get), 100)
        self.assertEqual(result.seq, 13)
        self.assertEqual(read.call_count, len(frames))
        self.assertFalse(d.waiting_network)
        d.release_inputs.assert_called_once()

    def test_network_wait_has_independent_wall_limit(self):
        d = self.driver()
        with (patch.object(tracker, "log"), patch.object(tracker, "wall_time") as wall,
              self.assertRaises(recovery.NoProgress)):
            wall.monotonic.side_effect = [1, 1 + recovery.NETWORK_LIMIT]
            d.check_network(replace(opened(), network_wait=True, network_tip=True))
        d.release_inputs.assert_called_once()
        self.assertTrue(d.waiting_network)

    def test_repeated_pages_and_fresh_frames_cannot_extend_idle_wait(self):
        w = recovery.ProgressWatch()
        f = replace(opened(), mode="play", top_page="pageMainCity")
        w.check(lambda: f, 1)
        w.check(opened, 2)
        w.check(lambda: replace(f, seq=33), 90)
        with self.assertRaises(recovery.NoProgress):
            w.check(opened, 2 + recovery.NO_PROGRESS_LIMIT)

    def test_movement_combat_and_confirmations_extend_progress(self):
        w = recovery.ProgressWatch()
        f = replace(opened(), mode="play", top_page="pageMainCity", in_battle=True,
                    target_hp=(9, 100))
        w.check(lambda: f, 1)
        w.check(lambda: replace(f, x=f.x + 5), 101)
        w.check(lambda: replace(f, target_hp=(9, 45)), 201)
        self.assertEqual(w.since, 201)
        w.check(lambda: f, 301)
        self.assertEqual(w.since, 201)
        with patch.object(recovery.clock, "monotonic", return_value=302):
            w.mark()
        w.check(lambda: None, 400)
        with self.assertRaises(recovery.NoProgress):
            w.check(lambda: None, 422)

    def test_guard_releases_keys_even_when_local_actions_renew_deadlines(self):
        d = self.driver()
        d.check_network = Mock()
        d.progress_watch = recovery.ProgressWatch()
        with (patch.object(tracker, "read", return_value=opened()),
              patch.object(tracker.time, "monotonic", side_effect=[1, 105, 122])):
            for now in (1, 105):
                d.deadline = now + 180
                d.guard(False)
            with self.assertRaises(recovery.NoProgress):
                d.guard(False)
        d.release_inputs.assert_called_once()

    def test_can_stop_while_waiting(self):
        d = self.driver()
        d.check_stop.side_effect = RuntimeError("用户已停止")
        with patch.object(tracker, "log"), self.assertRaisesRegex(RuntimeError, "用户已停止"):
            d.check_network(replace(opened(), network_wait=True, network_tip=True))
        self.assertTrue(d.waiting_network)
        d.release_inputs.assert_called_once()

    def test_data_timeout_retries_once_but_not_cancellation(self):
        d = Mock()
        d.wait.side_effect = [recovery.DataTimeout(), 42]
        self.assertEqual(recovery.wait_data(d, bool, 1, "数据", Mock()), 42)
        d.release_inputs.assert_called_once()
        d.wait.side_effect = RuntimeError("已停止")
        with self.assertRaisesRegex(RuntimeError, "已停止"):
            recovery.wait_data(d, bool, 1, "数据", Mock())
        self.assertEqual(d.wait.call_count, 3)

    def test_deferred_step_advances_only_after_confirmed_pause(self):
        for code, stopping in [(recovery.DEFERRED_SWEEP, False), (1, False),
                               (recovery.DEFERRED_SWEEP, True)]:
            panel = SimpleNamespace(active=True, stopping=stopping, worker=Mock(), phase="sweep",
                worker_finished=Mock(), items=[(100, "族", 1, None)] * 2, pos=0, round=1,
                deferred=0, skipped=0, finish=Mock(), menu_worker=Mock(), record_event=Mock(),
                run_message=Mock())
            panel.next_item = lambda **kw: tasks.Tasks.next_item(panel, **kw)
            with (patch.object(tasks, "finished", return_value=True),
                  patch.object(tasks.win32process, "GetExitCodeProcess", return_value=code),
                  patch.object(tasks, "last_message", return_value="超时"),
                  patch.object(tasks.background, "reset_shortcut")):
                tasks.Tasks.advance(panel)
            if code == 1 or stopping:
                panel.finish.assert_called_once()
                panel.menu_worker.assert_not_called()
            else:
                self.assertEqual((panel.pos, panel.skipped, panel.deferred), (1,1,1))
                panel.menu_worker.assert_called_once_with("resuming")

    def test_network_click_only_after_two_samples_and_recheck(self):
        d = self.driver()
        normal = replace(opened(), mode="play", top_page="pageMainCity", network_checked=True)
        lost = replace(normal, network_tip=True, network_wait=True, network_retry=(630, 441))
        frames = [lost, replace(lost, seq=11), replace(lost, seq=12), replace(lost, seq=13),
                  normal, replace(normal, seq=11), replace(normal, seq=12)]
        def click(current, xy, verify):
            self.assertTrue(verify(current))
            self.assertFalse(verify(normal))
            self.assertFalse(verify(replace(current, network_retry=(631, 450))))
            return True
        d.click = Mock(side_effect=click)
        with (patch.object(tracker, "read", side_effect=frames),
              patch.object(tracker.win32process, "GetWindowThreadProcessId", return_value=(1,34)),
              patch.object(tracker.gui, "GetForegroundWindow", return_value=d.h),
              patch.object(tracker.background, "enabled", False),
              patch.object(tracker, "log"), patch.object(tracker, "wall_time") as wall):
            wall.monotonic.return_value = 42
            copy_context().run(d.check_network, lost)
        d.click.assert_called_once()
        self.assertEqual(d.click.call_args.args[1], (630, 441))

    def test_retry_coordinate_requires_wait_and_bounds(self):
        text = ("2\nP\t100\t0\t0\t0\t1280\t720\tplay\nNETTIP\nNETWAIT\n"
                "NETCONNECT\t600\t320\nNETCHECK\nEND\t100")
        self.assertEqual(model.parse(text).network_retry, (600, 320))
        for broken in (text.replace("NETWAIT\n", ""), text.replace("NETTIP\n", ""),
                       text.replace("320", "800"), text.replace("600", "-6")):
            self.assertIsNone(model.parse(broken).network_retry)
