"""Offline replay of vertical navigation. No real inputs or game window."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as vk

import chests
import travel
from boss_avoid import Zone
from following import Path, XYZ, mix
from model import Frame, Spot
from safe_route import Flight


class VerticalNavigationTests(TestCase):
    def setUp(self):
        self.top = XYZ(315.368, 278.2, 328.686)
        self.bottom = XYZ(316.79, 130.28, 334.09)
        self.high = Frame(1, 100, self.top.x, self.top.y, self.top.z, 1920, 1080, "play",
                          mount=6, current=101, in_battle=False, top_page="pageMainCity",
                          forward=(0, 0, 1))
        self.off = replace(self.high, seq=2, mount=0, grounded=False)
        self.air = replace(self.off, seq=3, y=275)
        self.low = replace(self.air, seq=4, y=self.bottom.y, grounded=True)
        self.clock = 0.0
        self.events = []
        self.driver = Mock(spot=Spot(100, 500001, "目标", "w", 1, 316.79, 130.28, 334.09))
        self.driver.pause.side_effect = self.pause
        self.driver.key.side_effect = self.key
        self.enterContext(patch("travel.time.monotonic", side_effect=lambda: self.clock))
        self.enterContext(patch("travel.win32api.keybd_event", side_effect=AssertionError))

    def pause(self, seconds):
        self.clock += seconds

    def key(self, code):
        start = self.clock
        self.events.append((code, start))
        self.pause(0.105)
        return start

    def frames(self, *frames):
        stream = iter(frames)

        def wait(predicate=lambda f: True, *args, **kwargs):
            for f in stream:
                if isinstance(f, float):
                    self.pause(f)
                elif predicate(f):
                    return f
            raise RuntimeError("没有落地回执")

        self.driver.wait.side_effect = wait

    def mover(self, cls=travel.Travel):
        mover = cls(self.driver, Mock(), transit=True)
        mover.keys = Mock()
        mover.restore_ride = Mock(side_effect=AssertionError("不应重新上坐骑"))
        return mover

    def test_chest_three_replay_in_strict_and_cruise(self):
        points = [mix(self.top, self.bottom, i / 32) for i in range(33)]
        for strict in (True, False):
            for cls in (travel.Travel, chests.ChestTravel):
                with self.subTest(strict=strict, cls=cls):
                    self.events.clear()
                    mover = self.mover(cls)
                    mover.strict = strict
                    mover.flying = True
                    if cls is chests.ChestTravel:
                        # Chest flights follow the generated heights while mounted.
                        mover.auto_terrain = True
                        self.frames(*(replace(self.high, seq=i+2, x=p.x, y=p.y, z=p.z)
                                      for i,p in enumerate(points[1:])))
                        end = mover.follow_leg(self.high, mover.spot, Flight(points, False, edited=True))
                        self.assertTrue(end.mounted)
                        self.assertAlmostEqual(end.y, self.bottom.y, delta=1.1)
                        self.assertEqual(self.events, [])
                        continue
                    self.frames(self.high, self.off, self.air, replace(self.low, grounded=False),
                                self.low, replace(self.low, x=self.bottom.x, z=self.bottom.z))
                    end = mover.replay(Flight(points, False, edited=True), self.high)
                    self.assertTrue(end.grounded)
                    self.assertEqual([code for code, _ in self.events], [ord("T"), "left"])
                    self.assertAlmostEqual(self.events[1][1] - self.events[0][1], 0.85)

    def test_late_dismount_does_not_add_another_delay(self):
        self.frames(self.high, 0.9, self.off, self.air, self.low)
        self.assertIs(self.mover().route_plunge(self.high, self.bottom), self.low)
        self.assertAlmostEqual(self.events[1][1] - self.events[0][1], 1.005)

    def test_strict_transfer_mounts_without_extra_height(self):
        mover = self.mover()
        mover.strict = mover.departure = True
        foot = replace(self.high, mount=0, z=self.high.z - 20)
        mounted = replace(foot, mount=6, y=foot.y + 1)
        self.frames(foot)
        mover.restore_ride = Mock(return_value=mounted)
        mover.approach = Mock(return_value=mounted)
        mover.report = Mock()
        mover.navigate()
        mover.restore_ride.assert_called_once_with(foot, initial=True)
        mover.approach.assert_called_once_with(mounted, mover.spot, keep_mount=True)
        mover.keys.assert_not_called()

    def test_strict_chest_transfer_follows_route_without_extra_height(self):
        mover = self.mover(chests.ChestTravel)
        mover.strict = mover.departure = True
        mover.approach = Mock(return_value=self.high)
        mover.fly(self.high, self.driver.spot, ())
        mover.approach.assert_called_once_with(self.high, self.driver.spot, keep_mount=True)
        mover.keys.assert_called_once_with()

    def test_direct_vertical_descent_and_collapsed_cruise_point(self):
        bottom = XYZ(self.high.x, self.bottom.y, self.high.z)
        for strict in (False, True):
            mover = self.mover()
            mover.strict = strict
            self.events.clear()
            self.frames(self.high, self.off, self.air, self.low)
            mover.next = Mock()
            mover.next.side_effect = self.step_frames(self.high, self.low, self.low)
            self.assertIs(mover.approach(self.high, bottom, keep_mount=True), self.low)
            self.assertEqual([key for key, _ in self.events], [ord("T"), "left"])
        self.assertEqual(travel.cruise_path(Path([self.top, bottom]), self.top.y).drops, [(0, 0)])

    def step_frames(self, *frames):
        stream = iter(frames)

        def step(_):
            self.pause(0.4)
            return next(stream)

        return step

    def test_direct_climb_without_steering_or_boost(self):
        mover = self.mover()
        start = replace(self.high, y=self.bottom.y)
        mover.next = Mock(side_effect=self.step_frames(start, replace(start, y=215), self.high, self.high))
        self.assertIs(mover.approach(start, self.top, keep_mount=True), self.high)
        self.assertEqual([c.args for c in mover.keys.call_args_list if c.args], [({vk.VK_SPACE},)] * 2)
        self.driver.turn.assert_not_called()
        self.assertFalse(self.events)

    def test_no_attack_when_grounded_or_busy(self):
        for check in (self.low, replace(self.air, in_battle=True), replace(self.air, locked=2),
                      replace(self.air, capture_active=True), replace(self.air, grounded=None)):
            self.events.clear()
            self.frames(self.high, self.off, check, self.low)
            self.mover().route_plunge(self.high, self.bottom)
            self.assertEqual([key for key, _ in self.events], [ord("T")])

    def test_missing_landing_never_resumes_input(self):
        self.frames(self.high, self.off, self.air, replace(self.low, grounded=False))
        with self.assertRaisesRegex(RuntimeError, "没有落地回执"):
            self.mover().route_plunge(self.high, self.bottom)
        self.assertEqual([key for key, _ in self.events], [ord("T"), "left"])

    def test_no_drop_into_avoidance_zone_or_on_slope(self):
        mover = self.mover()
        mover.zones = (Zone(self.top.x, 150, self.top.z),)
        self.assertIsNone(mover.route_plunge(self.high, self.bottom))
        self.assertFalse(self.events)
        for y, z in ((100, 50), (20, 0), (100, 9)):
            points = [XYZ(0, 0, 0), XYZ(0, y, z)]
            self.assertFalse(Path(points[::-1]).drops)
            if z:
                self.assertFalse(Path(points).climbs)

    def test_climb_holds_only_space_then_moves_sideways(self):
        for strict in (True, False):
            mover = self.mover()
            mover.strict = strict
            start = replace(self.high, x=self.bottom.x, y=self.bottom.y, z=self.bottom.z, forward=(0, 0, -1))
            raised = replace(start, y=self.top.y)
            mover.next = Mock(side_effect=[replace(start, y=185), replace(start, y=222), raised, self.high])
            route = Flight([mix(self.bottom, self.top, i / 32) for i in range(33)], False)
            self.assertIs(mover.replay(route, start), self.high)
            self.assertEqual([c.args for c in mover.keys.call_args_list[:3]], [({vk.VK_SPACE},)] * 3)
            self.assertFalse(self.events)

    def test_climb_releases_space_on_stop(self):
        mover = self.mover()
        mover.next = Mock(side_effect=RuntimeError("Esc"))
        with self.assertRaisesRegex(RuntimeError, "Esc"):
            mover.vertical_climb(replace(self.high, y=100), self.top)
        mover.keys.assert_called_with()
