"""React to imminent, targeted attacks observed by the read-only Lua feed."""

import math
from recovery import clock as time
from dataclasses import dataclass

import amalthea
from skill_book import Sample, decode
from skill_capture import Feed

# A recorded fireball stayed alive for 4.1 seconds. A missed sample invalidates
# its velocity estimate, but must not rearm an already defended projectile.
SHOT_MEMORY_MS = 5000

# First contact frames (60 fps) from interrupted casts and aligned damage records.
# Only used with matching runtime damage flags. Charges can reach the player later.
CONTACT = {
    (500037, 31001101): (59, 125),
    (500038, 31001202): (93, 225),
    (500039, 31001301): (54, 130),
    (500039, 31001303): (55, 114),
}


# Two overlapping hitboxes belong to the same continuous seed volley.
# Damage records advanced at frame 191, before HP changed at frame 203.
def seed_volley(m):
    return (m.pet, m.skill, m.total, m.fps) == (500024, 32001007, 327, 60) and set(
        m.windows.split("+")
    ) == {"115:221:D", "128:221:D"}


def response(damage):
    flags = {part.partition(":")[2] for part in damage.split("+")}
    return {"P": "parry", "D": "dodge"}.get(next(iter(flags))) if len(flags) == 1 else None


def attack_range(m):
    # 菇噜噜 starts the lunge ~8.5 m away. At 5 m the hitbox is already active.
    if (m.pet, m.skill) == (500213, 32001101):
        return 11
    if seed_volley(m):
        return 10
    return 8 if m.skill == 301022 else 5


def impacts(m):
    if m.fps <= 0 or not 0 <= m.frame < m.total:
        return
    if seed_volley(m):
        for hit in (115, 191):
            if hit - 11 <= m.frame <= hit + 4:
                yield hit, (hit - m.frame) / m.fps, "dodge"
        return
    contact, total = CONTACT.get((m.pet, m.skill), (0, 0))
    if total != m.total or m.fps != 60:
        contact = 0
    if m.windows:
        for part in m.windows.split("+"):
            start, stop, flag = part.split(":")
            start, stop = int(start), int(stop)
            action = {"P": "parry", "D": "dodge"}.get(flag)
            if not action or not 0 <= start <= stop <= m.total:
                continue
            hit = contact if start <= contact <= stop else start
            # At close range a charge can connect as soon as its hitbox opens.
            early = start if (m.pet, m.skill) == (500038, 31001202) and m.distance <= 3.6 else hit
            if early - 0.19 * m.fps <= m.frame <= min(stop, hit + 0.07 * m.fps):
                yield start, (early - m.frame) / m.fps, action
    elif contact and response(m.damage) == "parry" and contact - 11 <= m.frame < contact:
        yield contact, (contact - m.frame) / m.fps, "parry"


def intercept(prev, current, dt):
    """Seconds until the inbound shot reaches the player's body, in relative space."""
    if not 0.01 <= dt <= 0.14:
        return
    # Unity reports the player's feet. Aim the estimate at the torso.
    pos = (current.x, current.y - 1.0, current.z)
    vel = tuple((p - q) / dt for p, q in zip(pos, (prev.x, prev.y - 1.0, prev.z)))
    speed2 = sum(v * v for v in vel)
    if speed2 < 4:
        return
    closest = -sum(p * v for p, v in zip(pos, vel)) / speed2
    if not 0 < closest <= 0.36:
        return
    miss = math.hypot(*(p + v * closest for p, v in zip(pos, vel)))
    if miss > 1.4:
        return
    # Slow homing orbs hit before their centre reaches the torso. Recompute
    # each frame as they turn. Keep the outer margin for grazing trajectories.
    entry = closest - math.sqrt(max(0, 1.05**2 - miss**2) / speed2)
    # Compensate one sampling interval for fast shots. Slow homing orbs
    # still need a late decision because their direction keeps changing.
    lead = 0.19 + (min(0.055, dt) if speed2 >= 15**2 else 0)
    if entry <= lead:
        return max(0.0, entry)


class Predictor:
    def __init__(self):
        self.previous = None
        self.used = {}
        self.pending = []
        self.reason = ""
        self.tide = amalthea.Tide()

    def update(self, s):
        old = self.previous
        self.previous = s
        self.pending = []
        if old and (s.world != old.world or s.ms < old.ms):
            self.used.clear()
            self.tide = amalthea.Tide()
        if old and (s.world != old.world or s.hero != old.hero or not 0 < s.ms - old.ms <= 200):
            old = None
        prior_boss = self.tide.boss
        self.tide.update(s)
        boss = self.tide.boss
        for eta, kind, event in self.tide.hazards:
            if -.06 <= eta <= amalthea.DODGE_LEAD:
                self.pending.append((eta, "dodge", ("mob", boss.entity, kind, event),
                                     f"阿玛尔蒂亚 · {kind} · 第 {boss.frame} 帧 · 预计 {max(eta, 0):.2f} 秒"))
        enemies = {m.entity: m for m in old.enemies} if old else {}
        shots = {b.entity: b for b in old.shots} if old else {}
        keep = set()
        for m in s.enemies:
            last = enemies.get(m.entity)
            # The emitter survives a party switch. Do not spend another
            # dodge on the same wave just because the hero id changed.
            if m is boss and prior_boss and prior_boss.entity == m.entity:
                last = prior_boss
            if last and last.skill == m.skill and last.frame <= m.frame:
                keep.add(("mob", m.entity))
            if m is boss:
                continue
            if (
                m.skill <= 0
                or not 0 <= m.distance <= attack_range(m)
                or (s.hero not in m.targets if m.targets else m.lock != s.hero)
            ):
                continue
            for start, eta, action in impacts(m):
                if m.skill == 301022:  # One advancing line of fire, six overlapping probes.
                    start = 0
                key = ("mob", m.entity, start)
                self.pending.append((eta, action, key, f"技能 {m.skill} · 第 {m.frame} 帧"))
        # A new melee cast can reuse the same hit window. Projectiles instead
        # survive brief gaps in the feed and changes of the controlled hero.
        self.used = {
            key: seen
            for key, seen in self.used.items()
            if key[:2] in keep or (key[0] == "shot" and s.ms - seen <= SHOT_MEMORY_MS)
        }
        for b in s.shots:
            # Stationary wave/beam emitters only look inbound when the player
            # runs toward them. Their danger is handled by the radial model.
            if self.tide.emitter(b):
                continue
            key = ("shot", b.entity, b.owner, b.skill)
            if key in self.used:
                self.used[key] = s.ms
                continue
            last = shots.get(b.entity)
            if not last or (b.owner, b.skill) != (last.owner, last.skill):
                continue
            action = response(b.damage)
            if b.target not in (0, s.hero):
                continue
            eta = intercept(last, b, (s.ms - old.ms) / 1000)
            if eta is not None:
                reason = f"弹道 {b.skill} · 弹体 #{b.entity} · 来源 #{b.owner} · 预计 {eta:.2f} 秒"
                self.pending.append((eta, action, key, reason))

    def sample(self, *, dodge=True, parry=True, travelling=False, shots_only=False):
        options = []
        for eta, action, key, reason in self.pending:
            if key in self.used or (shots_only and key[0] != "shot"):
                continue
            if travelling and key[0] == "shot":
                # An incoming projectile can outlive its caster and combat flag.
                action = "parry" if parry else "dodge"
            if action:
                options.append((eta, action, key, reason))
        if not dodge:
            options = [v for v in options if parry and v[1] == "parry"]
        s = self.previous
        # Slow motion can leave Xiaoyu in the same dodge after the real-time
        # cooldown has expired. Keep watching for later hits of the volley.
        if s and s.role == 101010 and s.own_skill == 10101048 and s.own_frame < 20:
            options = [v for v in options if v[1] != "dodge"]
        if not options:
            return
        eta, action, _key, self.reason = min(options)
        # A dodge can also handle the simultaneous blockable attack.
        if any(a == "dodge" and t <= eta + 0.07 for t, a, _, _ in options):
            action = "dodge"
        self.used.update((k, s.ms) for t, _, k, _ in options if t <= eta + 0.07)
        return action


@dataclass
class DefenseAttempt:
    key: str | int
    start: float
    before: Sample
    skill: int
    confirmed: bool = False
    hurt: bool = False

    def observe(self, sample):
        if not sample or (sample.world, sample.hero, sample.role) != (
            self.before.world,
            self.before.hero,
            self.before.role,
        ):
            return
        if not 0 < sample.ms - self.before.ms <= 450:
            return
        # Stationary Shift uses EvadeBack. A short startup can fall between
        # samples, leaving only Xiaoyu's measured follow-up visible.
        skills = {self.skill}
        if self.key != "right":
            skills.add(self.before.back_dodge_id)
        if self.before.role == 101010:
            skills.add(10101049 if self.key == "right" else 10101048)
        if (
            sample.own_skill > 0
            and sample.own_skill in skills
            and (
                self.before.own_skill != sample.own_skill
                or sample.own_frame < self.before.own_frame
            )
        ):
            self.confirmed = True
        self.hurt |= sample.hp < self.before.hp


class Watch:
    def __init__(self, log, *, feedback=False):
        self.log = log
        self.feed = Feed()
        self.predictor = Predictor()
        self.stamp = None
        self.ready = False
        self.dodge = self.parry = False
        self.last_defense = None
        self.warn_at = time.monotonic() + 3
        try:
            self.feed.start(capture=False, feedback=feedback)
        except (ValueError, OSError) as exc:
            raise RuntimeError(f"无法启动 Lua 自动防御 · {exc}") from exc

    def observe(self, now, f):
        self.ready = False
        try:
            stamp = self.feed.file.stat()
            if not -0.01 <= time.time() - stamp.st_mtime <= 0.18:
                raise ValueError
            if stamp.st_mtime_ns != self.stamp:
                line = self.feed.file.read_text("utf-8-sig")
                if not line.endswith("\n"):
                    raise ValueError
                # Use the two most recent Lua positions even if a key hold or
                # a delayed frame caused Python to miss a projectile's spawn.
                rows = line.splitlines()
                latest = decode(rows[-1])
                previous = self.predictor.previous
                if len(rows) > 1:
                    prior = decode(rows[-2])
                    if prior.ms < latest.ms and (
                        previous is None or prior.ms > previous.ms or latest.ms < previous.ms
                    ):
                        self.predictor.update(prior)
                self.predictor.update(latest)
                if (previous and latest.battle and latest.hero == previous.hero
                        and latest.world == previous.world and 0 < latest.ms - previous.ms <= 500
                        and latest.hp < previous.hp):
                    detail = ""
                    if self.last_defense:
                        entity, when, action = self.last_defense
                        if entity == latest.hero and 0 <= latest.ms - when <= 1000:
                            detail = f" · 距{action}预判 {latest.ms - when} 毫秒"
                    self.log(f"战斗掉血 {previous.hp - latest.hp} · 最近伤害技能 {latest.damage_skill}"
                             f" · 来源 #{latest.attacker}{detail}")
                self.stamp = stamp.st_mtime_ns
            s = self.predictor.previous
            current = bool(
                s
                and s.world == f.world
                and s.hero == f.current
                and f.motion_ms is not None
                and abs(s.ms - f.motion_ms) < 250
            )
            self.ready = bool(current and s.battle and f.in_battle)
            team = getattr(f, "team", None)
            hero = next((h for h in team or () if h.entity == f.current), None)
            self.dodge = team is None or bool(hero and hero.dodge and not hero.switching)
            self.parry = team is None or bool(hero and hero.counter and not hero.switching)
            self.warn_at = now + 3
            return s if current else None
        except (OSError, ValueError, IndexError, TypeError):
            if now >= self.warn_at:
                self.log("Lua 敌方技能采样不可用，暂停自动防御")
                self.warn_at = now + 8

    def travel_key(self, f):
        now = time.monotonic()
        if not self.observe(now, f):
            return
        cue = self.predictor.sample(dodge=self.dodge, parry=self.parry,
                                    travelling=True, shots_only=not self.ready)
        if cue:
            self.log("赶路防御 · " + self.predictor.reason)
            return "right" if cue == "parry" and self.parry else "dodge"

    def sample(self, now):
        if self.ready:
            action = self.predictor.sample(dodge=self.dodge, parry=self.parry)
            if action:
                s = self.predictor.previous
                name = "格挡" if action == "parry" and self.parry else "闪避"
                self.last_defense = s.hero, s.ms, name
                self.log("Lua 预判 · " + self.predictor.reason)
            return action

    def close(self):
        self.feed.close()
