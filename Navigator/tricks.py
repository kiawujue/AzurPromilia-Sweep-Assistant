"""Game catalogue, visible Abyss controls and a shared read-only Lua feed."""

import time
from dataclasses import dataclass, field, replace
from pathlib import Path

from bridge import Endpoint
from model import BASE, FORMS, ROOT

MODULE = "kibo.tricks"
PREPARATION = "pageAbbysLevelPreparation"
SLOTS = (1, 2, 3)

# The capture catalogue only stores the numeric part. Keep the Wiki's
# variant suffixes for display, without changing the IDs used by Lua.
# https://nod.wiki/zh-cn/azur-promilia/wiki?az=kibo
DEX_NUMBERS = {pet: str(form["dex"]) for pet, form in FORMS.items()} | {
    500748: "11A",
    500297: "12A",
    500298: "13A",
    500747: "49A",
    500296: "54A",
    500754: "57A",
    500751: "61A",
    500072: "83A",
    500356: "83B",
    500753: "116A",
    500750: "122A",
    500752: "127A",
    500091: "145A",
    500639: "159A",
    500309: "165A",
    500490: "166A",
    500544: "184A",
    500755: "200A",
}


@dataclass(frozen=True)
class Task:
    species: int
    name: str
    count: int
    stage: int
    goal: int
    box: int
    guid: str
    slot: int = 0

    @property
    def number(self):
        return DEX_NUMBERS.get(self.species, str(self.species))

    @property
    def done(self):
        return self.count >= self.goal

    @property
    def ready(self):
        return 0 <= self.count < self.goal and (
            self.slot in SLOTS or (self.box > 0 and self.guid != "0")
        )

    @property
    def priority(self):
        return self.goal - self.count, self.box or float("inf"), self.species

    @property
    def house(self):
        return self.box // 100

    @property
    def position(self):
        if not self.box:
            return "—"
        row, col = divmod(self.box % 100 - 1, 5)
        return f"{self.house} 号屋 · {row + 1} 行 {col + 1} 列"

    @property
    def status(self):
        if self.count < 0:
            return "未同步" if self.box or self.slot else "未解锁"
        if self.done:
            return "已完成"
        if self.slot:
            return "已在队"
        return "可出战" if self.ready else "小屋未找到"

    @property
    def progress(self):
        return f"{self.count} / {self.goal}" if self.count >= 0 else "—"


@dataclass
class Skill:
    hero: int
    species: int
    alive: int
    switching: int
    ready: int
    ordering: int
    casting: int
    cooling: int


@dataclass
class Sample:
    stamp: int
    width: int
    height: int
    page: str
    world: int
    book_stamp: int
    tasks: dict[int, Task]
    level: int = 0
    teams: int = 0
    lists: int = 0
    editing: int = 0
    box: int = 0
    heroes: dict[int, str] = field(default_factory=dict)
    pets: dict[int, str] = field(default_factory=dict)
    points: dict[str, tuple[int, int]] = field(default_factory=dict)
    prompt: str = ""
    active: int = 0
    standby: int = 0
    distance: int = -1
    skills: dict[int, Skill] = field(default_factory=dict)
    mode = "busy"  # Driver.click uses the same dimensions as the navigation reader.

    def blocker(self):
        if self.page != PREPARATION:
            return "请打开只需 1 个编队的深渊选角页"
        if self.teams != 1 or self.lists != 1 or not self.level:
            return "当前关卡未确认是单编队，请选择只需 1 队的关卡"
        if self.editing < 0 or self.box < 0:
            return "请退出其他编辑面板并清空小屋筛选"
        if any(
            self.heroes.get(i, "0") == "0" or f"slot{i}" not in self.points
            for i in SLOTS
        ):
            return "请先选好 3 名角色，确认奇波槽位可用"
        if "start" not in self.points:
            return "正在等待「开始挑战」按钮"
        return ""


def with_party(tasks, party):
    """A slot makes a task available even when the house has no copy."""
    result = tasks.copy()
    for slot, species in sorted(party.items()):
        task = result.get(species)
        if task and not task.slot:
            result[species] = replace(task, slot=slot)
    return result


def parse(raw):
    lines = raw.splitlines()
    if len(lines) < 4 or lines[-1] != "END":
        raise ValueError("特技数据不完整")
    head, stamp, w, h, page, world = lines[0].split("\t")
    tag, book, count = lines[1].split("\t")
    s = Sample(int(stamp), int(w), int(h), page, int(world), int(book), {})
    if head != "S" or tag != "C" or min(s.width, s.height, int(count)) <= 0:
        raise ValueError("无效的特技数据")
    party = {}
    for line in lines[2:-1]:
        kind, *data = line.split("\t")
        if kind == "T":
            pet, name, current, stage, goal, box, guid = data
            task = Task(
                int(pet), name, int(current), int(stage), int(goal), int(box), guid
            )
            if (
                not guid.isdecimal()
                or not name
                or task.species in s.tasks
                or task.goal <= 0
                or task.count < -1
                or not 0 <= task.stage <= task.goal
                or (task.count >= 0) != bool(task.stage)
                or (task.box and (task.house <= 0 or not 1 <= task.box % 100 <= 30))
            ):
                raise ValueError("图鉴任务或小屋位置异常")
            s.tasks[task.species] = task
        elif kind == "P":
            key, x, y = data
            if key in s.points or not (0 < int(x) < s.width and 0 < int(y) < s.height):
                raise ValueError("深渊控件重复或不在视口内")
            s.points[key] = int(x), int(y)
        elif kind == "H":
            slot, hero, pet, *extra = data
            if (
                int(slot) not in SLOTS
                or int(slot) in s.heroes
                or not hero.isdecimal()
                or not pet.isdecimal()
                or len(extra) > 1
                or (extra and not extra[0].isdecimal())
                or (pet == "0" and extra and extra[0] != "0")
            ):
                raise ValueError("深渊编队槽位异常")
            s.heroes[int(slot)] = hero
            s.pets[int(slot)] = pet
            if extra and extra[0] != "0":
                party[int(slot)] = int(extra[0])
        elif kind == "L":
            s.level, s.teams, s.lists, s.editing, s.box = map(int, data)
        elif kind == "D":
            s.prompt += data[0] + "\n"
        elif kind == "A":
            s.active, s.standby, s.distance = map(int, data)
        elif kind == "Q":
            slot, *args = map(int, data)
            if slot not in SLOTS or slot in s.skills or len(args) != 8:
                raise ValueError("深渊战斗槽位异常")
            s.skills[slot] = Skill(*args)
        else:
            raise ValueError("特技数据格式异常")
    if len(s.tasks) != int(count):
        raise ValueError("图鉴任务数量不符")
    if s.pets:
        # Older snapshots only supplied instance IDs.
        by_guid = {t.guid: t.species for t in s.tasks.values() if t.guid != "0"}
        for slot, guid in s.pets.items():
            if guid in by_guid:
                if party.get(slot, by_guid[guid]) != by_guid[guid]:
                    raise ValueError("深渊编队与小屋奇波不一致")
                party[slot] = by_guid[guid]
    elif s.skills:
        party = {slot: skill.species for slot, skill in s.skills.items()}
    if party:
        s.tasks = with_party(s.tasks, party)
    return s


def pending(tasks):
    """Rank every eligible species by releases left to the final target."""
    return sorted((t for t in tasks.values() if t.ready), key=lambda t: t.priority)


def lineup(sample, tasks):
    """Pick the best three first. Only then reuse slots to avoid needless clicks."""
    chosen = list(tasks[:3])
    result = {}
    for slot in SLOTS:
        pet = sample.pets.get(slot, "0")
        if pet == "0":
            continue
        for task in chosen:
            if task.slot == slot or (not task.slot and task.guid == pet):
                result[slot] = replace(task, guid=pet)
                chosen.remove(task)
                break
    free = sorted(
        (i for i in SLOTS if i not in result), key=lambda i: sample.pets.get(i) != "0"
    )
    result.update(zip(free, chosen))
    return dict(sorted(result.items()))


def fill_empty(sample, team):
    """If fewer than three tasks remain, leave occupied spare slots untouched."""
    slots = [i for i in SLOTS if i not in team and sample.pets.get(i) == "0"]
    used = set(sample.pets.values()) | {t.guid for t in team.values()}
    spares = sorted(
        (
            t
            for t in sample.tasks.values()
            if t.done and t.box and t.guid not in used and t.guid != "0"
        ),
        key=lambda t: t.box,
    )
    if len(spares) < len(slots):
        raise ValueError("可用的补位奇波不足，请先为剩余角色配好奇波")
    return dict(zip(slots, spares))


class Reader:
    """The UI owns the module. A worker independently consumes the same snapshots."""

    def __init__(self, root=ROOT):
        self.file = Path(root) / "state" / MODULE / "current.txt"
        self.version = self.last_stamp = None

    def read(self):
        try:
            stat = self.file.stat()
            if stat.st_mtime_ns == self.version or time.time() - stat.st_mtime > 1:
                return None
            raw = self.file.read_text("utf-8-sig")
        except (FileNotFoundError, PermissionError, UnicodeError):
            return None
        if raw.startswith("ERROR"):
            raise ValueError("特技读取失败 · " + raw[5:180].strip())
        if not raw.rstrip().endswith("\nEND"):
            return None
        sample = parse(raw)
        self.version = stat.st_mtime_ns
        if sample.stamp == self.last_stamp:
            return None
        self.last_stamp = sample.stamp
        return sample


class Feed(Reader):
    def __init__(self, root=ROOT):
        super().__init__(root)
        self.endpoint = Endpoint(root)
        self.endpoint.folder = Path(root) / "mods" / MODULE
        self.endpoint.manifest = self.endpoint.manifest.replace(
            b"kibo.endpoint", MODULE.encode()
        )
        if self.endpoint.folder.exists():
            raise ValueError("已有奇波特技读取模块，未覆盖")
        script = (BASE / "trick_reader.lua").read_text("utf8")
        bridge = (
            (BASE / "skill_bridge.lua")
            .read_text("utf8")
            .replace("kibo.skillscan", MODULE)
        )
        self.file.unlink(missing_ok=True)
        self.endpoint.publish(
            (
                f"local keep=1\nlocal output='{self.file.name}'\nlocal script=[==[\n{script}\n]==]\n"
                + bridge
            ).encode()
        )

    def close(self):
        self.endpoint.close()
        self.file.unlink(missing_ok=True)
