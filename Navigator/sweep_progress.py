"""Evidence for individual spawns handled before their scheduled stop."""

from model import alive
from region_bosses import boss_site


def slot_of(p):
    return p.object_id, p.group_id, p.slot


class SweepProgress:
    def __init__(self, world, objects, log, *, targets=None):
        self.world = world
        self.objects = objects
        self.log = log
        self.targets = targets
        self.engaged = {}
        self.exposed = set()
        self.done = {}
        self.seen = set()
        # Temporary combat exclusions never affect spawn masks or saved ignores.
        self.unreachable = set()

    def captured(self, target, frame):
        key = target.obj, target.group, target.slot
        if frame.world == self.world and target.obj > 0:
            self.done[key] = frame.seq
            self.seen.add(key)
            self.engaged.pop(key, None)

    def observe(self, f):
        if f.world != self.world or f.mode != "play" or f.scene not in (0, f.world):
            return
        if f.in_battle is False:
            self.unreachable.clear()
        if f.in_battle:
            # Area attacks can clear another spawn without ever locking it.
            # Require a live-to-empty transition, not just a vanished actor.
            for entity, key in f.foes.items():
                obj, gid, i = key
                row = f.groups.get(obj)
                if (
                    obj in self.objects
                    and entity in f.monsters
                    and row
                    and row[0] == gid
                    and row[1][i : i + 1] == "1"
                ):
                    self.exposed.add(key)
            for entity in f.attackers | {f.locked}:
                key = f.foes.get(entity)
                if entity and key and key[0] > 0:
                    self.engaged[key] = entity
                    self.seen.add(key)
        for key in self.exposed.union(self.engaged):
            entity = self.engaged.get(key)
            obj, gid, i = key
            row = f.groups.get(obj)
            empty = f.groups_ready and row and row[0] == gid and row[1][i : i + 1] == "0"
            if (entity and f.target_hp == (entity, 0)) or (empty and key not in f.foes.values()):
                self.done[key] = f.seq
                self.seen.add(key)
                self.engaged.pop(key, None)
                self.exposed.discard(key)

    def handled(self, p, f):
        key = slot_of(p)
        if p.world != self.world or f.world != self.world or key not in self.done or boss_site(p):
            return False
        # A new actor or a later positive local scan takes priority over a
        # previous catch. A cached server bit alone can lag behind a despawn.
        row = f.groups.get(p.object_id)
        if key in f.foes.values() or (
            row and row[2] == "L" and alive(p, f) and f.refreshed_after(self.done[key])
        ):
            del self.done[key]
            return False
        return True

    def cleared(self, station, frame):
        if station.world != self.world or boss_site(station):
            return False
        early = [p for p in station.sites if self.handled(p, frame)]
        if not early or any(p not in early and alive(p, frame) != 0 for p in station.sites):
            return False
        if any(slot_of(p) in frame.foes.values() for p in station.sites):
            return False
        self.log(f"串点复核 · #{station.object_id} 已提前捕捉或清空，无需再次战斗")
        return True

    def encountered(self, p):
        return p.world == self.world and slot_of(p) in self.seen and not boss_site(p)
