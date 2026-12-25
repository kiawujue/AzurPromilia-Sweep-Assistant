"""Simulate the handoff from combat to travel and the final menu action."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import win32con as vk

import catch_rules
import catching
import model
import rotation as rot
import tracker
from test_catching import FIRST, SPOT, scan
from test_combat import state
from test_route_capture import OTHER, field


class SweepExitTests(TestCase):
    def setUp(self):
        self.enterContext(patch.object(tracker, "log"))
        self.enterContext(
            patch("win32api.keybd_event", side_effect=AssertionError("unexpected input"))
        )
        self.d = object.__new__(tracker.Driver)
        self.d.key = Mock()
        self.d.spot = SPOT
        self.d.wait = Mock()
        self.f = replace(state(), in_battle=False, locked=0, seq=10)

    def stalled_game(self):
        self.d.deadline = 100
        self.d.h, self.d.pid = 77, 11
        self.now = 0

        def advance(seconds):
            self.now += seconds

        self.enterContext(patch.object(tracker.time, "monotonic", side_effect=lambda: self.now))
        self.enterContext(patch.object(tracker.time, "sleep", side_effect=advance))
        self.enterContext(patch.object(tracker.api, "GetAsyncKeyState", return_value=0))
        self.enterContext(patch.object(tracker, "CANCEL", Mock(exists=lambda: False)))
        self.enterContext(
            patch.object(tracker.win32process, "GetWindowThreadProcessId", return_value=(1, 11))
        )
        return self.enterContext(patch.object(tracker.gui, "GetForegroundWindow", return_value=77))

    def test_focus_recovery_releases_all_controls_and_requires_fresh_frames(self):
        foreground = self.stalled_game()
        foreground.side_effect = lambda: 55 if self.now < 4 else 77
        travel = tracker.Travel(self.d, Mock())
        travel.held.add(ord("W"))
        combat = tracker.Inputs(self.d)
        combat.held.add("left")
        with (
            patch.object(tracker.api, "keybd_event") as key,
            patch.object(tracker.api, "mouse_event") as mouse,
            patch.object(
                tracker, "read", side_effect=[self.f, self.f, replace(self.f, seq=11)]
            ) as read,
        ):
            self.d.guard()
        self.assertEqual(read.call_count, 3)
        self.assertEqual(key.call_args.args[2], vk.KEYEVENTF_KEYUP)
        mouse.assert_called_once_with(vk.MOUSEEVENTF_LEFTUP, 0, 0)
        self.assertFalse(travel.held or combat.held)
        self.assertGreater(self.d.deadline, 104)

    def test_stop_during_lost_focus_does_not_force_foreground(self):
        self.stalled_game().return_value = 55
        tracker.CANCEL.exists = lambda: self.now > 0.3
        with patch.object(tracker.gui, "SetForegroundWindow") as focus:
            with self.assertRaisesRegex(RuntimeError, "用户已停止"), tracker.sweep_session(self.d):
                self.d.guard()
            focus.assert_not_called()
        self.d.key.assert_not_called()

    def test_focus_timeout_and_pid_change_are_bounded(self):
        self.stalled_game().return_value = 55
        with self.assertRaisesRegex(RuntimeError, "恢复超时"):
            self.d.guard()
        self.assertLess(self.now, tracker.RECOVERY_SECONDS + 0.2)
        tracker.win32process.GetWindowThreadProcessId.return_value = (1, 12)
        with self.assertRaisesRegex(RuntimeError, "窗口已变化"):
            self.d.guard()

    def test_frozen_position_recovers_after_original_timeout(self):
        self.stalled_game()
        self.d.spot = replace(SPOT, world=self.f.world)

        def read():
            if self.now < 3:
                return self.f
            if self.now < 8:
                raise model.StaleSnapshot()
            return replace(self.f, seq=11)

        with patch.object(tracker, "read", side_effect=read):
            f = tracker.Driver.wait(self.d, after=10, timeout=0.85)
        self.assertEqual(f.seq, 11)
        self.assertEqual(self.d.interrupted, 1)
        self.assertGreater(self.d.deadline, 107)

    def test_reader_stop_releases_movement_immediately_and_accepts_restarted_sequence(self):
        self.stalled_game()
        self.d.spot = replace(SPOT, world=self.f.world)
        mover = tracker.Travel(self.d, Mock(), transit=True)
        mover.held.add(ord("W"))

        def read():
            if self.now == 0:
                raise model.ReaderStopped()
            self.assertFalse(mover.held)
            if self.now < 2:
                raise model.StaleSnapshot()
            return replace(self.f, seq=1)

        with patch.object(tracker.api, "keybd_event") as key, patch.object(tracker, "read", read):
            frame = tracker.Driver.wait(self.d, after=1451, timeout=0.85)
        self.assertEqual(key.call_args.args[2], vk.KEYEVENTF_KEYUP)
        self.assertEqual(frame.seq, 1)
        self.assertEqual(self.d.interrupted, 1)

    def test_late_dismount_never_toggles_mount_twice(self):
        mounted = replace(
            field(FIRST), mount=6, groups_ready=True, groups={FIRST.obj: (FIRST.group, "1", "L")}
        )
        self.d.wait.side_effect = [mounted, TimeoutError(), replace(mounted, mount=0)]
        mover = tracker.Travel(self.d, Mock(), transit=True)
        self.assertFalse(mover.dismount().mounted)
        self.d.key.assert_called_once_with(ord("T"))

    def test_capture_feed_resync_after_network_delay_never_throws(self):
        self.stalled_game()
        runner = catching.Catcher(self.d, {}, Mock())
        runner.feed = Mock()
        runner.feed.read.side_effect = lambda f: "fresh"

        def snapshot(**kwargs):
            if self.now < 4:
                raise model.StaleSnapshot()
            return 1, replace(self.f, world=SPOT.world), 0

        with patch.object(model, "read_snapshot", side_effect=snapshot):
            self.assertEqual(runner.sample()[1], "fresh")
        self.assertEqual(self.d.interrupted, 1)
        self.d.key.assert_not_called()

    def test_cached_alive_without_actor_skips_landing_until_live_scan(self):
        live = replace(
            field(FIRST), mount=6, groups_ready=True, groups={FIRST.obj: (FIRST.group, "1", "L")}
        )
        missing = replace(live, monsters={}, foes={}, seq=10)

        def wait(check, *args, **kwargs):
            self.assertFalse(check(replace(missing, seq=13)))
            self.assertFalse(check(replace(missing, seq=13)))
            self.assertFalse(check(replace(missing, seq=16)))
            self.assertTrue(check(replace(missing, seq=19)))
            return missing

        self.d.wait.side_effect = wait
        self.assertFalse(tracker.confirm_spawn(self.d, SPOT, missing))
        self.d.wait.side_effect = None
        self.d.wait.return_value = live
        self.assertTrue(tracker.confirm_spawn(self.d, SPOT, missing))
        self.assertTrue(tracker.confirm_spawn(self.d, SPOT, live))
        self.d.key.assert_not_called()

    def test_first_action_not_party_order_and_retry_after_rollback(self):
        switched = replace(self.f, current=102, seq=11)
        self.d.wait.side_effect = [
            replace(self.f, seq=9),
            switched,
            replace(self.f, seq=12),
            replace(switched, seq=13),
            replace(switched, seq=14),
        ]
        with patch.object(tracker, "SWITCH_RETRY", 0):
            f = self.d.prepare_opener(rot.DEFAULT, self.f)
        self.assertEqual(f.seq, 14)
        self.assertEqual(self.d.key.call_args_list, [call(ord("2"))] * 2)

    def test_loop_only_and_already_selected(self):
        plan = replace(rot.DEFAULT, steps=(), loop=(rot.Step(rot.MAPLE, "attack"),))
        switched = replace(self.f, current=103, seq=12)
        self.d.wait.side_effect = [switched, replace(switched, seq=13)]
        self.d.prepare_opener(plan, self.f, confirmed_idle=True)
        self.d.prepare_opener(plan, switched, confirmed_idle=True)
        self.d.key.assert_called_once_with(ord("3"))

    def test_reentering_combat_preempts_switch(self):
        hit = replace(self.f, in_battle=True, seq=11)
        self.d.wait.return_value = hit
        self.assertIs(self.d.prepare_opener(rot.DEFAULT, self.f), hit)
        self.d.key.assert_not_called()
        self.assertIs(self.d.prepare_opener(rot.DEFAULT, self.f, confirmed_idle=True), hit)
        self.d.key.assert_called_once_with(ord("2"))

    def test_wrong_floor_reapproaches_under_canopy_and_releases_walk(self):
        spot = next(p for p in model.spawn_groups().values() if p.object_id == 6101224)
        upper = replace(
            self.f,
            world=100,
            x=spot.x,
            y=spot.y + 15,
            z=spot.z,
            forward=(0, 0, 1),
            groups={spot.object_id: (spot.group_id, "1", "L")},
        )
        lower = replace(upper, z=upper.z - 10, y=spot.y)
        reached = replace(lower, z=spot.z - 4)
        mover = Mock()
        mover.approach.return_value = replace(lower, mount=6)
        mover.dismount.return_value = lower
        mover.next.return_value = reached
        self.assertIs(tracker.lower_approach(mover, spot, lower, True), lower)
        self.assertIs(tracker.lower_approach(mover, spot, upper, True), reached)
        mover.dismount.assert_called_once()
        self.assertEqual(mover.keys.call_args_list, [call({ord("W")}), call()])

    def test_canopy_descent_only_walks_toward_verified_lower_member(self):
        s = next(p for p in model.spawn_groups().values() if p.object_id == 6100233)
        p = s.sites[0]
        actor = model.Monster(100, p.pet, s.x, s.y, s.z + 5)
        upper = replace(
            self.f,
            world=s.world,
            x=s.x,
            y=s.y + 12,
            z=s.z,
            forward=(0, 0, 1),
            scanned=True,
            foes={100: (p.object_id, p.group_id, p.slot)},
            monsters={100: actor},
            groups={s.object_id: (s.group_id, "11", "L")},
            motion_ms=None,
        )
        mover = Mock()
        lower = replace(upper, z=s.z + 3, y=s.y)
        mover.next.return_value = lower
        self.assertIs(tracker.lower_approach(mover, s, upper, True), lower)
        mover.keys.assert_any_call({ord("W")})
        self.assertEqual(mover.keys.call_args_list[-1], call())
        mover.dismount.assert_not_called()
        mover.reset_mock()
        empty = replace(upper, monsters={})
        self.assertIs(tracker.lower_approach(mover, s, empty, False), empty)
        mover.keys.assert_not_called()

    def blue_spike_landing(self, dy):
        spot = next(s for s in model.spawn_groups().values() if s.object_id == 6600384)
        actor = model.Monster(100420, spot.pet, spot.x, spot.y, spot.z + 4)
        frame = replace(
            self.f, world=spot.world, scene=spot.world, x=spot.x, y=spot.y + dy, z=spot.z,
            forward=(0, 0, 1), scanned=True, motion_ms=None,
            foes={actor.entity: (spot.object_id, spot.group_id, 1)},
            monsters={actor.entity: actor}, groups={spot.object_id: (spot.group_id, "11", "L")},
        )
        return spot, frame

    def test_priority_capture_descends_before_fight_on_blue_spike_route(self):
        spot, upper = self.blue_spike_landing(23)
        lower = replace(upper, z=spot.z + 3, y=spot.y)
        driver = Mock()
        driver.wait.return_value = replace(upper, mount=6)
        with (
            patch.object(tracker.rotation, "load", return_value=rot.DEFAULT),
            patch.object(tracker.rotation, "blocker", return_value=""),
            patch.object(tracker.catch_rules, "load", return_value=catch_rules.Rules(any_special=True)),
            patch.object(tracker, "Travel") as travel,
            patch.object(tracker, "Catcher") as catcher,
            patch.object(tracker, "fight_site") as fight,
        ):
            mover = travel.return_value
            mover.dismount.side_effect = lambda **kw: setattr(driver.wait, "return_value", upper)

            def descend(f):
                driver.wait.return_value = lower
                return lower

            def check_floor(*args, **kwargs):
                self.assertIs(driver.wait.return_value, lower)
                return True

            mover.next.side_effect = descend
            fight.side_effect = check_floor
            catcher.return_value.__enter__.return_value.pending.return_value = True
            tracker.Driver.run_sweep(driver, [spot.line], spot.pet, [spot.line], 1010010, [1010010])
            mover.dismount.assert_called_once_with(capture=True)
            mover.keys.assert_any_call({ord("W")})
            self.assertEqual(mover.keys.call_args_list[-1], call())
            mover.next.assert_called_once_with(upper)
            fight.assert_called_once()

    def test_special_capture_never_aims_when_still_on_shelf(self):
        spot, upper = self.blue_spike_landing(19)
        self.d.wait.return_value = upper
        with (
            patch.object(tracker, "Travel") as travel,
            patch.object(tracker, "Catcher") as catcher,
        ):
            mover = travel.return_value
            mover.next.side_effect = [
                replace(upper, x=upper.x + dx, z=upper.z + dz)
                for dx, dz in [(0, 10), (-10, 0), (10, 0), (0, -10)]
            ]
            with self.assertRaisesRegex(tracker.RetrySegment, "6600384"):
                tracker.capture_station(self.d, spot, {}, set())
            self.assertEqual(mover.next.call_count, 4)
            self.assertEqual(mover.keys.call_args_list[-1], call())
            catcher.assert_not_called()

    def test_hovering_bats_allow_all_three_logged_landings(self):
        spot = next(s for s in model.spawn_groups().values() if s.object_id == 4500009)
        frame = replace(
            self.f, world=spot.world, x=spot.x + 2.4, z=spot.z, mount=0,
            groups={spot.object_id: (spot.group_id, "111", "L")},
            monsters={i: model.Monster(i, p.pet, p.x, p.y, p.z)
                      for i, p in enumerate(spot.sites, 1)},
            foes={i: (p.object_id, p.group_id, p.slot) for i, p in enumerate(spot.sites, 1)},
        )
        with patch.object(tracker, "lower_approach") as walk:
            for y in (227.9, 228.0, 227.5):
                for scanned in (True, False):
                    landed = replace(frame, y=y, scanned=scanned)
                    self.assertIs(tracker.check_station_landing(Mock(), spot, landed, False), landed)
            walk.assert_not_called()

    def test_only_live_station_members_can_override_high_spawn_center(self):
        spot, frame = self.blue_spike_landing(-18)
        actor = replace(frame.monsters[100420], y=frame.y + 2)
        frame = replace(frame, monsters={actor.entity: actor})
        self.assertTrue(tracker.landing_in_range(spot, frame))
        self.assertFalse(tracker.landing_in_range(spot, replace(frame, foes={})))
        self.assertFalse(tracker.landing_in_range(spot, replace(frame, target_hp=(actor.entity, 0))))

    def test_wrong_floor_retries_even_at_zero_horizontal_distance(self):
        for dy in (-12, 19):
            with self.subTest(dy=dy):
                spot, frame = self.blue_spike_landing(dy)
                mover = Mock()
                with patch.object(tracker, "lower_approach", return_value=frame) as walk:
                    with self.assertRaisesRegex(tracker.RetrySegment, "6600384"):
                        tracker.check_station_landing(mover, spot, frame, False)
                    self.assertEqual(walk.called, dy > 0)
        spot, frame = self.blue_spike_landing(5)
        self.assertIs(tracker.check_station_landing(mover, spot, frame, False), frame)
        mover.keys.assert_not_called()

    def test_delayed_zero_counts_once_only_after_entity_disappears(self):
        pending = [SPOT]
        f = replace(field(FIRST), groups_ready=True, groups={FIRST.obj: (FIRST.group, "0", "L")})
        self.assertEqual(tracker.delayed_clears(pending, f), 0)
        f = replace(f, monsters={})
        self.assertEqual(tracker.delayed_clears(pending, replace(f, mode="map")), 0)
        self.assertEqual(tracker.delayed_clears(pending, f), 1)
        self.assertEqual(tracker.delayed_clears(pending, f), 0)

    def test_map_retry_only_while_world_is_still_visible(self):
        world = replace(self.f, top_page="pageMainCity")
        opened = replace(world, mode="map", scene=world.world)
        self.d.wait.side_effect = [world, tracker.SiteUnknown(), world, opened, opened]
        self.assertIs(self.d.open_map(), opened)
        self.assertEqual(self.d.key.call_args_list, [call(ord("M"))] * 2)

    def test_replay_opens_map_while_locked_without_moving_or_waiting_for_exit(self):
        hit = replace(self.f, in_battle=True, locked=96250, top_page="pageMainCity")
        opened = replace(hit, mode="map", scene=SPOT.world)
        self.d.guard = Mock()
        self.d.release_inputs = Mock()
        self.d.release_lock = Mock()
        self.d.wait.side_effect = [hit, hit, opened, opened]
        with patch("tracker.Travel") as travel:
            self.assertIs(self.d.prepare_segment_retry(), hit)
            self.assertTrue(self.d.wait.call_args.args[0](hit))
            self.assertIs(self.d.open_map(), opened)
            travel.assert_not_called()
        self.d.release_inputs.assert_called_once()
        self.d.release_lock.assert_not_called()
        self.d.key.assert_called_once_with(ord("M"))

    def test_missed_map_key_in_combat_is_retried_on_play_screen_only(self):
        hit = replace(self.f, in_battle=True, top_page="pageMainCity")
        opened = replace(hit, mode="map", scene=SPOT.world)
        self.d.wait.side_effect = [hit, tracker.SiteUnknown(), hit, opened, opened]
        self.assertIs(self.d.open_map(), opened)
        self.assertEqual(self.d.key.call_args_list, [call(ord("M"))] * 2)
        self.d.key.reset_mock()
        self.d.wait.side_effect = [opened, opened]
        self.assertIs(self.d.open_map(), opened)
        self.d.key.assert_not_called()

    def test_transfer_releases_inputs_and_uses_same_destination_in_combat(self):
        hit = replace(self.f, in_battle=True, locked=96250)
        events = Mock()
        self.d.release_inputs = events.release
        self.d.transfer_from_map = events.transfer
        self.d.transfer(SPOT, hit, 1000003)
        self.assertEqual(events.mock_calls, [call.release(), call.transfer(SPOT, hit, 1000003)])
        self.assertFalse(hasattr(self.d, "map_origin"))

    def test_cancel_preempts_combat_recovery(self):
        self.d.release_inputs = Mock()
        self.d.guard = Mock(side_effect=RuntimeError("Esc · 用户已停止"))
        with self.assertRaisesRegex(RuntimeError, "Esc"):
            self.d.prepare_segment_retry()
        self.d.release_inputs.assert_called_once()
        self.d.wait.assert_not_called()
        self.d.key.assert_not_called()

    def simulate_pause(self):
        self.d.focus_game = Mock()
        self.d.guard = Mock()
        self.d.release_inputs = Mock()
        self.d.wait = Mock(wraps=tracker.Driver.wait.__get__(self.d))
        menu = replace(self.f, top_page="pageMainMenu")
        city = replace(self.f, top_page="pageMainCity", seq=12)
        self.enterContext(patch.object(tracker, "read", side_effect=[
            menu, replace(menu, seq=11), city, replace(city, seq=13, scene=city.world),
        ]))

    def test_scheduled_resume_only_leaves_confirmed_pause_menu(self):
        self.simulate_pause()
        for _ in range(2):
            with tracker.sweep_session(self.d, scheduled=True):
                pass
        self.d.key.assert_called_once_with(vk.VK_ESCAPE)

    def test_interval_resume_waits_for_fresh_group_scan(self):
        self.simulate_pause()
        tracker.resume_interval(self.d)
        self.d.key.assert_called_once_with(vk.VK_ESCAPE)
        ready = self.d.wait.call_args.args[0]
        fresh = replace(self.f, seq=13, top_page="pageMainCity", scene=self.f.world)
        self.assertTrue(ready(fresh))
        self.assertFalse(ready(replace(fresh, seq=12)))
        self.assertFalse(ready(replace(fresh, top_page="pageMainMenu")))
        self.assertFalse(ready(replace(fresh, groups_ready=False)))

    def test_interval_requires_confirmed_pause_without_toggling_open_menu(self):
        self.d.begin_pause = Mock(side_effect=["pageMainMenu", "pageMainCity"])
        self.d.confirm_pause = Mock(return_value=False)
        with tracker.sweep_session(self.d, scheduled=True, pause_only=True):
            pass
        self.d.key.assert_not_called()
        with (
            self.assertRaisesRegex(RuntimeError, "未确认游戏暂停"),
            tracker.sweep_session(self.d, scheduled=True, pause_only=True),
        ):
            pass
        self.d.key.assert_called_once_with(vk.VK_ESCAPE)

    def test_manual_stop_and_timeout_do_not_block_pause(self):
        self.d.deadline = -1
        self.d.h, self.d.pid = 77, 11
        self.d.pause = Mock()
        city = replace(self.f, top_page="pageMainCity")
        menu = replace(city, top_page="pageMainMenu")
        with (
            patch.object(tracker.gui, "GetForegroundWindow", return_value=77),
            patch.object(tracker.win32process, "GetWindowThreadProcessId", return_value=(1, 11)),
            patch.object(
                tracker.api,
                "GetAsyncKeyState",
                side_effect=lambda k: 0x8000 if k == vk.VK_ESCAPE else 0,
            ),
            patch.object(tracker, "read", side_effect=[city, menu]),
            self.assertRaisesRegex(RuntimeError, "用户已停止.*游戏已暂停"),
            tracker.sweep_session(self.d),
        ):
            self.d.guard()
        self.d.key.assert_called_once_with(vk.VK_ESCAPE)

    def test_never_send_escape_to_another_window(self):
        self.d.h, self.d.pid = 77, 11
        with (
            patch.object(tracker.gui, "GetForegroundWindow", return_value=55),
            patch.object(tracker.gui, "IsIconic", return_value=False),
            patch.object(tracker.gui, "SetForegroundWindow"),
            patch.object(tracker.win32process, "GetWindowThreadProcessId", return_value=(1, 11)),
            self.assertRaisesRegex(RuntimeError, "无法确认捕捉状态.*未确认游戏暂停"),
            tracker.sweep_session(self.d),
        ):
            raise RuntimeError("无法确认捕捉状态")
        self.d.key.assert_not_called()

    def test_manual_escape_already_paused_is_not_sent_twice(self):
        self.d.deadline = float("inf")
        self.d.h, self.d.pid = 77, 11
        self.d.pause = Mock()
        with (
            patch.object(tracker.gui, "GetForegroundWindow", return_value=77),
            patch.object(tracker.win32process, "GetWindowThreadProcessId", return_value=(1, 11)),
            patch.object(tracker.api, "GetAsyncKeyState", return_value=1),
            patch.object(tracker, "read", return_value=replace(self.f, top_page="pageMainMenu")),
            self.assertRaisesRegex(RuntimeError, "Esc.*游戏已暂停"),
            tracker.sweep_session(self.d),
        ):
            self.d.guard()
        self.d.key.assert_not_called()

    def test_map_escape_does_not_stop_worker_or_swallow_next_user_press(self):
        self.d.deadline = float("inf")
        self.d.h, self.d.pid = 77, 11
        self.d.pause = Mock(side_effect=lambda seconds: self.d.guard())
        with (
            patch.object(tracker.gui, "GetForegroundWindow", return_value=77),
            patch.object(tracker.win32process, "GetWindowThreadProcessId", return_value=(1, 11)),
            patch.object(tracker.api, "GetAsyncKeyState", side_effect=[0, 1, 0, 0x8000]),
            patch.object(tracker.api, "keybd_event") as send,
            patch.object(tracker, "CANCEL", Mock(exists=lambda: False)),
        ):
            tracker.Driver.key(self.d, vk.VK_ESCAPE)
            self.assertEqual(send.call_count, 2)
            self.d.guard()
            with self.assertRaisesRegex(RuntimeError, "Esc"):
                self.d.guard()

    def test_normal_finish_releases_input_and_confirms_pause_once(self):
        events = []
        self.d.release_inputs = lambda: events.append("release")
        self.d.begin_pause = Mock(return_value="pageMainCity")
        self.d.key.side_effect = events.append
        self.d.confirm_pause = Mock(return_value=True)
        with tracker.sweep_session(self.d):
            events.append("last stop")
        self.assertEqual(events, ["last stop", "release", vk.VK_ESCAPE])
        self.d.confirm_pause.assert_called_once()

    def test_no_pause_for_untouched_route_or_intermediate_scheduled_sweep(self):
        self.d.begin_pause = Mock()
        self.d.focus_game = Mock()
        self.d.current_page = Mock(return_value="pageMainCity")
        with tracker.sweep_session(self.d):
            self.d.skip_finish_pause = True
        with tracker.sweep_session(self.d, scheduled=True):
            pass
        self.d.begin_pause.assert_not_called()
        self.d.key.assert_not_called()

    def test_menu_never_toggles_back_on_success_or_error(self):
        self.d.begin_pause = Mock(return_value="pageMainMenu")
        with tracker.sweep_session(self.d):
            pass
        self.d.begin_pause.assert_called_once()
        with self.assertRaisesRegex(RuntimeError, "游戏已暂停"), tracker.sweep_session(self.d):
            raise ValueError("无法确认捕捉状态")
        self.d.key.assert_not_called()

    def test_unconfirmed_finish_does_not_repeat_escape(self):
        self.d.begin_pause = Mock(return_value="pageMainCity")
        self.d.confirm_pause = Mock(return_value=False)
        with self.assertRaisesRegex(RuntimeError, "未确认游戏暂停"), tracker.sweep_session(self.d):
            pass
        self.d.key.assert_called_once_with(vk.VK_ESCAPE)

    def test_error_in_map_exits_layers_and_pauses_once(self):
        self.d.begin_pause = Mock(return_value="pageWorldAreaMap")
        self.d.pause = Mock()
        self.d.current_page = Mock(side_effect=["pageBigMap", "pageMainCity", "pageMainMenu"])
        with self.assertRaisesRegex(RuntimeError, "游戏已暂停"), tracker.sweep_session(self.d):
            raise RuntimeError("传送失败")
        self.assertEqual(self.d.key.call_args_list, [call(vk.VK_ESCAPE)] * 3)

    def test_live_ordinary_attacker_needs_no_catch_feed_and_new_special_preempts(self):
        options = catch_rules.SPECIAL_TARGETS
        ordinary = field(replace(OTHER, rarity=0))
        self.d.wait.return_value = ordinary
        with (
            patch.object(
                catching.CatchFeed, "start", side_effect=AssertionError("unexpected capture")
            ),
            catching.Catcher(self.d, options, Mock(), monitor=True) as catcher,
        ):
            self.assertFalse(catcher.run(rot.DEFAULT))
            catcher.check_battle(ordinary)
            catcher.check_battle(replace(ordinary, scanned=False))
            with self.assertRaises(catching.CapturePending):
                catcher.check_battle(field(OTHER))
            self.assertIn(OTHER.entity, catcher.specials)

    def test_explicit_ordinary_rule_still_starts_detail_reader(self):
        f = field(FIRST)
        self.d.wait.return_value = f
        rule = catch_rules.Rule((FIRST.key,), enabled=True)
        runner = catching.Catcher(self.d, catch_rules.active([rule]), Mock(), monitor=True)
        runner.feed = Mock()
        runner.sample = Mock(return_value=(f, replace(scan(FIRST), active=0)))
        with runner:
            self.assertTrue(runner.pending())
            runner.feed.start.assert_called_once()

    def test_changing_ordinary_attackers_keeps_combo_without_restarting_catch(self):
        ordinary = field(replace(OTHER, rarity=0, z=4))
        next_actor = field(replace(OTHER, rarity=0, z=5, entity=93860))
        for f in (ordinary, next_actor):
            f.in_battle = True
            f.mount = 0
            f.attackers = set(f.monsters)
        quiet = self.f
        self.d.guard = Mock()
        self.d.wait.side_effect = [ordinary, next_actor, next_actor, quiet, replace(quiet, seq=11)]
        self.d.prepare_opener = Mock(return_value=quiet)
        steps = []

        def run(battle):
            steps.append((battle.attacker, battle.progress.step))
            battle.progress.step = 4

        with (
            patch.object(tracker.Battle, "run", run),
            patch.object(
                catching.CatchFeed, "start", side_effect=AssertionError("unexpected capture")
            ),
        ):
            tracker.finish_combat(self.d, rot.DEFAULT, catch_rules.SPECIAL_TARGETS, set(), ordinary)
        self.assertEqual(steps, [(OTHER.entity, 0), (93860, 4)])
        self.d.prepare_opener.assert_called_once()

    def test_unreachable_sweep_attacker_is_skipped_until_disengagement(self):
        from travel import Travel

        enemy = field(replace(OTHER, rarity=0, z=5, entity=96250))
        enemy.in_battle = True
        enemy.mount = 0
        enemy.attackers = set(enemy.monsters)
        self.d.guard = Mock()
        self.d.wait.return_value = enemy
        progress = self.d.sweep_progress = tracker.SweepProgress(enemy.world, set(), Mock())
        with patch.object(tracker.Battle, "run") as fight:
            result = tracker.finish_combat(self.d, rot.DEFAULT, [], set(), enemy)
        self.assertEqual(fight.call_count, 3)
        self.assertEqual(progress.unreachable, {96250})
        mover = Travel(self.d, Mock(), transit=True)
        self.assertFalse(mover.needs_battle(result))
        self.assertTrue(mover.leaving_combat)
        progress.observe(replace(enemy, in_battle=False))
        self.assertTrue(mover.needs_battle(enemy))

    def test_alternating_unreachable_attackers_cannot_reset_each_others_attempts(self):
        enemies = [field(replace(OTHER, rarity=0, z=5, entity=i)) for i in (96250, 96172)]
        for f in enemies:
            f.in_battle = True
            f.mount = 0
            f.attackers = set(f.monsters)
        self.d.guard = Mock()
        self.d.wait.side_effect = [enemies[1], enemies[0]] * 3
        with (
            patch.object(tracker.Battle, "run") as fight,
            self.assertRaisesRegex(tracker.RetrySegment, "#96250"),
        ):
            tracker.finish_combat(self.d, rot.DEFAULT, [], set(), enemies[0])
        self.assertEqual(fight.call_count, 6)
        self.assertIs(self.d.spot, SPOT)

    def test_missing_enemy_scans_and_unknown_chest_aggro_request_replay(self):
        self.d.guard = Mock()
        for chest in (False, True):
            frame = replace(self.f, in_battle=True, scanned=chest, monsters={}, attackers=set())
            self.d.wait.return_value = frame
            with (
                self.subTest(chest=chest),
                patch.object(tracker, "time") as clock,
                patch.object(tracker.Battle, "run") as fight,
                self.assertRaisesRegex(tracker.RetrySegment, "无法确认交战敌人"),
            ):
                clock.monotonic.side_effect = [0, 0, 1, 2, 3, 3]
                tracker.finish_combat(self.d, rot.DEFAULT, [], set(), frame, chest=chest)
            fight.assert_not_called()
            self.assertIs(self.d.spot, SPOT)

    def test_capture_and_menu_tags(self):
        f = model.parse(
            "7\nP\t100\t0\t0\t0\t1920\t1080\tplay\nPAGE\tpageMainCity\nCATCHACTIVE\t1\nEND\t100"
        )
        self.assertEqual(f.top_page, "pageMainCity")
        self.assertTrue(f.capture_active)

    def test_live_member_allows_immediate_reaim_without_waiting_group_refresh(self):
        f = replace(
            field(FIRST),
            in_battle=True,
            groups_ready=True,
            groups={FIRST.obj: (FIRST.group, "1", "L")},
        )
        self.d.wait.return_value = f
        self.assertEqual(tracker.remaining(self.d), 1)
        self.d.wait.assert_called_once()
