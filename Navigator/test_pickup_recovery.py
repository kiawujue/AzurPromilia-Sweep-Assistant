"""Exercise walking off an object without touching the live session or input."""
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import airpath
import chests
import eggs
from test_combat import state


class PickupRecoveryTests(TestCase):
    def setUp(self):
        self.top = replace(state(), world=101, mode="play", top_page="pageMainCity",
                           x=0, y=101.1, z=0, forward=(0, 0, 1), mount=0,
                           grounded=True, walk_enabled=True, locked=0, in_battle=False,
                           foot_sweep=True, surface_nav=True, motion_ms=1000)
        self.box = chests.Chest(101, 5, "ChestEnemies", 0, 100, 0)
        self.egg = eggs.Egg(101, 5, "EggRare", 0, 100, 0)
        self.mover = Mock(zones=())
        self.aim = Mock()
        self.now = 0
        self.enterContext(patch.object(chests.time, "monotonic", side_effect=lambda: self.now))
        self.enterContext(patch.object(airpath.route_preview, "write"))
        self.enterContext(patch.object(airpath.Passage, "close"))

    def start(self, pickup):
        recovery = chests.FootRecovery(pickup, ())
        self.sample = chests.Sample(1000, 0, {5:pickup.box}, set())
        self.now = 0
        recovery.step(self.mover, self.top, self.sample, self.aim)
        self.now = .6
        recovery.step(self.mover, self.top, self.sample, self.aim)
        self.assertEqual(recovery.probe.kind, "PICKUP")
        return recovery

    def reply(self, r, y=100):
        data = f"{r.probe.token} GLIDE DIRECT 3|0 101.1 0|0 {y} 2.55|0 100 1.15"
        return replace(self.top, airpath=data)

    def test_walk_out_then_back_and_cancel_on_prompt(self):
        for pickup in (chests.PickupInput(self.box, 1), eggs.EggInput(self.egg, 1)):
            r = self.start(pickup)
            self.mover.reset_mock()
            r.step(self.mover, self.reply(r), self.sample, self.aim)
            self.assertIn(call({ord("W")}), self.mover.keys.call_args_list)
            side = replace(self.top, z=2.55, y=100)
            self.now = 1
            r.step(self.mover, side, self.sample, self.aim)
            r.step(self.mover, side, self.sample, self.aim)
            self.assertIn(call({ord("S")}), self.mover.keys.call_args_list)
            self.mover.reset_mock()
            r.step(self.mover, side, replace(self.sample, ready=5), self.aim)
            self.assertIsNone(r.path)
            self.mover.keys.assert_called_once_with()
            self.mover.d.key.assert_not_called()

    def test_reject_wrong_floor_or_stale_position(self):
        r = self.start(chests.PickupInput(self.box, 1))
        for f in (self.reply(r, 99), replace(self.reply(r), x=1)):
            with self.assertRaises(airpath.QueryError):
                r.probe.check(f)
        self.assertIsNone(r.probe.check(self.top))

    def test_stop_when_battle_or_target_disappears(self):
        for f, removed in ((replace(self.top, in_battle=True), False), (self.top, True)):
            r = self.start(eggs.EggInput(self.egg, 1))
            if removed:
                self.sample.active.clear()
            r.step(self.mover, f, self.sample, self.aim)
            self.assertIsNone(r.probe)
            self.mover.d.pause.assert_not_called()

    def test_timeout_even_if_character_moves(self):
        r = self.start(eggs.EggInput(self.egg, 1))
        self.now = 12
        with self.assertRaises(chests.PickupStalled):
            r.step(self.mover, replace(self.top, x=.5), self.sample, self.aim)
        self.assertIsNone(r.probe)

    def test_three_stalled_sides_are_bounded(self):
        r = self.start(chests.PickupInput(self.box, 1))
        for i in range(3):
            via = r.probe.points[1]
            end = chests.XYZ(via.x/2, 100, via.z/2)
            r.probe.check = Mock(return_value=("DIRECT", (r.probe.points[0], via, end)))
            r.step(self.mover, self.top, self.sample, self.aim)
            self.now += 1.2
            if i < 2:
                r.step(self.mover, self.top, self.sample, self.aim)
                self.assertNotIn(via, r.probe.points)
            else:
                with self.assertRaises(chests.PickupStalled):
                    r.step(self.mover, self.top, self.sample, self.aim)
        self.assertEqual(r.attempts, 3)
