"""Build per-stop sweep legs, without changing the user's recording or edit data."""

from dataclasses import dataclass

from boss_avoid import Blocked, detour, unsafe, zones_for
from following import XYZ, mix, simplify
from model import Spot


@dataclass
class Flight:
    points: list
    transfer: bool
    preserve: bool = True
    knots: tuple = ()  # Use the system flight controller on a computed diversion.
    edited: bool = False
    pending_terrain: bool = False


def departure_targets(route, origin=None):
    """Return the first real destination and the rest of this leg, never the pad."""
    sections = getattr(route, "samples", None)
    if sections:
        # Join the first curve without revisiting the pad or cutting the
        # bend. Never project beyond the first explicit waypoint.
        first = sections[0]
        start = len(first) - 1
        if origin is not None and len(first) > 2:
            nearest = min(range(len(first)), key=lambda i: first[i][1].distance(origin))
            start = min(nearest + 1, len(first) - 1)
        return [point for _, point in first[start:]] + [
            point for section in sections[1:] for _, point in section[1:]
        ]
    points = route.points
    if not isinstance(route, Flight):
        # Use the same vertices as the recording editor, not every input frame.
        points = simplify(points)
    # Computed flights already contain any mandatory boss-avoidance bends.
    return points[1:] or points


def legs(route, origins, tracks, shape=None, include_boss=True):
    """Yield the original samples, including every manual bend to the next stop."""
    curves = {e.knots[-1].line: e for e in shape.edges} if shape else {}
    points = []
    for stop in route:
        if not isinstance(stop, Spot):
            points.append(stop)
            continue
        if unsafe(stop, stop.pet if include_boss else None):
            raise Blocked(f"{stop.title} 位于 BOSS 范围内，请切换默认路径或关闭「绕开其他 BOSS」")
        if stop.line in origins:
            points = [origins[stop.line]]
        curve = curves.get(stop.line) or tracks.get(stop.line)
        if getattr(curve, "recorded", False):
            points.extend(curve.points if stop.line in origins else curve.points[1:])
        elif stop.line in curves or hasattr(curve, "knots"):
            points = curve.points
        elif stop.line in tracks:
            # Remove recording jitter before inserting protected tangents.
            # Running the normal simplifier afterwards could cut back into a zone.
            points.extend(simplify(tracks[stop.line].points))
        else:
            points.append(stop)
        yield stop, points
        points = [points[-1]]


def guide(path, world, pet=None, *, zones=None):
    adjusted = detour(path, zones_for(world, pet) if zones is None else zones)
    if len(path) != 2 or len(adjusted) < 3 or adjusted[0].flat(adjusted[-1]) < 45:
        return adjusted
    # Give new lateral bends clearance over ridges. Put the clearance in
    # the reference itself so the height controller can still follow it.
    start, end = adjusted[0], adjusted[-1]
    dx, dz = end.x - start.x, end.z - start.z
    if all(abs((p.x - start.x) * dz - (p.z - start.z) * dx) < 1e-6 for p in adjusted[1:-1]):
        # A high crossing can use a level gate on the straight line. Adding
        # another ten metres here would force a second, unnecessary climb.
        return adjusted
    y = max(start.y, end.y) + 10
    pts = [start]
    if start.flat(adjusted[1]) > 22:
        p = mix(start, adjusted[1], 15 / start.flat(adjusted[1]))
        pts.append(XYZ(p.x, y, p.z))
    pts.extend(XYZ(v.x, max(v.y, y), v.z) for v in adjusted[1:-1])
    if end.flat(adjusted[-2]) > 30:
        p = mix(end, adjusted[-2], 23 / end.flat(adjusted[-2]))
        pts.append(XYZ(p.x, y, p.z))
    return [*pts, end]


def preview(route, origins, tracks, shape, include_boss=True):
    return {
        s.line: guide(points, s.world, s.pet if include_boss else None)
        for s, points in legs(route, origins, tracks, shape, include_boss)
    }


def flight(start, samples, world, transfer, pet=None, *, zones=None, edited=False):
    # The real position can differ from the pad / previous stop after combat.
    # Replacing that first sample also allows an already high rider to fly over.
    here = XYZ(start.x, start.y, start.z)
    if not samples:
        raise Blocked("缺少扫荡路段坐标")
    path = [here, *(XYZ(v.x, v.y, v.z) for v in (samples[1:] or samples))]
    adjusted = guide(path, world, pet, zones=zones)
    if adjusted != path or len(path) > 2:
        # Tangents inserted around a boss still require strict clearance.
        return Flight(adjusted, transfer, edited=edited and adjusted == path)
    return None
