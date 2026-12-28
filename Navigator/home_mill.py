"""The mill chooses the largest eligible batch again after reserving each slot."""

import json
from dataclasses import dataclass

from home_cooking import GRADES
from home_sample import RECIPES

ALL_RECIPES = {r[0]: r for r in RECIPES}
VARIANTS = {}
BASE = {}
for pid, name, groups, cap, output, _, costs in RECIPES:
    if 14 in groups:
        base = pid - pid % 100 + 1
        VARIANTS.setdefault(base, []).append(pid)
        BASE[pid] = base
PRODUCTS = {row[0]: row for row in RECIPES if row[0] in BASE}


SALT = 400701
SALT_RAW, SALT_COST = next(iter(PRODUCTS[SALT][6].items()))
WHEAT_FLOUR = 400101
WHEAT, WHEAT_COST = next(iter(PRODUCTS[WHEAT_FLOUR][6].items()))
MAX_BATCH = max(product[3] for product in PRODUCTS.values())


def minimum(cfg, base=None):
    value = cfg.get("mill_start", 1)
    if base is not None:
        value = cfg.get("mill_starts", {}).get(str(base), value)
    return min(MAX_BATCH, max(1, value)) if type(value) is int else 1


def eligible_units(units, threshold):
    """Only the last MAX slot can fall short of the per-quality minimum."""
    tail = units % MAX_BATCH
    return units if tail >= threshold else units - tail


def stock_limit(cfg, base):
    value = cfg.get("below", {}).get(str(base), cfg.get("mill_below", 0))
    return min(999999999, max(0, value)) if type(value) is int else 0


def salt_limit(cfg):
    return stock_limit(cfg, SALT)


def wheat_reserve(cfg):
    value = cfg.get("mill_wheat_reserve", 0)
    return min(999999999, value) if type(value) is int and value > WHEAT_COST else 0


def raw_stock(cfg, stock):
    result = stock.copy()
    result[WHEAT] = max(0, stock.get(WHEAT, 0) - wheat_reserve(cfg))
    return result


def remaining(cfg, base, stock, inv):
    limit = stock_limit(cfg, base)
    if not limit:
        return float("inf")
    names = (PRODUCTS[p][1] for p in VARIANTS[base])
    return limit - sum(inv.total[n] + inv.in_progress[n] if inv is not None
                       else stock.get(n, 0) for n in names)


def available_stock(cfg, stock, inv=None, *, project=True):
    """Project only ingredients that may actually enter a new queue."""
    result = raw_stock(cfg, stock)
    for base, variants in VARIANTS.items():
        need = remaining(cfg, base, stock, inv)
        if need > 0 and not project:
            continue
        rows = batches(base, result)
        if need >= sum(b.amount // b.cost for b in rows):
            continue
        for b in rows:
            result[b.raw] = 0
        if need > 0:
            # At most one partial batch per grade, in addition to full slots.
            for b in plan(dict(cfg, mill=[base]), stock, need // MAX_BATCH + len(variants), inv):
                result[b.raw] += b.count * b.cost
    return result


def title(base):
    return PRODUCTS[base][1].removeprefix("普通")


@dataclass(frozen=True)
class Batch:
    pid: int
    raw: str
    amount: int
    cost: int
    count: int

    @property
    def grade(self):
        base = BASE[self.pid]
        return GRADES[self.pid - base] if len(VARIANTS[base]) > 1 else "固定"

    @property
    def priority(self):
        return (-(self.amount // self.cost), -self.amount, self.pid)


def batches(base, stock):
    rows = []
    for pid in VARIANTS[base]:
        raw, cost = next(iter(PRODUCTS[pid][6].items()))
        amount = stock.get(raw, 0)
        rows.append(
            Batch(pid, raw, amount, cost, min(PRODUCTS[pid][3], amount // cost))
        )
    return sorted(rows, key=lambda row: row.priority)


def plan(cfg, stock, slots, inv=None, *, excluded=()):
    available = raw_stock(cfg, stock)
    need = {base: remaining(cfg, base, stock, inv) for base in cfg["mill"]}
    orders = []
    for _ in range(slots):
        eligible = []
        for base in cfg["mill"]:
            if need[base] <= 0:
                continue
            eligible.extend(
                b
                for b in batches(base, available)
                if b.count >= minimum(cfg, base) and b.pid not in excluded
            )
        if not eligible:
            break
        winner = min(eligible, key=lambda row: row.priority)
        orders.append(winner)
        need[BASE[winner.pid]] -= winner.count
        available[winner.raw] -= winner.cost * winner.count
    return orders


def migrate(cfg):
    cfg["mill_start"] = minimum(cfg)
    starts = cfg.get("mill_starts", {})
    cfg["mill_starts"] = {str(base): minimum(cfg, base) for base in VARIANTS
                          if isinstance(starts, dict) and str(base) in starts}
    below = cfg.get("mill_below")
    cfg["mill_below"] = min(999999999, max(0, below)) if type(below) is int else 0
    cfg["mill_wheat_reserve"] = wheat_reserve(cfg)
    selected = list(cfg.get("mill", []))
    for pid in cfg["priority"]:
        if pid in BASE:
            base = BASE[pid]
            selected.append(base)
    for pid in BASE:
        for field in ("thresholds", "material_limits", "ranks"):
            cfg.get(field, {}).pop(str(pid), None)
    cfg["priority"] = [p for p in cfg["priority"] if p not in BASE]
    cfg["mill"] = list(dict.fromkeys(p for p in selected if p in VARIANTS))


class Cycle:
    """Bound one pass by queue count, reassigning those slots to current stock."""

    def __init__(self, checkpoint=None):
        self.checkpoint = checkpoint
        self.last_saved = None
        self.selection = None
        self.thresholds = None
        self.snapshot = None
        self.budget = {}
        self.max_stock = {}
        self.slots_left = 0
        self.reserve = 0
        self.jobs = set()
        self.released = False
        self.waiting = False
        self.unstarted = 0
        self.deferred = 0
        self.note = ""

    def restore(self, key, materials):
        if self.checkpoint is None:
            return None
        try:
            state = json.loads(self.checkpoint.read_text("utf8"))
            if state["key"] != key:
                return None
            for k in ("budget", "bag"):
                if (
                    not isinstance(state[k], dict)
                    or set(state[k]) != set(materials)
                    or any(type(n) is not int or n < 0 for n in state[k].values())
                ):
                    return None
            self.jobs = {tuple(job) for job in state["jobs"]}
            self.budget = state["budget"].copy()
            return state["bag"]
        except (ValueError, TypeError, KeyError, OSError):
            return None

    def save(self, state):
        if self.checkpoint is None or self.last_saved == state:
            return
        from sharing import write_json

        if state or self.checkpoint.exists():
            write_json(self.checkpoint, state)
        self.last_saved = state

    def update(self, cfg, inv):
        selected = frozenset(cfg.get("mill", []))
        enabled = cfg.get("wait_mill", True) and any(
            24 in ALL_RECIPES[p][2] for p in cfg["priority"]
        )
        if not enabled or not inv.buildings.get("磨坊"):
            if self.selection is not None or self.last_saved is None:
                self.__init__(self.checkpoint)
                self.save({})
            return
        reserve = wheat_reserve(cfg) if WHEAT_FLOUR in selected else 0
        rules = [[base, minimum(cfg, base), stock_limit(cfg, base)] for base in sorted(selected)]
        thresholds = (rules, reserve)
        if (
            self.selection == selected
            and self.snapshot is inv
            and self.thresholds == thresholds
        ):
            return
        reset = self.selection != selected or self.thresholds != thresholds
        if not reset and self.released:
            # A live visit can fill several cooking slots after one release.
            # Only a new milling job opens the next batch during that visit.
            reset = bool(
                (
                    self.checkpoint is None
                    and inv.cooking_jobs - self.snapshot.cooking_jobs
                )
                or inv.mill_jobs.keys() - self.jobs
            )
        materials = {b.raw: b.cost for base in selected for b in batches(base, inv.bag)}
        key = [
            sorted(selected),
            salt_limit(cfg),
            sorted(inv.building_ids.get(n, n) for n in inv.buildings["磨坊"]),
        ]
        key.append(rules)
        if reserve:
            key.append({"wheat_reserve": reserve})
        if self.snapshot is None:
            previous = self.restore(key, materials)
        else:
            previous = None if reset else self.snapshot.bag
        if previous is None:
            self.budget = {k: inv.bag[k] for k in materials}
            self.released = False
        else:
            # A new queue and a simultaneous harvest can hide the net bag decrease.
            used = {}
            for job in inv.mill_jobs.keys() - self.jobs:
                pid, _ = inv.mill_jobs[job]
                raw, cost = next(iter(PRODUCTS[pid][6].items()))
                # Even a partial queue consumes one of the reserved slots.
                used[raw] = used.get(raw, 0) + cost * PRODUCTS[pid][3]
            for raw in materials:
                spent = max(used.get(raw, 0), previous[raw] - inv.bag[raw])
                self.budget[raw] = max(0, self.budget[raw] - spent)
        self.snapshot = inv
        self.selection = selected
        self.jobs = set(inv.mill_jobs)
        self.thresholds = thresholds
        self.reserve = reserve
        starts = {b.raw: minimum(cfg, base) for base in selected for b in batches(base, inv.bag)}
        # Retain the initial queue count so cooking can eventually start. A new
        # harvest can win any unstarted slot, even across crop types/grades.
        budget = available_stock(cfg, self.budget, inv)
        slots = 0
        for base in selected:
            for row in batches(base, budget):
                cap = PRODUCTS[row.pid][3]
                units = eligible_units(row.amount // row.cost, starts[row.raw])
                slots += (units + cap - 1) // cap
        orders = plan(cfg, inv.bag, slots, inv)
        self.slots_left = len(orders)
        current = dict.fromkeys(materials, 0)
        for order in orders:
            current[order.raw] += order.count * order.cost
        # Persist the reassignment so new workers debit the actual winner.
        self.max_stock = current
        self.budget = current.copy()
        if WHEAT in self.budget:
            self.budget[WHEAT] += reserve
        all_stock = available_stock(cfg, inv.bag, inv)

        def total(stock):
            return sum(
                eligible_units(stock[k] // cost, starts[k])
                for k, cost in materials.items()
            )

        self.unstarted = total(current)
        self.deferred = total(all_stock) - self.unstarted
        occupied = sum(inv.slots.get(n, (0, 0))[0] for n in inv.buildings["磨坊"])
        self.waiting = bool(occupied or self.unstarted)
        self.released = not self.waiting
        if self.checkpoint is not None:
            self.save(
                {
                    "key": key,
                    "budget": self.budget.copy(),
                    "bag": {k: inv.bag[k] for k in materials},
                    "jobs": sorted(self.jobs),
                }
                if self.waiting
                else {}
            )
        self.note = (
            f"本批待磨 {self.unstarted} 份 · 占用 {occupied} 格"
            if self.waiting
            else "本批已收齐 · 料理优先"
        )
        if self.deferred:
            self.note += f" · 下批 {self.deferred} 份"

    def plan(self, cfg, available, slots, inv, *, excluded=()):
        if self.waiting:
            slots = min(slots, self.slots_left)
        return plan(cfg, available, slots, inv, excluded=excluded)

    def stock(self, available):
        result = available.copy()
        if self.waiting:
            for name, limit in self.max_stock.items():
                # plan() receives gross stock and subtracts the reserve itself.
                if name == WHEAT:
                    limit += self.reserve
                result[name] = min(result.get(name, 0), limit)
        return result


def projected_stock(cfg, inv, cycle):
    # Finished units are already in total. Only project the unfinished remainder.
    stock = inv.total.copy()
    if not cfg.get("wait_mill", True):
        return stock
    for product in PRODUCTS.values():
        name = product[1]
        stock[name] += inv.in_progress[name]
    if not inv.buildings.get("磨坊"):
        return stock
    eligible = available_stock(cfg, inv.bag, inv)
    for base in cfg.get("mill", []):
        for row in batches(base, eligible):
            limit = cycle.max_stock.get(row.raw, row.amount)
            units = eligible_units(min(limit, row.amount) // row.cost, minimum(cfg, base))
            product = PRODUCTS[row.pid]
            stock[row.raw] -= units * row.cost
            stock[product[1]] += units * product[4]
    return stock
