import re
import unittest
from dataclasses import replace
from unittest.mock import Mock, call, patch

import win32con as vk
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from chart import Chart, normalized, terrain
from icons import PORTRAITS, portrait, transfer_icon
from model import (
    BASE,
    BOSSES,
    BOSS_MAP_PINS,
    DAILY_BOSSES,
    MAPS,
    Frame,
    Node,
    Spot,
    daily_heads,
    nearest,
    spawn_groups,
    waypoints,
)
from region_bosses import REGION_BOSSES
from routes import Point, Route, append_sample
from tracker import candidates
from travel import MotionWatch, MountUnavailable, Travel


class MapTests(unittest.TestCase):
    def test_boss_route_uses_one_full_portrait_and_clickable_number(self):
        app = QApplication.instance() or QApplication([])
        chart = Chart()
        self.addCleanup(chart.close)
        chart.setAttribute(Qt.WA_DontShowOnScreen)
        chart.resize(640, 640)
        chart.show()
        picked = []
        chart.picked.connect(picked.append)
        daily = daily_heads(100, "10001219,9105,500820,-81.53,227.38,297.73")
        with patch.dict(DAILY_BOSSES, {100: daily}):
            for boss, color in ((REGION_BOSSES[1001003], "#ff7560"),
                                (REGION_BOSSES[-201079], "#ffb627"), (daily[0], "#ffffff")):
                spot = Spot(100, boss.pet, boss.name, "日常BOSS" if boss in daily else "固定", 1,
                            boss.x, boss.y, boss.z, object_id=boss.object_id, group_id=boss.group_id)
                chart.pet = boss.pet
                chart.spots = chart.route = [spot]
                chart.selected = spot
                chart.center_on(spot)
                app.processEvents()
                with patch("chart.portrait") as small:
                    image = chart.grab().toImage()
                    small.assert_not_called()
                (center, radius), = [(p, r) for p, r, b in chart.boss_hits if b == boss]
                pin = center + QPointF(0, radius - 2)
                self.assertEqual(image.pixelColor((pin * image.devicePixelRatio()).toPoint()).name(), color)
                self.assertEqual(chart.hover, [(center, 0)])
                (number, index), = chart.numbers
                self.assertEqual(index, 0)
                picked.clear()
                for point in (center, number):
                    QTest.mouseClick(chart, Qt.LeftButton, pos=point.toPoint())
                self.assertEqual(picked, [0, 0])

    def test_boss_preview_and_selection(self):
        q = QApplication.instance() or QApplication([])
        chart = Chart()
        chart.setAttribute(Qt.WA_DontShowOnScreen)
        chart.resize(640, 640)
        chart.show()
        self.assertFalse(hasattr(chart, "boss_requested"))
        self.assertFalse(chart.boss_icon.isNull())
        for world, count in [(100, 15), (101, 12)]:
            chart.set_world(world)
            q.processEvents()
            chart.grab()
            ids = {b.id for b in REGION_BOSSES.values() if b.world == world}
            self.assertEqual(len(chart.boss_hits), count)
            self.assertEqual({boss.id for _, _, boss in chart.boss_hits}, ids)
            for center, _, boss in chart.boss_hits:
                hint = chart.boss_hint(center)
                self.assertIn(boss.name, hint)
                self.assertEqual("可传送" in hint, boss.id in BOSS_MAP_PINS)
                QTest.mouseClick(chart, Qt.RightButton, pos=center.toPoint())
                self.assertIsNone(chart.press)
        chart.close()
        lua = (BASE / "kibo.navigator/reader.lua").read_text("utf8")
        line = next(row for row in lua.splitlines() if row.startswith("local bosses="))
        self.assertEqual(set(map(int, re.findall(r"\d+", line))), set(BOSSES))

    def test_region_radius_and_landing_marker_follow_terrain(self):
        q = QApplication.instance() or QApplication([])
        chart = Chart()
        chart.setAttribute(Qt.WA_DontShowOnScreen)
        chart.resize(640, 640)
        chart.show()
        q.processEvents()
        for ident in (1001002, 1011002):
            boss = REGION_BOSSES[ident]
            chart.set_world(boss.world)
            landing = Node(ident, 0, boss.x + 50, boss.y, boss.z, boss.name)
            chart.transfers = {1: landing, 2: landing}
            chart.avoid_boss = False
            chart.center_on(boss)
            base = chart.grab().toImage()
            chart.avoid_boss = True
            overlay = chart.grab().toImage()
            box = chart.bounds()
            pin = box.topLeft() + normalized(boss.world, boss.x, boss.z) * box.width()
            sample = (pin + QPointF(0, 8)).toPoint()
            self.assertNotEqual(overlay.pixel(sample), base.pixel(sample))
            outside = (pin + QPointF(0, 20 * box.width() / MAPS[boss.world][3])).toPoint()
            self.assertEqual(overlay.pixel(outside), base.pixel(outside))
            self.assertEqual(len(chart.landing_hits), 1)
            marker, _ = chart.landing_hits[0]
            self.assertEqual(
                marker, box.topLeft() + normalized(boss.world, landing.x, landing.z) * box.width()
            )
            self.assertIn("传送落点", chart.boss_hint(marker))
            self.assertIn("50.0 米", chart.boss_hint(marker))
            self.assertIn("绕行半径", chart.boss_hint(pin))
        chart.set_profile(True)
        chart.grab()
        self.assertFalse(chart.landing_hits)
        self.assertFalse(chart.boss_hits)
        chart.close()

    def test_boss_ignores_unlock(self):
        for b in BOSSES.values():
            f = Frame(
                1,
                b.world,
                0,
                0,
                0,
                1920,
                1080,
                "map",
                scene=b.world,
                nodes=dict(waypoints()[b.world]),
            )
            n = Node(b.id, 0, b.x, b.y, b.z, b.name, False, (700, 380))
            f.nodes[b.id] = n
            self.assertEqual(nearest(b, f.nodes), candidates(f, b, b.id))
            f.nodes[b.id] = replace(n, unlocked=True)
            self.assertEqual(nearest(b, f.nodes), candidates(f, b, b.id))

    def test_world_scale(self):
        nodes = waypoints()
        anchors = (BASE / "validation/map-anchors.txt").read_text("utf8").splitlines()
        self.assertEqual(len(anchors), 14)
        for row in anchors:
            node, x, y = re.search(r"pin (\d+) vector3 \{ ([-\d.]+), ([-\d.]+),", row).groups()
            n = nodes[100][int(node)]
            pt = normalized(100, n.x, n.z)
            self.assertAlmostEqual((pt.x() - 0.5) * 8192, float(x), delta=0.002)
            self.assertAlmostEqual((0.5 - pt.y()) * 8192, float(y), delta=0.002)
        self.assertEqual(normalized(101, 600, 600), QPointF(0.5, 0.5))
        for w in [100, 101]:
            image = terrain(w)[-1]
            self.assertEqual((image.width(), image.height()), (4096, 4096))
            for n in nodes[w].values():
                pt = normalized(w, n.x, n.z)
                self.assertTrue(0 < pt.x() < 1 and 0 < pt.y() < 1)

    def test_art(self):
        self.assertEqual(len(set(PORTRAITS.values())), 211)
        self.assertEqual(PORTRAITS[500004], 3)
        for pet in {p for s in spawn_groups().values() for p in s.forms}:
            self.assertFalse(portrait(pet).isNull(), pet)
        for simple in (True, False):
            self.assertEqual(transfer_icon(simple).width(), 72)
        self.assertNotEqual(transfer_icon(True), transfer_icon(False))

    def test_zoom_and_reset(self):
        q = QApplication.instance() or QApplication([])
        chart = Chart()
        chart.setAttribute(Qt.WA_DontShowOnScreen)
        chart.resize(700, 700)
        pin = normalized(100, 200, -300)

        def pos():
            b = chart.bounds()
            return b.topLeft() + pin * b.width()

        point = pos()
        chart.scale_at(point, 3)
        self.assertLess((pos() - point).manhattanLength(), 0.01)
        chart.set_world(101)
        self.assertEqual(chart.zoom, 1)
        self.assertEqual(chart.pan, QPointF())
        chart.close()
        q.processEvents()


class RemountTests(unittest.TestCase):
    def setUp(self):
        self.ride = Frame(10, 100, 1, 3, 10, 1920, 1080, "play", mount=1, forward=(0, 0, 1))
        self.foot = replace(self.ride, mount=0, grounded=True, mount_controls=True, mount_permission="ready", in_battle=False)
        self.air = replace(self.ride, mount=6)
        self.end = Point(1, 3, 120, False)
        self.t = Travel(Mock(), Mock())

    def test_permission_requested_only_after_controls_ready_and_removed_on_success(self):
        import route_preview
        from tempfile import TemporaryDirectory
        from pathlib import Path
        from model import parse

        idle = replace(self.foot, motion_ms=1234, current=23, mount_permission="idle")
        self.assertFalse(self.t.ready_to_mount(idle))
        self.t.d.mount_mode = "repeat"
        with TemporaryDirectory() as folder, patch.object(route_preview, "FOLDER", Path(folder)):
            file = Path(folder) / "mount.request"
            tokens = []
            def stream():
                for state in (replace(idle, mount_controls=False), idle):
                    self.assertFalse(file.exists())
                    yield state
                for i in range(3):
                    token, *meta = file.read_text().split()
                    self.assertEqual(meta, ["100", "23", "1234"])
                    tokens.append(token)
                    parsed = parse("1\nP\t100\t0\t0\t0\t1920\t1080\tplay\n"
                                   f"MOUNT_PERMISSION\tready\t{token}\nEND\t100")
                    yield replace(idle, grounded=i == 0, mount_permission=parsed.mount_permission,
                                  mount_request=parsed.mount_request)
                yield self.air
            with patch.object(self.t, "next", side_effect=stream()), patch.object(self.t, "keys") as keys:
                self.assertIs(self.t.mount(idle), self.air)
                self.assertEqual(keys.call_args_list.count(call({vk.VK_SPACE})), 3)
            self.assertEqual(len(set(tokens)), 1)
            self.assertFalse(file.exists())

    def test_rejected_mount_request_cannot_trigger_space_or_repeat(self):
        import route_preview
        from tempfile import TemporaryDirectory
        from pathlib import Path
        idle = replace(self.foot, motion_ms=1234, current=23, mount_permission="idle")
        with TemporaryDirectory() as folder, patch.object(route_preview, "FOLDER", Path(folder)):
            file = Path(folder) / "mount.request"
            def stream():
                yield idle
                yield replace(idle, mount_permission="ready", mount_request="b"*32)
                yield replace(idle, mount_permission="denied", mount_request=file.read_text().split()[0])
            with (patch.object(self.t, "next", side_effect=stream()), patch.object(self.t, "keys") as keys,
                  self.assertRaises(MountUnavailable)):
                self.t.mount(idle)
            self.assertNotIn(call({vk.VK_SPACE}), keys.call_args_list)
            self.assertFalse(file.exists())

    def test_remount_only_after_confirmed_loss(self):
        with (
            patch.object(self.t, "next", side_effect=[self.foot, self.foot, self.foot, self.air]),
            patch.object(self.t, "keys") as keys,
        ):
            self.assertEqual(self.t.restore_ride(self.foot, self.end), self.air)
            self.assertEqual(keys.call_args_list.count(call({vk.VK_SPACE})), 1)

    def test_lua_mount_transition_to_six(self):
        pending = replace(self.foot, mount=-1, seq=11)
        air = replace(self.air, seq=12)
        self.t.d.wait.side_effect = [pending, air]
        with patch.object(self.t, "keys") as release:
            self.assertEqual(self.t.next(self.foot), air)
            release.assert_called_once_with()
        ready = self.t.d.wait.call_args.args[0]
        self.assertFalse(ready(pending))
        self.assertTrue(ready(air))

    def test_switching_ride_status_does_not_summon_again(self):
        self.t.transit = True
        target = replace(self.air, z=self.end.z)
        with (
            patch.object(self.t, "next", side_effect=[self.ride, self.air, target, target]),
            patch.object(self.t, "restore_ride") as summon,
            patch.object(self.t, "keys") as keys,
            patch("travel.time.monotonic", side_effect=range(20)),
        ):
            self.assertEqual(self.t.approach(self.air, self.end, keep_mount=True), target)
        summon.assert_not_called()
        keys.assert_any_call({ord("W"), vk.VK_SPACE})

    def test_hold_stops_on_first_air_frame(self):
        events = []
        self.t.d.pause.side_effect = events.append
        with (
            patch.object(self.t, "keys", side_effect=lambda keys=(): events.append(set(keys))),
            patch.object(self.t, "next", side_effect=[self.foot, self.air]),
        ):
            self.assertEqual(self.t.mount(self.foot), self.air)
        self.assertEqual(events, [set(), {vk.VK_SPACE}, set()])
        self.t.d.release_inputs.assert_called_once()

    def test_repeat_space_stops_on_mount_or_combat(self):
        self.t.d.mount_mode = "repeat"
        for last in (self.air, replace(self.foot, in_battle=True)):
            with (
                patch.object(self.t, "next", side_effect=[self.foot, self.foot, last]),
                patch.object(self.t, "keys") as keys,
            ):
                self.assertEqual(self.t.mount(self.foot), last)
                self.assertEqual(self.t.mount(last), last)
                self.assertEqual(keys.call_args_list, [call()] + [call({vk.VK_SPACE}), call()] * 2 + [call()])

    def test_repeat_taps_twice_then_holds_third_press_until_mounted(self):
        self.t.d.mount_mode = "repeat"
        airborne = replace(self.foot, grounded=False, mount_controls=False)
        with (
            patch.object(self.t, "next", side_effect=[self.foot] + [airborne] * 4 + [self.air]),
            patch.object(self.t, "keys") as keys,
        ):
            self.assertEqual(self.t.mount(self.foot), self.air)
        self.assertEqual(keys.call_args_list, [call()] + [call({vk.VK_SPACE}), call()] * 3)
        self.assertEqual(self.t.d.pause.call_args_list, [call(0.06), call(0.09)] * 2)

    def test_both_modes_release_direction_before_reading_ground_and_pressing_space(self):
        for mode in ("repeat", "hold"):
            self.t.d.mount_mode = mode
            self.t.held = {ord("W"), ord("A"), vk.VK_SHIFT}
            events = []

            def keys(values=()):
                self.t.held = set(values)
                events.append(set(values))

            def read(f):
                if len(events) == 1:
                    self.assertFalse(self.t.held)
                    return self.foot
                return self.air

            with patch.object(self.t, "keys", side_effect=keys), patch.object(self.t, "next", side_effect=read):
                self.assertEqual(self.t.mount(self.foot), self.air)
            self.assertEqual(events[:2], [set(), {vk.VK_SPACE}])
            self.assertFalse(self.t.held)

    def test_non_flying_ride_aborts_immediately_and_releases_space(self):
        with (
            patch.object(self.t, "next", side_effect=[self.foot, self.ride]),
            patch.object(self.t, "keys") as keys,
        ):
            with self.assertRaisesRegex(RuntimeError, "请使用全程飞行类坐骑"):
                self.t.mount(self.foot)
            self.assertEqual(keys.call_args_list, [call(), call({vk.VK_SPACE}), call()])

    def test_airborne_jump_keeps_hold_past_ground_check(self):
        jump = replace(self.foot, grounded=False, seq=11)
        with (
            patch.object(self.t, "next", side_effect=[self.foot, jump, replace(jump, seq=12), self.air]),
            patch.object(self.t, "keys") as keys,
            patch("travel.time.monotonic", side_effect=[0, 0, 0, 1.6, 2.4]),
        ):
            self.assertEqual(self.t.mount(self.foot), self.air)
        self.assertEqual(keys.call_args_list, [call(), call({vk.VK_SPACE}), call()])
        self.t.d.pause.assert_not_called()

    def test_interrupted_hold_restarts_timer(self):
        self.t.d.interrupted = 0
        steps = iter([self.foot, self.foot, replace(self.foot, grounded=False), self.foot, self.air])

        def move(f):
            # Simulate losing focus during the hold, then falling before control returns.
            if self.t.next.call_count == 2:
                self.t.d.interrupted = 1
            return next(steps)

        with (
            patch.object(self.t, "next", side_effect=move),
            patch.object(self.t, "keys") as keys,
            patch("travel.time.monotonic", side_effect=[0, 0, 0, 6, 6, 6]),
        ):
            self.assertEqual(self.t.mount(self.foot), self.air)
        self.assertEqual(keys.call_args_list, [
            call(), call({vk.VK_SPACE}), call(), call({vk.VK_SPACE}), call()
        ])

    def test_waits_for_landing_and_control_after_knockdown(self):
        frames = [
            replace(self.foot, grounded=None), replace(self.foot, grounded=False),
            replace(self.foot, mount_controls=None), replace(self.foot, mount_controls=False),
            replace(self.foot, walk_enabled=False), self.foot, self.air,
        ]
        for mode in ("hold", "repeat"):
            self.t.d.mount_mode = mode
            with patch.object(self.t, "next", side_effect=frames) as read, patch.object(self.t, "keys") as keys:
                presses = []
                keys.side_effect = lambda values=(): presses.append(read.call_count) if values else None
                self.assertEqual(self.t.mount(self.foot), self.air)
                self.assertEqual(presses, [6])

    def test_no_ground_confirmation_never_sends_space(self):
        from travel import RetrySegment
        with (
            patch.object(self.t, "next", return_value=replace(self.foot, grounded=None)),
            patch.object(self.t, "keys") as keys,
            patch("travel.time.monotonic", side_effect=[0, 11]),
            self.assertRaises(RetrySegment),
        ):
            self.t.mount(self.foot)
        self.assertNotIn(call({vk.VK_SPACE}), keys.call_args_list)

    def test_waits_for_game_permission_even_when_grounded_after_t(self):
        for mode in ("hold", "repeat"):
            self.t.d.mount_mode = mode
            denied = [replace(self.foot, mount_permission=k)
                      for k in ("transition", "cooldown", "", "denied", "scene", "unavailable")]
            with (patch.object(self.t, "next", side_effect=[*denied, self.foot, self.air]) as read,
                  patch.object(self.t, "keys") as keys):
                presses = []
                keys.side_effect = lambda values=(): presses.append(read.call_count) if values else None
                self.assertEqual(self.t.mount(self.foot), self.air)
                self.assertEqual(presses, [len(denied)+1])

    def test_missing_lua_permission_times_out_without_inputs(self):
        with (patch.object(self.t, "next", return_value=replace(self.foot, mount_permission="")),
              patch.object(self.t, "keys") as keys,
              patch("travel.time.monotonic", side_effect=[0, 11]),
              self.assertRaises(MountUnavailable)):
            self.t.mount(self.foot)
        self.assertFalse(any(c.args for c in keys.call_args_list))

    def test_repeat_stops_before_second_tap_if_permission_was_lost(self):
        self.t.d.mount_mode = "repeat"
        gap = replace(self.foot, grounded=False, mount_permission="cooldown")
        with (patch.object(self.t, "next", side_effect=[self.foot, gap, self.air]),
              patch.object(self.t, "keys") as keys):
            self.assertIs(self.t.mount(self.foot), self.air)
            self.assertEqual(keys.call_args_list.count(call({vk.VK_SPACE})), 1)

    def test_mount_permission_does_not_leak_across_frames(self):
        from model import parse
        for status in ("ready", "cooldown", "", "1", "transition", "ready\tbad"):
            f = parse("1\nP\t100\t0\t0\t0\t1920\t1080\tplay\nGROUND\t1\nCONTROL\t1\n"
                      "V\t0\t0\t1\t0\t1\nMOUNT_PERMISSION\t" + status + "\nEND\t100")
            self.assertEqual(self.t.ready_to_mount(f), status == "ready")

    def test_ground_ready_after_blocked_jump_still_walks_before_retry(self):
        self.t.d.mount_mode = "repeat"
        start = replace(self.foot, surface_nav=True, foot_sweep=True, walk_enabled=True)
        blocked = replace(start, grounded=False, mount_permission="space")
        moved = replace(start, z=start.z+3.1)
        log = []
        def walk(f, failed):
            self.assertEqual(f, start)
            self.assertEqual(len(failed), 1)
            log.append("walk")
            return moved, True
        with (patch.object(self.t, "next", side_effect=[
                start, blocked, blocked, blocked, start, start, start, moved, self.air]),
              patch.object(self.t, "walk_clear_of_mount_obstacle", side_effect=walk),
              patch.object(self.t, "keys", side_effect=lambda k=(): log.extend(k))):
            self.assertIs(self.t.mount(start), self.air)
        self.assertEqual(log, [vk.VK_SPACE, "walk", vk.VK_SPACE])
        self.t.d.key.assert_not_called()

    def test_failed_hold_requires_new_position_even_with_ready_flag(self):
        start = replace(self.foot, surface_nav=True, foot_sweep=True, walk_enabled=True)
        self.t.d.mount_mode = "hold"
        with (patch.object(self.t, "next", return_value=start),
              patch.object(self.t, "walk_clear_of_mount_obstacle", return_value=(start, False)) as walk,
              patch.object(self.t, "keys") as keys, patch("travel.MOUNT_GROUND_CHECK", 0),
              patch.object(self.t, "summon", wraps=self.t.summon) as summon,
              self.assertRaises(MountUnavailable)):
            self.t.mount(start)
        self.assertEqual(walk.call_count, 2)
        summon.assert_called_once()
        self.assertEqual(keys.call_args_list.count(call({vk.VK_SPACE})), 1)
        self.t.d.key.assert_not_called()

    def test_mount_after_release_cancels_walk_and_second_press(self):
        start = replace(self.foot, surface_nav=True, foot_sweep=True, walk_enabled=True)
        self.t.d.mount_mode = "hold"
        with (patch.object(self.t, "next", side_effect=[start, start, self.air]),
              patch.object(self.t, "walk_clear_of_mount_obstacle") as walk,
              patch.object(self.t, "keys") as keys, patch("travel.MOUNT_GROUND_CHECK", 0)):
            self.assertIs(self.t.mount(start), self.air)
        walk.assert_not_called()
        self.assertEqual(keys.call_args_list.count(call({vk.VK_SPACE})), 1)
        self.t.d.key.assert_not_called()

    def test_transfer_waits_then_holds_without_tapping_again(self):
        self.t.d.mount_ready_at = 0.85
        with (
            patch.object(self.t, "next", side_effect=[self.foot, self.foot, self.air]),
            patch.object(self.t, "keys") as keys,
            patch("travel.time.monotonic", side_effect=[0, 0.85, 0.85, 0.85, 2.75]),
        ):
            self.assertEqual(self.t.mount(self.foot), self.air)
        self.assertEqual(keys.call_args_list, [call(), call({vk.VK_SPACE}), call()])
        self.t.d.pause.assert_called_once_with(0.85)
        self.assertNotIn("mount_ready_at", vars(self.t.d))

    def test_hold_timeout(self):
        with (
            patch.object(self.t, "next", return_value=self.foot),
            patch.object(self.t, "keys") as keys,
            patch("travel.time.monotonic", side_effect=[0, 0, 0, 0.5, 1.1, 1.6, 2.4, 3.0]),
        ):
            self.assertEqual(self.t.mount(self.foot), self.foot)
            self.assertEqual(keys.call_args_list, [call(), call({vk.VK_SPACE}), call()])

    def test_stop_while_holding_space(self):
        self.t.next = Mock(side_effect=[self.foot, RuntimeError("Esc")])
        with patch.object(self.t, "keys") as keys, self.assertRaisesRegex(RuntimeError, "Esc"):
            self.t.mount(self.foot)
        self.assertEqual(keys.call_args_list, [call(), call({vk.VK_SPACE}), call()])

    def test_no_unwanted_space(self):
        with (
            patch.object(self.t, "next", return_value=self.air),
            patch.object(self.t, "keys") as keys,
        ):
            self.t.restore_ride(self.air, self.end)
            for status in (1, 2, 3, 4, 5, 7):
                with self.assertRaisesRegex(RuntimeError, "请使用全程飞行类坐骑"):
                    self.t.restore_ride(replace(self.air, mount=status), self.end)
            self.t.restore_ride(self.foot, replace(self.end, z=10))
            self.t.restore_ride(self.foot, self.end)
            self.assertNotIn(call({vk.VK_SPACE}), keys.call_args_list)

    def test_approach_recovers_and_dismounts_once(self):
        near = replace(self.air, z=119)
        done = replace(near, mount=0)
        with (
            patch.object(
                self.t,
                "next",
                side_effect=[self.foot, self.foot, self.foot, self.foot, self.air, near, done, done],
            ),
            patch.object(self.t, "keys") as keys,
            patch.object(self.t, "dismount", return_value=done) as end,
            patch("travel.time.monotonic", side_effect=range(50)),
        ):
            self.assertEqual(self.t.approach(self.air, self.end), done)
            self.assertEqual(keys.call_args_list.count(call({vk.VK_SPACE})), 1)
            end.assert_called_once()

    def test_short_flat_replay_does_not_force_takeoff(self):
        first = Point(1, 3, 10, True, True)
        pts = [replace(first, flying=False)]
        append_sample(pts, first)
        self.assertEqual(pts, [first])
        path = Route(1000001, [first, replace(first, z=18), Point(1, 3, 20, False, False)])
        landing = replace(self.air, z=18)
        done = replace(self.foot, z=20)
        with (
            patch.object(
                self.t,
                "next",
                side_effect=[self.ride, landing, done, done],
            ),
            patch.object(self.t, "keys") as keys,
            patch.object(self.t, "dismount", return_value=replace(landing, mount=0)) as end,
        ):
            self.assertEqual(self.t.replay(path, self.air), done)
            self.assertNotIn(call({vk.VK_SPACE}), keys.call_args_list)
            end.assert_not_called()

    def test_ground_miss_retries_quickly_in_place_in_both_modes(self):
        for mode, presses in (("hold", 1), ("repeat", 3)):
            now = 0.0
            times = []
            self.t.d.mount_mode = mode
            self.t.held = {ord("W"), vk.VK_SHIFT}

            def advance(seconds):
                nonlocal now
                now += seconds

            def keys(values=()):
                if values:
                    self.assertEqual(set(values), {vk.VK_SPACE})
                    self.assertFalse(self.t.held)
                    times.append(now)
                self.t.held = set(values)

            def read(previous):
                advance(0.05)
                frame = self.air if len(times) == presses * 2 else self.foot
                return replace(frame, seq=previous.seq + 1)

            self.t.d.pause.side_effect = advance
            with (
                self.subTest(mode=mode),
                patch.object(self.t, "keys", side_effect=keys),
                patch.object(self.t, "next", side_effect=read),
                patch("travel.time.monotonic", side_effect=lambda: now),
            ):
                self.assertTrue(self.t.restore_ride(self.foot, self.end, initial=True).mounted)
            self.assertEqual(len(times), presses * 2)
            self.assertGreaterEqual(times[presses] - times[presses - 1], 0.9)
            self.assertLess(times[presses] - times[presses - 1], 1.25)
            self.assertFalse(self.t.held)

    def test_retry_waits_for_landing_and_control_after_missed_hold(self):
        ready = replace(self.foot, seq=11)
        missed = replace(ready, seq=12)
        down = replace(missed, seq=13, mount_controls=False, walk_enabled=False)
        falling = replace(down, seq=14, grounded=False)
        recovered = replace(ready, seq=16)
        frames = [ready, missed, down, falling, replace(down, seq=15), recovered, self.air]
        with (
            patch.object(self.t, "next", side_effect=frames) as read,
            patch.object(self.t, "keys") as keys,
            patch("travel.time.monotonic", side_effect=[0, 0, 0, 0, 0.95, 1, 1, 1.1, 1.1]),
        ):
            events = []
            keys.side_effect = lambda values=(): events.append((read.call_count, values)) if values else None
            self.assertEqual(self.t.restore_ride(self.foot, initial=True), self.air)
        self.assertEqual(events, [(1, {vk.VK_SPACE}), (6, {vk.VK_SPACE})])

    def test_battle_during_neutral_recheck_cancels_retry(self):
        hit = replace(self.foot, seq=11, in_battle=True)
        with (
            patch.object(self.t, "keys") as keys,
            patch.object(self.t, "mount", return_value=self.foot) as mount,
            patch.object(self.t, "next", side_effect=[hit]),
        ):
            self.assertIs(self.t.restore_ride(self.foot, self.end, initial=True), hit)
        mount.assert_called_once()
        self.assertTrue(all(not c.args for c in keys.call_args_list))

    def test_interrupted_recheck_stays_still_without_second_mount(self):
        with (
            patch.object(self.t, "keys") as keys,
            patch.object(self.t, "mount", return_value=self.foot) as mount,
            patch.object(self.t, "next", side_effect=[self.foot, RuntimeError("Esc")]),
            self.assertRaisesRegex(RuntimeError, "Esc"),
        ):
            self.t.restore_ride(self.foot, self.end, initial=True)
        self.assertTrue(all(not c.args for c in keys.call_args_list))
        mount.assert_called_once()

    def test_delayed_mount_on_second_neutral_frame(self):
        with (
            patch.object(self.t, "keys") as keys,
            patch.object(self.t, "mount", return_value=self.foot) as summon,
            patch.object(self.t, "next", side_effect=[self.foot, self.air]),
        ):
            self.assertEqual(self.t.restore_ride(self.foot, self.end, initial=True), self.air)
        summon.assert_called_once()
        self.assertEqual(keys.call_args_list[-1], call())

    def test_speed_uses_three_axes_and_mount_state(self):
        watch = MotionWatch()
        self.assertFalse(watch.slow(self.foot, 0))
        self.assertFalse(watch.slow(self.foot, 1))
        self.assertTrue(watch.slow(replace(self.foot, z=10.6), 1.3))
        self.assertFalse(watch.slow(self.air, 3))
        self.assertFalse(watch.slow(replace(self.air, y=8), 4.5))

    def test_walk_jumps_twice_and_releases_on_cancel(self):
        watch = MotionWatch()
        with (
            patch.object(self.t, "keys", side_effect=lambda v=(): setattr(self.t, "held", set(v))) as keys,
            patch.object(self.t, "next", side_effect=[self.foot, replace(self.foot, z=11)]),
        ):
            self.t.recover_slow(self.foot, self.end, watch)
            w = ord("W")
            self.assertEqual(keys.call_args_list.count(call({w, vk.VK_SPACE})), 2)
            self.assertFalse(self.t.held)
            self.t.d.pause.side_effect = RuntimeError("Esc")
            with self.assertRaisesRegex(RuntimeError, "Esc"):
                self.t.recover_slow(self.foot, self.end, watch)
            self.assertEqual(keys.call_args_list[-1], call())
            with self.assertRaisesRegex(RuntimeError, "连续移动"):
                self.t.recover_slow(self.foot, self.end, watch)

    def test_riding_recovery_climbs_and_delays_descent(self):
        raised = replace(self.air, y=self.air.y + 4, motion_ms=200)
        clear = replace(raised, z=self.air.z + 2, motion_ms=400)
        for f in (self.air, self.ride):
            watch = MotionWatch()
            with (
                patch.object(self.t, "keys") as keys,
                patch.object(self.t, "restore_ride", return_value=self.air) as launch,
                patch.object(self.t, "next", side_effect=[raised, clear]),
            ):
                self.assertEqual(
                    self.t.recover_slow(replace(f, motion_ms=0), self.end, watch), clear
                )
                launch.assert_not_called()
                self.assertEqual(
                    keys.call_args_list,
                    [call(), call({ord("W"), vk.VK_SPACE}), call({ord("W"), vk.VK_SPACE}), call()],
                )
            down = {ord("W"), vk.VK_CONTROL}
            self.assertEqual(watch.steer(clear, down.copy()), {ord("W")})
            self.assertEqual(watch.steer(replace(clear, z=18), down.copy()), down)

    def test_transfer_and_replay_current_leg_once(self):
        goal = Spot(100, 1, "目标", "w", 1, 1, 3, 120)
        d = Mock(spot=goal)
        d.wait.return_value = self.foot
        mover = Travel(d, Mock(), transit=True)
        mover.navigate = Mock(side_effect=MountUnavailable())
        mover.lift_off = Mock(return_value=self.air)
        mover.replay = Mock(return_value=self.air)
        mover.report = Mock()
        route = Route(42, [Point(1, 3, 45, True), Point(6, 4, 77, True), self.end])
        with patch("model.transfer_nodes", return_value={42: Node(42, 0, 1, 3, 45, "节点")}):
            mover.run(route)
            d.transfer.assert_called_once_with(goal, self.foot, 42)
            replay = mover.replay.call_args.args[0]
            self.assertEqual([p.z for p in replay.points], [10, 45, 77, 120])
            d.transfer.reset_mock()
            mover.lift_off.side_effect = MountUnavailable()
            with self.assertRaises(MountUnavailable):
                mover.run(route)
            d.transfer.assert_called_once()

    def test_single_retry_can_succeed(self):
        with (
            patch.object(self.t, "keys") as keys,
            patch.object(self.t, "next", return_value=self.foot),
            patch.object(self.t, "mount", side_effect=[self.foot, self.air]) as mount,
        ):
            self.assertEqual(self.t.restore_ride(self.foot, self.end, initial=True), self.air)
        self.assertEqual(mount.call_count, 2)
        self.t.d.pause.assert_not_called()
        self.assertTrue(all(not c.args for c in keys.call_args_list))

    def test_late_success_on_first_neutral_frame(self):
        with (
            patch.object(self.t, "keys"),
            patch.object(self.t, "next", return_value=self.air),
            patch.object(self.t, "mount", return_value=self.foot) as mount,
        ):
            self.assertEqual(self.t.restore_ride(self.foot, self.end, initial=True), self.air)
        mount.assert_called_once()
        self.t.d.pause.assert_not_called()

    def test_failed_mount_is_bounded(self):
        with (
            patch.object(self.t, "next", return_value=self.foot),
            patch.object(self.t, "mount", return_value=self.foot) as mount,
            self.assertRaisesRegex(MountUnavailable, "原地重试"),
        ):
            self.t.restore_ride(self.foot, self.end)
        self.assertEqual(mount.call_count, 2)
        self.t.d.pause.assert_not_called()
