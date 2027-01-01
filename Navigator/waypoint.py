"""One manually selected map pin, independent of route and worker targets."""

import time
from contextlib import suppress
from math import hypot, isfinite

from PySide6.QtCore import QObject, Signal

from route_preview import FOLDER, write


class Waypoint(QObject):
    changed = Signal()
    cleared = Signal()

    def __init__(self, path=FOLDER / "waypoint.status"):
        super().__init__()
        self.path = path
        self.spot = None
        self.player = None
        self.name = self.payload = self.published = ""
        self.last = 0
        with suppress(OSError):
            path.unlink(missing_ok=True)

    def select(self, spot, number=None):
        if not all(isfinite(v) for v in (spot.x, spot.z)) or (
            spot.y is not None and not isfinite(spot.y)
        ):
            self.clear()
            return
        name = " ".join(spot.name.split())[:16] or "目标"
        if number is not None:
            name += f" #{number}"
        y = "-" if spot.y is None else f"{spot.y:.3f}"
        payload = f"{spot.world} {spot.x:.3f} {y} {spot.z:.3f} {name}"
        if self.payload != payload:
            self.spot, self.name, self.payload = spot, name, payload
            self.changed.emit()

    def observe(self, player):
        old = self.distance() if self.spot else None
        self.player = player
        if self.spot and old != self.distance():
            self.changed.emit()

    def distance(self):
        player = self.player
        s = self.spot
        if not s or not player:
            return "等待定位"
        if player.world != s.world:
            return "跨地图"
        flat = hypot(player.x - s.x, player.z - s.z)
        if s.y is None:
            return f"水平 {flat:.1f} m"
        return f"{hypot(flat, player.y - s.y):.1f} m"

    def clear(self):
        self.spot = None
        self.payload = self.name = ""
        self.cleared.emit()
        self.changed.emit()

    def sync(self, connected):
        if not connected or not self.payload:
            if self.published:
                self.path.unlink(missing_ok=True)
                self.published = ""
            return
        now = time.monotonic()
        if self.payload != self.published or now - self.last >= 1:
            write(self.path, f"{time.time_ns()} {self.payload}")
            self.published, self.last = self.payload, now
