"""Replay the shield phase without sending input to the game."""

from dataclasses import replace
import math
from unittest import TestCase
from unittest.mock import patch

import amalthea
import combat
import model
import rotation
from skill_book import Shot, decode
from skill_guard import Predictor, Watch
from test_combat import Sim, state


def sample(frame, distance=12., *, hero=101, ms=1000, ray=None, burst=False):
    skill, length, window = (40007208, 470, "101:221:D") if burst else (40007207, 1250, "182:433:D")
    s = decode(f"{ms},101,{hero},9000,1,-1,0,0,0,-1,0,101010,0"
               f"|88,500364,{skill},{frame},{length},0,,101,{distance},60,0,1:D,{window}")
    if not burst:
        s.shots = [Shot(i, 88, 500364, skill, 101, 0, 0, distance, "1:D") for i in (21, 22)]
    if ray is not None:
        angle = math.radians(-90 - ray)
        s.shots.append(Shot(23, 88, 500364, skill, 101, 9 * math.cos(angle), .5,
                            distance + 9 * math.sin(angle), "1:D"))
    return s


class TideTests(TestCase):
    def test_waves_rearm_after_loop_but_not_after_switch(self):
        p = Predictor()
        for idx, (frame, hero, expected) in enumerate([
                (650, 101, None), (675, 101, "dodge"), (677, 102, None),
                (874, 102, "dodge"), (1074, 102, "dodge"), (558, 102, None),
                (675, 102, "dodge")]):
            p.update(sample(frame, ms=1000 + idx * 40, hero=hero))
            self.assertEqual(p.sample(), expected)
            self.assertIsNone(p.sample())

    def test_early_wave_birth_after_skipped_frames(self):
        p = Predictor()
        p.update(sample(610, 3.5))
        p.update(sample(617, 3.5, ms=1099))
        self.assertIsNone(p.sample())
        current = sample(624, 3.6, ms=1226)
        current.shots.append(replace(current.shots[0], entity=99))
        p.update(current)
        self.assertEqual(p.sample(), "dodge")
        self.assertIn("水波", p.reason)

    def test_beam_contact_at_long_range_and_no_stopped_ray(self):
        p = Predictor()
        p.update(sample(325, 21, ray=8))
        self.assertIsNone(p.sample(dodge=False))
        self.assertEqual(p.sample(), "dodge")
        self.assertIn("旋转水柱", p.reason)
        p.update(sample(327, 21, ray=6, ms=1030))
        self.assertIsNone(p.sample())
        p.update(sample(490, 15, ray=5, ms=1070))
        self.assertIsNone(p.sample())

    def test_burst_before_frame_101_and_wrong_world_ignored(self):
        p = Predictor()
        s = sample(90, burst=True)
        for wrong in (replace(s, world=100), replace(s, battle=0),
                      replace(s, enemies=[replace(s.enemies[0], pet=500365)])):
            p.update(wrong)
            self.assertIsNone(p.sample())
        p.update(s)
        self.assertEqual(p.sample(), "dodge")
        self.assertIn("爆炸", p.reason)

    def test_rapid_dodges_request_a_ready_reserve_and_recover(self):
        f = state()
        relay = amalthea.DodgeRelay()
        for t in [1, 1.28, 1.6]:
            relay.dodged(101, t)
        f.entry_ready = {102: False, 103: True}
        self.assertIsNone(relay.choose(f, f.team[0], 1.7, False))
        self.assertEqual(relay.choose(f, f.team[0], 1.75, True).entity, 103)
        self.assertIsNone(relay.choose(f, f.team[0], 1.9, True))
        self.assertTrue(relay.exhausted(101, 2.6))
        self.assertIsNone(relay.choose(f, f.team[0], 2.8, True))
        self.assertIsNone(relay.pending)
        self.assertFalse(relay.exhausted(101, 2.8))

    def test_no_switch_to_dead_busy_or_unavailable_heroes(self):
        f = state()
        for reason in (dict(hp=0), dict(dodge=0), dict(switching=1)):
            f.team = (replace(f.team[0], dodge=0), replace(f.team[1], **reason))
            self.assertIsNone(amalthea.DodgeRelay().choose(f, f.team[0], 1, True))


class ShieldBattleTests(TestCase):
    def setUp(self):
        self.f = replace(state(), world=101, x=1344.2, y=171.3, z=1403.5, in_battle=True,
                         locked=0, forward=(0, 0, 1), top_page="pageMainCity")
        self.sim = Sim(self.f)
        self.sim.driver.spot = model.Spot(101, 500364, "阿玛尔蒂亚", "BOSS", 0, 1344.2,
                                          171.589, 1415.5, object_id=200409, group_id=114)
        self.b = combat.Battle(self.sim.driver, lambda _: None, replace(rotation.DEFAULT, defend=False), self.sim)
        self.watch = Watch.__new__(Watch)
        self.watch.predictor = Predictor()
        self.watch.last_defense = None
        self.watch.log = self.b.log
        self.b.shield_watch = self.watch
        self.b.observe = lambda: self.f
        self.enterContext(patch.object(combat.time, "monotonic", self.sim.monotonic))

    def play(self, *samples):
        sequence = iter(samples)
        def observe(now, f):
            s = next(sequence)
            if s is not None:
                self.watch.predictor.update(s)
            self.watch.ready = bool(s)
            self.watch.dodge = bool(rotation.active(f).dodge)
            self.watch.parry = True
            return s
        self.watch.observe = observe
        with self.assertRaises(combat.NewCombatant):
            self.b.poll()
        self.assertFalse(self.sim.held)
        self.assertIsNone(self.b.watch)

    def test_step_away_then_dodge_toward_center_and_no_lock_or_attack(self):
        self.f.z = 1412
        self.play(sample(560, 3.5), sample(630, 3.5, ms=1050), sample(126, burst=True))
        self.assertEqual(self.sim.down, [ord("S"), ord("W"), combat.vk.VK_LSHIFT])

    def test_switch_when_unavailable_then_recheck_before_dodging(self):
        self.f.team = (replace(self.f.team[0], dodge=0), *self.f.team[1:])
        self.play(sample(650), None, sample(675, hero=102, ms=1100), sample(126, burst=True))
        self.assertEqual(self.sim.down, [ord("2"), ord("W"), combat.vk.VK_LSHIFT])

    def test_protection_interrupt_releases_keys(self):
        def protect(f):
            if self.sim.held:
                raise RuntimeError("protected")
        self.f.z = 1412
        self.b.protect = protect
        with self.assertRaisesRegex(RuntimeError, "protected"):
            self.play(sample(560), sample(561, ms=1030))
        self.assertFalse(self.sim.held)
        self.assertIsNone(self.b.watch)

    def test_disabled_regular_defense_borrows_and_returns_the_travel_watch(self):
        self.b.driver.travel_watch = self.watch
        self.watch.close = lambda: self.fail("must not close the shared subscription")
        def engage():
            self.assertIs(self.b.shield_watch, self.watch)
            self.assertIsNone(self.b.watch)
            raise combat.NoTarget()
        self.b.engage = engage
        self.b.run()
        self.assertIsNone(self.b.shield_watch)

    def test_no_switch_spam_when_only_the_current_hero_recovers(self):
        self.f.team = (replace(self.f.team[0], dodge=0), *self.f.team[1:])
        def reject(key):
            if key == ord("2"):
                self.f.current = 101
                self.f.team = (replace(self.f.team[0], dodge=1), *self.f.team[1:])
        self.sim.on_press = reject
        self.play(sample(650), sample(653, ms=1040), sample(675, ms=1100), sample(126, burst=True))
        self.assertEqual(self.sim.down, [ord("2"), ord("W"), combat.vk.VK_LSHIFT])

    def test_stalled_cast_has_a_deadline_and_releases_inputs(self):
        self.f.z = 1412
        self.b.observe = lambda: (self.sim.sleep(76), self.f)[1]
        with self.assertRaisesRegex(RuntimeError, "75 秒"):
            self.play(sample(560), sample(560, ms=1030))
        self.assertFalse(self.sim.held)
        self.assertIsNone(self.b.watch)
