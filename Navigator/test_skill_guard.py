import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from skill_book import Shot, build, decode
from skill_capture import Feed
from skill_guard import DefenseAttempt, Predictor, Watch, response


def row(ms=1000, frame=86, damage="310012002:P", windows="74:119:P", target=90095, dist=3.21):
    return (
        f"{ms},100,90095,10807,1,-1,0,301004,7,-1,0,101010,0"
        f"|90891,500038,31001202,{frame},225,0,,{target},{dist},60,0,{damage},{windows}\n"
    )


class TestSkills(unittest.TestCase):
    def test_action_confirmation_requires_a_new_matching_cast(self):
        sample = replace(decode(row()), own_skill=123, own_frame=10)
        attempt = DefenseAttempt("right", 0, sample, 123)
        attempt.observe(replace(sample, ms=1050, own_frame=15))
        attempt.observe(replace(sample, ms=1100, own_frame=1, hero=99))
        attempt.observe(replace(sample, ms=1200, own_skill=124, hp=100))
        attempt.observe(replace(sample, ms=1500, own_frame=1))
        self.assertFalse(attempt.confirmed)
        self.assertTrue(attempt.hurt)
        attempt.observe(replace(sample, ms=1300, own_frame=1))
        self.assertTrue(attempt.confirmed)

    def setUp(self):
        self.guard = Predictor()

    def run_row(self, *args, **kwargs):
        self.guard.update(decode(row(*args, **kwargs)))
        return self.guard.sample()

    def projectiles(self, ms, *positions, world=100, hero=90095, owner=90891, skill=305030):
        shots = [Shot(entity, owner, 500038, skill, 0, x, 1, 0, "1:D") for entity, x in positions]
        frame = replace(decode(row(ms)), world=world, hero=hero, enemies=[], shots=shots)
        self.guard.update(frame)
        return self.guard.sample()

    def test_single_projectile_cannot_rearm_after_missing_samples_or_switch(self):
        self.assertIsNone(self.projectiles(1000, (11, 2.26)))
        self.assertEqual(self.projectiles(1040, (11, 1.86)), "dodge")
        self.assertIn("弹体 #11", self.guard.reason)
        self.assertIn("来源 #90891", self.guard.reason)
        self.assertIsNone(self.guard.sample())
        self.assertIsNone(self.projectiles(1080))
        for ms, hero in ((1120, 90095), (1600, 90095), (1800, 90096), (1840, 90096)):
            self.assertIsNone(self.projectiles(ms, (11, 1.1), hero=hero))
            self.assertIsNone(self.projectiles(ms + 40, (11, 0.8), hero=hero))

    def test_later_shot_from_same_cast_still_interrupts_recovery(self):
        # The first two are simultaneous. A third shot lands during the counter.
        self.assertIsNone(self.projectiles(1000, (11, 2.26), (12, 2.3), (13, 6.3)))
        self.assertEqual(self.projectiles(1040, (11, 1.86), (12, 1.9), (13, 5.9)), "dodge")
        self.assertIsNone(self.projectiles(1140, (13, 4.9)))
        self.assertIsNone(self.projectiles(1240, (12, 1.1), (13, 3.9)))
        self.assertIsNone(self.projectiles(1280, (12, 0.8), (13, 3.5)))
        self.assertEqual(self.projectiles(1380, (13, 2.5)), "dodge")
        self.assertIn("弹体 #13", self.guard.reason)
        self.assertIsNone(self.guard.sample())

    def test_projectile_identity_and_lifetime_are_scoped(self):
        for ms, changes in (
            (1000, {}),
            (1200, {"owner": 90892}),
            (1400, {"skill": 305063}),
            (1600, {"world": 101}),
            (100, {"world": 101}),  # New Lua time base.
            (6200, {"world": 101}),  # Enough time absent to reuse an entity ID.
        ):
            self.assertIsNone(self.projectiles(ms, (11, 2.26), **changes))
            self.assertEqual(self.projectiles(ms + 40, (11, 1.86), **changes), "dodge")

    def test_pending_projectile_only_counts_when_defense_is_requested(self):
        self.assertIsNone(self.projectiles(1000, (11, 2.26)))
        base = self.guard.previous
        # Battle can keep observing while the defense key is temporarily unavailable.
        self.guard.update(replace(base, ms=1040, shots=[replace(base.shots[0], x=1.86)]))
        self.assertTrue(self.guard.pending)
        self.assertIsNone(self.projectiles(1080))
        self.assertIsNone(self.projectiles(1120, (11, 1.1)))
        self.assertEqual(self.projectiles(1160, (11, 0.8)), "dodge")

    def test_charge(self):
        self.assertIsNone(self.run_row(900, 74, dist=6.2))
        self.assertEqual(self.run_row(1000, 86), "parry")
        self.assertIsNone(self.run_row(1040, 88))
        self.assertIsNone(self.run_row(1080, 1))
        self.assertEqual(self.run_row(1110, 84), "parry")

    def test_mushroom_charge_before_five_metre_gate(self):
        s = decode(row(frame=82, dist=8.5, windows="93:99:P"))
        m = replace(s.enemies[0], pet=500213, skill=32001101, total=150)
        self.guard.update(replace(s, enemies=[m]))
        self.assertEqual(self.guard.sample(), "parry")

    def test_homing_orb_waits_for_approach_then_dodges_before_contact(self):
        # First two observations are distant. Last two are from a missed orb.
        for ms, x, y, z, expected in (
            (14039459, -2.189, 2.116, 1.026, None),
            (14039493, -2.02, 2.044, 0.948, None),
            (14039530, -1.851, 1.972, 0.869, None),
            (14039560, -1.681, 1.9, 0.791, "dodge"),
        ):
            s = decode(
                row(ms, 90, "55080103:D", "").strip()
                + f"!93581,90891,500213,550801,90095,{x},{y},{z},55080103:D"
            )
            self.guard.update(s)
            self.assertEqual(self.guard.sample(), expected)

    def test_back_dodge_and_follow_up_confirmation(self):
        s = decode(row().replace(",101010,0|", ",101010,0,10101027,10101014,10101024|"))
        self.assertEqual(s.back_dodge_id, 10101024)
        for key, cast, expected in (
            (160, 10101024, True),
            (160, 10101048, True),
            ("right", 10101049, True),
            ("right", 10101024, False),
            (160, 10101049, False),
            ("right", 10101048, False),
        ):
            attempt = DefenseAttempt(key, 0, s, s.parry_id if key == "right" else s.dodge_id)
            attempt.observe(replace(s, ms=1100, own_skill=cast))
            self.assertEqual(attempt.confirmed, expected)

    def test_close_charge_and_line_of_fire(self):
        self.assertEqual(self.run_row(900, 74, dist=3.0), "parry")
        for ms, frame, expected in ((1000, 74, "dodge"), (1100, 90, None)):
            data = row(ms, frame, "30102201:D", "83:92:D+96:105:D", dist=6.7).replace(
                "31001202", "301022"
            )
            self.guard.update(decode(data))
            self.assertEqual(self.guard.sample(), expected)

    def test_seeds_skip_overlapping_start_then_dodge_again(self):
        s = decode(row(windows="128:221:D+115:221:D", damage="30503201:D"))
        for i, (frame, own_frame, dist, expected) in enumerate(
            (
                (104, 0, 2.6, "dodge"),
                (117, 8, 4.1, None),
                (128, 21, 4.8, None),
                (178, 69, 5.8, None),
                (182, 73, 5.8, "dodge"),
                (189, 2, 6.4, None),
                (223, 25, 6.5, None),
            )
        ):
            m = replace(
                s.enemies[0], pet=500024, skill=32001007, frame=frame, total=327, distance=dist
            )
            self.guard.update(
                replace(
                    s,
                    ms=s.ms + i * 100,
                    enemies=[m],
                    own_skill=10101048 if i else -1,
                    own_frame=own_frame,
                )
            )
            self.assertEqual(self.guard.sample(), expected)

    def test_rapid_direct_attack_and_separate_parries(self):
        self.assertEqual(self.run_row(900, 103, "1:D", "114:200:D"), "dodge")
        self.assertEqual(self.run_row(1000, 53, windows="63:67:P+102:106:P"), "parry")
        self.assertEqual(self.run_row(1100, 92, windows="63:67:P+102:106:P"), "parry")

    def test_replay_measured_fireball(self):
        # Relative positions from the first fireball. Damage registered at 1683495 ms.
        for ms, x, y, z in [(1683271, -0.8, 2.8, -1.3), (1683338, -0.7, 2.3, -1.0)]:
            s = decode(
                row(ms, 0).strip() + f"!90918,90891,500038,301004,90095,{x},{y},{z},30100301:D"
            )
            self.guard.update(s)
        self.assertEqual(self.guard.sample(), "dodge")

    def test_skip(self):
        self.assertIsNone(self.run_row(target=82))
        self.assertIsNone(self.run_row(dist=12))
        self.assertIsNone(self.run_row(damage="", windows=""))
        self.assertIsNone(self.run_row(damage="123:P+456:D", windows=""))
        self.assertIsNone(response("123:P+0:?"))
        self.assertEqual(self.run_row(windows=""), "parry")

    def test_mixed(self):
        self.assertEqual(self.run_row(damage="1:P+2:D", windows="90:100:D+140:170:P"), "dodge")
        self.assertEqual(
            self.run_row(1110, 134, damage="1:P+2:D", windows="90:100:D+140:170:P"), "parry"
        )

    def test_flying(self):
        def shot(ms, x, z=0, skill="11:D", target=0):
            s = decode(row(ms, 0).strip() + f"!11,90891,500038,301004,{target},{x},0,{z},{skill}")
            self.guard.update(s)
            return self.guard.sample()

        self.assertIsNone(shot(1000, 4))
        self.assertEqual(shot(1050, 3), "dodge")
        self.assertIsNone(shot(1100, 2))
        self.assertIsNone(shot(1500, 2))
        self.assertIsNone(shot(1550, 3))
        self.assertIsNone(shot(1600, 2, target=22))
        self.assertIsNone(shot(1650, 1, skill=""))
        self.assertIsNone(shot(2000, 4, 5))
        self.assertIsNone(shot(2050, 3, 5))

    def test_travel_parries_only_inbound_shots_after_combat_and_deduplicates(self):
        for flag in ("11:D", "11:P", ""):
            guard = Predictor()
            for ms, x in ((1000, 4), (1050, 3)):
                s = decode(row(ms).strip() + f"!11,90891,500038,301004,90095,{x},1,0,{flag}")
                guard.update(replace(s, battle=False, enemies=[]))
            self.assertEqual(guard.sample(travelling=True, shots_only=True), "parry")
            self.assertIsNone(guard.sample(travelling=True, shots_only=True))
        self.guard.update(decode(row(frame=92)))
        self.assertIsNone(self.guard.sample(travelling=True, shots_only=True))
        self.assertEqual(self.guard.sample(travelling=True), "parry")

    def test_travel_dodges_when_block_is_unavailable(self):
        for ms, x in ((1000, 4), (1050, 3)):
            self.guard.update(decode(row(ms).strip() + f"!11,90891,500038,301004,0,{x},1,0,11:P"))
        self.assertEqual(self.guard.sample(travelling=True, shots_only=True, parry=False), "dodge")

    def test_rapid_reacquisition_uses_only_the_new_defense_output(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "mods").mkdir()
            first, second = Feed(root), Feed(root)
            first.start(capture=False)
            first.close()
            second.start(capture=False)
            self.assertNotEqual(first.file, second.file)
            self.assertEqual(second.control.read_text().split(), ['defense', second.token])
            second.close()

    def test_feed(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "mods").mkdir()
            feed = Feed(root)
            with patch("skill_guard.Feed", return_value=feed):
                watch = Watch(lambda _: None)
                self.assertRaises(ValueError, Feed(root).start)
                feed.file.parent.mkdir(parents=True)
                feed.file.write_text(row(), encoding="utf8")
                f = SimpleNamespace(world=100, current=34, in_battle=True, motion_ms=1000)
                # Windows file timestamps can lead the wall clock slightly.
                now = feed.file.stat().st_mtime + 0.01
                with patch("skill_guard.time.time", return_value=now):
                    watch.observe(0, f)
                    self.assertIsNone(watch.sample(0))
                    f.current = 90095
                    f.motion_ms = 2000
                    watch.observe(0, f)
                    self.assertIsNone(watch.sample(0))
                    f.motion_ms = 1010
                    watch.observe(0, f)
                    self.assertEqual(watch.sample(0), "parry")
                watch.close()
                self.assertFalse(feed.control.exists())

    def test_book(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            log = root / "session-test.log"
            log.write_text(row() + row(1030, 88), encoding="utf8")
            log.with_suffix(".tracks").write_text(
                "500038/31001202;InjectToTargetBehaviorV2,74,119,P\n", encoding="utf8"
            )
            record = build(root)["500038/31001202"]
            self.assertEqual(record["casts"], 1)
            self.assertEqual(record["timeline"][0]["info"], "P")
            self.assertEqual(record["windows"], ["74:119:P"])
