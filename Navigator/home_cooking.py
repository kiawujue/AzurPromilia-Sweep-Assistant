"""Cooking inputs and output distribution from the game's multi-quality tables."""

from fractions import Fraction
from functools import cache
from itertools import product

from home_inventory import spendable
from home_sample import PRODUCT_STATS, RECIPES

GRADES = ("普通", "优质", "卓越", "完美", "臻品")
# Base product -> number of quality-bearing ingredients, in game order.
# Remaining ingredients are fixed and do not affect grade.
SLOTS = {
    9100101: 1,
    9100201: 2,
    9100301: 1,
    9100401: 1,
    9100501: 1,
    9100601: 1,
    9100701: 1,
    9100801: 2,
    9100901: 2,
    9101001: 4,
    9101101: 1,
    9101201: 1,
    9101301: 2,
    9101401: 1,
    9101501: 1,
    9101601: 2,
    9101701: 1,
    9101801: 3,
    9101901: 2,
    9102001: 1,
    9102201: 1,
    9102301: 3,
    9102401: 1,
    9102501: 2,
    9102601: 3,
    9102701: 3,
    9102801: 1,
    9102901: 2,
    9103001: 2,
    9103101: 3,
    9103201: 1,
    9103301: 2,
    9103401: 1,
    9103601: 1,
    9103801: 2,
    9103901: 2,
    9104001: 1,
    9104101: 1,
    9104301: 2,
    9104401: 4,
    9104601: 2,
    9104901: 2,
    9105601: 1,
    9105701: 2,
}
RECIPES_BY_ID = {r[0]: r for r in RECIPES}
BASE = {base + i: base for base in SLOTS for i in range(5)}


def target(pid):
    return pid - BASE[pid] + 1


def choices(pid):
    base = BASE[pid]
    rows = [tuple(RECIPES_BY_ID[base + i][6]) for i in range(5)]
    return tuple(zip(*rows))[: SLOTS[base]]


def default_grades(pid):
    return (target(pid),) * SLOTS[BASE[pid]]


def grades_for(pid, cfg):
    values = cfg.get("cooking", {}).get(str(pid), {}).get("grades")
    if (
        isinstance(values, list)
        and len(values) == SLOTS[BASE[pid]]
        and all(type(x) is int and 1 <= x <= 5 for x in values)
    ):
        return tuple(values)
    return default_grades(pid)


def ingredients(pid, grades):
    base = BASE[pid]
    items = tuple(RECIPES_BY_ID[base][6].items())
    result = {
        names[g - 1]: items[i][1]
        for i, (g, names) in enumerate(zip(grades, choices(pid), strict=True))
    }
    result.update(items[len(grades) :])
    return result


def distribution(pid, grades):
    weights = tuple(RECIPES_BY_ID[BASE[pid]][6].values())[: SLOTS[BASE[pid]]]
    score = sum(g * w for g, w in zip(grades, weights, strict=True))
    low, rem = divmod(score, sum(weights))
    high_chance = Fraction(rem, sum(weights))
    if not rem:
        return {low: Fraction(1)}
    return {low: 1 - high_chance, low + 1: high_chance}


def probability(pid, grades):
    return distribution(pid, grades).get(target(pid), Fraction(0))


def dish_name(pid):
    name = RECIPES_BY_ID[pid][1]
    if pid in BASE:
        return name.removeprefix(GRADES[target(pid) - 1])
    return name


def mode(pid, cfg):
    if target(pid) == 1:
        return "safe"
    rule = cfg.get("cooking", {}).get(str(pid), {})
    fallback = "manual" if "grades" in rule else "safe"
    selected = rule.get("mode", fallback)
    return selected if selected in ("safe", "yield", "manual") else fallback


def minimum(pid, cfg):
    if mode(pid, cfg) == "safe":
        return 100
    value = cfg.get("cooking", {}).get(str(pid), {}).get("minimum", 50)
    return value if type(value) is int and 1 <= value <= 100 else 50


def batch(pid, costs, stock, gates=None):
    return min(
        PRODUCT_STATS[pid][0],
        *(
            spendable(stock, gates or {}, name, qty) // qty
            for name, qty in costs.items()
        ),
    )


@cache
def combinations_for(base):
    # Each mix has at most two outcomes. Retain exact fractions for tie breaking.
    options = {base + i: [] for i in range(5)}
    for grades in product(range(1, 6), repeat=SLOTS[base]):
        costs = ingredients(base, grades)
        for grade, chance in distribution(base, grades).items():
            options[base + grade - 1].append((grades, chance, costs))
    return options


def recommend(pid, cfg, stock):
    """Maximize expected target servings per slot, then certainty and ingredient economy."""
    gates = cfg.get("material_limits", {}).get(str(pid), {})
    threshold = start_count(pid, cfg)
    required = minimum(pid, cfg)
    if mode(pid, cfg) == "safe":
        grades = default_grades(pid)
        costs = ingredients(pid, grades)
        if batch(pid, costs, stock, gates) < threshold:
            return None
        return grades
    best = None
    for grades, chance, costs in combinations_for(BASE[pid])[pid]:
        if chance * 100 < required:
            continue
        count = batch(pid, costs, stock, gates)
        if count < threshold:
            continue
        # Prefer consuming fewer of the highest grades on otherwise equal outcomes.
        usage = tuple(
            sum(q for g, q in zip(grades, costs.values()) if g == level)
            for level in range(5, 1, -1)
        )
        candidate = (-chance * count, -chance, usage, grades)
        if best is None or candidate < best:
            best = candidate
    return best[-1] if best else None


def selected_mix(pid, cfg, stock):
    if mode(pid, cfg) == "manual":
        return grades_for(pid, cfg)
    return recommend(pid, cfg, stock) or default_grades(pid)


def targets(pid, cfg):
    """One table row owns a descending list of qualities, never extra priority ranks."""
    if pid not in BASE:
        return (pid,)
    base = BASE[pid]
    values = cfg.get("dish_multi", {}).get(str(base), [])
    if isinstance(values, list):
        valid = {p for p in values if type(p) is int and BASE.get(p) == base}
        if valid:
            return tuple(sorted(valid, reverse=True))
    return tuple(range(base + 4, base - 1, -1))


def start_count(pid, cfg):
    owner = cfg.get("dish_targets", {}).get(str(BASE.get(pid)), pid)
    value = cfg.get("thresholds", {}).get(str(owner), 1)
    return max(1, min(PRODUCT_STATS[pid][0], value)) if type(value) is int else 1


def forecast(pid, cfg, stock):
    """Expected output after material reserves, ignoring slot and start requirements."""
    cfg = dict(cfg, thresholds={})
    available = stock.copy()
    base = BASE[pid]
    expected = {base + i: Fraction() for i in range(5)}
    first = {}
    for p in targets(pid, cfg):
        while True:
            grades = selected_mix(p, cfg, available)
            costs = ingredients(p, grades)
            odds = distribution(p, grades)
            gates = cfg.get("material_limits", {}).get(str(p), {})
            count = batch(p, costs, available, gates)
            if not count or odds.get(target(p), 0) * 100 < minimum(p, cfg):
                break
            first.setdefault(p, grades)
            # A winning full batch stays optimal until its quantity or eligibility falls.
            repeats = min(
                spendable(available, gates, k, q) // (q * count)
                for k, q in costs.items()
            )
            count *= repeats
            for grade, chance in odds.items():
                expected[base + grade - 1] += count * chance
            for k, q in costs.items():
                available[k] -= count * q
    return expected, first


def rounded(value):
    return int(value + Fraction(1, 2))


def servings(pid, cfg, stock):
    """Ingredient potential across batches, before start limits or available slots."""
    return int(sum(forecast(pid, cfg, stock)[0].values()))


def group_dishes(cfg, stock):
    """Restore selected qualities while keeping a single visible row per dish."""
    if not isinstance(cfg.get("dish_multi"), dict):
        cfg["dish_multi"] = {}
    saved = cfg.get("dish_targets", {})
    if not isinstance(saved, dict):
        saved = {}
    chosen = {}
    for pid in cfg["priority"]:
        if pid in BASE:
            chosen.setdefault(str(BASE[pid]), pid)
    for base in SLOTS:
        key = str(base)
        if key in chosen:
            continue
        previous = saved.get(key)
        if type(previous) is int and BASE.get(previous) == base:
            chosen[key] = previous
            continue
        chosen[key] = next(
            (p for p in range(base + 4, base - 1, -1) if recommend(p, cfg, stock)), base
        )
    multi = {}
    for key, pid in chosen.items():
        legacy = [p for p in cfg["priority"] if BASE.get(p) == BASE[pid]]
        if len(legacy) > 1:
            multi[key] = sorted(set(legacy), reverse=True)
        elif key in cfg["dish_multi"]:
            multi[key] = sorted({pid, *targets(pid, cfg)}, reverse=True)
        else:
            base = BASE[pid]
            multi[key] = list(range(base + 4, base - 1, -1))
    cfg["dish_multi"] = multi
    cfg["dish_targets"] = chosen
    cfg["priority"] = [p for p in cfg["priority"] if is_visible(p, cfg)]


def is_visible(pid, cfg):
    return pid not in BASE or cfg["dish_targets"][str(BASE[pid])] == pid
