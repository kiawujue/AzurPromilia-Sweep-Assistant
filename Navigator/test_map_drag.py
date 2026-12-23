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


@patch.object(tracker, "log")
class TransferClickTests(TestCase):
    def setUp(self):
        self.d = object.__new__(tracker.Driver)
        self.d.guard = Mock()
        self.d.pause = Mock()
        self.d.move = Mock()
        self.boss = model.BOSSES[1001005]
        self.panel = replace(opened(), top_page="pageBigMap", selected=self.boss.id,
                             detail=True, button=(1669, 1004))
        x, y, z = model.BOSS_LANDINGS[self.boss.id]
        self.pad = replace(self.panel, mode="play", top_page="pageMainCity", x=x, y=y, z=z)
        self.busy = replace(self.panel, mode="busy", top_page="")
        self.inputs = Mock()
        self.clock = 0

    def arrival(self, frames):
        def advance(_):
            self.clock += 0.5

        samples = [replace(f, seq=i) for i, f in enumerate(frames, self.panel.seq + 1)]
        with (
            patch.object(tracker.time, "monotonic", side_effect=lambda: self.clock),
            patch.object(tracker.time, "sleep", side_effect=advance),
            patch.object(tracker, "Inputs", return_value=self.inputs),
            patch.object(tracker, "read", side_effect=samples),
        ):
            return self.d.wait_for_arrival(self.boss, opened(), self.boss, self.panel.seq,
                                           panel=self.panel)

    def test_unchanged_boss_panel_retries_once_then_lands(self, _):
        landed = self.arrival([self.panel] * 5 + [self.busy] + [self.pad] * 3)
        self.assertEqual(landed.x, self.pad.x)
        self.inputs.press.assert_called_once_with("left")
        self.inputs.clear.assert_called_once()

    def test_persistent_panel_stops_after_one_retry(self, _):
        with self.assertRaisesRegex(RuntimeError, "两次"):
            self.arrival([self.panel] * 12)
        self.inputs.press.assert_called_once_with("left")
        self.assertLess(self.clock, 6)

    def test_loading_or_changed_panel_disarms_retry(self, _):
        for change in (self.busy, replace(self.panel, selected=1001004),
                       replace(self.panel, button=None), replace(self.panel, scene=101),
                       replace(self.panel, top_page="pageDialog"), replace(self.panel, detail=False),
                       replace(self.panel, button=(1540, 955))):
            with self.subTest(frame=change.seq):
                self.arrival([self.panel, change] + [self.panel] * 6 + [self.pad] * 3)
                self.d.move.assert_not_called()
                self.inputs.press.assert_not_called()

    def test_loading_during_hover_cancels_mouse_down(self, _):
        self.arrival([self.panel] * 4 + [self.busy] + [self.pad] * 3)
        self.d.move.assert_called()
        self.inputs.press.assert_not_called()


@patch.object(tracker, "log")
class MapIconTests(TestCase):
    def setUp(self):
        self.d = object.__new__(tracker.Driver)
        self.d.move = Mock()
        self.d.pause = Mock()
        self.node = replace(model.transfer_nodes(100)[1001005], screen=(997, 430))
        self.page = replace(opened(), top_page="pageBigMap", nodes={self.node.id: self.node})
        self.detail = replace(self.page, selected=self.node.id, detail=True, button=(1669, 1004))
        self.inputs = Mock()
        self.clock = 0

    def select(self, frames, hovered=None):
        def advance(after):
            self.clock += 0.5
            return replace(next(frames), seq=after + 1)

        frames = iter(frames)
        self.d.wait = advance
        with (
            patch.object(tracker.time, "monotonic", side_effect=lambda: self.clock),
            patch.object(tracker, "read", return_value=hovered or self.page),
            patch.object(tracker, "Inputs", return_value=self.inputs),
        ):
            return self.d.select_map_icon(self.page, self.node)

    def test_retries_missing_icon_click_and_confirms_detail(self, _):
        result = self.select([self.page] * 3 + [self.detail])
        self.assertEqual(result.selected, self.node.id)
        self.assertEqual(self.inputs.press.call_count, 2)

    def test_missing_detail_after_retry_never_clicks_transfer(self, _):
        with self.assertRaisesRegex(RuntimeError, "已选 #0"):
            self.select([self.page] * 12)
        self.assertEqual(self.inputs.press.call_count, 2)
        self.assertTrue(all(c.args[1:] == self.node.screen for c in self.d.move.call_args_list))

    @patch.object(tracker.background, "enabled", True)
    def test_background_recreates_pointer_then_checks_late_panel_before_retry(self, _):
        self.d.focus_game = Mock()
        with patch.object(tracker.background, "channel", held=set()):
            result = self.select([self.page] * 3 + [self.detail])
        self.assertEqual(result.selected, self.node.id)
        self.d.focus_game.assert_called_once()
        self.inputs.press.assert_called_once_with("left")

    @patch.object(tracker.background, "enabled", True)
    def test_background_rechecks_target_after_reset_then_retries_once(self, _):
        self.d.focus_game = Mock()
        with patch.object(tracker.background, "channel", held=set()):
            result = self.select([self.page] * 4 + [self.detail])
        self.assertEqual(result.selected, self.node.id)
        self.d.focus_game.assert_called_once()
        self.assertEqual(self.inputs.press.call_count, 2)

    def test_panel_appears_during_hover(self, _):
        self.select([self.page] * 3 + [self.detail], hovered=self.detail)
        self.inputs.press.assert_called_once_with("left")

    def test_no_retry_on_changed_or_pending_selection(self, _):
        for page in (replace(self.detail, button=None), replace(self.detail, selected=1001004),
                     replace(self.page, nodes={}), replace(self.page, top_page="pageDialog"),
                     replace(self.page, nodes={self.node.id: replace(self.node, screen=(800, 430))})):
            self.inputs.reset_mock()
            self.clock = 0
            self.select([page] * 6 + [self.detail])
            self.inputs.press.assert_called_once_with("left")
