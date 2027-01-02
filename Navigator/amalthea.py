"""Amalthea's shield and water attacks, calibrated from two local fights."""

import math
from collections import Counter

PET = 500364
SHIELD = 40007207
BURST = 40007208
WORLD = 101
# Skill 40007207 loops from 1155 back to 555. The five beams stop
# rotating near 425 and disappear before the first shield pulse at 560.
PULSES = (560, 760, 960)
DODGE_LEAD = 0.24


def phase(sample):
    if not sample or not sample.battle or sample.world != WORLD:
        return None
    return next((m for m in sample.enemies if m.pet == PET and m.fps == 60
                 and 0 <= m.frame < m.total and (m.skill, m.total) in
                 ((SHIELD, 1250), (BURST, 470))), None)


def origin(sample, boss):
    # Several water emitters share the exact XZ of the sphere. The boss
    # itself moves up to 3.5 m away. Orbiting emitters are not the centre.
    points = Counter((b.x, b.z) for b in sample.shots
                     if b.owner == boss.entity and b.pet == PET and b.skill == SHIELD)
    if points:
        point, count = points.most_common(1)[0]
        if count >= 2:
            return point


class Tide:
    def __init__(self):
        self.boss = self.center = None
        self.hazards = []
        self.fronts = {}

    def update(self, sample):
        last, previous = self.boss, self.center
        self.boss = m = phase(sample)
        self.hazards = []
        self.center = None
        if not m or not last or last.entity != m.entity or last.skill != m.skill or m.frame < last.frame:
            self.fronts.clear()
            previous = None
        if not m:
            return
        if m.skill == BURST:
            if m.distance <= 30 and "101:221:D" in m.windows.split("+"):
                self.hazards.append(((101 - m.frame) / 60, "护壳爆炸", 101))
            return

        self.center = origin(sample, m)
        distance = math.hypot(*self.center) if self.center else m.distance
        if not 0 < distance <= 35:
            return
        if 244 <= m.frame <= 425 and self.center:
            self.beams(sample, m, previous, last)
        # Early waves spawn at the centre. In the loop a telegraph precedes
        # each wave by ~1.2 s. Fit contact to horizontal distance, not to the
        # emitter's velocity (it stays still even as the wave expands).
        for start in (180, 276, 369, *PULSES):
            release = start if start < 555 else start + 73
            if not release - 42 <= m.frame <= release + 180:
                continue
            # Establish the set of old emitters well before the earliest
            # observed birth, even when polling skips several frames.
            if self.center and release - 35 <= m.frame <= release + 7:
                emitted = {b.entity for b in sample.shots
                           if b.owner == m.entity and b.skill == SHIELD
                           and (b.x, b.z) == self.center}
                earlier = self.fronts.get(start)
                if earlier is None:
                    self.fronts[start] = emitted, release
                elif emitted - earlier[0]:
                    self.fronts[start] = emitted, m.frame
            release = self.fronts.get(start, (None, release))[1]
            eta = (release - m.frame) / 60 + max(0, distance - 2) / 12.5
            self.hazards.append((eta, "水波", start))

    def beams(self, sample, m, previous, last):
        x, z = self.center
        bearing = math.atan2(-z, -x)
        # Five radial beams spaced 72 degrees apart, rotating 40 degrees/s.
        # Measure the player's own angular movement between game frames.
        speed = 40.
        if previous and 0 < m.frame - last.frame <= 6:
            delta = math.remainder(bearing - math.atan2(-previous[1], -previous[0]), math.tau)
            speed -= max(-30, min(30, math.degrees(delta) * 60 / (m.frame - last.frame)))
        for b in sample.shots:
            if b.owner != m.entity or b.skill != SHIELD:
                continue
            dx, dz = b.x - x, b.z - z
            if not 8.9 <= math.hypot(dx, dz) <= 9.1:
                continue
            angle = math.degrees(math.remainder(bearing - math.atan2(dz, dx), math.tau))
            if -3 <= angle <= 48 and m.frame + angle / speed * 60 <= 430:
                self.hazards.append((angle / speed, "旋转水柱", b.entity))

    def emitter(self, shot):
        if not self.center or shot.owner != self.boss.entity or shot.skill != SHIELD:
            return False
        radius = math.hypot(shot.x - self.center[0], shot.z - self.center[1])
        return radius < .1 or abs(radius - 9) < .1

    def imminent(self, seconds, used):
        return any(-.06 <= eta <= seconds and ("mob", self.boss.entity, kind, event) not in used
                   for eta, kind, event in self.hazards)


class DodgeRelay:
    """Short, nonblocking switch requests. Never use the normal rotation's wait loop."""

    RECOVERY = 1.15
    SWITCH_WAIT = .55

    def __init__(self):
        self.uses = {}
        self.pending = None
        self.retry_at = 0.

    def dodged(self, entity, now):
        count, last = self.uses.get(entity, (0, -math.inf))
        self.uses[entity] = (count + 1 if now - last < self.RECOVERY else 1, now)

    def exhausted(self, entity, now):
        count, last = self.uses.get(entity, (0, -math.inf))
        return count >= 3 and now - last < self.RECOVERY

    def choose(self, frame, hero, now, incoming):
        if self.pending is not None:
            if hero.entity == self.pending and not hero.switching:
                self.pending = None
            elif now < self.retry_at:
                return
            else:
                self.pending = None
        if (not incoming or hero.switching or now < self.retry_at
                or hero.dodge and not self.exhausted(hero.entity, now)):
            return
        candidates = [other for other in frame.team
                      if other.entity != hero.entity and other.hp > 0
                      and other.slot in (1, 2, 3) and other.dodge and not other.switching
                      and not self.exhausted(other.entity, now)
                      and frame.entry_ready.get(other.entity) is not False]
        if candidates:
            target = min(candidates, key=lambda h: (not frame.entry_ready.get(h.entity),
                                                    self.uses.get(h.entity, (0, 0))[1], h.slot))
            self.pending = target.entity
            self.retry_at = now + self.SWITCH_WAIT
            return target
