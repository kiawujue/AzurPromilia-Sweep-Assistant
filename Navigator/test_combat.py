"""No game inputs. Scenarios replay a fake Lua stream and virtual time."""

import itertools
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import win32file
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox

import app
import combat
import model
import rotation as rot
import tracker
from editor import Editor, avatar
from test_demo import opened


def default_plan_book():
    """Pair the simulated default team with its plan, independent of local drafts."""
    load = rot.load_book
    return patch.object(
        rot, "load_book", side_effect=lambda path=None: load(None if path == rot.FILE else path)
    )


# These combat replays were recorded against the original seven-step rotation.
# Pin their timings independently of the preset shipped with fresh installs.
CLASSIC = rot.Plan((
    rot.Step(rot.METSA, "q"), rot.Step(rot.METSA, "heavy", delay=.65),
    rot.Step(rot.METSA, "e", delay=.65), rot.Step(rot.MAPLE, "q"),
    rot.Step(rot.MAPLE, "e", delay=.65), rot.Step(rot.XIAOYU, "q", delay=.65),
    rot.Step(rot.XIAOYU, "e", delay=.65),
), (rot.Step(rot.XIAOYU, "heavy", delay=.35),), rot.End("cooldown", rot.METSA))


def state(order=(rot.XIAOYU, rot.METSA, rot.MAPLE)):
    entries = [
        model.Hero(i, k, 100 + i, 9000, 1, 1, 1, 1, -1, 0, 0, 1, 1) for i, k in enumerate(order, 1)
    ]
    return replace(
        opened(),
        mode="play",
        mount=0,
        team=tuple(entries),
        current=101,
        locked=94401,
        foes={94401: (4500229, 5260, 0)},
        groups_ready=True,
        groups={4500229: (5260, "111", "L")},
    )


class Sim:
    def __init__(self, f):
        self.f = f
        self.driver = Mock(pause=lambda seconds: self.sleep(seconds))
        self.t = 0
        self.down = []
        self.held = set()
        self.released = []
        self.on_press = lambda key: None

    def sleep(self, delta):
        self.t += delta
        self.f.seq += 1

    def monotonic(self):
        return self.t

    def turn(self, dx):
        raise AssertionError("unexpected camera input")

    def press(self, key):
        self.held.add(key)
        self.down.append(key)
        if key == "middle":
            self.f.locked = 94401
        if key in [49, 50, 51]:
            self.f.current = 100 + key - 48
        self.on_press(key)

    def release(self, key):
        if key in self.held:
            self.released.append((key, self.t))
            self.held.remove(key)

    def clear(self):
        for key in tuple(self.held):
            self.release(key)


class BattleExitTests(TestCase):
    def test_delayed_mask_after_death_does_not_start_another_attack(self):
        spot = next(s for s in model.spawn_groups().values() if s.object_id == 4500229)
        f = replace(state(), locked=0, in_battle=True, foes={}, monsters={}, scanned=True,
                    seq=81, group_start=77, groups={4500229: (5260, "100", "L")})
        stale = replace(f, in_battle=False, seq=84)
        empty = replace(stale, seq=87, group_start=85, groups={4500229: (5260, "000", "L")})
        stream = iter([f, stale, empty])
        driver = Mock(spot=spot)
        driver.wait.side_effect = lambda test=lambda _: True, **kw: next(v for v in stream if test(v))
        with patch.object(tracker,"log"), patch.object(tracker,"Battle") as battle:
            battle.return_value.entered = True
            battle.return_value.cleared = False
            self.assertTrue(tracker.fight_site(driver, rot.DEFAULT))
            battle.return_value.run.assert_called_once_with()
        self.assertEqual(driver.wait.call_count, 2)


class CombatTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spot = next(s for s in model.spawn_groups().values() if s.object_id == 4500229)

    def nearby(self, *args):
        site = self.spot.sites[0]
        return replace(
            state(*args),
            x=site.x,
            y=site.y,
            z=site.z - 3,
            scanned=True,
            forward=(0, 0, 1),
            monsters={94401: model.Monster(94401, site.pet, site.x, site.y, site.z)},
        )

    def setUp(self):
        self.enterContext(patch.object(rot, "DEFAULT", CLASSIC))
        self.enterContext(patch("tracker.catch_rules.load", return_value=[]))
        self.sim = Sim(self.nearby())
        self.driver = Mock(spot=self.spot)
        self.b = combat.Battle(self.driver, Mock(), rot.DEFAULT, inputs=self.sim)
        self.b.observe = lambda: self.sim.f
        fake = patch.object(combat, "time", self.sim)
        fake.start()
        self.addCleanup(fake.stop)

    def assert_defense_inputs(self, *buttons):
        # Directional dodges hold the approach keys before Shift. The order
        # within a diagonal doesn't matter, but both keys must precede Shift.
        directions = combat.toward(self.sim.f, self.spot)
        actual = list(self.sim.down)
        for key in buttons:
            if key == combat.vk.VK_LSHIFT:
                self.assertCountEqual(actual[:len(directions)], directions)
                del actual[:len(directions)]
            self.assertEqual(actual.pop(0), key)
        self.assertFalse(actual)
        self.assertFalse(self.sim.held)

    def test_lua_message(self):
        f = model.parse(
            "1\nP\t100\t0\t0\t0\t1920\t1080\tplay\n"
            "FOE\t94401\t4500229\t5260\t0\n"
            "TARGETHP\t94401\t4200\n"
            "FOEHP\t94402\t3100\n"
            "HERO\t1\t101010\t94351\t10807\t1\t1\t1\t0\t10101027\t23\t0\t1\t1\n"
            "HERO\t2\t107002\t94353\t11577\t1\t1\t1\t1\t-1\t0\t0\t1\t1\n"
            "HERO\t3\t199008\t94355\t10308\t1\t1\t1\t1\t-1\t0\t0\t1\t1\n"
            "TEAM\t3\t94351\t94401\t1\nEND\t100"
        )
        self.assertEqual(rot.active(f).role, rot.XIAOYU)
        self.assertEqual(rot.roster(f)[rot.METSA].slot, 2)
        self.assertTrue(f.in_battle)
        self.assertTrue(combat.matches(self.spot, f))
        self.assertEqual(f.target_hp, (94401, 4200))
        self.assertEqual(f.enemy_hp, {94402: 3100})
        progress = combat.RotationProgress()
        for hp in (4200, 4050, 4050, 4100, 4050, 3900):
            progress.observe_damage(replace(f, target_hp=(94401, hp)))
        progress.observe_damage(replace(f, target_hp=(94402, 10)))
        self.assertEqual(progress.damage_events, 2)
        self.assertEqual(progress.lowest_hp, {94401: 3900})
        self.assertFalse(combat.matches(model.singles(self.spot)[1], f))

    def test_all_permutations(self):
        for order in itertools.permutations(rot.ROLES):
            self.b.role = None
            self.b.enemy = 0
            self.sim.f = self.nearby(order)
            self.sim.f.locked = 0
            self.sim.down.clear()
            self.b.acquire()
            self.b.cycle()
            seq = ["middle"]
            old = order[0]
            for role, keys in [
                (rot.METSA, [81, "left", 69]),
                (rot.MAPLE, [81, 69]),
                (rot.XIAOYU, [81, 69]),
            ]:
                if role != old:
                    seq.append(49 + order.index(role))
                seq.extend(keys)
                old = role
            self.assertEqual(self.sim.down, seq)
            self.assertFalse(self.sim.held)

    def test_unready_skills_and_ultimate(self):
        f = self.sim.f
        f.team = tuple(replace(h, q=0, e=0, r=int(h.role == rot.METSA)) for h in f.team)
        self.b.cycle()
        self.assertEqual(self.sim.down, [50, "left", 51, 49])

    def test_cooling_role_is_skipped_before_switch_and_idle_preselection(self):
        f = self.sim.f
        f.team = tuple(
            replace(h, q=0, e=0, synergy_ready=0) if h.role == rot.MAPLE else h for h in f.team
        )
        f.skill_cooldowns = {103: {"q": 1, "e": 1, "r": 0}}
        block = (rot.Step(rot.MAPLE, "q", switch_delay=4), rot.Step(rot.MAPLE, "e"))
        self.b.plan = replace(rot.DEFAULT, steps=(*block, rot.Step(rot.XIAOYU, "e")))
        self.assertEqual(rot.opener(self.b.plan, f), rot.XIAOYU)
        self.b.cycle()
        self.assertEqual(self.sim.down, [ord("E")])
        self.assertLess(self.sim.t, 1)
        for action in ("attack", "heavy", "r"):
            self.assertFalse(rot.cooling_segment(f, (*block, rot.Step(rot.MAPLE, action))))
        for ready in (1, -1):
            team = tuple(replace(h, synergy_ready=ready) for h in f.team)
            self.assertFalse(rot.cooling_segment(replace(f, team=team), block))
        for value in (0, -1):
            f.skill_cooldowns[103]["e"] = value
            self.assertFalse(rot.cooling_segment(f, block))
        f.skill_cooldowns.clear()
        self.assertFalse(rot.cooling_segment(f, block))

    def test_cooldown_frame_and_cooling_loop_only_never_switch(self):
        data = "7\nP\t100\t0\t0\t0\t1920\t1080\tplay\nSKILLCD\t102\t-1\t1\t1\nEND\t100"
        f = self.sim.f
        f.skill_cooldowns = model.parse(data).skill_cooldowns
        f.team = tuple(replace(h, e=0, r=0, synergy_ready=0) for h in f.team)
        self.b.plan = rot.Plan(
            (), (rot.Step(rot.METSA, "e"), rot.Step(rot.METSA, "r")), rot.End("timer", 1)
        )
        self.assertIsNone(rot.opener(self.b.plan, f))
        self.b.cycle()
        self.assertFalse(self.sim.down)
        self.assertGreaterEqual(self.sim.t, 0.1)

    def test_loop_timer_waits_for_full_row_without_starting_next(self):
        self.b.plan = rot.Plan(
            (),
            (
                rot.Step(rot.XIAOYU, "attack", count=3, interval=0.3, delay=0.4),
                rot.Step(rot.XIAOYU, "e"),
            ),
            rot.End("timer", 0.1),
        )
        self.b.cycle()
        self.assertEqual(self.sim.down, ["left"] * 3)
        self.assertAlmostEqual(self.sim.t, 1.075)

    def test_counter_completes_before_timed_handoff_without_replaying_heavy(self):
        self.sim.f.in_battle = True
        self.interrupt_once(0.15)
        self.b.plan = replace(self.b.plan, steps=(), end=rot.End("timer", 0.25))
        self.b.cycle()
        self.assertEqual(self.sim.down, ["left", "right", "left"])
        self.assertAlmostEqual(self.sim.t, 0.15 + 0.6, delta=0.02)
        self.assertFalse(self.sim.held)

    def test_loop_handoff_waits_for_observed_skill_after_release(self):
        self.b.plan = rot.Plan((), (rot.Step(rot.XIAOYU, "e", delay=0.05),), rot.End("timer", 0.1))

        def frame():
            f = self.sim.f
            playing = bool(self.sim.down) and self.sim.t < 0.8
            return replace(
                f,
                team=tuple(
                    replace(h, skill=88 if playing else -1, skill_frame=int(self.sim.t * 60))
                    for h in f.team
                ),
            )

        self.b.observe = frame
        self.b.cycle()
        self.assertEqual(self.sim.down, [ord("E")])
        self.assertAlmostEqual(self.sim.t, 0.8, delta=0.04)

    def test_break_wait_completes_before_loop_handoff(self):
        self.sim.f.in_battle = True
        self.b.acquire()
        self.b.plan = replace(rot.DEFAULT, steps=(), end=rot.End("timer", 0.25), break_time=1.45)
        self.b.observe = lambda: replace(self.sim.f, break_ready=self.sim.t >= 0.12)
        self.b.cycle()
        self.assertEqual(self.sim.down, ["left", ord("F")])
        self.assertAlmostEqual(self.sim.t - self.sim.released[-1][1], 1.45)
        self.assertFalse(self.sim.held)

    def test_wait_for_selected_synergy(self):
        def frame():
            f = self.sim.f
            return replace(
                f,
                team=tuple(
                    replace(h, synergy_ready=int(self.sim.t >= (2.5 if h.role == rot.METSA else 8)))
                    for h in f.team
                ),
            )

        self.b.observe = frame
        self.b.plan = replace(rot.DEFAULT, steps=())
        self.b.cycle()
        self.assertEqual(self.sim.down, ["left"] * 3)
        self.assertAlmostEqual(self.sim.released[0][1], 0.65)
        # Two fresh frames must agree, then the handoff rechecks the same pair.
        self.assertAlmostEqual(self.sim.released[-1][1], 2.65)
        self.assertAlmostEqual(self.sim.t, 3.0 + 0.12, delta=0.025)
        self.assertFalse(self.sim.held)

    def test_synergy_needs_fresh_frames_for_the_same_teammate(self):
        self.b.switch(rot.XIAOYU)
        self.b.looping = True

        def update(seq, ready, entity=102, switching=0):
            f = self.sim.f
            f.seq = seq
            f.team = tuple(
                replace(h, synergy_ready=ready, entity=entity, switching=switching)
                if h.role == rot.METSA
                else h
                for h in f.team
            )
            self.b.poll()

        update(21, -1)
        update(22, 1)
        update(22, 1)
        update(23, 0)
        update(24, 1, switching=1)
        update(25, 1)
        update(26, 1, entity=202)
        with self.assertRaises(combat.LoopDone):
            update(27, 1, entity=202)

    def test_lost_lock_keeps_loop_and_rechecks_actor_after_reacquisition(self):
        a, b = rot.XIAOYU, rot.METSA
        self.b.plan = rot.Plan(
            (rot.Step(b, "attack"),), (rot.Step(a, "attack"),), rot.End("cooldown", b)
        )
        f = self.sim.f
        f.team = tuple(replace(h, synergy_ready=0) for h in f.team)

        def lose(key):
            if key == "left" and f.current == 101:
                raise combat.NoTarget("失锁")

        self.sim.on_press = lose
        with self.assertRaises(combat.NoTarget):
            self.b.cycle()
        self.assertEqual(self.b.progress.step, 1)
        other = combat.Battle(self.driver, Mock(), self.b.plan, inputs=self.sim)
        other.progress = self.b.progress
        other.observe = lambda: f
        f.current = 102
        self.sim.clear()
        self.sim.down.clear()

        def recover(key):
            if key == "left":
                self.assertEqual(f.current, 101)
                f.team = tuple(replace(h, synergy_ready=1) for h in f.team)

        self.sim.on_press = recover
        other.cycle()
        self.assertEqual(self.sim.down, [49, "left"])
        self.assertEqual(other.progress.step, 0)
        self.assertFalse(self.sim.held)

    def test_synergy_lost_before_handoff_keeps_xiaoyu_loop(self):
        self.b.progress.step = len(self.b.plan.steps)

        def frame():
            f = self.sim.f
            return replace(
                f, team=tuple(replace(h, synergy_ready=int(self.sim.t < 0.07)) for h in f.team)
            )

        self.b.observe = frame
        self.b.cycle()
        self.assertEqual(self.b.progress.step, len(self.b.plan.steps))
        self.assertFalse(self.sim.down)

    def test_timer_and_order(self):
        a = rot.XIAOYU
        self.b.plan = rot.Plan(
            (),
            (
                rot.Step(a, "heavy", hold=1, delay=0),
                rot.Step(a, "attack", delay=0.15, count=4),
                rot.Step(a, "q", delay=0),
                rot.Step(a, "e", delay=0),
                rot.Step(a, "r", delay=0),
            ),
            rot.End("timer", 4.1),
        )
        self.b.cycle()
        # The timer expires during the second Q. Finish the full confirmation window.
        self.assertAlmostEqual(self.sim.t, 4.21)
        self.assertEqual(self.sim.down, ["left"] * 5 + [81, 69, 82] + ["left"] * 5 + [81])
        self.assertLess(self.sim.released[-1][1], 4.1)
        self.assertAlmostEqual(self.sim.released[0][1], 1.0)
        self.assertFalse(self.sim.held)
        self.assertFalse(self.b.looping)

    def test_q_entry_retry(self):
        self.sim.f.in_battle = False

        def press(key):
            self.sim.f.in_battle = True
            if len(self.sim.down) == 2:
                self.sim.f.team = tuple(replace(h, q_active=1) for h in self.sim.f.team)

        self.sim.on_press = press
        self.b.cast("q")
        self.assertEqual(self.sim.down, [81, 81])
        self.assertLess(self.sim.t, 0.8)

    def test_q_opening_timeout(self):
        self.sim.f.in_battle = False
        self.b.cast("q")
        self.assertEqual(self.sim.down, [81])
        self.assertLess(self.sim.t, 0.6)

    def test_q_confirmed(self):
        self.sim.f.in_battle = False

        def press(key):
            self.sim.f.in_battle = True
            self.sim.f.team = tuple(replace(h, q=0) for h in self.sim.f.team)

        self.sim.on_press = press
        self.b.cast("q")
        self.assertEqual(self.sim.down, [81])
        self.assertLess(self.sim.t, 0.1)

    def test_skill_confirmation_is_inside_the_configured_recovery(self):
        self.sim.f.in_battle = True
        self.b.action(rot.Step(rot.XIAOYU, "q", delay=0.5))
        self.assertEqual(self.sim.down, [ord("Q")])
        self.assertAlmostEqual(self.sim.t - self.sim.released[0][1], 0.5)

    def test_e_waits_for_ongoing_counter_before_one_retry(self):
        self.sim.f.in_battle = True
        self.b.enemy = self.sim.f.locked
        self.sim.f.skill_cooldowns = {101: {"e": 0}}
        presses = []

        def observe():
            skill = 10101025 if self.sim.t < 0.71 else -1
            self.sim.f.team = tuple(replace(h, skill=skill) for h in self.sim.f.team)
            return self.sim.f

        self.sim.on_press = lambda key: presses.append(self.sim.t)
        self.b.observe = observe
        self.b.action(rot.Step(rot.XIAOYU, "e", delay=0.5))
        self.assertEqual(self.sim.down, [ord("E"), ord("E")])
        self.assertGreaterEqual(presses[1], 0.71)
        self.assertAlmostEqual(self.sim.t - self.sim.released[-1][1], 0.5)

    def test_e_delayed_cooldown_during_animation_cancels_retry(self):
        self.sim.f.in_battle = True
        self.b.enemy = self.sim.f.locked
        self.sim.f.team = tuple(replace(h, skill=10101021) for h in self.sim.f.team)

        def observe():
            self.sim.f.skill_cooldowns = {101: {"e": int(self.sim.t >= 0.65)}}
            return self.sim.f

        self.b.observe = observe
        self.b.action(rot.Step(rot.XIAOYU, "e", delay=0.8))
        self.assertEqual(self.sim.down, [ord("E")])
        self.assertAlmostEqual(self.sim.t - self.sim.released[0][1], 0.8)

    def test_entry_camera_can_restore_same_target_after_one_second(self):
        self.sim.f.in_battle = True
        self.b.enemy = self.sim.f.locked
        self.b.entered = self.b.unlocked = True
        self.sim.f.locked = 0
        self.sim.f.team = tuple(replace(h, skill=10101021) for h in self.sim.f.team)
        self.b.aim.aligned = Mock(return_value=False)

        def observe():
            if self.sim.t >= 1.35:
                self.sim.f.locked = self.b.enemy
            return self.sim.f

        self.b.observe = observe
        self.b.track_enemy(self.sim.f, 0)
        result = self.b.face_target(self.sim.f)
        self.assertEqual(result.locked, 94401)
        self.assertFalse(self.sim.down)
        self.assertFalse(self.b.aiming)

    def test_only_the_first_idle_switch_miss_can_retry_early(self):
        self.b.enemy = self.sim.f.locked
        presses = []

        def missed(key):
            presses.append(self.sim.t)
            if len(presses) < 3:
                self.sim.f.current = 101

        self.sim.on_press = missed
        self.b.switch(rot.MAPLE)
        self.assertEqual(len(presses), 3)
        self.assertGreaterEqual(presses[1], 0.4)
        self.assertLess(presses[1], 0.5)
        self.assertGreaterEqual(presses[2]-presses[1], combat.SWITCH_RETRY)

    def test_active_q_blocks_early_switch_retry_even_without_a_skill_number(self):
        self.b.enemy = self.sim.f.locked
        self.sim.f.team = tuple(replace(h, q_active=1, skill=-1) for h in self.sim.f.team)
        presses = []

        def delayed(key):
            presses.append(self.sim.t)
            if len(presses) == 1:
                self.sim.f.current = 101

        self.sim.on_press = delayed
        self.b.switch(rot.MAPLE)
        self.assertEqual(len(presses), 2)
        self.assertGreaterEqual(presses[1]-presses[0], combat.SWITCH_RETRY)

    def test_multi_attack_interval(self):
        self.b.action(rot.Step(rot.XIAOYU, "attack", count=4, interval=0.5, delay=1.25))
        self.assertEqual([round(t - 0.075, 3) for _, t in self.sim.released], [0, 0.5, 1, 1.5])
        self.assertAlmostEqual(self.sim.t, 1.575 + 1.25)
        self.b.switch(rot.METSA, 0.8)
        self.assertAlmostEqual(self.sim.t, 1.575 + 1.25 + 0.075 + 0.8)
        self.b.switch(rot.METSA, 0.8)
        self.assertAlmostEqual(self.sim.t, 1.575 + 1.25 + 0.075 + 0.8)

    def test_entry_delay_uses_pre_switch_snapshot(self):
        self.sim.f.current = 103
        self.sim.f.entry_ready = {101: True, 103: False}
        self.b.observe = lambda: replace(self.sim.f, entry_ready=self.sim.f.entry_ready.copy())
        self.sim.on_press = lambda key: self.sim.f.entry_ready.update({101: False})
        self.b.switch(rot.XIAOYU, 1.25, True)
        self.assertAlmostEqual(self.sim.t, 1.325)

    def test_entry_cooldown_or_unknown_skips_delay(self):
        self.sim.f.entry_ready = {101: True, 103: False}
        self.b.switch(rot.MAPLE, 1.25, True)
        self.b.switch(rot.METSA, 1.25, True)
        self.assertEqual(self.sim.down, [51, 50])
        self.assertLess(self.sim.t, 0.25)

    def test_loop_entry_condition_saved(self):
        q = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            e = Editor(None, state(), Path(folder) / "r.json")
            e.populate(replace(rot.DEFAULT, steps=rot.DEFAULT.steps[:3]))
            self.assertFalse(e.loop_entry.isHidden())
            e.loop_entry.setChecked(True)
            e.loop_delay.setValue(1.35)
            e.commit()
            plan = rot.load(e.path)
            self.assertTrue(plan.loop[0].entry_only)
            self.assertEqual(plan.loop[0].switch_delay, 1.35)
            e.close()
            q.processEvents()

    def test_drag_and_parameters(self):
        q = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            e = Editor(None, state(), Path(folder) / "r.json")
            e.setAttribute(Qt.WA_DontShowOnScreen)
            e.show()
            q.processEvents()
            try:
                table = e.main
                table.delays[1].setValue(0.55)
                table.entry_checks[1].setChecked(True)
                grip = table.cellWidget(1, 0)
                start = QPoint(22, 18)
                QTest.mousePress(grip, Qt.LeftButton, Qt.NoModifier, start)
                QTest.qWait(320)
                self.assertEqual(table.drag_idx, 0)
                QTest.mouseMove(grip, QPoint(22, 79))
                QTest.mouseRelease(grip, Qt.LeftButton, Qt.NoModifier, QPoint(22, 79))
                self.assertEqual(table.steps()[0].action, "heavy")
                self.assertEqual(table.steps()[0].switch_delay, 0.55)
                table.fields[1][1].setCurrentIndex(4)
                self.assertFalse(table.fields[1][5].isHidden())
                self.assertTrue(table.fields[1][2].isHidden())
                table.fields[1][5].setValue(0.5)
                e.commit()
                plan = rot.load(e.path)
                self.assertEqual(plan.steps[0].interval, 0.5)
                self.assertEqual(plan.steps[0].switch_delay, 0.55)
                self.assertTrue(plan.steps[0].entry_only)
            finally:
                e.close()
                q.processEvents()

    def test_attack_count_and_delay(self):
        self.b.action(rot.Step(rot.XIAOYU, "heavy", hold=0.6, count=3, delay=1.25))
        self.assertEqual(self.sim.down, ["left"] * 3)
        self.assertAlmostEqual(self.sim.t, 3 * 0.6 + 0.24 + 1.25)

    def test_loop_validation(self):
        for bad in [
            replace(rot.DEFAULT, loop=()),
            replace(rot.DEFAULT, end=rot.End("cooldown", rot.XIAOYU)),
            replace(rot.DEFAULT, end=rot.End("timer", float("nan"))),
            replace(rot.DEFAULT, loop=rot.DEFAULT.steps),
            replace(rot.DEFAULT, steps=(rot.Step(rot.METSA, "q", count=2),)),
        ]:
            with self.assertRaises(ValueError):
                rot.validate(bad)

    def test_disengage_and_new_lock(self):
        self.sim.f.in_battle = False
        self.b.acquire()
        self.b.poll()
        self.sim.f.in_battle = True
        self.b.poll()
        self.assertEqual(self.b.driver.deadline, float("inf"))
        self.sim.f.locked = 0
        self.b.poll()
        self.sim.f.in_battle = None
        self.b.poll()
        self.sim.f.foes[94402] = (4500229, 5260, 1)
        self.sim.f.locked = 94402
        self.sim.f.in_battle = True
        self.b.poll()
        self.sim.f.in_battle = False
        with self.assertRaisesRegex(combat.NoTarget, "脱战"):
            self.b.poll()
        self.assertFalse(self.sim.down)

    def camera_scene(self):
        p = self.spot.sites[0]
        self.sim.f = replace(
            self.sim.f,
            x=p.x - 3,
            y=p.y,
            z=p.z,
            forward=(0, 0, 1),
            locked=0,
            scanned=True,
            monsters={
                94401: model.Monster(94401, p.pet, p.x, p.y, p.z),
                94402: model.Monster(94402, 500043, p.x - 3, p.y, p.z + 2),
            },
        )
        events = []

        def turn(dx):
            events.append(dx)
            self.sim.f.forward = (1, 0, 0)

        self.sim.turn = turn
        self.sim.on_press = events.append
        return events

    def test_camera_aims_before_middle(self):
        events = self.camera_scene()
        self.b.acquire()
        self.assertGreater(events[0], 0)
        self.assertEqual(events[1:], ["middle"])
        self.assertLess(self.sim.t, 0.4)

    def test_camera_autolock_cancels_middle(self):
        events = self.camera_scene()

        def turn(dx):
            events.append(dx)
            self.sim.f.locked = 94401

        self.sim.turn = turn
        self.b.acquire()
        self.assertEqual(len(events), 1)
        self.assertFalse(self.sim.down)

    def test_camera_relock_during_heavy(self):
        events = self.camera_scene()
        self.sim.f.in_battle = True
        self.sim.f.locked = 94401
        self.b.acquire()
        self.sim.f.locked = 0
        self.b.action(rot.Step(rot.XIAOYU, "heavy", hold=1.25, delay=0))
        self.assertEqual(events[0], "left")
        self.assertGreater(events[1], 0)
        self.assertEqual(events[2:], ["middle"])
        self.assertGreaterEqual(self.sim.t, 1.25)
        self.assertLess(self.sim.t, 1.45)
        self.assertFalse(self.sim.held)

    def test_camera_stalled_does_not_lock(self):
        self.camera_scene()
        self.sim.turn = Mock()
        with self.assertRaises(combat.NoTarget):
            self.b.acquire()
        self.assertLess(self.sim.t, 1.8)
        self.assertFalse(self.sim.down)

    def test_middle_lock_neighbor_rejected(self):
        self.sim.f.locked = 0

        def neighbor(key):
            if key == "middle":
                self.sim.f.foes[94401] = (4500999, 5001, 0)

        self.sim.on_press = neighbor
        self.sim.f.in_battle = True
        self.b.run()
        self.assertGreater(self.sim.down.count("middle"), 1)
        # The opener is allowed before the first lock, never after misidentification.
        self.assertEqual(set(self.sim.down[self.sim.down.index("middle"):]), {"middle"})
        self.assertFalse(self.sim.held)

    def test_wrong_lock_without_a_live_candidate_only_unlocks(self):
        f = self.sim.f
        f.locked = 999
        f.monsters.clear()
        f.foes[999] = (4500999, 5001, 0)

        def unlock(key):
            if key == "middle" and len(self.sim.down) == 1:
                f.locked = 0

        self.sim.on_press = unlock
        with self.assertRaises(combat.NoTarget):
            self.b.acquire()
        self.assertEqual(self.b.enemy, 0)
        self.assertEqual(self.sim.down, ["middle"])
        self.assertFalse(self.sim.held)

    def test_clear_while_other_group_in_battle(self):
        self.sim.f.in_battle = True
        self.b.acquire()
        self.sim.f.groups[4500229] = (5260, "000", "L")
        with self.assertRaisesRegex(combat.NoTarget, "清空"):
            self.b.poll()

    def test_invalid_target_data_and_invalid_party(self):
        f = state()
        for bad in (
            replace(f, world=101),
            replace(f, mode="map"),
            replace(f, mount=1),
            replace(f, team=f.team[:2]),
            replace(f, team=tuple(replace(h, hp=0) for h in f.team)),
            replace(f, team=tuple(replace(h, role=104001) for h in f.team)),
        ):
            self.sim.f = bad
            with self.assertRaises(RuntimeError):
                self.b.run()
            self.assertFalse(self.sim.down)

    def test_stop_during_heavy(self):
        self.b.plan = replace(rot.DEFAULT, steps=(rot.Step(rot.XIAOYU, "heavy"),))

        def guard():
            if self.sim.t >= 0.15:
                raise RuntimeError("Esc")

        self.driver.guard.side_effect = guard
        with self.assertRaisesRegex(RuntimeError, "Esc"):
            self.b.run()
        self.assertFalse(self.sim.held)
        self.assertEqual(self.sim.down, [ord("W"), "left"])

    def test_in_place_missing_lock(self):
        self.sim.f.locked = 0
        self.sim.on_press = lambda _: setattr(self.sim.f, "locked", 0)
        b = combat.Battle(Mock(spot=None, test_world=100), Mock(), rot.DEFAULT, inputs=self.sim)
        b.observe = lambda: self.sim.f
        b.run()
        self.assertEqual(self.sim.down, ["middle"])
        self.assertFalse(self.sim.held)

    def test_in_place_escape(self):
        d = object.__new__(tracker.Driver)
        d.spot = None
        d.test_world = 100
        d.deadline = 180
        self.sim.f.foes = {94401: (986, 11, 0)}
        b = combat.Battle(d, Mock(), rot.DEFAULT, inputs=self.sim)
        b.observe = lambda: self.sim.f

        def guard(focus=True):
            tracker.Driver.guard(d, False)

        d.guard = guard
        with (
            patch.object(
                tracker.api,
                "GetAsyncKeyState",
                side_effect=lambda key: (
                    0x8000 if key == combat.vk.VK_ESCAPE and self.sim.t > 0.03 else 0
                ),
            ),
            patch.object(tracker, "CANCEL", Mock(exists=lambda: False)),
            patch.object(tracker, "time", self.sim),
            self.assertRaisesRegex(RuntimeError, "Esc"),
        ):
            b.run()
        self.assertEqual(self.sim.down, [50])
        self.assertFalse(self.sim.held)

    def test_draft_button(self):
        q = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            draft = Path(folder) / "draft.json"
            saved = Path(folder) / "saved.json"
            e = Editor(None, state(), saved)
            e.main.fields[2][2].setValue(1.45)
            self.assertFalse(e.counter_time.isEnabled())
            e.defend.setChecked(True)
            self.assertTrue(e.counter_time.isEnabled())
            e.counter_time.setValue(1.15)
            self.assertTrue(e.auto_break.isChecked())
            self.assertEqual(e.break_time.value(), 0.5)
            e.break_time.setValue(1.25)
            e.auto_break.setChecked(False)
            self.assertFalse(e.break_time.isEnabled())
            with (
                patch("editor.TEST_PLAN", draft),
                patch("editor.launch.start", return_value=Mock()) as start,
                patch("editor.win32process.GetExitCodeProcess", return_value=0),
                patch("editor.launch.finished", return_value=True),
                patch("editor.launch.LOG", Path(folder) / "log"),
                patch("editor.win32api.GetAsyncKeyState", return_value=0),
            ):
                e.test_button.click()
                start.assert_called_once_with(None)
                self.assertTrue(rot.load(draft).defend)
                self.assertFalse(rot.load(draft).auto_break)
                self.assertEqual(rot.load(draft).break_time, 1.25)
                self.assertEqual(rot.load(draft).counter_time, 1.15)
                self.assertEqual(rot.load(draft).steps[1].hold, 1.45)
                self.assertFalse(saved.exists())
                e.check_test()
                self.assertFalse(draft.exists())
                self.assertTrue(e.content.isEnabled())
            e.close()
            q.processEvents()

    def test_defense_button_is_independent_of_draft_and_stops(self):
        q = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            root = Path(folder)
            e = Editor(None, state(), root / "saved.json")
            e.counter_time.setValue(1.35)
            e.break_time.setValue(0.85)
            e.auto_break.setChecked(False)
            e.defend.setChecked(False)
            e.loop.populate([])
            handle = Mock()
            with (
                patch("editor.TEST_PLAN", root / "draft.json"),
                patch("editor.launch.start", return_value=handle) as start,
                patch("editor.win32process.GetExitCodeProcess", return_value=0),
                patch("editor.launch.CANCEL", root / "stop"),
                patch("editor.launch.finished", return_value=True),
                patch("editor.launch.LOG", root / "log"),
                patch("editor.win32api.GetAsyncKeyState", return_value=0),
            ):
                e.defense_button.click()
                start.assert_called_once_with(
                    None, defense_test=True, counter_time=1.35, auto_break=False, break_time=0.85
                )
                self.assertFalse(e.auto_break.isEnabled())
                self.assertFalse(e.test_button.isEnabled())
                self.assertFalse(e.defend.isEnabled())
                self.assertFalse(e.content.isEnabled())
                self.assertFalse(list(root.glob("*.json")))
                e.defense_button.click()
                self.assertTrue((root / "stop").exists())
                (root / "log").write_text("防御测试  ·  格挡 1/1 · 闪避 0/1", encoding="utf8")
                e.check_test()
                handle.Close.assert_called_once()
                self.assertIn("格挡 1/1", e.info.text())
                self.assertTrue(e.test_button.isEnabled())
                self.assertFalse(e.counter_time.isEnabled())
                self.assertEqual(e.defense_button.text(), "测试格挡与闪避")
            e.close()
            q.processEvents()

    def test_defense_only_inputs_and_confirmation(self):
        from skill_book import decode
        from test_skill_guard import row

        self.driver.spot = None
        self.driver.test_world = 100
        log = Mock()
        b = combat.Battle(self.driver, log, rot.DEFAULT, inputs=self.sim)
        self.sim.f.locked = 0
        self.sim.f.in_battle = True
        b.observe = lambda: self.sim.f
        sample = decode(row().replace(",101010,0|", ",101010,0,10101027,10101014|"))

        def observe(now, frame):
            skill = 10101027 if 0.01 < now < 0.3 else -1
            return replace(sample, ms=int(now * 1000), hero=frame.current, own_skill=skill)

        def guard():
            if self.sim.t >= 1:
                raise RuntimeError("Esc")

        self.driver.guard.side_effect = guard
        with patch("skill_guard.Watch") as watcher:
            watch = watcher.return_value
            watch.observe.side_effect = observe
            watch.sample.side_effect = lambda now: (
                "parry"
                if not self.sim.down
                else "dodge"
                if now >= 0.35 and self.sim.down == ["right", "left"]
                else None
            )
            with self.assertRaisesRegex(RuntimeError, "Esc.*格挡 1/1.*闪避 0/1.*反击 2.*破防 0"):
                b.run_defense_test()
            watcher.assert_called_once_with(log, feedback=True)
            watch.close.assert_called_once()
        self.assertEqual(self.sim.down, ["right", "left", ord("W"), combat.vk.VK_LSHIFT, "left"])
        self.assertFalse(self.sim.held)

    def test_one_dodge_cast_cannot_confirm_two_rapid_inputs(self):
        from skill_book import decode
        from test_skill_guard import row

        # Yellow-feathered Albi, last two Shift inputs of the 260–269 frame burst.
        base = replace(decode(row()), ms=15316249, own_skill=10101025, own_frame=0)
        report = combat.DefenseReport(Mock())
        for ms in (15316249, 15316438):
            self.sim.t = (ms - base.ms) / 1000
            report.observe(self.sim.t, replace(base, ms=ms), base.hero)
            report.pressed(combat.vk.VK_LSHIFT)
        report.observe(0.289, replace(base, ms=15316538, own_skill=10101048), base.hero)
        self.assertIn("闪避 1/2", report.final_summary())
        self.assertFalse(report.pending)

    def test_defense_test_prefers_break_to_counter_with_no_lock(self):
        from skill_book import decode
        from test_skill_guard import row

        self.sim.f.in_battle = True
        self.sim.f.locked = 0
        self.sim.on_press = lambda key: setattr(self.sim.f, "break_ready", True)
        self.b.plan = replace(rot.DEFAULT, counter_time=20)

        def guard():
            if self.sim.t >= 1:
                raise RuntimeError("Esc")

        self.driver.guard.side_effect = guard
        with patch("skill_guard.Watch") as watcher:
            watch = watcher.return_value
            watch.observe.return_value = replace(decode(row()), hero=self.sim.f.current)
            watch.sample.side_effect = lambda now: "dodge" if not self.sim.down else None
            with self.assertRaisesRegex(RuntimeError, "Esc.*反击 0.*破防 1"):
                self.b.run_defense_test()
        self.assert_defense_inputs(combat.vk.VK_LSHIFT, ord("F"))
        self.assertFalse(self.sim.held)

    def test_defense_stop_while_holding_key(self):
        from skill_book import decode
        from test_skill_guard import row

        self.b.observe = lambda: self.sim.f
        self.driver.guard.side_effect = [None, RuntimeError("Esc")]
        with patch("skill_guard.Watch") as watcher:
            watch = watcher.return_value
            watch.observe.return_value = replace(decode(row()), hero=self.sim.f.current)
            watch.sample.return_value = "dodge"
            with self.assertRaisesRegex(RuntimeError, "Esc"):
                self.b.run_defense_test()
            watch.close.assert_called_once()
        self.assert_defense_inputs(combat.vk.VK_LSHIFT)
        self.assertFalse(self.sim.held)

    def test_defense_mode_skips_rotation_and_works_with_current_character(self):
        driver = object.__new__(tracker.Driver)
        driver.spot = None
        driver.begin_pause = Mock(return_value="pageMainMenu")
        driver.guard = Mock()
        driver.focus_game = Mock()
        frame = replace(self.sim.f, team=(replace(self.sim.f.team[0], role=123456),))
        with (
            patch.object(tracker, "read", return_value=frame),
            patch.object(tracker, "log"),
            patch.object(tracker.rotation, "load", side_effect=AssertionError("draft read")),
            patch.object(combat.Battle, "run_defense_test") as test,
            patch.object(combat.Battle, "run") as attack,
        ):
            driver.run_test(defense_only=True)
            test.assert_called_once()
            attack.assert_not_called()
            frame.mount = 6
            with self.assertRaisesRegex(RuntimeError, "下坐骑"):
                driver.run_test(defense_only=True)
            test.assert_called_once()

    def test_exclusive_windows_lock_during_heavy(self):
        # The first read after a new frame is published fails with ERROR_SHARING_VIOLATION.
        with TemporaryDirectory() as folder:
            path = Path(folder) / "nav.txt"
            path.write_text("1\nP\t100\t0\t0\t0\t1920\t1080\tplay\nEND\t100", encoding="utf8")
            battle = combat.Battle(self.driver, Mock(), rot.DEFAULT, inputs=self.sim)
            handles = []

            def press(key):
                if key == "left":
                    path.write_text(
                        "2\nP\t100\t0\t0\t0\t1920\t1080\tplay\nEND\t100", encoding="utf8"
                    )
                    battle.version = None
                    handles.append(
                        win32file.CreateFile(
                            str(path),
                            win32file.GENERIC_WRITE,
                            0,
                            None,
                            win32file.OPEN_EXISTING,
                            0,
                            None,
                        )
                    )

            self.sim.on_press = press
            calls = 0

            def guard():
                nonlocal calls
                if handles:
                    calls += 1
                    if calls == 2:
                        handles.pop().Close()

            self.driver.guard.side_effect = guard
            try:
                with (
                    patch.object(model, "STATE", path),
                    patch.object(model, "parse", return_value=self.sim.f),
                ):
                    battle.action(rot.Step(rot.XIAOYU, "heavy", hold=1.25, delay=0))
                    battle.action(rot.Step(rot.XIAOYU, "q", delay=0))
                self.assertEqual(self.sim.down, ["left", 81])
                self.assertEqual(self.sim.released[0], ("left", 1.25))
                self.assertFalse(self.sim.held)
                self.assertTrue(any("重读" in c.args[0] for c in battle.log.call_args_list))
            finally:
                for handle in handles:
                    handle.Close()

    def test_lock_outlasting_quick_retry_waits_for_new_frame(self):
        battle = combat.Battle(self.driver, Mock(), rot.DEFAULT, inputs=self.sim)
        stream = Mock()
        stream.stat.return_value.st_mtime = 0
        stream.stat.return_value.st_mtime_ns = 11
        self.sim.time = self.sim.monotonic
        battle.version = 10
        battle.frame = replace(self.sim.f, current=103)
        self.sim.press("left")

        def read(*args):
            if self.sim.t < 0.4:
                if self.sim.t > 0.1:
                    self.assertFalse(self.sim.held)
                raise PermissionError(13, "Permission denied")
            return "recovered"

        def guard():
            if self.sim.t > 0.1:
                stream.stat.return_value.st_mtime = self.sim.t
                stream.stat.return_value.st_mtime_ns = 10 if self.sim.t < 0.5 else 12

        stream.read_text.side_effect = read
        self.driver.guard.side_effect = guard
        with (
            patch.object(model, "STATE", stream),
            patch.object(model, "time", self.sim),
            patch.object(model, "parse", return_value=self.sim.f),
        ):
            self.assertIs(battle.observe(), self.sim.f)
        self.assertFalse(self.sim.held)
        self.assertEqual(self.sim.down, ["left"])
        self.assertEqual(battle.version, 12)
        self.assertGreaterEqual(self.sim.t, 0.5)

    def test_permanent_io_error_releases_input(self):
        battle = combat.Battle(self.driver, Mock(), rot.DEFAULT, inputs=self.sim)
        stream = Mock()
        self.sim.time = self.sim.monotonic
        stream.stat.return_value.st_mtime = 0
        stream.read_text.return_value = "snapshot"

        def press(key):
            stream.read_text.side_effect = PermissionError(13, "Permission denied")
            battle.version = None

        self.sim.on_press = press
        with (
            patch.object(model, "STATE", stream),
            patch.object(model, "time", self.sim),
            patch.object(model, "parse", return_value=self.sim.f),
            self.assertRaisesRegex(RuntimeError, "30 秒未恢复"),
        ):
            battle.action(rot.Step(rot.XIAOYU, "heavy"))
        self.assertGreaterEqual(self.sim.t, model.RECOVERY_SECONDS)
        self.assertEqual(self.sim.down, ["left"])
        self.assertFalse(self.sim.held)

    def test_xiaoyu_lua_gap_at_frame_31(self):
        battle = combat.Battle(self.driver, Mock(), rot.DEFAULT, inputs=self.sim)
        self.sim.f.current = 103
        self.sim.f.in_battle = True

        def read(*args, **kwargs):
            t = self.sim.t
            if 0.55 <= t < 1.5:
                self.assertFalse(self.sim.held)
                raise model.StaleSnapshot()
            seq = int(min(t, 0.51) * 10) if t < 1.5 else int(t * 10)
            frame = replace(
                self.sim.f,
                seq=seq,
                team=tuple(
                    replace(
                        h,
                        q=0,
                        skill=10101021 if t < 2 else -1,
                        skill_frame=31 if t < 1.5 else seq * 6,
                    )
                    for h in self.sim.f.team
                ),
            )
            return seq, frame, 0

        with patch.object(model, "read_snapshot", side_effect=read):
            battle.acquire()
            battle.switch(rot.XIAOYU, 0.5)
            battle.action(rot.Step(rot.XIAOYU, "q"))
            battle.action(rot.Step(rot.XIAOYU, "e", delay=0.8))
            battle.action(rot.Step(rot.XIAOYU, "attack", count=2, interval=0.25))
        self.assertAlmostEqual(self.sim.released[1][1] - 0.075, 1.5, delta=0.03)
        self.assertEqual(self.sim.down, [49, 69, "left", "left"])
        self.assertFalse(self.sim.held)

    def test_stale_during_heavy_releases_then_restarts(self):
        battle = combat.Battle(self.driver, Mock(), rot.DEFAULT, inputs=self.sim)

        def read(*args, **kwargs):
            if 0.2 <= self.sim.t < 1.4:
                if self.sim.t > 0.23:
                    self.assertFalse(self.sim.held)
                raise model.StaleSnapshot()
            return 1, self.sim.f, 0

        with patch.object(model, "read_snapshot", side_effect=read):
            battle.action(rot.Step(rot.XIAOYU, "heavy", hold=1.25, delay=0))
        self.assertEqual(self.sim.down, ["left", "left"])
        self.assertGreaterEqual(self.sim.released[-1][1], 2.65)
        self.assertFalse(self.sim.held)

    def test_stale_recovery_checks_exit_before_input(self):
        battle = combat.Battle(self.driver, Mock(), rot.DEFAULT, inputs=self.sim)
        battle.enemy = 94401
        battle.entered = True
        with (
            patch.object(
                model,
                "read_snapshot",
                side_effect=[model.StaleSnapshot(), (2, replace(self.sim.f, in_battle=False), 0)],
            ),
            self.assertRaises(combat.NoTarget),
        ):
            battle.action(rot.Step(rot.XIAOYU, "e"))
        self.assertFalse(self.sim.down)

    def test_permanent_stale_stops(self):
        battle = combat.Battle(self.driver, Mock(), rot.DEFAULT, inputs=self.sim)
        with (
            patch.object(model, "read_snapshot", side_effect=model.StaleSnapshot()),
            self.assertRaisesRegex(RuntimeError, f"{model.RECOVERY_SECONDS} 秒"),
        ):
            battle.action(rot.Step(rot.XIAOYU, "e"))
        self.assertFalse(self.sim.down)
        self.assertGreaterEqual(self.sim.t, model.RECOVERY_SECONDS)

    def test_missing_lock(self):
        self.sim.f.locked = 0
        self.sim.f.in_battle = True
        self.sim.on_press = lambda _: setattr(self.sim.f, "locked", 0)
        with patch.object(combat, "Travel") as travel:
            with self.assertRaisesRegex(combat.OpeningFailed, "30 秒未确认目标掉血"):
                self.b.run()
            travel.return_value.jump_obstacle.assert_not_called()
        self.assertAlmostEqual(self.sim.t, 30, delta=0.05)
        self.assertLess(self.sim.down.index(ord("Q")), self.sim.down.index("middle"))
        self.assertGreater(self.sim.down.count("left"), 1)
        self.assertFalse(self.sim.held)

    def switch_scenario(
        self,
        alive=True,
        auto=False,
        wrong=False,
        delay=1,
        entry_until=0,
        return_at=0.2,
        frozen=False,
    ):
        f = self.sim.f
        f.current = 103
        f.in_battle = True
        self.b.acquire()

        def press(key):
            if key == 49:
                f.locked = 98888 if wrong else 0

        def observe():
            f.team = tuple(
                replace(
                    hero,
                    skill_frame=30 if frozen else int(self.sim.t * 60),
                    skill=10101021 if self.sim.t < entry_until and hero.role == rot.XIAOYU else -1,
                )
                for hero in f.team
            )
            if auto and self.sim.t > return_at:
                f.locked = 94401
            return replace(
                f, seq=int(self.sim.t * 10), scanned=True, monsters=f.monsters if alive else {}
            )

        self.sim.on_press = press
        self.b.observe = observe
        self.b.switch(rot.XIAOYU, delay)
        self.b.action(rot.Step(rot.XIAOYU, "q"))

    def test_xiaoyu_full_pause_without_lock(self):
        self.switch_scenario(delay=1.5)
        self.assertEqual(self.sim.down, [49, "middle", 81])
        self.assertGreaterEqual(self.sim.released[2][1] - 0.075, 1.575)

    def test_xiaoyu_delayed_camera(self):
        self.switch_scenario(delay=1.5, auto=True, return_at=1.3)
        self.assertEqual(self.sim.down, [49, "middle", 81])
        self.assertGreaterEqual(self.sim.released[2][1] - 0.075, 1.575)

    def test_xiaoyu_long_entry(self):
        self.switch_scenario(delay=1.5, entry_until=2.25)
        self.assertEqual(self.sim.down, [49, "middle", 81])
        self.assertAlmostEqual(self.sim.released[2][1] - 0.075, 1.575, delta=0.02)

    def test_xiaoyu_recorded_entry_with_half_second_delay(self):
        self.switch_scenario(delay=0.5, entry_until=4.94)
        self.assertEqual(self.sim.down, [49, "middle", 81])
        self.assertAlmostEqual(self.sim.released[2][1] - 0.075, 0.575, delta=0.02)

    def test_xiaoyu_entry_frozen_frame(self):
        self.switch_scenario(delay=0.5, entry_until=9, frozen=True)
        self.assertEqual(self.sim.down, [49, "middle", 81])
        self.assertAlmostEqual(self.sim.released[2][1] - 0.075, 0.575, delta=0.02)

    def test_xiaoyu_persistent_skill_id_continues_rotation(self):
        self.switch_scenario(delay=0.5, entry_until=99)
        self.b.action(rot.Step(rot.XIAOYU, "e"))
        self.b.action(rot.Step(rot.XIAOYU, "attack", count=2, interval=0.25))
        self.b.action(rot.Step(rot.XIAOYU, "heavy", hold=1.25))
        self.assertEqual(self.sim.down, [49, "middle", 81, 69, "left", "left", "left"])
        self.assertAlmostEqual(self.sim.released[2][1] - 0.075, 0.575, delta=0.02)
        self.assertFalse(self.sim.held)

    def test_break_prompt_during_switch_waits_for_confirmation_and_rechecks(self):
        self.sim.f = self.nearby((rot.METSA, rot.MAPLE, rot.XIAOYU))
        self.sim.f.in_battle = True
        self.b.acquire()

        def press(key):
            if key == ord("2"):
                self.sim.f.break_ready = True
            if key == ord("F"):
                self.assertFalse(self.b.confirming_role)
                self.assertEqual(self.b.role_entity, 102)
                self.assertNotIn(ord("2"), self.sim.held)

        self.sim.on_press = press
        self.b.switch(rot.MAPLE, 0.12)
        self.assertEqual(self.sim.down, [ord("2")])
        self.sim.f.break_ready = False
        self.b.poll(False)
        self.assertEqual(self.sim.down, [ord("2")])
        self.sim.f.break_ready = True
        self.b.poll(False)
        self.assertEqual(self.sim.down, [ord("2"), ord("F")])
        self.assertFalse(self.sim.held)

    def test_stuck_switch_with_fresh_frames_releases_keys_and_retries_segment(self):
        self.sim.f.in_battle = True
        self.b.progress.opened = True

        def press(key):
            if key == ord("2"):
                self.sim.f.current = 101
                self.sim.f.break_ready = True
                self.sim.f.team = tuple(
                    replace(h, switching=int(h.slot == 2)) for h in self.sim.f.team
                )

        self.sim.on_press = press
        with self.assertRaisesRegex(combat.RetrySegment, "切人超时.*目标 2 号.*已按键 1 次"):
            self.b.run()
        self.assertLess(self.sim.t, combat.SWITCH_TIMEOUT + 1)
        self.assertEqual(self.sim.down, [ord("2")])
        self.assertFalse(self.b.confirming_role)
        self.assertFalse(self.sim.held)

    def test_continuous_missed_switches_are_bounded(self):
        self.sim.on_press = lambda key: setattr(self.sim.f, "current", 101)
        with self.assertRaisesRegex(combat.RetrySegment, "切人超时"):
            self.b.switch(rot.MAPLE)
        self.assertGreater(self.sim.down.count(51), 1)
        self.assertLess(self.sim.t, combat.SWITCH_TIMEOUT + 0.2)
        self.assertFalse(self.sim.held)

    def test_long_configured_switch_delay_is_not_a_stall(self):
        self.b.switch(rot.MAPLE, 15)
        self.assertGreaterEqual(self.sim.t, 15)
        self.assertEqual(self.sim.down, [51])

    def test_lua_recovery_time_does_not_consume_switch_timeout(self):
        battle = combat.Battle(self.driver, Mock(), rot.DEFAULT, inputs=self.sim)

        def read(*args, **kwargs):
            if self.sim.down and self.sim.t < combat.SWITCH_TIMEOUT + 2:
                raise model.StaleSnapshot()
            return self.sim.f.seq, self.sim.f, 0

        with patch.object(model, "read_snapshot", side_effect=read):
            battle.switch(rot.MAPLE)
        self.assertEqual(battle.role_entity, 103)
        self.assertEqual(self.sim.down, [51])
        self.assertFalse(self.sim.held)

    def test_stuck_boss_switch_never_requests_unbounded_in_place_replay(self):
        self.b.boss_station = True
        self.sim.on_press = lambda key: setattr(self.sim.f, "current", 101)
        with self.assertRaisesRegex(RuntimeError, "切人超时") as exc:
            self.b.switch(rot.MAPLE)
        self.assertNotIsInstance(exc.exception, combat.RetrySegment)
        self.assertFalse(self.sim.held)

    def test_ordinary_fight_timeout_tracks_enemy_damage_not_relocks(self):
        f = self.sim.f
        f.in_battle = True
        f.target_hp = (f.locked, 5000)
        self.b.acquire()
        self.sim.sleep(combat.NO_DAMAGE_TIMEOUT - 1)
        f.target_hp = (f.locked, 4500)
        self.b.check_battle(f)
        self.sim.sleep(combat.NO_DAMAGE_TIMEOUT - 1)
        self.b.check_battle(replace(f, locked=0, target_hp=None))
        self.b.check_battle(f)
        self.sim.sleep(2)
        with self.assertRaisesRegex(combat.RetrySegment, "未确认目标掉血"):
            self.b.check_battle(f)

    def test_boss_fight_exempt_from_ordinary_damage_timeout(self):
        self.b.boss_station = True
        self.sim.f.in_battle = True
        self.b.acquire()
        self.sim.sleep(combat.NO_DAMAGE_TIMEOUT + 5)
        self.b.check_battle(self.sim.f)

    def test_boss_exempt_from_opening_timeout(self):
        self.b.boss_station = True
        self.sim.f.in_battle = False
        self.b.engage()
        self.sim.sleep(601)
        self.b.check_battle(self.sim.f)
        self.assertFalse(self.b.progress.timed_out)

    def test_capture_and_result_pause_both_combat_clocks(self):
        for active, limit in ((False, 15), (True, 30)):
            with self.subTest(in_battle=active):
                b = combat.Battle(self.driver, Mock(), rot.DEFAULT, inputs=self.sim)
                f = replace(self.sim.f, in_battle=active)
                b.observe = lambda f=f: f
                b.check_timeout(f)
                self.sim.sleep(limit - 1)
                b.check_timeout(replace(f, capture_active=True))
                self.sim.sleep(50)
                b.check_timeout(replace(f, top_page="pageGetPet"))
                self.sim.sleep(5)
                b.check_timeout(f)
                self.sim.sleep(1)
                with self.assertRaises(combat.OpeningFailed):
                    b.check_timeout(f)

    def test_capture_pending_excludes_time_between_battles(self):
        self.sim.f.in_battle = True
        self.b.acquire()
        self.sim.sleep(25)
        self.b.protect = Mock(side_effect=tracker.CapturePending)
        with self.assertRaises(tracker.CapturePending):
            self.b.run()
        self.sim.sleep(50)
        other = combat.Battle(self.driver, Mock(), rot.DEFAULT, inputs=self.sim)
        other.progress = self.b.progress
        other.observe = lambda: self.sim.f
        other.engage()
        self.sim.sleep(5)
        with self.assertRaisesRegex(combat.OpeningFailed, "30 秒"):
            other.check_battle(self.sim.f)

    def test_unlocked_damage_only_counts_matching_actors_across_reacquisition(self):
        f = self.sim.f
        f.in_battle = True
        f.locked = 0
        f.enemy_hp = {94401: 5000, 12345: 5000}
        self.b.engage()
        self.sim.sleep(2)
        f.enemy_hp[94401] = 4500
        self.b.check_battle(f)
        self.sim.sleep(29)
        f.enemy_hp[12345] = 2500
        self.b.check_battle(f)
        other = combat.Battle(self.driver, Mock(), self.b.plan, inputs=self.sim)
        other.progress = self.b.progress
        other.observe = lambda: f
        other.engage()
        self.sim.sleep(1)
        with self.assertRaisesRegex(combat.OpeningFailed, "30 秒未确认目标掉血"):
            other.check_battle(f)
        self.assertTrue(other.progress.timed_out)

    def test_maple_switch_retries_missed_press_before_first_skill(self):
        def missed(key):
            if key == 51 and self.sim.down.count(51) == 1:
                self.sim.f.current = 101
            if key == 69:
                self.assertEqual(rot.active(self.sim.f).role, rot.MAPLE)

        self.sim.on_press = missed
        self.b.switch(rot.MAPLE)
        self.b.action(rot.Step(rot.MAPLE, "e"))
        self.assertEqual(self.sim.down, [51, 51, 69])

    def test_maple_rolls_back_during_configured_wait(self):
        def observe():
            if self.sim.t >= 0.2 and self.sim.down.count(51) == 1:
                self.sim.f.current = 101
            return self.sim.f

        self.b.observe = observe
        self.b.switch(rot.MAPLE, 0.5)
        self.b.action(rot.Step(rot.MAPLE, "attack"))
        self.assertEqual(self.sim.down, [51, 51, "left"])
        self.assertGreaterEqual(self.sim.released[-1][1] - self.sim.released[1][1], 0.5)

    def test_no_attack_when_switch_fails(self):
        self.sim.on_press = lambda key: setattr(self.sim.f, "current", 101)

        def stop():
            if self.sim.t >= 4.6:
                raise RuntimeError("Esc")

        self.driver.guard.side_effect = stop
        with self.assertRaisesRegex(RuntimeError, "Esc"):
            self.b.cycle()
        self.assertEqual(self.sim.down, [50] * 5)
        self.assertFalse(self.sim.held)

    def test_fourth_switch_succeeds_before_skill(self):
        def press(key):
            if key == 51 and self.sim.down.count(51) < 4:
                self.sim.f.current = 101
            if key == 69:
                self.assertEqual(self.sim.f.current, 103)
                self.assertEqual(self.b.role_entity, 103)

        self.sim.on_press = press
        self.b.switch(rot.MAPLE)
        self.b.action(rot.Step(rot.MAPLE, "e"))
        self.assertEqual(self.sim.down, [51] * 4 + [69])
        self.assertGreaterEqual(self.sim.t, 3 * combat.SWITCH_RETRY)
        self.assertFalse(self.sim.held)

    def test_correction_keeps_retrying_before_attack(self):
        self.b.switch(rot.XIAOYU)
        self.sim.f.current = 103

        def press(key):
            if key == 49 and self.sim.down.count(49) < 6:
                self.sim.f.current = 103
            if key == "left":
                self.assertEqual(self.sim.f.current, 101)

        self.sim.on_press = press
        self.b.action(rot.Step(rot.XIAOYU, "heavy", delay=0))
        self.assertEqual(self.sim.down, [49] * 6 + ["left"])
        self.assertFalse(self.sim.held)

    def test_switch_waits_for_animation_and_two_new_frames(self):
        def frame():
            t = self.sim.t
            return replace(
                self.sim.f,
                seq=1 if t < 0.3 else 2 if t < 1.8 else 3 if t < 2.1 else 4,
                team=tuple(
                    replace(h, switching=int(h.entity == 103 and 0 < t < 1.8))
                    for h in self.sim.f.team
                ),
            )

        self.b.observe = frame
        done = self.b.switch(rot.MAPLE)
        self.assertEqual(done.seq, 4)
        self.assertEqual(self.sim.down, [51])
        self.assertFalse(self.sim.held)

    def test_same_role_new_entity_restarts_confirmation(self):
        def frame():
            entity = 103 if self.sim.t < 0.25 else 203
            return replace(
                self.sim.f,
                current=entity if self.sim.f.current == 103 else self.sim.f.current,
                team=tuple(
                    replace(h, entity=entity) if h.slot == 3 else h for h in self.sim.f.team
                ),
            )

        self.b.observe = frame
        self.b.switch(rot.MAPLE, 0.4)
        self.assertGreaterEqual(self.sim.t, 0.65)
        self.assertEqual(self.b.role_entity, 203)
        self.assertEqual(self.sim.down, [51])

    def test_correction_rechecks_entity_even_if_role_matches(self):
        self.b.switch(rot.XIAOYU)
        self.sim.f.team = tuple(
            replace(h, entity=201) if h.slot == 1 else h for h in self.sim.f.team
        )
        self.sim.f.current = 201
        before = self.sim.f.seq
        self.b.poll()
        self.assertGreater(self.sim.f.seq, before)
        self.assertEqual(self.b.role_entity, 201)
        self.assertFalse(self.sim.down)

    def test_switch_never_reuses_a_frozen_lua_frame(self):
        self.b.observe = lambda: replace(self.sim.f, seq=7)
        with self.assertRaisesRegex(RuntimeError, f"{model.RECOVERY_SECONDS} 秒"):
            self.b.switch(rot.MAPLE)
        self.assertEqual(self.sim.down, [51])
        self.assertFalse(self.sim.held)

    def test_timer_expiring_mid_correction_finishes_switch_before_next_cycle(self):
        self.b.plan = replace(rot.DEFAULT, end=rot.End("timer", 0.2))
        self.b.switch(rot.XIAOYU)
        self.b.looping = True
        self.sim.f.current = 103

        def miss_first(key):
            if key == 49 and self.sim.down.count(key) == 1:
                self.sim.f.current = 103

        self.sim.on_press = miss_first
        with self.assertRaises(combat.LoopDone):
            self.b.poll()
        self.assertEqual(self.sim.down, [49, 49])
        self.assertEqual(self.b.role_entity, 101)
        self.assertFalse(self.sim.held)

    def test_switch_rechecks_live_slot_on_missed_input(self):
        def rearrange(key):
            if key == 51:
                self.sim.f.current = 101
                self.sim.f.team = state((rot.XIAOYU, rot.MAPLE, rot.METSA)).team

        self.sim.on_press = rearrange
        self.b.switch(rot.MAPLE)
        self.b.action(rot.Step(rot.MAPLE, "e"))
        self.assertEqual(self.b.role_entity, 102)
        self.assertEqual(self.sim.down, [51, 50, 69])

    def test_focus_loss_during_switch_releases_key(self):
        def guard():
            if self.sim.t >= 0.025:
                raise RuntimeError("失焦")

        self.driver.guard.side_effect = guard
        with self.assertRaisesRegex(RuntimeError, "失焦"):
            self.b.switch(rot.MAPLE)
        self.assertEqual(self.sim.down, [51])
        self.assertFalse(self.sim.held)

    def test_capture_cutoff_interrupts_switch_before_skill(self):
        self.b.capture_target = self.sim.f.locked

        def cutoff(f):
            if self.sim.down:
                raise tracker.CapturePending()

        self.b.protect = cutoff
        with self.assertRaises(tracker.CapturePending):
            self.b.cycle()
        self.assertEqual(self.sim.down, [50])
        self.assertFalse(self.sim.held)

    def test_correction_restart_never_bypasses_actor_check(self):
        self.b.switch(rot.XIAOYU)
        self.sim.f.current = 103

        def interrupt(key):
            if key == 49 and len(self.sim.down) == 1:
                self.sim.f.current = 103
                self.b.restart_after_pause = True
            if key == "left":
                self.assertEqual(self.sim.f.current, 101)

        self.sim.on_press = interrupt
        self.b.action(rot.Step(rot.XIAOYU, "attack"))
        self.assertEqual(self.sim.down, [49, 49, "left"])
        self.assertGreaterEqual(self.sim.t, combat.SWITCH_RETRY)
        self.assertFalse(self.sim.held)

    def test_target_disappears_during_switch_retry(self):
        self.b.acquire()

        def miss(key):
            self.sim.f.current = 101
            if self.sim.down.count(51) == 4:
                self.sim.f.groups[4500229] = (5260, "000", "L")

        self.sim.on_press = miss
        with self.assertRaisesRegex(combat.NoTarget, "清空"):
            self.b.switch(rot.MAPLE)
        self.assertEqual(self.sim.down, [51] * 4)
        self.assertFalse(self.sim.held)

    def test_party_death_interrupts_switch(self):
        def die(key):
            self.sim.f.team = tuple(replace(h, hp=0) if h.slot == 3 else h for h in self.sim.f.team)

        self.sim.on_press = die
        with self.assertRaisesRegex(RuntimeError, "存活"):
            self.b.switch(rot.MAPLE)
        self.assertEqual(self.sim.down, [51])
        self.assertFalse(self.sim.held)

    def test_guard_wrong_hero_corrected_before_restarting_heavy(self):
        self.b.switch(rot.MAPLE)
        self.interrupt_once(0.2)

        def swap(key):
            if key == "right":
                self.sim.f.current = 101
            if key == "left":
                self.assertEqual(self.sim.f.current, 103)

        self.sim.on_press = swap
        self.b.action(rot.Step(rot.MAPLE, "heavy"))
        self.assertEqual(self.sim.down, [51, "left", "right", 51, "left"])
        self.assertFalse(self.sim.held)

    def test_switch_relocks_once(self):
        self.switch_scenario()
        self.assertEqual(self.sim.down, [49, "middle", 81])
        self.assertGreaterEqual(self.sim.released[-1][1], 1)
        self.assertFalse(self.sim.held)

    def test_switch_camera_returns(self):
        self.switch_scenario(auto=True)
        self.assertEqual(self.sim.down, [49, 81])

    def test_switch_enemy_gone(self):
        with self.assertRaises(combat.NoTarget):
            self.switch_scenario(alive=False)
        self.assertEqual(self.sim.down, [49])

    def test_switch_locks_neighbor(self):
        self.switch_scenario(wrong=True)
        self.assertEqual(self.sim.down, [49, 81])
        self.assertEqual(self.b.enemy, 94401)
        self.assertFalse(self.sim.held)

    def test_lost_lock_continue_until_lua_exit(self):
        self.sim.f.in_battle = True
        self.b.plan = replace(rot.DEFAULT, steps=(rot.Step(rot.XIAOYU, "heavy"),))

        def hit(key):
            if key != "left":
                return
            self.sim.f.locked = 0
            self.sim.f.groups[4500229] = (5260, "011", "L")
            self.assertLessEqual(len(self.sim.down), 4)
            if self.sim.down.count("left") == 2:
                self.sim.f.in_battle = False

        self.sim.on_press = hit
        self.b.run()
        self.assertFalse(self.sim.held)
        self.assertEqual(self.sim.down, [ord("W"), "left", "middle", "left"])
        self.assertAlmostEqual(self.sim.released[2][1], combat.FACE_TAP + 0.65)

    def test_relock_retries_independently_then_resets(self):
        self.sim.f.in_battle = True
        self.b.acquire()
        self.sim.f.locked = 0
        self.sim.on_press = lambda _: setattr(self.sim.f, "locked", 0)
        self.b.wait(combat.RELOCK_DELAY - 0.001)
        self.assertFalse(self.sim.down)
        self.b.wait(0.01)
        self.assertEqual(self.sim.down, ["middle"])
        self.b.wait(0.99)
        self.assertEqual(self.sim.down, ["middle"])
        self.b.wait(1.15)
        self.assertFalse(self.b.relock_pending)
        self.assertEqual(self.sim.down, ["middle"] * 3)
        self.assertFalse(self.sim.held)
        self.sim.f.foes[94402] = (4500229, 5260, 1)
        self.sim.f.locked = 94402
        self.b.wait(2)
        self.assertFalse(self.b.relock_pending)
        self.assertEqual(self.sim.down, ["middle"] * 3)
        self.sim.f.locked = 0
        self.b.wait(0.55)
        self.assertEqual(self.sim.down, ["middle"] * 4)
        self.assertFalse(self.sim.held)

    def test_relock_retry_cancelled_on_exit(self):
        self.sim.f.in_battle = True
        self.b.acquire()
        self.sim.f.locked = 0
        self.sim.on_press = lambda _: setattr(self.sim.f, "locked", 0)
        self.b.wait(combat.RELOCK_DELAY + 0.95)
        self.sim.f.in_battle = False
        with self.assertRaises(combat.NoTarget):
            self.b.wait(1)
        self.assertEqual(self.sim.down, ["middle"])
        self.assertFalse(self.sim.held)

    def test_relock_requires_continuous_battle(self):
        self.sim.f.in_battle = False
        self.b.acquire()
        self.sim.f.locked = 0
        self.b.wait(1)
        self.sim.f.in_battle = True
        self.b.wait(combat.RELOCK_DELAY - 0.05)
        self.sim.f.in_battle = None
        self.b.wait(0.5)
        self.sim.f.in_battle = True
        self.b.wait(combat.RELOCK_DELAY - 0.05)
        self.sim.f.in_battle = False
        with self.assertRaises(combat.NoTarget):
            self.b.poll()
        self.assertFalse(self.sim.down)

    def test_defense(self):
        h = rot.active(self.sim.f)
        self.b.respond("parry", h)
        self.b.respond("dodge", h)
        self.b.respond("parry", replace(h, counter=0))
        self.assert_defense_inputs("right", "left", combat.vk.VK_LSHIFT, "left", combat.vk.VK_LSHIFT, "left")

    def test_break_button_requires_explicit_prompt_and_rearms_only_when_hidden(self):
        def frame(value):
            return model.parse(f"1\nP\t100\t0\t0\t0\t1920\t1080\tplay\nBREAK\t{value}\nEND\t100")

        self.b.acquire()
        self.sim.f.in_battle = True
        self.sim.f.break_ready = frame(1).break_ready
        self.b.poll()
        self.assertEqual(self.sim.down, [ord("F")])
        self.assertAlmostEqual(self.sim.t - self.sim.released[-1][1], 0.5)
        for value in (1, -1, 1):
            self.sim.f.break_ready = frame(value).break_ready
            self.b.poll()
        self.assertEqual(self.sim.down, [ord("F")])
        self.sim.f.break_ready = frame(0).break_ready
        self.b.poll()
        self.sim.f.break_ready = True
        self.b.plan = replace(self.b.plan, auto_break=False)
        self.b.poll()
        self.assertEqual(self.sim.down, [ord("F")])
        self.b.plan = replace(self.b.plan, auto_break=True)
        self.b.poll()
        self.assertEqual(self.sim.down, [ord("F"), ord("F")])
        self.assertFalse(self.sim.held)

    def test_break_after_guard_skips_left_click_and_counter_delay(self):
        self.sim.f.in_battle = True
        self.interrupt_once(0)
        self.b.plan = replace(self.b.plan, counter_time=10)
        self.sim.on_press = lambda key: setattr(self.sim.f, "break_ready", True)
        start = self.sim.t
        self.b.poll()
        self.assertEqual(self.sim.down, ["right", ord("F")])
        self.assertLess(self.sim.t - start, 0.8)
        self.assertAlmostEqual(self.sim.t - self.sim.released[-1][1], 0.5)
        self.assertFalse(self.sim.held)

    def test_break_replaces_remaining_heavy_hold_and_delay(self):
        self.b.acquire()
        self.sim.f.in_battle = True
        start = self.sim.t

        def observe():
            self.sim.f.break_ready = self.sim.t - start >= 0.31
            return self.sim.f

        self.b.observe = observe
        self.b.action(rot.Step(rot.XIAOYU, "heavy", hold=1.3, delay=0.8))
        self.assertEqual(self.sim.down, ["left", ord("F")])
        self.assertEqual(self.sim.released[-1][0], ord("F"))
        self.assertAlmostEqual(self.sim.t - self.sim.released[-1][1], 0.5)
        self.assertLess(self.sim.t - start, 0.91)
        self.assertFalse(self.sim.held)

    def test_break_resumes_at_next_attack_in_series(self):
        self.b.acquire()
        self.sim.f.in_battle = True
        presses = []

        def record(key):
            presses.append(self.sim.t)
            self.sim.f.break_ready = True

        self.sim.on_press = record
        self.b.action(rot.Step(rot.XIAOYU, "heavy", hold=1.3, count=2, delay=0))
        self.assertEqual(self.sim.down, ["left", ord("F"), "left"])
        self.assertAlmostEqual(presses[-1] - self.sim.released[1][1], 0.5)
        self.assertFalse(self.sim.held)

    def test_break_interrupts_remaining_counter_wait(self):
        self.sim.f.in_battle = True
        self.interrupt_once(0)
        self.b.plan = replace(self.b.plan, counter_time=10)
        start = self.sim.t

        def observe():
            self.sim.f.break_ready = self.sim.t - start >= 0.5
            return self.sim.f

        self.b.observe = observe
        self.b.poll()
        self.assertEqual(self.sim.down, ["right", "left", ord("F")])
        self.assertLess(self.sim.t - start, 1.15)
        self.assertFalse(self.sim.held)

    def test_guard_delays_click_and_still_yields_to_break(self):
        self.sim.f.in_battle = True
        self.interrupt_once(0)
        self.b.poll()
        right, left = self.sim.released
        self.assertAlmostEqual(left[1] - 0.06 - right[1], combat.PARRY_COUNTER_DELAY, delta=0.015)
        self.interrupt_once(0)
        start = self.sim.t

        def observe():
            self.sim.f.break_ready = self.sim.t - start >= 0.23
            return self.sim.f

        self.b.observe = observe
        self.b.poll()
        self.assertEqual(self.sim.down, ["right", "left", "right", ord("F")])

    def test_second_hit_before_counter_click_cancels_old_click(self):
        self.interrupt_once(0)
        start = self.sim.t
        hits = [(0, "parry"), (0.21, "dodge")]
        self.b.watch.sample.side_effect = lambda now: (
            hits.pop(0)[1] if hits and now - start >= hits[0][0] else None
        )
        self.b.poll()
        self.assert_defense_inputs("right", combat.vk.VK_LSHIFT, "left")

    def test_second_hit_interrupts_counter_wait(self):
        self.interrupt_once(0)
        self.b.plan = replace(self.b.plan, counter_time=1.2)
        start = self.sim.t
        hits = [(0, "parry"), (0.7, "dodge")]
        self.b.watch.sample.side_effect = lambda now: (
            hits.pop(0)[1] if hits and now - start >= hits[0][0] else None
        )
        self.b.poll()
        self.assert_defense_inputs("right", "left", combat.vk.VK_LSHIFT, "left")
        self.assertLess(self.sim.released[2][1] - start, 0.85)
        self.assertFalse(self.sim.held)

    def interrupt_once(self, at):
        from skill_book import decode
        from test_skill_guard import row

        self.b.acquire()
        self.b.plan = replace(rot.DEFAULT, defend=True, counter_time=0.6)
        self.b.watch = Mock()
        cues = iter(["parry"])
        self.b.watch.sample.side_effect = lambda now: next(cues, None) if now >= at else None
        base = decode(row())
        self.b.watch.observe.side_effect = lambda now, f: replace(
            base, hero=f.current, world=f.world, ms=int(now * 1000),
            own_skill=10101049 if "right" in self.sim.down and now >= at + 0.20 else -1,
        )

    def test_missed_parry_ends_interrupted_skill_delay(self):
        self.sim.f.in_battle = True
        self.interrupt_once(0.12)
        self.b.plan = replace(self.b.plan, counter_time=10)
        self.b.watch.observe.side_effect = None
        self.b.watch.observe.return_value = None
        self.b.action(rot.Step(rot.XIAOYU, "r", delay=4))
        self.b.action(rot.Step(rot.XIAOYU, "e", delay=0))
        self.assertLess(self.sim.t, 1)
        self.assertEqual(self.sim.down, [ord("R"), "right", "left", ord("E")])
        self.assertFalse(self.sim.held)

    def test_missed_parry_does_not_block_loop_handoff(self):
        self.sim.f.in_battle = True
        self.interrupt_once(0)
        self.b.watch.observe.side_effect = None
        self.b.watch.observe.return_value = None
        f = self.sim.f
        self.b.observe = lambda: replace(f, team=(
            replace(f.team[0], skill=10101027, skill_frame=int(self.sim.t * 60)), *f.team[1:]
        ))
        self.b.poll()
        start = self.sim.t
        self.b.finish_loop_skill(self.b.observe())
        self.assertEqual(self.sim.t, start)
        self.assertFalse(self.sim.held)

    def test_guard_stance_and_normal_attack_do_not_confirm_counter(self):
        self.sim.f.in_battle = True
        self.interrupt_once(0)
        self.b.plan = replace(self.b.plan, counter_time=12)
        self.b.watch.observe.side_effect = None
        self.b.watch.observe.return_value = None

        def observe():
            skill = 10101001 if "left" in self.sim.down else 10101027
            f = self.sim.f
            return replace(f, team=(replace(f.team[0], skill=skill), *f.team[1:]))

        self.b.observe = observe
        start = self.sim.t
        self.b.poll()
        self.assertLess(self.sim.t - start, 0.6)
        self.assertEqual(self.sim.down, ["right", "left"])
        self.assertFalse(self.sim.held)
        self.assertTrue(any("跳过剩余等待" in c.args[0] for c in self.b.log.call_args_list))

    def test_missed_dodge_and_previous_cast_do_not_delay_next_action(self):
        self.b.plan = replace(self.b.plan, counter_time=8)
        f = self.sim.f
        f.team = (replace(f.team[0], skill=10101048, skill_frame=23), *f.team[1:])
        self.b.respond("dodge", rot.active(f))
        self.assertLess(self.sim.t, 0.5)
        self.assertFalse(self.sim.held)

    def test_new_dodge_counter_in_hero_frame_keeps_configured_time(self):
        self.b.plan = replace(self.b.plan, counter_time=1.5)
        f = self.sim.f

        def observe():
            if self.sim.t < 0.26:
                return f
            return replace(f, team=(replace(f.team[0], skill=10101048), *f.team[1:]))

        self.b.observe = observe
        self.b.respond("dodge", rot.active(f))
        self.assertAlmostEqual(self.sim.t, 1.5)
        self.assertFalse(self.sim.held)

    def test_counter_restores_full_normal_combo(self):
        self.interrupt_once(0.2)
        self.b.action(rot.Step(rot.XIAOYU, "attack", count=3, interval=0.5, delay=0))
        self.assertEqual(self.sim.down, ["left", "right", "left", "left", "left", "left"])
        times = [t for key, t in self.sim.released]
        self.assertAlmostEqual(times[3] - 0.075 - (times[1] - combat.DEFENSE_HOLD["right"]), 0.6)
        self.assertAlmostEqual(times[5] - times[3], 1.0)
        self.assertFalse(self.sim.held)

    def test_repeated_counters_do_not_pin_rotation_to_opening_heavy(self):
        self.b.switch(rot.METSA)
        with patch.object(self.b, "attack_series", side_effect=combat.RestartAttack("")) as retry:
            self.b.action(rot.Step(rot.METSA, "heavy", hold=1.75))
            self.assertEqual(retry.call_count, 2)
        self.b.action(rot.Step(rot.XIAOYU, "e"))
        self.assertEqual(self.sim.down, [50, 49, 69])

    def test_counter_restarts_second_heavy_from_first(self):
        self.interrupt_once(0.75)
        self.b.action(rot.Step(rot.XIAOYU, "heavy", count=2, hold=0.5, delay=0))
        self.assertEqual(self.sim.down, ["left", "left", "right", "left", "left", "left"])
        times = [t for key, t in self.sim.released]
        self.assertAlmostEqual(times[-1] - times[-2], 0.62)
        self.assertFalse(self.sim.held)

    def test_counter_does_not_repeat_skill_or_completed_attack(self):
        self.interrupt_once(0.12)
        self.b.action(rot.Step(rot.XIAOYU, "e", delay=0.3))
        self.assertEqual(self.sim.down, [69, "right", "left"])
        self.interrupt_once(self.sim.t + 0.15)
        self.b.action(rot.Step(rot.XIAOYU, "attack", delay=0.3))
        self.assertEqual(self.sim.down[3:], ["left", "right", "left"])

    def test_disengage_during_counter(self):
        self.sim.f.in_battle = True
        self.interrupt_once(0.1)

        def exit_on_guard(key):
            if key == "right":
                self.sim.f.in_battle = False

        self.sim.on_press = exit_on_guard
        with self.assertRaises(combat.NoTarget):
            self.b.action(rot.Step(rot.XIAOYU, "heavy"))
        self.assertFalse(self.sim.held)
        self.assertEqual(self.sim.down, ["left", "right"])

    def test_editor(self):
        q = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as d:
            file = Path(d) / "rot.json"
            e = Editor(None, state(), file)
            self.assertTrue(all(not avatar(r).isNull() for r in rot.ROLES))
            self.assertEqual(e.plan(), rot.DEFAULT)
            e.main.selectRow(1)
            e.main.insert()
            row = e.main.rows[1]
            e.main.fields[row][1].setCurrentIndex(3)
            e.main.fields[row][2].setValue(0.85)
            e.main.fields[row][4].setValue(1.2)
            e.main.move(1)
            e.main.copy_step()
            e.main.remove()
            e.loop.insert()
            row = e.loop.rows[1]
            e.loop.fields[row][1].setCurrentIndex(4)
            e.loop.fields[row][3].setValue(4)
            e.commit()
            result = rot.load(file)
            self.assertEqual(len(result.steps), 8)
            self.assertEqual(result.steps[2], rot.Step(rot.METSA, "heavy", 0.85, 1.2))
            self.assertEqual(result.loop[1].count, 4)
            file.write_text("[{}]", encoding="utf8")
            self.assertRaises(ValueError, rot.load, file)
            e.close()
            q.processEvents()

    def test_decimal_wheel_and_transitions(self):
        q = QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            e = Editor(None, state(), Path(folder) / "r.json")
            e.setAttribute(Qt.WA_DontShowOnScreen)
            e.show()
            q.processEvents()
            try:
                box = e.main.fields[2][2]
                for n, text in [(1, "1"), (0, "0"), (1.5, "1.5"), (1.01, "1.01")]:
                    e.main.fields[2][4].setValue(n)
                    self.assertEqual(e.main.fields[2][4].text(), text)
                box.setFocus()
                box.selectAll()
                QTest.keyClicks(box, "1.25")
                self.assertEqual(box.cleanText(), "1.25")
                QTest.keyClick(box, Qt.Key_Return)
                self.assertEqual(box.value(), 1.25)
                combo = e.main.fields[2][1]
                for widget in (combo, box, e.main.fields[2][3], e.kind):
                    event = QWheelEvent(
                        QPointF(10, 10),
                        QPointF(10, 10),
                        QPoint(),
                        QPoint(0, -120),
                        Qt.NoButton,
                        Qt.NoModifier,
                        Qt.ScrollUpdate,
                        False,
                    )
                    q.sendEvent(widget, event)
                self.assertEqual(box.value(), 1.25)
                self.assertEqual(combo.currentData(), "heavy")
                self.assertEqual(e.main.fields[2][3].value(), 1)
                self.assertEqual(e.kind.currentData(), "cooldown")
                self.assertEqual(e.partner.findData(rot.XIAOYU), -1)
                e.main.fields[2][0].setCurrentIndex(1)
                self.assertEqual(len(e.main.rows), 7)
                self.assertEqual(e.main.rowCount(), 12)
                with patch.object(QMessageBox, "question", return_value=QMessageBox.No):
                    e.cut(1)
                self.assertEqual(len(e.plan().steps), 7)
                with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
                    e.cut(1)
                self.assertEqual(len(e.plan().steps), 1)
                self.assertFalse(e.plan().loop)
                e.loop.insert()
                e.kind.setCurrentIndex(0)
                e.timer.setValue(1.55)
                self.assertEqual(e.plan().end, rot.End("timer", 1.55))
            finally:
                e.close()
                q.processEvents()

    def test_handoff_only_after_arrival(self):
        events = []
        drv = Mock(spot=self.spot, h=12)
        drv.wait.return_value = state()
        drv.transfer.side_effect = lambda *_: events.append("transfer")
        with (
            patch.object(tracker, "gui") as gui,
            patch.object(tracker, "log"),
            patch.object(tracker, "Travel") as travel,
            patch.object(tracker, "remaining", return_value=0),
            patch.object(tracker, "Battle") as battle,
            patch.object(rot, "load", return_value=rot.DEFAULT),
        ):
            gui.GetForegroundWindow.return_value = 12
            travel.return_value.run.side_effect = lambda: events.append("arrival")
            battle.return_value.run.side_effect = lambda: events.append("battle")
            tracker.Driver.run_sweep(drv, [self.spot.line], self.spot.pet)
            self.assertEqual(events, ["transfer", "arrival", "battle"])
            self.assertEqual(battle.call_args.args[2:], (rot.DEFAULT,))
            events.clear()
            travel.return_value.run.side_effect = RuntimeError("阻挡")
            with self.assertRaisesRegex(RuntimeError, "阻挡"):
                tracker.Driver.run_sweep(drv, [self.spot.line], self.spot.pet)
            self.assertEqual(events, ["transfer"])
            events.clear()
            self.assertEqual(battle.call_count, 1)

    def test_ui_flags(self):
        q = QApplication.instance() or QApplication([])
        f = state()
        with (
            default_plan_book(),
            patch.object(app, "read", return_value=f),
            patch.object(app, "game_pid", return_value=1),
            patch.object(app, "start") as start,
        ):
            u = app.App()
            try:
                u.search.setText("木灵偶")
                u.places.selectRow(u.chart.spots.index(self.spot))
                self.assertFalse(hasattr(u, "fight"))
                f.team = f.team[:2]
                u.poll()
                self.assertTrue(u.sweep_hint.text())
                f.team = state().team
                u.poll()
                u.sweep_button.click()
                self.assertIn(self.spot.line, start.call_args.kwargs["sweep"])
            finally:
                u.worker = None
                u.close()
                q.processEvents()
