"""Request a flight corridor from the active game's read-only navigation queries."""

import math
from recovery import clock as time
from contextlib import suppress
from dataclasses import dataclass
from itertools import pairwise
from uuid import uuid4

import route_preview
import terrain_routes
from boss_avoid import crosses
from bridge import Endpoint
from following import Path, XYZ, mix, project
from model import ROOT

RADIUS = 3.5
# Leave a little for delayed key-up inside the extra 2.4 m / 1.65 m
# swept in airpath.lua. These are tracking limits, not the rider's size.
TRACK_XZ = 2.15
TRACK_Y = 1.45
MAX_LIFT = 11.0  # airpath.lua permits 22 half-metre steps with no lateral input.
ALTITUDE = terrain_routes.ALTITUDE
DISABLED = terrain_routes.DISABLED
REQUEST = route_preview.FOLDER / "airpath.request"
SWEEP = route_preview.FOLDER / "airpath.sweep"
PIN = route_preview.FOLDER / "airpath.pin"


def occupants(frame):
    """A change of rider or mount invalidates the measured collision envelope."""
    return (getattr(frame, "current", None), getattr(frame, "mount", None),
            getattr(frame, "mount_entity", None))


def within_track(a, b, frame):
    """Is any point of this checked chord close enough in both XZ and Y?"""
    # The shortest 3-D projection can have excessive Y error on a diagonal
    # even when the same position is well within the swept boxes.
    dy = b.y - a.y
    if abs(dy) < 1e-6:
        if abs(frame.y - a.y) > TRACK_Y:
            return False
        lo, hi = 0.0, 1.0
    else:
        t, span = (frame.y - a.y) / dy, TRACK_Y / abs(dy)
        lo, hi = max(0.0, t - span), min(1.0, t + span)
        if lo > hi:
            return False
    dx, dz = b.x - a.x, b.z - a.z
    x, z = frame.x - a.x, frame.z - a.z
    t = min(hi, max(lo, (x * dx + z * dz) / max(1e-12, dx * dx + dz * dz)))
    return math.hypot(x - t * dx, z - t * dz) <= TRACK_XZ


@dataclass(frozen=True)
class Vertex:
    x: float
    y: float
    z: float
    status: str

    def distance(self, p):
        return math.hypot(self.x - p.x, self.y - p.y, self.z - p.z)


@dataclass(frozen=True)
class Corridor:
    raw_count: int
    narrow: int
    points: tuple[Vertex, ...]
    landing: XYZ | None = None
    hover: XYZ | None = None
    ground: tuple[XYZ, ...] = ()
    walk_at: int | None = None
    board_at: int | None = None

    @property
    def length(self):
        return sum(p.distance(q) for p, q in zip(self.points, self.points[1:]))

    @property
    def confirmed(self):
        length = 0
        for p, q in zip(self.points, self.points[1:]):
            if q.status != "CLEAR":
                break
            length += p.distance(q)
        return length

    def prefix(self):
        """Only the continuous checked part may be used for movement."""
        points = []
        for v in self.points:
            if v.status == "UNKNOWN":
                break
            points.append(XYZ(v.x, v.y, v.z))
        return points


ERRORS = {
    "no_path": "游戏未返回可用的空中路线",
    "world": "当前世界与目标不符",
    "partial": "游戏只返回了部分路线，无法抵达目标",
    "start": "未找到可直升并转向的飞行通道",
    "launch": "起点需要保留起飞段",
    "contact": "交互点需要保留末段",
    "floor": "落脚位置与附近地面尚未吻合",
    "no_exit": "未找到可展开坐骑的步行出口",
    "goal": "目标上方净空不足，请另选落点",
    "long": "路线过长，请选择近一些的目标",
    "blocked": "当前候选路线无法留足坐骑空间",
    "collision": "原路径与地形或障碍物碰撞，未找到安全绕行",
    "changed": "复查时发现障碍，已放弃路线",
    "moved": "规划时角色移动或切图，请停稳后再试",
    "unloaded": "路段地形尚未完全加载",
    "request": "地形查询请求无效",
    "query": "游戏碰撞查询不可用",
    "rig": "未取得角色与坐骑的完整碰撞体",
    "timeout": "地形查询超时",
}


class QueryError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(ERRORS.get(code, f"地形查询异常 · {code[:120]}"))


@dataclass(frozen=True)
class Inspection:
    status: str
    edge: int
    contact: str = ""
    margin: float = 0.


@dataclass(frozen=True)
class PassagePlan:
    flight: tuple[XYZ, ...]
    walk: tuple[XYZ, ...] = ()
    resume: tuple[XYZ, ...] = ()
    source: str = ""

    @property
    def length(self):
        return sum(a.distance(b) for a, b in pairwise(self.flight + self.walk + self.resume))


@dataclass(frozen=True)
class Obstruction:
    edge: tuple[XYZ, XYZ]
    at: float
    beyond: float
    contact: str


class FlightWindow:
    """Prove contiguous coverage ahead of the follower, including every bend."""

    def __init__(self, path, end, zones, *, arrival=None):
        self.path = path
        self.end = end
        self.zones = zones
        self.arrival = arrival
        self.query = self.rig = self.safe = self.blocked = self.marks = None
        self.turn = self.turn_index = self.denied = None
        self.passed = None
        self.original = None
        self.splice = 0.
        self.repair = None
        self.bridges = None
        self.contact_probe = self.contact_origin = self.contact_target = None
        self.contact_count = 0
        self.contact_start = self.contact_last = None
        self.repairs = 0
        self.arc_query = None
        self.arc_trials = {}
        self.stop_required = False
        self.recheck_at = 0.
        self.retry = 0.
        self.missing = None

    def close(self):
        self.bridges = None
        self.close_contact()
        self.close_arc()
        if self.repair:
            self.repair.close()
            self.repair = None
        if self.query is not None:
            self.query.close()
            self.query = None
        self.close_turn()

    def close_contact(self):
        if self.contact_probe:
            self.contact_probe.close()
        self.contact_probe = self.contact_origin = self.contact_target = None
        self.contact_count = 0
        self.contact_start = self.contact_last = None

    def wall_contact(self, frame, index, progress):
        """A low speed alone is never evidence of a blocked passage."""
        if (self.turn or self.query or self.repair or self.blocked or self.arc_query
                or not frame.mount_feet or frame.motion_ms is None):
            self.close_contact()
            return
        here = XYZ(*frame.mount_feet)
        mark = self.path.marks[index]
        target = self.approach(here,self.path.points[index],mark)
        key = self.path,index,occupants(frame)
        stamp = frame.motion_ms
        if self.contact_last == stamp:
            return
        if (self.contact_target != key or self.contact_origin.distance(here) > .25
                or not 0 < stamp-self.contact_last <= 350):
            self.close_contact()
            self.contact_origin, self.contact_target = here,key
        self.contact_last = stamp
        if self.contact_probe:
            result = self.contact_probe.check(frame)
            if result is None:
                return
            self.contact_probe.close()
            self.contact_probe = None
            if result.status != "HIT":
                self.close_contact()
                return
            if not self.contact_count:
                self.contact_start = stamp
            self.contact_count += 1
            if self.contact_count >= 3 and stamp-self.contact_start >= 260:
                self.close_contact()
                contact = result.contact
                if contact == "END" and here.distance(target) > 2.25:
                    contact = "LINE"
                return Obstruction((here,target),progress,mark,contact)
        length = here.distance(target)
        if length < .05:
            self.close_contact()
            return
        end = mix(here,target,min(1.,2.25/length))
        self.contact_probe = Passage(frame,(here,end),self.zones)
        self.contact_probe.begin()

    def close_turn(self):
        if self.turn is not None:
            self.turn.close()
            self.turn = self.turn_index = None

    def close_arc(self):
        if self.arc_query is not None:
            self.arc_query.close()
            self.arc_query = None

    def round_ahead(self, frame, progress):
        """Keep following the proven route while testing a rounded turn ahead."""
        path = self.path
        if (self.query or self.turn or self.blocked or self.repair or self.original or self.contact_probe
                or self.safe is None or not frame.mount_feet):
            self.close_arc()
            return
        if self.arc_query:
            i, entry, angle, cut = self.arc_info
            if progress >= entry or self.arc_path is not path:
                self.close_arc()
                return
            result = self.arc_query.check(frame)
            if result is None:
                return
            arc = self.arc_query.points
            self.close_arc()
            if result.status == "CLEAR":
                pts = [*path.points[:i], *arc, *path.points[i+1:]]
                leg = Path(pts, preserve=True, strict=True, strict_height=path.strict_height,
                           vertices=pts[1:-1])
                leg.hover_stops = path.hover_stops
                leg.rounded = path.rounded.union(arc)
                leg.drops.clear()
                leg.climbs.clear()
                # Only the replaced section changes length. Preserve all
                # checked coverage, the walk gate and prior progress.
                change = leg.length-path.length
                self.safe += change
                self.end += change
                self.path = leg
                self.passed = self.denied = None
                return angle, cut
        for i in range(path.segment(progress)+1, len(path.points)-1):
            if path.marks[i]-progress > 38 or path.marks[i] >= min(self.end, self.safe):
                break
            b = path.points[i]
            trial = self.arc_trials.get(b, 0)
            if trial >= 2:
                continue
            plan = path.corner_arc(i, .65 if trial else 1.)
            if not plan:
                continue
            arc, angle, cut = plan
            entry = path.marks[i]-b.distance(arc[0])
            exit_at = path.marks[i]+b.distance(arc[-1])
            if entry < progress+2. or exit_at > min(self.end,self.safe):
                continue
            if self.arrival and self.end-exit_at < self.arrival[0]:
                continue
            self.arc_trials[b] = trial+1
            if any(crosses(p,q,z) for p,q in pairwise(arc) for z in self.zones):
                continue
            self.arc_info = i, entry, angle, cut
            self.arc_path = path
            self.arc_query = Passage(frame, arc, self.zones)
            self.arc_query.begin()
            return

    def reset(self):
        self.close()
        self.safe = self.blocked = self.rig = self.missing = self.marks = None
        self.stop_required = False
        self.recheck_at = 0.
        self.denied = None
        self.retry = 0.

    def retarget(self, frame, progress, point):
        """Keep checked turns up to the changed final chord. Never restore a stale pin."""
        from ground_route import destination

        old = self.path
        self.close()
        self.original = self.blocked = self.denied = self.missing = self.passed = None
        self.stop_required = False
        self.retry = self.recheck_at = 0.
        points = destination(old.points, point)
        # Moving a spawn to the bank also moves its approach from above.
        # Retain verified clearance only through the last unchanged vertex.
        changed_gate = len(points) > 2 and points[-2] != old.points[-2]
        start = old.marks[-3 if changed_gate else -2]
        split = min(self.safe or 0.,progress+26.,old.marks[-2 if changed_gate else -1]-5.)
        if (progress >= start and split-progress >= 14.
                and point.flat(frame) > 25. and old.at(split).flat(point) > 9.):
            # A newly streamed spawn changes only the end of this chord.
            # Keep flying on the checked prefix while the replacement is
            # swept from the exact split point.
            tail = points[-2:] if changed_gate else [point]
            points = [p for p,m in zip(old.points,old.marks) if m < split-.001]
            points.extend((old.at(split),*tail))
            self.safe = split
        elif progress < start and points[-2].distance(point) > .05:
            if self.safe is not None:
                self.safe = min(self.safe, start)
        else:
            here = XYZ(*frame.mount_feet)
            keep_gate = changed_gate and progress < old.marks[-2] and here.flat(point) > 3.
            points = [here, *points[-2:]] if keep_gate else [here, point]
            self.safe = progress = 0.
        self.path = Path(points, preserve=True, strict=True, strict_height=old.strict_height,
                         vertices=points[1:-1])
        self.end = self.path.length
        self.marks = None
        return progress

    def approach(self, a, b, station):
        """The pin is always valid. Sweep until the actual arrival envelope.

        Only the last approach ends inside that envelope. Intermediate
        vertices, walk gates and streaming boundaries need full clearance.
        """
        if not self.arrival or station < self.end-1e-7:
            return b
        radius,height = self.arrival
        inside = min(1., radius/max(1e-8,a.flat(b)), height/max(1e-8,abs(a.y-b.y)))
        return mix(a,b,1.-inside)

    def overrun(self, frame, index):
        """Latch a crossing until the path or the active vertex changes."""
        key = self.path, index
        if self.passed != key and self.path.beyond_vertex(frame,index):
            self.passed = key
            self.crossed_at = time.monotonic()
            self.denied = None
        return self.passed == key

    def redirect(self, frame, index, progress):
        """Install a temporary checked chord. Return its progress, or None."""
        path = self.path
        if index != self.turn_index:
            self.close_turn()
        passed = self.overrun(frame,index)
        if (passed and self.blocked and not self.stop_required and self.safe is not None
                and self.safe-progress > 21. and path.marks[index] < self.safe
                and not within_track(path.points[index],path.points[index+1],frame)):
            # A distant repair and an immediate intercept share one query
            # channel. Leave the verified prefix intact, give the passing
            # rider first use, then re-sweep from the same obstruction.
            self.close()
            self.blocked = None
            self.recheck_at = 0.
            self.retry = 0.
        if self.query or self.blocked or self.contact_probe:
            self.close_turn()
            return
        if self.arc_query:
            if not passed:
                return
            self.close_arc()
        here = XYZ(*frame.mount_feet)
        if self.denied and self.denied[0] == index and self.denied[1].distance(here) < (.35 if passed else 2.):
            return
        if self.turn:
            result = self.turn.check(frame)
            if result is None:
                return
            self.close_turn()
            if not result:
                self.denied = index, here
                return
            k, origin, *via = result
            mark = self.targets[k-1]
            # Repeatedly translating a checked interval can put its end
            # one floating point step before the actual vertex. Snap only
            # this numerical noise; never add a microscopic return edge.
            next_mark = path.marks[path.segment(mark)+1]
            if 0 < next_mark-mark < 1e-7:
                mark = next_mark
            join = path.at(mark)
            lead = via[0] if via else join
            t = project(origin, lead, here)
            if (mark <= progress or not within_track(origin,lead,here)
                    or here.distance(lead) < .35 or (via and (
                        t >= 1. or self.turn_endpoints[k-1].distance(join) > .001))):
                return
            if (not via and path.column(index+1) and mark == path.marks[index+1]
                    and path.points[index].flat(here) <= 3.):
                # The cast confirms the entrance. Retain the original
                # column so its controller can apply Space or Ctrl directly.
                self.denied = None
                return path.marks[index]
            # Every edge to the join was checked together. Preserve the exact
            # downstream coordinates and translate their verified interval.
            tail = path.points[path.segment(mark)+1:] if mark < path.length else ()
            pts = [origin, *via, join, *tail]
            leg = Path(pts, preserve=True, strict=True, strict_height=path.strict_height, edited=path.edited,
                       vertices=pts[1:-1])
            leg.hover_stops = path.hover_stops
            leg.rounded = path.rounded.intersection(leg.points)
            leg.drops.clear()
            leg.climbs.clear()
            old_end = self.end
            if self.original:
                # A temporary intercept can itself be missed. Flatten the
                # new splice directly onto the untouched system path.
                source, end, start = self.original
                absolute = end if abs(mark-old_end) < 1e-7 else start + (mark-self.splice)
                self.original = source, end, absolute
            else:
                self.original = path, old_end, mark
            self.path = leg
            self.splice = leg.marks[1+len(via)]
            self.end = leg.length if abs(old_end-path.length) < 1e-7 else self.splice + (old_end-mark)
            self.safe = self.end if self.safe >= old_end-1e-7 else self.splice + (self.safe-mark)
            self.denied = None
            return t * leg.marks[1]
        self.targets = path.recovery_marks(frame, progress, index, min(self.safe,self.end), passed=passed)
        if self.original:
            self.targets = tuple(m for m in self.targets if m >= self.splice)
        if not self.targets:
            return
        self.turn_endpoints = tuple(self.approach(here,path.at(m),m) for m in self.targets)
        self.turn = Passage(frame, (here, *self.turn_endpoints), self.zones, kind="AHEAD")
        self.turn_index = index
        self.turn.begin()

    def resume(self, progress):
        """Restore the original system path and its station numbers on contact."""
        if not self.original or self.blocked or progress < self.splice:
            return
        self.close()
        prefix = self.splice
        self.path, self.end, mark = self.original
        self.original = self.denied = None
        if self.safe is not None:
            self.safe = mark + (self.safe-prefix)
        return mark + (progress-prefix)

    def forward_join(self, here, mark):
        """Retire any extra corners crossed while braking or leaving a wall."""
        path = self.path
        while mark < self.end-.01:
            i = path.segment(mark)+1
            a, b = path.points[i-1:i+1]
            if path.near_hover(a) or path.near_hover(b) or path.column(i):
                break
            p = path.at(mark)
            if p.flat(here) > 20.:
                break
            past = (here.x-p.x)*(b.x-a.x)+(here.z-p.z)*(b.z-a.z)
            if past < 0 and p.flat(here) > 1.:
                break
            # Only the chosen join changes. The new link from the actual
            # feet must still pass the normal capsule and line sweeps.
            next_mark = min(self.end, path.marks[i])
            if next_mark <= mark:
                break
            mark = next_mark
        return mark

    def beyond_obstacle(self, hit, start):
        """Find a join past a cluster of unsafe vertices, leaving the goal fixed."""
        if hit.contact not in ("START", "END", "REJOIN","LINE") or hit.beyond >= self.end:
            return
        if hit.contact == "LINE" and hit.beyond-start <= 94:
            # A simple one-/two-bend search can fail on a cluster. Keep its
            # endpoints for a graph search before extending the same chord.
            yield hit.beyond,self.path.at(hit.beyond)
        for span in (18., 32.):
            join = min(self.end-3., hit.beyond+span, start+93.)
            if join <= hit.beyond+2.:
                return
            p = self.path.at(join)
            # Try the original grade first. MEND evaluates both sides
            # of the obstacle before accepting a change in height.
            for height in (0., 1.5, -1.5, 3.5):
                yield join, XYZ(p.x, p.y+height, p.z)
            if join < hit.beyond+span:
                return

    def repair_ahead(self, frame, progress, *, terminal):
        """Compute a replacement ahead of the rider, on the checked prefix.

        True installs it, None continues on the safe portion, False requires
        a stop and the full air / ground fallback.
        """
        hit, path = self.blocked, self.path
        landing = terminal and hit.beyond == self.end
        if not self.repair:
            if progress < self.recheck_at and hit.at-progress > 20:
                return None
            if hit.at-progress < 16 or self.repairs >= 14:
                return False
            self.close_turn()
            self.cut = min(hit.at, progress+(36. if landing else 24.))
            self.join = hit.beyond
            if hit.contact == "END" and self.join < self.end:
                # The rolling window can end inside an obstacle mid-edge.
                # Keep the proven lead-in, including any previous cave turns.
                # A long chord starting near the rider can cross another wall.
                self.cut = hit.at
                self.join = min(self.end, path.marks[path.segment(self.join)+1], self.join+18)
            mode = "MEND"
            if hit.contact == "LINE":
                mode, self.cut = "OPTIONS", hit.at
            if (terminal and self.arrival and self.arrival[1] == 100.
                    and self.join == self.end and hit.contact == "END"):
                # A blocked arrival gate is optional. Query the reachable
                # disc ahead of time, before the rider runs out of runway.
                mode = "LAND"
            if self.join-self.cut > 94:
                return False
            marks = self.stations(self.cut, self.join)
            if marks[-1] < self.join:
                return False
            part = [path.at(m) for m in marks]
            part[-1] = self.approach(part[-2],part[-1],self.join)
            if mode == "LAND":
                part = [part[0],path.end]
            if part[-1].distance(part[-2]) < .001:
                part.pop()
                if len(part) < 2:
                    return False
            self.repair = Passage(frame, part, self.zones, kind=mode)
            self.bridges = self.beyond_obstacle(hit,self.cut)
            self.repair.begin()
            return None
        mode = self.repair.kind
        try:
            answer = self.repair.check(frame)
        except QueryError as exc:
            if exc.code not in ("blocked","no_exit","goal","floor","changed","unloaded"):
                raise
            answer = False
        if answer is None and self.cut-progress > 10:
            return None
        self.repair.close()
        self.repair = None
        if not answer or self.cut-progress < 3:
            if answer is False and self.cut-progress >= 9 and self.bridges:
                candidate = next(self.bridges, None)
                if candidate is not None:
                    self.join, point = candidate
                    self.repair = Passage(frame, (path.at(self.cut),point), self.zones,kind="MEND")
                    self.repair.begin()
                    return None
            if landing and hit.at-progress > 28:
                # Terminal geometry can still be streaming. Advance on the
                # checked prefix, then retry from a closer point in flight.
                self.recheck_at = min(progress+12., hit.at-22.)
                return None
            return False
        plan = answer[0][1] if mode == "OPTIONS" else answer
        prefix = [p for p,m in zip(path.points,path.marks) if m < self.cut-.002]
        tail = [p for p,m in zip(path.points,path.marks) if m > self.join+.002]
        # Keep the exact original endpoints of the verified chords. The
        # scanner rounds its output to millimetres for display.
        self.bridges = None
        bridge = [path.at(self.cut), *plan.flight[1:-1], path.at(self.join)]
        if self.arrival and self.join == self.end and plan.flight[-1].distance(bridge[-1]) > .002:
            bridge.insert(-1,plan.flight[-1])
        elif self.join < self.end and plan.flight[-1].distance(bridge[-1]) > .002:
            # The next sweep begins at the actual, checked join, never at
            # the blocked old vertex underneath it.
            bridge[-1] = plan.flight[-1]
        pts = [*prefix,*bridge,*tail]
        leg = Path(pts, preserve=True, strict=True, strict_height=path.strict_height,
                   edited=path.edited, vertices=pts[1:-1])
        if len(leg.points) != len(pts):
            return False
        leg.hover_stops = path.hover_stops
        leg.drops.clear()
        leg.climbs.clear()
        self.repairs += 1
        self.recheck_at = 0.
        self.path = leg
        self.safe = leg.marks[len(prefix)+len(bridge)-1]
        self.end = leg.length if self.end == path.length else self.safe + (self.end-self.join)
        self.original = self.blocked = self.denied = self.missing = None
        self.retry = 0.
        return True

    def stations(self, start, stop):
        # Split long straight lines only for streaming. Never interpolate
        # across a turn, or leave an unchecked gap at a window boundary.
        values = [start]
        for mark in self.path.marks[self.path.segment(start)+1:]:
            if mark >= stop:
                break
            values.append(mark)
            if len(values) == 97:
                return values
        values.append(stop)
        return values

    def check(self, frame, progress):
        rig = occupants(frame)
        if self.rig != rig or (self.safe is not None and progress > self.safe + .01):
            self.reset()
            self.rig = rig
            self.safe = progress
        now = time.monotonic()
        if self.query:
            result = self.query.check(frame)
            if result is not None:
                i = result.edge
                if result.status == "HIT":
                    self.blocked = Obstruction(self.query.points[i-1:i+1], self.marks[i-1],
                                               self.marks[i], result.contact)
                if result.status == "UNKNOWN":
                    self.retry = now + .3
                    if self.missing is None or self.safe < self.marks[i-1]:
                        self.missing = now
                else:
                    self.missing = None
                self.safe = self.marks[i if result.status == "CLEAR" else i-1]
                self.close()
        if self.blocked:
            return self.blocked
        if self.safe >= self.end and self.query is None and self.missing is None and self.marks:
            return True
        if self.missing is not None and now - self.missing > 6:
            raise QueryError("unloaded")
        if (self.turn and self.passed == (self.path, self.turn_index)
                and self.safe-progress > 17. and now-self.crossed_at < .35):
            return True
        if not self.query and now >= self.retry and self.safe - progress <= 42 and not self.contact_probe:
            self.close_turn()
            self.close_arc()
            stop = min(self.end, progress+84)
            # Prefer a nearby real junction to an artificial cut right
            # beside it. A repaired leg must not acquire a tiny return bend.
            next_mark = self.path.marks[self.path.segment(stop)+1]
            if stop < next_mark <= min(self.end, progress+93):
                stop = next_mark
            self.marks = self.stations(self.safe, stop)
            points = [self.path.at(m) for m in self.marks]
            if self.safe == progress:
                # A takeoff, remount, interrupt or rejoin can replace the
                # first part of a saved edge. Sweep the actual connector.
                points[0] = XYZ(*frame.mount_feet)
            points[-1] = self.approach(points[-2],points[-1],self.marks[-1])
            if self.arrival and points[-1].distance(points[-2]) < .001:
                # The vertical remainder is wholly inside the arrival
                # cylinder. Drop permission is evaluated on the live frame.
                if len(points) == 2:
                    self.safe = self.marks[-1]
                    return True
                points.pop()
                self.marks.pop(-2)
            self.query = Passage(frame, points, self.zones)
            self.query.begin()
        # Leave braking distance even when the next tile takes several
        # frames to arrive. Normally the next answer is ready far earlier.
        return self.safe - progress > 12.


class Passage:
    """A bounded read-only check, independent of pending editor work."""

    def __init__(self, frame, points, zones=(), *, kind="SWEEP"):
        self.world = frame.world
        self.rig = occupants(frame)
        self.mount_below = frame.mount_below
        self.points = tuple(points)
        self.zones = tuple(zones)
        self.kind = kind
        self.token = uuid4().hex
        if not frame.foot_sweep or frame.mode != "play" or not 2 <= len(self.points) <= (128 if kind=="ROUTES" else 98):
            raise QueryError("query")
        if kind not in ("SWEEP", "CROSS", "FINISH", "STRIDE", "MEND", "OPTIONS", "AHEAD", "GLIDE", "BOARD",
                        "LAND", "HYBRID", "EXIT", "WALKTO", "SHORTCUT", "PREFIX", "NOSE", "PADS", "PERCH", "BESIDE", "REJOIN", "ROUTES"):
            raise QueryError("request")
        if kind == "ROUTES":
            if len(self.points) % 2:
                raise QueryError("request")
            return
        if kind == "PERCH" and (not 3 <= len(self.points) <= 51 or any(
                p.flat(self.points[-1]) > 2.001 or not 0 <= p.y-self.points[-1].y <= 5.001
                for p in self.points[1:-1])):
            raise QueryError("request")
        if kind == "BESIDE" and (not 3 <= len(self.points) <= 51 or any(
                not 1.2 <= p.flat(self.points[-1]) <= 3.5 or not -3 <= p.y-self.points[-1].y <= 7
                for p in self.points[1:-1])):
            raise QueryError("request")
        if kind=="NOSE" and len(self.points)!=2:
            raise QueryError("request")
        if kind=="PREFIX" and (len(self.points)!=2 or not 95.99<=self.points[0].flat(self.points[1])<=96.01):
            raise QueryError("request")
        if kind == "EXIT" and (len(self.points)<3 or any(
                not 3.25 <= p.flat(self.points[0]) <= 9.75 or abs(p.y-self.points[0].y) > .01
                for p in self.points[1:-1])):
            raise QueryError("request")
        if kind in ("GLIDE","WALKTO") and (not frame.surface_nav or
                len(self.points) not in ((2,3) if kind=="WALKTO" else (2,))):
            raise QueryError("request")
        if kind == "WALKTO" and (frame.mounted or not frame.grounded or frame.swimming):
            raise QueryError("request")
        if kind == "WALKTO" and len(self.points)==3 and not 1.9 <= self.points[0].flat(self.points[1]) <= 2.5:
            raise QueryError("request")
        if kind == "BOARD" and (frame.mounted or not frame.surface_nav
                                or any(not 2 <= p.flat(self.points[0]) <= 8.5 for p in self.points[1:])):
            raise QueryError("request")
        if (kind not in ("STRIDE", "GLIDE", "BOARD","WALKTO") or frame.mounted) and (not frame.mounted or not frame.mount_feet):
            raise QueryError("rig")

    def begin(self):
        def point(p):
            if not all(abs(x) <= 10000 for x in (p.x, p.y, p.z)):
                raise QueryError("request")
            return f"{p.x:.6f} {p.y:.6f} {p.z:.6f}"

        pts = self.points
        coords = f"{point(pts[0])} {point(pts[-1])} {RADIUS} 4 {len(pts)-2}"
        coords += "".join(f" {point(p)}" for p in pts[1:-1])
        coords += "".join(f" {z.x:.3f} {z.z:.3f} {z.top:.3f} {z.radius:.3f}" for z in self.zones
                          if pts[0].flat(z) <= (225 if self.kind == "SHORTCUT" else 150)+z.radius)
        route_preview.write(SWEEP, f"{self.token} {self.world} {self.kind} {coords}")
        self.deadline = time.monotonic() + (4 if self.kind in ("SHORTCUT","SWEEP","PREFIX","ROUTES","PERCH","BESIDE") else 10)

    def close(self):
        with suppress(OSError):
            if SWEEP.read_text("utf8").startswith(self.token + " "):
                SWEEP.unlink(missing_ok=True)

    def check(self, frame):
        if frame.world != self.world or frame.mode != "play":
            raise QueryError("world")
        if self.rig != occupants(frame):
            raise QueryError("moved")
        if time.monotonic() > self.deadline:
            raise QueryError("timeout")
        token, _, data = frame.airpath.partition(" ")
        if token != self.token or data == "WAIT":
            return None
        if data.startswith("ERR "):
            raise QueryError(data[4:])
        if self.kind == "ROUTES":
            tag, *rows = data.split("|")
            if tag != "ROUTES" or len(rows)*2 != len(self.points):
                raise QueryError("query")
            result = []
            for i, row in enumerate(rows):
                if row in ("-", "D"):
                    result.append(None if row == "-" else ())
                    continue
                fields = row.split()
                if not fields or fields[0] != "G" or len(fields)%3 != 1 or len(fields)>193:
                    raise QueryError("query")
                try:
                    turns = tuple(XYZ(*map(float, fields[j:j+3])) for j in range(1,len(fields),3))
                except ValueError as exc:
                    raise QueryError("query") from exc
                a,b = self.points[2*i:2*i+2]
                if (not all(abs(x)<=10000 for p in turns for x in (p.x,p.y,p.z))
                        or sum(p.distance(q) for p,q in pairwise((a,*turns,b)))>2*a.distance(b)+30):
                    result.append(None)
                else:
                    result.append(turns)
            return result
        if self.kind in ("GLIDE", "BOARD", "WALKTO"):
            head, *rows = data.split("|")
            fields = head.split()
            if (len(fields) != 3 or fields[0] != "GLIDE" or fields[1] not in ("UNITY", "WORLD", "DIRECT")
                    or fields[2] != str(len(rows)) or not 2 <= len(rows) <= (96 if frame.mounted else 33)):
                raise QueryError("query")
            try:
                pts = tuple(XYZ(*map(float, row.split())) for row in rows)
            except (ValueError, TypeError) as exc:
                raise QueryError("query") from exc
            a = self.points[0]
            b = min(self.points[1:], key=pts[-1].flat) if self.kind=="BOARD" else self.points[-1]
            if self.kind == "WALKTO" and len(self.points)==3 and (
                    len(pts)!=3 or pts[1].flat(self.points[1])>.01 or abs(pts[1].y-a.y)>.9):
                raise QueryError("changed")
            limit = 11.01 if self.kind == "BOARD" else 160 if frame.mounted else 42.01
            if (any(not all(abs(t) <= 10000 for t in (p.x, p.y, p.z)) for p in pts)
                    or pts[0].distance(a) > .01 or pts[-1].flat(b) > (2.901 if self.kind == "WALKTO" else .01)
                    or abs(pts[-1].y-b.y) > (.01 if frame.mounted else 1.21)
                    or any(p.flat(a) > 115 for p in pts)
                    or sum(p.distance(q) for p, q in pairwise(pts)) > limit
                    or any(crosses(p, q, zone) for p, q in pairwise(pts) for zone in self.zones)):
                raise QueryError("changed")
            return fields[1], pts
        if self.kind in ("PADS", "PERCH", "BESIDE"):
            tag, _, bits = data.partition(" ")
            candidates = self.points[1:] if self.kind == "PADS" else self.points[1:-1]
            reasons = {"G":"无地面", "H":"高差", "Z":"避让区", "D":"下降受阻",
                       "W":"水面", "B":"侧面受阻", "M":"坐骑空间不足"} if self.kind == "BESIDE" else {}
            if tag != self.kind or len(bits) != len(candidates) or set(bits)-{"0", "1"}-reasons.keys():
                raise QueryError("query")
            if reasons and "1" not in bits and len(bits)>1:
                self.landing_rejections = "、".join(f"{name} {bits.count(key)}" for key,name in reasons.items()
                                                    if key in bits)
            return [p for p, bit in zip(candidates, bits) if bit == "1"]
        if self.kind=="NOSE":
            fields=data.split()
            if len(fields)!=7 or fields[0]!="NOSE" or not frame.mount_feet:
                raise QueryError("query")
            try:
                a,b=XYZ(*map(float,fields[1:4])),XYZ(*map(float,fields[4:]))
            except ValueError as exc:
                raise QueryError("query") from exc
            start,pin=self.points
            if not (a.distance(start)<=.141 and a.distance(XYZ(*frame.mount_feet))<=.141
                    and 3<a.flat(pin)<=4.851 and abs(a.y-pin.y)<=5 and abs(a.y-b.y)<.001
                    and .199<=a.flat(b)<=1.401 and b.flat(pin)<a.flat(pin)-.1
                    and not any(crosses(a,b,z) for z in self.zones)):
                raise QueryError("changed")
            return a,b
        if self.kind in ("AHEAD", "EXIT"):
            if self.kind == "AHEAD" and data == "AHEAD 0":
                return False
            fields = data.split()
            count = len(self.points) - (self.kind == "EXIT")
            via = len(fields) == 8 and self.kind == "AHEAD" and count > 2
            if ((len(fields) != 5 and not via) or fields[0] != self.kind or not fields[1].isdecimal()
                    or not 1 <= int(fields[1]) < count):
                raise QueryError("query")
            i = int(fields[1])
            try:
                start = XYZ(*map(float, fields[2:5]))
                turn = XYZ(*map(float, fields[5:])) if via else None
            except ValueError as exc:
                raise QueryError("query") from exc
            end = self.points[i]
            if not start.distance(self.points[0]) <= (.241 if self.kind == "EXIT" else 4.001):
                raise QueryError("changed")
            if turn is not None:
                run = start.flat(end)
                if not 5.99 <= run <= 46.01:
                    raise QueryError("changed")
                mid = mix(start,end,min(.5,7./run))
                offset = mid.distance(turn)
                if (not 2.99 <= start.flat(turn) <= 8.51 or not 2.99 <= end.flat(turn)
                        or not (abs(offset-2.4) < .01 or abs(offset-4.8) < .01)
                        or any(crosses(p,q,z) for p,q in ((start,turn),(turn,end)) for z in self.zones)):
                    raise QueryError("changed")
                return i, start, turn
            if any(crosses(start,end,z) for z in self.zones):
                raise QueryError("changed")
            return i, start
        if self.kind == "OPTIONS":
            header, *rows = data.split("|")
            choices = {}
            while rows:
                mode, n = rows.pop(0).split()
                if (header != "OPTIONS" or mode not in ("LEFT", "RIGHT", "OVER", "UNDER")
                        or mode in choices or n not in ("3", "4") or len(rows) < int(n)):
                    raise QueryError("request")
                coords = tuple(XYZ(*map(float, rows.pop(0).split())) for _ in range(int(n)))
                if (coords[0].distance(self.points[0]) > .005 or coords[-1].distance(self.points[-1]) > .005
                        or any(not all(abs(t) <= 10000 for t in (x.x, x.y, x.z)) for x in coords)
                        or any(crosses(a, b, z) for a, b in pairwise(coords) for z in self.zones)):
                    raise QueryError("changed")
                choices[mode] = PassagePlan(coords)
            if not choices:
                raise QueryError("blocked")
            return sorted(choices.items(), key=lambda item: (item[1].length, item[0] in ("OVER", "UNDER")))
        if self.kind in ("CROSS", "FINISH", "MEND", "LAND", "HYBRID", "SHORTCUT", "PREFIX"):
            return self.plan(data)
        tag, _, tail = data.partition(" ")
        edge, _, part = tail.partition(" ")
        if (self.kind=="REJOIN" and tag=="BUFFERED" and edge==str(len(self.points)-1)
                and part in ("2.7","1.6")):
            return Inspection(tag, len(self.points)-1, margin=float(part))
        if edge.isdecimal() and 1 <= int(edge) < len(self.points):
            if ((tag == "CLEAR" and int(edge) == len(self.points)-1 and not part)
                    or (tag == "UNKNOWN" and not part) or (tag == "HIT" and part in ("START", "END", "LINE"))):
                return Inspection(tag, int(edge), part)
        raise QueryError("query")

    def plan(self, data):
        head, *rows = data.split("|")
        if self.kind in ("MEND", "LAND", "SHORTCUT", "PREFIX"):
            result = parse(data.replace("|", "\n"))
            if (len(result.points) != len(rows) or len(rows) != result.raw_count
                    or any(v.status != "CLEAR" for v in result.points[1:])):
                raise QueryError("changed")
            plan = PassagePlan(tuple(result.prefix()))
        else:
            name, p, w, r, *source = head.split()
            p, w, r = int(p), int(w), int(r)
            if self.kind == "HYBRID":
                if name != "HYBRID" or r or len(source)!=1 or source[0] not in ("UNITY","WORLD","DIRECT"):
                    raise QueryError("query")
            elif name != "CROSS" or source:
                raise QueryError("query")
            if (not 2 <= p <= 99 or not 2 <= w <= 33
                    or not (2 <= r <= 99 or r == 0 and self.kind in ("FINISH","HYBRID"))
                    or p + w + r != len(rows)):
                raise QueryError("query")
            pts = tuple(XYZ(*map(float, row.split())) for row in rows)
            plan = PassagePlan(pts[:p], pts[p:p+w], pts[p+w:], source[0] if source else "")
            docks = [(plan.flight[-1], plan.walk[0])]
            if r:
                docks.append((plan.resume[0], plan.walk[-1]))
            if (any(top.flat(foot) > .01 or abs(top.y-foot.y-self.mount_below-.32) > .12 for top, foot in docks)
                    or sum(a.distance(b) for a, b in pairwise(plan.walk)) > 42.01):
                raise QueryError("floor")
        pts = plan.flight + plan.walk + plan.resume
        goal = self.points[-1]
        if (any(not all(abs(t) <= 10000 for t in (x.x, x.y, x.z)) for x in pts)
                or pts[0].distance(self.points[0]) > .01
                or any(crosses(a, b, zone) for a, b in pairwise(pts) for zone in self.zones)
                or any(x.flat(pts[0]) > (225 if self.kind == "SHORTCUT" else 115) for x in pts)):
            raise QueryError("changed")
        if self.kind=="PREFIX":
            a,b = self.points[0],pts[-1]
            forward = ((b.x-a.x)*(goal.x-a.x)+(b.z-a.z)*(goal.z-a.z))/96.
            if forward<19.99 or forward>96.01 or b.flat(a)>103 or abs(b.y-a.y)>60:
                raise QueryError("changed")
            return PassagePlan(plan.flight,source="prefix")
        if self.kind == "LAND":
            if pts[-1].flat(goal) > 3. or not 0. < pts[-1].y-goal.y <= 100.:
                raise QueryError("goal")
        elif self.kind in ("FINISH","HYBRID") and not plan.resume:
            if pts[-1].flat(goal) > .01 or abs(pts[-1].y-goal.y) > 1.21:
                raise QueryError("goal")
        elif pts[-1].distance(goal) > .01:
            raise QueryError("changed")
        return plan


def parse(data):
    head, *rows = data.strip().splitlines() or [""]
    if head.startswith("ERR "):
        raise QueryError(head.split()[1])
    tag, raw, narrow = head.split()
    pts = []
    ground = []
    landing = hover = walk_at = board_at = None
    for i, row in enumerate(rows):
        x, y, z, status = row.split()
        if status == "BOARD":
            if board_at is not None or walk_at is not None or not pts or i == len(rows) - 1:
                raise ValueError("上骑衔接位置无效")
            board_at = len(pts)
            status = "CLEAR"
        if status == "LAND":
            if walk_at is not None or not pts or i == len(rows) - 1:
                raise ValueError("下骑衔接位置无效")
            walk_at = len(pts)
            status = "CLEAR"
        v = Vertex(float(x), float(y), float(z), status)
        if status == "GROUND" and all(map(math.isfinite, (v.x, v.y, v.z))):
            ground.append(XYZ(v.x, v.y, v.z))
            continue
        if ground:
            raise ValueError("步行路点必须位于飞行段之后")
        if status == "HOVER" and i == len(rows) - 2 and all(map(math.isfinite, (v.x, v.y, v.z))):
            hover = XYZ(v.x, v.y, v.z)
            continue
        if status == "CONTACT" and i == len(rows) - 1 and all(map(math.isfinite, (v.x, v.y, v.z))):
            landing = XYZ(v.x, v.y, v.z)
            continue
        if not all(map(math.isfinite, (v.x, v.y, v.z))) or status not in (
            ("CLEAR", "UNKNOWN") if pts else ("START",)
        ):
            raise ValueError("飞行路点无效")
        pts.append(v)
    if tag != "OK" or not 2 <= len(pts) <= 480:
        raise ValueError("空中路线数据不完整")
    if hover and (not landing or hover.flat(landing) > 8.02 or hover.y > pts[-1].y + 0.02
                  or not 1.33 <= hover.y - landing.y <= 12.02
                  or any(v.status != "CLEAR" for v in pts[1:])):
        raise ValueError("坐骑悬停位置无效")
    if ground and (len(ground)>32 or any(v.status != "CLEAR" for v in pts[1:])
                   or ground[0].flat(pts[-1]) > 0.03 or not 1 <= pts[-1].y - ground[0].y <= 12.02
                   or sum(a.distance(b) for a, b in pairwise(ground)) > 35.1):
        raise ValueError("下骑位置或步行路线无效")
    if walk_at is not None:
        gate, foot = pts[walk_at-1:walk_at+1]
        if (ground or landing or hover or math.hypot(gate.x-foot.x, gate.z-foot.z) > 0.1
                or not 1 <= gate.y-foot.y <= 12.02):
            raise ValueError("下骑衔接位置无效")
    if board_at is not None:
        foot, gate = pts[board_at:board_at+2]
        if (ground or landing or hover or (walk_at is not None and walk_at <= board_at + 1)
                or math.hypot(gate.x-foot.x, gate.z-foot.z) > 0.1
                or not 1 <= gate.y-foot.y <= 12.02):
            raise ValueError("上骑衔接位置无效")
    return Corridor(int(raw), int(narrow), tuple(pts), landing, hover, tuple(ground), walk_at, board_at)


class LiveQuery:
    """The connected reader answers through the normal navigation frames."""

    def __init__(self, frame, goal, zones=(), *, origin=None, walk=False,
                 segment=None, ground=(True, True), graph=False, trace=None, dock=False, drop=False,
                 depart=False, detour=False, park=False, escape=False, mounted_only=False, pins=None,
                 chest_ends=(False, False), scan_ground=False, system_path=False):
        self.world = frame.world
        self.occupants = occupants(frame)
        self.edit = origin is not None
        self.start = XYZ(origin.x, origin.y, origin.z) if self.edit else XYZ(frame.x, frame.y, frame.z)
        self.goal = XYZ(goal.x, goal.y, goal.z)
        self.walk = walk
        self.segment = tuple(segment) if segment is not None else None
        self.mounted_only = mounted_only
        self.pins = pins
        self.chest_ends = chest_ends
        self.scan_ground = scan_ground
        self.system_path = system_path
        self.ground = ground
        self.kind = ("FIX" if segment is not None else "GRAPH" if graph else "EDIT" if self.edit
                     else "WALK" if walk else "FLY")
        if self.kind == "WALK" and detour:
            self.kind = "HIKE"
        if escape:
            if self.kind != "HIKE" or frame.mounted:
                raise ValueError("需要在地面复查步行通道")
            self.kind = "ESCAPE"
        if park:
            if self.kind != "FLY" or not frame.mounted or self.start.distance(self.goal) > 0.02:
                raise ValueError("需要在当前骑乘位置复查落脚点")
            self.kind = "PARK"
        if dock:
            if self.kind != "FLY" or self.start.flat(goal) > 15:
                raise ValueError("已离开宝箱落点范围")
            self.kind = "DOCK"
        if drop:
            if self.kind != "FLY" or self.start.flat(goal) > 3.5 or not frame.mounted:
                raise ValueError("已离开下骑位置")
            self.kind = "DROP"
        if depart:
            if self.kind != "FLY" or frame.mounted:
                raise ValueError("需要在步行状态检查起飞位置")
            self.kind = "DEPART"
        if trace is not None:
            if self.kind != "FLY" or not trace or self.goal.distance(trace[-1]) > 0.01:
                raise ValueError("路径引导点与目标不符")
            self.kind = "TRACE"
            self.ground = (False, False)
            self.segment = (self.start, *trace)
        self.zones = tuple(zones)
        # Only local cylinders can intersect a checked chord. Keep the full
        # set for the independent validation of the returned polyline.
        self.nearby = [z for z in self.zones if math.hypot(z.x-frame.x, z.z-frame.z) < 125+z.radius]
        self.token = uuid4().hex
        if frame.mode != "play" or self.world != getattr(goal, "world", self.world):
            raise ValueError(ERRORS["world"])
        if not frame.airpath or frame.airpath == "UNAVAILABLE":
            raise ValueError("请重新连接新版 Lua 读取模块")
        if self.kind == "EDIT" and self.start.flat(frame) > 105:
            raise ValueError("请靠近本段起点再生成绕行")
        if self.segment is not None and not 2 <= len(self.segment) <= 513:
            raise ValueError("线段采样数无效")
        if not all(v is not None and math.isfinite(v) for p in (self.start, self.goal) for v in (p.x,p.y,p.z)):
            raise ValueError("缺少目标三维坐标")

    def begin(self):
        coords = f"{route_preview.xyz(self.start)} {route_preview.xyz(self.goal)} {RADIUS}"
        if self.segment is not None:
            flags = int(self.ground[0]) + 2 * int(self.ground[1]) + 4 * int(self.mounted_only)
            if self.system_path:
                flags |= 128
            if self.pins:
                flags |= 8
            if self.mounted_only:
                flags |= 16 * int(self.chest_ends[0]) + 32 * int(self.chest_ends[1])
                if self.scan_ground:
                    flags |= 64
            coords += f" {flags} {len(self.segment) - 2}"
            coords += "".join(f" {route_preview.xyz(p)}" for p in self.segment[1:-1])
            if self.pins:
                coords += "".join(f" {route_preview.xyz(p)}" for p in self.pins)
        # Allow steering error in addition to the protected radius.
        zones = "".join(f" {z.x:.3f} {z.z:.3f} {z.top+1.5:.3f} {z.radius+2:.3f}" for z in self.nearby)
        route_preview.write(REQUEST, f"{self.token} {self.world} {self.kind} {coords}{zones}")
        timeout = {"WALK": 5, "PARK": 3, "HIKE": 4, "DEPART": 6, "ESCAPE": 6}.get(self.kind, 18)
        self.deadline = time.monotonic() + timeout

    def __enter__(self):
        self.begin()
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        with suppress(OSError):
            if REQUEST.read_text("utf8").startswith(self.token + " "):
                REQUEST.unlink(missing_ok=True)

    def check_chest_contacts(self, first, last):
        """A clear flight above a canopy may still miss the interaction layer."""
        if not self.mounted_only or not any(self.chest_ends):
            return
        pins = self.pins or (self.start, self.goal)
        for chest, fixed, pin, stop in zip(self.chest_ends, self.ground, pins, (first, last)):
            if chest and fixed and abs(stop.y - pin.y) > terrain_routes.CHEST_KEY_HEIGHT:
                raise ValueError("骑乘停点超出宝箱交互高度，请重新检查地面入口")

    def check(self, frame):
        if time.monotonic() > self.deadline:
            raise QueryError("timeout")
        if frame.mode != "play" or frame.world != self.world:
            raise QueryError("world")
        if self.occupants != occupants(frame):
            raise QueryError("moved")
        token, _, data = frame.airpath.partition(" ")
        if token != self.token or data == "WAIT":
            return None
        if self.walk and data in ("WALK", "RIDE"):
            if data == "WALK" and self.start.distance(frame) > 0.5:
                raise QueryError("moved")
            return data
        if self.kind == "PARK" and not data.startswith("ERR "):
            if not frame.mounted or self.start.distance(frame) > 0.35:
                raise QueryError("moved")
            tag, _, y = data.partition(" ")
            point = XYZ(self.start.x, float(y), self.start.z)
            if (tag != "PARK" or not 0 < self.start.y - point.y <= 12.02
                    or any(crosses(self.start, point, zone) for zone in self.zones)):
                raise ValueError("下骑位置不在已验证的垂直通道内")
            return point
        if self.kind in ("DEPART", "HIKE", "ESCAPE") and not data.startswith("ERR "):
            if frame.mounted or self.start.distance(frame) > 0.5:
                raise QueryError("moved")
            if self.kind == "DEPART" and data == "BOARD":
                return ()
            tag, *rows = data.split(";")
            if tag != "EXIT" or not 1 <= len(rows) <= 32:
                raise ValueError("未收到起飞位置")
            path = tuple(XYZ(*map(float, row.split(","))) for row in rows)
            edges = list(pairwise((self.start, *path)))
            hike = self.kind in ("HIKE", "ESCAPE")
            limit = {"DEPART": 35.1, "HIKE": 60.1, "ESCAPE": 125.1}[self.kind]
            if (not all(math.isfinite(v) for p in path for v in (p.x, p.y, p.z))
                    or sum(a.distance(b) for a, b in edges) > limit
                    or (hike and (path[-1].flat(self.goal)>0.03 or abs(path[-1].y-self.goal.y)>1.21))
                    or any(crosses(a,b,z) for a,b in edges for z in self.zones)):
                raise ValueError("步行路线超出安全范围")
            return path
        if self.kind == "DROP" and not data.startswith("ERR "):
            if data != "LAND" or not frame.mounted or self.start.distance(frame) > 0.35:
                raise QueryError("moved")
            return data
        if self.kind == "DOCK" and not (data in ("OPEN", "FOOT") or data.startswith(("EDGE;", "ERR "))):
            raise ValueError("未收到宝箱落点检查结果")
        if self.kind == "DOCK" and (data in ("OPEN", "FOOT") or data.startswith("EDGE;")):
            if self.start.distance(frame) > (0.35 if data == "FOOT" else 0.85):
                raise QueryError("moved")
            if data == "FOOT" and not frame.mounted:
                raise ValueError("已处于步行状态")
            rows = data.split(";")[1:]
            if len(rows) > 32:
                raise ValueError("宝箱落点过多")
            for row in rows:
                x, z, margin = map(float, row.split(","))
                if not 1.8 <= math.hypot(x, z) <= 3 or margin not in (0, 1):
                    raise ValueError("宝箱落点超出范围")
            return data
        if self.kind == "FIX" and data in ("KEEP", "PENDING"):
            if self.mounted_only and data == "PENDING":
                raise QueryError("unloaded")
            if data == "KEEP":
                self.check_chest_contacts(self.start, self.goal)
            return data
        if self.kind == "TRACE" and data == "KEEP":
            if XYZ(frame.x, frame.y, frame.z).distance(self.start) > 0.5:
                raise QueryError("moved")
            points = tuple(Vertex(p.x, p.y, p.z, "CLEAR" if i else "START")
                           for i, p in enumerate(self.segment))
            if any(crosses(a, b, z) for a, b in pairwise(points) for z in self.zones):
                raise ValueError("编辑路线会进入 BOSS 或水池范围")
            return Corridor(len(points), 0, points)
        plan = parse(data.replace("|", "\n"))
        if self.mounted_only and len(plan.prefix()) != len(plan.points):
            raise QueryError("unloaded")
        if plan.board_at is not None and (self.kind != "FIX" or not self.ground[0]):
            raise ValueError("上骑标记不属于生成的出发段")
        if plan.walk_at is not None and (self.kind != "FIX" or not self.ground[1]):
            raise ValueError("下骑标记不属于生成的落地段")
        if self.mounted_only and (plan.walk_at is not None or plan.board_at is not None or plan.ground):
            raise ValueError("宝箱路径不允许下骑或地面入口")
        first, last = plan.points[0], plan.points[-1]
        if plan.landing and (self.kind != "FLY" or self.goal.flat(plan.landing) > 3.02
                             or not -0.02 <= plan.landing.y - self.goal.y <= 8.02
                             or plan.landing.flat(last) > 8.02
                             or not 3.48 <= last.y - plan.landing.y <= 28.02
                             or len(plan.prefix()) != len(plan.points)):
            raise ValueError("起降引导点与目标不符")
        if plan.ground:
            end = plan.ground[-1]
            if (self.kind != "FLY" or self.start.flat(first) > 2 or abs(first.y-self.start.y) > MAX_LIFT+0.02
                    or self.goal.flat(end) > 3.02 or abs(self.goal.y-end.y) > 1.4):
                raise ValueError("步行终点与请求不符")
        elif self.kind == "FIX":
            self.check_chest_contacts(first, last)
            for fixed, anchor, end in zip(self.ground, self.pins or (self.start, self.goal), (first, last)):
                if fixed:
                    if anchor.flat(end) > 3.02 or not -0.02 <= end.y - anchor.y <= 8.02:
                        raise ValueError("绕行会改动固定站点")
                elif anchor.flat(end) > 16.1 or abs(anchor.y - end.y) > 160.1:
                    raise ValueError("自动修正距离过大")
        elif self.kind == "TRACE":
            if (self.start.flat(first) > 2 or abs(first.y - self.start.y) > MAX_LIFT+0.02
                    or self.goal.flat(last) > 16.1 or abs(last.y - self.goal.y) > 160.1):
                raise ValueError("编辑路线的校正距离过大")
        elif self.kind == "GRAPH":
            lifts = (4, 5, ALTITUDE, 8.5, 13, 18, 25)
            for pin, gate in ((self.start, first), (self.goal, last)):
                if pin.flat(gate) > 0.02 or not any(abs(gate.y - pin.y - h) <= 0.02 for h in lifts):
                    raise ValueError("空中路线与请求不符")
        elif (self.walk or self.start.flat(first) > (0.02 if self.edit else 2)
                or abs(first.y - self.start.y - (ALTITUDE if self.edit else 0)) > (0.02 if self.edit else MAX_LIFT+0.02)
                or (self.edit and (self.goal.flat(last) > 0.02 or abs(last.y - self.goal.y - ALTITUDE) > 0.02))
                or (not self.edit and (self.goal.flat(last) > 11.02 or not 3.48 <= last.y-self.goal.y <= 36.02))):
            raise ValueError("绕行起终点与请求不符")
        if not self.edit and (math.hypot(first.x-frame.x, first.z-frame.z) > 0.35
                              or not -1 <= first.y-frame.y <= MAX_LIFT+0.02):
            raise QueryError("moved")
        provisional = self.kind in ("FIX", "GRAPH")
        points = list(plan.points) if provisional else plan.prefix()
        if len(points) < 2 or (len(points) < len(plan.points) and self.start.flat(points[-1]) < 8):
            raise ValueError("附近地形尚未确认")
        checked = [self.start, *points]
        if plan.hover:
            checked.append(plan.hover)
        if plan.landing:
            checked.append(plan.landing)
        checked.extend(plan.ground)
        if any(crosses(a, b, zone) for a, b in pairwise(checked) for zone in self.zones):
            raise ValueError("绕行会进入 BOSS 或水池范围")
        return plan


class Query(Endpoint):
    def __init__(self, root=ROOT):
        super().__init__(root)
        self.output = self.file

    def begin(self, frame, spot):
        if not frame or frame.mode != "play" or frame.world != spot.world or frame.mount < 0:
            raise ValueError("请在目标世界停稳后再规划")
        if not all(v is not None and math.isfinite(v) for v in (spot.x, spot.y, spot.z)):
            raise ValueError("缺少目标三维坐标")
        if spot.world not in (100, 101) or max(abs(spot.x), abs(spot.y), abs(spot.z)) > 10000:
            raise ValueError("飞行目标超出地图范围")
        lift = 0 if frame.mounted else 5.5
        self.subscribe("flight", spot.world, spot.x, spot.y, spot.z, lift, RADIUS)
        self.deadline = time.monotonic() + 18

    def check(self):
        if time.monotonic() > self.deadline:
            raise ValueError("飞行规划超时，请确认只读模块已连接")
        try:
            data = self.output.read_text("utf-8-sig")
        except (FileNotFoundError, PermissionError):
            return None
        return parse(data) if data.strip() else None
