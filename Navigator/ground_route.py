"""Live spawn anchors and time comparisons for automatic surface routes."""

import math
from contextlib import suppress
from itertools import pairwise
from uuid import uuid4

import airpath
import route_preview
from following import FLIGHT_HEIGHT, MOUNT_DISTANCE, XYZ, mix, project
from model import alive, located


class SpawnPin:
    """One station, one live slot. Keep the catalogue and route cache immutable."""

    def __init__(self, station):
        self.station = station
        self.sites = {(p.object_id, p.group_id, p.slot): p for p in station.sites}
        self.key = self.reference = self.point = self.token = None
        self.confirmed = False
        self.water = None

    def close(self):
        if self.token:
            with suppress(OSError):
                if airpath.PIN.read_text("utf8").startswith(self.token + " "):
                    airpath.PIN.unlink(missing_ok=True)
        self.token = None

    def choose(self, f):
        # Actor identities may prove which slots exist. Their current XYZ
        # is a roaming position, never the destination of a navigation leg.
        loaded = {f.foes.get(e) for e in f.monsters
                  if f.scanned and f.enemy_hp.get(e, 1) > 0 and f.target_hp != (e, 0)}
        candidates = []
        for key, site in self.sites.items():
            member = located(site, f)
            if member.y is None or (member.roaming and not member.exact):
                continue
            state = alive(site, f)
            candidates.append((0 if state or key in loaded else 1 if state is None else 2,
                               key != self.key, self.station.dist(member), key, member))
        if candidates:
            _, _, _, key, p = min(candidates)
            return key, XYZ(p.x, p.y, p.z)

    def update(self, f):
        if f.world != self.station.world or f.mode != "play":
            raise airpath.QueryError("world")
        # Freeze the spawn slot and its XZ for this visit. A streamed-in
        # platform may replace the coarse terrain seen from far away.
        selected = (self.key,self.reference) if self.reference else self.choose(f)
        if not selected:
            return
        key, point = selected
        if self.key == key and self.reference == point:
            water = f.deep_water if f.deep_water and f.deep_water[0] == self.token else None
            if water:
                # A finer terrain tile can replace an earlier dry result.
                # Never navigate to the old bottom while searching the bank.
                self.confirmed = False
            if self.token and f.support and f.support[0] == self.token:
                floor = XYZ(*f.support[1:])
                gap = point.y-floor.y
                if water:
                    if floor.flat(point) > 24.01 or not -1.26 <= floor.y-water[1] <= 2.51:
                        return
                elif (floor.flat(point) > .01 or not -.46 <= gap <= 96
                      or gap > 2. and point.flat(f) > 38.):
                    return
                if (self.point is None or self.point.distance(floor) > .08
                        or bool(self.water) != bool(water)):
                    self.point = floor
                self.water, self.confirmed = water, True
            return
        if not all(abs(t) <= 10000 for t in (point.x, point.y, point.z)):
            raise airpath.QueryError("query")
        self.key, self.reference = key, point
        self.token = uuid4().hex
        route_preview.write(airpath.PIN, f"{self.token} {f.world} {point.x:.6f} {point.y:.6f} {point.z:.6f}")


def remaining(points, here):
    """Retain the next unvisited turns when resuming near an airborne leg."""
    if len(points)<3:
        return
    points = [XYZ(p.x,p.y,p.z) for p in points]

    def separation(i):
        a,b = points[i-1:i+1]
        return mix(a,b,project(a,b,here)).distance(here)

    i = min(range(1,len(points)-1),key=separation)
    if separation(i)>14.:
        return
    while i<len(points)-1:
        a,b = points[i-1:i+1]
        run = a.flat(b)
        if run<.2:
            past = (here.y-b.y)*(b.y-a.y)>=0
        else:
            past = (here.x-b.x)*(b.x-a.x)+(here.z-b.z)*(b.z-a.z)>=0
        if not past and b.distance(here)>1.:
            break
        i+=1
    if i<len(points)-1:
        return [here,*points[i:]]


def walk_shoulders(f, pin):
    """Offer both sides of a blocked footpath, retaining the same spawn."""
    at = XYZ(f.x,f.y,f.z)
    distance = at.flat(pin)
    if not 3. < distance <= 16. or abs(at.y-pin.y) > 2.8:
        return ()
    dx, dz = (pin.x-at.x)/distance, (pin.z-at.z)/distance
    choices = [XYZ(at.x-dz*side,at.y,at.z+dx*side) for side in (2.2,-2.2)]
    # Live actors can push the character off a clear NavMesh. Their
    # position only orders the two sides. It never changes the destination.
    near = [p for p in f.monsters.values() if abs(p.y-at.y)<2.5 and at.flat(p)<5.]
    return sorted(choices,key=lambda q:min((q.flat(p) for p in near),default=0.),reverse=True)


def eligible(a, b, mounted):
    """Surface samples must lie inside the loaded terrain around the player."""
    d = a.flat(b)
    return (d <= (100 if mounted else MOUNT_DISTANCE)
            and abs(a.y-b.y) <= (max(4.5, .17*d) if mounted else max(FLIGHT_HEIGHT, .22*d)))


def lift_column(points):
    if len(points) < 3:
        return False
    base, gate = points[:2]
    return math.hypot(gate.x-base.x, gate.z-base.z) < .025 and gate.y > base.y+.25


def launch_target(points):
    """The pad's original vertical gate has no bearing, even after a walk."""
    if len(points) < 2:
        return None
    return next((p for p in points[1:] if math.hypot(p.x-points[0].x, p.z-points[0].z) > 1.),
                None)


def departure(points, start):
    """Move only the initial vertical gate. The flight window sweeps both new edges."""
    if not lift_column(points):
        return list(points)
    gate = points[1]
    return [start, XYZ(start.x, max(start.y, gate.y), start.z), *points[2:]]


def destination(points, pin):
    """Keep the last air approach above the chosen member, not the old centre."""
    result = list(points)
    if len(result) >= 3:
        gate, old = result[-2:]
        if math.hypot(gate.x-old.x,gate.z-old.z) < .025 and gate.y > old.y+.25:
            result[-2] = XYZ(pin.x,max(gate.y, pin.y + min(5.5,gate.y-old.y)),pin.z)
    result[-1] = pin
    return result


def flight_grades(points):
    """Split grades outside camera range before the live capsule sweep."""
    # A mount looking straight along a grade is limited to about 66 deg.
    # Leave pitch authority for the approach. Climb before crossing a ledge
    # and descend after it. Preserve both original ends and their XZ track.
    result = [points[0]]
    for a, b in pairwise(points):
        run, rise = a.flat(b), b.y-a.y
        if run > 3. and abs(rise) > max(9., 2.15*run):
            slope = 1.65*run
            if rise > 0:
                result.append(XYZ(a.x, b.y-slope, a.z))
            else:
                result.append(XYZ(b.x, a.y-slope, b.z))
        result.append(b)
    return result


def compact(points):
    """Drop dense straight samples only. Every new chord is swept before use."""
    result = [points[0]]
    start = 0
    while start < len(points)-1:
        for end in range(len(points)-1, start, -1):
            a, b = points[start], points[end]
            if all(mix(a, b, project(a, b, p)).distance(p) <= .42 for p in points[start+1:end]):
                result.append(b)
                start = end
                break
    return tuple(result)


def seconds(points, *, walk=False, board=False):
    """Compare like-for-like legs. Include vertical travel and changes of heading."""
    elapsed = 1.15 if board else 0.
    heading = None
    for a, b in pairwise(points):
        run = a.flat(b)
        length = a.distance(b)
        if length < .01:
            continue
        elapsed += length / (6. if walk else 10.)
        if run < .4:
            continue
        yaw = math.atan2(b.x-a.x, b.z-a.z)
        if heading is not None:
            elapsed += abs(math.remainder(yaw-heading, math.tau)) / math.radians(360)
        heading = yaw
    return elapsed
