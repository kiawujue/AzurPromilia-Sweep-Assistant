from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import win32con as vk
from PySide6.QtWidgets import QApplication

import app
import model
import tracker
from test_demo import opened
from travel import Travel, flight_keys


class StatusTests(TestCase):
    def setUp(self):
        self.groups = model.spawn_groups()
        self.fire = next(s for s in self.groups.values() if s.object_id == 4500143)
        self.frame = model.parse(
            "1\nP\t100\t460\t107\t-181\t1920\t1080\tplay\n"
            "G\t4500143\t5407\t111\tL\nGROUPS\t100\t1\nEND\t100"
        )

    def test_count_by_member_index(self):
        self.assertEqual(model.alive(self.fire, self.frame), 3)
        self.assertEqual(model.alive(self.fire, self.frame, 500005), 2)
        self.assertEqual(model.alive(self.fire, self.frame, 500006), 1)
        self.frame.groups[4500143] = (5407, "100", "C")
        self.assertEqual(model.alive(self.fire, self.frame, 500005), 0)
        self.assertEqual(model.alive(self.fire, self.frame), 1)
        self.assertTrue(model.unavailable(self.fire, self.frame, 500005))
        self.assertFalse(model.unavailable(self.fire, self.frame, 500006))

    def test_unknown_not_zero(self):
        for changes in (
            {"world": 101},
            {"groups_ready": False},
            {"groups": {}},
            {"groups": {4500143: (5408, "111", "C")}},
            {"groups": {4500143: (5407, "1?0", "C")}},
            {"groups": {4500143: (5407, "11", "C")}},
        ):
            self.assertIsNone(model.alive(self.fire, replace(self.frame, **changes)))
        self.assertEqual(model.alive(self.fire, replace(self.frame, mode="map")), 3)
        self.frame.groups[4500143] = (5407, "000", "C")
        self.assertEqual(model.alive(self.fire, self.frame), 0)

    def test_live_ui(self):
        q = QApplication.instance() or QApplication([])
        self.frame.nodes = opened().nodes
        with (
            patch.object(app, "read", return_value=self.frame) as reader,
            patch.object(app, "game_pid", return_value=1),
        ):
            ui = app.App()
            ui.search.setText("火灵仔")
            self.assertEqual(ui.places.rowCount(), 1)
            self.assertEqual(ui.places.item(0, 1).text(), "2")
            self.assertEqual(ui.places.item(0, 2).text(), "已刷满")
            self.frame.groups[4500143] = (5407, "100", "C")
            ui.poll()
            self.assertEqual(ui.places.item(0, 1).text(), "2")
            self.assertEqual(ui.places.item(0, 2).text(), "未刷新")
            self.assertIn("#cb4139", ui.tiles[ui.pet][1].text())
            self.assertTrue(ui.sweep_hint.text())
            reader.return_value = replace(self.frame, world=101)
            ui.poll()
            self.assertEqual(ui.places.item(0, 2).text(), "未刷新")
            self.assertIn("上次记录", ui.status_line.text())
            ui.choose_world(101)
            ui.search.setText("迅狼")
            self.assertFalse(ui.ids)
            ui.close()
            q.processEvents()

    def test_conditional_pool(self):
        s = next(s for s in self.groups.values() if 500039 in s.forms)
        self.assertTrue(s.conditional)
        self.assertTrue(model.unavailable(s, self.frame))
        self.frame.groups[s.object_id] = (s.group_id, "1" * s.capacity, "L")
        self.assertFalse(model.unavailable(s, self.frame))
        self.frame.groups[s.object_id] = (s.group_id + 1, "1" * s.capacity, "L")
        self.assertIsNone(model.alive(s, self.frame))

    def test_pitch_and_vertical_controls(self):
        f = replace(self.frame, forward=(0, 0, 1), mount=2)
        self.assertEqual(flight_keys(f, replace(f, y=f.y - 15), {87}), {vk.VK_CONTROL})
        self.assertEqual(flight_keys(f, replace(f, y=f.y + 15), {87}), {vk.VK_SPACE})
        level = replace(f, z=f.z + 20)
        self.assertIn(
            vk.VK_CONTROL, flight_keys(replace(f, forward=(0, 0.7, 0.71)), level, {87}, exact=True)
        )
        self.assertIn(
            vk.VK_SPACE, flight_keys(replace(f, forward=(0, -0.7, 0.71)), level, {87}, exact=True)
        )

    def test_single_approach(self):
        p = model.singles(self.fire)[1]
        start = replace(self.frame, x=p.x, y=p.y, z=p.z - 4, forward=(0, 0, 1), mount=0)
        end = replace(start, z=p.z - 1)
        t = Travel(Mock(spot=p), Mock())
        with (
            patch.object(t, "next", side_effect=[start, start, end, end]),
            patch.object(t, "keys"),
            patch.object(t, "sprint") as sprint,
            patch("travel.time.monotonic", side_effect=range(100)),
        ):
            self.assertEqual(t.approach(start, p), end)
            self.assertEqual(sprint.call_count, 2)

    def test_height_before_dismount(self):
        f = replace(self.frame, mount=2, forward=(0, 0, 1))
        high = replace(f, y=f.y + 30)
        driver = Mock(spot=self.fire)
        t = Travel(driver, Mock())
        landed = replace(f, mount=0)
        with (
            patch.object(t, "next", side_effect=[high, f, landed, landed]),
            patch.object(t, "keys") as keys,
            patch.object(t, "dismount", return_value=landed) as dismount,
            patch("travel.time.monotonic", side_effect=range(100)),
        ):
            self.assertEqual(t.approach(high, self.fire), landed)
            keys.assert_any_call({vk.VK_CONTROL})
            dismount.assert_called_once()

    def test_drag_hold_and_release(self):
        d = object.__new__(tracker.Driver)
        d.guard = Mock()
        events = []
        d.pause = lambda seconds: events.append(seconds)
        d.move = lambda *args: events.append("move")
        with (
            patch.object(
                tracker.api, "mouse_event", side_effect=lambda key, *args: events.append(key)
            ),
            patch.object(tracker.time, "sleep"),
        ):
            d.drag(opened(), -614, 194)
        down = events.index(vk.MOUSEEVENTF_LEFTDOWN)
        d.guard.assert_called()
        self.assertAlmostEqual(events[down + 1], 0.14)
        self.assertEqual(events[down + 2], "move")
        self.assertIn(vk.MOUSEEVENTF_LEFTUP, events)
