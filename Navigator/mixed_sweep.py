"""Distance checks on the actual route, including recorded bends and detours."""

import itertools
import math
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache

from following import XYZ

WALK_LIMIT = 35.0
WALK_HEIGHT = 10.0
ROW_HEIGHT = 150


def map_key(point):
    """Fixed north-up rows keep the other routes stable as pickups disappear."""
    from model import MAPS
    _, _, z, size = MAPS[point.world]
    return int((z + size / 2 - point.z) // ROW_HEIGHT), point.x, -point.z


def departure_runs(legs):
    """Only a teleport starts an independent run. Never detach its continuation."""
    run = []
    for leg in legs:
        if leg.node and run:
            yield run
            run = []
        run.append(leg)
    if run:
        yield run


def map_order(legs, point=lambda leg: leg.spot, *, priority=None):
    """Order whole runs by their earliest task, then geographically within a task."""
    def rank(run):
        first = min(map(priority, run)) if priority else 0
        return first, map_key(point(run[0]))

    runs = sorted(departure_runs(legs), key=rank)
    return [leg for run in runs for leg in run]


def pickup_order(legs, nodes, runs, prefix):
    """Split the shared itinerary at worker-owned pickups, retaining each warp."""
    from dataclasses import replace
    from safe_route import Flight

    owned = {prefix + str(leg.spot.line): leg for leg in legs}
    planned = [tag for _, tags in runs for tag in tags if tag.startswith(prefix)]
    if (not planned or sorted(planned) != sorted(owned) or len(owned) != len(legs)
            or any(pad not in nodes for pad, _ in runs)
            or any(getattr(leg.recording, "edited", False) for leg in legs)):
        return map_order(legs), {}, {}
    ordered, before, side = [], {}, {}
    waiting = []
    for pad, tags in runs:
        previous, node, pending = nodes[pad], pad, []
        for tag in tags:
            if tag not in owned:
                pending.append(tag)
                continue
            leg = owned[tag]
            ident = leg.spot.line
            if waiting:
                side[ident], waiting = waiting, []
            before[ident] = pending
            # The live collector controls the final approach. Never reuse
            # a recording whose predecessor or transfer changed.
            flight = Flight([XYZ(p.x, p.y, p.z) for p in (previous, leg.spot)], bool(node))
            ordered.append(replace(leg, node=node, recording=flight))
            previous, node, pending = leg.spot, None, []
        if pending:
            waiting.append((node, pending))
    if waiting:
        side[None] = waiting
    return ordered, before, side


def point_type(point):
    """Classify destinations independently of task ownership and evolution stage."""
    if getattr(point, "pet", 0):
        return ("kibo", point.chain[-1])
    kind = getattr(point, "kind", "")
    for family in ("Egg", "Chest"):
        if kind.startswith(family):
            return family
    return None


def mixed_leg(origin, goal):
    a, b = point_type(origin), point_type(goal)
    return bool(a and b and a != b and origin.world == goal.world)


@dataclass
class Stop:
    kind: str
    point: object
    ident: int
    data: object
    avoid: bool
    include_boss: bool = False

    @property
    def key(self):
        return self.point.world, self.kind, self.ident


def sections(route, origins, tracks, shape=None, start=None, detours=None):
    """Keep each transfer separate and retain recorded vertices and manual bends."""
    curves = {}
    if shape:
        edges = shape.execution_edges() if hasattr(shape, "execution_edges") else shape.edges
        curves = {edge.knots[-1].line: edge for edge in edges}
    result = {}
    points = [start] if start else []
    for goal in route:
        if not hasattr(goal, "line"):
            points.append(goal)
            continue
        line = goal.line
        if line in origins:
            points = [origins[line]]
        track = curves.get(line) or tracks.get(line)
        if detours and line in detours:
            points = list(detours[line])
        elif track:
            samples = list(track.points)
            if samples and points and distance(points[-1], samples[0]) > 1:
                points.extend(samples)
            else:
                points = samples
        else:
            points.append(goal)
        if points:
            result[line] = points
            points = [points[-1]]
    return result


def distance_to_leg(point, a, b):
    dx, dz = b.x - a.x, b.z - a.z
    length2 = dx * dx + dz * dz
    t = ((point.x - a.x) * dx + (point.z - a.z) * dz) / length2 if length2 else 1
    t = max(0, min(1, t))
    distance = math.hypot(point.x - a.x - dx * t, point.z - a.z - dz * t)
    return distance, abs(point.y - (a.y + (b.y - a.y) * t))


def distance(a, b):
    return math.hypot(a.x - b.x, a.y - b.y, a.z - b.z)


def seconds(a, b):
    """Same horizontal and vertical rates as following.Path.duration in flight."""
    return math.hypot((a.x - b.x) / 11, (a.z - b.z) / 11, (a.y - b.y) / 6)


def leg_seconds(pad, a, b):
    # Returning towards the landing costs additional time before the next
    # outward leg. A short local turn is cheaper than another loading screen.
    import sweep

    return seconds(a, b) + max(0, pad.flat(a) - pad.flat(b)) / sweep.CRUISE_SPEED


@lru_cache(maxsize=128)
def timed_legs(spots, nodes, avoid, include, *, distance_only=False):
    """Chest runs optimise movement only, even after mixed insertions."""
    import sweep

    if not spots:
        return ()
    try:
        legs = sweep.plan(
            None,
            spots,
            preview_nodes={node.id: node for node in nodes},
            avoid_boss=avoid,
            include_boss=include,
            overhead=0.0 if distance_only else sweep.RECORDING_TRANSFER_SECONDS,
        )
    except RuntimeError as exc:
        raise ValueError(str(exc)) from exc
    if len(legs) != len(spots):
        raise ValueError("当前 BOSS 设置下部分混合点位不可到达")
    return tuple(legs)


def shortest_chain(start, end, stops):
    """Fixed endpoints. Exact subset DP for small clusters; bounded work on dense maps."""
    n = len(stops)
    if n <= 1:
        return stops
    if n > 10:
        path = [start, end]
        order = []
        for stop in sorted(stops, key=lambda s: seconds(start, s.point)):
            i = min(
                range(len(path) - 1),
                key=lambda j: (
                    seconds(path[j], stop.point)
                    + seconds(stop.point, path[j + 1])
                    - seconds(path[j], path[j + 1])
                ),
            )
            path.insert(i + 1, stop.point)
            order.insert(i, stop)
        return order
    points = [s.point for s in stops] + [start, end]
    costs = [[seconds(a, b) for b in points] for a in points]

    @lru_cache(None)
    def solve(i, left):
        if not left:
            return costs[i][-1], ()
        return min(
            (costs[i][j] + tail, (j, *order))
            for j in range(n)
            if left & (1 << j)
            for tail, order in [solve(j, left ^ (1 << j))]
        )

    return [stops[i] for i in solve(n, (1 << n) - 1)[1]]


def connections(paths, candidates, radius, *, air_only=()):
    """Assign each candidate once, to the eligible edge adding the least travel time."""
    edges = []
    for line, points in paths.items():
        if len(points) < 2:
            continue
        walk = (line not in air_only and points[0].y is not None and points[-1].y is not None
                and distance(points[0], points[-1]) <= WALK_LIMIT)
        for index, (a, b) in enumerate(itertools.pairwise(points)):
            if a.y is None or b.y is None:
                continue
            edges.append((line, index, a, b, seconds(a, b), walk))
    assigned = defaultdict(list)
    seen = set()
    for stop in candidates:
        p = stop.point
        if stop.key in seen or p.y is None:
            continue
        best = None
        for line, i, a, b, length, walk in edges:
            if not (
                min(a.x, b.x) - radius <= p.x <= max(a.x, b.x) + radius
                and min(a.z, b.z) - radius <= p.z <= max(a.z, b.z) + radius
            ):
                continue
            gap, height = distance_to_leg(p, a, b)
            if gap <= radius and (not walk or height <= WALK_HEIGHT):
                cost = seconds(a, p) + seconds(p, b) - length
                if best is None or (cost, gap) < best[:2]:
                    best = cost, gap, line, i
        if best:
            seen.add(stop.key)
            assigned[best[2:]].append(stop)
    result = defaultdict(list)
    for line, i, a, b, _, _ in edges:
        if batch := assigned.get((line, i)):
            result[line].append((i, shortest_chain(a, b, batch)))
    return result


def boss_pickups(path, batches, radius):
    """Keep the incoming route, but allow a cheaper pickup suffix after the fight."""
    if not batches or batches[-1][0] != len(path) - 2:
        return batches, ()
    index, stops = batches[-1]
    start, boss = path[-2:]
    # Move the boss earlier through the final pickup batch. Only three
    # edges change, so compare every split in linear time.
    split, saving = len(stops), 0
    for i in range(len(stops) - 1, -1, -1):
        stop = stops[i]
        if stop.kind not in ("奇波蛋扫荡", "野生宝箱"):
            break
        point = stop.point
        if math.hypot(point.x - boss.x, point.z - boss.z) > radius:
            break
        prev = stops[i - 1].point if i else start
        gain = (seconds(prev, point) + seconds(stops[-1].point, boss)
                - seconds(prev, boss) - seconds(boss, point))
        if gain > saving:
            split, saving = i, gain
    if split == len(stops):
        return batches, ()
    before = list(batches[:-1])
    if split:
        before.append((index, stops[:split]))
    return before, stops[split:]


class Passage:
    """Track short contiguous segments only. A teleport is never a flight."""

    def __init__(self, radius):
        self.radius = radius
        self.previous = None

    def reset(self):
        self.previous = None

    def nearest(self, f, candidates, attempted):
        end = XYZ(f.x, f.y, f.z)
        start = end
        if self.previous:
            world, last = self.previous
            if world == f.world and last.distance(end) <= 15:
                start = last
        self.previous = f.world, end
        best = None
        score = math.inf
        for stop in candidates:
            p = stop.point
            if p.world != f.world or p.y is None or stop.key in attempted:
                continue
            gap, height = distance_to_leg(p, start, end)
            if gap > self.radius or (not f.mounted and height > WALK_HEIGHT):
                continue
            # Wait for the closest approach instead of turning off the route
            # as soon as a distant target enters the search radius.
            if gap > 4 and start.flat(end) > 0.1 and end.flat(p) < start.flat(p) - 0.05:
                continue
            cost = math.hypot(gap / 11, height / 6)
            if cost < score:
                score, best = cost, stop
        return best
