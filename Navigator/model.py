"""Static spawn catalogue and the local AzurLua reader protocol."""

import json
import os
import time
from collections import Counter
from dataclasses import dataclass, field, replace
from math import hypot, isfinite
from pathlib import Path

from portable import detect
from userdata import BASE, DATA

APP_NAME = "蓝色星原·扫荡助手"

ROOT = detect()
READER_ID = "kibo.sweep.session"
STATE = ROOT / "state" / READER_ID / "nav.txt"
WORLDS = {100: "新芽山谷", 101: "弗利斯城邦"}
FORMS = {row["petId"]: row for row in json.loads((BASE / "kibo.json").read_text("utf8"))["forms"]}


def family_name(pet):
    row = FORMS[pet]
    return row["name"] + ("族" if len(row["chain"]) > 1 else "")


# Offline catalogue snapshot of the two random group columns, keyed by world too.
SPAWN_PERIODS = {
    (world, obj, gid): period for world, obj, gid, period in
    json.loads((BASE / "maps/spawn_periods.json").read_text("utf8"))
}
MAPS = {100: ("xysg.webp", 11, -44, 2100), 101: ("fls.webp", 600, 600, 2500)}
ROAMING = {(100, 500220): (200940, 3230), (101, 500313): (200281, 3231)}
KINDS = {"w": "野外", "b": "首领", "f": "敌对", "r": "随机敌对"}


@dataclass(frozen=True)
class Spot:
    world: int
    pet: int
    name: str
    kind: str
    line: int
    x: float
    y: float | None
    z: float
    members: tuple = ()
    object_id: int = 0
    group_id: int = 0
    slot: int = 0
    capacity: int = 1
    conditional: bool = False
    rate: str = ""
    exact: bool = False
    variants: tuple = ()
    roaming: bool = False
    center: tuple = ()

    def dist(self, other):
        return hypot(self.x - other.x, self.z - other.z)

    @property
    def sites(self):
        return self.members or (self,)

    @property
    def forms(self):
        return tuple(dict.fromkeys(p.pet for p in self.sites))

    @property
    def chain(self):
        return FORMS.get(self.pet, {}).get("chain", [self.pet])

    @property
    def title(self):
        if not self.pet:
            return self.name
        return "、".join(FORMS[k]["name"] for k in self.forms) + self.area

    @property
    def area(self):
        if self.kind == "日常BOSS":
            return self.kind
        return "群居区" if self.members else "单点区域"


@dataclass(frozen=True)
class Node:
    id: int
    birth: int
    x: float
    y: float
    z: float
    name: str
    unlocked: bool | None = None
    screen: tuple | None = None
    projected: tuple | None = None


@dataclass(frozen=True)
class Monster:
    entity: int
    pet: int
    x: float
    y: float
    z: float


@dataclass(frozen=True)
class Hero:
    slot: int
    role: int
    entity: int
    hp: int
    q: int
    e: int
    r: int
    synergy_ready: int
    skill: int
    skill_frame: int
    switching: int
    counter: int
    dodge: int
    q_active: int = 0


@dataclass
class Frame:
    seq: int
    world: int
    x: float
    y: float
    z: float
    width: int
    height: int
    mode: str
    scene: int = 0
    selected: int = 0
    detail: bool = False
    button: tuple | None = None
    nodes: dict = field(default_factory=dict)
    forward: tuple | None = None
    mount: int = -1  # Lua: negative = pending, 0 = on foot, positive = OnMount.
    boost_ready: bool = False
    monsters: dict = field(default_factory=dict)
    scanned: bool = False
    groups: dict = field(default_factory=dict)
    groups_ready: bool = False
    born: dict = field(default_factory=dict)
    team: tuple[Hero, ...] = ()
    current: int = 0
    locked: int = 0
    in_battle: bool | None = None
    entry_ready: dict[int, bool] = field(default_factory=dict)
    skill_cooldowns: dict[int, dict[str, int]] = field(default_factory=dict)
    foes: dict = field(default_factory=dict)
    motion_ms: int | None = None
    mark: tuple | None = None
    rarities: dict = field(default_factory=dict)
    break_ready: bool | None = None
    cards: dict[int, int] = field(default_factory=dict)
    map_icons: list[tuple[int, int]] = field(default_factory=list)
    target_hp: tuple[int, int] | None = None
    enemy_hp: dict[int, int] = field(default_factory=dict)
    local_rarities: dict[int, int] = field(default_factory=dict)
    attackers: set[int] = field(default_factory=set)
    rage: dict[int, bool] = field(default_factory=dict)
    top_page: str = ""
    preview_error: str = ""
    capture_active: bool = False
    grounded: bool | None = None
    mount_controls: bool | None = None
    mount_entity: int | None = None
    mount_speed: float | None = None
    sprint_duration: float = 2.0
    camera: tuple[float, float, float] | None = None
    group_start: int | None = None
    walk_enabled: bool | None = None
    mount_floor: bool | None = None
    mount_feet: tuple[float, float, float] | None = None
    mount_below: float = 0.
    tracking_feet: bool = False
    # Native HUD evidence is display-only, independent of route and capture state.
    markers: dict[int, tuple[int, int, int] | None] = field(default_factory=dict)
    inactive_groups: set[int] = field(default_factory=set)
    completed_groups: set[int] = field(default_factory=set)
    period: int = 0  # EDayNightType, 0 means no reliable reading.
    spawn_periods: dict[tuple[int, int], int] = field(default_factory=dict)
    historical_groups: set[int] = field(default_factory=set)
    swimming: bool | None = None
    airpath: str = ""  # Reader capability / response to this worker's numeric query.
    foot_sweep: bool = False
    surface_nav: bool = False
    support: tuple[str, float, float, float] | None = None
    deep_water: tuple[str, float, float] | None = None
    drop_clear: str = ""
    mount_permission: str = ""
    mount_request: str = ""
    network_tip: bool = False
    network_wait: bool = False
    network_checked: bool = False
    network_retry: tuple[int, int] | None = None
    daily_known: bool = False
    boss_counts: dict = field(default_factory=dict)  # object -> (remaining today, spawned)
    boss_sample: float = -1
    mixed_path: str = ""
    pin_error: str = ""

    def refreshed_after(self, previous):
        """All slices must be newer than the action being checked."""
        if self.group_start is not None:
            return self.seq < previous or self.group_start > previous
        return self.seq < previous or (self.seq - 1) // 12 > (previous - 1) // 12

    @property
    def mounted(self):
        # Recording and dismount detection also need non-flight mount states.
        return self.mount > 0


def catalog():
    points = json.loads((BASE.parent / "坐标分析/spawn_points.json").read_text("utf8"))["points"]
    return {
        r["tsvLine"]: Spot(
            p["worldId"],
            r["petId"],
            r["name"],
            KINDS[r["kind"]],
            r["tsvLine"],
            p["x"],
            p["y"],
            p["z"],
        )
        for p in points
        if p["worldId"] in WORLDS
        for r in p.get("pets", [])
    }


def wiki_points():
    data = json.loads((BASE / "maps/spawns.json").read_text("utf8"))
    points = {}
    for world, (image, cx, cz, size) in MAPS.items():
        for key, rows in data[Path(image).stem].items():
            for x, z, rate in rows:
                points[world, int(key), x, z] = (
                    cx + x * size / 8192,
                    cz + z * size / 8192,
                    rate,
                )
    return points


def slot_positions(world, path):
    lines = path.read_text("utf-8-sig").splitlines()
    w, count = map(int, lines[0].split("\t"))
    if w != world or count != len(lines) - 1 or not count:
        raise ValueError("坐标表不完整")
    result = {}
    for row in lines[1:]:
        obj, *values = row.split("\t")
        points = [tuple(map(float, v.split(","))) for v in values]
        if not points or any(len(p) != 3 or not all(map(isfinite, p)) for p in points):
            raise ValueError("成员坐标无效")
        result[int(obj)] = points
    return result


def sync_positions(world):
    source = STATE.with_name(f"slots{world}.txt")
    target = DATA / "maps" / source.name
    target.parent.mkdir(exist_ok=True)
    data = source.read_bytes()
    if target.exists() and data == target.read_bytes():
        return False
    tmp = target.with_suffix(".tmp")
    tmp.write_bytes(data)
    slot_positions(world, tmp)
    tmp.replace(target)
    return True


def allowed(world, pet):
    return pet in FORMS and FORMS[pet]["capture"] == "可捕捉" and (world, pet) != (101, 500001)


def spawn_groups():
    """Fixed groups and conditional variants from the game's world-map tables."""
    rows = json.loads((BASE / "groups.json").read_text("utf8"))
    wiki = wiki_points()
    matched = set()
    positions = {}
    variants = {}
    for w in WORLDS:
        path = DATA / "maps" / f"slots{w}.txt"
        if not path.exists():
            path = BASE / "maps" / path.name
        if path.exists():
            positions[w] = slot_positions(w, path)
    for w, obj, gid, *_ in rows:
        variants.setdefault((w, obj), []).append(gid)
    result = {}
    for world, obj, gid, spawner, x, y, z, _, pets in rows:
        if world not in WORLDS:
            continue
        # Object IDs are reused across worlds. Conditional variants share an object.
        key = (world * 100_000_000 + obj) * 1_000_000 + gid
        families = {}
        for slot, pet in enumerate(pets):
            if not allowed(world, pet) or (world, pet) in ROAMING:
                continue
            info = FORMS[pet]
            family = info["chain"][0]
            _, cx, cz, size = MAPS[world]
            u, v = round((x - cx) * 8192 / size), round((z - cz) * 8192 / size)
            candidates = ((world, pet, u + du, v + dv) for du in (-1, 0, 1) for dv in (-1, 0, 1))
            d, k = min(
                ((hypot(wiki[k][0] - x, wiki[k][1] - z), k) for k in candidates if k in wiki),
                default=(1, None),
            )
            rate = ""
            if d <= 0.24:
                matched.add(k)
                rate = wiki[k][2]
            members = families.setdefault(family, [])
            coords = positions.get(world, {}).get(obj, [])
            exact = len(coords) == len(pets) and all(
                hypot(a - x, b - y, c - z) < 100 for a, b, c in coords
            )
            members.append(
                Spot(
                    world,
                    pet,
                    info["name"],
                    "条件" if spawner == 99012 else "固定",
                    key * 1_000_000 + family,
                    *(coords[slot] if exact else (x, y, z)),
                    object_id=obj,
                    group_id=gid,
                    slot=slot,
                    capacity=len(pets),
                    conditional=spawner == 99012,
                    rate=rate,
                    exact=exact,
                    variants=tuple(variants[world, obj]),
                    center=(x, y, z),
                )
            )
        for members in families.values():
            area = members[0]
            if len(members) > 1:
                area = replace(area, x=x, y=y, z=z, members=tuple(members))
            result[area.line] = area
    for k, (x, z, rate) in wiki.items():
        w, pet, u, v = k
        if k in matched or not allowed(w, pet):
            continue
        obj, gid = ROAMING.get((w, pet), (0, 0))
        line = ((w * 1_000_000 + pet) * 100_000 + u + 50000) * 100_000 + v + 50000
        result[line] = Spot(
            w,
            pet,
            FORMS[pet]["name"],
            "随机" if obj else "Wiki",
            line,
            x,
            None,
            z,
            object_id=obj,
            group_id=gid,
            rate=rate,
            roaming=bool(obj),
            center=(x, None, z),
        )
    result.update(daily_spots())
    return dict(sorted(result.items(), key=lambda it: (-len(it[1].sites), it[0])))


def singles(area):
    if not area.members:
        return (area,)
    return tuple(replace(p, line=-(area.line * 100 + p.slot + 1)) for p in area.members)


def target(line, areas=None):
    if areas is None:
        areas = spawn_groups()
    if line >= 0:
        return areas[line]
    parent, slot = divmod(-line, 100)
    for p in singles(areas[parent]):
        if p.slot + 1 == slot and p.line == line:
            return p
    raise ValueError("单点成员索引无效")


def snapshot(s, f):
    if not f or f.world != s.world or not f.groups_ready or f.mode not in ("play", "map"):
        return None
    return f.groups.get(s.object_id)


def located(s, f):
    if s.roaming and snapshot(s, f) and s.object_id in f.born:
        x, y, z = f.born[s.object_id]
        if snapshot(s, f)[0] == s.group_id and hypot(s.x - x, s.z - z) <= 0.3:
            return replace(s, x=x, y=y, z=z, exact=True)
    return s


def spawn_window(s, f):
    if f and f.world == s.world and f.groups_ready and f.spawn_periods:
        return f.spawn_periods.get((s.object_id, s.group_id), 0)
    return SPAWN_PERIODS.get((s.world, s.object_id, s.group_id), 0)


SPAWN_LABELS = {0: "时段未知", 1: "仅日间", 2: "仅夜间", 3: "全天"}


def spawn_summary(spots, f):
    """Union alternate groups at a single pad, then count distinct pads."""
    pads = {}
    for s in spots:
        key = s.object_id or s.line
        mask = (spawn_window(s, f) or 3) if s.object_id else 0
        pads[key] = pads.get(key, 0) | mask
    counts = Counter(pads.values())
    details = " · ".join(f"{SPAWN_LABELS[k]} {counts[k]} 处" for k in sorted(counts))
    return pads, details


def outside_window(s, f):
    window = spawn_window(s, f)
    if (not f or not f.groups_ready or f.world != s.world or not window or not f.period
            or f.period == window or f.mode != "play" or f.scene not in (0, f.world)):
        return False
    # A locally loaded pack or actor outranks a sampled clock at a transition.
    row = f.groups.get(s.object_id)
    return not (row and row[0] == s.group_id and row[2] == "L"
                and s.object_id not in f.historical_groups) and not any(
        owner[:2] == (s.object_id, s.group_id) for owner in f.foes.values()
    )


def spawn_hint(s, f):
    window = spawn_window(s, f)
    if not window:
        return ""
    names = {0: "时段未知", 1: "白天", 2: "夜间"}
    period = f.period if f and f.world == s.world else 0
    return f"仅{names[window]}刷新 · 游戏内{names[period]}"


def status_for(s, f):
    state = snapshot(s, f)
    if (f and f.groups_ready and f.world == s.world and f.mode == "play"
            and f.scene in (0, f.world) and s.object_id in f.completed_groups
            and not any(owner[0] == s.object_id for owner in f.foes.values())):
        return s.group_id, "0" * s.capacity, "C"
    if outside_window(s, f):
        return s.group_id, "0" * s.capacity, "C"
    if (s.kind == "日常BOSS" and f and f.world == s.world and f.groups_ready and f.daily_known
            and (not state or state[0] != s.group_id)):
        return s.group_id, "0", "C"
    if not state:
        return None
    if state[0] != s.group_id:
        if s.conditional and state[0] in s.variants:
            return s.group_id, "0" * s.capacity, state[2]
        return None
    if len(state[1]) != s.capacity:
        return None
    if s.roaming:
        if s.object_id not in f.born:
            return None
        x, _, z = f.born[s.object_id]
        if hypot(s.x - x, s.z - z) > 0.3:
            return s.group_id, "0", state[2]
    return state


def alive(s, f, pet=None):
    state = status_for(s, f)
    if not state:
        return None
    bits = [state[1][p.slot] for p in s.sites if pet is None or p.pet == pet]
    if not bits or "?" in bits:
        return None
    return bits.count("1")


def same_site(a, b):
    if a.world != b.world or not a.object_id or not b.object_id:
        return False
    if a.object_id == b.object_id:
        return a.group_id == b.group_id and (not (a.roaming or b.roaming) or a.dist(b) <= 0.3)
    return a.y is not None and b.y is not None and hypot(a.dist(b), a.y - b.y) <= 3


def encounter(spot, pet, shared):
    """Only slots included by a scheduled route at this stop are valid locks."""
    members = {}
    for area, form in [(spot, pet), *shared]:
        if same_site(spot, area):
            for p in area.sites:
                if form is None or p.pet == form:
                    members[p.object_id, p.group_id, p.slot] = p
    slots = tuple(members.values())
    if not slots:
        raise ValueError("该站没有匹配的任务目标")
    return spot if slots == spot.sites else replace(spot, members=slots)


def site_count(spot, f):
    # Co-located tasks may refer to different group masks.
    bits = [alive(p, f) for p in spot.sites]
    count = sum(v or 0 for v in bits)
    return count if count or None not in bits else None


def refresh_text(s, f, pet=None):
    n = alive(s, f, pet)
    if n is None:
        state = status_for(s, f)
        if state and s.members:
            bits = {state[1][p.slot] for p in s.sites if pet is None or p.pet == pet}
            if {"0", "1"} <= bits:
                return "未刷满"
        return "未知"
    if not n:
        return "未刷新"
    if s.members:
        return "已刷满" if n == sum(pet is None or p.pet == pet for p in s.sites) else "未刷满"
    return "已刷新"


def unavailable(s, f, pet=None):
    if outside_window(s, f):
        return spawn_hint(s, f)
    if s.conditional and not status_for(s, f):
        return "条件刷新组合尚未确认"
    if alive(s, f, pet) == 0:
        return "该位置的目标奇波未刷新"
    return ""


def waypoints():
    data = {w: {} for w in WORLDS}
    for line in (BASE / "waypoints.tsv").read_text("utf-8-sig").splitlines():
        w, i, b, x, y, z, n = line.split("\t")
        if int(w) not in WORLDS:
            continue
        data[int(w)][int(i)] = Node(int(i), int(b), float(x), float(y), float(z), n)
    return data


@dataclass(frozen=True)
class Boss:
    world: int
    id: int
    name: str
    x: float
    y: float
    z: float
    pet: int
    wiki: str
    conditional: bool

    def dist(self, other):
        return hypot(self.x - other.x, self.z - other.z)


BOSS_MAP_PINS = {
    b.id: b
    for b in (Boss(**row) for row in json.loads((BASE / "maps/bosses.json").read_text("utf8")))
}

# Live heads cannot be used as teleport nodes or added to the static catalogue.
DAILY_BOSSES = {}


@dataclass(frozen=True)
class DailyBoss(Boss):
    object_id: int
    group_id: int


def daily_spots():
    spots = {}
    for world, heads in DAILY_BOSSES.items():
        for boss in heads:
            if not boss.pet:
                continue
            family = FORMS[boss.pet]["chain"][0]
            line = ((world * 100_000_000 + boss.object_id) * 1_000_000 + boss.group_id) * 1_000_000 + family
            spots[line] = Spot(world, boss.pet, boss.name, "日常BOSS", line, boss.x, boss.y, boss.z,
                               object_id=boss.object_id, group_id=boss.group_id, capacity=1, exact=True,
                               center=(boss.x, boss.y, boss.z))
    return spots


def daily_heads(world, data):
    if data == "-":
        return ()
    result = {}
    for row in data.split(";"):
        ident, gid, pet, x, y, z = row.split(",")
        ident, gid, pet = int(ident), int(gid), int(pet)
        pos = tuple(map(float, (x, y, z)))
        if not (0 < ident < 100_000_000 and 0 < gid < 1_000_000) or not all(abs(c) <= 10000 for c in pos):
            raise ValueError("每日头目坐标无效")
        if pet not in FORMS:
            pet = 0
        name = FORMS[pet]["name"] if pet else "未知气息·头目"
        result[ident] = DailyBoss(world, -ident, name, *pos, pet, "", False, ident, gid)
    return tuple(result[i] for i in sorted(result))


# Border markers on the valley map lead to other worlds.
BORDERS = {1000100, 1000101}


# Surveyed after the loading screen, while mounted. UI clicking must still
# use the rendered marker at the arena centre (see tracker.candidates).
BOSS_LANDINGS = {
    1001001: (269.004, 257.935, 152.505),
    1001002: (-161.552, 109.159, -367.479),
    1001004: (-301.331, 167.941, 97.435),
    1001005: (-706.240, 103.898, 145.115),
    1011001: (962.866, 184.815, 1555.743),
    1011002: (349.974, 212.290, 460.347),
    1011003: (1294.604, 174.789, 1384.756),
}

# The map can identify a teleport before its arrival point has been measured.
# Automatic travel must never substitute the centre of the boss arena.
BOSSES = {key: BOSS_MAP_PINS[key] for key in BOSS_LANDINGS}


# Stable mounted positions observed after teleporting. Keep waypoints() and
# Frame.nodes in map-marker space for projection and icon selection.
NODE_LANDINGS = {
    1000001: (-219.928, 139.609, -611.387),  # 狼嚎平原·星脉节点
    1000002: (293.936, 147.316, -338.380),  # 倚风林地·星脉节点
    1000003: (-384.584, 166.984, -60.704),  # 雾叶密林·星脉节点
    1000004: (437.312, 107.282, -116.333),  # 缘岩山地·星脉节点
    1000005: (-77.484, 131.880, 448.836),  # 迹影崖谷·星脉节点
    1000011: (-346.629, 109.224, -343.574),  # 灰石遗迹·简易节点
    1000012: (-32.157, 122.128, -583.670),  # 残迹深涧·简易节点
    1000013: (90.590, 150.382, -330.061),  # 沐风小径·简易节点
    1000014: (354.173, 180.972, 30.545),  # 风障山坞·简易节点
    1000015: (123.735, 105.362, 524.267),  # 唤雷遗迹·简易节点
    1000016: (-407.992, 107.504, 369.397),  # 帝那图姆·简易节点
    1000017: (-49.986, 112.100, 740.503),  # 幽湾白陵·简易节点
    1010001: (657.706, 207.027, 576.941),  # 贡多洛镇·简易节点
    1010002: (426.967, 244.691, 1208.865),  # 融冬湖·星脉节点
    1010003: (228.364, 249.054, 816.341),  # 弗利斯城·星脉节点
    1010004: (86.499, 256.010, 316.843),  # 迷迹森林·星脉节点
    1010005: (641.436, 246.547, 80.599),  # 终战之痕·星脉节点
    1010006: (15.917, 244.670, 1226.101),  # 护林员之家·简易节点
    1010007: (-39.025, 238.117, 630.145),  # 缤纷巡游团·简易节点
    1010008: (-140.256, 251.104, 89.307),  # 花林幽境·简易节点
    1010009: (915.665, 247.729, -112.819),  # 壬阳关·简易节点
    1010010: (676.233, 291.457, 1097.106),  # 执言者祭坛·简易节点
    1010011: (398.908, 244.667, 1454.007),  # 融冬飞瀑·简易节点
    1010012: (365.349, 237.114, -151.777),  # 瀑布湖·简易节点
    1010014: (-133.627, 329.080, 1075.329),  # 丰饶谷地·简易节点
}


def landing_node(node):
    coords = NODE_LANDINGS.get(node.id)
    if coords is None:
        return node
    x, y, z = coords
    return replace(node, x=x, y=y, z=z)


def transfer_nodes(world, live=None):
    """Combine all in-world pins, including bosses outside the current viewport."""
    nodes = waypoints()[world]
    if live:
        nodes.update({i: n for i, n in live.items() if i in nodes})
    for b in BOSSES.values():
        if b.world == world:
            nodes[b.id] = Node(b.id, 0, *BOSS_LANDINGS[b.id], b.name)
    return {
        i: landing_node(n)
        for i, n in nodes.items()
        if i not in BORDERS and (i not in BOSSES or BOSSES[i].world == world)
    }


def nearest(spot, nodes, preview=False):
    return min(
        (n for n in nodes.values() if n.id not in BORDERS),
        key=lambda n: (spot.dist(landing_node(n)), n.id),
        default=None,
    )


def parse(text):
    rows = text.strip().splitlines()
    if len(rows) < 3 or not rows[0].isdigit():
        raise ValueError("等待大世界加载" if not text.startswith("ERROR") else text[:130])
    tag, w, x, y, z, a, b, mode = rows[1].split("\t")
    if tag != "P" or rows[-1] != "END\t" + w or mode not in ("map", "play", "busy"):
        raise ValueError("数据帧不完整")
    f = Frame(int(rows[0]), int(w), float(x), float(y), float(z), int(a), int(b), mode)
    members = []
    periods = set()
    heads = None
    for row in rows[2:-1]:
        tag, *v = row.split("\t")
        if tag == "PREVIEWERR" and v:
            f.preview_error = v[0]
        elif tag == "PINERR" and v:
            f.pin_error = v[0]
        elif tag == "BOSS_COUNTS" and len(v) == 2 and f.world in WORLDS:
            try:
                stamp = float(v[0])
                counts = {}
                for row in v[1].split(";"):
                    obj, left, active = map(int, row.split(","))
                    if obj <= 0 or obj in counts or not 0 <= left <= 5 or active not in (0, 1):
                        raise ValueError
                    counts[obj] = left, bool(active)
                if isfinite(stamp) and stamp >= 0:
                    f.boss_sample, f.boss_counts = stamp, counts
            except ValueError:
                pass
        elif tag == "DAILY_HEADS" and len(v) == 1 and f.world in WORLDS:
            try:
                heads = daily_heads(f.world, v[0])
            except ValueError:
                pass
        elif tag == "AIRPATH" and len(v) == 1:
            f.airpath = v[0]
        elif tag == "MIXEDPATH" and len(v) == 1:
            f.mixed_path = v[0]
        elif tag == "FOOT_SWEEP":
            f.foot_sweep = v == ["1"]
        elif tag == "SURFACE":
            f.surface_nav = v == ["1"]
        elif tag == "DROP_CLEAR" and len(v) == 1 and len(v[0]) == 32:
            f.drop_clear = v[0]
        elif tag == "DEEP_WATER" and len(v) == 3 and len(v[0]) == 32:
            level, limit = map(float, v[1:])
            if abs(level) <= 10000 and 0 < limit <= 6:
                f.deep_water = v[0], level, limit
        elif tag == "SUPPORT" and len(v) == 4:
            point = tuple(map(float, v[1:]))
            if len(v[0]) == 32 and all(abs(t) <= 10000 for t in point):
                f.support = (v[0], *point)
        elif tag == "M":
            f.scene, f.selected, d = map(int, v)
            f.detail = bool(d)
        elif tag == "B":
            f.button = tuple(map(int, v))
        elif tag == "ICON" and mode == "map":
            x, y = map(int, v)
            if 0 <= x < f.width and 0 <= y < f.height:
                f.map_icons.append((x, y))
        elif tag == "N":
            i, b, u, x, y, z, sx, sy, name, *extra = v
            xy = None if sx == "-" else (int(sx), int(sy))
            proj = tuple(map(int, extra)) if len(extra) == 2 else None
            f.nodes[int(i)] = Node(
                int(i), int(b), float(x), float(y), float(z), name, u == "1", xy, proj
            )
        elif tag == "CAMERA":
            x, y, z = map(float, v)
            if all(map(isfinite, (x, y, z))):
                f.camera = (x, y, z)
        elif tag == "V":
            cx, cy, cz, mount, ready = v
            f.forward = (float(cx), float(cy), float(cz))
            f.mount = int(mount)
            f.boost_ready = ready == "1"
        elif tag == "CONTROL" and v in (["0"], ["1"]):
            f.mount_controls = v[0] == "1"
        elif tag == "MOUNT_PERMISSION" and (len(v) == 1 or
                len(v) == 2 and len(v[1]) == 32 and all(c in "0123456789abcdef" for c in v[1])):
            f.mount_permission = v[0]
            f.mount_request = v[1] if len(v) == 2 else ""
        elif tag == "WALK" and v in (["0"], ["1"]):
            f.walk_enabled = v[0] == "1"
        elif tag == "SWIM" and v in (["0"], ["1"]):
            f.swimming = v[0] == "1"
        elif tag == "GROUND" and v in (["0"], ["1"]):
            f.grounded = v[0] == "1"
        elif tag == "MOUNT_FLOOR" and v in (["0"], ["1"]):
            f.mount_floor = v[0] == "1"
        elif tag == "MOUNT_FEET" and len(v) == 3:
            try:
                x, y, z = map(float, v)
            except ValueError:
                continue
            if (all(map(isfinite, (x,y,z))) and (x-f.x)**2 + (z-f.z)**2 <= 16
                    and -8 <= y-f.y <= 1):
                f.mount_feet = x,y,z
        elif tag == "MOUNT_BELOW" and len(v) == 1:
            try:
                below = float(v[0])
            except ValueError:
                continue
            if 0 <= below <= 10:
                f.mount_below = below
        elif tag == "RIDE" and len(v) in (2, 3):
            try:
                speed, duration = map(float, v[:2])
                if len(v) == 3:
                    f.mount_entity = int(v[2])
            except ValueError:
                continue
            if isfinite(speed) and speed >= 0:
                f.mount_speed = speed
            if 0 < duration <= 15:
                f.sprint_duration = duration
        elif tag == "MOTION":
            f.motion_ms = int(v[0])
        elif tag == "CARDS" and len(v) == 1:
            try:
                cards = dict(tuple(map(int, pair.split(":"))) for pair in v[0].split(","))
                if len(cards) == 10 and min(cards.values()) >= 0:
                    f.cards = cards
            except ValueError:
                pass
        elif tag == "BREAK" and v in (["0"], ["1"]):
            f.break_ready = v[0] == "1"
        elif tag == "MARK":
            seq, stamp, x, y, z, mount = v
            f.mark = (int(seq), int(stamp), float(x), float(y), float(z), int(mount))
        elif tag == "E":
            entity, pet, x, y, z = v
            f.monsters[int(entity)] = Monster(int(entity), int(pet), float(x), float(y), float(z))
        elif tag == "ENTRY":
            entity, ready = map(int, v)
            if ready in (0, 1):
                f.entry_ready[entity] = bool(ready)
        elif tag == "SKILLCD":
            entity, q, e, r = map(int, v)
            f.skill_cooldowns[entity] = {"q": q, "e": e, "r": r}
        elif tag == "HERO":
            if len(v) not in (13, 14):
                raise ValueError("编队数据不完整")
            members.append(Hero(*map(int, v)))
        elif tag == "TEAM":
            count, f.current, f.locked, *status = map(int, v)
            if status in ([0], [1]):
                f.in_battle = bool(status[0])
            if count == len(members):
                f.team = tuple(members)
        elif tag == "FOE":
            entity, obj, gid, slot = map(int, v)
            f.foes[entity] = (obj, gid, slot)
        elif tag == "FOEHP":
            entity, hp = map(int, v)
            if entity > 0 and hp >= 0:
                f.enemy_hp[entity] = hp
        elif tag == "ATTACKER" and len(v) == 1:
            f.attackers.add(int(v[0]))
        elif tag == "RAGE" and len(v) == 2 and v[1] in ("0", "1"):
            f.rage[int(v[0])] = v[1] == "1"
        elif tag == "PAGE" and len(v) == 1:
            f.top_page = v[0]
        elif tag == "NETCHECK":
            f.network_checked = True
        elif tag == "NETWAIT" and f.network_tip:
            f.network_wait = True
        elif tag == "NETTIP":
            f.network_tip = True
        elif (len(v) == 2 and f.network_tip and
              ((tag == "NETRETRY" and f.mode == "map") or (tag == "NETCONNECT" and f.network_wait))):
            if all(a.isdecimal() and len(a) <= 6 for a in v):
                x, y = map(int, v)
                if 0 < x < f.width and 0 < y < f.height:
                    f.network_retry = (x, y)
        elif tag == "CATCHACTIVE" and v == ["1"]:
            f.capture_active = True
        elif tag == "LOCALRARITY":
            entity, code = v
            if code in ("0", "1", "2", "3", "4", "5"):
                f.local_rarities[int(entity)] = int(code)
        elif tag == "TARGETHP":
            entity, hp = map(int, v)
            if entity > 0 and hp >= 0:
                f.target_hp = entity, hp
        elif tag == "BORN":
            xyz = tuple(map(float, v[1:]))
            if len(xyz) != 3 or not all(map(isfinite, xyz)):
                raise ValueError("出生坐标无效")
            f.born[int(v[0])] = xyz
        elif tag == "MARKER" and len(v) in (2, 5):
            world, obj, *detail = map(int, v)
            if world == f.world and obj > 0:
                f.markers.setdefault(obj, None)
                if detail:
                    gid, slot, code = detail
                    if gid > 0 and slot >= 0 and 0 < code < len(RARITIES):
                        f.markers[obj] = gid, slot, code
        elif tag in ("PERIOD", "SELECTED_PERIOD") and v in (["1"], ["2"]):
            periods.add(int(v[0]))
        elif tag == "SPAWN" and len(v) == 3 and v[2] in ("1", "2") and all(i.isdecimal() for i in v):
            f.spawn_periods[int(v[0]), int(v[1])] = int(v[2])
        elif tag in ("INACTIVE", "COMPLETE"):
            world, obj = map(int, v)
            if world == f.world and obj > 0:
                (f.inactive_groups if tag == "INACTIVE" else f.completed_groups).add(obj)
        elif tag == "RARITY":
            oid, gid, codes = v
            state = f.groups.get(int(oid))
            if (
                state
                and state[0] == int(gid)
                and len(state[1]) == len(codes)
                and set(codes) <= set("012345?")
            ):
                f.rarities[int(oid)] = codes
        elif tag == "G":
            oid, gid, mask, src = v
            if not mask or set(mask) - set("01?") or src not in ("L", "C") or int(oid) in f.groups:
                raise ValueError("奇波组状态无效")
            f.groups[int(oid)] = (int(gid), mask, src)
        elif tag == "GROUPS":
            if int(v[0]) != f.world or int(v[1]) != len(f.groups):
                raise ValueError("奇波组快照不完整")
            if len(v) > 2:
                f.group_start = int(v[2])
                if not 0 < f.group_start <= f.seq:
                    raise ValueError("奇波组采样帧无效")
            f.groups_ready = True
        elif tag == "SCAN":
            f.scanned = True
    if f.groups_ready and len(periods) == 1:
        f.period = periods.pop()
    if not all(
        isfinite(v)
        for item in [f, *f.nodes.values(), *f.monsters.values()]
        for v in (item.x, item.y, item.z)
    ) or not all(map(isfinite, f.forward or ())):
        raise ValueError("坐标无效")
    # The live reader reports both capabilities in the same snapshot.
    # An old or partial snapshot must never authorize an automatic flight.
    if not f.foot_sweep or not f.airpath:
        f.airpath = "UNAVAILABLE"
    if heads is not None:
        DAILY_BOSSES[f.world] = heads
        f.daily_known = True
        if f.groups_ready:
            for boss in heads:
                slot = (boss.object_id, boss.group_id, 0)
                f.groups[boss.object_id] = (boss.group_id, "1", "L" if slot in f.foes.values() else "C")
    return f


RECOVERY_SECONDS = 30


class StaleSnapshot(ValueError):
    """No recent state has been published by the Lua reader."""


class ReaderStopped(StaleSnapshot):
    """Explicit on_stop notification, even if the last write is recent."""


class ReaderTimeout(ValueError):
    """The selected host stopped this reader after a callback timeout."""

    def __init__(self, pid):
        super().__init__("AzurLua 已因回调超时停止助手读取模块")
        self.pid = pid


def read_snapshot(previous=None, *, guard=None, max_age=1.5):
    """The runtime can briefly hold an exclusive Windows lock while publishing nav.txt."""
    deadline = time.monotonic() + (0.10 if guard else 0.035)
    retries = 0
    while True:
        if retries and guard:
            guard()
        try:
            stat = STATE.stat()
            if time.time() - stat.st_mtime > max_age:
                raise TimeoutError("Lua 数据已过期")
            version = stat.st_mtime_ns
            if version == previous:
                return version, None, retries
            text = STATE.read_text("utf-8-sig")
            if text == "STOP":
                raise ReaderStopped("Lua 读取模块已停止")
            if text == "WAIT":
                raise StaleSnapshot("等待大世界加载")
            frame = parse(text)
            return version, frame, retries
        except StaleSnapshot:
            raise
        except TimeoutError as exc:
            raise StaleSnapshot("Lua 数据已过期") from exc
        except (PermissionError, FileNotFoundError, ValueError, IndexError) as exc:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                if guard and isinstance(exc, (PermissionError, FileNotFoundError)):
                    # The publisher may hold a Windows lock or replace nav.txt between
                    # stat and open. Combat must release input before waiting longer.
                    raise StaleSnapshot("状态文件暂时不可读") from exc
                raise
            retries += 1
            time.sleep(min(0.005, remaining))


def read():
    return read_snapshot()[1]


# AzurLua may lock, truncate or replace this file during a status update.
# Never retry an actual process mismatch or a reported Lua session failure.
STATUS_READ_ERRORS = (PermissionError, FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError)


def game_pid():
    selected = os.environ.get("KIBO_GAME_PID")
    if not selected:
        raise ValueError("进入大世界后，请点击「连接游戏」")
    path = ROOT / "status.json"
    for attempt in range(4):
        try:
            status = json.loads(path.read_text("utf-8-sig"))
            break
        except STATUS_READ_ERRORS:
            if attempt == 3:
                raise
            time.sleep(0.01 * (2 ** attempt))
    pid = str(status.get("pid", "")) if isinstance(status, dict) else ""
    if not pid.isdecimal() or int(pid) <= 0:
        raise ValueError("等待 AzurLua 发布进程状态")
    if pid != selected:
        raise ValueError("当前 AzurLua 数据与所选游戏进程不匹配，请重新连接")
    if status.get("runtime") == "failed":
        raise ValueError("AzurLua 启动失败，请点击「连接游戏」查看原因")
    mods = status.get("mods")
    for item in mods if isinstance(mods, list) else ():
        if isinstance(item, dict) and item.get("id") == READER_ID:
            state = item.get("state")
            if state in ("running", "active"):
                return int(pid)
            if state == "disabled":
                raise ValueError(f"AzurLua 已停用助手临时会话 {READER_ID}")
            if state == "failed" and "Lua callback exceeded its" in str(item.get("message")):
                raise ReaderTimeout(int(pid))
            if state in ("failed", "blocked", "stop_failed"):
                raise ValueError(f"助手临时会话加载失败 · {str(item.get('message') or state)[:160]}")
    raise ValueError("等待 AzurLua 加载助手临时会话")


RARITIES = ("普通", "异色", "闪光", "闪光异色", "星彩", "闪光星彩")
# The game enum is not in rarity order. Share the guide's ranking with the picker.
RARITY_ORDER = (0, 2, 1, 4, 3, 5)


def rarity_text(s, f, pet):
    state = status_for(s, f)
    if not state:
        return "未知"
    codes = f.rarities.get(s.object_id, "?" * s.capacity)
    found = set()
    for p in s.sites:
        if (pet is not None and p.pet != pet) or state[1][p.slot] == "0":
            continue
        code = codes[p.slot]
        found.add(code if state[1][p.slot] == "1" else "?")
    for code in reversed(RARITY_ORDER):
        if str(code) in found:
            return RARITIES[code]
    return "未知" if found else "—"
