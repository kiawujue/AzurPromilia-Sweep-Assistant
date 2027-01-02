"""Capture preferences. Keys are (final form id, exact EMonsterSpecialType)."""

import json
from dataclasses import asdict, dataclass, field, replace
from uuid import NAMESPACE_URL, uuid4, uuid5

from model import DATA, FORMS, RARITIES, family_name

FILE = DATA / "catch_rules.json"
DEFAULT_BOSS_PROTECTION = 30
# RealTimePetCatchInstance.GetRarityOrderByItemId, also ascending catchModulus.
CARDS = {
    1000001: "普通",
    1000002: "奇特",
    1000007: "精美",
    1000003: "珍贵",
    1000008: "出众",
    1000004: "闪耀",
    1000006: "卓然",
    1000005: "鎏光",
    1000009: "无瑕",
}
FLAWLESS = 1000009
RAINBOW = 1000091
SHINY = RARITIES.index("闪光")
MIMIC = 500602
NAMES = {**CARDS, RAINBOW: "幻彩"}
FAMILIES = {
    row["chain"][-1]: family_name(row["chain"][-1])
    for row in FORMS.values()
    if row["capture"] == "可捕捉" and row["chain"][-1] in FORMS
}


def family(pet):
    row = FORMS.get(pet)
    if row and row["capture"] == "可捕捉":
        return row["chain"][-1]


def target_name(key):
    return RARITIES[key[1]] + FAMILIES[key[0]]


def best_card(stock):
    """Highest available regular grade. Card IDs are not in grade order."""
    return next((k for k in reversed(CARDS) if stock.get(k, 0) > 0), None)


def protection_percent(value):
    if type(value) is not int or not 1 <= value <= 100:
        raise ValueError("捕捉 BOSS 最低保护血量应为 1% 至 100%")
    return value


class Rules(list):
    """Keep the global preference separate from editable, ordered rows."""

    def __init__(self, items=(), *, any_special=False, catch_boss=False, boss_protection=DEFAULT_BOSS_PROTECTION):
        super().__init__(items)
        self.any_special = any_special
        self.local = {}
        self.catch_boss = catch_boss
        self.boss_protection = protection_percent(boss_protection)


class ActiveRules(dict):
    """Carry the current setting alongside the per-species lookup."""

    def __init__(self, rules):
        super().__init__()
        self.catch_boss = getattr(rules, "catch_boss", False)
        self.boss_only = set()
        self.local_keys = frozenset()
        self.global_rows = None
        self.boss_protection = getattr(rules, "boss_protection", DEFAULT_BOSS_PROTECTION)


@dataclass(frozen=True)
class Rule:
    targets: tuple = ()
    cards: tuple = tuple(CARDS)
    rainbow: bool = False
    enabled: bool = False
    name: str = ""
    uid: str = field(default_factory=lambda: uuid4().hex, compare=False)

    def requires_rainbow(self, rarity):
        return self.rainbow and rarity == SHINY

    def card_for(self, rarity, stock):
        if self.requires_rainbow(rarity):
            return RAINBOW if stock.get(RAINBOW, 0) > 0 else None
        return next((k for k in CARDS if k in self.cards and stock.get(k, 0) > 0), None)

    def reason(self, stock, others=()):
        if not self.targets:
            return "请先选择要捕捉的种族和稀有度"
        if not stock:
            return "请连接游戏，等待 Lua 读取星结卡库存"
        for key in self.targets:
            if any(r.enabled and key in r.targets for r in others):
                return target_name(key) + "已在其他捕捉项中开启"
            # An empty rainbow slot is itself a valid pause condition.
            if self.requires_rainbow(key[1]) and stock.get(RAINBOW) == 0:
                continue
            if self.card_for(key[1], stock) is None:
                return target_name(key) + "没有可用的星结卡，请调整所选卡片"
        return ""


class FieldRule(Rule):
    """A rule for a live encounter along an existing sweep leg."""

    @classmethod
    def from_row(cls, row):
        return cls(row.targets, row.cards, row.rainbow, True, row.name, row.uid)


class SpecialRule(FieldRule):
    def card_for(self, rarity, stock):
        return best_card(stock)


# Use the same keys for split-group planning, catalogue checks and live actors.
SPECIAL = SpecialRule(enabled=True)
SPECIAL_TARGETS = {(pet, rarity): SPECIAL for pet in FAMILIES for rarity in range(1, len(RARITIES))}


def valid_ids(ids):
    return (isinstance(ids, list)
            and all(isinstance(v, str) and len(v) == 32 and not set(v) - set("0123456789abcdef") for v in ids)
            and len(set(ids)) == len(ids))


def for_task(rules, ids):
    """Resolve saved references without touching the global enabled flags."""
    if not ids:
        return rules
    if not valid_ids(ids):
        raise ValueError("任务捕捉规则编号无效")
    rows = {r.uid: r for r in rules}
    result = Rules(rules, any_special=rules.any_special, catch_boss=rules.catch_boss,
                   boss_protection=rules.boss_protection)
    for uid in ids:
        if uid not in rows:
            raise ValueError("任务引用的捕捉规则已删除或未导入，请重新选择「应用捕捉规则」")
        row = replace(rows[uid], enabled=True)
        if not row.targets:
            raise ValueError("所选捕捉规则尚未设置目标")
        for key in row.targets:
            if not row.requires_rainbow(key[1]) and not row.cards:
                raise ValueError(target_name(key) + "未选择常规卡")
            if key in result.local and result.local[key].uid != uid:
                raise ValueError(target_name(key) + "在本任务的多条规则中重复，请只选择一条")
            result.local[key] = row
    return result


def task_cards():
    return {"auto": False, "rainbow_families": [], "card": next(iter(CARDS)), "overrides": {}}


def valid_task_cards(config):
    return (
        isinstance(config, dict)
        and type(config.get("auto")) is bool
        and isinstance(config.get("rainbow_families", []), list)
        and all(type(p) is int and p in FORMS and FORMS[p]["chain"][-1] == p
                for p in config.get("rainbow_families", []))
        and type(config.get("card")) is int and config["card"] in NAMES
        and isinstance(config.get("overrides"), dict)
        and all(isinstance(p, str) and p.isdecimal() and int(p) in FORMS
                and type(card) is int and card in NAMES
                for p, card in config["overrides"].items())
    )


class StationRules(dict):
    """Match all non-normal rarities, but only inside the current station."""

    def __init__(self, config):
        if not valid_task_cards(config):
            raise ValueError("特殊奇波用卡配置无效")
        # SPECIAL itself also enables opportunistic catches outside the station.
        # A legacy task-wide flag does not identify any selected families.
        selected = set(config.get("rainbow_families", []))
        normal = Rule(enabled=True)
        shiny = Rule(enabled=True, rainbow=True)
        super().__init__({key: shiny if key[0] in selected and key[1] == SHINY else normal
                          for key in SPECIAL_TARGETS})
        self.config = config
        # Full-map navigation has its own card policy, independent of sweep filters.
        self.catch_boss = load().catch_boss

    def card_for_actor(self, pet, stock):
        if self.config["auto"]:
            return best_card(stock)
        card = self.config["overrides"].get(str(pet), self.config["card"])
        if card == RAINBOW:
            raise ValueError("旧任务选择了幻彩卡，请重新设置常规用卡。幻彩卡仅用于勾选的纯闪光目标。")
        return card if stock.get(card, 0) > 0 else None


def active(rules):
    result = ActiveRules(rules)
    for rule in rules:
        if rule.enabled:
            for key in rule.targets:
                if key in result:
                    raise ValueError(target_name(key) + "存在重复捕捉配置")
                result[key] = rule
    if getattr(rules, "any_special", False):
        # Build the independent global policy before overlaying task cards.
        overrides = {key: FieldRule.from_row(row)
                     for key, row in result.items() if key in SPECIAL_TARGETS
                     and row.requires_rainbow(key[1])}
        result.update(SPECIAL_TARGETS)
        result.update(overrides)
    local = getattr(rules, "local", {})
    if local:
        result.local_keys = frozenset(local)
        result.global_rows = dict(result)
        for key, row in local.items():
            result[key] = FieldRule.from_row(row) if isinstance(result.get(key), FieldRule) else row
    return result


def global_rows(options):
    """Rules that apply without proof of membership in the scheduled sweep."""
    base = getattr(options, "global_rows", None)
    return options if base is None else base


def route_options(rules):
    """Only independent global field rules may interrupt a travel leg."""
    return {key: row for key, row in global_rows(active(rules)).items() if isinstance(row, FieldRule)}


def mimic_options(rules):
    """Only explicitly selected rarities switch a chest from combat to capture."""
    keys = {key for row in rules if row.enabled for key in row.targets if key[0] == MIMIC}
    keys.update(key for key in getattr(rules, "local", {}) if key[0] == MIMIC)
    if not keys:
        return {}
    options = active(rules)
    return {key: options[key] for key in keys}


def for_station(rules, spot):
    from region_bosses import boss_site
    from model import RARITIES

    options = active(rules)
    if not boss_site(spot):
        return options
    target = family(spot.pet)
    if not options.catch_boss or target is None:
        return ActiveRules(rules)
    # Only fill gaps for this particular boss. Never widen the ordinary rules.
    for rarity in range(len(RARITIES)):
        key = target, rarity
        if key not in options:
            options[key] = Rule(enabled=True)
            options.boss_only.add(key)
    return options


def load(path=FILE):
    if not path.exists():
        return Rules()
    try:
        obj = json.loads(path.read_text("utf8"))
        if obj["version"] != 1 or not isinstance(obj["rules"], list):
            raise ValueError
        any_special = obj.get("any_special", False)
        catch_boss = obj.get("catch_boss", False)
        if type(any_special) is not bool or type(catch_boss) is not bool:
            raise ValueError
        result = Rules(any_special=any_special, catch_boss=catch_boss,
                       boss_protection=obj.get("boss_protection", DEFAULT_BOSS_PROTECTION))
        for index, item in enumerate(obj["rules"]):
            uid = item.get("uid")
            if uid is None:
                # Pre-ID files may be opened simultaneously by the editor
                # and scheduler. Both must resolve the same row before a save.
                uid = uuid5(NAMESPACE_URL, f"kibo-rule/{index}/" + json.dumps(item, sort_keys=True)).hex
            rule = Rule(
                tuple(tuple(v) for v in item["targets"]),
                tuple(item["cards"]),
                item["rainbow"],
                item["enabled"],
                item.get("name", ""),
                uid,
            )
            if (
                type(rule.enabled) is not bool
                or not isinstance(rule.name, str)
                or type(rule.rainbow) is not bool
                or any(type(k) is not int or k not in CARDS for k in rule.cards)
                or any(
                    type(p) is not int
                    or p not in FAMILIES
                    or type(r) is not int
                    or r not in range(len(RARITIES))
                    for p, r in rule.targets
                )
                or (rule.enabled and not rule.targets)
            ):
                raise ValueError
            result.append(rule)
        if not valid_ids([r.uid for r in result]):
            raise ValueError
        active(result)
        return result
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("捕捉配置无效，请检查 catch_rules.json") from exc


def save(rules, path=FILE, *, any_special=None, boss_protection=None, catch_boss=None):
    if not valid_ids([row.uid for row in rules]):
        raise ValueError("捕捉规则编号重复或无效")
    if catch_boss is None:
        catch_boss = getattr(rules, "catch_boss", False)
    if type(catch_boss) is not bool:
        raise ValueError("BOSS 捕捉设置无效")
    if boss_protection is None:
        boss_protection = getattr(rules, "boss_protection", DEFAULT_BOSS_PROTECTION)
    if any_special is None:
        any_special = getattr(rules, "any_special", False)
    if type(any_special) is not bool:
        raise ValueError("全局捕捉设置无效")
    active(rules)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        json.dumps(
            {"version": 1, "any_special": any_special, "catch_boss": catch_boss,
             "boss_protection": protection_percent(boss_protection),
             "rules": [asdict(r) for r in rules]},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf8",
    )
    tmp.replace(path)
