"""Scheduled and mixed sweeps must agree on every combat participant."""

from contextlib import ExitStack
from dataclasses import replace
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import launch
import model
import rotation
import tasks
import tracker
import travel
from mixed_sweep import Stop
from sweep_progress import slot_of
from test_catching import FIRST, COMMON, ODD, scan
from test_combat import default_plan_book, state


class TaskCombatTests(TestCase):
    def setUp(self):
        self.enterContext(default_plan_book())
        self.enterContext(patch.object(tracker, "log"))
        self.enterContext(patch.object(tracker.catch_rules, "load", return_value=[]))
        self.enterContext(patch("home_idle.checkpoint", return_value=None))
        self.catalog = model.spawn_groups()
        by_id = {p.object_id: p for p in self.catalog.values() if p.world == 100}
        self.start, self.pair, self.other = (by_id[i] for i in (6101581, 6101682, 6101586))
        self.rows = [(self.pair.line, self.pair.pet, False, True)]
        self.regular = list(tracker.resolve_stops(self.rows, self.catalog))
        self.targets = tracker.SweepTargets(self.regular)
        self.driver = Mock(spot=self.start, pet=self.start.pet, capture_only=False,
                           mixed=None, departing=False, scheduled_stops=self.regular)
        self.driver.sweep_progress = tracker.SweepProgress(
            100, {6101581, 6101682}, Mock(), targets=self.targets
        )
        self.driver.prepare_opener.side_effect = lambda plan, f, **kwargs: f
        self.frame = replace(
            state(), x=self.start.x, y=self.start.y, z=self.start.z, world=100,
            forward=(0, 0, 1), scanned=True, in_battle=True, locked=94715,
            attackers={94715, 94722, 99},
            groups={6101581: (5024, "0", "L"), 6101682: (5184, "11", "L"),
                    6101586: (5024, "1", "L")},
            foes={94715: slot_of(self.pair.sites[0]), 94722: slot_of(self.pair.sites[1]),
                  99: slot_of(self.other)},
            monsters={e: model.Monster(e, 500093, self.start.x + d, self.start.y, self.start.z)
                      for e, d in ((94715, 4.5), (94722, 5.1), (99, 1))},
        )

    def departure(self):
        check = partial(tracker.finish_combat, self.driver, rotation.DEFAULT, [], set())
        return tracker.DepartureBattle(self.driver, check, tracker.RotationProgress())

    def after(self, *dead):
        f = self.frame
        bits = "".join("0" if i in dead else "1" for i in (94715, 94722))
        return replace(f, seq=f.seq + len(dead), locked=99, attackers={99},
                       groups={**f.groups, 6101682: (5184, bits, "L")},
                       monsters={e: m for e, m in f.monsters.items() if e not in dead},
                       foes={e: k for e, k in f.foes.items() if e not in dead})

    def test_round_end_late_skill_aggro_clears_task_first_then_attackers_before_escape(self):
        d = object.__new__(tracker.Driver)
        d.pause_targets = self.targets
        d.spot, d.deadline = None, 100
        d.guard, d.focus_game, d.release_lock, d.release_inputs = Mock(), Mock(), Mock(), Mock()
        d.prepare_opener = lambda plan, f, **kwargs: f
        d.begin_pause = Mock(return_value="pageMainCity")
        d.confirm_pause = Mock(return_value=True)
        events = []
        d.key = lambda key: events.append(("key", key))
        f = replace(self.frame, top_page="pageMainCity", scene=100, grounded=True)
        idle = replace(f, in_battle=False, locked=99, attackers=set())
        # First frame says idle. The previous caster still has an active
        # skill, and a delayed hit on two scheduled members restarts combat.
        casting = replace(idle, team=(*idle.team[:-1], replace(idle.team[-1], q_active=1)))
        remaining = replace(self.after(94715), top_page="pageMainCity", scene=100)
        other = replace(self.after(94715,94722), top_page="pageMainCity", scene=100)
        frames = iter([idle, casting, casting, casting, f, remaining, other, idle, idle] + [idle]*8)
        clock = [0.]
        def wait(*a, **kw):
            clock[0] += .5
            return replace(next(frames), seq=int(clock[0]*2))
        d.wait = wait
        def battle(run):
            events.append(("fight", run.attacker))
        with (patch.object(tracker.time, "monotonic", side_effect=lambda: clock[0]),
              patch.object(tracker.Battle, "run", battle),
              patch.object(rotation, "load", return_value=rotation.DEFAULT)):
            with tracker.sweep_session(d, scheduled=True, pause_only=True):
                pass
        self.assertEqual(events, [("fight",94715), ("fight",94722), ("fight",99),
                                  ("key",tracker.wc.VK_ESCAPE)])
        self.assertGreaterEqual(clock[0], 6)
        self.assertIsNone(d.spot)
        d.confirm_pause.assert_called_once()

    def test_mixed_daily_boss_disappears_then_late_aggro_is_cleared_before_resuming(self):
        import boss_sweep
        boss, = model.daily_heads(100, "10001646,9105,500820,1,100,5")
        point = boss_sweep.site(boss)
        stop = Stop("BOSS 扫荡", point, point.line, boss, True, True)
        self.enterContext(patch.dict(model.DAILY_BOSSES, {100: (boss,)}))
        d = self.driver
        d.deadline, d.pause_targets, d.auto_resume = 180, self.targets, True
        d.finish_before_pause = tracker.Driver.finish_before_pause.__get__(d)
        mix = object.__new__(tracker.MixedSweep)
        mix.completed = set()
        idle = replace(self.frame, scene=100, top_page="pageMainCity", grounded=True,
                       in_battle=False, attackers=set(), daily_known=True, locked=94715)
        fight = replace(idle, in_battle=True, attackers={99})
        clock, events = [0.], []
        # Approach, quota confirmation and first HUD sample all appear idle.
        frames = iter([idle, idle, idle, fight] + [idle] * 12)
        def wait(predicate=lambda f: True, **kw):
            clock[0] += .4
            f = replace(next(frames), seq=round(clock[0]*10))
            self.assertTrue(predicate(f))
            return f
        d.wait.side_effect = wait
        def cleared(*args, **kwargs):
            model.DAILY_BOSSES[100] = ()
            self.assertFalse(tracker.boss_site(point))
            return True
        def battle(run):
            events.append(run.attacker)
        mix.verify_stop = Mock(return_value=(point, idle))
        with (patch.object(tracker.time, "monotonic", side_effect=lambda: clock[0]),
              patch.object(tracker, "Travel"), patch.object(tracker, "eligible"),
              patch.object(tracker, "site_count", return_value=1),
              patch.object(tracker, "fight_site", side_effect=cleared),
              patch.object(tracker, "leave_cleared_station") as depart,
              patch.object(tracker.Battle, "run", battle),
              patch.object(rotation, "load", return_value=rotation.DEFAULT),
              patch("home_idle.checkpoint", side_effect=lambda *_: events.append("home"))):
            current = mix.insert(d, idle, stop, True)
        self.assertEqual(events, [99, "home"])
        depart.assert_not_called()
        self.assertIs(d.spot, self.start)
        self.assertFalse(current.in_battle)
        self.assertFalse(d.departing)
        d.key.assert_not_called()

    def test_standalone_boss_still_in_combat_uses_verified_attackers_before_next_leg(self):
        import boss_sweep
        d = self.driver
        p = self.start
        boss, = model.daily_heads(100, f"10001646,9105,500820,{p.x},{p.y},{p.z}")
        self.enterContext(patch.dict(model.DAILY_BOSSES, {100: (boss,)}))
        point = boss_sweep.site(boss)
        current = replace(self.frame, top_page="pageMainCity", in_battle=False, attackers=set(),
                          groups={point.object_id: (point.group_id, "1", "L")},
                          monsters={7: model.Monster(7, point.pet, p.x, p.y, p.z)},
                          foes={7: slot_of(point)}, locked=0, daily_known=True)
        d.wait.side_effect = lambda *a, **kw: current
        d.transfer.return_value = current
        def clear(*a, **kw):
            nonlocal current
            model.DAILY_BOSSES[100] = ()
            current = replace(self.frame, top_page="pageMainCity", attackers={99},
                              groups={point.object_id: (point.group_id, "0", "L")})
            return True
        def settle(f, *, reason):
            self.assertEqual(f.attackers, {99})
            return replace(f, in_battle=False, attackers=set())
        d.finish_before_pause.side_effect = settle
        with (patch.object(tracker, "Travel"), patch.object(tracker, "fight_site", side_effect=clear),
              patch.object(tracker, "leave_cleared_station") as depart):
            tracker.Driver.run_sweep(d, [point.line], point.pet, scheduled=True,
                                     include_boss=True, avoid_boss=True, boss_target=point)
        d.finish_before_pause.assert_called_once()
        depart.assert_not_called()

    def test_home_menu_combat_returns_to_world_before_fighting_and_restores_route(self):
        d = object.__new__(tracker.Driver)
        d.pause_targets = self.targets
        d.spot, d.deadline, d.departing, d.auto_resume = self.start, 100, True, True
        d.guard, d.release_inputs = Mock(), Mock()
        fight = replace(self.frame, top_page="pageMainCity", scene=100, grounded=True)
        menu = replace(fight, top_page="pageMainMenu")
        idle = replace(fight, in_battle=False, attackers=set())
        d.resume_menu = Mock(return_value=fight)
        frames = iter(replace(idle,seq=i) for i in range(100,108))
        clock = [0.]
        def wait(**kw):
            clock[0] += .4
            return next(frames)
        d.wait = wait
        def cleanup(*args, **kwargs):
            d.resume_menu.assert_called_once_with(menu)
            self.assertIs(args[4], fight)
            self.assertFalse(d.auto_resume)
            self.assertFalse(d.departing)
            return idle
        with (patch.object(tracker.time,"monotonic",side_effect=lambda:clock[0]),
              patch.object(tracker,"finish_combat",side_effect=cleanup) as combat,
              patch.object(rotation,"load",return_value=rotation.DEFAULT)):
            final = d.finish_before_pause(menu)
        combat.assert_called_once()
        self.assertFalse(final.in_battle)
        self.assertGreaterEqual(clock[0], 1.2)
        self.assertIs(d.spot, self.start)
        self.assertTrue(d.auto_resume and d.departing)

    def test_failed_home_cleanup_never_calls_failure_pause(self):
        d = self.driver
        with self.assertRaises(tracker.PauseCombatFailed), tracker.sweep_session(d):
            raise tracker.PauseCombatFailed("仍在战斗")
        d.begin_pause.assert_not_called()
        d.key.assert_not_called()

    def test_pause_ignores_neutral_lock_and_picks_up_new_aggro(self):
        choose = tracker.PauseAttackers(self.targets)
        f = replace(self.frame, locked=99, attackers=set())
        self.assertIsNone(choose(f))
        self.assertEqual(choose(replace(f, attackers={99}))[0], 99)
        self.assertEqual(choose(replace(f, attackers={94722}))[0], 94722)
        self.assertEqual(choose(replace(f, attackers={99}, enemy_hp={94722:0}))[0], 99)

    def test_pause_without_verified_attacker_times_out_without_esc(self):
        d = object.__new__(tracker.Driver)
        d.pause_targets = self.targets
        d.spot, d.deadline = None, 100
        d.guard, d.focus_game, d.release_inputs, d.key = Mock(), Mock(), Mock(), Mock()
        d.begin_pause = Mock()
        clock = [0.]
        def wait(*a, **kw):
            clock[0] += 1
            return replace(self.frame, top_page="pageMainCity", seq=int(clock[0]), attackers=set())
        d.wait = wait
        with (patch.object(tracker.time, "monotonic", side_effect=lambda: clock[0]),
              self.assertRaisesRegex(tracker.CombatStalled, "未自动暂停"),
              tracker.sweep_session(d, scheduled=True, pause_only=True)):
            pass
        d.begin_pause.assert_not_called()
        d.key.assert_not_called()
        self.assertIsNone(d.combat_end)

    def test_scheduled_and_mixed_clear_both_actors_before_departing(self):
        for mixed in (False, True):
            with self.subTest(mixed=mixed), patch.object(tracker, "Travel") as mover:
                d = self.driver
                d.reset_mock()
                d.departing = False
                d.spot = self.start
                f = self.frame
                current = replace(
                    f, locked=0, in_battle=False, attackers=set(),
                    groups={**f.groups, 6101581: (5024, "1", "L")},
                    foes={**f.foes, 94714: slot_of(self.start)},
                    monsters={**f.monsters, 94714: model.Monster(
                        94714, self.start.pet, self.start.x, self.start.y, self.start.z
                    )},
                )
                events = []
                d.wait.side_effect = lambda *args, **kwargs: current
                d.release_lock.side_effect = lambda: events.append("unlock")
                d.transfer.return_value = current

                def fight(battle):
                    nonlocal current
                    self.assertFalse(d.departing)
                    events.append(battle.attacker)
                    if not battle.attacker:
                        battle.progress.on_scan(f)
                        current = replace(f, attackers={99})
                        battle.cleared = True
                    elif battle.attacker == 94715:
                        current = self.after(94715)
                    elif battle.attacker == 94722:
                        current = self.after(94715, 94722)
                    else:
                        self.fail("同种但未选入任务的近处敌人不应被攻击")

                with patch.object(tracker.Battle, "run", fight):
                    if mixed:
                        d.mixed = object.__new__(tracker.MixedSweep)
                        d.mixed.targets = self.targets
                        d.mixed.by_line = {area.line: (area, form, groups)
                                           for area, form, groups in self.regular}
                        d.mixed.completed = set()
                        d.sweep_progress = None
                        stop = Stop("奇波扫荡", self.start, self.start.line, self.start.pet, False)
                        d.mixed.encounter(d, current, stop, Mock(), False)
                    else:
                        tracker.Driver.run_sweep(d, [self.start.line], self.start.pet,
                                                 scheduled=True)
                self.assertEqual(events, [0, 94715, 94722, "unlock"])
                self.assertTrue(d.departing)
                self.assertEqual(d.spot, self.start)
                mover.return_value.mount.assert_not_called()

    def test_only_exact_live_scheduled_slots_count(self):
        f = self.frame
        for frame in (
            replace(f, attackers={99}, locked=99),
            replace(f, foes={94715: (6101682, 5184, 2)}),
            replace(f, foes={94715: (6101682, 999, 0)}),
            replace(f, enemy_hp={94715: 0, 94722: 0}),
            replace(f, world=101),
            replace(f, mount=6),
            replace(f, monsters={94715: replace(f.monsters[94715], pet=500001)}),
        ):
            self.assertFalse(self.departure().needs_check(frame))
        self.assertIsNone(self.departure().choose(replace(f, attackers=set())))

    def test_scan_gap_and_lost_aggro_cannot_complete_the_fight(self):
        check = self.departure()
        check.observe(self.frame)
        gap = replace(self.frame, monsters={}, attackers=set(), locked=0, foes={})
        self.assertTrue(check.needs_check(gap))
        self.assertIsNone(check.choose(gap))
        self.assertEqual(check.choose(self.after(94715))[0], 94722)
        self.assertFalse(check.needs_check(self.after(94715, 94722)))

    def test_new_arrival_during_cleanup_is_also_required(self):
        check = self.departure()
        f = replace(self.frame, attackers={94715})
        check.observe(f)
        self.assertEqual(list(check.pending.values()), [94715])
        followup = replace(self.after(94715), attackers={94722, 99})
        self.assertEqual(check.choose(followup)[0], 94722)
        self.assertEqual(list(check.pending.values()), [94722])
        self.assertFalse(check.needs_check(replace(followup, enemy_hp={94722: 0})))

    def test_unknown_actor_requires_confirmation_before_moving(self):
        f = self.frame
        gap = replace(f, seq=f.seq + 1, attackers=set(), locked=0, monsters={}, foes={})
        check = self.departure()
        check.observe(f)
        self.driver.wait.side_effect = [gap, self.after(94715), self.after(94715, 94722)]
        with patch.object(tracker.Battle, "run") as fight:
            tracker.leave_cleared_station(self.driver, gap, check)
        fight.assert_called_once()
        self.assertTrue(self.driver.departing)
        self.assertFalse(check.pending)

    def test_unconfirmed_task_cannot_be_counted_as_complete(self):
        check = self.departure()
        check.observe(self.frame)
        gap = replace(self.frame, attackers=set(), locked=0, monsters={}, foes={})
        self.driver.wait.return_value = gap
        with patch.object(tracker.time, "monotonic", side_effect=[0, 1, 5, 6]):
            self.assertIs(tracker.leave_cleared_station(self.driver, gap, check), gap)
        self.assertTrue(self.driver.departing)
        self.assertFalse(check.needs_check(self.frame))
        self.assertEqual(check.deferred,{94715,94722})
        self.assertFalse(self.driver.sweep_progress.done)
        self.assertTrue(self.departure().needs_check(self.frame))

    def test_unconfirmed_departure_after_disengage_continues_without_transfer(self):
        check = self.departure()
        check.observe(self.frame)
        gap = replace(self.frame, attackers=set(), locked=0, in_battle=False, monsters={}, foes={})
        after = replace(gap,seq=gap.seq+1)
        self.driver.wait.return_value = after
        self.assertIs(tracker.leave_cleared_station(self.driver,gap,check),after)
        self.assertEqual(self.driver.wait.call_count,1)
        self.driver.transfer.assert_not_called()
        self.assertFalse(self.driver.sweep_progress.done)

    def test_repeated_failed_attackers_do_not_abort_other_stations(self):
        check = self.departure()
        self.driver.wait.return_value = self.frame
        with patch.object(tracker.Battle, "run") as run:
            tracker.leave_cleared_station(self.driver,self.frame,check)
        self.assertEqual(run.call_count,6)
        self.assertEqual(check.deferred,{94715,94722})
        self.assertTrue(self.driver.departing)
        self.assertFalse(self.driver.sweep_progress.done)

    def test_ignored_station_and_unselected_sibling_are_not_tasks(self):
        area, form, groups = self.regular[0]
        targets = self.driver.sweep_progress.targets = tracker.SweepTargets()
        targets.add(area, form, groups, {area.line})
        self.assertFalse(self.departure().needs_check(self.frame))
        targets.add(model.singles(area)[1], form, groups)
        self.assertEqual(self.departure().choose(self.frame)[0], 94722)

    def test_task_capture_accepts_only_selected_participants_even_when_all_attack(self):
        area, form, groups = self.regular[0]
        targets = self.driver.sweep_progress.targets = tracker.SweepTargets()
        targets.add(area, form, groups, {area.line})
        targets.add(model.singles(area)[1], form, groups)
        def actor(entity):
            mob = self.frame.monsters[entity]
            obj, group, slot = self.frame.foes[entity]
            return replace(FIRST, entity=entity, pet=mob.pet, obj=obj, group=group,
                           slot=slot, x=mob.x, y=mob.y, z=mob.z)
        sibling, selected, other = map(actor, (94715, 94722, 99))
        local = tracker.catch_rules.Rule((selected.key,), (COMMON,))
        saved = tracker.catch_rules.Rules([local])
        def catcher():
            settings = tracker.catch_rules.for_task(saved, [local.uid])
            return tracker.Catcher(self.driver, tracker.catch_rules.active(settings), Mock(), monitor=True)
        runner = catcher()
        self.assertEqual(runner.select(self.frame, scan(other, sibling, selected, aimed=other.entity)),
                         (selected, COMMON))
        self.assertIsNone(runner.select(self.frame, scan(other, sibling))[0])
        # A cleanup fight changes driver.spot to the bystander. It is still
        # absent from the scheduled roster, even when it is the current lock.
        self.driver.spot = self.other
        bystander = replace(self.frame, locked=other.entity, attackers={other.entity},
                            monsters={other.entity: self.frame.monsters[other.entity]})
        self.assertIsNone(catcher().select(bystander, scan(other))[0])
        self.assertFalse(catcher().needs_feed(bystander))
        self.assertFalse(catcher().conflict(bystander, scan()))
        # A global rule for this family retains its own card on non-task actors.
        saved.append(tracker.catch_rules.Rule((selected.key,), (ODD,), enabled=True))
        self.assertEqual(catcher().select(bystander, scan(other)), (other, ODD))
        self.assertEqual(catcher().select(self.frame, scan(selected)), (selected, COMMON))

    def test_late_task_arrival_interrupts_takeoff(self):
        d = self.driver
        mover = travel.Travel(d, Mock(), transit=True)
        mover.sweep_leg = True
        mover.keys = Mock()
        mover.next = Mock(return_value=self.frame)
        check = self.departure()
        idle = replace(self.frame, attackers={99}, locked=0)
        tracker.leave_cleared_station(d, idle, check)
        self.assertFalse(mover.needs_battle(idle))
        self.assertIs(mover.mount(idle), self.frame)
        self.assertTrue(mover.needs_battle(self.frame))
        self.assertTrue(mover.combat_blocks_mount(self.frame))
        self.assertFalse(any(c.args and c.args[0] for c in mover.keys.call_args_list))

    def test_distant_queued_station_is_combat_only_even_without_mixing(self):
        a, b = self.other, self.pair
        items = [[100, 0, a.pet, None], [100, 0, b.pet, None]]
        combat = []
        with patch.object(tasks, "resolve_task", return_value={
            "sweep": [b.line], "pet": b.pet, "family": False,
        }):
            shared = tasks.shared_targets(Mock(catalog=self.catalog), items, 0,
                                          {"sweep": [a.line]}, combat=combat)
        self.assertEqual(shared, [])
        self.assertEqual(combat, self.rows)

    def test_launcher_passes_full_roster_to_both_worker_modes(self):
        with (
            TemporaryDirectory() as tmp,
            patch.object(launch, "DATA", Path(tmp)),
            patch.object(tracker, "DATA", Path(tmp)),
            patch.object(launch, "game_pid", return_value=1),
            patch.object(launch, "CANCEL"),
            patch("route_preview.reset_navigation"),
            patch.object(launch.shell, "ShellExecuteEx", return_value={"hProcess": 1}) as start,
        ):
            for mixed in (None, {"round": [1, 1], "radius": 10, "stops": []}):
                with self.subTest(mixed=bool(mixed)):
                    launch.start(self.start.line, scheduled=True, combat_targets=self.rows,
                                 mixed=mixed, task_started=1, capture_rules=["a" * 32])
                    flags = start.call_args.kwargs["lpParameters"].split()
                    d = Mock()
                    with patch("sys.argv", flags), tracker.sweep_session(d, scheduled=True):
                        self.assertEqual(tracker.task_payload("--capture-rules", "rules"), ["a" * 32])
                        self.assertEqual(d.scheduled_stops[0][0], self.pair)
                        if mixed:
                            self.assertTrue(d.mixed.targets(self.frame, 94715, self.frame.monsters[94715]))
                    self.assertFalse(list(Path(tmp).glob("*.json")))


class MixedChainArrivalTests(TestCase):
    """The 6 → 10 segment of the light-element sweep has three intermediate fights."""

    def setUp(self):
        self.enterContext(patch.object(tracker, "log"))
        self.enterContext(patch.object(tracker, "DATA", Path(self.enterContext(TemporaryDirectory()))))
        catalog = model.spawn_groups()
        areas = {(s.object_id, s.group_id): s for s in catalog.values() if s.world == 100}
        self.points = [areas[key] for key in (
            (6101682, 5184), (6101586, 5024), (6101597, 5046), (6101263, 5239), (6101679, 5184)
        )]
        self.other = areas[6101263, 5047]
        self.steps = [(s.line, str(i)) for i, s in enumerate(self.points[1:], 7)]
        config = {
            "round": [1, 1], "radius": 100, "avoid": False,
            "stops": [(s.line, None, False, True) for s in self.points[1:]],
            "planned_paths": {str(i): [[s.x, s.y, s.z] for s in (a, b)]
                              for i, (a, b) in enumerate(zip(self.points, self.points[1:]), 7)},
        }
        self.mix = tracker.MixedSweep(config, self.enterContext(ExitStack()))
        self.frame = replace(
            state(), seq=20, world=100, mount=6, locked=0, scanned=True, in_battle=False,
            groups={6101679: (5184, "11", "L")}, foes={}, monsters={},
        )

    def test_unknown_or_cached_stops_are_not_collapsed_into_ten(self):
        for mask in (None, "0", "?"):
            with self.subTest(mask=mask):
                groups = dict(self.frame.groups)
                if mask:
                    groups.update({s.object_id: (s.group_id, mask, "C") for s in self.points[1:4]})
                links = list(self.mix.chain_links(self.steps, replace(self.frame, groups=groups)))
                self.assertEqual([l.key for l in links], ["7", "8", "9", "10"])
                self.assertTrue(all(len(l.points) == 2 for l in links))

    def test_loaded_empty_stop_still_skips_and_protected_stop_is_not_attacked(self):
        groups = {**self.frame.groups, 6101586: (5024, "0", "L")}
        rare = self.points[2]
        protected = Stop("特殊奇波捕捉", rare, rare.object_id, None, False)
        with patch.object(self.mix, "available", return_value=[protected]):
            links = list(self.mix.chain_links(self.steps, replace(self.frame, groups=groups)))
        self.assertEqual([l.key for l in links], ["9", "10"])

    def test_full_chain_dismounts_and_fights_each_live_stop_in_order(self):
        current = self.frame
        driver = Mock(spot=self.points[0], mixed=self.mix, capture_only=False,
                      deadline=10, sweep_progress=None, departing=False)
        driver.wait.side_effect = lambda *args, **kwargs: current
        mover = travel.Travel(driver, Mock(), transit=True)
        mover.sweep_leg = True
        events = []

        def arrive(approach):
            nonlocal current
            point = approach.spot
            active = self.other if point.object_id == self.other.object_id else point
            actor = model.Monster(88, active.pet, active.x, active.y, active.z)
            current = replace(
                current, seq=current.seq + 10, x=active.x, y=active.y, z=active.z,
                mount=6, groups={active.object_id: (active.group_id, "1" * active.capacity, "L")},
                monsters={88: actor}, foes={88: slot_of(active)},
            )
            self.assertIs(approach.station_state(current), True)

        def land(*args, **kwargs):
            nonlocal current
            current = replace(current, mount=0)
            return current

        def fight(battle):
            nonlocal current
            self.assertEqual(current.mount, 0)
            point = battle.spot
            self.assertEqual(slot_of(point), current.foes[88])
            events.append(point.object_id)
            battle.cleared = True
            current = replace(current, monsters={}, foes={},
                              groups={point.object_id: (point.group_id, "0" * point.capacity, "L")})

        with (
            default_plan_book(),
            patch("home_idle.checkpoint", return_value=None),
            patch.object(tracker.catch_rules, "load", return_value=[]),
            patch.object(tracker.Travel, "run", arrive),
            patch.object(travel.Travel, "keys"),
            patch.object(travel.Travel, "dismount", land),
            patch.object(tracker.Battle, "run", fight),
        ):
            links = self.mix.chain_links(self.steps, current)
            self.mix.fly_links(mover, current, links, None, False)
        self.assertEqual(events, [6101586, 6101597, 6101263, 6101679])
        self.assertEqual(driver.cleared_launch.object_id, events[-1])

    def test_number_nine_keeps_route_id_and_rebinds_live_variant(self):
        planned = self.points[3]
        groups = {**self.frame.groups, planned.object_id: (self.other.group_id, "1", "C")}
        f = replace(self.frame, groups=groups, x=planned.x, y=planned.y, z=planned.z)
        stop = next(link.stop for link in self.mix.chain_links(self.steps, f) if link.key == "9")
        self.assertEqual(stop.ident, planned.line)
        self.assertEqual(stop.point.group_id, self.other.group_id)
        stale = replace(f, groups={planned.object_id: (self.other.group_id, "0", "C")})
        scan = tracker.StationScan(stop.point, local_only=True)
        self.assertFalse(any(scan(replace(stale, seq=i)) for i in range(20, 24)))
        actor = model.Monster(88, planned.pet, planned.x, planned.y, planned.z)
        current = replace(f, seq=35, foes={88: slot_of(planned)}, monsters={88: actor},
                          groups={planned.object_id: (planned.group_id, "1", "L")})

        def wait(ready, **kwargs):
            self.assertFalse(ready(replace(stale, seq=21)))
            self.assertTrue(ready(current))
            return current

        station, latest = self.mix.verify_stop(Mock(wait=wait), stop, stale)
        self.assertIs(latest, current)
        self.assertEqual(slot_of(station), slot_of(planned))
        self.assertEqual(station.pet, planned.pet)

    def test_next_insert_cleared_in_previous_fight_is_not_visited(self):
        point = self.points[1]
        live = replace(self.frame, groups={point.object_id:(point.group_id, "1"*point.capacity, "L")})
        links = list(self.mix.chain_links(self.steps[:1], live))
        self.assertEqual(len(links),1)
        now = replace(live, x=point.x+6.3, y=point.y, z=point.z, seq=live.seq+10,
                      groups={point.object_id:(point.group_id, "0"*point.capacity, "C")})
        stop = links[0].stop
        for uncertain in (replace(now,scanned=False), replace(now,x=point.x+100),
                          replace(now,y=point.y+12), replace(now,foes={88:slot_of(point)})):
            self.assertFalse(self.mix.empty_before_departure(stop,uncertain))
        mover = travel.Travel(Mock(spot=point),Mock())
        with patch.object(travel.Travel,"run") as fly, patch.object(self.mix,"insert") as insert:
            self.mix.fly_links(mover,now,links,None,False)
        fly.assert_not_called()
        insert.assert_not_called()
        self.assertIn(stop.key,self.mix.attempted)
        self.assertFalse(self.mix.completed)

    def test_three_absent_scans_after_refresh_short_circuit_only_stale_cache(self):
        p = self.points[1]
        f = replace(self.frame, x=p.x, y=p.y, z=p.z,
                    groups={p.object_id:(p.group_id,"1"*p.capacity,"C")})
        stop = next(self.mix.chain_links(self.steps,f)).stop
        def wait(ready, **kw):
            self.assertFalse(ready(replace(f,seq=21,group_start=19)))
            self.assertFalse(ready(replace(f,seq=22,group_start=19)))
            refreshed = replace(f,seq=25,group_start=21)
            self.assertFalse(ready(replace(refreshed,groups={p.object_id:(p.group_id,"1"*p.capacity,"L")})))
            self.assertTrue(ready(refreshed))
            return refreshed
        self.assertIsNone(self.mix.verify_stop(Mock(wait=wait),stop,f))
