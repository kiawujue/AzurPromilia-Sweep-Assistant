"""Replay both boss health phases, without accessing a game or sending real input."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as vk

import catch_rules
import catching
import combat
import model
import rotation
from test_catching import COMMON, FIRST, ODD, STOCK, scan
from test_combat import Sim, state

BOSS = replace(FIRST, entity=94401, obj=200507, pet=500231, group=102, total_hp=4000, max_hp=10000)
SPOT = model.Spot(100, BOSS.pet, "铁鬃霸主", "固定", 1, 0, 0, 3, object_id=BOSS.obj, group_id=102)
SKILLS = tuple(rotation.Step(rotation.XIAOYU, k, delay=0.05) for k in ("e", "r", "q"))
PLAN = rotation.Plan(SKILLS, SKILLS, rotation.End("timer", 3), True)


def live_boss(hp, limit=3000):
    """Single-bar reading with the current reader's explicit capture line."""
    return replace(BOSS, total_hp=hp, bar_index=0, bar_count=1, bar_hp=hp,
                   bar_max=10000, catch_limit=limit, rage=0, side=0, up=0)


class LiveBarTests(TestCase):
    def test_protection_uses_final_bar_but_capture_uses_total_hp(self):
        mob = replace(BOSS, catch_limit=1200, bar_index=1, bar_count=2,
                      bar_hp=1500, bar_max=5000, total_hp=1500, rage=0)
        self.assertFalse(mob.protected(30))
        self.assertTrue(mob.protected(31))
        self.assertTrue(mob.needs_damage(100))
        ready = replace(mob, total_hp=1200, bar_hp=1200)
        self.assertFalse(ready.needs_damage(100))
        early = replace(ready, bar_index=0)
        self.assertFalse(early.protected(30))
        self.assertTrue(early.needs_damage(100))

    def test_live_reader_requires_final_bar_no_rage_and_no_rejection(self):
        stock = ":".join(f"{k}={v}" for k, v in STOCK.items())
        for bar, rage, reject, allowed in (
            (1, 0, 0, True), (0, 0, 0, False), (1, 1, 0, False),
            (1, -1, 0, False), (1, 0, 4, False),
        ):
            s = catching.decode(
                f"123,100,101,1,1000001,94401,1,0,{reject},1000001,55.36,{stock}"
                f"|94401,500231,0,200507,102,0,0,0,0,3,1,-.4,5,2100,10000,2100,{bar},2,2100,5000,{rage}"
            )
            self.assertEqual(s.aligned(s.targets[94401], COMMON), allowed)


class BossCaptureTests(TestCase):
    def setUp(self):
        # Fail closed even if a future change bypasses the simulated driver.
        for name in ("mouse_event", "keybd_event"):
            self.enterContext(
                patch.object(catching.win32api, name, side_effect=AssertionError(name))
            )
        for name in (
            "skill_guard.Watch",
            "catching.Watch",
            "catching.CatchFeed.start",
            "model.read_snapshot",
        ):
            self.enterContext(patch(name, side_effect=AssertionError(name)))
        self.f = replace(
            state(),
            x=0,
            y=0,
            z=0,
            forward=(0, 0, 1),
            scanned=True,
            in_battle=True,
            monsters={94401: model.Monster(94401, BOSS.pet, 0, 0, 3)},
            foes={94401: (BOSS.obj, BOSS.group, 0)},
            groups={BOSS.obj: (BOSS.group, "1", "L")},
        )
        self.sim = Sim(self.f)
        for module in (combat, catching):
            self.enterContext(patch.object(module, "time", self.sim))
        self.enterContext(patch.object(combat.Battle, "observe", return_value=self.f))
        self.driver = Mock(spot=SPOT, pet=BOSS.pet)
        self.driver.pause.side_effect = self.sim.sleep
        self.driver.key.side_effect = self.toggle_capture
        self.runner = catching.Catcher(
            self.driver, catch_rules.for_station(catch_rules.Rules(
                [catch_rules.Rule((BOSS.key,), enabled=True)], catch_boss=True), SPOT), Mock()
        )
        self.runner.inputs = self.sim
        self.runner.watch = Mock()
        self.runner.watch.sample.return_value = None
        self.runner.aim = Mock()
        self.runner.scroll = Mock()
        self.runner.throw = Mock(side_effect=self.catch_success)
        self.mob = live_boss(4000)
        self.runner.boss_protection = 40
        self.runner.feed = Mock()
        self.runner.feed.read.side_effect = lambda f: self.snapshot()
        self.runner.sample = lambda: (self.f, self.snapshot())
        self.active = False
        self.thrown = False
        self.reject = 0

    def test_disabled_global_option_overrides_species_rule(self):
        rules = catch_rules.Rules([catch_rules.Rule((BOSS.key,), enabled=True)], catch_boss=False)
        self.assertFalse(catch_rules.for_station(rules, SPOT))
        self.assertEqual(catching.choose(SPOT, catch_rules.active(rules), self.snapshot(), self.f, set()),
                         (None, None))

    def toggle_capture(self, key):
        self.assertEqual(key, ord("G"))
        self.active = not self.active

    def catch_success(self):
        self.assertTrue(self.active)
        self.assertFalse(self.sim.held)
        self.assertFalse(self.thrown)
        self.assertEqual(self.reject, 0)
        self.assertLessEqual(self.mob.hp_ratio, 0.30)
        self.thrown = True
        self.f.groups[BOSS.obj] = (BOSS.group, "0", "C")

    def snapshot(self):
        self.assertLess(self.sim.t, 120, "虚拟时间已超限")
        s = scan(
            *([] if self.thrown else [self.mob]),
            aimed=94401 if self.active else 0,
            ms=round(1000 * self.sim.t),
            stock=STOCK | {COMMON: 0} if self.thrown else STOCK,
        )
        return replace(s, active=int(self.active), reject=self.reject)

    def replay_delayed_exit(self, refund):
        self.active = True
        self.mob = live_boss(3000)
        self.runner.damage_progress[BOSS.entity] = (3000, 0)
        self.runner.boss_rotations[BOSS.entity] = (PLAN, combat.RotationProgress())
        launched = None
        visible_after_busy = 0

        def throw():
            nonlocal launched
            self.assertIsNone(launched, "捕捉动画结束、实体尚未消失时重复投卡")
            launched = self.sim.t

        def sample():
            nonlocal visible_after_busy
            s = self.snapshot()
            if launched is None:
                return self.f, s
            age = self.sim.t - launched
            if age < 3.5:
                targets = {BOSS.entity: replace(self.mob, busy=1)}
            elif not visible_after_busy:
                # One scan with busy cleared while the actor is still visible.
                visible_after_busy += 1
                targets = s.targets
            else:
                targets = {}
            if age < 4.6:
                self.assertIn(BOSS.entity, self.runner.tracked)
            else:
                self.f.groups[BOSS.obj] = (BOSS.group, "0", "C")
            remaining = 1 if refund and age >= 3.4 else 0
            return self.f, replace(s, targets=targets, stock=STOCK | {COMMON: remaining})

        self.runner.throw.side_effect = throw
        self.runner.sample = sample
        self.runner.capture_all(PLAN)
        self.runner.throw.assert_called_once()
        self.assertEqual(visible_after_busy, 1)
        self.assertGreaterEqual(self.sim.t - launched, 4.6)
        self.assertFalse(self.runner.tracked)
        self.assertFalse(self.runner.damage_progress)
        self.assertFalse(self.runner.boss_rotations)
        self.assertFalse(self.sim.down)

    def test_busy_clears_before_actor_and_spawn_slot(self):
        self.replay_delayed_exit(refund=False)

    def test_confirmed_hit_can_succeed_with_refunded_card(self):
        self.replay_delayed_exit(refund=True)

    def test_disappearance_with_no_hit_or_spend_does_not_confirm_success(self):
        self.active = True
        self.mob = live_boss(3000)
        self.runner.sample = lambda: (self.f, replace(self.snapshot(), stock=STOCK))
        with self.assertRaisesRegex(RuntimeError, "尚未确认"):
            self.runner.capture_all(PLAN)
        self.runner.throw.assert_called_once()
        self.assertIn(BOSS.entity, self.runner.tracked)
        self.assertFalse(self.sim.down)

    def test_enraged_boss_waits_past_ordinary_timeout_and_only_defends(self):
        self.active = True
        self.f.locked = 0
        self.f.break_ready = True
        self.mob = live_boss(2100, 2100)
        attacks = [(4.5, "parry"), (23.4, "dodge")]

        def sample():
            self.reject = 5 if self.sim.t < 35 else 0
            return self.f, self.snapshot()

        def incoming(now):
            if attacks and now >= attacks[0][0]:
                return attacks.pop(0)[1]

        def defend(key):
            if key == ord("W"):
                return
            self.assertIn(key, ("right", vk.VK_LSHIFT))
            self.assertTrue(self.active)
            self.assertEqual(self.reject, 5)
            self.active = False

        self.runner.watch.sample.side_effect = incoming
        self.runner.sample = sample
        self.sim.on_press = defend
        self.runner.capture_all(PLAN)
        self.assertEqual(self.sim.down, ["right", ord("W"), vk.VK_LSHIFT])
        self.assertFalse(self.sim.held)
        self.assertEqual(self.driver.key.call_count, 2)
        self.runner.throw.assert_called_once()
        self.assertGreaterEqual(self.sim.t, 35)

    def test_sustained_hp_refusal_allows_only_normals_until_lower_limit(self):
        self.active = True
        self.f.break_ready = True
        self.mob = live_boss(2800, 2100)

        def sample():
            self.reject = 4 if self.mob.total_hp > 2100 else 0
            # A brief loss of aim restarts the continuous reject timer.
            s = self.snapshot()
            if 0.28 < self.sim.t < 0.45:
                s = replace(s, aimed=99999)
            return self.f, s

        def press(key):
            self.assertFalse(self.active)
            self.assertEqual(self.f.locked, BOSS.entity)
            if key == "middle":
                self.assertLessEqual(self.mob.total_hp, 2100)
                self.f.locked = 0
                return
            self.assertIn(key, (ord("W"), "left"))
            if key == "left":
                self.assertEqual(self.mob.capture_line, 0.21)
                self.assertGreater(self.mob.total_hp, 2100)
                self.mob = live_boss(self.mob.total_hp - 350, 2100)

        def mode(key):
            if self.active:
                self.assertGreaterEqual(self.sim.t, 0.95)
            self.toggle_capture(key)

        self.driver.key.side_effect = mode
        self.runner.sample = sample
        self.sim.on_press = press
        self.runner.capture_all(PLAN)
        self.assertEqual(self.sim.down, [ord("W"), "left", "left", "middle"])
        self.assertEqual(self.mob.total_hp, 2100)
        self.assertFalse(self.runner.boss_rotations)
        self.assertFalse(self.sim.held)
        self.runner.throw.assert_called_once()

    def test_short_or_unusable_hp_refusal_never_restarts_damage(self):
        self.active = True
        self.f.locked = 0
        self.mob = live_boss(2700, 2700)

        def sample():
            now = self.sim.t
            self.reject = 4 if now < 2 else 0
            if now >= 0.32:
                self.mob = replace(self.mob, catch_limit=2700 if now < 1 else -1)
            return self.f, self.snapshot()

        self.runner.sample = sample
        with self.assertRaisesRegex(RuntimeError, "捕捉线"):
            self.runner.capture_all(PLAN)
        self.assertFalse(self.sim.down)
        self.driver.key.assert_not_called()
        self.runner.throw.assert_not_called()

    def test_parry_and_reopening_g_restart_hp_refusal_clock(self):
        self.active = True
        self.f.locked = 0
        self.mob = live_boss(2700, 2700)

        def sample():
            # Neither the 240 ms before the parry nor the 250 ms after G has
            # reopened provides a full half-second of matching observations.
            self.reject = 4 if self.active and self.sim.t < self.runner.next_mode + 0.25 else 0
            return self.f, self.snapshot()

        def parry(key):
            self.assertEqual(key, "right")
            self.active = False

        self.runner.watch.sample.side_effect = lambda now: (
            "parry" if now >= 0.24 and not self.sim.down else None
        )
        self.sim.on_press = parry
        self.runner.sample = sample
        self.runner.capture_all(PLAN)
        self.assertEqual(self.sim.down, ["right"])
        self.driver.key.assert_called_once_with(ord("G"))
        self.runner.throw.assert_called_once()
        self.assertFalse(self.runner.boss_rotations)

    def test_only_contiguous_ready_samples_of_same_aim_card_and_hero_count(self):
        self.active = True
        self.f.locked = 0
        self.sim.turn = Mock()
        self.mob = live_boss(2700, 2700)
        self.runner.weaken = Mock(side_effect=AssertionError("禁捕样本不连续，禁止攻击"))

        def sample():
            # Each run of valid samples lasts 300 ms. Joining any two sets
            # across a change in status would incorrectly trigger an attack.
            now = self.sim.t
            self.reject = 4 if now < 3 else 0
            s = self.snapshot()
            if 0.30 <= now < 0.36:
                s = replace(s, ready=0)
            if 0.66 <= now < 0.72:
                s = replace(s, card=ODD)
            if 1.02 <= now < 1.08:
                s = replace(s, aimed=95555)
            if now >= 1.38:
                self.f.current = 102
                s = replace(s, hero=102)
            if now >= 1.68:
                s = replace(s, ms=s.ms + 250)
            if 1.98 <= now < 2.04:
                s = replace(s, held=1)
            if 2.34 <= now < 2.40:
                s = replace(s, available=())
            if 2.70 <= now < 3:
                s.targets[BOSS.entity] = replace(self.mob, catch_limit=1800)
            return self.f, s

        self.runner.sample = sample
        self.runner.capture_all(PLAN)
        self.runner.throw.assert_called_once()
        self.runner.weaken.assert_not_called()
        self.driver.key.assert_not_called()
        self.assertFalse(self.sim.down)

    def test_reused_spawn_slot_cannot_authorize_damage_on_another_entity(self):
        other = 95555
        self.f.foes[other] = self.f.foes[BOSS.entity]
        self.f.monsters[other] = replace(self.f.monsters[BOSS.entity], entity=other)
        def switch_lock(key):
            self.assertIn(key, (ord("W"), "middle"))
            self.f.locked = other
            self.f.break_ready = True

        self.sim.on_press = switch_lock
        for hp in (2800, 4500):
            with self.subTest(hp=hp):
                self.mob = live_boss(hp, 2100)
                self.f.locked = BOSS.entity
                self.f.break_ready = False
                self.runner.weaken(self.f, self.mob, PLAN)
                self.assertEqual(self.f.locked, other)
                self.assertFalse(self.sim.held)
        self.runner.throw.assert_not_called()

    def test_reject_overrides_raw_rate_and_combined_hp_checks(self):
        for hp, reason, ok in [
            (3001, 0, False),
            (3000, 0, True),
            (2999, 4, False),
            (1999, -1, False),
            (1999, 0, True),
        ]:
            row = f"123,100,101,1,1000001,94401,1,0,{reason},1000001,55.36," + ":".join(
                f"{k}={v}" for k, v in STOCK.items()
            )
            s = catching.decode(
                row + f"|94401,500231,0,200507,102,0,0,0,0,3,1,-.4,5,{hp},10000,3000,0,1,{hp},10000,0"
            )
            self.assertEqual(s.reject, reason)
            self.assertEqual(s.aligned(s.targets[94401], COMMON), ok)
        with self.assertRaises(ValueError):
            catching.decode(row.replace("94401,1,0,0,", "94401,1,0,"))

    def test_boss_damage_time_does_not_consume_capture_budget(self):
        self.mob = replace(BOSS, bar_index=0, bar_count=1, bar_hp=4000, bar_max=10000,
                           catch_limit=3000, rage=0, side=0, up=0)
        self.f.locked = 0

        def weaken(*args):
            self.sim.sleep(75)
            self.mob = replace(self.mob, total_hp=2900, bar_hp=2900)

        self.runner.weaken = Mock(side_effect=weaken)
        self.runner.capture_all(PLAN)
        self.runner.weaken.assert_called_once()
        self.runner.throw.assert_called_once()
        self.assertGreaterEqual(self.sim.t, 75)

    def test_complete_capture_stops_skills_then_damage_then_throws(self):
        self.f.break_ready = False
        self.runner.boss_protection = 40
        self.mob = replace(BOSS, bar_index=0, bar_count=1, bar_hp=4000, bar_max=10000,
                           catch_limit=3000, rage=0, side=0, up=0)

        def press(key):
            if key == ord("E"):
                self.f.break_ready = True
                self.mob = replace(self.mob, total_hp=3999, bar_hp=3999)
            elif key == "left":
                self.mob = replace(self.mob, total_hp=2999, bar_hp=2999)
            elif key == "middle":
                self.assertLessEqual(self.mob.hp_ratio, 0.3)
                self.f.locked = 0
            elif key != ord("W"):
                self.fail(f"unexpected input {key}")

        def mode(key):
            self.assertEqual(key, ord("G"))
            self.assertLessEqual(self.mob.hp_ratio, 0.3)
            self.active = not self.active

        def throw():
            self.assertTrue(self.active)
            self.assertFalse(self.sim.held)
            self.thrown = True
            self.f.groups[BOSS.obj] = (102, "0", "C")

        self.driver.key.side_effect = mode
        self.sim.on_press = press
        self.runner.throw = Mock(side_effect=throw)
        self.runner.aim = Mock()
        self.runner.capture_all(PLAN)
        self.assertEqual([k for k in self.sim.down if k != ord("W")], [ord("E"), "left", "middle"])
        self.runner.throw.assert_called_once()
        self.assertFalse(self.runner.tracked)
        self.assertFalse(self.sim.held)

    def test_low_health_never_uses_skill_or_break_even_on_skill_only_plan(self):
        self.mob = live_boss(3001)
        self.f.break_ready = True
        self.sim.on_press = lambda key: (
            setattr(self, "mob", live_boss(2999)) if key == "left" else None
        )
        self.runner.weaken(self.f, self.mob, PLAN)
        self.assertEqual(self.sim.down, [ord("W"), "left"])
        self.assertFalse(self.sim.held)

    def test_crossing_boundary_cancels_each_skill_before_press(self):
        for step in SKILLS:
            with self.subTest(step=step.action):
                self.sim.down.clear()
                self.mob = live_boss(4000)
                self.sim.on_press = lambda key: setattr(self, "mob", live_boss(3999))
                self.runner.weaken(self.f, self.mob, replace(PLAN, steps=(step,)))
                self.assertEqual(self.sim.down, [ord("W")])
                self.assertFalse(self.sim.held)

    def test_second_q_rechecks_health(self):
        self.f.in_battle = False

        def press(key):
            if key == ord("Q"):
                self.f.in_battle = True
                self.mob = live_boss(3999)

        self.sim.on_press = press
        self.runner.weaken(self.f, self.mob, replace(PLAN, steps=(SKILLS[-1],)))
        self.assertEqual(self.sim.down, [ord("W"), ord("Q")])
        self.assertFalse(self.sim.held)

    def test_partial_heavy_released_on_jump_below_twenty(self):
        def attack(key):
            if key == "left":
                self.mob = live_boss(1900)

        self.sim.on_press = attack
        step = rotation.Step(rotation.XIAOYU, "heavy", hold=2)
        self.runner.weaken(self.f, self.mob, replace(PLAN, steps=(step,)))
        self.assertEqual(self.sim.down, [ord("W"), "left"])
        self.assertLess(self.sim.t, 0.3)
        self.assertFalse(self.sim.held)

    def test_protected_boss_has_no_counter(self):
        self.runner.watch = Mock()
        self.runner.watch.sample.side_effect = ["parry", None]
        self.sim.on_press = lambda key: (
            setattr(self, "mob", live_boss(1700)) if key == "right" else None
        )
        self.runner.weaken(self.f, self.mob, PLAN)
        self.assertEqual(self.sim.down, ["right"])
        self.runner.watch.close.assert_not_called()

    def test_already_catchable_never_attacks_on_reject(self):
        self.active = True
        self.f.locked = 0
        self.reject = 4
        self.mob = live_boss(1900)
        self.runner.throw = Mock()
        with self.assertRaisesRegex(catching.CaptureTimeout, "60 秒"):
            self.runner.capture_all(PLAN)
        self.runner.throw.assert_not_called()
        self.assertFalse(self.sim.down)

    def test_missing_hp_or_lost_target_stops(self):
        self.mob = replace(BOSS, max_hp=-1)
        with self.assertRaisesRegex(RuntimeError, "总血量"):
            self.runner.capture_all(PLAN)
        self.mob = replace(live_boss(4000), entity=95555)
        self.runner.weaken(self.f, live_boss(4000), PLAN)
        self.runner.throw.assert_not_called()
        self.assertEqual(self.sim.down, [])

    def test_same_species_elsewhere_or_nearby_boss(self):
        other = replace(SPOT, object_id=4511111)
        self.assertIsNone(replace(BOSS, obj=other.object_id).boss(100))
        self.assertIsNone(BOSS.boss(101))
        self.assertFalse(catching.matches(other, BOSS))
        self.assertTrue(catching.matches(SPOT, BOSS))
        self.assertEqual(
            catching.choose(other, self.runner.options, self.snapshot(), self.f, set()),
            (None, None),
        )
        self.assertEqual(catching.choose(SPOT, {}, self.snapshot(), self.f, set()), (None, None))
