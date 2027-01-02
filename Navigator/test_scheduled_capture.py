"""Offline replays of scheduled station selection, movement and capture."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import catch_rules as rules
import catching
import model
import tracker
from test_catching import COMMON, FIRST, ODD, PAIR, SHINY, STOCK, scan
from test_combat import state


class ScheduledCaptureTests(TestCase):
    def setUp(self):
        self.a = PAIR
        self.b = replace(PAIR, line=2, object_id=999, members=(), capacity=1)
        self.c = replace(self.b, line=3, object_id=888)
        self.catalog = {s.line: s for s in (self.a, self.b, self.c)}
        self.frame = replace(
            state(), groups={s.object_id: (s.group_id, "1" * s.capacity, "L")
                             for s in self.catalog.values()},
            rarities={self.a.object_id:"03", 999:"0", 888:"4"},
            mount=0, scanned=True, locked=0, in_battle=False,
        )
        self.node = next(iter(model.transfer_nodes(100)))
        self.plan = dict(sweep=[1,2,3], drawing=[1,2,3], pet=PAIR.pet, family=False,
                         transfers=[self.node,None,None], origin=self.node,
                         include_boss=True, avoid_boss=False, system=False)
        self.enterContext(patch.object(tracker,"log"))
        self.enterContext(patch.object(tracker,"spawn_groups",return_value=self.catalog))

    def test_legacy_card_choices_cannot_spend_rainbow_without_checkbox(self):
        for setting in ({"card": rules.RAINBOW}, {"overrides": {str(SHINY.pet): rules.RAINBOW}}):
            opts = rules.StationRules(rules.task_cards() | setting)
            with self.assertRaisesRegex(ValueError, "重新设置常规用卡"):
                catching.choose(PAIR, opts, scan(SHINY), self.frame, set())

    def test_rainbow_only_for_pure_shiny_in_both_card_modes(self):
        for auto in (True, False):
            opts = rules.StationRules(rules.task_cards() | {"rainbow_families": [SHINY.key[0]], "auto": auto})
            self.assertEqual(catching.choose(PAIR, opts, scan(SHINY), self.frame, set()),
                             (SHINY, rules.RAINBOW))
            self.assertFalse(opts[(500001, rules.SHINY)].requires_rainbow(rules.SHINY))
            unselected = rules.StationRules(rules.task_cards() | {
                "rainbow_families": [500001], "auto": auto,
            })
            self.assertEqual(catching.choose(PAIR, unselected, scan(SHINY), self.frame, set()),
                             (SHINY, ODD if auto else COMMON))
            for code in (1, 3, 4, 5):
                other = replace(SHINY, rarity=code)
                self.assertEqual(catching.choose(PAIR, opts, scan(other), self.frame, set()),
                                 (other, ODD if auto else COMMON))
            with self.assertRaises(catching.RainbowEmpty):
                catching.choose(PAIR, opts, scan(SHINY, stock=STOCK | {rules.RAINBOW: 0}),
                                self.frame, set())

    def test_card_selection_scoped_to_actor_and_current_station(self):
        config = rules.task_cards()
        config["overrides"][str(SHINY.pet)] = ODD
        opts = rules.StationRules(config)
        far = replace(SHINY, obj=123, entity=1)
        for rarity in range(1,6):
            wanted = replace(SHINY,rarity=rarity)
            self.assertEqual(catching.choose(PAIR,opts,scan(FIRST,far,wanted),self.frame,set()),
                             (wanted,ODD))
        self.assertEqual(catching.choose(PAIR,opts,scan(FIRST,far),self.frame,set()),(None,None))
        self.assertEqual(opts.card_for_actor(500001, STOCK), COMMON)
        self.assertIsNone(opts.card_for_actor(SHINY.pet, STOCK | {ODD:0}))
        opts = rules.StationRules(config | {"auto":True})
        self.assertEqual(opts.card_for_actor(500001,STOCK), ODD)
        self.assertIsNone(opts.card_for_actor(500001,{rules.RAINBOW:99}))

    def test_live_roll_and_empty_slots(self):
        def indices():
            return [i for _,i,_ in tracker.special_stations(
                100,[self.plan,self.plan],self.catalog,self.frame,set())]
        self.assertEqual(indices(),[0,2])
        self.frame.groups[self.a.object_id]=(self.a.group_id,"10","L")
        self.frame.rarities[888]="?"
        self.assertEqual(indices(),[])
        self.frame.rarities[999]="5"
        self.assertEqual(indices(),[1])

    def test_marker_visits_then_checks_actual_member_before_capture(self):
        for code in ("0", "5"):
            with self.subTest(code=code):
                driver = Mock()
                frame = replace(self.frame, groups={999: (self.b.group_id, "1", "C")},
                                rarities={999: "0"})
                driver.wait.return_value = driver.transfer.return_value = frame
                def arrive(*args, **kwargs):
                    frame.groups[999] = self.b.group_id, "1", "L"
                    frame.rarities[999] = code
                driver.run_sweep.side_effect = arrive
                with patch.object(tracker, "capture_station") as capture, patch("home_idle.checkpoint",return_value=None) as home:
                    result = tracker.capture_world(driver, 100, [self.plan], self.catalog,
                                                   rules.StationRules(rules.task_cards()), hints={999: None})
                home.assert_called_once()
                self.assertEqual(result, (1, 0))
                self.assertEqual(driver.run_sweep.call_args.kwargs["capture_stop"], 1)
                self.assertEqual(capture.call_count, int(code != "0"))
                driver.transfer.assert_not_called()

    def test_contiguous_edges_continue_without_return_or_combat(self):
        self.check_route([1, 2, 3], [(self.node, False)])

    def test_battle_transfers_directly_to_next_leg(self):
        other = next(n for n in model.transfer_nodes(100) if n != self.node)
        self.plan["transfers"][2] = other
        self.check_route([1, 2, 3], [(self.node, False), (other, True)])

    def test_capture_only_keeps_walking_until_battle_clears(self):
        driver = Mock(capture_only=True)
        mover = tracker.Travel(driver, tracker.log, transit=True)
        self.assertFalse(mover.needs_battle(replace(self.frame, in_battle=True)))
        self.assertTrue(mover.leaving_combat)
        self.assertFalse(mover.needs_battle(self.frame))
        self.assertFalse(mover.leaving_combat)

    def check_route(self, expected_route, expected_departures):
        driver = object.__new__(tracker.Driver)
        driver.guard = driver.focus_game = Mock()
        driver.prepare_opener = Mock(side_effect=AssertionError("combat opener"))
        frame = self.frame
        route, caught, departures = [], [], []
        def wait(predicate=lambda f: True, *args, **kwargs):
            nonlocal frame
            frame=replace(frame,seq=frame.seq+24)
            self.assertTrue(predicate(frame))
            return frame
        def transfer(goal, current, node):
            nonlocal frame
            departures.append((node, current.in_battle))
            frame=replace(frame,in_battle=False)
            return frame
        def capture(plan):
            nonlocal frame
            self.assertIsNone(plan)
            caught.append(driver.spot.line)
            frame=replace(frame,in_battle=True)
            frame.groups[driver.spot.object_id]=(driver.spot.group_id,"0"*driver.spot.capacity,"L")
            if len(caught)==1:
                frame.rarities[999]="2"
        driver.wait=wait
        driver.transfer=transfer
        with (
            patch.object(tracker, "Travel") as travel,
            patch.object(tracker, "Catcher") as catcher,
            patch.object(tracker, "fight_site") as fight,
            patch.object(tracker.sweep, "plan", side_effect=AssertionError("new route")),
            patch.object(tracker.route_preview,"Navigation"),
        ):
            travel.return_value.run.side_effect=lambda: route.append(driver.spot.line)
            catcher.return_value.__enter__.return_value.run.side_effect=capture
            tracker.capture_world(driver, 100, [self.plan], self.catalog, rules.StationRules(rules.task_cards()))
            self.assertEqual(caught,[1,2,3])
            self.assertEqual(route, expected_route)
            self.assertEqual(departures, expected_departures)
            fight.assert_not_called()
            driver.prepare_opener.assert_not_called()

    def test_ordinary_transfer_checks_the_first_complete_destination_scan(self):
        driver = tracker.Driver.__new__(tracker.Driver)
        driver.special_routes = tracker.SpecialRoutes()
        driver.release_inputs = Mock()
        start = replace(self.frame, seq=70)
        landing = replace(start, seq=72, group_start=65, rarities={})
        radar = replace(landing, seq=85, group_start=73, markers={999: None},
                        groups={999: (self.b.group_id, "1", "C")})
        driver.transfer_from_map = Mock(return_value=landing)
        def wait(predicate, **kw):
            self.assertFalse(predicate(landing))
            self.assertTrue(predicate(radar))
            return radar
        driver.wait = wait
        self.assertIs(driver.transfer(self.b, start, self.node), radar)
        self.assertEqual(driver.special_routes.hints, {100: {999: None}})

    def test_late_job_visits_only_new_objects_in_the_marked_world(self):
        driver = Mock()
        driver.wait.return_value = self.frame
        task = dict(cards=rules.task_cards(), routes={"100": [self.plan]},
                    markers={"100": {"888": None}}, only_new=True)
        with patch("tracker.capture_station") as capture, patch("home_idle.checkpoint", return_value=None):
            tracker.run_special_task(driver, task)
        driver.transfer.assert_not_called()
        driver.run_sweep.assert_called_once()
        self.assertEqual(capture.call_args.args[1].object_id, 888)

    def test_all_maps_start_here_and_transfer_even_if_first_map_empty(self):
        driver = Mock()
        other = replace(self.b, world=101, line=4)
        self.catalog[4] = other
        frame = replace(self.frame, world=101, scene=101, rarities={})
        def wait(predicate=lambda f: True, *args, **kwargs):
            nonlocal frame
            frame = replace(frame, seq=frame.seq + 24)
            self.assertTrue(predicate(frame))
            return frame
        def transfer(goal, current, node):
            nonlocal frame
            self.assertEqual((current.world, goal.world), (101, 100))
            frame = replace(frame, world=100, scene=100)
            return frame
        driver.wait = wait
        driver.transfer = Mock(side_effect=transfer)
        task = dict(cards=rules.task_cards(), routes={
            "100": [self.plan], "101": [dict(self.plan, sweep=[4])],
        })
        result = tracker.run_special_task(driver, task)
        self.assertEqual(result, tracker.EMPTY_SWEEP)
        driver.transfer.assert_called_once()
        self.assertIn("全部地图", driver.finish_summary)

    def test_cross_map_goes_straight_to_marked_leg(self):
        other = next(n for n in model.transfer_nodes(100) if n != self.node)
        self.plan["transfers"][2] = other
        driver = Mock()
        home = replace(self.frame, world=101, scene=101)
        arrived = replace(self.frame, rarities={self.a.object_id: "00", 888: "4"})
        driver.transfer.return_value = arrived
        driver.wait.side_effect = [home, arrived, arrived, arrived, arrived]
        with patch.object(tracker, "capture_station"):
            tracker.capture_world(driver, 100, [self.plan], self.catalog,
                                  rules.StationRules(rules.task_cards()), hints={888: None})
        driver.transfer.assert_called_once_with(self.c, home, other)
        self.assertEqual(driver.run_sweep.call_args.kwargs["landed_node"], other)

    def test_both_worlds_share_rules_and_total(self):
        driver = Mock()
        driver.wait.return_value = replace(self.frame, world=100)
        task = dict(cards=rules.task_cards(), routes={"100": [self.plan], "101": [self.plan]})
        with patch.object(tracker, "capture_world", side_effect=[(0, 0), (2, 3)]) as run:
            self.assertIsNone(tracker.run_special_task(driver, task))
            self.assertEqual([call.args[1] for call in run.call_args_list], [100, 101])
            self.assertIs(run.call_args_list[0].args[-1], run.call_args_list[1].args[-1])
            self.assertIn("确认捕获 3 只", driver.finish_summary)
