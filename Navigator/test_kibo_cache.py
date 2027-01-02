"""Offline transition and map-preview tests. The automation keeps the raw frame."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication

import app
import model
from kibo_cache import KiboCache
from records import History


class KiboCacheTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = model.spawn_groups()

    def setUp(self):
        self.cache = KiboCache(self.catalog)
        self.f = model.Frame(
            1,
            100,
            1,
            1,
            1,
            1920,
            1080,
            "play",
            groups_ready=True,
            groups={4500143: (5407, "111", "L"), 4500030: (5156, "10", "C")},
            rarities={4500143: "022"},
            nodes=model.waypoints()[100],
        )

    def test_native_markers_fill_display_only_and_never_guess_mixed_forms(self):
        text = (
            "13\nP\t100\t0\t0\t0\t1920\t1080\tplay\n"
            "MARKER\t100\t4500229\t5260\t1\t5\n"
            "MARKER\t100\t4500229\nMARKER\t101\t4500030\n"
            "G\t4500143\t5407\t111\tC\nGROUPS\t100\t1\t9\nEND\t100"
        )
        frame = model.parse(text)
        self.assertEqual(frame.markers, {4500229: (5260, 1, 5)})
        spot = next(s for s in self.catalog.values() if s.world == 100 and s.object_id == 4500229)
        self.cache.observe(frame)
        self.assertEqual(self.cache.catalogue_rarity(spot, 500147), "闪光星彩")
        self.assertEqual(self.cache.catalogue_rarity(spot, 500148), "未知")
        self.assertNotIn(4500229, self.cache.current.groups)
        self.assertNotIn(4500229, self.cache.by_world[100].rarities)
        self.cache.observe(replace(frame, markers={4500229: None}))
        self.cache.observe(replace(frame, markers={}))
        self.assertEqual(self.cache.catalogue_rarity(spot, 500147), "闪光星彩")
        self.assertFalse(self.cache.current.markers)

    def test_unknown_special_survives_refresh_until_local_confirmation(self):
        obj = 4500117
        spot = next(s for s in self.catalog.values() if s.world == 100 and s.object_id == obj)
        remote = replace(self.f, groups={obj: (5182, "111", "C")}, rarities={obj: "000"})
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "refresh.json"
            history = History(path)
            for frame in (replace(remote, markers={obj: None}), remote):
                self.cache.observe(frame)
                history.observe(frame)
                self.assertEqual(self.cache.catalogue_rarity(spot, None), "特殊")
            cache = KiboCache(self.catalog, History(path))
            self.assertEqual(cache.catalogue_rarity(spot, None), "特殊")
            cache.observe(replace(remote, groups={obj: (5182, "111", "L")}))
            self.assertEqual(cache.catalogue_rarity(spot, None), "普通")
            self.assertNotIn(obj, cache.display[100].markers)

    def test_daily_conditional_marker_remains_on_overview_after_next_warp(self):
        from types import SimpleNamespace
        import route_book, route_overview, tasks, catch_rules
        items = [[0, tasks.SPECIAL, 0, catch_rules.task_cards()]]
        for world, obj, gid, mask in [(100, 4500146, 5036, "1"), (101, 6500461, 6111, "111")]:
            f = replace(self.f, world=world, groups={obj: (gid, mask, "C")},
                        rarities={obj: "0"*len(mask)}, markers={obj: None}, nodes={})
            self.cache.observe(f)
            self.cache.observe(replace(f, seq=13, markers={}))
            self.assertNotIn(obj, self.cache.by_world[world].markers)
            subset = {k:s for k,s in self.catalog.items() if s.world == world and s.object_id == obj}
            book, pools = route_book.prepare(subset, f, worlds=[world])
            host = SimpleNamespace(kibo=self.cache, catalog=subset, book=book, pools=pools)
            legs = route_overview.special_legs(host, items, world, mixed=True)
            self.assertEqual([leg.stop.ident for leg in legs], [obj])
            self.assertEqual(legs[0].stop.point.group_id, gid)
            self.assertIsNotNone(legs[0].node)
            self.cache.observe(replace(f, seq=25, markers={}, groups={obj: (gid, mask, "L")}))
            self.assertFalse(route_overview.special_legs(host, items, world, mixed=True))

    def test_group_snapshot_must_start_after_the_action_to_be_fresh(self):
        text = "13\nP\t100\t0\t0\t0\t1920\t1080\tplay\nG\t4500143\t5407\t111\tC\n"
        text += "GROUPS\t100\t1\t9\nEND\t100"
        frame = model.parse(text)
        self.assertTrue(frame.refreshed_after(8))
        self.assertFalse(frame.refreshed_after(9))
        self.assertFalse(frame.refreshed_after(12))
        self.assertFalse(replace(frame, seq=20).refreshed_after(14))
        self.assertTrue(replace(frame, seq=25, group_start=21).refreshed_after(14))
        with self.assertRaisesRegex(ValueError, "采样帧"):
            model.parse(text.replace("\t9\n", "\t14\n"))

    def test_missing_rows_do_not_replace_cached_groups_or_fake_refreshes(self):
        self.cache.observe(self.f)
        for bad in (
            None,
            replace(self.f, mode="map"),
            replace(self.f, mode="busy"),
            replace(self.f, scene=101),
            replace(self.f, groups_ready=False),
            replace(self.f, groups={}),
            replace(self.f, groups={4500143: (5407, "0?0", "C")}),
            replace(self.f, groups={4500143: (5407, "00", "C")}),
        ):
            self.cache.observe(bad)
            self.assertFalse(self.cache.is_current(100))
            self.assertEqual(self.cache.by_world[100].groups, self.f.groups)
        self.f.groups.pop(4500143)
        self.cache.observe(self.f)
        self.assertFalse(self.cache.is_current(100, 4500143))
        self.assertTrue(self.cache.is_current(100, 4500030))
        self.assertNotIn(4500143, self.cache.current.groups)
        self.assertEqual(self.cache.by_world[100].rarities[4500143], "022")
        self.f.groups[4500143] = (5407, "000", "C")
        self.f.rarities.clear()
        self.cache.observe(self.f)
        self.assertNotIn(4500143, self.cache.by_world[100].rarities)
        self.assertTrue(self.cache.is_current(100, 4500143))

    def test_reused_object_ids_and_wrong_world_nodes(self):
        self.cache.observe(self.f)
        self.cache.observe(replace(self.f, world=101))
        self.assertNotIn(101, self.cache.by_world)
        other = replace(
            self.f,
            world=101,
            groups={4500030: (6404, "00", "L")},
            nodes=self.f.nodes | model.waypoints()[101],
        )
        self.cache.observe(other)
        self.assertEqual(self.cache.by_world[101].groups[4500030][1], "00")
        self.assertEqual(self.cache.by_world[100].groups[4500030][1], "10")
        self.assertEqual(self.cache.by_world[101].nodes, model.waypoints()[101])
        self.assertEqual(self.cache.by_world[100].nodes, self.f.nodes)
        self.assertFalse(self.cache.is_current(100))
        self.assertTrue(self.cache.is_current(101))

    def test_distant_zeros_after_live_sighting_affect_only_the_catalogue(self):
        obj = 6100086
        live = replace(self.f, world=101, groups={obj: (6320, "1111", "L")}, rarities={obj: "0050"})
        remote = replace(live, groups={obj: (6320, "1111", "C")}, rarities={obj: "0000"})
        self.cache.observe(live)
        self.cache.observe(replace(remote, mode="map"))
        for codes in ("0000", "0000", "00?0", None, "0000"):
            raw = {obj: codes} if codes else {}
            self.cache.observe(replace(remote, rarities=raw.copy()))
            self.assertEqual(self.cache.display[101].rarities[obj], "0050")
            self.assertEqual(self.cache.current.rarities, raw)
            self.assertEqual(self.cache.by_world[101].rarities[obj], "0000")
        self.assertEqual(remote.rarities[obj], "0000")
        self.cache.observe(replace(live, rarities={obj: "0040"}))
        self.cache.observe(remote)
        self.assertEqual(self.cache.display[101].rarities[obj], "0040")
        self.cache.observe(replace(live, rarities={obj: "0000"}))
        self.cache.observe(remote)
        self.assertEqual(self.cache.display[101].rarities[obj], "0000")

    def test_live_confirmation_is_per_member_and_ends_on_death_or_group_clear(self):
        obj = 4500143
        self.cache.observe(self.f)
        for mask, expected in (("101", "002"), ("111", "002"), ("000", "000"), ("111", "000")):
            self.cache.observe(
                replace(self.f, groups={obj: (5407, mask, "C")}, rarities={obj: "000"})
            )
            self.assertEqual(self.cache.display[100].rarities[obj], expected)

    def test_history_remote_and_filled_unknowns_cannot_confirm_rare_members(self):
        history = History()
        history.observe(self.f)
        cache = KiboCache(self.catalog, history)
        cache.observe(history.frames()[100])
        self.assertIsNone(cache.current)
        remote = replace(self.f, groups={4500143: (5407, "111", "C")}, rarities={4500143: "000"})
        cache.observe(remote)
        self.assertEqual(cache.display[100].rarities[4500143], "000")
        cache.observe(replace(remote, rarities={4500143: "055"}))
        cache.observe(replace(self.f, rarities={4500143: "0?2"}))
        self.assertEqual(cache.display[100].rarities[4500143], "052")
        cache.observe(remote)
        self.assertEqual(cache.display[100].rarities[4500143], "002")

    def test_variant_and_map_changes_end_live_confirmation(self):
        obj = 6101252

        def sample(gid, source, code):
            size = self.cache.sizes[100, obj, gid]
            return replace(
                self.f, groups={obj: (gid, "1" * size, source)}, rarities={obj: code * size}
            )

        live = sample(5323, "L", "2")
        remote = sample(5323, "C", "0")
        for changed in (
            sample(5327, "C", "0"),
            replace(self.f, world=101, groups={4500030: (6404, "11", "C")}, rarities={}),
        ):
            self.cache.observe(live)
            self.cache.observe(changed)
            self.cache.observe(remote)
            self.assertEqual(self.cache.display[100].rarities[obj], remote.rarities[obj])

    def test_restart_keeps_only_valid_history_in_display(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "refresh.json"
            history = History(path)
            history.observe(self.f)
            history.observe(replace(self.f, world=101, groups={4500030: (6404, "00", "C")}))
            history.flush()
            history = History(path)
            cache = KiboCache(self.catalog, history)
            self.assertIsNone(cache.current)
            self.assertFalse(cache.by_world)
            self.assertEqual(cache.display[100].rarities, self.f.rarities)
            self.assertEqual(cache.display[101].groups[4500030][1], "00")
            self.assertEqual(cache.display[100].groups[4500030][1], "10")
            cache.observe(replace(self.f, groups={4500143: (5407, "000", "C")}, rarities={}))
            self.assertEqual(cache.display[100].groups[4500143][1], "000")
            self.assertNotIn(4500143, cache.display[100].rarities)
            self.assertNotIn(4500030, cache.by_world[100].groups)
            self.assertNotIn(4500030, cache.current.groups)
            self.assertFalse(cache.is_current(100, 4500030))
            self.assertEqual(cache.display[100].groups[4500030][1], "10")
            cache.observe(replace(self.f, mode="map"))
            self.assertIsNone(cache.current)
            self.assertEqual(cache.display[100].groups[4500143][1], "000")

    def test_historical_variant_does_not_rebind_route(self):
        variants = {
            s.group_id: s
            for s in self.catalog.values()
            if s.world == 100 and s.object_id == 6101252
        }
        first, other = variants[5323], variants[5327]
        history = History()
        history.observe(replace(self.f, groups={6101252: (5327, "1" * other.capacity, "C")}))
        cache = KiboCache(self.catalog, history)
        self.assertEqual(cache.display_spot(first, 500207), other)
        self.assertEqual(cache.display_spot(first, 500208), first)
        self.assertEqual(model.alive(first, cache.display[100], 500208), 0)
        self.assertGreater(model.alive(other, cache.display[100], 500207), 0)
        self.assertFalse(cache.by_world)

    def test_ui_reopens_with_remote_history_and_waits_for_real_refresh(self):
        qt = QApplication.instance() or QApplication([])
        with (
            TemporaryDirectory() as tmp,
            patch.object(app, "STATE", Path(tmp) / "nav.txt"),
            patch.object(
                app,
                "read",
                return_value=replace(
                    self.f, world=101, groups={4500030: (6404, "00", "L")}, rarities={}
                ),
            ) as read,
            patch.object(app, "game_pid", return_value=1),
        ):
            path = Path(tmp) / "refresh.json"
            history = History(path)
            history.observe(self.f)
            history.flush()
            ui = app.App(path)
            ui.timer.stop()
            try:
                ui.tabs.button(100).click()
                ui.search.setText("火灵仔")
                self.assertIn("(2)", ui.tiles[ui.pet][1].text())
                self.assertEqual(ui.places.item(0, 3).text(), "闪光")
                self.assertIn("上次记录", ui.status_line.text())
                self.assertIn("上次记录", ui.pets.item(0, 0).toolTip())
                self.assertNotIn(100, ui.kibo.by_world)
                ui.refresh_button.click()
                self.assertFalse(ui.refresh_button.isEnabled())
                read.return_value = replace(
                    self.f, seq=21, groups={4500143: (5407, "000", "C")}, rarities={}
                )
                ui.poll()
                self.assertIn("(0)", ui.tiles[ui.pet][1].text())
                self.assertIn("刷新完成", ui.message.text())
                self.assertIn("历史 1 组", ui.summary.text())
                self.assertNotIn("上次记录", ui.status_line.text())
                self.assertEqual(ui.places.item(0, 3).text(), "—")
            finally:
                ui.close()
                ui.deleteLater()
                qt.sendPostedEvents(None, QEvent.DeferredDelete)
                qt.processEvents()

    def test_rarest_living_member_only_and_in_configured_order(self):
        spot = next(s for s in self.catalog.values() if s.world == 100 and s.object_id == 4500143)
        for codes, expect in (
            ("005", "闪光星彩"),
            ("520", "闪光星彩"),
            ("243", "闪光异色"),
            ("231", "闪光异色"),
            ("142", "星彩"),
            ("201", "异色"),
            ("?2?", "闪光"),
            ("???", "未知"),
        ):
            self.f.rarities[4500143] = codes
            self.assertEqual(model.rarity_text(spot, self.f, None), expect)
        self.f.rarities[4500143] = "005"
        self.f.groups[4500143] = (5407, "110", "C")
        self.assertEqual(model.rarity_text(spot, self.f, None), "普通")
        self.f.groups[4500143] = (5407, "000", "C")
        self.assertEqual(model.rarity_text(spot, self.f, None), "—")
        mixed = next(s for s in self.catalog.values() if s.world == 100 and len(s.forms) > 1)
        other = mixed.forms[-1]
        codes = ["0"] * mixed.capacity
        codes[next(p.slot for p in mixed.sites if p.pet == other)] = "5"
        self.f.rarities[mixed.object_id] = "".join(codes)
        self.f.groups[mixed.object_id] = (mixed.group_id, "1" * mixed.capacity, "C")
        self.assertEqual(model.rarity_text(mixed, self.f, None), "闪光星彩")
        self.assertEqual(model.rarity_text(mixed, self.f, mixed.forms[0]), "普通")

    def test_map_and_transition_hold_counts_status_and_rarity(self):
        qt = QApplication.instance() or QApplication([])
        with (
            TemporaryDirectory() as tmp,
            patch.object(app, "STATE", Path(tmp) / "nav.txt"),
            patch.object(app, "read", return_value=self.f) as read,
            patch.object(app, "game_pid", return_value=1),
        ):
            ui = app.App()
            ui.timer.stop()
            try:
                ui.search.setText("火灵仔")
                self.assertEqual(ui.places.item(0, 3).text(), "闪光")
                read.return_value = replace(
                    self.f,
                    mode="map",
                    scene=101,
                    seq=14,
                    groups={4500143: (5407, "000", "C")},
                    nodes=model.waypoints()[101],
                )
                ui.refresh_button.click()
                self.assertFalse(ui.refresh_button.isEnabled())
                self.assertEqual(ui.live, self.f.nodes)
                self.assertEqual(ui.frame.nodes, model.waypoints()[101])
                read.return_value = replace(self.f, mode="busy", groups_ready=False)
                ui.poll()
                read.return_value = replace(self.f, world=101, groups={4500030: (6404, "01", "C")})
                ui.poll()
                self.assertIsNone(ui.chart.hero)
                self.assertIn("(2)", ui.tiles[ui.pet][1].text())
                self.assertEqual(ui.places.item(0, 2).text(), "待同步")
                self.assertEqual(ui.places.item(0, 3).text(), "闪光")
                self.assertIn("上次记录", ui.status_line.text())
                self.assertIn("上次记录", ui.summary.text())
                self.assertEqual(ui.history.entries["100/4500143"][2], "111")
                self.assertFalse(ui.refresh_button.isEnabled())
                read.return_value = replace(
                    self.f, seq=25, groups={4500143: (5407, "000", "C")}, rarities={}
                )
                ui.poll()
                self.assertIn("刷新完成", ui.message.text())
                self.assertIn("(0)", ui.tiles[ui.pet][1].text())
                self.assertEqual(ui.places.item(0, 2).text(), "未刷新")
                self.assertEqual(ui.places.item(0, 3).text(), "—")
                self.assertNotIn("上次记录", ui.summary.text())
            finally:
                ui.close()
                ui.deleteLater()
                qt.sendPostedEvents(None, QEvent.DeferredDelete)
                qt.processEvents()
