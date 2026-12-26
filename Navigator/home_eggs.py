"""Read-only planning for all hatcheries, sharing one white-card budget."""

from dataclasses import dataclass

QUALITIES = (2, 3, 4)
WHITE_CARD = "普通的星结卡"
FLASH = {5, 6}
GUARANTEED_COLOR = {4, 8, 10, 12}
TRAITS = {
    1: "概率高资质",
    2: "必定高资质",
    3: "概率异色",
    4: "必定异色",
    5: "概率闪光",
    6: "必定闪光",
    7: "概率星彩",
    8: "必定星彩",
    9: "概率稀有异色",
    10: "必定稀有异色",
    11: "概率稀有星彩",
    12: "必定稀有星彩",
}


@dataclass(frozen=True)
class Egg:
    guid: int
    quality: int
    name: str
    locked: bool
    traits: frozenset[int] | None

    def description(self):
        if self.traits is None:
            return "未知"
        return (
            " · ".join(TRAITS.get(t, "未知") for t in sorted(self.traits)) or "无词条"
        )

    def reason(self, skip_flash):
        if self.locked:
            return "已锁定"
        if self.traits is None or not self.traits.issubset(TRAITS):
            return "词条未知"
        if skip_flash and self.traits & FLASH and not self.traits & GUARANTEED_COLOR:
            return "保留闪光"
        return ""


def settings(value):
    data = value if isinstance(value, dict) else {}
    order = data.get("order", [])
    selected = (
        list(dict.fromkeys(q for q in order if type(q) is int and q in QUALITIES))
        if isinstance(order, list)
        else []
    )
    saved = data.get("ranks", {str(q): i for i, q in enumerate(selected, 1)})
    ranks = {}
    if isinstance(saved, dict):
        for q in QUALITIES:
            n = saved.get(str(q))
            if type(n) is int and 1 <= n <= 999 and n not in ranks.values():
                ranks[str(q)] = n
    selected.sort(key=lambda q: (ranks.get(str(q), 1000), -q))
    return {
        "order": selected,
        "ranks": ranks,
        "skip_flash": data.get("skip_flash") is not False,
    }


def plan(inv, rule):
    groups = {q: [] for q in QUALITIES}
    for egg in inv.eggs or ():
        if egg.quality in groups:
            groups[egg.quality].append(egg)
    eligible = {
        q: [egg for egg in group if not egg.reason(rule["skip_flash"])]
        for q, group in groups.items()
    }
    slots = [
        n for n in inv.buildings.get("孵化桩", []) for _ in range(inv.free_slots(n))
    ]
    cards = inv.bag[WHITE_CARD]
    candidates = (egg for q in rule["order"] for egg in eligible[q])
    return groups, eligible, list(zip(slots[: max(cards, 0)], candidates))
