from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import model
import rotation
import tracker
from test_combat import state


class ScheduledRoutes(TestCase):
    def setUp(self):
        self.spots = [s for s in model.spawn_groups().values() if s.pet == 500001][:4]
        self.lines = [s.line for s in self.spots]
        self.nodes = [1000004, None, 1000015, None]
        self.frame = replace(
            state(),
            in_battle=False,
            scanned=True,
            locked=0,
            groups={s.object_id: (s.group_id, "0" * s.capacity, "L") for s in self.spots},
        )
        self.driver = Mock()
        self.driver.wait.return_value = self.frame
        self.visits = []
        self.driver.prepare_opener.return_value = self.frame
        self.driver.transfer.return_value = self.frame
        self.enterContext(patch("tracker.log"))
        self.enterContext(
            patch(
                "tracker.rotation.load", return_value=replace(rotation.DEFAULT, mount_mode="repeat")
            )
        )
        self.enterContext(patch("tracker.catch_rules.load", return_value=[]))
        self.real_fight = tracker.fight_site
        self.fight = self.enterContext(patch("tracker.fight_site", return_value=True))
        self.travel = self.enterContext(patch("tracker.Travel")).return_value
        self.travel.run.side_effect = lambda *args: self.visits.append(self.driver.spot.line)

    def sweep(self, *, scheduled=True, **kw):
        return tracker.Driver.run_sweep(
            self.driver,
            self.lines,
            500001,
            self.lines,
            self.nodes[0],
            self.nodes,
            scheduled=scheduled,
            **kw,
        )

    def spawn(self, index):
        s = self.spots[index]
        self.frame.groups[s.object_id] = (s.group_id, "1" * s.capacity, "L")

    def test_all_empty_never_focuses_or_transfers(self):
        for scheduled in (False, True):
            self.assertEqual(self.sweep(scheduled=scheduled), tracker.EMPTY_SWEEP)
        self.driver.focus_game.assert_not_called()
        self.driver.transfer.assert_not_called()
        self.assertFalse(self.visits)

    def test_manual_sweep_skips_consecutive_empty_legs(self):
        self.nodes = [1000004, 1000001, 1000015, None]
        self.spawn(3)
        self.sweep(system=True, scheduled=False)
        self.assertEqual(self.visits, self.lines[3:])
        self.assertEqual(self.driver.cleared_launch.object_id, self.spots[3].object_id)
        self.driver.transfer.assert_called_once()
        self.assertEqual(self.driver.transfer.call_args.args[-1], self.nodes[2])

    def test_manual_ui_empty_shows_reason_without_launching(self):
        import app

        ui = Mock(
            worker=None, draft=None, frame=self.frame, catalog={s.line: s for s in self.spots},
            target_pet=500001, path=self.lines, boss_policy=tracker.Policy(),
        )
        ui.chart.editing = False
        with patch.object(app, "start") as start:
            app.App.start_sweep(ui)
            start.assert_not_called()
        self.assertIn("已扫荡完成", ui.message.setText.call_args.args[0])

    def test_path_test_visits_empty_and_live_segments_without_combat_or_capture(self):
        self.spawn(2)
        self.driver.wait.return_value = replace(
            self.frame, team=(), groups_ready=False, in_battle=True, mount=6
        )
        with (
            patch("tracker.catch_rules.load", side_effect=AssertionError("capture rules")),
            patch("tracker.finish_combat", side_effect=AssertionError("attack")),
            patch("tracker.rotation.load_book", return_value=Mock(current=None)),
        ):
            self.sweep(test_path=True, scheduled=False, system=True)
        self.assertEqual(self.visits, self.lines)
        self.assertEqual(self.driver.transfer.call_count, 2)
        self.assertTrue(all(c.args[1].in_battle for c in self.driver.transfer.call_args_list))
        self.assertIsNone(self.travel.capture_check)
        self.assertIsNone(self.travel.battle_check)
        self.fight.assert_not_called()
        self.travel.dismount.assert_not_called()
        self.driver.prepare_opener.assert_not_called()

    def test_path_test_uses_fixed_stations_only(self):
        with patch("tracker.sweep.load_user", side_effect=AssertionError("obsolete route")):
            self.sweep(test_path=True, scheduled=False, system=True)
        self.assertEqual(self.visits, self.lines)
        self.assertTrue(all(not c.args for c in self.travel.run.call_args_list))
        self.fight.assert_not_called()

    def test_only_second_segment_live_skips_empty_leading_stop(self):
        self.spawn(3)
        self.sweep(system=True)
        self.assertEqual(self.driver.mount_mode, "repeat")
        self.assertEqual(self.visits, self.lines[3:])
        self.driver.transfer.assert_called_once()
        self.assertEqual(self.driver.transfer.call_args.args[-1], self.nodes[2])
        self.fight.assert_called_once()

    def test_lock_retry_restarts_only_failed_stop_from_its_pad(self):
        self.spawn(2)
        self.spawn(3)
        self.driver.prepare_segment_retry.return_value = self.frame
        self.fight.side_effect = [True, tracker.RetrySegment("3 米未锁到"), True]
        self.sweep(system=True)
        self.assertEqual(self.visits, self.lines[2:] + self.lines[3:])
        self.assertTrue(all(not c.args for c in self.travel.run.call_args_list))
        self.assertEqual(self.fight.call_count, 3)
        self.assertEqual([c.args[2] for c in self.driver.transfer.call_args_list], [1000015] * 2)

    def test_dynamic_block_does_not_revisit_all_earlier_stations(self):
        self.nodes = [1000004, None, None, None]
        for index in range(4):
            self.spawn(index)
        self.driver.prepare_segment_retry.return_value = replace(self.frame,foot_sweep=True)

        def move(*args):
            self.visits.append(self.driver.spot.line)
            if len(self.visits)==4:
                raise tracker.SectionBlocked("没有已验通的续段")

        self.travel.run.side_effect = move
        with patch("tracker.recovery_node",return_value=1000015):
            self.sweep(system=True)
        self.assertEqual(self.visits,self.lines+self.lines[-1:])
        self.assertEqual(self.fight.call_count,4)
        self.assertEqual(self.nodes,[1000004,None,None,None])
        self.assertEqual([c.args[2] for c in self.driver.transfer.call_args_list],[1000004,1000015])

    def test_route_test_with_blocked_mount_restarts_at_failed_station_only(self):
        self.nodes = [1000004,None,None,None]
        self.driver.prepare_segment_retry.return_value = replace(self.frame,foot_sweep=True)
        def move(*args):
            self.visits.append(self.driver.spot.line)
            if len(self.visits)==3:
                raise tracker.MountUnavailable("起点没有可用的起飞位置")
        self.travel.run.side_effect = move
        with patch("tracker.recovery_node",return_value=1000015):
            self.sweep(system=True,test_path=True)
        self.assertEqual(self.visits,self.lines[:3]+self.lines[2:])
        self.fight.assert_not_called()
        self.assertEqual([c.args[2] for c in self.driver.transfer.call_args_list],[1000004,1000015])

    def test_one_unreachable_automatic_stop_does_not_hide_the_next_three(self):
        self.nodes = [1000004,None,None,None]
        for i in range(4):
            self.spawn(i)
        self.driver.prepare_segment_retry.return_value = replace(self.frame,foot_sweep=True)
        def move(*args):
            self.visits.append(self.driver.spot.line)
            if self.visits[-1]==self.lines[0]:
                raise tracker.SectionBlocked("起飞受阻")
        self.travel.run.side_effect = move
        with patch("tracker.recovery_node",side_effect=[1000015,1000011,1000013]):
            self.sweep(system=True)
        self.assertEqual(self.visits,self.lines[:1]*3+self.lines[1:])
        self.assertEqual(self.fight.call_count,3)
        self.assertIn("受阻跳过 1 处",self.driver.finish_summary)

    def test_navigation_recovery_omits_completed_approaches(self):
        self.nodes = [1000004, None, None, None]
        for index in range(4):
            self.spawn(index)
        self.driver.prepare_segment_retry.return_value = self.frame

        def move(*args):
            self.visits.append(self.driver.spot.line)
            if len(self.visits) == 4:
                raise tracker.RetrySegment("航线受阻")

        self.travel.run.side_effect = move
        self.sweep(system=True)
        self.assertEqual(self.visits, self.lines + self.lines[-1:])
        self.assertEqual(self.fight.call_count, 4)
        self.assertEqual(self.driver.transfer.call_count, 2)

    def test_empty_middle_mixed_station_is_skipped(self):
        from contextlib import ExitStack

        self.nodes = [1000004, None, None, None]
        for i in (0, 2, 3):
            self.spawn(i)
        self.driver.prepare_opener.return_value = self.frame
        self.driver.mixed = tracker.MixedSweep(
            {"radius": 10, "round": [1, 1], "stops": [], "avoid": False},
            self.enterContext(ExitStack()),
        )
        self.sweep(system=True)
        self.assertEqual(self.visits, [self.lines[i] for i in (0, 2, 3)])
        self.assertEqual(self.fight.call_count, 3)
        self.driver.transfer.assert_called_once()

    def test_failed_remount_after_cleared_station_replays_mixed_tail_from_planned_pad(self):
        from contextlib import ExitStack
        from fixed_sweep import FixedTravel as Travel

        first, main, done, pending = self.spots
        self.lines = [first.line, main.line]
        self.nodes = [1000011, None]
        for i in range(4):
            self.spawn(i)
        self.driver.capture_only = False
        self.driver.transfer.return_value = self.frame
        self.driver.prepare_opener.return_value = self.frame
        self.driver.prepare_segment_retry.return_value = self.frame
        xyz = lambda s: [s.x, s.y, s.z]
        bend = [main.x + 10, main.y + 6, main.z]
        config = {
            "radius": 10, "round": [1, 1], "avoid": False,
            "stops": [[s.line, None, False, True] for s in (done, pending)],
            "chains": {str(main.line): {
                "node": None, "previous": first.line, "before": [[main.line, "main"]],
                "after": [[done.line, "done"], [pending.line, "pending"]], "departures": [],
            }},
            "planned_paths": {
                "main": [xyz(first), xyz(main)], "done": [xyz(main), bend, xyz(done)],
                "pending": [xyz(done), xyz(pending)],
            },
        }
        mixed = self.driver.mixed = tracker.MixedSweep(config, self.enterContext(ExitStack()))
        mixed.insert = Mock(return_value=self.frame)

        def navigate(mover):
            self.visits.append(mover.spot.line)
            if mover.spot.line == pending.line:
                if self.visits.count(pending.line) == 1:
                    for s in (first, main):
                        self.frame.groups[s.object_id] = (s.group_id, "0" * s.capacity, "L")
                    raise tracker.MountUnavailable("连续两次召唤失败")
                self.assertEqual(mover.spot.line, pending.line)
                self.assertIsNotNone(mover.station_state)
            return self.frame

        with (
            patch("tracker.Travel", Travel),
            patch.object(Travel, "run", autospec=True, side_effect=navigate),
            patch.object(Travel, "keys"),
            patch.object(Travel, "restart_leg", side_effect=AssertionError("不能临时选点")),
        ):
            self.sweep(system=True)
        self.assertEqual([c.args[2] for c in self.driver.transfer.call_args_list], [1000011] * 2)
        self.assertEqual(self.visits, self.lines + [done.line, pending.line, pending.line])
        self.assertEqual([c.args[2].ident for c in mixed.insert.call_args_list], [done.line, pending.line])
        self.assertEqual(self.fight.call_count, 2)

    def test_capture_timeout_skips_station_without_attacking_or_replaying(self):
        self.spawn(0)
        self.spawn(1)
        self.driver.prepare_opener.return_value = self.frame
        self.fight.side_effect = [tracker.CaptureTimeout("捕捉超时"), True]
        self.sweep(system=True)
        self.assertEqual(self.visits, self.lines[:2])
        self.driver.prepare_segment_retry.assert_not_called()
        self.travel.finish_battle.assert_not_called()
        self.assertIn("已清理 1 处", self.driver.finish_summary)

    def test_failed_opening_continues_without_transfer_or_clear_credit(self):
        self.spawn(0)
        self.spawn(1)
        self.driver.prepare_opener.return_value = self.frame
        self.fight.side_effect = self.real_fight
        with patch("tracker.Battle") as battle, patch("tracker.remaining", return_value=0):
            battle.return_value.run.side_effect = [tracker.OpeningFailed("未开战"), None]
            self.sweep(system=True)
        self.assertEqual(self.visits, self.lines[:2])
        self.driver.transfer.assert_called_once()
        self.driver.prepare_segment_retry.assert_not_called()
        self.assertIn("已清理 1 处", self.driver.finish_summary)

    def test_blocked_route_replay_is_bounded_and_cancellation_wins(self):
        self.spawn(3)
        self.driver.prepare_segment_retry.return_value = self.frame
        self.travel.run.side_effect = tracker.RetrySegment("被墙挡住")
        self.sweep(system=True)
        self.assertIn("受阻跳过 1 处", self.driver.finish_summary)
        self.assertEqual(self.driver.transfer.call_count, 3)
        self.fight.assert_not_called()
        self.driver.prepare_segment_retry.side_effect = RuntimeError("Esc · 用户已停止")
        with self.assertRaisesRegex(RuntimeError, "Esc"):
            self.sweep(system=True)
        self.assertEqual(self.driver.transfer.call_count, 4)

    def test_stuck_attacker_replays_from_original_node_while_still_locked(self):
        self.spawn(0)
        self.nodes[0] = 1000003
        hit = replace(self.frame, in_battle=True, locked=96250)
        self.driver.prepare_segment_retry.return_value = hit
        self.fight.side_effect = [tracker.RetrySegment("交战目标 #96250 三次无法接近或攻击"), True]
        with patch("tracker.finish_combat", side_effect=AssertionError("unexpected chase")):
            self.sweep(system=True)
        self.driver.prepare_segment_retry.assert_called_once_with()
        self.assertEqual([c.args[2] for c in self.driver.transfer.call_args_list], [1000003] * 2)
        self.assertIs(self.driver.transfer.call_args.args[1], hit)
        self.assertEqual(self.fight.call_count, 2)
        self.assertIn("已清理 1 处", self.driver.finish_summary)

    def test_empty_segment_during_combat_retry_still_escapes_once(self):
        self.spawn(0)
        self.driver.prepare_segment_retry.return_value = replace(self.frame, in_battle=True)

        def interrupted(*args, **kwargs):
            spot = self.spots[0]
            self.frame.groups[spot.object_id] = (spot.group_id, "0" * spot.capacity, "L")
            raise tracker.RetrySegment("追击受阻")

        self.fight.side_effect = interrupted
        self.sweep(system=True)
        self.assertEqual([c.args[2] for c in self.driver.transfer.call_args_list], [1000004] * 2)
        self.assertTrue(self.driver.transfer.call_args.args[1].in_battle)
        self.assertEqual(self.visits, self.lines[:1])
        self.fight.assert_called_once()

    def test_blocked_flight_resumes_at_next_independent_transfer(self):
        self.spawn(0)
        self.spawn(2)
        self.driver.prepare_segment_retry.return_value = self.frame
        self.travel.run.side_effect = [tracker.RetrySegment("航线受阻")] * 3 + [None, None]
        self.sweep(system=True)
        self.assertEqual(
            [c.args[2] for c in self.driver.transfer.call_args_list], [1000004] * 3 + [1000015]
        )
        self.fight.assert_called_once()
        self.assertIn("已清理 1 处 · 受阻跳过 1 处", self.driver.finish_summary)

    def test_blocked_encounter_preserves_later_stations_on_same_route(self):
        self.spawn(0)
        self.spawn(1)
        self.driver.prepare_segment_retry.return_value = self.frame
        self.fight.side_effect = [tracker.RetrySegment("接敌受阻")] * 3 + [True]
        self.sweep(system=True)
        self.assertEqual(self.visits, self.lines[:1] * 3 + self.lines[1:2])
        self.assertEqual(self.fight.call_count, 4)
        self.assertIn("已清理 1 处 · 受阻跳过 1 处", self.driver.finish_summary)

    def test_last_stuck_encounter_transfers_out_without_retrying_again(self):
        self.spawn(3)
        self.driver.prepare_segment_retry.return_value = replace(self.frame, in_battle=True)
        self.fight.side_effect = tracker.RetrySegment("交战目标无法接近")
        self.sweep(system=True)
        self.assertEqual(self.visits, self.lines[3:] * 3)
        self.assertEqual(self.fight.call_count, 3)
        self.assertEqual([c.args[2] for c in self.driver.transfer.call_args_list], [1000015] * 4)
        self.assertIn("已清理 0 处 · 受阻跳过 1 处", self.driver.finish_summary)

    def test_generated_approach_to_unknown_segment_not_skipped(self):
        del self.frame.groups[self.spots[0].object_id]
        self.sweep(system=True)
        self.assertEqual(self.visits, self.lines[:1])
        self.travel.run.assert_called_once_with()

    def test_finished_side_branch_skipped_after_fight_without_retrace(self):
        self.nodes = [1000004, None, None, None]
        self.frame = replace(self.frame, world=100, scene=100)
        self.driver.wait.return_value = self.frame
        self.driver.prepare_opener.return_value = self.frame
        for index in range(4):
            self.spawn(index)

        def clear_nearby(*args, **kwargs):
            if self.driver.spot.line == self.lines[1]:
                s = self.spots[2]
                self.frame.groups[s.object_id] = (s.group_id, "0" * s.capacity, "L")
            return True

        self.fight.side_effect = clear_nearby
        self.sweep(system=True)
        self.assertEqual(self.visits, [self.lines[i] for i in (0, 1, 3)])
        self.assertTrue(all(not c.args for c in self.travel.run.call_args_list))
        self.driver.transfer.assert_called_once()

    def test_segment_rechecked_after_previous_battle(self):
        self.spawn(0)
        self.spawn(2)

        def clear(*args, **kw):
            self.frame.groups.update(
                {s.object_id: (s.group_id, "0" * s.capacity, "L") for s in self.spots}
            )
            return True

        self.fight.side_effect = clear
        self.sweep()
        self.assertEqual(self.visits, self.lines[:1])
        self.fight.assert_called_once()
        self.driver.transfer.assert_called_once()

    def test_remote_world_only_checked_after_landing(self):
        remote = replace(self.frame, world=101, scene=101)
        self.driver.wait.side_effect = [remote, self.frame, self.frame]
        self.sweep()
        self.driver.transfer.assert_called_once()
        self.assertFalse(self.visits)

    def test_cross_map_path_test_visits_all_stops_without_group_or_team_data(self):
        local = replace(self.frame, groups_ready=False, groups={}, team=(), mount=1, forward=(0, 0, 1))
        remote = replace(local, world=101, scene=101)
        self.driver.wait.side_effect = [remote, local, local]
        self.sweep(test_path=True, scheduled=False, system=True)
        self.assertTrue(self.driver.wait.call_args_list[1].args[0](local))
        self.assertEqual(self.driver.transfer.call_count, 2)
        self.assertEqual(self.visits, self.lines)
        self.fight.assert_not_called()
