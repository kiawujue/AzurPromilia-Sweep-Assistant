"""Editable combat rotation. Roles are configuration IDs, never party indices."""

import json
import math
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from tempfile import NamedTemporaryFile

from model import DATA

METSA, MAPLE, XIAOYU = 107002, 199008, 101010
ROLES = {METSA: "米砂", MAPLE: "枫糖", XIAOYU: "涂山小玉"}
ACTIONS = {
    "q": "奇波特技 (Q)",
    "e": "星鸣技 (E)",
    "r": "星决技 (R)",
    "heavy": "重击",
    "attack": "普攻",
}
FILE = DATA / "rotation.json"
DEFAULT_NAME = "默认方案"


@dataclass(frozen=True)
class Step:
    role: int
    action: str
    hold: float = 0.65
    delay: float = 0.25
    count: int = 1
    interval: float = 0.17
    switch_delay: float = 0.0
    entry_only: bool = False


@dataclass(frozen=True)
class End:
    kind: str
    value: int | float


@dataclass(frozen=True)
class Plan:
    steps: tuple[Step, ...]
    loop: tuple[Step, ...]
    end: End
    defend: bool = False
    counter_time: float = 0.8
    auto_break: bool = True
    party: tuple[int, ...] = ()  # Editor slot order, independent of action order.
    mount_mode: str = "hold"
    break_time: float = 0.5


DEFAULT = Plan(
    (
        Step(METSA, "heavy", hold=1.75, delay=0),
        Step(METSA, "q", delay=0),
        Step(METSA, "e", delay=0.5),
        Step(MAPLE, "q", delay=0),
        Step(MAPLE, "e"),
        Step(XIAOYU, "q", switch_delay=0.7, entry_only=True),
        Step(XIAOYU, "r", delay=4),
        Step(XIAOYU, "e", delay=0.8),
    ),
    (
        Step(XIAOYU, "q"),
        Step(XIAOYU, "r", delay=4),
        Step(XIAOYU, "e", delay=0.5),
        Step(XIAOYU, "heavy", hold=1.3, delay=0),
    ),
    End("cooldown", METSA),
    defend=True, counter_time=1.2, auto_break=True, mount_mode="repeat", break_time=0.5,
)


def number(value, low, high):
    return type(value) in (float, int) and low <= value <= high and math.isfinite(value)


def validate(plan):
    if not isinstance(plan, Plan) or not plan.loop:
        raise ValueError("底部循环至少需要一个动作")
    if not all(isinstance(rows, (list, tuple)) for rows in (plan.steps, plan.loop)):
        raise ValueError("请检查主序列与循环动作")
    if (
        not isinstance(plan.party, tuple)
        or len(plan.party) > 3
        or any(type(role) is not int or role <= 0 for role in plan.party)
        or len(set(plan.party)) != len(plan.party)
    ):
        raise ValueError("方案编队最多包含三名不同的角色")
    if type(plan.defend) is not bool or not number(plan.counter_time, 0.15, 30):
        raise ValueError("请检查自动防御设置，反击时间范围为 0.15 至 30 秒")
    if type(plan.auto_break) is not bool:
        raise ValueError("请检查自动破防设置")
    if not number(plan.break_time, 0, 30):
        raise ValueError("破防后等待时间范围为 0 至 30 秒")
    if plan.mount_mode not in ("hold", "repeat"):
        raise ValueError("请检查召唤坐骑方式")
    if len(plan.steps) + len(plan.loop) > 100:
        raise ValueError("主序列与循环合计最多 100 步")
    for s in (*plan.steps, *plan.loop):
        if (
            not isinstance(s, Step)
            or type(s.role) != int
            or s.role <= 0
            or not isinstance(s.action, str)
            or s.action not in ACTIONS
        ):
            raise ValueError("方案中有不支持的角色或动作")
        if type(s.entry_only) is not bool:
            raise ValueError("入场技等待条件无效")
        if not number(s.interval, 0.08, 30) or not number(s.switch_delay, 0, 30):
            raise ValueError("普攻间隔或切人等待超出范围")
        if not number(s.hold, 0.05, 8) or not number(s.delay, 0, 30):
            raise ValueError("战斗时间参数超出范围")
        if (
            type(s.count) != int
            or not 1 <= s.count <= 99
            or (s.action not in ("attack", "heavy") and s.count != 1)
        ):
            raise ValueError("请检查攻击次数")
    role = plan.loop[0].role
    if any(s.role != role for s in plan.loop):
        raise ValueError("循环内只能使用同一角色")
    end = plan.end
    if not isinstance(end, End) or not end.kind:
        raise ValueError("请检查循环结束条件")
    if end.kind == "timer":
        if not number(end.value, 0.1, 180):
            raise ValueError("倒计时范围为 0.1 至 180 秒")
    elif end.kind == "cooldown":
        if type(end.value) != int or end.value <= 0 or end.value == role:
            raise ValueError("请选择循环角色以外的一名队友")
    else:
        raise ValueError("循环只支持一个结束条件")
    return plan


def migrate(rows):
    # Legacy steps are translated in memory. Do not overwrite the user's file on load.
    main = []
    loop = []
    for i, row in enumerate(rows):
        role, action = row["role"], row["action"]
        if action in ("idle", "wait", "switch"):
            if main and row.get("delay", 0):
                main[-1] = replace(main[-1], delay=min(30, main[-1].delay + row["delay"]))
            continue
        if action == "repeat":
            if i != len(rows) - 1:
                raise ValueError("原方案中的循环不在末尾")
            loop.append(Step(role, "heavy", row.get("hold", 0.65), row.get("delay", 0.35)))
        else:
            main.append(Step(role, action, row.get("hold", 0.65), row.get("delay", 0.25)))
    if not loop:
        raise ValueError("旧方案需要增加末尾循环")
    other = next((step.role for step in main if step.role != loop[0].role), None)
    return Plan(tuple(main), tuple(loop), End("cooldown", other) if other else End("timer", 5))


def _plan_name(value):
    if not isinstance(value, str) or "".join(value.splitlines()) != value:
        raise ValueError("方案名必须是单行文字")
    value = value.strip()
    if not 1 <= len(value) <= 32 or not value.isprintable():
        raise ValueError("请填写 1 到 32 个字的方案名")
    return value


@dataclass(frozen=True)
class PlanBook:
    active: str
    plans: dict[str, Plan | None]  # None is a named plan awaiting its first party.

    def __post_init__(self):
        active = _plan_name(self.active)
        if not isinstance(self.plans, dict) or not self.plans:
            raise ValueError("至少保留一个战斗方案")
        plans = {}
        seen = set()
        for key, plan in self.plans.items():
            name = _plan_name(key)
            if name.casefold() in seen:
                raise ValueError("方案名已存在，请换一个名称")
            seen.add(name.casefold())
            plans[name] = None if plan is None else validate(plan)
        if active not in plans:
            raise ValueError("所选战斗方案不存在")
        object.__setattr__(self, "active", active)
        object.__setattr__(self, "plans", plans)

    @property
    def current(self) -> Plan | None:
        return self.plans[self.active]

    def _available_name(self, name, *, rename=False):
        name = _plan_name(name)
        if name in self.plans and not (rename and name == self.active):
            raise ValueError("方案名已存在，请换一个名称")
        return name

    def add(self, name, plan=None):
        name = self._available_name(name)
        return PlanBook(name, {**self.plans, name: plan})

    def rename(self, name):
        name = self._available_name(name, rename=True)
        return PlanBook(name, {name if k == self.active else k: v for k, v in self.plans.items()})

    def select(self, name):
        return PlanBook(name, self.plans)

    def remove(self):
        if len(self.plans) == 1:
            raise ValueError("至少保留一个战斗方案")
        remaining = {k: v for k, v in self.plans.items() if k != self.active}
        return PlanBook(next(iter(remaining)), remaining)

    def update(self, plan):
        return PlanBook(self.active, {**self.plans, self.active: validate(plan)})


def _decode_plan(data):
    if not isinstance(data["steps"], list) or not isinstance(data["loop"], list):
        raise TypeError("方案动作格式无效")
    party = data.get("party", [])
    if not isinstance(party, list):
        raise TypeError("方案编队格式无效")
    return Plan(
        tuple(Step(**v) for v in data["steps"]),
        tuple(Step(**v) for v in data["loop"]),
        End(**data["end"]),
        data.get("defend", Plan.defend),
        data.get("counter_time", Plan.counter_time),
        data.get("auto_break", Plan.auto_break),
        tuple(party),
        data.get("mount_mode", Plan.mount_mode),
        data.get("break_time", Plan.break_time),
    )


def _unique_keys(pairs):
    # json.loads otherwise silently discards all but the last duplicate name.
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("战斗方案文件中有重复的字段或名称")
    return obj


def load_book(path=FILE):
    """Read and validate the whole library without writing migrations to disk."""
    if not path or not Path(path).exists():
        return PlanBook(DEFAULT_NAME, {DEFAULT_NAME: DEFAULT})
    try:
        data = json.loads(Path(path).read_text("utf8"), object_pairs_hook=_unique_keys)
        if isinstance(data, list):
            return PlanBook(DEFAULT_NAME, {DEFAULT_NAME: migrate(data)})
        if data["schema"] == 2:
            return PlanBook(DEFAULT_NAME, {DEFAULT_NAME: _decode_plan(data)})
        if data["schema"] != 3:
            raise ValueError("不支持的方案格式")
        plans = {
            key: None if value is None else _decode_plan(value)
            for key, value in data["plans"].items()
        }
        return PlanBook(data["active"], plans)
    except (TypeError, ValueError, KeyError, AttributeError) as exc:
        raise ValueError("战斗方案文件无效，请检查文件或恢复备份") from exc


def load(path=FILE):
    plan = load_book(path).current
    if plan is None:
        raise ValueError("请先在战斗方案中套用当前编队并保存方案")
    return plan


def _write_book(book, path):
    data = json.dumps({"schema": 3, **asdict(book)}, ensure_ascii=False, indent=2, allow_nan=False)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = None
    try:
        with NamedTemporaryFile(
            "w", encoding="utf8", dir=path.parent, suffix=".tmp", delete=False
        ) as temp:
            pending = Path(temp.name)
            temp.write(data)
        pending.replace(path)
    finally:
        if pending is not None:
            pending.unlink(missing_ok=True)


def save_book(book, path=FILE):
    if not isinstance(book, PlanBook) or not book.plans:
        raise ValueError("战斗方案列表无效")
    load_book(path)  # Never replace an unreadable file with an editor fallback.
    _write_book(replace(book), path)


def save(plan, path=FILE):
    _write_book(load_book(path).update(plan), path)


def roster(f):
    if not f or not 1 <= len(f.team) <= 3 or len({h.role for h in f.team}) != len(f.team):
        return {}
    if len({h.slot for h in f.team}) != len(f.team) or len({h.entity for h in f.team}) != len(
        f.team
    ):
        return {}
    if any(
        h.slot not in (1, 2, 3) or h.role <= 0 or h.entity <= 0 or h.hp <= 0 for h in f.team
    ) or not any(h.entity == f.current for h in f.team):
        return {}
    return {h.role: h for h in f.team}


def active(f):
    return next((h for h in f.team if h.entity == f.current), None)


def segment_end(steps, start):
    role = steps[start].role
    end = start + 1
    while end < len(steps) and steps[end].role == role:
        end += 1
    return end


def cooling_segment(frame, steps):
    """Only skip confirmed cooldowns. Missing gauges or skills are inconclusive."""
    hero = roster(frame).get(steps[0].role)
    if not hero or hero.switching or hero.synergy_ready != 0:
        return False
    cooldowns = frame.skill_cooldowns.get(hero.entity, {})
    return all(cooldowns.get(s.action) == 1 and getattr(hero, s.action) == 0 for s in steps)


def opener(plan, frame):
    steps = plan.steps + plan.loop
    start = 0
    while start < len(steps):
        end = segment_end(steps, start)
        if not cooling_segment(frame, steps[start:end]):
            return steps[start].role
        start = end
    return None


def name(role):
    return ROLES.get(role, str(role))


def required(plan):
    roles = [s.role for s in (*plan.steps, *plan.loop)]
    if plan.end.kind == "cooldown":
        roles.append(plan.end.value)
    return list(dict.fromkeys(roles))


def blocker(f, plan):
    if not f or not f.team:
        return "等待 Lua 读取编队"
    missing = [name(r) for r in required(plan) if all(h.role != r for h in f.team)]
    if missing:
        return "方案缺少" + "、".join(missing) + "，请调整编队或战斗方案"
    if not roster(f):
        return "请检查编队槽位、当前角色及存活状态"
    return ""
