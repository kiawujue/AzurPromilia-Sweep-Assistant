"""Balance recipe coverage and reconcile the sowing queue against fresh inventory."""

import json
from recovery import clock as time
from collections import Counter
from dataclasses import dataclass
from datetime import date
from math import ceil
from pathlib import Path

import background
import home_cooking as cook
import home_mill as mill
import home_strip
from home_cooking import GRADES
from sharing import write_json

PRIORITY = ("红茄", "派派")
ROTATION = ("丰盈玉米", "金麦", "新月薯", "糖心包菜", "狼椒")
CAPACITY = 12
DEFAULT_CROPS = PRIORITY + ROTATION
RETURN_SLOTS = 4
DISHES = (9101001, 9101801)  # 暖洋洋炖菜、金麦腿扒千层
MAX_BELOW = 99999
MAX_HOURS = 168
RETRY_MINUTES = 15
# Offline defaults from HomeSeedsTpl. Live snapshots override each seed grade.
BASE_MINUTES = {
    "金麦": 15,
    "丰盈玉米": 30,
    "脆心红萝": 45,
    "新月薯": 60,
    "狼椒": 90,
    "红茄": 120,
    "糖心包菜": 60,
    "派派": 90,
    "水灵瓜": 240,
    "金沙南瓜": 240,
    "月麻": 30,
    "云棉": 30,
}


def settings(raw):
    """A positive threshold overrides the default half-batch refill trigger."""
    raw = raw if isinstance(raw, dict) else {}
    names = raw.get("selected")
    if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
        names = DEFAULT_CROPS
    below = raw.get("below", 0)
    hours = raw.get("hours", 0)
    if type(hours) not in (int, float) or not 0 <= hours <= MAX_HOURS:
        hours = 0
    return {"selected": list(dict.fromkeys(names)), "hours": round(hours, 1),
            "below": min(MAX_BELOW, max(0, below)) if type(below) is int else 0}


def crop(name):
    return name.removesuffix("种子").removeprefix(
        name[:2] if name[:2] in GRADES else ""
    )


def stars(name):
    return GRADES.index(name[:2]) + 1 if name[:2] in GRADES else 0


def identity(name, grade):
    return crop(name), grade


@dataclass(frozen=True)
class Seed:
    name: str
    bag: int
    stored: int
    action: str
    quantity: int = 0
    new_slot: bool = False
    slot: int = 0  # A nonzero index identifies a whole stack to withdraw.

    @property
    def minus(self):
        return f"@take{self.slot}:{stars(self.name) or 1}:{self.stored}={self.name}"


@dataclass(frozen=True)
class Growth:
    seconds: int
    yield_per_seed: float
    upgrade: float
    returned: float
    promoted: float

    @property
    def same_grade(self):
        return self.yield_per_seed * (1 - self.upgrade)


def growth(inv, plant, grade=1):
    spec = inv.crop_specs.get((plant, grade))
    if spec is None:
        if plant not in BASE_MINUTES:
            return None
        chance = (
            (2000, 1500, 1500, 1000, 0)[grade - 1]
            if plant not in ("月麻", "云棉")
            else 0
        )
        spec = (BASE_MINUTES[plant] * 60, 4, chance)
    seconds, count, upgrade = spec
    same, higher = inv.seed_returns.get(
        (plant, grade), (2500 if grade >= 4 or plant in ("月麻", "云棉") else 2000, upgrade)
    )
    return Growth(
        max(1, round(seconds * (10000 - inv.growth_reduction) / 10000)),
        count + inv.extra_yield / 10000,
        upgrade / 10000 if grade < 5 else 0,
        same / 10000, higher / 10000 if grade < 5 else 0,
    )


@dataclass(frozen=True)
class Supply:
    raw: int
    product: str
    processed: int
    convertible: int
    ratio: int
    raw_cost: int
    product_cost: int

    @property
    def units(self):
        return self.convertible + self.processed if self.product else self.raw

    @property
    def rounds(self):
        # A round makes one serving of each dish. Already milled flour cannot
        # satisfy a raw ingredient, and the same crop can't be used twice.
        if not self.raw_cost and not self.product_cost:
            return self.units
        if not self.raw_cost:
            return self.units // self.product_cost
        if not self.product_cost:
            return self.raw // self.raw_cost
        return min(
            self.raw // self.raw_cost,
            self.units // self.product_cost,
            (self.raw + self.processed * self.ratio)
            // (self.raw_cost + self.product_cost * self.ratio),
        )

    @property
    def display(self):
        unit = "轮" if self.raw_cost or self.product_cost else "份"
        return f"{self.rounds:,} {unit}"

    def explain(self, plant):
        lines = [f"{plant}可用 {self.raw:,} 个"]
        if self.product:
            lines.append(
                f"{self.product}已有和在磨 {self.processed:,} 份，待磨 {self.convertible:,} 份，合计 {self.units:,} 份"
            )
        costs = []
        if self.raw_cost:
            costs.append(f"{plant} × {self.raw_cost}")
        if self.product_cost:
            costs.append(f"{self.product} × {self.product_cost}")
        lines.append(
            "每轮消耗 " + "、".join(costs)
            if costs
            else "两道料理无需此作物"
        )
        return "\n".join(lines)


def supplies(inv, cfg, expected=None):
    """Estimate each crop's coverage independently of other ingredients."""
    demand = Counter()
    for pid in DISHES:
        for name, qty in cook.RECIPES_BY_ID[pid][6].items():
            demand[crop(name)] += qty

    stock = inv.total.copy()
    if expected:
        stock.update({name: int(qty) for name, qty in expected.items()})
    plants = set(DEFAULT_CROPS) | {crop(name) for name, _ in inv.seeds}
    plants.update(settings(cfg.get("farm"))["selected"])
    plants.update(plant for plant, _ in stored(inv))
    result = {}
    for base, variants in mill.VARIANTS.items():
        if base == mill.SALT:
            continue
        product = mill.title(base)
        base_material, ratio = next(iter(mill.PRODUCTS[base][6].items()))
        plant = crop(base_material)
        raw = processed = convertible = 0
        for pid in variants:
            recipe = mill.PRODUCTS[pid]
            name, cost = next(iter(recipe[6].items()))
            amount = stock[name]
            if name == mill.WHEAT:
                amount = max(0, amount - mill.wheat_reserve(cfg))
            raw += amount
            processed += stock[recipe[1]] + inv.in_progress[recipe[1]]
            convertible += amount // cost * recipe[4]
        result[plant] = Supply(
            raw, product, processed, convertible, ratio, demand[plant], demand[product]
        )
    for plant in plants - result.keys():
        # Cabbage and other crops without a mill recipe are used directly.
        raw = stock[plant] + sum(stock[g + plant] for g in GRADES)
        result[plant] = Supply(raw, "", 0, 0, 1, demand[plant], 0)
    return result


def crop_order(plant, supply):
    return (
        supply[plant].rounds if plant in supply else 0,
        PRIORITY.index(plant) if plant in PRIORITY else len(PRIORITY),
        ROTATION.index(plant) if plant in ROTATION else len(ROTATION),
        plant,
    )


class Rotation:
    """Daily counts of confirmed script deposits, independent of the plan."""

    def __init__(self, folder=None, today=date.today):
        self.folder = Path(folder) if folder else None
        self.today = today
        self.day = None
        self.rollover()

    def rollover(self):
        day = self.today().isoformat()
        if day == self.day:
            if not self.folder:
                return False
            # A background worker may have already recorded this transfer.
            try:
                if self.file.stat().st_mtime_ns == self.version:
                    return False
            except OSError:
                return False
        self.day = day
        self.totals = Counter()
        self.error = ""
        self.invalid = False
        self.version = None
        if self.folder:
            # Legacy files mix manually entered values and inferred transfers.
            self.file = self.folder / (day + ".script.json")
            try:
                self.version = self.file.stat().st_mtime_ns
                data = json.loads(self.file.read_text("utf8"))
                if (
                    data["day"] != day
                    or not isinstance(data["added"], dict)
                    or any(type(q) is not int or q < 0 for q in data["added"].values())
                ):
                    raise ValueError
                self.totals.update(data["added"])
            except FileNotFoundError:
                pass
            except (OSError, ValueError, KeyError, TypeError):
                self.invalid = True
                self.error = "今日记录读取失败，已保留原文件"
        return True

    def cooling(self, cfg):
        if not self.folder:
            return False
        try:
            last = json.loads((self.folder / "last_visit.json").read_text("utf8"))
            return (last["rule"] == settings(cfg.get("farm"))
                    and 0 <= time.time() - last["time"] < RETRY_MINUTES * 60)
        except (OSError, KeyError, TypeError, ValueError):
            return False

    def start_visit(self, cfg):
        if self.folder:
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                write_json(self.folder / "last_visit.json",
                           {"rule": settings(cfg.get("farm")), "time": time.time()})
            except OSError:
                self.error = "补种间隔记录写入失败"

    def record(self, seed, after):
        # Called only after the script presses deposit. A seed may be consumed
        # immediately, so validate the bag debit rather than the box increase.
        if seed.quantity <= 0 or seed.bag - after.bag[seed.name] != seed.quantity:
            return False
        self.rollover()
        self.totals[crop(seed.name)] += seed.quantity
        if self.folder and not self.invalid:
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                write_json(
                    self.file,
                    {"day": self.day, "added": dict(self.totals)},
                )
                self.version = self.file.stat().st_mtime_ns
                self.error = ""
            except OSError:
                self.error = "今日记录写入失败，暂存于本次运行"

        return True


def stored(inv):
    counts = Counter()
    for name, grade, qty in (inv.seed_slots or {}).values():
        if name != "?":
            counts[identity(name, grade)] += qty
    return counts


@dataclass
class Schedule:
    supply: dict
    projected: dict
    rows: list
    target: list
    hours: float
    after_hours: float
    base_hours: float
    after_base: float
    warning: str = ""


def seed_seconds(inv, plant, grade):
    """Lifetime of one seed, including later generations of returned seeds."""
    lifetime = 0
    for level in range(5, grade - 1, -1):
        g = growth(inv, plant, level)
        if g:
            lifetime = (g.seconds + g.promoted * lifetime) / (1 - g.returned)
    return lifetime


def duration(inv, amounts, fields):
    """Full-field equivalent hours, without and with successive seed returns."""
    if not fields:
        return 0.0, 0.0
    base = expected = 0
    for key in amounts.keys() | inv.growing.keys():
        plant, grade = key
        spec = growth(inv, plant, grade)
        if not spec:
            continue
        lifetime = seed_seconds(inv, plant, grade)
        base += amounts[key] * spec.seconds
        expected += amounts[key] * lifetime
        expected += inv.growing[key] * (lifetime - spec.seconds)
    return base / fields / 3600, expected / fields / 3600


def allocate(inv, levels, available, limit, room, seconds=None):
    """Allocate a finite batch by recipe coverage. Grade breaks ties within a crop."""
    pools = {}
    for name, qty in available.items():
        plant = crop(name)
        if qty > 0 and plant in DEFAULT_CROPS and stars(name):
            pools.setdefault(plant, []).append(name)
    for pool in pools.values():
        pool.sort(key=stars, reverse=True)
    counts, extra = Counter(), Counter()
    planned = {}
    cap = ceil(limit / 2) if len(pools) > 1 else limit
    elapsed = Counter()
    times = {n: seed_seconds(inv, crop(n), stars(n)) for names in pools.values() for n in names}
    remaining = seconds

    def rank(plant):
        s = levels[plant]
        cost = s.raw_cost or s.product_cost * s.ratio
        return (s.units / (s.raw_cost or s.product_cost) + extra[plant] / cost,
                -stars(pools[plant][0]), DEFAULT_CROPS.index(plant))

    for _ in range(limit):
        if remaining is not None and remaining <= 1e-6:
            break
        candidates = [p for p, names in pools.items() if names
                      and (names[0] in planned or len(planned) < room)]
        if seconds is None:
            candidates = [p for p in candidates if counts[p] < cap]
        else:
            # Share the time budget, then use spare capacity if another crop ran out.
            candidates = [p for p in candidates if elapsed[p] < seconds / 2] or candidates
        if not candidates:
            break
        plant = min(candidates, key=rank)
        name = pools[plant][0]
        planned[name] = planned.get(name, 0) + 1
        counts[plant] += 1
        if remaining is not None:
            elapsed[plant] += times[name]
            remaining -= times[name]
        extra[plant] += growth(inv, plant, stars(name)).yield_per_seed
        if available[name] == planned[name]:
            pools[plant].pop(0)
    return list(planned.items())


def changes(inv, target, managed):
    """Keep the longest usable prefix in place. New stacks append at the tail."""
    keep = {}
    remove = []
    for slot, (name, grade, qty) in sorted(inv.seed_slots.items()):
        if crop(name) not in managed:
            continue
        i = len(keep)
        if crop(name) in PRIORITY or (
                i < len(target) and name == target[i][0] and qty <= target[i][1]):
            keep[name] = qty
        else:
            remove.append(Seed(name, inv.bag[name], qty, "撤回调序", -qty, slot=slot))
    # Remove from the back so remaining slot indices stay valid.
    rows = remove[::-1]
    for name, qty in target:
        count = keep.get(name, 0)
        if qty > count:
            action = "全部放入" if crop(name) in PRIORITY else "原格补种" if count else "按缺口放入"
            rows.append(Seed(name, inv.bag[name], count, action,
                             qty - count, not count))
    return rows


def refill_target(inv, managed, active, fixed, levels, fields, rule, skipped):
    """Keep existing protected stacks in place, then fit the rest of the queue."""
    available = Counter({n: q for n, q in inv.seeds if crop(n) in managed and n not in skipped})
    available.update(dict(active))
    keep = [(n, available.pop(n)) for n, _ in active if crop(n) in PRIORITY]
    pinned = len(keep)

    def rank(name):
        return levels[crop(name)].rounds, -stars(name), DEFAULT_CROPS.index(crop(name))

    new = sorted((n for n in available if crop(n) in PRIORITY), key=rank)
    for name in new:
        qty = available.pop(name)
        if len(fixed) + len(keep) < CAPACITY:
            keep.append((name, qty))
    # Full deposits can use the return reserve when all grades are present.
    room = CAPACITY - RETURN_SLOTS - len(fixed) - len(keep)
    if room <= 0:
        # Only clear other stacks when a protected deposit actually needs space.
        space = CAPACITY - len(fixed) - len(keep)
        others = [(n, q) for n, q in active if crop(n) not in PRIORITY]
        return keep + others[:space]
    limit = max(fields, rule["below"])
    seconds = None
    if rule["hours"]:
        reserved = Counter()
        for n, q in fixed + keep:
            reserved[crop(n), stars(n) or 1] += q
        _, taken = duration(inv, reserved, fields)
        seconds = (rule["hours"] - taken) * fields * 3600
        # A forecast of returns alone cannot plant an empty field today.
        if not reserved:
            seconds = max(1, seconds)
        limit = sum(available.values())
    other = allocate(inv, levels, available, limit, room, seconds)
    return keep[:pinned] + sorted(keep[pinned:] + other, key=lambda row: rank(row[0]))


def schedule(inv, cfg, skipped=(), *, filling=False):
    rule = settings(cfg.get("farm"))
    managed = set(rule["selected"]).intersection(DEFAULT_CROPS)
    cells = inv.seed_slots
    fields = inv.fields if inv.fields is not None else 48
    supply = supplies(inv, cfg)
    forecast = Counter()
    for (plant, grade), qty in inv.growing.items():
        if spec := growth(inv, plant, grade):
            forecast[GRADES[grade-1] + plant] += qty * spec.same_grade
            if grade < 5:
                forecast[GRADES[grade] + plant] += qty * spec.yield_per_seed * spec.upgrade
    levels = supplies(inv, cfg, forecast)
    current = stored(inv)
    base, hours = duration(inv, current, fields)
    warning = ""
    if cells is None:
        warning = "小屋未同步"
    elif not fields:
        warning = "没有可用田地"
    elif any(n == "?" or (stars(n) or 1) != g for n, g, q in cells.values()):
        warning = "种子格未识别，暂不调仓"
    elif len({n for n, _, _ in cells.values()}) != len(cells):
        warning = "存在重复种子格，等待复核"
    placed = [(n, q) for _, (n, _, q) in sorted((cells or {}).items())]
    fixed = [(n, q) for n, q in placed if crop(n) not in managed]
    active = [(n, q) for n, q in placed if crop(n) in managed]
    target = active
    actions = []
    count = sum(q for _, q in active)
    if rule["hours"]:
        low = not count or hours < rule["hours"] / 2
    else:
        low = count < (rule["below"] or ceil(fields / 2))
    if managed and not warning:
        if filling or low:
            target = refill_target(inv, managed, active, fixed, levels, fields, rule, skipped)
        else:
            # No reordering on every return/harvest. Only merge or append protected seeds.
            target = dict(active)
            for n, q in sorted(inv.seeds, key=lambda row: -stars(row[0])):
                if (crop(n) in PRIORITY and crop(n) in managed and n not in skipped
                        and (n in target or len(target) + len(fixed) < CAPACITY)):
                    target[n] = target.get(n, 0) + q
            target = list(target.items())
        actions = changes(inv, target, managed)
        # Reordering by itself must never wake the scheduler.
        if not any(s.quantity > 0 and s.bag for s in actions):
            actions, target = [], active
        if len(fixed) >= CAPACITY - RETURN_SLOTS and not actions and not active:
            warning = "未勾选的种子已占用可用槽位"
    names = {s.name for s in actions}
    for name, qty in inv.seeds:
        if name in names:
            continue
        note = ("配方无需" if crop(name) not in DEFAULT_CROPS else "未选择"
                if crop(name) not in managed else warning or "本批无需调整")
        actions.append(Seed(name, qty, current[crop(name), stars(name) or 1], note))
    final = Counter()
    for name, qty in fixed + target:
        final[crop(name), stars(name) or 1] += qty
    after_base, after = duration(inv, final, fields)
    return Schedule(supply, levels, actions, target, hours, after, base, after_base, warning)


def next_seed(read_box, cfg, rotation, skipped=(), *, filling=False):
    """Request exactly one step. Each subsequent choice requires a new grid read."""
    if not cfg.get("master") or 0 not in cfg.get("buildings", []):
        return None
    if rotation and not filling and rotation.cooling(cfg):
        return None
    inv = read_box()
    if inv is None or inv.seed_slots is None:
        return None
    return next((s for s in schedule(inv, cfg, skipped, filling=filling).rows if s.quantity), None)


def grouped(inv, rows, selected, history=()):
    """Combine all variants for display only. Keep individual slots in the planner."""
    order = dict.fromkeys(DEFAULT_CROPS)
    amounts = Counter()
    for (plant, _), qty in stored(inv).items():
        amounts[plant] += qty
    for row in rows:
        order[crop(row.name)] = None
    for plant in (*selected, *amounts, *history):
        order[plant] = None
    for plant in order:
        parts = [r for r in rows if crop(r.name) == plant]
        qty = sum(r.quantity for r in parts)
        bag = sum(q for n, q in inv.seeds if crop(n) == plant)
        note = "未勾选" if plant not in selected else "背包无种"
        if plant in selected and parts:
            note = next((r.action for r in parts if r.quantity), parts[0].action)
            if any(r.slot for r in parts):
                note = "撤回重排"
        yield plant, bag, amounts[plant], qty, sum(r.new_slot for r in parts), note


def open_seed(ui, pg, seed):
    from home_idle import button

    key = f"@seed{seed.bag}={seed.name}"
    # Recycled cells can retain a previous count after the bag shrinks.
    # Only click a bound item, and scan back towards the start after reaching the end.
    for f, rows in home_strip.scan(ui, pg, "@seedList", key.__eq__):
        point = button(rows, key)
        if not point:
            continue
        ui.v.click(f, point, delay=0.1)
        try:
            _, detail = ui.v.observe(
                lambda t, r: t == pg and button(r, "@deposit"), timeout=1.5
            )
        except TimeoutError:
            ui.view(pg, "@seedList")
            return False
        if button(detail, "=" + seed.name):
            return True
        ui.tap(pg, "@dismiss")
        return False
    return False


def withdraw(ui, pg, seed, active):
    """The minus button returns the entire stack. Never retry an unconfirmed click."""
    from home_idle import button

    v = ui.v
    if crop(seed.name) in PRIORITY:
        return False
    before = v.stock()
    expected = (seed.name, stars(seed.name) or 1, seed.stored)
    if (before.seed_slots or {}).get(seed.slot) != expected or before.bag[seed.name] != seed.bag:
        return None
    try:
        f, rows = v.observe(lambda top, r: top == pg and button(r, seed.minus)
                            and not button(r, "@deposit"), timeout=2)
    except TimeoutError:
        return None
    if not active():
        return False
    v.click(f, button(rows, seed.minus))
    end = time.monotonic() + 3
    while True:
        after = v.stock()
        if (after.seed_slots is not None and after.bag[seed.name] == seed.bag + seed.stored
                and not any(n == seed.name for n, _, _ in after.seed_slots.values())):
            v.log(f"小屋 · 已撤回第 {seed.slot} 格 {seed.name} × {seed.stored}")
            return True
        if time.monotonic() >= end:
            v.log(f"小屋 · 未确认 {seed.name} 撤回，停止本次调整")
            return False


def priority_conflict(target):
    """The game's global star sort can move a less urgent crop ahead."""
    lowest = 5
    for name, _ in target:
        if stars(name) > lowest:
            return True
        lowest = min(lowest, stars(name))
    return False


def use_queue_order(ui, pg, active):
    from home_idle import button

    v = ui.v
    try:
        frame, rows = v.observe(
            lambda top, r: top == pg and not button(r, "@deposit")
            and (button(r, "@highOn") or button(r, "@highOff")), timeout=2
        )
        if button(rows, "@highOff"):
            return True
        if not active():
            return False
        v.click(frame, button(rows, "@highOn"))
        v.observe(lambda top, r: top == pg and button(r, "@highOff"), timeout=2)
    except TimeoutError:
        v.log("小屋 · 无法确认播种优先级，暂停调仓")
        return False
    v.log("小屋 · 已关闭游戏内优先播种高星种子，按材料缺口排队")
    return True


def adjust(ui, cfg, rotation, active=lambda: True):
    """Freeze a batch across withdrawals so a harvest cannot cause a reorder loop."""
    from home_idle import button

    pg = "pageHomeCropBox"
    v = ui.v
    failed = Counter()
    managed = set(settings(cfg.get("farm"))["selected"]).intersection(DEFAULT_CROPS)
    target = None
    depositing = False
    completed = set()
    for _ in range(3 * CAPACITY):
        if not active() or not cfg.get("master") or 0 not in cfg.get("buildings", []):
            return
        v.driver.deadline = time.monotonic() + 95
        inv = v.stock()
        plan = schedule(inv, cfg)
        if plan.warning:
            v.log("小屋 · " + plan.warning)
            return
        if target is None:
            target = plan.target
            if priority_conflict(target) and not use_queue_order(ui, pg, active):
                return
        if not depositing:
            take = next((s for s in changes(inv, target, managed) if s.slot), None)
            if take:
                ok = withdraw(ui, pg, take, active)
                if ok is False:
                    return
                if ok is None:
                    failed[take.minus] += 1
                    if failed[take.minus] >= 2:
                        v.log("小屋 · 无法核对减号对应的种子格，停止调整")
                        return
                continue
            depositing = True
        present = {n: q for n, _, q in inv.seed_slots.values()}
        for name, want in target:
            count = present.get(name, 0)
            add = min(want - count, inv.bag[name])
            if name in completed or add <= 0 or (not count and len(present) >= CAPACITY):
                continue
            seed = Seed(name, inv.bag[name], count, "按缺口放入", add, not count)
            break
        else:
            v.log(f"小屋 · 当前约可耕种 {plan.hours:.1f} 小时（含预计返种）")
            return
        if not open_seed(ui, pg, seed):
            failed[seed.name] += 1
            if failed[seed.name] >= 2:
                completed.add(seed.name)
                v.log(f"小屋 · 未能确认 {seed.name}，继续其他种子")
            continue
        if seed.quantity == seed.bag and seed.bag > 1:
            ui.tap(pg, "@max")
        elif seed.quantity > 1 and background.enabled:
            if not ui.background_count(pg, seed.quantity, "@deposit"):
                ui.tap(pg, "@dismiss")
                completed.add(seed.name)
                v.log(f"小屋 · 未确认 {seed.name} 放入数量，暂跳过")
                continue
        elif seed.quantity > 1:
            ui.tap(pg, "x1")
            ui.view(pg, "@focused")
            for key in (35, 8, *map(ord, str(seed.quantity)), 13):
                v.driver.key(key)
        before = v.stock()
        f, detail = ui.view(pg, "@deposit")
        if (not button(detail, "=" + seed.name) or not button(detail, "x" + str(seed.quantity))
                or button(detail, "@focused") or before.seed_slots is None
                or before.bag[seed.name] != seed.bag
                or stored(before)[crop(seed.name), stars(seed.name)] != seed.stored
                or (seed.new_slot and len(before.seed_slots) >= CAPACITY)
                or not active()):
            ui.tap(pg, "@dismiss")
            failed[seed.name] += 1
            if failed[seed.name] >= 2:
                completed.add(seed.name)
            continue
        v.click(f, button(detail, "@deposit"))
        deadline = time.monotonic() + 2
        after = v.stock()
        while before.bag[seed.name] == after.bag[seed.name] and time.monotonic() < deadline:
            after = v.stock()
        completed.add(seed.name)
        if not rotation.record(seed, after):
            v.log(f"小屋 · {seed.name} 数量变化未确认，停止本次调整")
            return
        if rotation.error:
            v.log(f"小屋 · {rotation.error}")
        v.log(f"小屋 · 已放入 {seed.name} × {seed.quantity}")
    v.log("小屋 · 仓库持续变化，本次调整结束")


def replenish(ui, cfg, rotation, active=lambda: True):
    from home_idle import CENTER, button

    v = ui.v
    pg = "pageHomeCropBox"
    if rotation.cooling(cfg):
        return
    rotation.start_visit(cfg)
    frame, _ = v.observe(lambda t, r: t in (CENTER, "pageHomeCropPet", pg))
    if frame.top_page == CENTER:
        ui.tap(CENTER, "@farm")
    if frame.top_page != pg and background.enabled:
        for attempt in range(3):
            f, rows = v.observe(
                lambda t, r: t == pg or (t == "pageHomeCropPet" and button(r, "@seeds"))
            )
            if f.top_page == pg:
                break
            x, y = button(rows, "@seeds")
            v.driver.move(f, x - round(f.width * 0.026), y)
            v.driver.pause(0.25)
            v.click(f, (x - round(f.width * 0.003), y - round(f.height * 0.007)))
            try:
                v.observe(lambda t, r: t == pg, timeout=1.5)
                break
            except TimeoutError:
                if attempt == 2:
                    raise
    elif frame.top_page != pg:
        ui.tap("pageHomeCropPet", "@seeds")
    ui.view(pg, "@seedList")
    adjust(ui, cfg, rotation, active)
    if background.enabled:
        ui.close_page(pg, "pageHomeCropPet")
        ui.close_page("pageHomeCropPet", CENTER)
    else:
        ui.tap(pg, "@back")
        ui.tap("pageHomeCropPet", "@back")
    v.hub()
