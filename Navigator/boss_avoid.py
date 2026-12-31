"""One sweep leg, shared by route costing, map overlays and movement (metres)."""

import math
from dataclasses import dataclass
from functools import lru_cache
from heapq import heappop, heappush
from itertools import pairwise

from following import XYZ
from model import DAILY_BOSSES, FORMS

EPS = 1e-7
RADIUS = 14.0
ARENA_RADIUS = 16.5
HEIGHT = 25.0
# X/Z offset from the spawn pin and radius in world metres. The outer stone
# ring is slightly southwest of the pin on the valley map.
ARENAS = {1001005: (-1.6, -1.5, 16.8)}


class Blocked(ValueError):
    """The requested destination or approach cannot safely be flown."""


@dataclass(frozen=True)
class Zone:
    x: float
    y: float
    z: float
    radius: float = RADIUS
    height: float = HEIGHT
    name: str = "BOSS"

    def __post_init__(self):
        if not all(math.isfinite(v) for v in (self.x, self.y, self.z, self.radius, self.height)):
            raise ValueError("BOSS 坐标或范围无效")
        if self.radius <= 0 or self.height <= 0:
            raise ValueError("BOSS 半径和高度必须为正数")

    @property
    def top(self):
        return self.y + self.height


def same_family(boss, pet):
    """Only the fixed, non-pet giant bird can be the explicit zero-form target."""
    if pet == 0 and boss.id == 1001001 and not boss.pet:
        return True
    return bool(boss.pet and boss.pet in FORMS.get(pet, {}).get("chain", ()))


def arena_for(boss):
    # Combat walls and pre-combat aggro zones have independent geometry.
    dx, dz, radius = ARENAS.get(boss.id, (0.0, 0.0, ARENA_RADIUS))
    return Zone(boss.x + dx, boss.y, boss.z + dz, radius=radius, name=boss.name)


def station_arena(spot):
    from region_bosses import boss_for

    if spot:
        for p in spot.sites:
            boss = boss_for(p)
            if boss:
                return arena_for(boss)


def zones_for(world, pet=None):
    return _zones(world, pet, DAILY_BOSSES.get(world, ()))


@lru_cache(maxsize=512)
def _zones(world, pet, daily):
    # The centre of the encounter is independent of any teleport landing.
    from region_bosses import REGION_BOSSES

    return tuple(
        Zone(b.x, b.y, b.z, name=b.name)
        for b in REGION_BOSSES.values()
        if b.world == world and not same_family(b, pet)
    ) + tuple(Zone(b.x, b.y, b.z, name=b.name) for b in daily if not same_family(b, pet))


def unsafe(spot, pet=None):
    if spot.y is None:
        return False
    point = _xyz(spot)
    return any(contains(point, z) for z in zones_for(spot.world, pet))


def _xyz(p):
    if not isinstance(p, XYZ):
        p = XYZ(p.x, p.y, p.z) if hasattr(p, "x") else XYZ(*p)
    if p.y is None or not math.isfinite(p.x + p.y + p.z):
        raise Blocked("路径点坐标或高度缺失，无法判断 BOSS 范围")
    return p


def contains(point, zone):
    p = _xyz(point)
    return p.y < zone.top - EPS and p.flat(zone) < zone.radius - EPS


def _hit(a, b, zone):
    # Clip to the part below the ceiling before finding the closest point.
    # Testing just the endpoints or the closest XZ point misses sloped entries.
    top = zone.top - EPS
    if a.y >= top and b.y >= top:
        return False
    dx, dz = b.x - a.x, b.z - a.z
    x, z = a.x - zone.x, a.z - zone.z
    length2 = dx * dx + dz * dz
    if length2:
        t = min(1, max(0, -(x * dx + z * dz) / length2))
        if a.y >= top:
            t = max(t, (top - a.y) / (b.y - a.y))
        elif b.y >= top:
            t = min(t, (top - a.y) / (b.y - a.y))
        x += dx * t
        z += dz * t
    return x * x + z * z < (zone.radius - EPS) ** 2


def crosses(a, b, zone):
    """True for any positive-length incursion, including a start inside."""
    return _hit(_xyz(a), _xyz(b), zone)


def _blocked(a, b, zone):
    if not _hit(a, b, zone):
        return False
    # A transfer can put the player in the outer part of a zone. Only allow
    # leaving it immediately, with distance to that boss never decreasing.
    outward = (a.x - zone.x) * (b.x - a.x) + (a.z - zone.z) * (b.z - a.z)
    return not (outward >= -EPS and contains(a, zone) and not contains(b, zone))


def _length(points):
    return sum(a.distance(b) for a, b in pairwise(points))


def _overpass(a, b, zone):
    # Preserve existing height through a crossing, or reach a higher endpoint's
    # height a little earlier. Never invent a climb above both endpoints.
    if a.y < b.y:
        a, b = b, a
    if a.y < zone.top - EPS:
        return
    dx, dz = b.x - a.x, b.z - a.z
    length = math.hypot(dx, dz)
    if not length:
        return
    dx, dz = dx / length, dz / length
    x, z = zone.x - a.x, zone.z - a.z
    offset = x * dz - z * dx
    reach = math.sqrt(max(0, (zone.radius + 2) ** 2 - offset**2))
    span = min(length, x * dx + z * dz + reach)
    if span > 0:
        return XYZ(a.x + dx * span, min(a.y, zone.top + 3), a.z + dz * span)


def _around(a, b, zone):
    """Shortest horizontal tangent route with a circumscribed polygonal arc."""
    da, db = a.flat(zone), b.flat(zone)
    if min(da, db) < zone.radius - EPS:
        return
    # Mounted steering cut about 2.4 m inside a tangent on the night-bat route.
    radius = min(zone.radius + 4, da, db)
    start = math.atan2(a.z - zone.z, a.x - zone.x)
    end = math.atan2(b.z - zone.z, b.x - zone.x)
    turn = math.remainder(end - start, math.tau)
    side = math.copysign(1, turn)
    first = math.acos(radius / da)
    arc = abs(turn) - first - math.acos(radius / db)
    if arc <= 0:
        return
    # Intersections of successive tangents keep every chord outside the circle.
    steps = math.ceil(arc / (math.pi / 8))
    half = arc / (2 * steps)
    r = radius / math.cos(half)
    half_edge = radius * math.tan(half)
    lead = math.sqrt(da**2 - radius**2)
    total = lead + 2 * steps * half_edge + math.sqrt(db**2 - radius**2)
    path = [a]
    for i in range(steps):
        angle = start + side * (first + (2 * i + 1) * half)
        fraction = (lead + (2 * i + 1) * half_edge) / total
        path.append(
            XYZ(
                zone.x + r * math.cos(angle),
                a.y + (b.y - a.y) * fraction,
                zone.z + r * math.sin(angle),
            )
        )
    return [*path, b]


def _vertices(a, b, zone):
    if over := _overpass(a, b, zone):
        yield over
    # Between overlapping bosses the only common escape direction can be
    # perpendicular to the line of centres, between the sampled ring vertices.
    d = a.flat(zone)
    if EPS < d < zone.radius and contains(a, zone):
        reach = math.sqrt((zone.radius + 1) ** 2 - d**2)
        for sign in (-1, 1):
            step = sign * reach / d
            yield XYZ(a.x - (a.z - zone.z) * step, a.y, a.z + (a.x - zone.x) * step)
    # Opposite sides of overlapping zones must be considered together.
    # The altitude of each ring point follows its station along the chord.
    dx, dz = b.x - a.x, b.z - a.z
    length2 = dx * dx + dz * dz
    r = (zone.radius + 1) / math.cos(math.pi / 16)
    for i in range(16):
        angle = i * math.tau / 16
        x, z = zone.x + r * math.cos(angle), zone.z + r * math.sin(angle)
        t = ((x - a.x) * dx + (z - a.z) * dz) / length2 if length2 else 0.5
        yield XYZ(x, a.y + (b.y - a.y) * min(1, max(0, t)), z)


def _search(a, b, zones):
    """A* on the visible edges of the nearby rings, checked in three dimensions."""
    points = [a, b]
    for zone in zones:
        for p in _vertices(a, b, zone):
            if not any(contains(p, z) for z in zones):
                points.append(p)
    remaining = set(range(1, len(points)))
    cost = [0.0] + [math.inf] * len(remaining)
    prev = [None] * len(points)
    queue = [(a.distance(b), 0)]
    while queue:
        _, i = heappop(queue)
        if i == 1:
            path = []
            while i is not None:
                path.append(points[i])
                i = prev[i]
            return path[::-1]
        if i in remaining:
            remaining.remove(i)
        elif i:
            continue
        p = points[i]
        for j in remaining:
            q = points[j]
            new = cost[i] + p.distance(q)
            if new >= cost[j] or any(_blocked(p, q, zone) for zone in zones):
                continue
            cost[j], prev[j] = new, i
            heappush(queue, (new + q.distance(b), j))
    raise Blocked(f"无法安全绕开首领区域 · {zones[0].name}")


def _leg(a, b, zones):
    # Most pairs cost exactly their original straight-line distance.
    x0, x1 = sorted((a.x, b.x))
    z0, z1 = sorted((a.z, b.z))
    y0 = min(a.y, b.y)
    active = []
    for zone in zones:
        r = zone.radius
        if (
            x0 - r < zone.x < x1 + r
            and z0 - r < zone.z < z1 + r
            and y0 < zone.top
            and _blocked(a, b, zone)
        ):
            if contains(b, zone):
                raise Blocked(f"终点位于 {zone.name} 的 BOSS 范围内，无法安全到达")
            active.append(zone)
    if not active:
        return [a, b]
    while True:
        path = None
        if len(active) == 1:
            zone = active[0]
            path = _around(a, b, zone)
            if over := _overpass(a, b, zone):
                above = [a, over, b]
                if not path or _length(above) < _length(path):
                    path = above
            if path and any(_blocked(p, q, zone) for p, q in pairwise(path)):
                path = None
        if not path:
            path = _search(a, b, active)
        # Another boss may block a newly chosen side. Only add obstacles that
        # actually constrain the candidate, so distant bosses do not grow A*.
        more = [
            z
            for z in zones
            if z not in active and any(_blocked(p, q, z) for p, q in pairwise(path))
        ]
        if not more:
            return path
        active.extend(more)


def detour(points, zones):
    """Redirect one leg. Keep safe waypoints and never mutate saved samples."""
    pts = [_xyz(p) for p in points]
    zones = tuple(zones)
    if not pts or not zones:
        return pts
    if len(pts) == 1:
        _leg(pts[0], pts[0], zones)
        return pts
    path = [pts[0]]
    for i, p in enumerate(pts[1:], 1):
        if i < len(pts) - 1 and any(contains(p, zone) for zone in zones):
            continue
        path.extend(_leg(path[-1], p, zones)[1:])
    return path


def distance(a, b, zones):
    """Route cost in metres. An impossible edge cannot win a transfer comparison."""
    try:
        return _length(_leg(_xyz(a), _xyz(b), tuple(zones)))
    except Blocked:
        return math.inf
