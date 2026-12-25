"""Cross-world station binding with generated Lua frames and no game I/O."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, patch

import model
import rotation
import route_book as book
import sweep
import tasks
import tracker
from test_combat import state


class CrossTargetsTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.catalog = model.spawn_groups()
        cls.low, cls.high = sorted(
            (s for s in cls.catalog.values() if s.world == 100 and s.object_id == 6101252),
            key=lambda s: s.group_id,
        )

    def setUp(self):
        self.enterContext(patch.object(tracker, "spawn_groups", return_value=self.catalog))
        self.enterContext(patch.object(tracker, "log"))
        self.enterContext(patch.object(rotation, "load", return_value=rotation.DEFAULT))
        self.enterContext(patch.object(tracker.catch_rules, "load", return_value=[]))
        self.ignored = self.enterContext(patch.object(book, "read_ignored", return_value=set()))
        self.travel = self.enterContext(patch.object(tracker, "Travel"))
        self.fight = self.enterContext(patch.object(tracker, "fight_site", return_value=True))
        self.enterContext(patch("system_path.filename", return_value=Mock(is_file=lambda: False)))
        self.driver = object.__new__(tracker.Driver)
        self.driver.prepare_opener = Mock(side_effect=lambda plan, f, *, departure=False: f)
        self.driver.key = Mock(side_effect=AssertionError("unexpected keyboard input"))
        for method in ("guard", "pause", "focus_game", "transfer"):
            setattr(self.driver, method, Mock())

    def frame(self, spot, seq=1):
        return replace(
            state(),
            world=spot.world,
            seq=seq,
            scene=0,
            in_battle=False,
            locked=0,
            forward=(0, 0, 1),
            nodes=model.waypoints()[spot.world],
            groups={spot.object_id: (spot.group_id, "1" * spot.capacity, "L")},
        )

    def test_resume_at_live_first_station_does_not_open_map_or_mount(self):
        goal = self.low
        frame = replace(self.frame(goal), in_battle=True, x=goal.x, y=goal.y, z=goal.z)
        self.driver.spot = goal
        self.driver.wait = Mock(return_value=frame)
        node = model.nearest(goal, model.transfer_nodes(goal.world))
        self.driver.run_sweep(
            [goal.line], goal.chain[-1], [goal.line], node.id, [node.id], family=True
        )
        self.driver.transfer.assert_not_called()
        self.travel.return_value.run.assert_not_called()
        self.fight.assert_called_once()

    def run_site(self, planned, frames, pet=None, **kwargs):
        line = planned.line
        self.driver.spot = planned
        node = model.nearest(planned, model.transfer_nodes(planned.world))
        # Reused IDs from the origin must not affect the destination group.
        origin = replace(self.frame(planned), world=201 - planned.world)
        with patch.object(tracker, "read", side_effect=[origin, *frames]):
            self.driver.run_sweep(
                [line],
                pet or planned.chain[-1],
                [line],
                node.id,
                [node.id],
                family=pet is None,
                **kwargs,
            )
        self.driver.transfer.assert_called_once_with(planned, origin, node.id)
        self.driver.focus_game.assert_called_once()

    def test_family_rebinds_at_landing_without_changing_edited_edge(self):
        live = self.frame(self.low)
        during = []
        self.travel.return_value.run.side_effect = lambda edge: during.append(self.driver.spot)
        landing = replace(self.low, x=self.low.x + 7, y=self.low.y + 1, z=self.low.z - 3)
        edge = Mock(knots=[Mock(line=self.high.line)], points=[self.high, landing])
        with patch.object(tracker, "Shape", return_value=Mock(error="", edges=[edge])):
            self.run_site(self.high, [live, live] + [replace(live, seq=14)] * 3, system=True)
        self.travel.return_value.run.assert_called_once_with(edge)
        self.assertEqual(during, [landing])
        self.assertEqual(self.driver.spot, landing)
        self.assertEqual(model.site_count(self.driver.spot, live), 4)
        self.fight.assert_called_once()

    def test_name_rebinds_on_fresh_scan_before_dismount_and_combat(self):
        arrival = self.frame(self.low)
        fresh = replace(self.frame(self.high, 14), mount=6)
        foot = replace(fresh, mount=0)
        self.run_site(self.low, [arrival, arrival, fresh, foot, foot, foot], pet=500207)
        self.travel.return_value.dismount.assert_called_once()
        self.assertEqual(self.travel.return_value.spot, self.driver.spot)
        self.assertEqual([s.slot for s in self.driver.spot.sites], [1, 2])
        self.assertEqual(model.site_count(self.driver.spot, foot), 2)
        self.fight.assert_called_once()

    def test_no_match_never_expands_to_other_forms(self):
        live = self.frame(self.low)
        self.run_site(self.high, [live, live, replace(live, seq=14)], pet=500209)
        self.assertEqual(model.site_count(self.driver.spot, live), 0)
        self.fight.assert_not_called()

    def test_rebinding_respects_manual_exclusions(self):
        live = self.frame(self.high)
        self.ignored.return_value = sweep.member_ids(self.high, 500207)
        self.run_site(self.low, [live, live, replace(live, seq=14)], pet=500207)
        self.assertEqual(model.site_count(self.driver.spot, live), 0)
        self.fight.assert_not_called()

    def test_shared_tasks_can_predict_different_rolls(self):
        items = [[100, book.NAME, 500207, None], [100, book.FAMILY, 500209, None]]
        other = {"sweep": [self.high.line], "family": True, "pet": 500209}
        with patch.object(tasks, "resolve_task", return_value=other):
            extras = tasks.shared_targets(
                Mock(catalog=self.catalog), items, 0, {"sweep": [self.low.line]}
            )
        self.assertEqual(extras, [(self.high.line, None)])
        live = self.frame(self.low)
        self.run_site(self.low, [live, live] + [replace(live, seq=14)] * 3, 500207, shared=extras)
        self.assertEqual(model.site_count(self.driver.spot, live), 4)
        self.assertEqual({s.group_id for s in self.driver.spot.sites}, {self.low.group_id})

    def test_missing_primary_can_share_only_confirmed_queued_slots(self):
        live = self.frame(self.low)
        extras = [(self.high.line, 500207)]
        self.run_site(self.high, [live, live] + [replace(live, seq=14)] * 3, 500209, shared=extras)
        self.assertEqual(model.site_count(self.driver.spot, live), 2)
        self.assertEqual({s.pet for s in self.driver.spot.sites}, {500207})
        self.fight.assert_called_once()

    def test_roaming_height_is_read_only_after_arrival_in_both_worlds(self):
        for world in model.WORLDS:
            with self.subTest(world=world):
                spot = next(s for s in self.catalog.values() if s.roaming and s.world == world)
                self.assertIsNone(spot.y)
                arrival = self.frame(spot)
                born = (spot.x + 0.02, 175.25, spot.z - 0.1)
                live = replace(
                    arrival,
                    born={spot.object_id: born},
                    groups={spot.object_id: (spot.group_id, "0", "C")},
                )
                landed = replace(arrival, born={spot.object_id: born})
                self.run_site(spot, [landed, live, live, live], system=True, avoid_boss=True)
                point = self.driver.spot
                self.assertEqual((point.x, point.y, point.z), born)
                self.assertTrue(self.travel.return_value.departure)
                self.travel.return_value.run.assert_called_once()
                self.travel.return_value.dismount.assert_not_called()
                self.fight.assert_not_called()
                self.travel.reset_mock()
                self.driver.transfer.reset_mock()
                self.driver.focus_game.reset_mock()

    def test_missing_roaming_height_never_starts_movement(self):
        spot = next(s for s in self.catalog.values() if s.roaming)
        self.run_site(spot, [self.frame(spot), tracker.SiteUnknown()])
        self.travel.assert_not_called()
        self.fight.assert_not_called()

    def test_moved_roaming_station_does_not_redirect_a_saved_route(self):
        spot = next(s for s in self.catalog.values() if s.roaming)
        moved = replace(self.frame(spot), born={spot.object_id: (spot.x + 200, 140, spot.z)})
        self.run_site(spot, [moved], recorded="old")
        self.travel.assert_not_called()
        self.fight.assert_not_called()
