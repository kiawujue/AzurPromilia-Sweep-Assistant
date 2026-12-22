"""Map gesture tests with fake frames and no foreground input."""

import math
from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as vk

import model
import tracker
from test_demo import SPOT, opened


class MapDragTests(TestCase):
    def test_extra_icons_are_only_obstacles(self):
        data = (
            "21\nP\t100\t0\t0\t0\t1920\t1080\tmap\n"
            "M\t101\t0\t0\nICON\t1200\t600\nICON\t-10\t7\n"
            "N\t1010001\t1\t1\t0\t0\t0\t123\t456\t测试\nEND\t100"
        )
        frame = model.parse(data)
        self.assertEqual(frame.map_icons, [(1200, 600)])
        self.assertEqual(list(frame.nodes), [1010001])
        self.assertFalse(model.parse(data.replace("map", "play")).map_icons)

    def test_extreme_pan_stays_inside_and_avoids_all_pins(self):
        f = opened()
        for dx in (-1018, 0, 1018):
            for dy in (-583, 583):
                f.map_icons = [tracker.drag_start(f, dx, dy)]
                x, y = tracker.drag_start(f, dx, dy)
                self.assertTrue(0.14 * f.width < x < 0.86 * f.width)
                self.assertTrue(0.15 * f.height < y < 0.82 * f.height)
                self.assertTrue(0 < x + dx < f.width and 0 < y + dy < f.height)
                for pin in [*f.map_icons, (960, 540), (1050, 420)]:
                    self.assertGreater(math.dist((x, y), pin), 55)

    def test_speed_retry_and_cancel_release(self):
        f = opened()
        d = object.__new__(tracker.Driver)
        d.guard = Mock()
        d.pause = Mock()
        d.move = Mock()
        with (
            patch.object(tracker.api, "mouse_event") as mouse,
            patch.object(tracker.time, "sleep") as sleep,
        ):
            first = d.drag(f, -1018, 583)
            d.guard.assert_called()
            self.assertLessEqual(sleep.call_count, 24)
            self.assertLess(
                sum(c.args[0] for c in sleep.call_args_list + d.pause.call_args_list), 0.8
            )
            second = d.drag(f, -1018, 583, previous=first)
            self.assertGreater(math.dist(first, second), 100)
            d.pause.assert_any_call(0.32)
            d.move.side_effect = [None, RuntimeError("stopped")]
            with self.assertRaisesRegex(RuntimeError, "stopped"):
                d.drag(f, -1018, 583)
            self.assertEqual(mouse.call_args.args[0], vk.MOUSEEVENTF_LEFTUP)

    def test_stall_retries_before_zoom(self):
        f = opened()
        n = f.nodes[1000013]
        side = replace(f, nodes=f.nodes | {n.id: replace(n, screen=(1720, 420))})
        d = object.__new__(tracker.Driver)
        d.open_map = Mock(return_value=side)
        d.pause = Mock()
        d.settled = Mock(side_effect=[side, side, RuntimeError("retried")])
        d.drag = Mock(return_value=(620, 340))
        d.click = Mock()
        d.zoom = Mock()
        with patch.object(tracker, "log"), self.assertRaisesRegex(RuntimeError, "retried"):
            d.transfer_from_map(SPOT, side, n.id)
        self.assertEqual(d.drag.call_count, 2)
        self.assertEqual(d.drag.call_args.kwargs["previous"], (620, 340))
        d.click.assert_not_called()
        d.zoom.assert_not_called()
