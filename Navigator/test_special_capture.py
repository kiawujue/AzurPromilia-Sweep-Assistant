"""Replay global capture with synthetic scans, virtual time and no game input."""

import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import catch_rules as rules
import catching as c
from test_catching import COMMON, FIRST, ODD, PAIR, SHINY, SPOT, STOCK, scan
from test_combat import Sim, state

TOP = 1000009
SECOND = 1000005
OTHER = replace(SHINY, pet=500051, entity=201, obj=5100001, group=6000, slot=0, z=24)
SIBLING = replace(OTHER, pet=500052, entity=202, slot=1, rarity=5, z=31)
HINT = (958, 1004)


class SpecialCaptureTests(TestCase):
    def setUp(self):
        self.f = replace(
            state(),
            x=0,
            y=0,
            z=0,
            in_battle=True,
            locked=0,
            foes={FIRST.entity: (FIRST.obj, FIRST.group, FIRST.slot)},
            groups={FIRST.obj: (FIRST.group, "1", "L")},
            rarities={FIRST.obj: "0"},
        )
        self.clock = Sim(self.f)
        self.enterContext(patch.object(c, "time", self.clock))
        self.options = rules.active(rules.Rules(any_special=True))
        self.driver = Mock(spot=SPOT)
        self.driver.pause.side_effect = self.clock.sleep
        self.runner = c.Catcher(self.driver, self.options, Mock())
        self.runner.inputs = Mock()
        self.runner.feed = Mock()
        self.runner.scroll = Mock()
        self.runner.weaken = Mock(side_effect=AssertionError("unexpected attack"))
        self.runner.sample = self.sample
        self.runner.throw = self.record_throw
        self.frames = []
        self.throws = []

    def push(self, *targets, mask="11", card=ODD, stock=STOCK, delay=0, result=None, active=1):
        aimed = targets[0].entity if targets else 0
        s = scan(*targets, aimed=aimed, stock=stock, card=card)
        self.frames.append((delay, mask, replace(s, result=result, active=active)))

    def ready(self, *targets, **kwargs):
        # Two separate reticle readings spanning the stationary interval.
        targets = tuple(replace(m, screen_offset=0.003) for m in targets)
        self.push(*targets, **kwargs)
        self.push(*targets, delay=.12, **kwargs)

    def popup(self, *remaining, mask="00", stock=STOCK):
        # Use the real result dismissal loop, including its second hint check.
        self.push(*remaining, mask=mask, stock=stock, result=HINT, active=0, delay=1.7)
        self.push(*remaining, mask=mask, stock=stock, result=HINT, active=0)
        self.push(*remaining, mask=mask, stock=stock, active=0)

    def sample(self):
        # Throw replays start after walking to the nearby encounter.
        self.f.z = OTHER.z
        if self.frames:
            delay, mask, self.current = self.frames.pop(0)
            self.f.groups[OTHER.obj] = OTHER.group, mask, "L"
            self.clock.sleep(delay)
        else:
            # Repeat the last state with fresh timestamps to exercise real timeouts.
            self.clock.sleep(0.08)
        self.assertLess(self.clock.t, 40, "capture did not terminate")
        return self.f, replace(self.current, ms=round(self.clock.t * 1000))

    def record_throw(self):
        self.throws.append((self.current.aimed, self.current.card))

    def test_old_settings_default_off_and_global_round_trip_preserves_rows(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "rules.json"
        self.assertFalse(rules.load(path).any_special)
        row = rules.Rule((SHINY.key,), (COMMON,), rainbow=True, enabled=True)
        rules.save([row], path)
        old = json.loads(path.read_text("utf8"))
        old.pop("any_special", None)
        path.write_text(json.dumps(old), encoding="utf8")
        saved = rules.load(path)
        self.assertFalse(saved.any_special)
        self.assertEqual(rules.active(saved), {SHINY.key: row})
        rules.save(saved, path, any_special=True)
        rules.save(rules.load(path), path)
        self.assertTrue(rules.load(path).any_special)
        self.assertEqual(rules.load(path), [row])
        rules.save(rules.load(path), path, any_special=False)
        self.assertEqual(rules.active(rules.load(path)), {SHINY.key: row})
        for invalid in ("false", 1, None):
            path.write_text(json.dumps(old | {"any_special": invalid}), encoding="utf8")
            with self.assertRaises(ValueError):
                rules.load(path)

    def test_all_five_special_types_outside_selected_family_and_group(self):
        self.assertNotEqual(OTHER.key[0], FIRST.key[0])
        self.assertFalse(c.matches(SPOT, OTHER))
        for rarity in range(1, 6):
            m = replace(OTHER, rarity=rarity)
            with self.subTest(rarity=rarity):
                self.assertEqual(self.runner.select(self.f, scan(FIRST, m)), (m, ODD))
        ordinary = replace(OTHER, rarity=0)
        distant = replace(OTHER, z=c.SCAN_RANGE)
        self.assertEqual(self.runner.select(self.f, scan(distant)), (distant, ODD))
        far = replace(OTHER, z=c.SCAN_RANGE + 1)
        self.assertEqual(self.runner.select(self.f, scan(FIRST, ordinary)), (None, None))
        self.assertEqual(self.runner.select(self.f, scan(far)), (None, None))

    def test_rainbow_overrides_global_but_normal_still_uses_its_own_cards(self):
        row = rules.Rule((FIRST.key, SHINY.key), (COMMON, ODD), rainbow=True, enabled=True)
        options = rules.active(rules.Rules([row], any_special=True))
        for targets, expected in [
            ((FIRST,), (FIRST, COMMON)),
            ((FIRST, OTHER), (OTHER, ODD)),
            ((FIRST, SHINY), (SHINY, rules.RAINBOW)),
        ]:
            self.assertEqual(c.choose(SPOT, options, scan(*targets), self.f, set()), expected)
        old = rules.active([row])
        self.assertEqual(c.choose(PAIR, old, scan(SHINY), self.f, set()), (SHINY, rules.RAINBOW))

    def test_card_order_follows_grade_and_never_falls_back_to_rainbow(self):
        stock = dict.fromkeys(rules.NAMES, 1)
        for card in (TOP, SECOND, 1000006, 1000004, 1000008, 1000003, 1000007, ODD, COMMON):
            self.assertEqual(self.runner.select(self.f, scan(OTHER, stock=stock)), (OTHER, card))
            stock[card] = 0
        self.push(OTHER, card=rules.RAINBOW, stock=stock)
        with self.assertRaisesRegex(RuntimeError, "用完"):
            self.runner.capture_all()
        self.assertEqual(self.throws, [])

    def test_task_rules_merge_by_exact_key_and_leave_global_switches_alone(self):
        base = rules.Rule((FIRST.key, SHINY.key), (ODD,), enabled=True)
        normal = rules.Rule((FIRST.key,), (COMMON,))
        shiny = rules.Rule((SHINY.key,), (), rainbow=True)
        saved = rules.Rules([base, normal, shiny], any_special=True)
        task = rules.for_task(saved, [normal.uid, shiny.uid])
        options = rules.active(task)
        self.assertEqual(c.choose(SPOT, options, scan(FIRST), self.f, set()), (FIRST, COMMON))
        self.assertEqual(c.choose(PAIR, options, scan(SHINY), self.f, set()), (SHINY, rules.RAINBOW))
        # Slot 1 is not part of the single-slot task. Its global special rule survives.
        self.assertEqual(c.choose(SPOT, options, scan(SHINY), self.f, set()), (SHINY, ODD))
        self.assertEqual(c.choose(SPOT, options, scan(OTHER), self.f, set()), (OTHER, ODD))
        self.assertFalse(normal.enabled or shiny.enabled)
        self.assertEqual(rules.active(saved)[FIRST.key].card_for(0, STOCK), ODD)
        self.assertIs(rules.active(saved)[SHINY.key], rules.SPECIAL)
        with self.assertRaisesRegex(ValueError, "重复"):
            rules.for_task(saved, [base.uid, normal.uid])
        with patch.object(rules, "load", return_value=saved):
            station = rules.StationRules(rules.task_cards())
            self.assertEqual(c.choose(PAIR, station, scan(SHINY), self.f, set()), (SHINY, COMMON))

    def test_legacy_ids_survive_rule_edits_and_removal_never_retargets(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "rules.json"
        rules.save([rules.Rule((FIRST.key,)), rules.Rule((SHINY.key,))], path)
        obj = json.loads(path.read_text("utf8"))
        for r in obj["rules"]:
            del r["uid"]
        path.write_text(json.dumps(obj), "utf8")
        old = rules.load(path)[1]
        self.assertEqual(old.uid, rules.load(path)[1].uid)
        rules.save([replace(old, name="改名")], path)
        self.assertEqual(rules.for_task(rules.load(path), [old.uid]).local[SHINY.key].name, "改名")
        rules.save([rules.Rule((SHINY.key,))], path)
        with self.assertRaisesRegex(ValueError, "已删除"):
            rules.for_task(rules.load(path), [old.uid])

    def test_battle_interrupts_and_protects_a_different_species_across_scan_gaps(self):
        self.runner.feed.read.return_value = replace(scan(FIRST), active=0)
        self.runner.check_battle(self.f)
        for nearby in ((OTHER, SIBLING), (), (replace(OTHER, rarity=0),)):
            self.runner.feed.read.return_value = replace(scan(FIRST, *nearby), active=0)
            with self.assertRaises(c.CapturePending):
                self.runner.check_battle(self.f)
        self.assertEqual(self.throws, [])

    def test_returned_card_counts_only_after_popup_and_original_departure(self):
        self.ready(OTHER)
        self.popup(OTHER, mask="10")
        self.push(OTHER, mask="10", delay=2)
        self.push(mask="00", active=0)
        self.runner.capture_all()
        self.driver.click.assert_called_once_with(self.f, HINT)
        self.assertEqual(self.throws, [(OTHER.entity, ODD)])
        self.runner.feed.read.return_value = replace(scan(FIRST), active=0)
        self.runner.check_battle(self.f)

    def test_failed_throw_retries_with_next_highest_card(self):
        stock = STOCK | {TOP: 1, SECOND: 3}
        spent = stock | {TOP: 0}
        self.ready(OTHER, card=TOP, stock=stock)
        self.push(OTHER, card=COMMON, stock=spent, delay=2)
        self.ready(OTHER, card=SECOND, stock=spent)
        self.popup(stock=spent)
        self.runner.capture_all()
        self.assertEqual(self.runner.scroll.call_args.args[1], SECOND)
        self.assertEqual(self.throws, [(OTHER.entity, TOP), (OTHER.entity, SECOND)])

    def test_spent_card_empty_slot_and_disappearance_without_popup_are_insufficient(self):
        self.ready(OTHER)
        self.push(mask="00", stock=STOCK | {ODD: 2})
        with self.assertRaisesRegex(RuntimeError, "尚未确认"):
            self.runner.capture_all()
        self.assertEqual(self.throws, [(OTHER.entity, ODD)])

    def test_popup_does_not_authorize_rethrow_while_original_actor_remains(self):
        self.ready(OTHER)
        self.popup(OTHER, stock=STOCK | {ODD: 2})
        self.push(OTHER, mask="00", stock=STOCK | {ODD: 2})
        with self.assertRaisesRegex(RuntimeError, "尚未确认"):
            self.runner.capture_all()
        self.assertEqual(self.throws, [(OTHER.entity, ODD)])

    def test_popup_and_wrong_slot_departure_are_insufficient(self):
        self.ready(OTHER)
        self.popup(mask="10")
        with self.assertRaisesRegex(RuntimeError, "尚未确认"):
            self.runner.capture_all()
        self.assertEqual(self.throws, [(OTHER.entity, ODD)])

    def test_unconfirmed_second_target_cannot_vanish_during_first_capture(self):
        self.ready(OTHER)
        # The sibling first enters the scan while the original throw is in flight.
        self.push(SIBLING, delay=0.2)
        self.popup()
        with self.assertRaisesRegex(RuntimeError, "未确认"):
            self.runner.capture_all()
        self.assertEqual(self.throws, [(OTHER.entity, ODD)])

    def test_preexisting_popup_cannot_acknowledge_a_new_throw(self):
        self.popup(OTHER, mask="10")
        self.ready(OTHER, mask="10")
        self.push(mask="00", stock=STOCK | {ODD: 2})
        with self.assertRaisesRegex(RuntimeError, "尚未确认"):
            self.runner.capture_all()
        self.assertEqual(self.throws, [(OTHER.entity, ODD)])

    def test_first_popup_does_not_grant_the_second_capture(self):
        self.ready(OTHER, SIBLING)
        self.popup(SIBLING, mask="01")
        self.ready(SIBLING, mask="01")
        self.push(mask="00", stock=STOCK | {ODD: 2})
        with self.assertRaisesRegex(RuntimeError, "尚未确认"):
            self.runner.capture_all()
        self.assertEqual(self.throws, [(OTHER.entity, ODD), (SIBLING.entity, ODD)])

    def test_two_independent_confirmations_release_combat(self):
        self.ready(OTHER, SIBLING)
        self.popup(SIBLING, mask="01")
        self.ready(SIBLING, mask="01")
        self.popup()
        self.runner.capture_all()
        self.assertEqual(self.driver.click.call_count, 2)
        self.assertEqual(self.throws, [(OTHER.entity, ODD), (SIBLING.entity, ODD)])
        self.runner.feed.read.return_value = replace(scan(FIRST), active=0)
        self.runner.check_battle(self.f)
