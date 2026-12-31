"""Distance checks on the actual route, including recorded bends and detours."""

import itertools
import math
from collections import defaultdict
from dataclasses import dataclass
from functools import lru_cache

from following import XYZ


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


def connections(paths, candidates, radius):
    """Assign each candidate once, to the eligible edge adding the least travel time."""
    edges = []
    for line, points in paths.items():
        for index, (a, b) in enumerate(itertools.pairwise(points)):
            if a.y is None or b.y is None:
                continue
            edges.append((line, index, a, b, seconds(a, b)))
    assigned = defaultdict(list)
    seen = set()
    for stop in candidates:
        p = stop.point
        if stop.key in seen or p.y is None:
            continue
        best = None
        for line, i, a, b, length in edges:
            if not (
                min(a.x, b.x) - radius <= p.x <= max(a.x, b.x) + radius
                and min(a.z, b.z) - radius <= p.z <= max(a.z, b.z) + radius
            ):
                continue
            gap, height = distance_to_leg(p, a, b)
            if gap <= radius and height <= 35:
                cost = seconds(a, p) + seconds(p, b) - length
                if best is None or (cost, gap) < best[:2]:
                    best = cost, gap, line, i
        if best:
            seen.add(stop.key)
            assigned[best[2:]].append(stop)
    result = defaultdict(list)
    for line, i, a, b, _ in edges:
        if batch := assigned.get((line, i)):
            result[line].append((i, shortest_chain(a, b, batch)))
    return result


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
            if gap > self.radius or height > (35 if f.mounted else 10):
                continue
            # Wait for the closest approach instead of turning off the route
            # as soon as a distant target enters the search radius.
            if gap > 4 and start.flat(end) > 0.1 and end.flat(p) < start.flat(p) - 0.05:
                continue
            cost = math.hypot(gap, height)
            if cost < score:
                score, best = cost, stop
        return best
