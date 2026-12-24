"""Temporary water hazards for a single sweep. Never edit recorded paths."""

from math import hypot, isfinite

from boss_avoid import Blocked, Zone, contains, crosses
from following import XYZ


class EnteredWater(Exception):
    """Unwind all active input owners before using the regular transfer."""


class Pools:
    def __init__(self, world, log):
        self.world = world
        self.log = log
        self.zones = []
        self.recovering = False
        self.reported = None

    def check(self, frame):
        if self.recovering or frame.mode != "play" or frame.world != self.world:
            return
        if frame.mount != 0 or frame.scene not in (0, self.world):
            return
        if self.reported is None or (not self.reported and frame.swimming is not None):
            self.reported = frame.swimming is not None
            self.log("游泳检测已连接" if self.reported else
                     "暂未读到游泳标记，等待 Lua 状态，不根据腾空推断落水")
        if frame.swimming is not True or not all(isfinite(v) for v in (frame.x, frame.y, frame.z)):
            return
        self.recovering = True
        for i, zone in enumerate(self.zones):
            if abs(frame.y - zone.y) <= 3 and hypot(frame.x - zone.x, frame.z - zone.z) < 4:
                self.zones[i] = Zone(zone.x, zone.y, zone.z, min(zone.radius+2, 14), 5, "水池")
                break
        else:
            self.zones.append(Zone(frame.x, frame.y, frame.z, 7, 5, "水池"))
        raise EnteredWater(f"检测到游泳 · 临时水池 {len(self.zones)} 处 · "
                           f"({frame.x:.1f}, {frame.y:.1f}, {frame.z:.1f})")

    def nearby(self, start, end):
        return tuple(z for z in self.zones if not contains(start, z)
                     and max(start.y, end.y) >= z.y - 5)

    def path(self, points, protected):
        from safe_route import guide
        if not self.zones or len(points) < 2:
            return
        points = [XYZ(p.x, p.y, p.z) for p in points]
        zones = self.nearby(points[0], points[-1])
        if not any(crosses(a, b, z) for a, b in zip(points, points[1:]) for z in zones):
            return
        # If the pin itself is wet, stop on the near bank, still within throw range.
        end = points[-1]
        for z in zones:
            if contains(end, z):
                bank = next(p for p in reversed(points[:-1]) if not contains(p, z))
                dx, dz = bank.x - z.x, bank.z - z.z
                if hypot(dx, dz) < 0.01:
                    dx, dz = 1, 0
                scale = (z.radius + 1) / hypot(dx, dz)
                end = XYZ(z.x + dx*scale, end.y, z.z + dz*scale)
        points[-1] = end
        try:
            path = guide(points, self.world, zones=tuple(protected) + zones)
        except Blocked:
            self.log("无法生成安全水池绕行路线，保留原路径和首领避让限制")
            return
        self.log(f"绕开临时水池 · {len(path)} 个引导点")
        return path


def active(driver):
    memory = getattr(driver, "pools", None)
    return memory if isinstance(memory, Pools) else None


def observe(driver, frame):
    pools = active(driver)
    if pools is not None and frame is not None:
        pools.check(frame)
