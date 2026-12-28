"""Geometry-only guidance for a single recorded leg between two manual markers."""

import math
from bisect import bisect_right
from dataclasses import dataclass
from itertools import pairwise

from userdata import DEFAULT_STRICT_HEIGHT

MOUNT_DISTANCE = 42
FLIGHT_HEIGHT = 3.2
EDITED_TURN_RADIUS = 3.0
PLUNGE_HEIGHT = 30.0
PLUNGE_RADIUS = 7.0
FLOOR_TOLERANCE = 6.0
FOOT_RADIUS = 1.0
FOOT_HEIGHT = 0.50


def floor_limited(frame, height):
    # Allow for the rider's offset above terrain, never a different floor far below.
    return bool(not getattr(frame, "tracking_feet", False)
                and getattr(frame, "mount_floor", False) and 0 <= frame.y - height <= FLOOR_TOLERANCE)


@dataclass(frozen=True)
class XYZ:
    x: float
    y: float
    z: float

    def distance(self, p):
        return math.hypot(self.x - p.x, self.y - p.y, self.z - p.z)

    def flat(self, p):
        return math.hypot(self.x - p.x, self.z - p.z)


def mix(a, b, t):
    return XYZ(a.x + t * (b.x - a.x), a.y + t * (b.y - a.y), a.z + t * (b.z - a.z))


def project(a, b, p, *, cruise=False):
    dx, dy, dz = b.x - a.x, b.y - a.y, b.z - a.z
    if cruise or getattr(p, "mount_floor", False):
        # Excess altitude is allowed. A climb above the guide should not
        # advance the rider past a bend, or pin them to a downhill segment.
        flat2 = dx * dx + dz * dz
        t = min(1, max(0, ((p.x - a.x) * dx + (p.z - a.z) * dz) / flat2)) if flat2 else 1
        height = a.y + dy * t
        if (cruise and p.y >= height) or floor_limited(p, height):
            return t
    square = dx * dx + dy * dy + dz * dz
    if not square:
        return 0
    return min(1, max(0, ((p.x - a.x) * dx + (p.y - a.y) * dy + (p.z - a.z) * dz) / square))


def distinct(samples):
    pts = []
    for p in samples:
        v = XYZ(p.x, p.y, p.z)
        if not pts or v != pts[-1]:
            pts.append(v)
    if not pts:
        raise ValueError("没有录制坐标")
    return pts


def vertical_runs(points, *, ascending=False):
    """Group consecutive steep samples, bounding total lateral travel, not just endpoint drift."""
    direction = 1 if ascending else -1
    minimum = 8 if ascending else PLUNGE_HEIGHT
    start = 0
    lateral = 0.0
    for i, (a, b) in enumerate(pairwise(points)):
        distance = a.flat(b)
        gain = (b.y - a.y) * direction
        if gain > 0 and distance <= gain * 0.1:
            lateral += distance
            continue
        if lateral <= PLUNGE_RADIUS and (a.y - points[start].y) * direction >= minimum:
            yield start, i
        start, lateral = i + 1, 0.0
    if lateral <= PLUNGE_RADIUS and (points[-1].y - points[start].y) * direction >= minimum:
        yield start, len(points) - 1


def simplify(samples):
    """Bounded 3D Douglas-Peucker. Never span different F markers or edit the file."""
    pts = distinct(samples)
    # Bound CPU cost on long, noisy tracks, including tracks that double back.
    keep = set(range(0, len(pts), 160)) | {len(pts) - 1}
    pending = list(pairwise(sorted(keep)))
    while pending:
        i, j = pending.pop()
        a, b = pts[i], pts[j]
        worst = 1
        cut = None
        for k in range(i + 1, j):
            p = pts[k]
            q = mix(a, b, project(a, b, p))
            error = max(q.flat(p) / 0.75, abs(q.y - p.y) / 0.55)
            if error > worst:
                worst, cut = error, k
        if cut is not None:
            keep.add(cut)
            pending.extend(((i, cut), (cut, j)))
    return [pts[i] for i in sorted(keep)]


def bearing(a, b):
    if a.flat(b) < 0.25:
        return None
    return math.atan2(b.x - a.x, b.z - a.z)


def bend(a, b, c):
    # Bézier samples can be centimetres apart. The camera's 25 cm dead
    # zone would turn every short segment into a false 180 degree bend.
    ax, az = b.x - a.x, b.z - a.z
    bx, bz = c.x - b.x, c.z - b.z
    if math.hypot(ax, az) < 1e-6 or math.hypot(bx, bz) < 1e-6:
        return math.pi
    return math.atan2(abs(ax * bz - az * bx), ax * bx + az * bz)


class Path:
    def __init__(self, samples, *, preserve=False, cruise=False, edited=False, strict=False,
                 vertices=(), strict_height=DEFAULT_STRICT_HEIGHT):
        self.preserve = preserve
        self.strict = strict
        self.strict_height = strict_height
        self.cruise = cruise and not strict
        self.edited = edited
        self.points = distinct(samples) if preserve else simplify(samples)
        self.gates = set()
        self.hover_stops = ()
        if strict and vertices:
            def key(p):
                return round(p.x, 3), round(p.y, 3), round(p.z, 3)

            anchors = {key(v) for v in vertices}
            self.gates = {i for i, p in enumerate(self.points) if key(p) in anchors}
        self.marks = [0.0]
        for a, b in pairwise(self.points):
            self.marks.append(self.marks[-1] + a.distance(b))
        self.length = self.marks[-1]
        self.end = self.points[-1]
        self.drops = list(vertical_runs(self.points))
        self.climbs = list(vertical_runs(self.points, ascending=True))

    def deviation(self, point, f):
        if (self.cruise and f.y >= point.y) or floor_limited(f, point.y):
            return point.flat(f)
        return point.distance(f)

    def corner(self, i):
        if not 0 < i < len(self.points) - 1:
            return False
        a, b, c = self.points[i - 1 : i + 2]
        # A crest or trough can be a straight line on the overhead chart.
        if self.strict and (i in self.gates or (b.y - a.y) * (c.y - b.y) < 0):
            return True
        return bend(a, b, c) > math.radians(48)

    def near_hover(self, p):
        return any(stop.distance(p) < 12 for stop in self.hover_stops)

    def at_turn(self, p, f, tolerance=1.5):
        if self.near_hover(p):
            # Consecutive knots in a covered entrance can be <1 m apart.
            return p.flat(f) <= 0.30 and (abs(p.y-f.y) <= 0.20 or floor_limited(f, p.y))
        if getattr(f, "tracking_feet", False):
            return p.flat(f) <= FOOT_RADIUS and abs(p.y-f.y) <= min(FOOT_HEIGHT, self.strict_height)
        if self.strict:
            radius = EDITED_TURN_RADIUS if self.edited else tolerance
            return p.flat(f) <= radius and (abs(p.y - f.y) <= self.strict_height or floor_limited(f, p.y))
        if self.edited and self.cruise:
            return p.flat(f) <= EDITED_TURN_RADIUS and p.y - f.y <= 1.5
        return self.deviation(p, f) <= tolerance

    def segment(self, s):
        return max(0, min(len(self.points) - 2, bisect_right(self.marks, s) - 1))

    def at(self, s):
        if s <= 0:
            return self.points[0]
        if s >= self.length:
            return self.end
        i = self.segment(s)
        return mix(
            self.points[i],
            self.points[i + 1],
            (s - self.marks[i]) / (self.marks[i + 1] - self.marks[i]),
        )

    def forward_contact(self, f, s, *, stop_at=None, include_current=False, previous=None):
        """Return progress on a segment actually occupied by the rider.

        Prefer the first matching segment at a crossing. Extending the old
        tangent or passing over another floor does not establish contact.
        """
        start = self.segment(s)
        end = len(self.points)-1 if stop_at is None else stop_at
        if start >= end or (start+1 == end and not include_current):
            return None
        feet = getattr(f, "tracking_feet", False)
        tolerance = min(self.strict_height, FOOT_HEIGHT if feet else 1.1)
        hit = self._line_contact(f, start, end, tolerance)
        # At sprint speed both frames can lie outside the line's radius.
        # Interpolate only short, continuous samples of the same actor.
        if (hit is None and previous is not None and previous.motion_ms is not None
                and f.motion_ms is not None and 0 < f.motion_ms-previous.motion_ms <= 260
                and previous.world == f.world and previous.current == f.current
                and previous.mount == f.mount and previous.mount_entity == f.mount_entity
                and not (previous.in_battle or f.in_battle)):
            distance = math.dist((previous.x,previous.y,previous.z),(f.x,f.y,f.z))
            if .4 < distance <= .036*(f.motion_ms-previous.motion_ms):
                steps = math.ceil(distance/.3)
                for j in range(steps-1,0,-1):
                    hit = self._line_contact(mix(previous,f,j/steps), start, end, tolerance)
                    if hit is not None:
                        break
        if hit is None or (not include_current and hit <= self.marks[start+1]):
            return None
        return max(s,hit)

    def _line_contact(self, f, start, end, tolerance):
        for i in range(start, end):
            a, b = self.points[i:i+2]
            # Most samples are on the current segment. Reject distant
            # segments cheaply when recovering from a sideways detour.
            if (not min(a.x,b.x)-FOOT_RADIUS <= f.x <= max(a.x,b.x)+FOOT_RADIUS
                    or not min(a.z,b.z)-FOOT_RADIUS <= f.z <= max(a.z,b.z)+FOOT_RADIUS
                    or not min(a.y,b.y)-tolerance <= f.y <= max(a.y,b.y)+tolerance):
                continue
            t = project(a, b, f)
            point = mix(a, b, t)
            tight = self.near_hover(point)
            if (point.flat(f) > (.30 if tight else FOOT_RADIUS)
                    or abs(point.y-f.y) > (min(.20,tolerance) if tight else tolerance)):
                continue
            return self.marks[i] + t * (self.marks[i+1]-self.marks[i])
        return None

    def nearest_flat(self, f, minimum=0.0):
        """Project onto this leg in XZ, retaining the first station at a crossing."""
        best = min(self.length, max(0.0, minimum))
        if self.strict and getattr(f, "tracking_feet", False) and len(self.points) > 1:
            # A nearby return branch can be on the far side of a wall.
            # Resume on the current checked edge until its end is reached.
            i = self.segment(best)
            a, b = self.points[i:i+2]
            mark = self.marks[i+1]
            station = self.marks[i] + project(a,b,f) * (mark-self.marks[i])
            if self.corner(i+1) and not self.at_turn(b, f):
                station = min(station, math.nextafter(mark, 0))
            return max(best, station)
        distance = self.at(best).flat(f)
        for i, (a, b) in enumerate(pairwise(self.points)):
            if self.marks[i + 1] <= minimum:
                continue
            dx, dz = b.x - a.x, b.z - a.z
            length2 = dx * dx + dz * dz
            if not length2:
                continue
            t = min(1.0, max(0.0, ((f.x - a.x) * dx + (f.z - a.z) * dz) / length2))
            if self.marks[i] < minimum:
                t = max(t, (minimum - self.marks[i]) / (self.marks[i + 1] - self.marks[i]))
            error = math.hypot(f.x - (a.x + t * dx), f.z - (a.z + t * dz))
            if error < distance:
                distance = error
                best = self.marks[i] + t * (self.marks[i + 1] - self.marks[i])
        return best

    def locate(self, f, s, joining=False, *, stop_at=None, previous=None):
        """Reacquire an occupied line, otherwise track locally in route order."""
        limit = s + (16 if joining else 7)
        start = self.segment(s)
        contact = self.forward_contact(f, s, stop_at=stop_at, include_current=True, previous=previous)
        if contact is not None and (contact > limit or self.segment(contact) > start):
            return contact
        best = s
        dist = self.deviation(self.at(s), f)
        for i in range(start, len(self.points) - 1):
            if self.marks[i] >= limit:
                break
            a, b = self.points[i : i + 2]
            if i > start and self.corner(i) and not self.at_turn(a, f, 1.6):
                break
            candidate = min(
                limit,
                self.marks[i]
                + project(a, b, f, cruise=self.cruise) * (self.marks[i + 1] - self.marks[i]),
            )
            # Without an actual line contact keep the upcoming turn active.
            if candidate >= self.marks[i + 1] and self.corner(i + 1) and not self.at_turn(b, f, 1.6):
                candidate = math.nextafter(self.marks[i + 1], 0)
            if candidate < s:
                continue
            q = self.at(candidate)
            if joining and abs(q.y - self.points[0].y) > 2.5:
                break
            error = self.deviation(q, f)
            if error < dist or (error == dist and not a.flat(b) and (self.cruise or floor_limited(f, q.y))):
                best, dist = candidate, error
        # At a hairpin the inbound and outbound projections can be equally close.
        # Consume the vertex once inside its arrival tolerance.
        edge = self.segment(best) + 1
        if (
            edge < len(self.points) - 1
            and (
                self.marks[edge] - best <= 1.5
                or (self.edited and (self.cruise or self.strict) and self.corner(edge)
                    and self.marks[edge] - best <= EDITED_TURN_RADIUS)
            )
            and self.at_turn(self.points[edge], f)
        ):
            return self.marks[edge]
        return best

    def ahead(self, s, span):
        """Yield vertices within range plus the interpolated horizon."""
        end = min(self.length, s + span)
        for j in range(self.segment(s) + 1, len(self.points)):
            if self.marks[j] >= end:
                break
            yield self.marks[j], self.points[j]
        yield end, self.at(end)

    def elevation(self, s, y, span=12):
        return max(abs(p.y - y) for _, p in self.ahead(s, span))

    def straight(self, s, *, airborne=False):
        """Available runway until a bend, a landing column or a steep ramp."""
        start = self.at(s)
        course = None
        previous = start
        for station, p in self.ahead(s, 55):
            # A steady grade can be flown under boost, even when the
            # overall height change exceeds a ground dash's tolerance.
            if airborne and abs(p.y - previous.y) > 0.4 * p.flat(previous) + 0.03:
                return previous.flat(start)
            previous = p
            if not airborne and abs(p.y - start.y) > 2.8:
                return min(station - s, 2.8 * (station - s) / abs(p.y - start.y))
            i = bisect_right(self.marks, station) - 1
            if (
                station == self.marks[i]
                and 0 < i < len(self.points) - 1
                and bend(*self.points[i - 1 : i + 2]) > math.radians(12 if airborne or self.preserve else 28)
            ):
                return start.flat(p) if airborne else station - s
            yaw = bearing(start, p)
            if course is None:
                course = yaw
            elif yaw is None or abs(math.remainder(yaw - course, math.tau)) > 0.38:
                return start.flat(p) if airborne else station - s
        return start.flat(previous) if airborne else min(55, self.length - s)

    def target(self, f, s, air):
        """Pure pursuit with shorter lookahead off-track and a hard corner gate."""
        foot = self.at(s)
        if foot.flat(f) > 6:
            return foot, bearing(XYZ(f.x, f.y, f.z), foot)
        span = max(2.5, (6.5 if air else 4.2) - 0.6 * foot.flat(f))
        for station, p in self.ahead(s, span):
            i = bisect_right(self.marks, station) - 1
            if station == self.marks[i] and self.corner(i) and not self.at_turn(p, f):
                break
        # Keep camera parallel to the track even when correcting a lateral error.
        if self.length - s < 3 and p.flat(f) < 4:
            return p, None
        j = self.segment(s)
        behind = max(0, s - 1.3)
        if self.corner(j):
            behind = max(behind, self.marks[j])
        return p, bearing(self.at(behind), p)

    def duration(self):
        fly = (
            self.length > MOUNT_DISTANCE
            or max(p.y for p in self.points) - min(p.y for p in self.points) > FLIGHT_HEIGHT
        )
        if not fly:
            return self.length / 7
        return 3 + sum(
            math.hypot(a.flat(b) / 11, (b.y - a.y) / 6) for a, b in pairwise(self.points)
        )
