from dataclasses import replace
from itertools import pairwise, permutations
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as vk
from PySide6.QtWidgets import QApplication

import app
import model
import routes
import sweep
import tracker
import travel
from test_combat import default_plan_book, state


class SweepTests(TestCase):
    def setUp(self):
        self.enterContext(default_plan_book())
        self.enterContext(patch("tracker.catch_rules.load", return_value=[]))
        self.f = state()
        self.spots = [s for s in model.spawn_groups().values() if 500001 in s.forms]
        for s in self.spots:
            self.f.groups[s.object_id] = (s.group_id, "1" * s.capacity, "L")

    def test_cave_boss_landing_stays_available_only_for_cave_spawns(self):
        nodes = model.transfer_nodes(100)
        catalog = model.spawn_groups()
        outdoor = next(s for s in catalog.values() if s.object_id == 6101263)
        cave = next(s for s in catalog.values() if s.object_id == 200965)
        self.assertEqual(sweep.best_transfer(nodes.values(), outdoor, ())[0].id, 1000003)
        self.assertEqual(sweep.best_transfer(nodes.values(), cave, ())[0].id, 1001005)

    def test_best_open_path(self):
        spots = self.spots
        path = sweep.plan(self.f, spots)

        def cost(order):
            def leg(a, b):
                return sweep.plan(a, [b], initial=False)[0].seconds

            return sweep.plan(self.f, [order[0]])[0].seconds + sum(
                leg(replace(self.f, x=a.x, y=a.y, z=a.z), b) for a, b in pairwise(order)
            )

        self.assertAlmostEqual(sum(p.seconds for p in path), min(map(cost, permutations(spots))))
        self.assertIsNotNone(path[0].node)
        self.assertTrue(any(not p.node for p in path[1:]))

    def test_legacy_recording_cannot_override_drawing(self):
        spots = [s for s in model.spawn_groups().values() if 500096 in s.forms and s.world == 100]
        goal = min(spots, key=lambda s: abs(s.x + 395.65))
        start = routes.Point(-384.18, 164.392, -60.42, False)
        path = routes.Route(
            1000003,
            [
                start,
                routes.Point(-389, 170, -30, True, True),
                routes.Point(goal.x, goal.y, goal.z, False),
            ],
        )
        f = replace(self.f, x=-383.2, y=166.5, z=-55)
        for s in spots:
            f.groups[s.object_id] = (s.group_id, "1" * s.capacity, "L")
        route = sweep.plan(f, spots, recordings={goal.line: path})
        self.assertEqual(route[0].spot, goal)
        self.assertEqual(route[0].node, path.node)
        self.assertEqual(
            sweep.plan(replace(f, x=500), [goal], recordings={goal.line: path})[0].node,
            path.node,
        )
        d = Mock()
        d.wait.return_value = f
        with (
            patch.object(tracker, "log"),
            patch.object(tracker, "Travel") as mover,
            patch.object(tracker, "remaining", return_value=0),
            patch.object(tracker, "Battle"),
            patch.object(routes, "load", return_value=path),
        ):
            tracker.Driver.run_sweep(d, [goal.line], 500096)
        mover.return_value.run.assert_called_once_with()
        self.assertTrue(mover.call_args.kwargs["transit"])
        d.transfer.assert_called_once()

    def test_downhill_clearance_and_final_descent(self):
        f = replace(self.f, x=-383.9, y=168.5, z=-60.2, forward=(0, 0, 1))
        goal = replace(f, x=-395.65, y=145.3, z=30.04)
        self.assertNotIn(vk.VK_CONTROL, travel.flight_keys(f, goal, {87}, launch_y=166.5))
        near = replace(f, x=goal.x, z=goal.z - 12)
        self.assertIn(vk.VK_CONTROL, travel.flight_keys(near, goal, {87}, launch_y=166.5))
        self.assertIn(vk.VK_CONTROL, travel.flight_keys(f, goal, {87}, exact=True))

    def test_first_stop_ignores_player_position(self):
        route = sweep.plan(self.f, self.spots)
        self.assertIsNotNone(route[0].node)
        for near in self.spots:
            f = replace(self.f, x=near.x, y=near.y, z=near.z)
            self.assertEqual(sweep.plan(f, self.spots), route)
        with self.assertRaisesRegex(RuntimeError, "首站需要传送"):
            sweep.plan(replace(self.f, nodes={}), self.spots)

    def test_recording_approach_without_teleport(self):
        s = self.spots[0]
        start = routes.Point(s.x, s.y, s.z, False)
        path = routes.Route(1, [start, replace(start, x=s.x + 2)])
        f = replace(
            self.f,
            x=s.x + 40,
            y=s.y,
            z=s.z,
            nodes={1: model.Node(1, 1, s.x, s.y, s.z, "near", True)},
        )
        leg = sweep.plan(f, [s], initial=False, recordings={s.line: path})[0]
        self.assertIsNone(leg.node)
        self.assertIs(leg.recording, path)

    def test_nearby_walk_and_warp(self):
        s = self.spots[0]
        self.f.nodes = {1: model.Node(1, 1, s.x, s.y, s.z, "near", True)}
        self.f.x, self.f.y, self.f.z = s.x + 20, s.y, s.z
        self.assertIsNone(sweep.plan(self.f, [s], initial=False)[0].node)
        self.f.x += 800
        self.assertEqual(sweep.plan(self.f, [s], initial=False)[0].node, 1)
        self.f.nodes[1] = replace(self.f.nodes[1], unlocked=False)
        self.assertEqual(sweep.plan(self.f, [s], initial=False)[0].node, 1)

    def test_frog_forest_transfer(self):
        spots = {
            s.object_id: s
            for s in model.spawn_groups().values()
            if s.world == 100 and s.chain[-1] == 500096
        }
        old_eight, old_nine = spots[6101725], spots[6101582]
        nodes = model.transfer_nodes(100)
        legs = sweep.plan(
            None, [old_eight, old_nine, spots[6101683]], preview_nodes=nodes, fixed_order=True
        )
        self.assertEqual(legs[1].node, 1000003)
        self.assertIsNone(legs[2].node)
        self.assertGreater(old_eight.dist(old_nine) - old_nine.dist(nodes[1000003]), 80)

    def test_transfer_margin(self):
        target = self.spots[0]
        node = model.Node(1, 1, target.x + 40, target.y, target.z, "near", False)
        for distance, expected in [(32, None), (60, None), (65, None), (66, 1)]:
            frame = replace(self.f, x=target.x + distance, y=target.y, z=target.z, nodes={1: node})
            self.assertEqual(sweep.plan(frame, [target], initial=False)[0].node, expected)

    def test_form_only(self):
        s = next(s for s in self.spots if len(s.forms) > 1)
        self.f.groups[s.object_id] = (
            s.group_id,
            "".join("0" if p.pet == 500001 else "1" for p in sorted(s.sites, key=lambda p: p.slot)),
            "L",
        )
        self.assertFalse(sweep.available([s], self.f, 500001))
        self.f.groups.clear()
        self.assertFalse(sweep.available(self.spots, self.f, 500001))

    def test_sweep_skips_after_combat(self):
        d = Mock()
        d.wait.return_value = self.f
        events = []

        def fight():
            events.append("battle")
            for s in self.spots:
                self.f.groups[s.object_id] = (s.group_id, "0" * s.capacity, "L")

        with (
            patch.object(tracker, "log"),
            patch.object(tracker, "Travel") as travel,
            patch.object(tracker, "remaining", return_value=0),
            patch.object(tracker, "Battle") as battle,
        ):
            travel.return_value.run.side_effect = lambda route=None: events.append("arrival")
            battle.return_value.run.side_effect = fight
            with patch("home_idle.checkpoint", return_value=None) as home:
                tracker.Driver.run_sweep(d, [s.line for s in self.spots], 500001)
            self.assertEqual(home.call_count,len(self.spots))
        # Finish the current continuous leg, then omit the three newly empty legs.
        self.assertEqual(events, ["arrival", "battle", "arrival"])
        self.assertEqual([c.args[2] for c in d.transfer.call_args_list], [1000012])

    def test_confirm_clear_after_followup_combat(self):
        spot = self.spots[0]
        self.f.in_battle = False
        self.f.forward = (0, 0, 1)
        driver = Mock()
        driver.wait.return_value = self.f

        def fight(*args, **kwargs):
            self.f.in_battle = True
            return False

        def finish(*args, **kwargs):
            self.f.in_battle = False
            self.f.groups[spot.object_id] = (spot.group_id, "0" * spot.capacity, "L")
            return self.f

        with (
            patch.object(tracker, "Travel") as travel_cls,
            patch.object(tracker, "fight_site", side_effect=fight),
            patch.object(tracker, "log") as log,
        ):
            travel_cls.return_value.finish_battle.side_effect = finish
            tracker.Driver.run_sweep(driver, [spot.line], 500001)
        self.assertIn("已清理 1 处", log.call_args.args[0])

    def test_finish_combat_for_normal_movement_and_end_but_transfer_immediately(self):
        targets = self.spots[:3]
        lines = [s.line for s in targets]
        self.f.in_battle = False
        self.f.forward = (0, 0, 1)
        d = Mock()
        events = []
        d.wait.return_value = self.f
        d.transfer.side_effect = lambda *args: events.append("transfer")
        d.release_lock.side_effect = lambda: events.append("unlock")

        def fight(*args, **kwargs):
            events.append("clear")
            self.f.in_battle = True
            return True

        def finish_battle(*args, **kwargs):
            events.append("followup")
            self.f.in_battle = False
            return self.f

        with (
            patch.object(tracker, "log"),
            patch.object(tracker, "Travel") as travel_class,
            patch.object(tracker, "fight_site", side_effect=fight),
        ):
            travel_class.return_value.run.side_effect = lambda route=None: events.append("move")
            travel_class.return_value.finish_battle.side_effect = finish_battle
            tracker.Driver.run_sweep(d, lines, 500001, lines, 1000004, [1000004, None, 1000015])
            calls = travel_class.return_value.run.call_args_list
            self.assertEqual([bool(c.args) for c in calls], [False, True, False])
            self.assertEqual([p.line for p in calls[1].args[0].points], lines[:2])
            self.assertEqual(
                [c.kwargs["after_battle"] for c in travel_class.call_args_list],
                [False, True, False],
            )
        self.assertEqual(
            events,
            ["transfer", "move", "clear", "followup"]
            + ["move", "clear"]
            + ["transfer", "move", "clear", "followup"],
        )

    def test_collateral_aggro_skips_empty_tail_and_switches_only_after_transfer(self):
        targets = self.spots[:3]
        lines = [s.line for s in targets]
        self.f.in_battle = False
        self.f.forward = (0, 0, 1)
        d = Mock()
        d.wait.return_value = self.f
        events = []

        def transfer(goal, frame, node):
            events.append((node, frame.in_battle))
            frame.in_battle = False
            return frame

        def prepare(plan, frame, **kwargs):
            self.assertFalse(frame.in_battle)
            events.append("opener")
            return frame

        def fight(*args, **kwargs):
            if d.spot.line == lines[0]:
                for spot in targets[:2]:
                    self.f.groups[spot.object_id] = (spot.group_id, "0" * spot.capacity, "L")
                self.f.in_battle = True
                self.f.locked = 76543
                self.f.foes[76543] = (98765, 123, 0)
                events.append("clear")
            return True

        d.transfer.side_effect = transfer
        d.prepare_opener.side_effect = prepare
        with (patch.object(tracker, "log"), patch.object(tracker, "Travel") as move,
              patch.object(tracker, "fight_site", side_effect=fight),
              patch("home_idle.checkpoint", return_value=None) as home):
            tracker.Driver.run_sweep(d, lines, 500001, lines, 1000004, [1000004, None, 1000015])
            move.return_value.finish_battle.assert_not_called()
            self.assertEqual(move.return_value.run.call_count, 2)
            home.assert_called_once_with(d, "奇波扫荡第 3 站结束")
        start = events.index("clear")
        self.assertEqual(events[start:start + 3], ["clear", (1000015, True), "opener"])

    def test_scheduled_route_hands_off_unrelated_combat_to_next_sweep(self):
        d = Mock()
        self.f.in_battle = False
        d.wait.return_value = self.f
        d.prepare_opener.return_value = self.f
        spot = self.spots[0]

        def clear(*args, **kwargs):
            self.f.in_battle = True
            self.f.groups[spot.object_id] = (spot.group_id, "0" * spot.capacity, "L")
            return True

        with (patch.object(tracker, "log"), patch.object(tracker, "Travel") as move,
              patch.object(tracker, "fight_site", side_effect=clear),
              patch("home_idle.checkpoint") as home):
            tracker.Driver.run_sweep(d, [spot.line], 500001, scheduled=True, next_sweep=True)
            move.return_value.finish_battle.assert_not_called()
            home.assert_not_called()
            d.prepare_opener.assert_called_once()

    def test_blocked_departure_pauses_once_and_aborts_sweep(self):
        d = Mock()
        with (
            patch.object(tracker, "log"),
            patch("world_map.MapLabels") as labels,
            self.assertRaisesRegex(RuntimeError, "无法确认.*游戏已暂停"),
            tracker.sweep_session(d),
        ):
            labels.return_value.wait_page.return_value = True
            raise travel.CombatStalled("无法确认攻击编队的敌人")
        d.key.assert_called_once_with(vk.VK_ESCAPE)

    def test_second_leg_preserves_route_after_combat_displacement(self):
        self.f.x += 1000
        d = Mock()
        d.wait.return_value = self.f
        events = []
        targets = self.spots[:2]

        def arrival(route=None):
            if events:
                self.assertEqual([p.line for p in route.points], [s.line for s in targets])
            events.append("arrive")

        def fight():
            events.append("battle")
            other = next(s for s in targets if s.line != d.spot.line)
            self.f.x, self.f.y, self.f.z = other.x + 12, other.y, other.z

        with (
            patch.object(tracker, "log"),
            patch.object(tracker, "Travel") as travel,
            patch.object(tracker, "remaining", return_value=0),
            patch.object(tracker, "Battle") as battle,
        ):
            travel.return_value.run.side_effect = arrival
            battle.return_value.run.side_effect = fight
            tracker.Driver.run_sweep(d, [s.line for s in targets], 500001)
        self.assertEqual(events, ["arrive", "battle", "arrive", "battle"])
        self.assertEqual(d.transfer.call_count, 1)

    def test_rejoin_keeps_drawn_bends_across_empty_stop(self):
        first, empty, last = self.spots[:3]
        lines = [first.line, empty.line, last.line]
        drawing = [first.line, [12, 34], empty.line, [56, 78], last.line]
        self.f.groups[empty.object_id] = (empty.group_id, "0" * empty.capacity, "L")
        d = Mock()
        d.prepare_opener.return_value = self.f
        d.wait.return_value = self.f
        with (
            patch.object(tracker, "log"),
            patch.object(tracker, "Travel") as factory,
            patch.object(tracker, "fight_site", return_value=True) as fight,
        ):
            tracker.Driver.run_sweep(d, lines, 500001, drawing, 1000004, [1000004, None, None])
        self.assertEqual(fight.call_count, 2)
        factory.return_value.approach.assert_not_called()
        self.assertTrue(factory.call_args.kwargs["after_battle"])
        leg = factory.return_value.run.call_args.args[0]
        path = travel.Path(leg.points, preserve=True)
        self.assertEqual(
            [(p.x, p.z) for p in path.points],
            [(first.x, first.z), (12, 34), (empty.x, empty.z), (56, 78), (last.x, last.z)],
        )

    def test_large_route(self):
        costs = [[abs(i - j) + ((7 * i + 3 * j) % 17) for j in range(8)] for i in range(9)]

        def total(path):
            return sum(costs[i][j] for i, j in zip([8] + path, path))

        self.assertEqual(
            total(sweep.large_route(costs, lambda: None)), total(sweep.optimal(costs, lambda: None))
        )
        chain = [[abs(i - j) for j in range(20)] for i in range(21)]
        self.assertEqual(sweep.optimal(chain, lambda: None), list(reversed(range(20))))

    def test_blocked_button_explains_missing_roles(self):
        q = QApplication.instance() or QApplication([])
        f = replace(
            self.f,
            team=tuple(replace(h, role=r) for h, r in zip(self.f.team, [104001, 101010, 107001])),
        )
        with (
            patch.object(app, "read", return_value=f),
            patch.object(app, "game_pid", return_value=1),
            patch.object(app, "start") as run,
        ):
            u = app.App()
            try:
                u.search.setText("迅狼")
                self.assertTrue(u.sweep_button.isEnabled())
                self.assertIn("米砂、枫糖", u.sweep_hint.text())
                u.sweep_button.click()
                self.assertIn("米砂、枫糖", u.message.text())
                run.assert_not_called()
                u.test_path_button.click()
                run.assert_called_once()
                self.assertTrue(run.call_args.kwargs["test_path"])
                self.assertEqual(run.call_args.kwargs["sweep"], u.path)
                self.assertFalse(u.test_path_button.isEnabled())
                self.assertFalse(u.sweep_button.isEnabled())
                self.assertEqual(u.go.text(), "停止测试")
                u.worker = None
                u.running(False)
                u.frame = self.f
                self.assertIn("没有确认", u.sweep_blocker([]))
            finally:
                u.close()
                q.processEvents()

    def test_button(self):
        q = QApplication.instance() or QApplication([])
        with (
            patch.object(app, "read", return_value=self.f),
            patch.object(app, "game_pid", return_value=1),
            patch.object(app, "start") as start,
        ):
            u = app.App()
            try:
                u.search.setText("迅狼")
                u.sweep_button.click()
                self.assertFalse(start.call_args.kwargs["test_path"])
                self.assertEqual(set(start.call_args.kwargs["sweep"]), {s.line for s in self.spots})
                transfers = start.call_args.kwargs["transfers"]
                self.assertEqual(len(transfers), len(u.path))
                self.assertGreater(sum(bool(i) for i in transfers), 1)
                self.assertEqual(
                    {line: node for line, node in zip(u.path, transfers) if node},
                    {line: n.id for line, n in u.chart.transfers.items()},
                )
                self.assertFalse(u.sweep_button.isEnabled())
                self.assertEqual(u.go.text(), "停止扫荡")
            finally:
                u.worker = None
                u.close()
                q.processEvents()

    def test_boss_and_contiguous_groups(self):
        boss = model.BOSSES[1001001]
        a, b, c = [
            replace(s, x=boss.x + dx, y=boss.y, z=boss.z)
            for dx, s in zip((-950, -945, 0), self.spots)
        ]
        nodes = {
            1: model.Node(1, 0, a.x, a.y, a.z, "普通", False),
            boss.id: model.Node(boss.id, 0, c.x, c.y, c.z, boss.name, False),
            1000100: model.Node(1000100, 0, b.x, b.y, b.z, "边界", True),
        }
        legs = sweep.system_path([a, b, c], nodes)
        self.assertEqual({l.node for l in legs}, {1, None, boss.id})
        self.assertEqual(next(l.spot for l in legs if l.node == boss.id), c)
        self.assertEqual(
            sweep.plan(replace(self.f, nodes=nodes, x=a.x, y=a.y, z=a.z), [c], initial=False)[
                0
            ].node,
            boss.id,
        )

    def test_transfer_schedule_survives_empty_spawns(self):
        d = Mock()
        d.wait.return_value = self.f
        self.f.groups.clear()
        lines = [s.line for s in self.spots[:3]]
        with (
            patch.object(tracker, "log"),
            patch.object(tracker, "Travel") as mover,
            patch.object(tracker, "fight_site") as fight,
        ):
            tracker.Driver.run_sweep(d, lines, 500001, lines, 1000001, [1000001, None, 1001002])
            self.assertEqual(
                [(c.args[0].line, c.args[2]) for c in d.transfer.call_args_list],
                [(lines[0], 1000001), (lines[2], 1001002)],
            )
            self.assertEqual(mover.return_value.run.call_count, 3)
            fight.assert_not_called()

    def test_static_boss_pins_are_always_included(self):
        for world in model.WORLDS:
            nodes = model.transfer_nodes(world)
            self.assertEqual(
                set(nodes) & model.BOSSES.keys(),
                {i for i, b in model.BOSSES.items() if b.world == world},
            )
            self.assertFalse(set(nodes) & model.BORDERS)
