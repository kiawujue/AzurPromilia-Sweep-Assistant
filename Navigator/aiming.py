"""Camera steering from the live Lua monster scan and camera forward vector."""

import math
from recovery import clock as time
from dataclasses import dataclass

import background
from model import Spot, alive

CHASE_STOP = 9.0
LOCK_RANGE = 12.0
LOCK_APPROACH = 9.0

YAW_TOLERANCE = 12.0
LOCK_HEIGHT = 3.0
AIRBORNE_HEIGHT = 5.0


@dataclass(frozen=True)
class EngagedEnemy(Spot):
    """Bind a confirmed combatant to its live entity, independent of map groups."""

    entity: int = 0


def combat_height(frame, mob, *, verified=False):
    """Keep verified attackers eligible on both sides of a slope."""
    if frame.in_battle and (verified or mob.entity in frame.attackers):
        return AIRBORNE_HEIGHT
    return LOCK_HEIGHT


def lock_in_reach(frame):
    """Check range and life only. The caller still verifies the enemy's identity."""
    mob = frame.monsters.get(frame.locked)
    return bool(
        frame.locked and mob and frame.target_hp != (frame.locked, 0)
        and math.hypot(mob.x - frame.x, mob.z - frame.z) <= LOCK_RANGE
    )


class MimicTargets:
    """Track all live entities of one opened chest, independent of camera lock."""

    def __init__(self, box):
        self.world, self.owner = box.world, box.id
        self.box = box
        self.low_strikes = {}
        self.known = set()
        self.task = None
        self.participants = {}
        self.live = set()
        self.last_scan = None
        self.empty_scans = 0
        self.spawn_until = time.monotonic() + 1.5
        self.cleared = False

    def low_strike(self, frame, mob):
        """A locked mimic can report a position far below its own open chest."""
        entity = mob.entity
        if (frame.world != self.world or frame.in_battle is not True or self.cleared
                or frame.mount != 0 or frame.grounded is not True or frame.swimming
                or frame.locked != entity or frame.foes.get(entity, (None,))[0] != self.owner
                or entity not in self.live or not AIRBORNE_HEIGHT < frame.y - mob.y <= 10
                or abs(frame.y - self.box.y) > 3.5 or self.box.distance(frame) > 6
                or math.hypot(mob.x - frame.x, mob.z - frame.z) > 5):
            return False
        hp = (frame.target_hp[1] if frame.target_hp and frame.target_hp[0] == entity
              else frame.enemy_hp.get(entity))
        if hp is None or hp <= 0:
            return False
        # Lock retries and character swaps must not reset the trial. Only
        # confirmed damage to this exact actor can extend it.
        now = time.monotonic()
        previous = self.low_strikes.get(entity)
        if previous is None or hp < previous[0]:
            self.low_strikes[entity] = hp, now + 5
        return now < self.low_strikes[entity][1]

    def observe(self, frame):
        if (frame.world != self.world or frame.mode != "play" or not frame.scanned
                or frame.seq == self.last_scan or frame.in_battle is not True):
            return
        self.last_scan = frame.seq
        owned = {entity for entity, owner in frame.foes.items()
                 if entity > 0 and owner[0] == self.owner}
        self.known.update(owned)
        # The first spawn can have no group. Only accept a hostile ungrouped
        # entity without a pet form before any identified mimic was seen.
        if not self.known:
            self.known.update(e for e in frame.attackers if e not in frame.foes
                              and e in frame.monsters and frame.monsters[e].pet == 0)
        self.live = {e for e in self.known if e in frame.monsters
                     and (e in owned or e not in frame.foes)
                     and frame.target_hp != (e, 0) and frame.enemy_hp.get(e) != 0}
        # A scheduled stop may have joined this fight. Remember its verified
        # slot between casts, but never infer participation from a lock.
        if self.task:
            for e in frame.attackers:
                mob = frame.monsters.get(e)
                if mob and e in frame.foes and self.task(frame, e, mob):
                    self.participants[e] = frame.foes[e]
            self.live.update(e for e, slot in self.participants.items()
                             if frame.foes.get(e) == slot and e in frame.monsters
                             and frame.target_hp != (e, 0) and frame.enemy_hp.get(e) != 0)
        # Missing one actor scan or losing the lock is not a kill. Check the
        # entire owner group before using an explicit death as a fast exit.
        self.empty_scans = 0 if self.live else self.empty_scans + 1
        dead = self.known and all(frame.enemy_hp.get(e) == 0 or frame.target_hp == (e, 0)
                                  for e in self.known.union(self.participants))
        self.cleared = not self.live and bool(dead or (self.empty_scans >= 2 and
                             (self.known or time.monotonic() >= self.spawn_until)))

    def choose(self, frame):
        self.observe(frame)
        return active_attacker(frame, task=lambda f, entity, mob: entity in self.live)


def active_attacker(frame, spot=None, *, chest=False, exclude=(), task=None):
    """Keep an eligible lock in reach. Pick the nearest combatant on reacquisition."""
    if not frame.scanned or not frame.in_battle:
        return None
    # The spawned mimic can have no attacker flag between attacks. Its
    # live FOE owner is the dynamic chest ID, not a generic species ID.
    if (chest and spot and spot.kind == "ChestEnemies" and spot.world == frame.world
            and spot.line > 0 and task is None):
        matches = []
        for entity, (obj, group, slot) in frame.foes.items():
            if (obj != spot.line or entity <= 0 or entity in exclude
                    or frame.target_hp == (entity, 0) or frame.enemy_hp.get(entity) == 0):
                continue
            mob = frame.monsters.get(entity)
            if not mob or abs(mob.y-frame.y) > AIRBORNE_HEIGHT:
                continue
            distance = math.hypot(mob.x-frame.x,mob.z-frame.z)
            if distance <= 35:
                matches.append((entity != frame.locked, distance, entity))
        if matches:
            entity = min(matches)[-1]
            mob = frame.monsters[entity]
            obj, group, slot = frame.foes[entity]
            return entity, EngagedEnemy(
                frame.world, mob.pet, "宝箱怪", "w", 0, mob.x, mob.y, mob.z,
                object_id=obj, group_id=group, slot=slot, capacity=slot+1, entity=entity,
            )
    choices = []
    keep = frame.locked if lock_in_reach(frame) else 0
    distant_lock = None
    members = {(p.object_id, p.group_id, p.slot): p for p in spot.sites} if spot else {}
    for entity, mob in frame.monsters.items():
        owner = frame.foes.get(entity)
        if entity in exclude or not mob or entity <= 0 or frame.target_hp == (entity, 0) or frame.enemy_hp.get(entity) == 0:
            continue
        engaged = entity in frame.attackers
        if task is not None:
            # The task remembers confirmed participants between skill casts.
            if not task(frame, entity, mob):
                continue
            engaged = True
        member = members.get(owner)
        if not engaged and (
            chest or not member or member.pet != mob.pet or alive(member, frame) == 0
        ):
            continue
        if entity == keep:
            break
        distance = math.hypot(mob.x - frame.x, mob.z - frame.z)
        height = abs(mob.y - frame.y)
        if distance <= 35 and height <= AIRBORNE_HEIGHT:
            if entity == frame.locked:
                distant_lock = entity
            reachable = height <= combat_height(frame, mob)
            choices.append((not engaged, not reachable, distance, entity != frame.locked, entity))
    else:
        if not choices:
            return None
        if distant_lock is not None:
            nearby = [choice for choice in choices if choice[2] <= LOCK_APPROACH]
            entity = min(nearby)[-1] if nearby else distant_lock
        else:
            entity = min(choices)[-1]
    mob = frame.monsters[entity]
    obj, group, slot = frame.foes.get(entity, (0, 0, 0))
    if entity in frame.attackers or task is not None:
        return entity, EngagedEnemy(
            frame.world, mob.pet, "交战敌人", "w", 0, mob.x, mob.y, mob.z,
            object_id=obj, group_id=group, slot=slot, capacity=slot + 1, entity=entity,
        )
    return entity, Spot(
        frame.world,
        mob.pet,
        "交战敌人",
        "w",
        0,
        mob.x,
        mob.y,
        mob.z,
        object_id=obj,
        group_id=group,
        slot=slot,
        capacity=slot + 1,
    )


def candidate(frame, spot, pet):
    choices = []
    owners = {(p.object_id, p.group_id, p.slot) for p in spot.sites} if spot else None
    for mob in frame.monsters.values():
        dist = math.hypot(mob.x - frame.x, mob.z - frame.z)
        height = abs(mob.y - frame.y)
        if not 0.25 < dist <= 35 or height > 12 or frame.target_hp == (mob.entity, 0):
            continue
        owner = frame.foes.get(mob.entity)
        if owners is not None and owner and owner not in owners:
            continue
        # Match the living monster to a member position, not the empty group center.
        if (
            spot is not None
            and not owner
            and not any(
                p.pet == mob.pet and p.dist(mob) <= 18 and (p.y is None or abs(p.y - mob.y) <= 8)
                for p in spot.sites
            )
        ):
            continue
        # encounter() already limits the eligible members. Rank live positions
        # from the player, regardless of evolution stage or shared task order.
        choices.append((height > LOCK_HEIGHT, dist, not owner, mob.pet != pet, mob.entity, mob))
    return min(choices)[-1] if choices else None


def yaw_error(frame, mob):
    x, _, z = frame.forward
    dx, dz = mob.x - frame.x, mob.z - frame.z
    return math.degrees(math.atan2(dx * z - dz * x, dx * x + dz * z))


class Aim:
    def __init__(self):
        self.reset()

    def reset(self):
        self.entity = None
        self.last_seq = None
        self.previous = None
        self.gain = 0.1
        self.tilts = 0
        self.pitch_gain = 0.1
        self.last_pitch = None
        self.feedback = background.CameraFeedback()

    def aligned(self, frame, mob, turn, log):
        if self.entity != mob.entity:
            self.reset()
            self.entity = mob.entity
            distance = math.hypot(frame.x - mob.x, frame.z - mob.z)
            log(f"瞄准最近目标 · 奇波 {mob.pet} · 实体 #{mob.entity} · 距离 {distance:.1f} m")
        if not self.align_point(frame, mob, turn, log):
            return False
        if frame.locked or self.tilts >= 3:
            return True
        x, y, z = frame.forward
        pitch = math.degrees(math.atan2(y, math.hypot(x, z)))
        rise = mob.y - frame.y
        if abs(rise) < 1.2 and pitch <= 10:
            return True
        if frame.camera:
            cx, cy, cz = frame.camera
            up = mob.y + 0.75 - cy
            flat = math.hypot(mob.x - cx, mob.z - cz)
        else:
            # Older readers provide the camera direction but not its origin.
            up = rise - 0.5
            flat = math.hypot(mob.x - frame.x, mob.z - frame.z) + 3
        desired = max(-50, min(42, math.degrees(math.atan2(up, flat))))
        error = desired - pitch
        if abs(error) <= 5:
            return True
        if self.last_pitch:
            previous, move = self.last_pitch
            gain = (previous - pitch) / move
            if 0.02 <= gain <= 0.6:
                self.pitch_gain = gain
        dy = round(max(-180, min(180, -0.9 * error / self.pitch_gain)))
        log(f"调整镜头俯仰 · 高差 {rise:+.1f} 米 · 偏差 {error:+.1f}°")
        turn(0, dy)
        self.last_pitch = pitch, dy
        self.last_seq = frame.seq
        self.tilts += 1
        return False

    def align_point(self, frame, point, turn, log):
        if self.last_seq == frame.seq:
            return False
        error = yaw_error(frame, point)
        if abs(error) <= YAW_TOLERANCE:
            log(f"镜头已对准 · 水平偏差 {error:.1f}°")
            return True
        if self.feedback.recover(frame, log):
            self.last_seq = frame.seq
            self.previous = None
            return False
        if self.previous:
            old, move = self.previous
            measured = math.remainder(old - error, 360) / move
            if 0.02 < measured < 0.6:
                self.gain = 0.45 * self.gain + 0.55 * measured
        dx = round(max(-1250, min(1250, 0.98 * error / self.gain)))
        turn(dx)
        self.last_seq = frame.seq
        self.previous = (error, dx)
        return False
