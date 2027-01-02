"""Persistent native polylines. The UI and sweep worker use separate processes."""
from contextlib import closing, contextmanager
import math
import sqlite3

import airpath
from following import XYZ
from model import Node, Spot
from route_preview import xyz


def fixed(point):
    # Conditional packs change composition, but their pins remain fixed.
    return isinstance(point, Node) or (
        isinstance(point, Spot) and point.y is not None and not point.roaming
        and point.kind in ("固定", "条件", "普通BOSS", "精英BOSS")
    )


def fixed_stop(stop):
    return stop.kind in ("奇波扫荡", "BOSS 扫荡") and fixed(stop.point)


def zone_key(zones):
    return " ".join(f"{z.x:.3f} {z.z:.3f} {z.top:.3f} {z.radius:.3f}" for z in zones)


def preview_name(key):
    _, mounted, zones, departure, pair = key
    exempt = zone_key([departure]) if departure else ""
    return f"preview1 {int(mounted)} {pair} / {zone_key(zones)} / {exempt}"


def decode(text):
    if not text or len(text) > 30000:
        return ()
    try:
        numbers = [float(v) for v in text.split()]
    except ValueError:
        return ()
    if not (6 <= len(numbers) <= 3*480 and len(numbers)%3 == 0
            and all(abs(v) <= 10000 for v in numbers)):
        return ()
    return tuple(XYZ(*numbers[i:i+3]) for i in range(0, len(numbers), 3))


def encode(points):
    return " ".join(map(xyz, points))


@contextmanager
def database(write=False):
    folder = airpath.SWEEP.parent
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder / "system-paths.sqlite3", timeout=.25)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS generations(world INTEGER PRIMARY KEY, rev INTEGER)")
        db.execute("""CREATE TABLE IF NOT EXISTS paths(
            world INTEGER, name TEXT, origin TEXT, points TEXT,
            PRIMARY KEY(world,name,origin))""")
        if write:
            db.execute("BEGIN IMMEDIATE")
        yield db


def generation(db, world):
    row = db.execute("SELECT rev FROM generations WHERE world=?", (world,)).fetchone()
    return row[0] if row else 0


# A clear invalidates in-flight writes in other workers and preview RAM in this UI.
cleared = {}


def clear(worlds):
    with database(write=True) as db:
        for world in worlds:
            db.execute("DELETE FROM paths WHERE world=?", (world,))
            db.execute("INSERT OR REPLACE INTO generations VALUES(?,?)", (world, generation(db, world)+1))
    for world in worlds:
        cleared[world] = cleared.get(world, 0) + 1


def load(world, names):
    with database() as db:
        rev = generation(db, world)
        rows = {name: db.execute(
            "SELECT origin,points FROM paths WHERE world=? AND name=? ORDER BY rowid DESC LIMIT 8",
            (world, name)).fetchall() for name in names}
    return rev, rows


def store(world, rev, rows):
    with database(write=True) as db:
        if generation(db, world) != rev:
            return
        for name, origin, text in rows:
            db.execute("INSERT OR REPLACE INTO paths VALUES(?,?,?,?)", (world, name, origin, text))
            db.execute("""DELETE FROM paths WHERE rowid IN
                (SELECT rowid FROM paths WHERE world=? AND name=? ORDER BY rowid DESC LIMIT -1 OFFSET 8)""",
                (world, name))
        db.execute("""DELETE FROM paths WHERE rowid IN
            (SELECT rowid FROM paths WHERE world=? ORDER BY rowid DESC LIMIT -1 OFFSET 8192)""", (world,))


class Leg:
    """Prefer an exact recorded departure, then the planned station pair."""
    def __init__(self, world, start, goal, walk, radius, zones, mounted_walk=False, anchor=None):
        self.world = world
        self.name = f"drive1 {int(walk)} {radius:g} {xyz(goal)} {zone_key(zones)}"
        self.end = XYZ(goal.x, goal.y + (0 if walk else min(3.2, radius*.8)), goal.z)
        previews = []
        if fixed(anchor) and anchor.y is not None and getattr(anchor, "world", world) == world:
            pair = xyz(anchor) + " " + xyz(goal)
            riding = not walk or mounted_walk
            previews = [preview_name((world, mounted, zones, None, pair)) for mounted in (riding, not riding)]
        # Both radii have the same destination height. Keep the older lines
        # available without writing new arrivals under an obsolete key.
        drives = [self.name]
        if radius == 7:
            drives.append(f"drive1 {int(walk)} 6 {xyz(goal)} {zone_key(zones)}")
        self.rev, rows = load(world, [*drives, *previews])
        self.hit = self.sample = ""
        self.preview = self.join = False
        self.origin = None
        best = math.inf
        recorded = ((key, origin, text) for key in drives for origin, text in rows[key])
        for name, origin, text in recorded:
            points = decode(text)
            if not points or points[-1].distance(self.end) > 1.25:
                continue
            a = points[0]
            # FIXEDT verifies the ground below a mounted rider before T.
            gap = a.flat(start) if mounted_walk and 0 <= start.y-a.y <= 6 else a.distance(start)
            # A previous run can start a few metres to either side of a
            # station. Only consider displaced starts near the planned pin.
            if gap < best and (gap <= 1.25 or previews and a.flat(anchor) <= 16
                               and abs(a.y-anchor.y) <= 12 and gap <= 32):
                best, self.origin, self.hit, self.source = gap, origin, encode(points), name
        if best <= 1.25:
            self.join = bool(previews) and best > .5
            return
        self.join = bool(self.hit)
        for name in previews:
            for mode, text in rows[name]:
                if mode != ("walk" if walk else "air"):
                    continue
                points = decode(text)
                if not points or points[0].flat(anchor) > 1.25 or points[0].distance(start) > 40:
                    continue
                last = points[-1]
                if not walk and last.flat(self.end) <= .05 and 1.25 < last.y-self.end.y <= 15:
                    # Elevated previews still need the checked final descent.
                    points = (*points, self.end)
                if len(points) > 480 or points[-1].distance(self.end) > 1.25:
                    continue
                self.preview = self.join = True
                self.hit = encode(points)
                return

    def save(self):
        points = decode(self.sample)
        if points and points[-1].distance(self.end) <= 1.25:
            store(self.world, self.rev, [(self.name, xyz(points[0]), encode(points))])

    def discard(self):
        if self.preview or self.origin is None:
            return
        with database(write=True) as db:
            db.execute("DELETE FROM paths WHERE world=? AND name=? AND origin=? AND points=?",
                       (self.world, self.source, self.origin, self.hit))


ERRORS = (sqlite3.Error, OSError, ValueError)
