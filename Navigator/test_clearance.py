import math
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as vk

import model
import routes
import tracker
import travel
from test_combat import state


class ClearanceTests(TestCase):
    def setUp(self):
        self.spot = next(
            s for s in model.spawn_groups().values() if 500001 in s.forms and len(s.forms) > 1
        )
        self.f = state()
        self.driver = Mock(spot=self.spot, pet=500001)
        self.frames = []

        def wait(predicate=lambda f: True, **kw):
            while self.frames:
                frame = self.frames.pop(0)
                if predicate(frame):
                    return frame
            raise RuntimeError(kw["msg"])

        self.driver.wait.side_effect = wait

    def scan(self, seq, mask=None, battle=False):
        s = self.spot
        self.frames.append(
            replace(
                self.f,
                seq=seq,
                in_battle=battle,
                groups={s.object_id: (s.group_id, mask or "0" * s.capacity, "C")},
            )
        )

    def test_remaining_evolution_after_exit_and_duplicate_cache(self):
        s = self.spot
        survivor = next(p for p in s.sites if p.pet != 500001)
        mask = ["0"] * s.capacity
        mask[survivor.slot] = "1"
        self.scan(10)
        self.scan(25, "".join(mask))
        for seq in (26, 37):
            self.scan(seq)
        with patch.object(tracker, "log"), patch.object(tracker, "Battle") as battle:
            tracker.fight_site(self.driver, [])
        self.assertEqual(battle.call_count, 2)
        self.assertFalse(self.frames)

    def test_fresh_zero_wins_over_battle_flag(self):
        self.scan(10)
        self.scan(11)
        self.scan(13, "?" * self.spot.capacity)
        self.scan(25, battle=True)
        self.assertEqual(tracker.remaining(self.driver), 0)
        self.assertFalse(self.frames)

    def test_unknown_skips_only_current_stop(self):
        self.driver.wait.side_effect = [self.f, tracker.SiteUnknown()]
        with patch.object(tracker, "log"), patch.object(tracker, "Battle"):
            self.assertFalse(tracker.fight_site(self.driver, []))

    def test_no_progress(self):
        for seq in (1, 13, 15, 25, 28, 37):
            self.scan(seq, "1" * self.spot.capacity)
        with (
            patch.object(tracker, "log"),
            patch.object(tracker, "Battle") as battle,
        ):
            self.assertFalse(tracker.fight_site(self.driver, []))
        self.assertEqual(battle.call_count, 3)

    def test_live_target_reacquisition_has_separate_attempt_budget(self):
        with (
            patch.object(tracker, "log"),
            patch.object(tracker, "Battle") as battle,
            patch.object(tracker, "remaining", side_effect=[3, 3, 3, 0]),
        ):
            battle.return_value.lock_failed = True
            self.assertTrue(tracker.fight_site(self.driver, []))
        self.assertEqual(battle.call_count, 4)

    def test_dismount_only_presses_t(self):
        driver = object.__new__(tracker.Driver)
        driver.spot = self.spot
        driver.pet = None
        mounted = replace(
            self.f,
            mount=2,
            groups={self.spot.object_id: (self.spot.group_id, "1" * self.spot.capacity, "L")},
        )
        events = []
        driver.key = lambda key: events.append(key)
        driver.pause = lambda delay: events.append(delay)
        driver.wait = Mock(side_effect=[mounted, replace(mounted, mount=0)])
        with patch.object(tracker, "Inputs") as inputs:
            inputs.return_value.press.side_effect = events.append
            travel.Travel(driver, Mock(), transit=True).dismount()
            inputs.assert_not_called()
        self.assertEqual(events, [ord("T")])

    def test_turn_around_before_moving(self):
        t = travel.Travel(self.driver, Mock())
        f = replace(self.f, forward=(0, 0, 1))
        goal = routes.Point(f.x, f.y, f.z - 6, False)

        def feedback(frame):
            angle = math.atan2(frame.forward[0], frame.forward[2]) + math.radians(
                self.driver.turn.call_args.args[0] * 0.12
            )
            return replace(frame, forward=(math.sin(angle), 0, math.cos(angle)))

        with patch.object(t, "keys") as keys, patch.object(t, "next", side_effect=feedback):
            aligned = t.align_route(f, goal)
            keys.assert_called_once_with()
        self.assertLessEqual(
            abs(math.degrees(math.remainder(travel.heading(aligned, goal), math.tau))), 10
        )
        self.assertLessEqual(self.driver.turn.call_count, 4)

    def test_unresponsive_camera_releases_movement(self):
        t = travel.Travel(self.driver, Mock())
        f = replace(self.f, forward=(0, 0, 1), locked=0)
        goal = routes.Point(f.x + 5, f.y, f.z, False)
        with (
            patch.object(t, "keys") as keys,
            patch.object(t, "next", return_value=f),
            self.assertRaisesRegex(RuntimeError, "镜头无法对准"),
        ):
            t.replay(routes.Route(1, [goal]), f)
        keys.assert_called_once_with()
        self.assertLessEqual(self.driver.turn.call_count, 15)

    def test_frog_excess_altitude(self):
        f = replace(self.f, x=-699.82, y=120.01, z=136.76, mount=2, forward=(0, 0, 1))
        goal = routes.Point(-702.53, 110.31, 138.28, True, True)
        t = travel.Travel(self.driver, Mock())
        with (
            patch.object(t, "keys") as keys,
            patch.object(t, "next", side_effect=RuntimeError("sample")),
            self.assertRaisesRegex(RuntimeError, "sample"),
        ):
            t.replay(routes.Route(1, [goal]), f)
        keys.assert_called_once_with({vk.VK_CONTROL})
        self.driver.turn.assert_not_called()
