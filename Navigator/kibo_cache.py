"""Separate catalogue display history from session routing and live game state."""

from dataclasses import replace

from model import WORLDS
from records import LiveRarities


class KiboCache:
    def __init__(self, catalog, history=None):
        self.by_world = {}
        self.display = {}
        self.variants = {}
        self.current = None
        self._live = LiveRarities()
        self.sizes = {}
        self.roaming = set()
        for spot in catalog.values():
            if not spot.object_id:
                continue
            key = spot.world, spot.object_id
            # Maps reuse object IDs. A conditional object can also roll a group
            # with no catchable members, absent from the visible catalogue.
            for variant in spot.variants:
                self.sizes.setdefault((*key, variant), None)
            self.sizes[*key, spot.group_id] = spot.capacity
            if spot.conditional:
                self.variants[*key, spot.group_id, spot.chain[0]] = spot
            if spot.roaming:
                self.roaming.add(key)
        # Disk history can fill catalogue gaps, but must not select route variants,
        # supply roaming coordinates to the planner or satisfy a manual refresh.
        if history:
            for frame in history.frames().values():
                saved, _ = self._merge(frame, None)
                if saved:
                    self.display[frame.world] = saved

    def display_spot(self, spot, pet):
        """A saved conditional group may differ from the current default route."""
        if spot.conditional and (view := self.display.get(spot.world)):
            state = view.groups.get(spot.object_id)
            if state and state[0] != spot.group_id:
                variant = self.variants.get((spot.world, spot.object_id, state[0], spot.chain[0]))
                if variant and (pet is None or pet in variant.forms):
                    return variant
        return spot

    def observe(self, frame):
        """Accept confirmed groups only. A missing row must not erase a known count."""
        self.current = None
        if (
            not frame
            or frame.seq <= 0
            or frame.mode != "play"
            or frame.world not in WORLDS
            or frame.scene not in (0, frame.world)
            or not frame.groups_ready
            or not frame.groups
        ):
            return
        world = frame.world
        old = self.by_world.get(world)
        merged, fresh = self._merge(frame, old)
        if not fresh:
            return
        # Only this poll's real observations may reach History and manual refresh.
        nodes = {i: n for i, n in frame.nodes.items() if i // 10000 == world}
        self.current = replace(frame, groups=fresh, nodes=nodes)
        self.by_world[world] = merged
        # Use only unmerged live readings as evidence. Neither a restored
        # history row nor a previously filled '?' can confirm a rare member.
        self._live.begin(frame)
        changes = {}
        for obj, (gid, mask, source) in fresh.items():
            codes = frame.rarities.get(obj, "")
            shown = self._live.resolve(obj, gid, mask, source, frame.born.get(obj), codes)
            if shown != codes:
                changes[obj] = shown
        previous = self.display.get(world)
        if not changes and (previous is old or not previous):
            self.display[world] = merged
        else:
            view = (
                replace(self.current, rarities=frame.rarities | changes)
                if changes
                else self.current
            )
            self.display[world], _ = self._merge(view, previous)

    def _merge(self, frame, old):
        world = frame.world
        groups = old.groups.copy() if old else {}
        born = old.born.copy() if old else {}
        rarities = old.rarities.copy() if old else {}
        fresh = {}
        for obj, state in frame.groups.items():
            gid, mask, _ = state
            if self.sizes.get((world, obj, gid), -1) not in (None, len(mask)):
                continue
            if "?" in mask and (obj in groups or not mask.strip("?")):
                continue
            if (world, obj) in self.roaming and obj not in frame.born:
                continue
            if groups.get(obj, ())[:2] != (gid, mask) or born.get(obj) != frame.born.get(obj):
                rarities.pop(obj, None)
            if obj in frame.rarities:
                codes = frame.rarities[obj]
                if obj in rarities and "?" in codes:
                    codes = "".join(a if a != "?" else b for a, b in zip(codes, rarities[obj]))
                rarities[obj] = codes
            if obj in frame.born:
                born[obj] = frame.born[obj]
            else:
                born.pop(obj, None)
            groups[obj] = fresh[obj] = state
        if not fresh:
            return old, fresh
        nodes = {i: n for i, n in frame.nodes.items() if i // 10000 == world}
        return replace(
            frame,
            groups=groups,
            born=born,
            rarities=rarities,
            nodes=(old.nodes | nodes) if old else nodes,
        ), fresh

    def is_current(self, world, obj=None):
        f = self.current
        if not f or f.world != world:
            return False
        return obj is None or (
            obj in f.groups and f.groups[obj] == self.display[world].groups.get(obj)
        )
