"""Cache native per-leg survey results without owning any movement input."""
import math
from functools import lru_cache
import time
from contextlib import suppress
from uuid import uuid4

import airpath
import boss_avoid
import path_cache
from path_cache import preview_name
import route_preview as view
from fixed_sweep import WALK_LIMIT
from following import XYZ


def anchors(chart):
    if hasattr(chart, "daily_legs"):
        # Live object IDs differ from the map's persistent pin numbers.
        previous = None
        for leg in chart.daily_legs:
            start = chart.nodes.get(leg.node) if leg.node is not None else previous
            if start is not None and not getattr(leg.recording, "edited", False):
                yield str(leg.spot.line), start, leg.spot
            previous = leg.spot
        return
    if chart.overview is not None:
        for i, link in enumerate(getattr(chart, "links", ())):
            if link.stop.kind in ("奇波扫荡", "特殊奇波捕捉", "野生宝箱", "奇波蛋扫荡", "BOSS 扫荡") and len(link.points) >= 2:
                yield f"s{i}", link.points[0], link.stop.point
        return
    previous = getattr(chart, "route_start", None)
    for point in chart.route:
        if not hasattr(point, "line"):
            continue
        start = chart.transfers.get(point.line) or previous
        if start is not None:
            yield str(point.line), start, point
        previous = point


def decode(text, count):
    mode, *rows = text.split("|")
    if mode != "NETWORK" or len(rows) != count:
        raise ValueError("系统路线数量不匹配")

    def path(data):
        if data == "-":
            return ()
        nums = [float(n) for n in data.split()]
        if not (6 <= len(nums) <= 3*480 and len(nums)%3 == 0 and all(abs(n) <= 10000 for n in nums)):
            raise ValueError("系统路径顶点无效")
        return tuple(XYZ(*nums[i:i+3]) for i in range(0, len(nums), 3))

    return [(path(air), path(walk)) for air, walk in (row.split("/") for row in rows)]


@lru_cache(maxsize=2)
def live_points(data):
    if not data or len(data) > 65536:
        return ()
    try:
        values = tuple(map(float, data.split()))
    except ValueError:
        return ()
    if len(values) < 6 or len(values) % 3 or not all(abs(x) <= 10000 for x in values):
        return ()
    return tuple(XYZ(*values[i:i+3]) for i in range(0, len(values), 3))


def live_paths(data):
    # Untagged payloads are the original purple mixed-leg format.
    mode, _, coords = data.partition(" ")
    if mode not in ("air", "walk"):
        mode, coords = "mixed", data
    points = live_points(coords)
    if not points:
        return {}
    return {"live_" + mode: ((), points, True) if mode == "walk" else (points, (), False)}


def decorate(text, results, *, native_only=False):
    """Preserve native corners as line samples and label only Kibo/chest endpoints."""
    if not results and not native_only:
        return text
    head, *groups = text.split("\nG ")
    rows = [head]
    for group in groups:
        key, _, content = group.partition("\n")
        if key == "nearby" or (not native_only and key not in results):
            rows.append("G " + group)
            continue
        rows.append("G " + key)
        if any(row in ("Q mixed", "L 2", "L 3") for row in content.splitlines()):
            rows.append("Q mixed")
        value = results.get(key)
        if value:
            air, walk, _ = value
            for path, style in ((air,5), (walk,8)):
                if not path:
                    continue
                rows.append(f"L {style}")
                rows.extend("P " + view.xyz(p) for p in path)
        for line in content.splitlines():
            if line.startswith((f"M {key}:end K ", f"M {key}:end H ")):
                rows.append(line)
    return "\n".join(rows)


def request_data(token, batch):
    world, _, zones, _, _ = batch[0]
    if not zones:
        return f"{token} {world} NETWORK {WALK_LIMIT:g} " + " ".join(k[-1] for k in batch)
    rows = [f"{token} {world} NETWORKZ {WALK_LIMIT:g} {len(zones)}"]
    rows.extend(f"{z.x:.3f} {z.z:.3f} {z.top:.3f} {z.radius:.3f}" for z in zones)
    for _, _, _, _, pair in batch:
        x,y,z,u,v,w = map(float,pair.split())
        try:
            via = boss_avoid.detour([XYZ(x,y+3.2,z), XYZ(u,v+3.2,w)], zones)[1:-1]
        except boss_avoid.Blocked:
            # The native query can still return a bend. Every chord must pass the zone check.
            via = ()
        rows.append(f"{pair} {len(via)}")
        rows.extend(view.xyz(p) for p in via)
    return " ".join(rows)


def departure_zone(chart, index, start, zones):
    """An explicit boss visit can be the start of the next mixed leg."""
    if not index or getattr(chart.links[index], "node", None) is not None:
        return None
    previous = chart.links[index - 1].stop
    if not getattr(previous, "include_boss", False) or previous.point.y is None:
        return None
    if view.xyz(previous.point) != view.xyz(start):
        return None
    return next((z for z in zones if math.dist((z.x, z.y, z.z), (start.x, start.y, start.z)) < .01), None)


def clear_path(path, zones, departure=None):
    if departure and path:
        # Only the initial exit is allowed. Reject paths staying inside or
        # crossing the same arena again, including bends with both ends outside.
        outside = not boss_avoid.contains(path[0], departure)
        for a, b in zip(path, path[1:]):
            if outside and boss_avoid.crosses(a, b, departure):
                return False
            outside = not boss_avoid.contains(b, departure)
        if not outside:
            return False
    return not zones or not any(boss_avoid.crosses(a, b, z)
                                for a, b in zip(path, path[1:]) for z in zones)


def persistent_leg(chart, index, start, end):
    if hasattr(chart, "daily_legs") or not path_cache.fixed(end):
        return False
    if index is None:
        return path_cache.fixed(start)
    link = chart.links[index]
    return path_cache.fixed_stop(link.stop) and (
        link.node is not None or index > 0 and path_cache.fixed_stop(chart.links[index-1].stop)
    )


class Survey:
    """One bounded numeric request at a time. Never replace editor or worker queries."""
    def __init__(self):
        self.cache = {}
        self.pending = None
        self.selected = None
        self.persistent = set()
        self.ready = 0.0
        self.revision = None
        self.cleared = dict(path_cache.cleared)
        self.partial = set()

    def cancel(self):
        if self.pending:
            token = self.pending[0]
            with suppress(OSError):
                if airpath.REQUEST.read_text("utf8").startswith(token + " "):
                    airpath.REQUEST.unlink(missing_ok=True)
        self.pending = None

    def invalidate(self, world):
        self.cancel()
        self.cache = {k: v for k, v in self.cache.items() if k[0] != world}
        self.selected = None
        self.ready = 0.0

    def restore(self, frame, keys):
        self.revision = None
        self.partial.clear()
        if not keys:
            return
        names = {preview_name(key): key for key in keys if key not in self.cache}
        with suppress(*path_cache.ERRORS):
            self.revision, rows = path_cache.load(frame.world, names)
            for name, records in rows.items():
                key = names[name]
                paths = {mode: path_cache.decode(text) for mode, text in records}
                air, walk = paths.get("air", ()), paths.get("walk", ())
                if (air or walk) and all(clear_path(p, key[2], key[3]) for p in (air, walk)):
                    self.cache[key] = (air, walk, frame.x, frame.z)
                    if not air or not walk:
                        self.partial.add(key)

    def step(self, chart, frame):
        now = time.monotonic()
        if not frame or frame.mode != "play" or frame.world != chart.world or frame.mount < 0:
            self.cancel()
            return {}
        if self.cleared != path_cache.cleared:
            for world, revision in path_cache.cleared.items():
                if self.cleared.get(world) != revision:
                    self.invalidate(world)
            self.cleared = dict(path_cache.cleared)
        legs, persistent = {}, set()
        avoid = getattr(chart, "avoid_boss", False)
        pet = getattr(chart, "pet", None) if getattr(chart, "include_boss", False) else None
        for name, a, b in anchors(chart):
            if a.y is None or b.y is None:
                continue
            pair = view.xyz(a) + " " + view.xyz(b)
            index = int(name[1:]) if name.startswith("s") else None
            stop = chart.links[index].stop if index is not None else None
            zones = ()
            departure = None
            if avoid or getattr(stop, "avoid", False):
                exempt = pet
                if stop is not None:
                    exempt = getattr(b, "pet", None) if getattr(stop, "include_boss", False) else None
                zones = boss_avoid.zones_for(frame.world, exempt)
                if zones and index is not None:
                    departure = departure_zone(chart, index, a, zones)
                    if departure:
                        zones = tuple(z for z in zones if z != departure)
            legs[name] = ((frame.world, frame.mounted, zones, departure, pair), math.dist((a.x,a.y,a.z),(b.x,b.y,b.z)) <= WALK_LIMIT)
            if persistent_leg(chart, index, a, b):
                persistent.add(legs[name][0])
        selection = tuple(legs.values())
        if selection != self.selected or persistent != self.persistent:
            self.cancel()
            for key, _ in selection:
                if (key in persistent) != (key in self.persistent):
                    self.cache.pop(key, None)
            self.persistent = persistent
            self.selected, self.ready = selection, now+.18
            self.restore(frame, persistent)
        if self.pending:
            token, batch, until = self.pending
            reply = frame.airpath
            if reply.startswith(token+" ") and reply != token+" WAIT":
                try:
                    parsed = decode(reply[len(token)+1:], len(batch))
                except ValueError:
                    parsed = [((), ())] * len(batch)
                writes = []
                for key, (air, walk) in zip(batch, parsed):
                    self.partial.discard(key)
                    old = self.cache.get(key, ((), ()))
                    if not clear_path(air, key[2], key[3]):
                        air = ()
                    if not clear_path(walk, key[2], key[3]):
                        walk = ()
                    self.cache[key] = (air or old[0], walk or old[1], frame.x, frame.z)
                    if key in persistent and self.revision is not None:
                        writes.extend((preview_name(key), mode, path_cache.encode(points))
                                      for mode, points in (("air",air), ("walk",walk)) if points)
                if writes:
                    with suppress(*path_cache.ERRORS):
                        path_cache.store(frame.world, self.revision, writes)
                self.cancel()
            elif now >= until:
                self.cancel()
                for key in batch:
                    self.partial.discard(key)
                    old = self.cache.get(key, ((), ()))
                    self.cache[key] = (old[0], old[1], frame.x, frame.z)
        if len(self.cache)>2048:
            self.cache = {key:self.cache[key] for key, _ in selection if key in self.cache}
        results, queue = {}, {}
        for name, (key, near) in legs.items():
            saved = self.cache.get(key)
            if not saved and (key[2] or key[3]):
                # Only requery legs whose actual Air or World corners enter a zone.
                raw = self.cache.get((key[0], key[1], (), None, key[-1]))
                if raw and raw[0] and clear_path(raw[0], key[2], key[3]) and clear_path(raw[1], key[2], key[3]):
                    self.cache[key] = saved = raw
            if saved:
                air, walk, x, z = saved
                if key in self.partial and (not air or near and not walk):
                    queue[key] = None
                elif (not air or near and not walk) and math.hypot(x-frame.x,z-frame.z) >= 40:
                    # Ground navigation tiles load as the player approaches.
                    coords = [float(n) for n in key[-1].split()]
                    if math.hypot(coords[0]-frame.x,coords[2]-frame.z) < 110:
                        queue[key] = None
            if not saved:
                queue[key] = None
            results[name] = (air, walk, near) if saved else None
        if queue and not self.pending and now >= self.ready and not airpath.SWEEP.exists():
            token = uuid4().hex
            zones = next(iter(queue))[2]
            batch = tuple(k for k in queue if k[2] == zones)[:12]
            data = request_data(token, batch)
            modes = "".join("W" if self.cache.get(k, ((), ()))[0] else
                            "A" if self.cache.get(k, ((), ()))[1] else "B" for k in batch)
            if modes.strip("B"):
                data += " | " + modes
            with suppress(FileExistsError):
                airpath.REQUEST.parent.mkdir(parents=True, exist_ok=True)
                with airpath.REQUEST.open("x", encoding="utf8") as req:
                    req.write(data)
                self.pending = token, batch, now+24
        return results
