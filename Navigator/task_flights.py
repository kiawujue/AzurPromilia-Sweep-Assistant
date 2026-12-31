"""Per-run flight templates. Only station coordinates enter the batch query."""

import time
from types import MappingProxyType

import airpath
import ground_route
import route_preview
from following import XYZ


def prepare(driver, frame, world, paths, log):
    # Copy every leg, including direct links. A shared vertex can be used by
    # several legs without one controller editing its neighbours.
    started = time.monotonic()
    lines = {}
    itinerary = getattr(driver, "itinerary", None)
    if isinstance(itinerary, dict):
        for key, rows in itinerary.get(str(world), {}).items():
            if len(rows) >= 2 and all(row[1] is not None for row in rows):
                lines[int(key)] = tuple(XYZ(*row) for row in rows)
    for key, points in paths.items():
        if not points or len(points) < 2 or any(p.y is None for p in points):
            continue
        lines[int(key)] = tuple(XYZ(p.x, p.y, p.z) for p in points)
    pairs = [(key, line) for key, line in lines.items()
             if len(line) == 2 and line[0].flat(line[1]) > 3]
    resolved = 0
    if (pairs and frame.world == world and frame.mode == "play" and frame.foot_sweep is True
            and frame.airpath and frame.airpath != "UNAVAILABLE" and frame.in_battle is False):
        log(f"出发前生成 {len(lines)} 段路线 · 正在查询世界导航网")
        for offset in range(0, len(pairs), 64):
            batch = pairs[offset:offset+64]
            pts = [p for _, pair in batch for p in pair]
            if frame.world != world or frame.in_battle is not False or frame.mode != "play":
                break
            probe = airpath.Passage(frame, pts, kind="ROUTES")
            try:
                probe.begin()
                while True:
                    frame = driver.wait(after=frame.seq, focus=False, timeout_error=TimeoutError)
                    if frame.in_battle is not False:
                        break
                    result = probe.check(frame)
                    if result is None:
                        continue
                    for (key, (a,b)), turns in zip(batch, result, strict=True):
                        if turns is not None:
                            lines[key] = (a, *turns, b)
                            resolved += 1
                    break
            except (airpath.QueryError, OSError) as exc:
                log(f"导航网未返回完整结果 · {exc} · 保留基础线，按段验证")
                break
            finally:
                probe.close()
    for key, line in lines.items():
        if len(line) == 2:
            lines[key] = tuple(ground_route.flight_grades(line))
    driver.task_flights = world, MappingProxyType(lines)
    if lines:
        route_preview.publish_plan(world, lines)
        log(f"已生成 {len(lines)} 段基础路线 · 导航网或净空确认 {resolved}/{len(pairs)} 段"
            f" · 用时 {(time.monotonic()-started)*1000:.0f} ms")


def candidate(mover, frame, route, remaining=None, *, whole=False):
    """Build a private launch copy. The final contact still belongs to the station."""
    plan = getattr(mover.d, "task_flights", None)
    if not isinstance(plan, tuple) or plan[0] != frame.world or getattr(route, "edited", False):
        return
    pickup = getattr(mover, "pickup", None)
    key = pickup.box.id if pickup else getattr(mover.spot, "line", None)
    line = remaining or plan[1].get(key)
    if not line:
        return
    start = XYZ(*frame.mount_feet)
    pin = mover.ground_destination or route.points[-1]
    if start.flat(line[0]) > 24 or pin.flat(line[-1]) > 12:
        return
    if pickup:
        from chest_navigation import hover
        contact = pickup.stop or hover(pin, frame.mount_below)
    else:
        contact = XYZ(pin.x, pin.y+frame.mount_below+.65, pin.z)
    # Drop only a departure already behind us, never a later turn. Very
    # long legs are cropped at the loaded boundary before the first sweep.
    points = [start, *line[1:-1], contact]
    while len(points)>2 and points[1].distance(start)<.5:
        points.pop(1)
    if start.distance(contact)<4 or len(points)>96:
        return
    if whole:
        # The extended physics sweep can sometimes prove a whole leg.
        # Use only actual endpoints when a graph bend lies beyond its range.
        if not 96 < start.flat(contact) <= 215:
            return
        if any(start.flat(p)>215 for p in points[1:-1]):
            points = [start,contact]
        points = ground_route.flight_grades(points)
        return (points, ()) if len(points)<=98 else None
    tail = ()
    for i, point in enumerate(points[1:], 1):
        if start.flat(point)>96:
            from following import mix
            prev = points[i-1]
            rest = points[i:-1]
            if start.flat(prev)<68:
                points[i] = mix(prev, point, (86-start.flat(prev))/prev.flat(point))
                i += 1
            points = points[:i]
            tail = (points[-1], *rest, line[-1])
            break
    points = ground_route.flight_grades(points)
    if not 2<=len(points)<=98 or any(p.distance(q)<.05 for p,q in zip(points,points[1:])):
        return
    return points, tail
