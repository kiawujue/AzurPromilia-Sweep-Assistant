"""Crop-box planning uses only visible seed slots, never crafting claim estimates."""

import json
import time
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
ORDINARY_KINDS = 4
HORIZON_HOURS = 6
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
    """Only the crop selection is user controlled, including for legacy saves."""
    raw = raw if isinstance(raw, dict) else {}
    names = raw.get("selected")
    if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
        names = DEFAULT_CROPS
    return {"selected": list(dict.fromkeys(names))}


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


@dataclass(frozen=True)
class Growth:
    seconds: int
    yield_per_seed: float
    upgrade: float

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
    return Growth(
        max(1, round(seconds * (10000 - inv.growth_reduction) / 10000)),
        count + inv.extra_yield / 10000,
        upgrade / 10000 if grade < 5 else 0,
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
                f"{self.product}现有 {self.processed:,} 份，按品质分别可磨 {self.convertible:,} 份，合计 {self.units:,} 份"
            )
        costs = []
        if self.raw_cost:
            costs.append(f"{plant} × {self.raw_cost}")
        if self.product_cost:
            costs.append(f"{self.product} × {self.product_cost}")
        lines.append(
            "每轮消耗 " + "、".join(costs)
            if costs
            else "未用于所选料理，按折算库存排序"
        )
        return "\n".join(lines)


def supplies(inv, cfg, expected=None):
    """Estimate each crop's coverage independently of other ingredients."""
    dishes = {cook.BASE[p] for p in cfg.get("priority", ()) if p in cook.BASE}
    if "烹饪" in cfg.get("disabled_groups", ()):
        dishes.clear()
    demand = Counter()
    for pid in dishes:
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
            processed += stock[recipe[1]]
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
    wheat_gap: int
    wheat_blocked: bool
    wheat_extra: int


def schedule(inv, cfg, skipped=()):
    """Plan all deposits together. Re-run after each confirmed transfer."""
    selected = set(settings(cfg.get("farm"))["selected"])
    cells = inv.seed_slots
    current = stored(inv)
    free = CAPACITY - len(cells or {})
    active = sum(g == 1 for _, g, _ in (cells or {}).values())
    supply = supplies(inv, cfg)
    forecast = Counter()
    # A field occupied by a tree is excluded from the Lua field count.
    fields = inv.fields if inv.fields is not None else 48
    budget = fields * HORIZON_HOURS * 3600

    def account(plant, grade, qty):
        nonlocal budget
        spec = growth(inv, plant, grade)
        if not spec:
            return
        budget -= spec.seconds * qty
        forecast[GRADES[grade - 1] + plant] += spec.same_grade * qty
        if grade < 5:
            forecast[GRADES[grade] + plant] += spec.yield_per_seed * spec.upgrade * qty

    for (plant, grade), qty in (current + inv.growing).items():
        account(plant, grade, qty)

    rows = []
    candidates = []
    seeds = [(n, q) for n, q in inv.seeds if n not in skipped and q > 0]
    # Returned seeds can fill their own reserved slots, including while all
    # ordinary seed types are occupied. Merging never uses a new slot.
    seeds.sort(
        key=lambda item: (
            not bool(current[crop(item[0]), stars(item[0])]),
            crop_order(crop(item[0]), supply),
            -stars(item[0]),
        )
    )
    for name, qty in seeds:
        plant, grade = crop(name), stars(name) or 1
        count = current[plant, grade]
        if plant not in selected:
            note = "未选择"
        elif cells is None:
            note = "待复核"
        elif not growth(inv, plant, grade):
            note = "未读到作物参数"
        elif not count and free <= 0:
            note = "等待空位"
        elif grade > 1:
            rows.append(
                Seed(
                    name,
                    qty,
                    count,
                    "合并返种" if count else "补回返种",
                    qty,
                    not count,
                )
            )
            free -= int(not count)
            account(plant, grade, qty)
            continue
        else:
            candidates.append((name, qty))
            continue
        rows.append(Seed(name, qty, count, note))

    projected = supplies(inv, cfg, forecast)
    candidates.sort(key=lambda item: crop_order(crop(item[0]), projected))
    slots = max(0, min(ORDINARY_KINDS - active, free - RETURN_SLOTS))
    eligible = [crop(n) for n, _ in candidates if not current[crop(n), 1]][:slots]
    # Allocate one seed at a time to the scarcest ingredient. Reconsider the
    # ranking after every allocation, and charge its own plot-seconds. This
    # levels supply across recipes even if their costs or grow times differ.
    quantities = Counter()
    pending = {}
    for name, qty in candidates:
        plant = crop(name)
        if plant not in eligible:
            continue
        level = projected[plant]
        per_round = level.raw_cost + level.product_cost * level.ratio or level.ratio
        raw = level.raw + level.processed * level.ratio
        spec = growth(inv, plant)
        pending[name] = (qty, level.raw_cost, level.raw, per_round, raw, spec)

    def rank(name):
        _, direct_cost, direct, cost, stock, spec = pending[name]
        extra = quantities[name] * spec.yield_per_seed
        coverage = (stock + extra) / cost
        if direct_cost:
            coverage = min(coverage, (direct + extra) / direct_cost)
        return coverage

    while pending:
        name = min(pending, key=rank)
        qty, *_, spec = pending[name]
        if spec.seconds > budget:
            del pending[name]
            continue
        quantities[name] += 1
        account(crop(name), 1, 1)
        if quantities[name] == qty:
            del pending[name]

    for name, qty in candidates:
        plant = crop(name)
        count = current[plant, 1]
        add = quantities[name]
        if add:
            note = "按料理缺口补种"
            free -= 1
        elif count:
            note = "小屋已有种子"
        elif free <= RETURN_SLOTS:
            note = "为返种留格"
        elif plant not in eligible:
            note = "等下一批轮换"
        else:
            note = "本批田地优先补其他缺口"
        rows.append(Seed(name, qty, count, note, add, bool(add)))

    # The low-priority top-up is based on actual ordinary wheat. A forecast
    # only limits the next deposit; it never credits crops to the bag.
    gap = max(0, mill.wheat_reserve(cfg) - inv.bag[mill.WHEAT])
    blocked = (
        any(crop(n) in PRIORITY and q for n, q in inv.seeds)
        or any(plant in PRIORITY and q for (plant, _), q in current.items())
        or any(n == "?" for n, _, _ in (cells or {}).values())
    )
    extra = 0
    if gap and not blocked and "金麦" in selected and cells is not None and fields:
        for idx, row in enumerate(rows):
            if row.name != mill.WHEAT + "种子":
                continue
            new = not row.stored and not row.quantity
            if new and free <= RETURN_SLOTS:
                break
            same = growth(inv, "金麦").same_grade
            if same > 0:
                needed = max(0, gap - forecast[mill.WHEAT])
                extra = min(row.bag - row.quantity, ceil(needed / same - 1e-9))
            if extra:
                rows.pop(idx)
                rows.append(
                    Seed(
                        row.name,
                        row.bag,
                        row.stored,
                        "补普通金麦储备",
                        row.quantity + extra,
                        not row.stored,
                    )
                )
            break
    return Schedule(supply, projected, rows, gap, bool(blocked), extra)


def next_seed(read_box, cfg, rotation, skipped=()):
    """Request exactly one step. Each subsequent choice requires a new grid read."""
    if not cfg.get("master") or 0 not in cfg.get("buildings", []):
        return None
    inv = read_box()
    if inv is None or inv.seed_slots is None:
        return None
    return next((s for s in schedule(inv, cfg, skipped).rows if s.quantity), None)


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
        bag = sum(r.bag for r in parts)
        note = "未勾选" if plant not in selected else "背包无种"
        if plant in selected and parts:
            note = next((r.action for r in parts if r.quantity), parts[0].action)
            if qty and any(not r.quantity for r in parts):
                note = "部分补入"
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


def replenish(ui, cfg, rotation, active=lambda: True):
    from home_idle import CENTER, button

    v = ui.v
    pg = "pageHomeCropBox"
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
    failed = Counter()
    skipped = set()
    for _ in range(3 * CAPACITY):
        if not active():
            break
        v.driver.deadline = time.monotonic() + 95
        inv = v.stock()
        seed = next_seed(lambda inv=inv: inv, cfg, rotation, skipped)
        if not seed:
            break
        if not open_seed(ui, pg, seed):
            fresh = v.stock()
            if fresh.bag[seed.name] != seed.bag:
                continue
            failed[seed.name] += 1
            if failed[seed.name] >= 2:
                skipped.add(seed.name)
                v.log(f"小屋 · 未能确认 {seed.name}，继续其他种子")
            continue
        if seed.quantity == seed.bag and seed.bag > 1:
            ui.tap(pg, "@max")
        elif seed.quantity > 1 and background.enabled:
            v.log(f"小屋 · 后台输入 {seed.name} × {seed.quantity}")
            if not ui.background_count(pg, seed.quantity, "@deposit"):
                ui.tap(pg, "@dismiss")
                skipped.add(seed.name)
                v.log(f"小屋 · 未确认 {seed.name} 放入数量，暂跳过")
                continue
        elif seed.quantity > 1:
            ui.tap(pg, "x1")
            ui.view(pg, "@focused")
            for key in (35, 8, *map(ord, str(seed.quantity)), 13):
                v.driver.key(key)
        before = v.stock()
        f, detail = ui.view(pg, "@deposit")
        if (
            not button(detail, "=" + seed.name)
            or not button(detail, "x" + str(seed.quantity))
            or next_seed(lambda before=before: before, cfg, rotation, skipped) != seed
            or not active()
        ):
            ui.tap(pg, "@dismiss")
            continue
        v.click(f, button(detail, "@deposit"))
        deadline = time.monotonic() + 2
        after = v.stock()
        while (
            before.bag[seed.name] == after.bag[seed.name]
            and time.monotonic() < deadline
        ):
            after = v.stock()
        if not rotation.record(seed, after):
            skipped.add(seed.name)
            v.log(f"小屋 · {seed.name} 数量变化，复核其他种子")
            continue
        if rotation.error:
            v.log(f"小屋 · {rotation.error}")
        v.log(f"小屋 · 已补 {seed.name} × {seed.quantity}")
    if background.enabled:
        ui.close_page(pg, "pageHomeCropPet")
        ui.close_page("pageHomeCropPet", CENTER)
    else:
        ui.tap(pg, "@back")
        ui.tap("pageHomeCropPet", "@back")
    v.hub()
