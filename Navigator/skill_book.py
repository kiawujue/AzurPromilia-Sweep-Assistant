"""Build an evidence table from local combat sessions. Never infer parryability from damage."""

import csv
import json
import statistics
from collections import defaultdict
from dataclasses import asdict, dataclass, field

from model import BASE, FORMS

SAMPLES = BASE / "skill_samples"


@dataclass
class Threat:
    entity: int
    pet: int
    skill: int
    frame: int
    total: int
    phase: int
    targets: tuple
    lock: int
    distance: float
    fps: int
    rebound: int
    damage: str = ""
    windows: str = ""


@dataclass
class Shot:
    entity: int
    owner: int
    pet: int
    skill: int
    target: int
    x: float
    y: float
    z: float
    damage: str


@dataclass
class Sample:
    ms: int
    world: int
    hero: int
    hp: int
    battle: int
    damaged: int
    attacker: int
    damage_skill: int
    tail: int
    own_skill: int
    own_frame: int
    role: int
    errors: int
    enemies: list
    shots: list = field(default_factory=list)
    parry_id: int = 0
    dodge_id: int = 0
    back_dodge_id: int = 0


def decode(row):
    body, *bullets = row.rstrip().split("!")
    head, *parts = body.split("|")
    shots = []
    for bullet in bullets:
        v = bullet.split(",")
        shots.append(Shot(*map(int, v[:5]), *map(float, v[5:8]), v[8]))
    mobs = []
    for part in parts:
        v = part.split(",")
        targets = tuple(int(x) for x in v[6].split(":") if x not in ("", "?"))
        mobs.append(
            Threat(
                *map(int, v[:6]), targets, int(v[7]), float(v[8]), int(v[9]), int(v[10]), *v[11:13]
            )
        )
    values = list(map(int, head.split(",")))
    return Sample(*values[:13], mobs, shots, *values[13:])


@dataclass
class Cast:
    session: str
    ms: int
    entity: int
    pet: int
    name: str
    skill: int
    first: int
    last: int
    total: int
    fps: int
    distance: float
    last_ms: int
    targeted: bool = False
    locked: bool = False
    phases: dict = field(default_factory=dict)
    hits: list = field(default_factory=list)
    damage: str = ""
    windows: str = ""


def analyze(path, projectiles=None):
    previous = None
    active = {}
    recent = {}
    pending = []
    casts = []
    hits = []
    for row in path.read_text("utf8").splitlines():
        if not row:
            continue
        s = decode(row)
        if previous and (s.world != previous.world or s.ms - previous.ms > 250):
            previous = None
            active.clear()
            recent.clear()
            pending.clear()
        if projectiles is not None:
            for b in s.shots:
                key = (path.stem, b.entity, b.owner, b.skill)
                projectile = projectiles.setdefault(
                    key,
                    {
                        "session": path.stem,
                        "entity": b.entity,
                        "owner": b.owner,
                        "pet": b.pet,
                        "skill": b.skill,
                        "damage": b.damage,
                        "first_ms": s.ms,
                        "last_ms": s.ms,
                        "samples": 0,
                    },
                )
                projectile["samples"] += 1
                projectile["last_ms"] = s.ms
        current = {}
        for m in s.enemies:
            if m.skill <= 0:
                continue
            c = active.get(m.entity)
            if not c or m.skill != c.skill or m.frame < c.last:
                c = Cast(
                    path.stem,
                    s.ms,
                    m.entity,
                    m.pet,
                    FORMS.get(m.pet, {}).get("name", "未知"),
                    m.skill,
                    m.frame,
                    m.frame,
                    m.total,
                    m.fps,
                    m.distance,
                    s.ms,
                )
                casts.append(c)
            c.damage = m.damage or c.damage
            c.windows = m.windows or c.windows
            c.last = m.frame
            c.last_ms = s.ms
            c.total = max(c.total, m.total)
            c.targeted |= s.hero in m.targets
            c.locked |= s.hero == m.lock
            c.phases.setdefault(m.phase, m.frame)
            current[m.entity] = c
            recent[m.entity, m.skill] = c
        if previous and previous.hero == s.hero:
            loss = previous.hp - s.hp
            # LatestDamagedFrame can remain -1 even on a real damage event.
            # recordsTail advances before the visible health update.
            fresh = (
                s.tail >= 0 and s.tail != previous.tail and s.attacker > 0 and s.damage_skill > 0
            )
            pending = [h for h in pending if s.ms - h["ms"] <= 350 and h["hero"] == s.hero]
            if fresh:
                c = recent.get((s.attacker, s.damage_skill))
                if c and s.ms - c.last_ms > 1800:
                    c = None
                exact = c is not None and c.last_ms == s.ms
                if exact:
                    c.hits.append(c.last)
                hit = {
                    "ms": s.ms,
                    "hero": s.hero,
                    "attacker": s.attacker,
                    "damage_skill": s.damage_skill,
                    "cast_start_ms": c.ms if c else None,
                    "age_ms": s.ms - c.ms if c else None,
                    "frame": c.last if exact else None,
                    "distance": c.distance if c else None,
                    "hp_loss": None,
                    "hp_delay_ms": None,
                }
                hits.append(hit)
                pending.append(hit)
            if loss > 0 and pending:
                h = pending.pop(0)
                h["hp_loss"] = loss
                h["hp_delay_ms"] = s.ms - h["ms"]
        else:
            pending.clear()
        active = current
        previous = s
    return casts, hits


def build(directory=SAMPLES):
    reference = directory / "damage_reference.json"
    historical = json.loads(reference.read_text("utf-8-sig")) if reference.exists() else {}
    entries = defaultdict(list)
    records = []
    projectiles = {}
    timelines = defaultdict(list)
    for path in directory.glob("session-*.tracks"):
        for row in path.read_text("utf8").splitlines():
            key, *parts = row.split(";")
            for part in parts:
                name, start, end, info = part.split(",", 3)
                item = {"kind": name, "start": int(start), "end": int(end), "info": info.strip()}
                if item not in timelines[key]:
                    timelines[key].append(item)
    for path in sorted(directory.glob("session-*.log")):
        casts, hits = analyze(path, projectiles)
        for c in casts:
            entries[c.pet, c.skill].append(c)
        records.extend(dict(session=path.stem, **h) for h in hits)
    db = {}
    for (pet, skill), casts in sorted(entries.items()):
        frames = [c.hits[0] for c in casts if c.hits]
        ages = [
            h["age_ms"]
            for h in records
            if h["damage_skill"] == skill
            and any(
                (c.session, c.entity, c.ms) == (h["session"], h["attacker"], h["cast_start_ms"])
                for c in casts
            )
        ]
        db[f"{pet}/{skill}"] = {
            "name": casts[0].name,
            "casts": len(casts),
            "projectiles": sum(
                1 for p in projectiles.values() if p["pet"] == pet and p["skill"] == skill
            ),
            "reference_damage": historical.get(str(skill)),
            "damage": sorted({c.damage for c in casts if c.damage}),
            "windows": sorted({c.windows for c in casts if c.windows}),
            "timeline": timelines[f"{pet}/{skill}"],
            "targeted": sum(c.targeted for c in casts),
            "locked": sum(c.locked for c in casts),
            "first_hit_frames": frames,
            "observed_damage_ms": ages,
            "median_observed_frame": statistics.median(frames) if frames else None,
            "phases": {
                str(p): [c.phases[p] for c in casts if p in c.phases]
                for p in sorted({p for c in casts for p in c.phases})
            },
        }
    (directory / "observations.json").write_text(
        json.dumps(db, indent=2, ensure_ascii=False), encoding="utf8"
    )
    for name, rows in [
        ("casts", [asdict(c) for casts in entries.values() for c in casts]),
        ("hits", records),
        ("projectiles", list(projectiles.values())),
    ]:
        with (directory / (name + ".csv")).open("w", encoding="utf-8-sig", newline="") as out:
            if rows:
                writer = csv.DictWriter(out, fieldnames=list(rows[0]))
                writer.writeheader()
                writer.writerows(rows)
    return db


if __name__ == "__main__":
    print(json.dumps(build(), ensure_ascii=False, indent=2))
