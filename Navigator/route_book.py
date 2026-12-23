"""Build the two catalogues and compute their system paths before display."""

import json
from collections import defaultdict
from dataclasses import dataclass, field, replace
from hashlib import sha256
from math import isfinite

import boss_avoid
import sweep
from boss_settings import Policy
from model import BASE, DATA, FORMS, WORLDS, located, snapshot, transfer_nodes

NAME = 0
FAMILY = 3  # Leave old drawing files for views 1 and 2 untouched.


def title(pet, mode):
    return FORMS[pet]["name"] + ("族" if mode == FAMILY else "")


def highest(spot):
    return max(spot.forms, key=spot.chain.index)


def distributions(areas, frame, mode):
    # A Spot already contains exactly one evolution chain. Do not add the same
    # group again for each of its forms, or add mutually exclusive compositions.
    choices = {}
    for area in areas:
        s = located(area, frame)
        state = snapshot(s, frame)
        active = bool(state and state[0] == s.group_id)
        for pet in [s.chain[-1]] if mode == FAMILY else s.forms:
            key = (pet, s.object_id if s.conditional else s.line)
            rank = (
                (active, s.chain.index(highest(s)), len(s.sites))
                if mode == FAMILY
                else (active, sum(p.pet == pet for p in s.sites))
            )
            if key not in choices or rank > choices[key][0]:
                choices[key] = rank, s
    groups = defaultdict(list)
    for (pet, _), (_, s) in choices.items():
        groups[pet].append(s)
    return dict(groups)


def ignore_file(world, mode, pet):
    prefix = "ignored-family" if mode == FAMILY else "ignored"
    return sweep.drawing(world, pet, mode).with_name(f"{prefix}-{world}-{pet}.json")


def read_ignored(path):
    if not path.exists():
        return set()
    ids = json.loads(path.read_text("utf8"))
    if not isinstance(ids, list) or not all(type(i) is int for i in ids):
        raise ValueError(f"忽略列表格式错误 · {path.name}")
    return set(ids)


def invalid_file(world):
    return DATA / "routes" / f"invalid-{world}.json"


def ignore_invalid(areas):
    """Use the same IDs as both catalogue toggles. Keep saved route anchors intact."""
    from sharing import write_json

    changes = defaultdict(set)
    history = defaultdict(set)
    for area in areas:
        world = area.world
        changes[ignore_file(world, FAMILY, area.chain[-1])].update(sweep.member_ids(area, None))
        for pet in area.forms:
            changes[ignore_file(world, NAME, pet)].update(sweep.member_ids(area, pet))
        history[invalid_file(world)].add(area.line)
    for path, keys in (*changes.items(), *history.items()):
        old = read_ignored(path)
        if not keys <= old:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(path, sorted(old | keys))


@dataclass
class Entry:
    spots: list
    ignored: set
    legs: list
    key: str = ""
    policy: Policy = field(default_factory=Policy)


CACHE = DATA / "routes" / "plans"
PLAN_VERSION = 1


def pin_key(nodes):
    return sorted((n.id, n.x, n.y, n.z) for n in nodes.values())


def cached_entry(spots, pet, ignored, nodes, pins, previous=None, avoid_boss=False, policy=None):
    if policy is None:
        policy = Policy(not avoid_boss, avoid_boss)
    active = [
        s
        for s in spots
        if s.object_id
        and s.group_id
        and s.y is not None
        and not sweep.member_ids(s, pet) <= ignored
        and not policy.blocked(s, pet)
    ]
    signature = [
        PLAN_VERSION,
        sweep.TRANSFER_MARGIN,
        sweep.CRUISE_SPEED,
        pins,
        [(s.world, s.line, s.x, s.y, s.z) for s in active],
    ]
    if policy.avoid and active:
        # Match sweep.plan's family exemption. The active list above already
        # accounts for excluded bosses and manual ignores without conflating them.
        first = active[0]
        target = None
        if policy.include and all(s.pet in first.chain for s in active):
            target = pet or first.pet
        zones = boss_avoid.zones_for(first.world, target)
        signature.append(["avoid_boss-v2", [(z.x, z.y, z.z, z.radius, z.height) for z in zones]])
    key = sha256(json.dumps(signature, separators=(",", ":")).encode()).hexdigest()
    if previous and previous.key == key and previous.ignored == ignored and previous.spots == spots:
        if previous.policy == policy:
            return previous, None
        return replace(previous, policy=policy), None
    entry = Entry(spots, ignored, [], key, policy)
    if not active:
        return entry, None
    file = CACHE / (key + ".json")

    def compute_missing():
        entry.legs = sweep.system_path(
            active, nodes, avoid_boss=policy.avoid, include_boss=policy.include
        )
        rows = [[leg.spot.line, leg.seconds, leg.node] for leg in entry.legs]
        try:
            file.parent.mkdir(exist_ok=True, parents=True)
            tmp = file.with_suffix(".tmp")
            tmp.write_text(json.dumps(rows), "utf8")
            tmp.replace(file)
        except OSError:
            pass  # A read-only cache must not prevent sweeping.

    try:
        lookup = {s.line: s for s in active}
        source = file
        if not file.exists() and DATA != BASE:
            source = BASE / "routes" / "plans" / file.name
        rows = json.loads(source.read_text("utf8"))
        if len(rows) != len(active) or not rows[0][2]:
            raise ValueError()
        entry.legs = [
            sweep.Leg(lookup.pop(line), seconds, node)
            for line, seconds, node in rows
            if (node is None or node in nodes) and isfinite(seconds) and seconds >= 0
        ]
        if lookup or any(not sweep.usable_landing(leg.node, leg.spot) for leg in entry.legs):
            raise ValueError()
        return entry, None
    except (OSError, KeyError, IndexError, ValueError, TypeError, OverflowError):
        return entry, compute_missing


def compute(spots, pet, ignored, nodes, avoid_boss=False, policy=None):
    entry, work = cached_entry(
        spots, pet, ignored, nodes, pin_key(nodes), avoid_boss=avoid_boss, policy=policy
    )
    if work:
        work()
    return entry


def prepare(
    catalog,
    frame,
    progress=None,
    worlds=WORLDS,
    existing=None,
    solve=None,
    avoid_boss=False,
    settings=None,
):
    book = {}
    nodes = {}
    pending = []
    for w in worlds:
        areas = [s for s in catalog.values() if s.world == w]
        nodes[w] = transfer_nodes(w, frame.nodes if frame and frame.world == w else None)
        pins = pin_key(nodes[w])
        for mode in (NAME, FAMILY):
            entries = book[w, mode] = {}
            previous = (existing or {}).get((w, mode), {})
            for pet, spots in distributions(areas, frame, mode).items():
                ignored = read_ignored(ignore_file(w, mode, pet))
                entry, work = cached_entry(
                    spots,
                    None if mode == FAMILY else pet,
                    ignored,
                    nodes[w],
                    pins,
                    previous.get(pet),
                    avoid_boss=avoid_boss,
                    policy=settings.get(w, mode, pet) if settings is not None else None,
                )
                entries[pet] = entry
                if work:
                    pending.append((f"{WORLDS[w]}  ·  {title(pet, mode)}", work))

    def generate(report):
        for done, (name, work) in enumerate(pending):
            report(done, len(pending), name)
            work()
        report(len(pending), len(pending), "默认路径已生成")

    if pending:
        if solve:
            solve("正在生成默认扫荡路径", generate)
        else:
            generate(progress or (lambda *_: None))
    return book, nodes
