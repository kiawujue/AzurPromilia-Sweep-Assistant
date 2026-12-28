"""Home settings, read-only inventory and production planning for the scheduler."""

import json
import time
from itertools import combinations
from pathlib import Path

from PySide6.QtCore import QIODevice, QSaveFile, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QDoubleSpinBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

import home_cooking as cook
import home_dining as dining
import home_eggs as eggs
import home_farm as farm
import home_mill as mill
from home_inventory import (
    Inventory,
    ProductionReview,
    SnapshotReader,
    material_reserve,
    spendable,
    stock_text,
)
from home_items import INDEX, Field, ItemCard, ItemTable, MaterialCard, StartAmount
from home_sample import PRODUCT_STATS, QUEUE_SNAPSHOT, RECIPES, STOCK
from theme import ASSETS, ComboBox, icon
from userdata import DATA

# Group, glyph, building tiers in preferred order. Numbers match the game list.
GROUPS = {
    "工艺": ("tools", {1: ("工作台", [1, 19]), 20: ("工作室", [21])}),
    "烹饪": ("pot", {9: ("烹饪锅", [5, 20]), 24: ("料理铺", [27])}),
    "制革": ("book", {6: ("制革台", [16, 24]), 18: ("制革铺", [25])}),
    "熔炼": ("fire", {4: ("熔炉", [9, 18]), 17: ("熔炼铺", [28])}),
    "纺织": ("link", {5: ("纺车", [15, 23]), 19: ("纺织铺", [29])}),
    "磨坊": ("repeat", {14: ("磨坊", [14])}),
    "元素石炉": ("star", {7: ("元素石炉", [12])}),
    "炼金": ("target", {30: ("炼金台", [6])}),
    "共鸣": ("compass", {8: ("共鸣石台", [4])}),
    "孵蛋": ("egg", {0: ("孵化桩", [11, 22, 30])}),
    "耕作小屋": ("leaf", {-1: ("耕作小屋", [0])}),
    "奇波餐桌": ("pot", {}),
}
PRODUCTS = {r[0]: r for r in RECIPES}
TIER_GROUP = {tier: name for name, (_, tiers) in GROUPS.items() for tier in tiers}
PRODUCT_GROUP = {pid: TIER_GROUP[row[2][0]] for pid, row in PRODUCTS.items()}


def group_enabled(cfg, group):
    if group == "耕作小屋":
        return 0 in cfg.get("buildings", [])
    if group == "奇波餐桌":
        return cfg.get("dining", {}).get("enabled", False)
    return group not in cfg.get("disabled_groups", [])


def active_config(cfg):
    """Filter the execution plan without destroying any saved selections."""
    result = dict(cfg)
    result["priority"] = [
        pid for pid in cfg["priority"] if group_enabled(cfg, PRODUCT_GROUP[pid])
    ]
    if not group_enabled(cfg, "磨坊"):
        result.update(mill=[], wait_mill=False)
    if not group_enabled(cfg, "孵蛋"):
        result["eggs"] = {}
    if not group_enabled(cfg, "烹饪"):
        result["dining"] = dict(cfg.get("dining", {}), bake=False)
    return result


SAMPLE = Inventory(
    {**STOCK, **{r[1]: PRODUCT_STATS[r[0]][3] for r in RECIPES}},
    [*QUEUE_SNAPSHOT, (11, 9, 710021, 1, 0), (11, 10, 710021, 0, 1)],
    {
        n: name
        for _, group in GROUPS.values()
        for name, nums in group.values()
        for n in nums
    },
    limits={PRODUCTS[p][1]: 23000 for p in range(160002, 160011)},
)


def balance_floor(cfg, pid):
    rule = cfg.get("particle_balance", {}).get(str(pid), {})
    if rule.get("enabled"):
        return rule.get("floor", 0)
    return None


def balanced_batch(options, available, floor, cap, gates=None):
    """Simulate spending one conversion at a time. Only one source fits in a slot."""
    stock = {name: available.get(name, 0) for name in options}
    floors = {
        name: max(floor, material_reserve(gates or {}, name, cost))
        for name, cost in options.items()
    }
    first, count = None, 0
    for _ in range(cap):
        eligible = (
            name for name, cost in options.items() if stock[name] - cost >= floors[name]
        )
        name = max(eligible, key=lambda k: (stock[k], -options[k]), default=None)
        if name is None:
            break
        if first is None:
            first = name
        count += int(first == name)
        stock[name] -= options[name]
    return first, count


def allowed_materials(pid, cfg):
    options = alternatives(pid)
    default = [] if furnace(pid) else list(options)
    return [
        k for k in cfg.get("material_order", {}).get(str(pid), default) if k in options
    ]


def capacity(product, cfg=None, inventory=SAMPLE, cycle=None):
    pid = product[0]
    stock = inventory.total
    if pid in cook.BASE:
        if cfg and cfg.get("wait_mill") and group_enabled(cfg, "磨坊"):
            stock = mill.projected_stock(cfg, inventory, cycle or mill.Cycle())
        return cook.servings(pid, cfg or defaults(), stock)
    gates = (cfg or {}).get("material_limits", {}).get(str(pid), {})
    limits = [
        spendable(stock, gates, name, qty) // qty for name, qty in product[6].items()
    ]
    choices = alternatives(pid)
    if choices:
        allowed = choices.keys()
        floor = balance_floor(cfg or {}, pid)
        if floor is None:
            allowed = allowed_materials(pid, cfg or {})
        amounts = [
            max(0, stock[k] - max(floor or 0, material_reserve(gates, k, choices[k])))
            // choices[k]
            for k in allowed
        ]
        count = sum(amounts)
        if pid == 1600023:
            # Each batch consumes two distinct types.
            count = min(count // 2, count - max(amounts, default=0))
        limits.append(count)
    return min(limits) * product[4] if limits else None


def furnace(pid):
    return 7 in PRODUCTS[pid][2]


def furnace_order(cfg, inventory):
    return sorted(
        (p for p in cfg["priority"] if furnace(p)),
        key=lambda p: (inventory.total[PRODUCTS[p][1]], p),
    )


def production_order(cfg, inventory):
    # Only reorder furnace recipes relative to one another.
    ranked = iter(furnace_order(cfg, inventory))
    for p in cfg["priority"]:
        yield next(ranked) if furnace(p) else p


def requires_max_button(pid):
    return furnace(pid) or PRODUCT_GROUP[pid] == "共鸣" or pid == mill.SALT


def stock_limit(cfg, pid):
    if pid in mill.BASE:
        return mill.stock_limit(cfg, mill.BASE[pid])
    owner = cfg.get("dish_targets", {}).get(str(cook.BASE.get(pid)), pid)
    return cfg.get("below", {}).get(str(owner), 0)


def product_stock(cfg, inventory, pid):
    variants = mill.VARIANTS[mill.BASE[pid]] if pid in mill.BASE else cook.targets(pid, cfg)
    return sum(inventory.total[PRODUCTS[p][1]] + inventory.in_progress[PRODUCTS[p][1]]
               for p in variants)


def defaults():
    return {
        "master": False,
        "orders": False,
        "buildings": [],
        "priority": [],
        "thresholds": {},
    }


RARITIES = {r[1]: PRODUCT_STATS[r[0]][2] for r in RECIPES}
PARTICLES = {pid: PRODUCTS[pid][1] for pid in range(160002, 160011)}


def alternatives(pid):
    if pid == 301002:
        return {"软木": 1, "硬木": 1}
    if pid in (1600022, 1600023):
        return dict.fromkeys(
            (
                "曼德龙草",
                "水霖花",
                "余烬菇",
                "空之莲",
                "霜狼茅",
                "震雷果",
                "喵须草",
                "夜明菇",
                "薰影草",
            ),
            5,
        )
    # Material groups 8-16 convert a different element. Group 20 accepts any.
    if pid in PARTICLES:
        normal, rare = (10, 3) if pid >= 160009 else (3, 1)
        return {
            name: rare if src >= 160009 else normal
            for src, name in PARTICLES.items()
            if src != pid
        }
    if pid in (303001, 303002, 303003, 303004):
        return dict.fromkeys(PARTICLES.values(), 1)
    return {}


def station_groups(inventory, tiers):
    # Use the same eligible buildings and low-to-high preference in UI and dispatch.
    return {
        name: inventory.buildings[name]
        for _, group in GROUPS.values()
        for tier, (name, _) in group.items()
        if tier in tiers and inventory.buildings.get(name)
    }


def slot_summary(inv, numbers):
    now = sum(inv.free_slots(n) for n in numbers)
    after = sum(inv.free_slots(n, after_collection=True) for n in numbers)
    done = sum(inv.slots.get(n, (0, 0))[1] for n in numbers)
    working = sum(inv.states[n][1] + inv.states[n][3] for n in numbers)
    paused = sum(inv.states[n][2] for n in numbers)
    unknown = (
        sum(inv.slots.get(n, (0, 0))[0] for n in numbers) - done - working - paused
    )
    parts = [f"当前空位 {now} 格", f"工作中 {working} 格", f"待收获 {done} 格"]
    if paused:
        parts.append(f"暂停 {paused} 格")
    if unknown:
        parts.append(f"状态待确认 {unknown} 格")
    text = " · ".join(parts)
    if after > now:
        text += f"\n收获后预计空位 {after} 格"
    return text


def dispatch(
    cfg,
    mixes=None,
    inventory=SAMPLE,
    remaining_stock=None,
    *,
    cycle=None,
    balances=None,
    assignments=None,
    batches=None,
    excluded=(),
):
    """Preview one MAX batch per enabled rule from confirmed stock and slots, reserving shared inputs."""
    if cycle is None:
        cycle = mill.Cycle()
        cycle.update(cfg, inventory)
    available = inventory.bag.copy()
    free = {}
    for nums in inventory.buildings.values():
        for no in nums:
            free[no] = inventory.free_slots(no)
    result = {}
    planned = {}
    for pid in (
        p
        for owner in production_order(cfg, inventory)
        for p in cook.targets(owner, cfg)
    ):
        if pid in excluded:
            continue
        prod = PRODUCTS[pid]
        _, _, tiers, _cap, output, _, costs = prod
        cap = PRODUCT_STATS[pid][0]
        if 24 in tiers and cycle.waiting:
            result[pid] = "等待磨坊出料"
            continue
        if pid in PARTICLES:
            name = PARTICLES[pid]
            cap = min(cap, inventory.room(name))
            if not inventory.limits.get(name):
                result[pid] = "未读到上限，暂停制作"
                continue
            if not cap:
                result[pid] = "已达 90% 停做线"
                continue
        below = stock_limit(cfg, pid)
        family = cook.BASE.get(pid, pid)
        if below and product_stock(cfg, inventory, pid) + planned.get(family, 0) >= below:
            result[pid] = f"库存未低于 {below:,}"
            continue
        if pid in cook.BASE:
            grades = cook.selected_mix(pid, cfg, available)
            if mixes is not None:
                mixes[pid] = grades
            if cook.probability(pid, grades) * 100 < cook.minimum(pid, cfg):
                result[pid] = "目标品质概率不足"
                continue
            costs = cook.ingredients(pid, grades)
        gates = cfg.get("material_limits", {}).get(str(pid), {})
        if any(
            material_reserve(gates, k, q) and spendable(available, gates, k, q) < q
            for k, q in costs.items()
        ):
            result[pid] = "材料未达门槛"
            continue
        options = alternatives(pid)
        selected = ""
        if options and 7 in tiers:
            floor = balance_floor(cfg, pid)
            if floor is not None:
                for mat, qty in costs.items():
                    cap = min(cap, spendable(available, gates, mat, qty) // qty)
                if cap == 0:
                    result[pid] = "材料不足"
                    continue
                selected, cap = balanced_batch(options, available, floor, cap, gates)
                if not selected:
                    result[pid] = "底线以上的微粒不足一份"
                    continue
            else:
                preference = cfg.get("material_order", {}).get(str(pid), [])
                if not preference:
                    result[pid] = "请勾选可用微粒"
                    continue
                selected = next(
                    (
                        mat
                        for mat in preference
                        if mat in options
                        and spendable(available, gates, mat, options[mat])
                        >= options[mat]
                    ),
                    None,
                )
                if not selected:
                    result[pid] = "已选微粒未达条件"
                    continue
            costs = {**costs, selected: options[selected]}
        elif options:
            eligible = [
                name
                for name in allowed_materials(pid, cfg)
                if spendable(available, gates, name, options[name]) >= options[name]
            ]
            need = 2 if pid == 1600023 else 1
            if len(eligible) < need:
                result[pid] = (
                    f"请至少勾选 {need} 种材料"
                    if len(allowed_materials(pid, cfg)) < need
                    else "已选材料未达门槛"
                )
                continue
            chosen = max(
                combinations(eligible, need),
                key=lambda group: min(
                    spendable(available, gates, name, options[name]) // options[name]
                    for name in group
                ),
            )
            costs = {**costs, **{name: options[name] for name in chosen}}
        elif not costs or prod[5]:
            result[pid] = "待核材料"
            continue
        count = min(
            cap,
            *(spendable(available, gates, k, v) // v for k, v in costs.items()),
        )
        if count * output < cook.start_count(pid, cfg):
            result[pid] = "材料不足"
            continue
        stations = station_groups(inventory, tiers)
        targets = [n for numbers in stations.values() for n in numbers]
        target = next((n for n in targets if free[n] > 0), None)
        if target is None:
            result[pid] = "等待空位" if targets else "无可用建筑"
            continue
        if assignments is not None:
            assignments[pid] = target
        if batches is not None:
            batches[pid] = (target, count, dict(costs))
        result[pid] = f"#{target:02}  × {count * output}"
        if options and not furnace(pid):
            result[pid] += " · " + "、".join(chosen)
        if selected:
            result[pid] += f" · {selected}"
            if balances is not None and floor is not None:
                balances[pid] = (
                    selected,
                    available[selected],
                    count * options[selected],
                )
        free[target] -= 1
        planned[family] = planned.get(family, 0) + count * output
        for name, num in costs.items():
            available[name] -= count * num
    if remaining_stock is not None:
        remaining_stock.update(available)
    return result


def label(text, role=""):
    w = QLabel(text)
    w.setObjectName(role)
    return w


def line(parent):
    box = QHBoxLayout()
    box.setSpacing(9)
    parent.addLayout(box)
    return box


def card(parent, stretch=0):
    frame = QFrame()
    frame.setObjectName("card")
    parent.addWidget(frame, stretch)
    box = QVBoxLayout(frame)
    box.setContentsMargins(15, 13, 15, 13)
    box.setSpacing(10)
    return box


def check(parent, title, value, callback):
    w = QCheckBox(title)
    w.setCursor(Qt.PointingHandCursor)
    w.setChecked(value)
    w.clicked.connect(callback)
    parent.addWidget(w)
    return w


def scroll(parent):
    area = QScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    body = QWidget()
    area.setWidget(body)
    parent.addWidget(area, 1)
    layout = QVBoxLayout(body)
    layout.setContentsMargins(0, 0, 5, 0)
    layout.setSpacing(8)
    return layout


def clear(layout):
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()
        elif item.layout():
            clear(item.layout())


CSS = """
QScrollArea, QScrollArea > QWidget > QWidget {background:transparent;}
QFrame#slotInfo {background:#f2f7fd;border-radius:7px;}
QLabel#muted {color:#637c96;font-size:12px;}
QLabel#strong {font-size:15px;font-weight:bold;color:#173b66;}
QLabel#tag {background:#fff1d8;color:#915611;border-radius:6px;padding:4px 8px;}
QLabel#blue {color:#2061c1;font-weight:bold;}
QLabel#green {color:#087c65;font-weight:bold;}
QPushButton#group {text-align:left;padding:9px 8px;color:#345779;background:white;font-size:14px;}
QPushButton#group:hover {background:#f3f8ff;}
QPushButton#group:checked {background:#e7f1ff;color:#155bc1;border:1px solid #c6dfff;}
QCheckBox#master {font-size:16px;font-weight:bold;}
QCheckBox#master::indicator {width:19px;height:19px;}
QFrame#station {background:#f4f8fe;border:1px solid #dfeaf8;border-radius:9px;}
QFrame#station QCheckBox {font-weight:bold;}
QTableWidget {border:none;background:white;outline:0;selection-background-color:#e5f0ff;
 selection-color:#164d98;gridline-color:transparent;alternate-background-color:#f7faff;}
QTableWidget::item {border:0;padding:0 2px;}
QTableWidget::item:selected {background:#e3efff;color:#164d98;}
QTableWidget::indicator {width:14px;height:14px;background:white;border:1px solid #acc3df;border-radius:4px;}
QTableWidget::indicator:checked {background:#2462ce;border-color:#2462ce;image:url("@assets/check.svg");}
QHeaderView::section {background:#f0f5fc;border:0;color:#55708f;font-size:12px;padding:7px 0;}
QPushButton#grade {padding:6px 1px;border-radius:6px;font-size:12px;}
QPushButton#grade:checked {background:#2164c6;color:white;}
QLabel#dishOdds {background:#ebf7f2;color:#116851;border-radius:8px;padding:8px;font-weight:bold;}
QPushButton#mini {padding:5px 7px;}
""".replace("@assets", ASSETS.as_posix())


class HomePage(QWidget):
    def __init__(self, path=None, session=None):
        super().__init__()
        self.session = session
        self.inventory = SAMPLE
        self.mill_cycle = mill.Cycle()
        self.review = ProductionReview()
        self.paused = ""
        self.reader = None
        self.read_timer = QTimer(self, interval=120)
        self.read_timer.timeout.connect(self.poll_snapshot)
        self.path = Path(path or DATA / "home_preview.json")
        self.rotation = farm.Rotation(self.path.parent / "home_farm_daily")
        self.day_timer = QTimer(self, interval=2000)
        self.day_timer.timeout.connect(self.check_farm_day)
        self.day_timer.start()
        self.cfg = defaults()
        error = False
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text("utf8"))
                if not all(isinstance(data[k], type(v)) for k, v in self.cfg.items()):
                    raise ValueError
                data.pop("tiers", None)
                if not isinstance(data.get("ranks", {}), dict):
                    raise TypeError
                data["buildings"] = [n for n in data["buildings"] if n == 0]
                data["priority"] = list(
                    dict.fromkeys(x for x in data["priority"] if x in PRODUCTS)
                )
                limits = data.get("material_limits", {})
                if not isinstance(limits, dict) or any(
                    not isinstance(g, dict)
                    or any(
                        type(x) is not int or not 0 <= x <= 999999999
                        for x in g.values()
                    )
                    for g in limits.values()
                ):
                    raise TypeError
                orders = data.get("material_order", {})
                if not isinstance(orders, dict) or any(
                    not isinstance(items, list) for items in orders.values()
                ):
                    raise TypeError
                data["material_order"] = {
                    str(pid): list(
                        dict.fromkeys(
                            mat for mat in orders[str(pid)] if mat in alternatives(pid)
                        )
                    )
                    for pid in PRODUCTS
                    if str(pid) in orders and alternatives(pid)
                }
                recipes = data.get("cooking", {})
                if not isinstance(recipes, dict) or any(
                    not isinstance(v, dict) for v in recipes.values()
                ):
                    raise TypeError
                if data.get("inclusive_limits") is not True:
                    for saved in limits.values():
                        for mat, value in saved.items():
                            saved[mat] = min(999999999, value + 1)
                rules = data.get("particle_balance", {})
                if not isinstance(rules, dict):
                    rules = {}
                data["particle_balance"] = {
                    k: v
                    for k, v in rules.items()
                    if isinstance(v, dict)
                    and type(v.get("enabled")) is bool
                    and type(v.get("floor")) is int
                    and 0 <= v["floor"] <= 999999999
                }
                dispatch(data)
                self.cfg = data
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                error = True
        # Previous ranking was generated for every item. Only explicit ranks carry over.
        self.cfg["wait_mill"] = self.cfg.get("wait_mill") is not False
        self.cfg["eggs"] = eggs.settings(self.cfg.get("eggs"))
        self.cfg["dining"] = dining.settings(self.cfg.get("dining"))
        disabled = self.cfg.get("disabled_groups", [])
        self.cfg["disabled_groups"] = [
            k
            for k in GROUPS
            if isinstance(disabled, list)
            and k in disabled
            and k not in ("耕作小屋", "奇波餐桌")
        ]
        self.egg_ranks = {int(k): v for k, v in self.cfg["eggs"]["ranks"].items()}
        self.cfg["farm"] = farm.settings(self.cfg.get("farm"))
        below = self.cfg.get("below", {})
        self.cfg["below"] = {
            str(p): below[str(p)]
            for p in PRODUCTS
            if isinstance(below, dict)
            and type(below.get(str(p))) is int
            and 0 <= below[str(p)] <= 999999999
        }
        self.cfg.pop("ranking", None)
        self.cfg.pop("sweep", None)
        self.cfg.pop("daily", None)
        self.cfg["inclusive_limits"] = True
        self.cfg.setdefault("particle_balance", {})
        self.cfg.setdefault("material_limits", {})
        orders = self.cfg.setdefault("material_order", {})
        for pid in PRODUCTS:
            if not furnace(pid) and alternatives(pid):
                orders.setdefault(str(pid), list(alternatives(pid)))
        self.cfg.setdefault("cooking", {})
        mill.migrate(self.cfg)
        cook.group_dishes(self.cfg, self.inventory.bag)
        self.mixes = {}
        self.ranks = {}
        for pid in PRODUCTS:
            rank = self.cfg.get("ranks", {}).get(str(pid))
            if (
                cook.is_visible(pid, self.cfg)
                and not furnace(pid)
                and type(rank) is int
                and 1 <= rank <= len(PRODUCTS)
                and rank not in self.local_ranks(pid)
            ):
                self.ranks[pid] = rank
        if (
            not self.cfg.get("local_ranks")
            and len({PRODUCT_GROUP[p] for p in self.ranks}) > 1
        ):
            # Preserve relative order when splitting an old global sequence.
            for group in GROUPS:
                members = [p for p in self.ranks if PRODUCT_GROUP[p] == group]
                for rank, p in enumerate(sorted(members, key=self.ranks.get), 1):
                    self.ranks[p] = rank
        self.cfg["local_ranks"] = True
        self.dining_sort = (1, False)
        self.sort_col = 1
        self.desc = False
        self.sync_priority()
        self.setStyleSheet(CSS)
        self.group = "工艺"
        self.pid = None
        self.updating = False
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)
        bar = card(root)
        head = line(bar)
        self.master = check(
            head, "家园自动化", self.cfg["master"], lambda v: self.option("master", v)
        )
        self.master.setObjectName("master")
        head.addWidget(label("扫荡 · 挂机", "tag"))
        head.addStretch()
        head.addWidget(label("挂机检测间隔", "hint"))
        self.idle_interval = Field()
        self.idle_interval.setAccessibleName("挂机家园检测间隔")
        self.idle_interval.setRange(5, 3600)
        self.idle_interval.setSuffix(" 秒")
        self.idle_interval.setKeyboardTracking(False)
        interval = self.cfg.get("idle_seconds", 60)
        self.idle_interval.setValue(interval if type(interval) is int else 60)
        self.cfg["idle_seconds"] = self.idle_interval.value()
        self.idle_interval.valueChanged.connect(
            lambda n: self.option("idle_seconds", n)
        )
        self.idle_interval.setToolTip(
            "每次返回暂停菜单后开始计时。默认 60 秒，测试可调至 5 秒。"
        )
        head.addWidget(self.idle_interval)
        head.addSpacing(12)
        self.orders = check(
            head, "自动提交订单", self.cfg["orders"], lambda v: self.option("orders", v)
        )
        self.orders.setToolTip(
            "订单缺口优先补产。含闪硝矿或苍火黄矿的订单自动刷新，次数用尽后跳过。"
        )
        note = line(bar)
        self.state = label("", "hint")
        note.addWidget(self.state)
        note.addStretch()
        self.order_note = label("", "blue")
        note.addWidget(self.order_note)
        body = line(root)
        root.setStretch(1, 1)
        left = card(body)
        left.parentWidget().setFixedWidth(192)
        left.addWidget(label("建筑分类", "sub"))
        self.nav = QButtonGroup(self)
        choices = scroll(left)
        choices.setSpacing(3)
        self.tabs = {}
        self.group_switches = {}
        for name, (glyph, _) in GROUPS.items():
            btn = QPushButton(icon(glyph), name)
            btn.setObjectName("group")
            btn.setCheckable(True)
            btn.setCursor(Qt.PointingHandCursor)
            self.nav.addButton(btn)
            self.tabs[name] = btn
            btn.clicked.connect(lambda _, key=name: self.choose(key))
            row = line(choices)
            row.setSpacing(3)
            row.addWidget(btn, 1)
            toggle = check(
                row,
                "",
                group_enabled(self.cfg, name),
                lambda enabled, key=name: self.toggle_group(key, enabled),
            )
            toggle.setAccessibleName(name + "自动化")
            toggle.setToolTip(f"开启或暂停{name}自动化，保留原有选择和优先级")
            self.group_switches[name] = toggle
        choices.addStretch()
        self.summary = label("", "muted")
        left.addWidget(self.summary)
        center = card(body, 1)
        title = line(center)
        self.title = label("", "sub")
        title.addWidget(self.title)
        title.addStretch()
        self.source = label("12 月 25 日快照 · 非实时", "muted")
        title.addWidget(self.source)
        self.refresh = QPushButton(icon("refresh"), "复核库存与空位")
        self.refresh.setToolTip(
            "在游戏内一键收获后点击。总开关开启时，本页持续监测完工，收获后自动重算。"
        )
        self.refresh.setObjectName("mini")
        self.refresh.clicked.connect(self.refresh_inventory)
        title.addWidget(self.refresh)
        self.stations = line(center)
        tools = line(center)
        self.search = QLineEdit()
        self.search.setClearButtonEnabled(True)
        self.search.setPlaceholderText("搜索制品或材料")
        self.search.textChanged.connect(self.fill)
        tools.addWidget(self.search, 1)
        self.mill_start_label = label("统一起做", "strong")
        self.mill_start = StartAmount()
        self.mill_start.setAccessibleName("磨坊全局起做")
        self.mill_start.setRange(1, mill.MAX_BATCH)
        self.mill_start.setFixedWidth(76)
        self.mill_start.setAlignment(Qt.AlignCenter)
        self.mill_start.setButtonSymbols(QSpinBox.NoButtons)
        self.mill_start.setKeyboardTracking(False)
        self.mill_start.setValue(mill.minimum(self.cfg))
        self.mill_start.setToolTip(
            "修改后统一设置全部加工品的起做份数。可在表格逐项调整。"
        )
        self.mill_start.valueChanged.connect(self.change_mill_start)
        tools.addWidget(self.mill_start_label)
        tools.addWidget(self.mill_start)
        self.mill_below_label = label("低于起做", "strong")
        self.mill_below = Field()
        self.mill_below.setAccessibleName("磨坊全局低于起做")
        self.mill_below.setRange(0, 999999999)
        self.mill_below.setSpecialValueText("不限")
        self.mill_below.setButtonSymbols(QSpinBox.NoButtons)
        self.mill_below.setAlignment(Qt.AlignCenter)
        self.mill_below.setFixedWidth(88)
        self.mill_below.setKeyboardTracking(False)
        self.mill_below.setValue(self.cfg["mill_below"])
        self.mill_below.setToolTip("修改后统一设置全部加工品的库存条件。可在表格逐项调整，0 表示不限。")
        self.mill_below.valueChanged.connect(self.change_mill_below)
        tools.addWidget(self.mill_below_label)
        tools.addWidget(self.mill_below)
        self.farm_hours_label = label("目标时长", "strong")
        self.farm_hours = QDoubleSpinBox()
        self.farm_hours.setAccessibleName("耕作小屋目标耕种时长")
        self.farm_hours.setRange(0, farm.MAX_HOURS)
        self.farm_hours.setDecimals(1)
        self.farm_hours.setSingleStep(0.5)
        self.farm_hours.setSuffix(" 小时")
        self.farm_hours.setSpecialValueText("自动")
        self.farm_hours.setKeyboardTracking(False)
        self.farm_hours.setFixedWidth(116)
        self.farm_hours.setValue(self.cfg["farm"]["hours"])
        self.farm_hours.setToolTip(
            "填 0 按田数自动分批。设定时长后，含返种的预计余量低于目标一半时补到目标。"
            "派派和红茄始终全部存入，可能超过目标。")
        self.farm_hours.valueChanged.connect(self.change_farm_hours)
        tools.addWidget(self.farm_hours_label)
        tools.addWidget(self.farm_hours)
        self.farm_below_label = label("补种触发线", "strong")
        self.farm_below = StartAmount()
        self.farm_below.setAccessibleName("耕作小屋补种门槛")
        self.farm_below.setRange(0, farm.MAX_BELOW)
        self.farm_below.setSpecialValueText("自动 · 半批")
        self.farm_below.setSuffix(" 粒")
        self.farm_below.setFixedWidth(132)
        self.farm_below.setAlignment(Qt.AlignCenter)
        self.farm_below.setButtonSymbols(QSpinBox.NoButtons)
        self.farm_below.setKeyboardTracking(False)
        self.farm_below.setValue(self.cfg["farm"]["below"])
        self.farm_below.setToolTip(
            "填 0 时，剩余不足半批才补量。每批默认按可用田数分配，正数为触发粒数，超过田数时也作为每批粒数。"
            "设定时长后改按剩余时长触发。"
        )
        self.farm_below.valueChanged.connect(self.change_farm_below)
        tools.addWidget(self.farm_below_label)
        tools.addWidget(self.farm_below)
        self.farm_below.setEnabled(not self.farm_hours.value())
        self.only = check(tools, "仅已选", False, self.fill)
        self.all_groups = check(tools, "跨类查看", False, self.fill)
        self.all_groups.setToolTip("显示所有分类已勾选的制品，统一调整优先顺序")
        self.table = ItemTable()
        size = self.cfg.get("card_size", 62)
        if isinstance(size, int) and 38 <= size <= 118:
            self.table.card_size = size
        self.table.zoomed.connect(self.remember_size)
        self.table.moved.connect(self.drag_rows)
        header = self.table.horizontalHeader()
        header.setSectionsClickable(True)
        header.sectionClicked.connect(self.sort_by)
        self.item_card = ItemCard(self.table)
        self.standard = self.table.itemDelegate()
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(40)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setFocusPolicy(Qt.StrongFocus)
        self.table.currentCellChanged.connect(self.select)
        self.table.itemChanged.connect(self.toggle_product)
        center.addWidget(self.table, 1)
        self.egg_title = label("背包明细", "strong")
        center.addWidget(self.egg_title)
        self.egg_list = QTableWidget(0, 4)
        self.egg_list.verticalHeader().hide()
        self.egg_list.setShowGrid(False)
        self.egg_list.setAlternatingRowColors(True)
        self.egg_list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.egg_list.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.egg_list.setHorizontalHeaderLabels(["品质", "奇波蛋", "词条", "安排"])
        self.egg_list.setColumnWidth(0, 55)
        self.egg_list.setColumnWidth(3, 110)
        for col in (1, 2):
            self.egg_list.horizontalHeader().setSectionResizeMode(
                col, QHeaderView.Stretch
            )
        center.addWidget(self.egg_list, 2)
        self.legend = label("", "muted")
        self.legend.setWordWrap(True)
        center.addWidget(self.legend)
        right = card(body)
        right.parentWidget().setFixedWidth(292)
        self.side_title = label("制作规则", "sub")
        right.addWidget(self.side_title)
        self.detail = scroll(right)
        self.detail_scroll = right.itemAt(right.count() - 1).widget()
        footer = line(root)
        self.feedback = label(
            "配置读取失败，已展示示例"
            if error
            else (
                "已载入配置 · 修改后自动保存"
                if self.path.exists()
                else "修改后自动保存到本机"
            ),
            "summary",
        )
        footer.addWidget(self.feedback)
        footer.addStretch()
        self.choose(self.group)

    def refresh_inventory(self):
        if self.reader:
            self.stop_reader()
        self.paused = "等待复核"
        self.source.setText("旧快照 · 未复核")
        self.fill()
        if not self.session or not self.session.owned:
            self.feedback.setText("请先连接游戏，再刷新背包和待收库存")
            return
        try:
            self.reader = SnapshotReader(self.session.root)
        except OSError as error:
            self.feedback.setText(f"无法加载库存读取器 · {error.strerror}")
            return
        self.source.setText("旧快照 · 复核中")
        self.read_deadline = time.monotonic() + 10
        self.refresh.setEnabled(False)
        self.feedback.setText("正在复核背包与空位，请等待数据稳定…")
        self.read_timer.start()

    def stop_reader(self):
        self.read_timer.stop()
        if self.reader and self.source.text().endswith("监测中"):
            self.source.setText(self.source.text().replace("监测中", "游戏快照"))
        if self.reader and self.paused == "等待复核":
            self.source.setText("旧快照 · 未复核")
        if self.reader:
            try:
                self.reader.close()
            except OSError:
                self.feedback.setText("读取器清理失败，请检查 AzurLua 目录")
            self.reader = None
        self.refresh.setEnabled(True)

    def poll_snapshot(self):
        try:
            snapshot = self.reader.read()
            if (
                snapshot is None
                and time.monotonic() < self.read_deadline
                and self.session
                and self.session.owned
            ):
                return
            if not snapshot or not self.session or not self.session.owned:
                raise ValueError
            self.read_deadline = time.monotonic() + 10
            monitoring = self.cfg["master"] and self.isVisible()
            if (
                monitoring
                and self.refresh.isEnabled()
                and snapshot.sample_key == self.inventory.sample_key
            ):
                return
            if self.inventory is SAMPLE:
                self.mill_cycle = mill.Cycle()
            self.inventory = snapshot
            self.paused = "等待一键收获" if self.review.observe(snapshot) else ""
            self.refresh.setText("收获后复核" if self.paused else "复核库存与空位")
            self.source.setText(
                time.strftime("%H:%M:%S") + (" 监测中" if monitoring else " 游戏快照")
            )
            self.fill()
            self.feedback.setText(
                f"{len(self.review.awaiting)} 个队列已完成 · 请返回中枢一键收获后复核"
                if self.paused
                else "已按实有空位与背包重排 · 可制作含待收材料"
            )
            if monitoring:
                self.refresh.setEnabled(True)
                return
        except (ValueError, OSError):
            self.paused = "等待复核"
            self.fill()
            self.feedback.setText("复核失败，上次快照仅供参考")
        self.stop_reader()

    def hideEvent(self, event):
        self.stop_reader()
        super().hideEvent(event)

    def remember_size(self, size):
        self.cfg["card_size"] = size
        self.changed()

    def save(self):
        file = QSaveFile(str(self.path))
        raw = json.dumps(self.cfg, ensure_ascii=False, indent=2).encode()
        if (
            file.open(QIODevice.WriteOnly)
            and file.write(raw) == len(raw)
            and file.commit()
        ):
            self.feedback.setText("配置已自动保存")
        else:
            self.feedback.setText("保存失败，请检查配置目录权限")

    def changed(self):
        self.save()

    def option(self, key, value):
        self.cfg[key] = value
        if key == "master" and not value:
            self.stop_reader()
        self.changed()
        self.status()

    def status(self):
        c = self.cfg
        prefix = "已开启" if c["master"] else "已关闭"
        self.state.setText(
            prefix + " · 启动和点位结束后脱战检查 · 挂机及轮次等待期间按间隔检查"
        )
        orders = self.inventory.orders
        self.order_note.setText(
            "自动提交已关闭"
            if not c["orders"]
            else "订单优先补产 · 备齐提交"
            if orders is None
            else f"待交 {len(orders)} 单 · 可刷新 {self.inventory.order_refreshes} 次"
        )
        if self.group == "奇波餐桌":
            self.summary.setText(f"已选 {len(c['dining']['foods'])} 种食物")
        elif self.group == "孵蛋":
            self.summary.setText(f"已选 {len(c['eggs']['order'])} 档品质")
        elif self.group == "耕作小屋":
            self.summary.setText(f"已选 {len(c['farm']['selected'])} 种作物")
        else:
            self.summary.setText(f"已选 {len(c['priority']) + len(c['mill'])} 个制品")

    def choose(self, group):
        self.group = group
        self.table.manual_order = group not in ("磨坊", "元素石炉")
        self.search.setPlaceholderText(
            "搜索料理或食物" if group == "奇波餐桌" else "搜索制品或材料"
        )
        if group == "元素石炉":
            self.sort_col, self.desc = 1, False
        self.tabs[group].setChecked(True)
        self.pid = None
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.only.setChecked(False)
        self.all_groups.setChecked(False)
        clear(self.stations)
        special = group in ("孵蛋", "耕作小屋")
        for w in (self.search, self.only, self.all_groups):
            w.setVisible(not special)
        self.all_groups.setVisible(not special and group not in ("磨坊", "奇波餐桌"))
        self.mill_start_label.setVisible(group == "磨坊")
        self.mill_start.setVisible(group == "磨坊")
        self.mill_below_label.setVisible(group == "磨坊")
        self.mill_below.setVisible(group == "磨坊")
        for widget in (self.farm_below_label, self.farm_below, self.farm_hours_label, self.farm_hours):
            widget.setVisible(group == "耕作小屋")
        if group == "耕作小屋":
            self.farm_banner()
        self.fill()

    def check_farm_day(self):
        if self.group == "耕作小屋" and self.rotation.rollover():
            self.fill()

    def farm_rows(self):
        self.rotation.rollover()
        self.sowing = farm.schedule(self.inventory, self.cfg)
        self.seed_rows = self.sowing.rows
        rows = farm.grouped(
            self.inventory,
            self.seed_rows,
            self.cfg["farm"]["selected"],
            self.rotation.totals,
        )
        return sorted(
            rows, key=lambda row: (row[0] not in farm.DEFAULT_CROPS, farm.crop_order(row[0], self.sowing.supply))
        )

    def farm_banner(self):
        frame = QFrame()
        frame.setObjectName("station")
        box = QVBoxLayout(frame)
        box.setContentsMargins(12, 8, 12, 10)
        box.setSpacing(7)
        info = line(box)
        self.box_summary = label("", "strong")
        self.box_plan = label("", "green")
        self.box_after = label("", "hint")
        info.addWidget(self.box_summary)
        info.addStretch()
        info.addWidget(self.box_plan)
        info.addStretch()
        info.addWidget(self.box_after)
        bar = line(box)
        bar.setSpacing(4)
        self.slot_bar = []
        for _ in range(farm.CAPACITY):
            segment = QFrame()
            segment.setFixedHeight(7)
            bar.addWidget(segment, 1)
            self.slot_bar.append(segment)
        self.stations.addWidget(frame, 1)

    def update_farm_banner(self):
        slots = self.inventory.seed_slots
        used = len(slots or {})
        plan = self.sowing
        self.box_summary.setText(f"已用 {used} / {farm.CAPACITY} 格" if slots is not None else "小屋未同步")
        self.box_plan.setText(f"可耕种约 {plan.hours:.1f} 小时" if slots is not None else "等待读取")
        self.box_after.setText(f"调后约 {plan.after_hours:.1f} 小时" if slots is not None else "")
        for widget in (self.box_plan, self.box_after):
            widget.setToolTip("按全部田地持续播种估算，含预计返种。右侧可对照不返种时长。")
        for i, segment in enumerate(self.slot_bar, 1):
            slot = (slots or {}).get(i)
            taking = any(s.slot == i for s in self.seed_rows)
            color = "#dce5ef"
            hint = "空闲" if slots is not None else "等待同步"
            if slot:
                color = "#cc762b" if taking else "#3776d5"
                hint = f"第 {i} 格 · {slot[0]} × {slot[2]:,}" + (" · 将撤回" if taking else "")
            segment.setStyleSheet(f"background:{color};border-radius:3px;")
            segment.setToolTip(hint)

    def farm_result(self, row, amount, slots, note):
        cell = self.table.item(row, 4)
        cell.setText(f"{amount:+,}" if amount else "调序" if note == "撤回重排" else "—")
        plant = self.plants[row]
        supply = self.sowing.supply.get(plant)
        status = self.table.item(row, 6)
        status.setText(supply.display if supply else "—")
        if supply:
            status.setToolTip(
                supply.explain(plant)
                + f"\n加上在田作物预计可供 {self.sowing.projected[plant].display}"
            )
        spec = farm.growth(self.inventory, plant)
        time_cell = self.table.item(row, 7)
        if spec:
            minutes, seconds = divmod(spec.seconds, 60)
            time_cell.setText(f"{minutes}分" + (f"{seconds}秒" if seconds else ""))
            time_cell.setToolTip(
                f"预计每株 {spec.yield_per_seed:g} 个 · 普通种子升星估计 {spec.upgrade:.0%}"
            )
        transfers = [f"{s.name}  {s.quantity:+,}" for s in self.seed_rows if s.quantity and farm.crop(s.name) == plant]
        if slots:
            note += f" · 存入 {slots} 格"
        cell.setToolTip("\n".join([note, *transfers]))
        for item in (cell, status):
            item.setForeground(QColor("#087c65" if amount else "#617895"))
            font = item.font()
            font.setBold(bool(amount))
            item.setFont(font)

    def fill_farm(self):
        self.table.manual_order = False
        self.columns(
            [
                "选择",
                "作物",
                "种子",
                "小屋内",
                "净调整",
                "今日放入",
                "原料可供",
                "成熟时间",
            ],
            [38, 0, 55, 54, 56, 72, 73, 78],
        )
        self.table.verticalHeader().setDefaultSectionSize(self.table.row_height())
        header = self.table.horizontalHeader()
        header.moveSection(header.visualIndex(6), 2)
        header.moveSection(header.visualIndex(7), 3)
        self.table.horizontalHeaderItem(5).setToolTip(
            "今天由脚本确认放入的种子总数，每天清零。"
        )
        self.table.horizontalHeaderItem(6).setToolTip(
            "暖洋洋炖菜和金麦腿扒千层各一份算一轮。悬停查看已有、待磨及每轮用量。"
        )
        self.table.horizontalHeaderItem(7).setToolTip(
            "单株预计成熟时间。悬停查看预计产量和升星概率。"
        )
        settings = self.cfg["farm"]
        self.plants = []
        for row, (plant, bag, stored, amount, slots, note) in enumerate(
            self.farm_rows()
        ):
            self.plants.append(plant)
            self.row(
                [
                    "",
                    plant,
                    f"{bag:,}",
                    "—" if self.inventory.seed_slots is None else f"{stored:,}",
                    "",
                    f"{self.rotation.totals[plant]:,}",
                    "",
                    "",
                ]
            )
            item = self.table.item(row, 0)
            item.setCheckState(
                Qt.Checked if plant in settings["selected"] else Qt.Unchecked
            )
            if plant not in farm.DEFAULT_CROPS:
                item.setFlags(item.flags() & ~Qt.ItemIsEnabled)
                item.setToolTip("两道料理未使用，保留原有种子")
            else:
                item.setToolTip("勾选后全量放入，已存种子不会撤回" if plant in farm.PRIORITY
                                else "允许自动放入、撤回和重新排列" + plant)
            self.farm_result(row, amount, slots, note)
            daily = self.table.item(row, 5)
            daily.setFlags(daily.flags() & ~Qt.ItemIsEditable)
            daily.setToolTip(
                f"脚本今日放入{plant}种子 {self.rotation.totals[plant]:,} 粒"
            )
        self.update_farm_banner()
        self.legend.setText("勾选允许自动调仓的作物 · 橙色格将撤回 · 悬停查看用量与调整明细")

    def farm_detail(self):
        self.side_title.setText("耕种时长与队列")
        plan = self.sowing
        inv = self.inventory
        if self.rotation.error:
            self.paragraph(self.rotation.error, "tag")
        if plan.warning:
            self.paragraph(plan.warning, "tag")
        if inv.seed_slots is not None:
            goal = self.farm_hours.value()
            self.paragraph("预计耕种时长", "strong")
            if goal:
                self.paragraph(f"目标 {goal:g} 小时，余量低于 {goal/2:g} 小时再补种。", "hint")
                if plan.after_hours < goal / 2 and not plan.warning:
                    self.paragraph("现有种子或槽位不足，暂时达不到补种线。", "tag")
            self.paragraph(
                f"当前    {plan.base_hours:.1f} 小时    含返种约 {plan.hours:.1f} 小时\n"
                f"调后    {plan.after_base:.1f} 小时    含返种约 {plan.after_hours:.1f} 小时", "dishOdds")
            fields = inv.fields if inv.fields is not None else 48
            self.paragraph(
                f"按 {fields} 块田连续播种折算。在田作物仅计后续返种，未计已种作物剩余生长时间。"
                "同星返种、升星返种均按概率估算，实际时长还受空格和收获速度影响。", "muted")
            self.paragraph("调后顺序（已勾选作物）", "strong")
            self.paragraph("\n".join(
                f"{i:02d}    {name.removesuffix('种子')}    × {q:,}"
                for i, (name, q) in enumerate(plan.target, 1)
            ) or "没有可安排的种子。", "dishOdds")
            if farm.priority_conflict(plan.target) and any(s.quantity for s in plan.rows):
                self.paragraph("本次调仓会关闭游戏内的“优先播种高星种子”，避免其他作物插队。", "hint")
            takes = [s for s in plan.rows if s.slot]
            if takes:
                self.paragraph(f"先撤回 {len(takes)} 格，再按顺序存入。未勾选的作物不撤回。", "hint")
            elif not any(s.quantity for s in plan.rows):
                self.paragraph("当前无需调整。", "muted")
        self.paragraph("按配方补缺", "strong")
        self.paragraph("暖洋洋炖菜、金麦腿扒千层各做一份算一轮。加工品加上待磨原料折算份数，糖心包菜直接计数。可供轮数少的先种，同作物优先高星。", "hint")
        self.paragraph("勾选的派派、红茄各品质全部存入，已有的不撤回。两种作物的时长计入目标，超出也保留。", "hint")
        self.paragraph(f"自动模式按田数分批。普通补种预留 {farm.RETURN_SLOTS} 格接收返种，两次进小屋至少间隔 {farm.RETRY_MINUTES} 分钟。", "muted")
        self.paragraph(f"脚本今日放入 {sum(self.rotation.totals.values()):,} 粒", "strong")
        self.paragraph("含撤回后重新存入的种子，不含手动存入和自动返种。", "muted")

    def building(self, no, enabled):
        if no == 0:
            self.toggle_group("耕作小屋", enabled)

    def toggle_group(self, name, enabled):
        if name == "耕作小屋":
            self.cfg["buildings"] = [0] if enabled else []
        elif name == "奇波餐桌":
            self.cfg["dining"]["enabled"] = enabled
        else:
            disabled = set(self.cfg["disabled_groups"])
            if enabled:
                disabled.discard(name)
            else:
                disabled.add(name)
            self.cfg["disabled_groups"] = [k for k in GROUPS if k in disabled]
        self.group_switches[name].setChecked(enabled)
        self.changed()
        self.fill()

    def fill(self):
        self.status()
        self.updating = True
        self.table.setUpdatesEnabled(False)
        self.table.cancel_drag()
        self.table.setMinimumHeight(0)
        self.table.setMaximumHeight(16777215)
        self.egg_list.setVisible(self.group == "孵蛋")
        self.egg_title.setVisible(self.group == "孵蛋")
        self.table.setItemDelegateForColumn(0, self.table.check_delegate)
        self.table.setItemDelegateForColumn(
            1,
            self.item_card if self.group == "耕作小屋" else self.standard,
        )
        self.table.setItemDelegateForColumn(
            2,
            self.standard if self.group in ("孵蛋", "耕作小屋") else self.item_card,
        )
        self.table.verticalHeader().setDefaultSectionSize(
            self.table.card_size + 4 if self.group != "孵蛋" else 52
        )
        self.table.clearContents()
        self.table.setRowCount(0)
        self.title.setText(self.group)
        self.side_title.setText("制作规则")
        self.ids = []
        self.mixes = {}
        self.remaining = {}
        self.furnace_ranks = {
            pid: i for i, pid in enumerate(furnace_order(self.cfg, self.inventory), 1)
        }
        self.plan = self.preview_plan(self.remaining)
        self.table.horizontalHeader().setSortIndicatorShown(False)
        if self.group == "奇波餐桌":
            self.table.manual_order = True
            self.columns(["选择", "优先级", "料理", "库存"], [52, 95, 0, 116])
            rule = self.cfg["dining"]
            selected = rule["foods"]
            ranks = rule["ranks"]
            term = self.search.text().strip()
            col, desc = self.dining_sort
            header = self.table.horizontalHeader()
            header.setSortIndicator(
                col, Qt.DescendingOrder if desc else Qt.AscendingOrder
            )
            header.setSortIndicatorShown(True)
            totals = {
                title: sum(self.inventory.total[n] for n in variants)
                for title, variants in dining.GROUPS.items()
            }
            self.ids = [
                title
                for title, variants in dining.GROUPS.items()
                if (term in title or any(term in n for n in variants))
                and (not self.only.isChecked() or title in selected)
            ]
            self.ids.sort(key=lambda title: (-totals[title], title))
            self.ids.sort(
                key=lambda title: (
                    title in selected,
                    ranks.get(title, 0),
                    title,
                    totals[title],
                )[col],
                reverse=desc,
            )
            if col == 1:
                self.ids.sort(key=lambda name: name not in ranks)
            self.table.horizontalHeaderItem(1).setToolTip(
                "优先级数字越小越靠前，未设定的按库存从多到少排列"
            )
            self.foods = self.ids
            for i, name in enumerate(self.ids):
                variants = dining.GROUPS[name]
                bag = sum(self.inventory.bag[n] for n in variants)
                self.row(["", "", name, stock_text(bag, totals[name] - bag)])
                self.table.item(i, 0).setCheckState(
                    Qt.Checked if name in selected else Qt.Unchecked
                )
                self.field(i, 1, name, ranks.get(name, 0), len(dining.FOODS))
            self.legend.setText(
                "数字越小越先补充 · 拖动料理调整顺序 · 库存为 0 也可勾选"
            )
        elif self.group == "磨坊":
            self.fill_mill()
        elif self.group == "耕作小屋":
            self.fill_farm()
        elif self.group == "孵蛋":
            self.fill_eggs()
        else:
            order = self.cfg["priority"]
            across = self.all_groups.isChecked()
            self.only.setEnabled(not across)
            if across:
                self.title.setText("全部已选制品")
            term = self.search.text().strip()
            visible = (p for p in PRODUCTS if cook.is_visible(p, self.cfg))
            for pid in sorted(
                visible,
                key=lambda p: (
                    tuple(GROUPS).index(PRODUCT_GROUP[p])
                    if across and self.sort_col in (1, 2)
                    else 0,
                    self.sort_key(p),
                ),
            ):
                _, name, tiers, _, _, _, materials = PRODUCTS[pid]
                if (across or self.only.isChecked()) and pid not in order:
                    continue
                if not across and not set(tiers).intersection(GROUPS[self.group][1]):
                    continue
                if (
                    term
                    and term not in name
                    and not any(term in m for m in (*materials, *alternatives(pid)))
                ):
                    continue
                self.ids.append(pid)
            self.columns(
                [
                    "选择",
                    "动态顺位" if self.group == "元素石炉" and not across else "优先级",
                    "料理" if self.group == "烹饪" and not across else "制品",
                    "库存",
                    "可制作",
                    "起做",
                    "低于起做",
                ],
                [46, 76, 0, 70, 65, 64, 82],
            )
            header = self.table.horizontalHeader()
            header.setSortIndicator(
                self.sort_col, Qt.DescendingOrder if self.desc else Qt.AscendingOrder
            )
            header.setSortIndicatorShown(True)
            self.table.horizontalHeaderItem(2).setToolTip(
                "优先级在前，未设定的按稀有度排列"
            )
            self.table.horizontalHeaderItem(3).setToolTip(
                "背包 + 待收。料理合计所选品质。"
            )
            self.table.horizontalHeaderItem(4).setToolTip(
                "按背包与待收材料合计估算，不受单格上限和空位限制。"
            )
            self.table.horizontalHeaderItem(5).setToolTip(
                "扣除材料保留量后，单格可做数量至少达到此数才开工。"
            )
            self.table.horizontalHeaderItem(6).setToolTip(
                "成品库存（含待收和在制）必须低于此数。0 表示不限。两个条件同时满足才开工。"
            )
            self.table.fit()
            for pid in self.ids:
                prod = PRODUCTS[pid]
                maximum = capacity(prod, self.cfg, self.inventory, self.mill_cycle)
                self.row(
                    [
                        "",
                        "",
                        prod[1],
                        self.dish_stock(pid),
                        "—" if maximum is None else str(maximum),
                        "",
                        "",
                    ],
                    pid,
                )
            self.legend.setText(
                "元素石炉按成品库存从少到多排产 · 库存含待收 · 材料只用背包"
                if self.group == "元素石炉"
                else "可制作含待收材料 · 开工只用背包 · Ctrl + 滚轮缩放 · 同类内排序"
            )
        self.table.setUpdatesEnabled(True)
        if self.ids:
            if self.pid not in self.ids:
                self.pid = self.ids[0]
            self.table.setCurrentCell(self.ids.index(self.pid), 2)
        else:
            self.pid = None
        self.updating = False
        self.render_detail()

    def save_egg_order(self, quality):
        rule = self.cfg["eggs"]
        rule["ranks"] = {str(q): n for q, n in self.egg_ranks.items()}
        rule["order"].sort(key=self.egg_key)
        self.pid = quality
        self.changed()
        self.fill()

    def egg_key(self, q):
        return (self.egg_ranks.get(q, len(PRODUCTS) + 1), -q)

    def toggle_flash(self, on):
        self.cfg["eggs"]["skip_flash"] = on
        self.changed()
        self.fill()

    def fill_eggs(self):
        self.title.setText("孵蛋 · 品质优先级")
        self.columns(
            ["选择", "优先级", "奇波蛋品质", "背包", "符合条件", "预分配"],
            [50, 80, 0, 70, 86, 76],
        )
        self.table.fit()
        rule = self.cfg["eggs"]
        order = rule["order"]
        self.egg_groups, self.eligible_eggs, self.egg_jobs = eggs.plan(
            self.inventory, rule
        )
        self.ids = sorted(eggs.QUALITIES, key=self.egg_key)
        for i, q in enumerate(self.ids):
            numbers = [
                len(self.egg_groups[q]),
                len(self.eligible_eggs[q]),
                sum(egg.quality == q for _, egg in self.egg_jobs),
            ]
            self.row(
                [
                    "",
                    "",
                    f"{q} 星奇波蛋",
                    *[
                        str(x) if self.inventory.eggs is not None else "—"
                        for x in numbers
                    ],
                ]
            )
            self.table.item(i, 0).setCheckState(
                Qt.Checked if q in order else Qt.Unchecked
            )
            self.field(i, 1, q, self.egg_ranks.get(q, 0), len(PRODUCTS))
        self.table.setFixedHeight(
            self.table.horizontalHeader().sizeHint().height()
            + self.table.verticalHeader().length()
            + 4
        )
        assigned = {egg.guid: n for n, egg in self.egg_jobs}
        self.egg_list.setRowCount(0)
        for q in self.ids:
            for egg in self.egg_groups[q]:
                index = self.egg_list.rowCount()
                self.egg_list.insertRow(index)
                reason = egg.reason(rule["skip_flash"])
                if egg.guid in assigned:
                    reason = f"孵化桩 #{assigned[egg.guid]:02}"
                elif not reason:
                    reason = (
                        "未选品质"
                        if q not in order
                        else "等待白卡"
                        if len(assigned) >= self.inventory.bag[eggs.WHITE_CARD]
                        else "等待空位"
                    )
                for col, text in enumerate(
                    (f"{q} 星", egg.name, egg.description(), reason)
                ):
                    cell = QTableWidgetItem(text)
                    cell.setToolTip(text)
                    cell.setTextAlignment(Qt.AlignCenter)
                    self.egg_list.setItem(index, col, cell)
        self.egg_title.setText(
            "背包明细 · 待读取"
            if self.inventory.eggs is None
            else f"背包明细 · {self.egg_list.rowCount()} 枚未入桩"
        )
        self.legend.setText(
            "勾选后按顺序编号 · 拖动已选品质或输入数字调整顺序 · 锁定或词条未知的蛋会跳过"
        )

    def egg_detail(self):
        self.side_title.setText("自动孵蛋")
        inv = self.inventory
        rules = self.cfg["eggs"]
        self.paragraph("全部孵化桩共用以下规则", "strong")
        self.station_panel([0])
        cards = inv.bag[eggs.WHITE_CARD]
        self.paragraph(
            f"普通的星结卡  ·  {cards:,} 张"
            if inv.eggs is not None
            else "普通的星结卡  ·  待读取",
            "blue",
        )
        self.paragraph("只用白卡，每枚 1 张。白卡用完即停止，不使用其他卡。", "muted")
        self.flash_box = check(
            self.detail, "不孵闪光词条", rules["skip_flash"], self.toggle_flash
        )
        self.paragraph(
            "勾选后保留单独闪光、闪光加概率异色或概率星彩。搭配必定异色或必定星彩时仍可孵化。",
            "muted",
        )
        self.paragraph("本轮预分配", "strong")
        if inv.eggs is None:
            self.paragraph("尚未读到蛋数据，请复核库存与空位。", "muted")
        elif not rules["order"]:
            self.paragraph("在左侧勾选允许孵化的品质。", "muted")
        elif not cards:
            self.paragraph("白卡不足，暂停新增孵化。", "tag")
        elif not inv.eggs:
            self.paragraph("背包中没有未入桩的蛋。", "muted")
        elif not any(self.eligible_eggs[q] for q in rules["order"]):
            self.paragraph("所选品质中没有符合条件的蛋。", "muted")
        elif not self.egg_jobs:
            self.paragraph("暂无空位，领取后再复核。", "muted")
        else:
            self.paragraph(
                f"可孵 {len(self.egg_jobs)} 枚 · 剩余白卡 {cards - len(self.egg_jobs):,} 张",
                "green",
            )
            for n, egg in self.egg_jobs:
                self.paragraph(f"#{n:02}  {egg.quality} 星 · {egg.name}", "muted")

    def fill_mill(self):
        self.title.setText("磨坊 · 动态调度")
        self.only.setEnabled(True)
        self.columns(
            ["加工", "顺位", "加工品", "成品库存", "可加工", "起做", "低于起做"],
            [46, 42, 0, 85, 75, 64, 82],
        )
        self.table.fit()
        mills = self.inventory.buildings.get("磨坊", [])
        self.mill_slots = sum(self.inventory.free_slots(n) for n in mills)
        available = self.remaining
        stock = mill.available_stock(self.cfg, available, self.inventory, project=False)
        self.mill_orders = (
            []
            if self.paused or not group_enabled(self.cfg, "磨坊")
            else self.mill_cycle.plan(self.cfg, available, self.mill_slots, self.inventory)
        )
        self.mill_batches = {base: mill.batches(base, stock) for base in mill.VARIANTS}
        order = sorted(mill.VARIANTS, key=lambda b: self.mill_batches[b][0].priority)
        enabled = [
            b
            for b in order
            if b in self.cfg["mill"]
            and self.mill_batches[b][0].count >= mill.minimum(self.cfg, b)
        ]
        term = self.search.text().strip()
        for base in order:
            batches = self.mill_batches[base]
            if self.only.isChecked() and base not in self.cfg["mill"]:
                continue
            if (
                term
                and term not in mill.title(base)
                and not any(term in b.raw for b in batches)
            ):
                continue
            self.ids.append(base)
            first = batches[0]
            names = [PRODUCTS[b.pid][1] for b in batches]
            bag = sum(self.inventory.bag[n] for n in names)
            pending = sum(self.inventory.pending[n] for n in names)
            stock = stock_text(bag, pending)
            self.row(
                [
                    "",
                    str(enabled.index(base) + 1) if base in enabled else "—",
                    PRODUCTS[base][1],
                    stock,
                    str(first.amount // first.cost),
                    "", "",
                ],
                base,
            )
        self.legend.setText(
            "优先加工可做份数最多的原料 · 起做按单品质判断 · 库存合计各品质、待收和在制"
        )

    def change_farm_hours(self, value):
        self.cfg["farm"]["hours"] = value
        self.farm_below.setEnabled(not value)
        self.changed()
        if self.group == "耕作小屋":
            self.fill()

    def change_farm_below(self, value):
        self.cfg["farm"]["below"] = value
        self.changed()
        if self.group == "耕作小屋":
            self.fill()

    def change_mill_start(self, value):
        self.cfg["mill_start"] = value
        self.cfg["mill_starts"].clear()
        self.changed()
        self.fill()

    def change_wheat_reserve(self, value):
        self.cfg["mill_wheat_reserve"] = value if value > mill.WHEAT_COST else 0
        self.changed()
        self.fill()

    def change_mill_below(self, value):
        self.cfg["mill_below"] = value
        for base in mill.VARIANTS:
            self.cfg["below"].pop(str(base), None)
        self.changed()
        self.fill()

    def mill_detail(self):
        self.side_title.setText("磨坊排程")
        self.paragraph(
            f"同一品质可做至少 {mill.minimum(self.cfg, self.pid)} 份，且成品库存低于设定值才开一格。每格最多 {mill.MAX_BATCH} 份。",
            "muted",
        )
        if self.pid == mill.WHEAT_FLOUR:
            reserve = mill.wheat_reserve(self.cfg)
            row = line(self.detail)
            row.addWidget(label("普通金麦门槛", "strong"))
            self.wheat_field = Field()
            self.wheat_field.setAccessibleName("普通金麦门槛")
            self.wheat_field.setRange(mill.WHEAT_COST, 999999999)
            self.wheat_field.setKeyboardTracking(False)
            self.wheat_field.setValue(reserve)
            self.wheat_field.valueChanged.connect(self.change_wheat_reserve)
            row.addWidget(self.wheat_field)
            self.paragraph(
                f"每份面粉用 {mill.WHEAT_COST} 个。填 {mill.WHEAT_COST} 可用完，填更大的数会保留该数量。留 400 个可做 100 份小份奇波饼。",
                "muted",
            )
            bag = self.inventory.bag[mill.WHEAT]
            self.paragraph(
                f"背包 {bag:,} 个 · 留用 {min(bag, reserve):,} 个 · 可磨 {max(0, bag - reserve) // mill.WHEAT_COST:,} 份",
                "blue",
            )
        if self.pid is not None:
            names = [PRODUCTS[p][1] for p in mill.VARIANTS[self.pid]]
            total = sum(self.inventory.total[n] for n in names)
            queued = sum(self.inventory.in_progress[n] for n in names)
            self.paragraph(
                f"背包和待收 {total:,} 份，排队及在磨 {queued:,} 份。低于设定值按 MAX 开一格，填 0 不限。",
                "muted",
            )
            limit = mill.stock_limit(self.cfg, self.pid)
            if limit and total + queued >= limit:
                self.paragraph("已达库存门槛，暂停新增加工。", "blue")
        if self.mill_cycle.note:
            self.paragraph(self.mill_cycle.note, "strong")
        self.station_panel([14])
        if self.mill_orders:
            self.paragraph(f"预分配 {len(self.mill_orders)} 格", "green")
        for i, b in enumerate(self.mill_orders, 1):
            row = line(self.detail)
            row.addWidget(label(f"{i:02}", "muted"))
            row.addWidget(label(PRODUCTS[b.pid][1]))
            row.addStretch()
            row.addWidget(label(f"× {b.count}", "green"))
        if not self.mill_orders:
            self.paragraph(
                self.paused or "勾选加工品后，有空位和足量原料就会自动排入。", "muted"
            )
        if self.pid is None:
            return
        self.paragraph(mill.title(self.pid) + " · 原料明细", "strong")
        for b in self.mill_batches[self.pid]:
            row = line(self.detail)
            row.addWidget(label(b.raw))
            row.addStretch()
            row.addWidget(label(self.inventory.text(b.raw), "muted"))
            row.addWidget(label(f"→ {b.count} 份", "blue"))
        self.paragraph(
            "按单个品质能磨的总份数排序，每开一格就重新比较最新库存。新收获的原料也能优先磨。",
            "muted",
        )

    def columns(self, titles, widths):
        self.table.setColumnCount(len(titles))
        header = self.table.horizontalHeader()
        for col in range(len(titles)):
            header.moveSection(header.visualIndex(col), col)
            self.table.showColumn(col)
        self.table.setHorizontalHeaderLabels(titles)
        header.setMinimumSectionSize(30)
        for col, width in enumerate(widths):
            header.setSectionResizeMode(
                col, QHeaderView.Fixed if width else QHeaderView.Stretch
            )
            if width:
                self.table.setColumnWidth(col, width)

    def row(self, texts, pid=None):
        i = self.table.rowCount()
        self.table.insertRow(i)
        for j, value in enumerate(texts):
            it = QTableWidgetItem(value)
            it.setToolTip(value)
            it.setTextAlignment(
                Qt.AlignVCenter
                | (Qt.AlignLeft if j == int(pid is not None) else Qt.AlignHCenter)
            )
            if pid and j == 0:
                it.setCheckState(
                    Qt.Checked
                    if pid in self.cfg["mill" if self.group == "磨坊" else "priority"]
                    else Qt.Unchecked
                )
            if self.group == "奇波餐桌" and j == 2:
                it.setText("")
                variants = dining.GROUPS[value]
                it.setData(
                    Qt.UserRole, next((n for n in variants if n in INDEX), variants[0])
                )
                it.setData(Qt.UserRole + 2, value)
                it.setData(Qt.UserRole + 3, -3)
                it.setToolTip(
                    "\n".join(
                        f"{n} · 基础饱食度 +{dining.FOODS[n][1]}" for n in variants
                    )
                )
            elif self.group == "耕作小屋" and j == 1:
                it.setText("")
                art_name = "普通" + value + "种子"
                it.setData(
                    Qt.UserRole, art_name if art_name in INDEX else value + "种子"
                )
                it.setData(Qt.UserRole + 2, value)
                it.setData(Qt.UserRole + 3, -3)
            elif pid and j == 2:
                it.setText("")
                it.setData(Qt.UserRole, value)
                if self.group == "磨坊":
                    it.setData(Qt.UserRole + 2, mill.title(pid))
                    it.setData(Qt.UserRole + 3, -1)
                    it.setToolTip(mill.title(pid) + " · 全品质自动加工")
                if pid and 24 in PRODUCTS[pid][2]:
                    it.setData(Qt.UserRole + 2, cook.dish_name(pid))
                    it.setData(
                        Qt.UserRole + 3,
                        -2
                        if len(cook.targets(pid, self.cfg)) > 1
                        else cook.target(pid)
                        if pid in cook.BASE
                        else 0,
                    )
                if pid:
                    it.setData(Qt.UserRole + 1, PRODUCT_STATS[pid][2])
                it.setToolTip(
                    value + " · " + ("B站 Wiki" if value in INDEX else "图片暂无")
                )
            self.table.setItem(i, j, it)
        if pid and self.group != "磨坊":
            if furnace(pid):
                rank = self.furnace_ranks.get(pid)
                cell = self.table.item(i, 1)
                cell.setText(
                    ("炉内 " if self.all_groups.isChecked() else "") + str(rank)
                    if rank
                    else "—"
                )
                cell.setTextAlignment(Qt.AlignCenter)
                cell.setToolTip(
                    "按已勾选成品的背包＋待收数量升序自动分配，无法手动修改"
                )
            else:
                self.field(i, 1, pid, self.ranks.get(pid, 0), len(PRODUCTS))
        if pid:
            start = mill.minimum(self.cfg, pid) if pid in mill.BASE else cook.start_count(pid, self.cfg)
            self.field(i, 5, pid, start, PRODUCT_STATS[pid][0])
            self.field(i, 6, pid, stock_limit(self.cfg, pid), 999999999)

    def field(self, row, col, pid, value, maximum):
        host = QWidget()
        box = QVBoxLayout(host)
        box.setContentsMargins(6, 0, 6, 0)
        spin = StartAmount() if col == 5 else Field()
        spin.setAlignment(Qt.AlignCenter)
        spin.setButtonSymbols(QSpinBox.NoButtons)
        spin.setKeyboardTracking(False)
        low = col == 6
        spin.setRange(0 if col == 1 or low else 1, maximum)
        if low:
            spin.setSpecialValueText("不限")
        if col == 1:
            spin.setSpecialValueText("-")
            if self.group not in ("孵蛋", "奇波餐桌") and self.all_groups.isChecked():
                spin.setPrefix(PRODUCT_GROUP[pid] + " ")
        spin.setValue(value)
        spin.setStyleSheet("QSpinBox {padding:3px 2px;background:white;}")
        if col == 1:
            spin.setToolTip("同类建筑内唯一，输入已有序号会插入该位置。也可拖动制品调整顺序。")
        elif low:
            amount = product_stock(self.cfg, self.inventory, pid)
            spin.setToolTip(f"背包、待收和在制共 {amount:,} 份。合计低于此数且达到起做份数才开工，0 表示不限库存。")
        else:
            spin.setToolTip(f"单格至少可做此数量才开工，上限 {maximum} 份。还需满足库存条件。")
        spin.setAccessibleName(
            (
                pid
                if self.group == "奇波餐桌"
                else f"{pid}星奇波蛋"
                if self.group == "孵蛋"
                else PRODUCTS[pid][1]
            )
            + ("优先级" if col == 1 else "低于起做" if low else "起做")
        )
        spin.setMaximumWidth(88)
        box.addWidget(spin, 0, Qt.AlignCenter)
        self.table.setCellWidget(row, col, host)
        if col == 1:
            spin.valueChanged.connect(lambda n: self.reorder(pid, n))
        else:
            if pid == mill.SALT and low:
                self.salt_field = spin
            spin.valueChanged.connect(lambda n: self.threshold(pid, n, low=low))

    def priority_key(self, pid):
        return (self.ranks.get(pid, len(PRODUCTS) + 1), -PRODUCT_STATS[pid][2], pid)

    def dish_stock(self, pid):
        names = [PRODUCTS[p][1] for p in cook.targets(pid, self.cfg)]
        bag = sum(self.inventory.bag[name] for name in names)
        pending = sum(self.inventory.pending[name] for name in names)
        return stock_text(bag, pending)

    def sort_key(self, pid):
        rank, quality, code = self.priority_key(pid)
        if furnace(pid) and self.sort_col in (1, 2):
            n = self.furnace_ranks.get(pid)
            return (
                (
                    True,
                    n or len(PRODUCTS) + 1,
                    self.inventory.total[PRODUCTS[pid][1]],
                    pid,
                )
                if self.sort_col == 1
                else (len(PRODUCTS) + 1, n or len(PRODUCTS) + 1, pid)
            )
        if self.sort_col == 1:
            return (pid not in self.ranks, -rank if self.desc else rank, quality, code)
        if self.sort_col == 2:
            return (rank, quality if self.desc else -quality, code)
        number = {
            0: int(pid in self.cfg["priority"]),
            3: sum(
                self.inventory.total[PRODUCTS[p][1]]
                for p in cook.targets(pid, self.cfg)
            ),
            4: capacity(PRODUCTS[pid], self.cfg, self.inventory, self.mill_cycle),
            5: cook.start_count(pid, self.cfg),
            6: stock_limit(self.cfg, pid),
        }[self.sort_col]
        return (-number if self.desc else number, rank, quality, code)

    def sort_by(self, col):
        if self.group == "奇波餐桌":
            previous, desc = self.dining_sort
            self.dining_sort = (col, not desc if col == previous else col in (0, 3))
            self.fill()
            self.table.scrollToTop()
            return
        if self.group in ("孵蛋", "磨坊", "耕作小屋") or self.table.columnCount() != 7:
            return
        self.desc = not self.desc if col == self.sort_col else col != 1
        self.sort_col = col
        self.pid = None
        self.fill()
        self.table.scrollToTop()

    def local_ranks(self, pid):
        return {
            v: k
            for k, v in self.ranks.items()
            if PRODUCT_GROUP[k] == PRODUCT_GROUP[pid]
        }

    def sync_priority(self):
        order = self.cfg["priority"]
        # Only permute positions belonging to the same building family.
        for group in GROUPS:
            positions = [
                i
                for i, p in enumerate(order)
                if PRODUCT_GROUP[p] == group and not furnace(p)
            ]
            members = sorted((order[i] for i in positions), key=self.priority_key)
            for i, p in zip(positions, members, strict=True):
                order[i] = p
        self.cfg["ranks"] = {str(k): v for k, v in self.ranks.items()}

    def apply_order(self, pid):
        self.pid = pid
        self.desc = self.sort_col == 1 and self.desc
        self.sort_col = 1
        self.sync_priority()
        self.changed()
        self.fill()

    def special_ranks(self):
        return (
            self.cfg["dining"]["ranks"] if self.group == "奇波餐桌" else self.egg_ranks
        )

    def ranked_members(self, pid):
        special = self.group in ("孵蛋", "奇波餐桌")
        ranks = self.special_ranks() if special else self.ranks
        members = ranks if special else self.local_ranks(pid).values()
        return ranks, sorted(members, key=ranks.get)

    def compact_ranks(self, pid):
        ranks, members = self.ranked_members(pid)
        ranks.update({member: i for i, member in enumerate(members, 1)})

    def save_special_order(self, pid):
        if self.group == "孵蛋":
            self.save_egg_order(pid)
            return
        rule = self.cfg["dining"]
        rule["foods"].sort(key=lambda n: rule["ranks"].get(n, len(dining.FOODS) + 1))
        self.pid = pid
        self.changed()
        self.fill()

    def drag_rows(self, src, dst):
        if src == dst or not (0 <= src < len(self.ids) and 0 <= dst < len(self.ids)):
            return
        local_order = self.group in ("孵蛋", "奇波餐桌")
        if local_order:
            visible = self.ids.copy()
        else:
            if furnace(self.ids[src]) or furnace(self.ids[dst]):
                return
            group = PRODUCT_GROUP[self.ids[src]]
            if PRODUCT_GROUP[self.ids[dst]] != group:
                return
            visible = [p for p in self.ids if PRODUCT_GROUP[p] == group]
        descending = (self.dining_sort == (1, True) if self.group == "奇波餐桌"
                      else not local_order and self.sort_col == 1 and self.desc)
        pid, target = self.ids[src], self.ids[dst]
        ranks, members = self.ranked_members(pid)
        if descending:
            members.reverse()
        if pid in ranks:
            # Moving across hidden rows must also move their relative ranks.
            # Dropping below the ranked block leaves unselected rows alone.
            index = members.index(target) if target in ranks else len(members)
            members.remove(pid)
            members.insert(index, pid)
        elif target in ranks:
            index = members.index(target) + int(src < dst)
            members.insert(index, pid)
        else:
            # With no explicit ranks yet, a drag establishes the visible prefix.
            start, end = visible.index(pid), visible.index(target)
            visible.insert(end, visible.pop(start))
            members.extend(p for p in visible[:end+1] if p not in ranks)
        if descending:
            members.reverse()
        ranks.update({p: i for i, p in enumerate(members, 1)})
        if local_order:
            if self.group == "奇波餐桌":
                self.dining_sort = (1, descending)
            self.save_special_order(pid)
        else:
            self.apply_order(pid)

    def reorder(self, pid, rank):
        local_order = self.group in ("孵蛋", "奇波餐桌")
        ranks = self.special_ranks() if local_order else self.ranks
        if (
            self.updating
            or (not local_order and furnace(pid))
            or ranks.get(pid, 0) == rank
        ):
            return
        ranks.pop(pid, None)
        ranks, members = self.ranked_members(pid)
        if rank:
            members.insert(rank - 1, pid)
        ranks.update({member: i for i, member in enumerate(members, 1)})
        if rank > len(members):
            # Keep an explicitly requested spare position until the next
            # selection change, even if it is beyond the current list.
            ranks[pid] = rank
        if local_order:
            if self.group == "奇波餐桌":
                self.dining_sort = (1, False)
            self.save_special_order(pid)
        else:
            self.apply_order(pid)

    def toggle_product(self, item):
        if self.updating or item.column():
            return
        if self.group == "孵蛋":
            q = self.ids[item.row()]
            order = self.cfg["eggs"]["order"]
            if item.checkState() == Qt.Checked:
                if q not in order:
                    order.append(q)
                if q not in self.egg_ranks:
                    used = set(self.egg_ranks.values())
                    n = max(used, default=0) + 1
                    self.egg_ranks[q] = (
                        n
                        if n <= len(PRODUCTS)
                        else next(
                            i for i in range(1, len(PRODUCTS) + 1) if i not in used
                        )
                    )
            elif q in order:
                order.remove(q)
                self.egg_ranks.pop(q, None)
            self.compact_ranks(q)
            self.save_egg_order(q)
            return
        if self.group == "奇波餐桌":
            selected = self.cfg["dining"]["foods"]
            ranks = self.special_ranks()
            name = self.ids[item.row()]
            if item.checkState() == Qt.Checked and name not in selected:
                selected.append(name)
                if name not in ranks:
                    ranks[name] = next(
                        n
                        for n in range(1, len(dining.FOODS) + 1)
                        if n not in ranks.values()
                    )
            elif item.checkState() != Qt.Checked and name in selected:
                selected.remove(name)
                ranks.pop(name, None)
            self.compact_ranks(name)
            self.save_special_order(name)
            return
        if self.group == "耕作小屋":
            plant = self.plants[item.row()]
            selected = self.cfg["farm"]["selected"]
            if item.checkState() == Qt.Checked and plant not in selected:
                selected.append(plant)
            elif item.checkState() != Qt.Checked and plant in selected:
                selected.remove(plant)
            self.changed()
            self.fill()
            return
        if not self.ids:
            return
        self.pid = self.ids[item.row()]
        if self.group == "磨坊":
            selected = self.cfg["mill"]
            if item.checkState() == Qt.Checked:
                selected.append(self.pid)
            else:
                selected.remove(self.pid)
            self.changed()
            self.fill()
            return
        order = self.cfg["priority"]
        if item.checkState() == Qt.Checked:
            order.append(self.pid)
            if not furnace(self.pid) and self.pid not in self.ranks:
                used = self.local_ranks(self.pid)
                rank = max(used, default=0) + 1
                if rank > len(PRODUCTS):
                    rank = next(i for i in range(1, len(PRODUCTS) + 1) if i not in used)
                self.ranks[self.pid] = rank
        else:
            order.remove(self.pid)
            self.ranks.pop(self.pid, None)
        if not furnace(self.pid):
            self.compact_ranks(self.pid)
        self.sync_priority()
        self.changed()
        self.fill()

    def select(self, row, col, *_):
        if not self.updating and 0 <= row < len(self.ids):
            self.pid = self.ids[row]
            self.render_detail()

    def paragraph(self, text, role="hint"):
        note = label(text, role)
        note.setWordWrap(True)
        self.detail.addWidget(note)
        return note

    def station_panel(self, tiers):
        self.station_labels = {}
        for name, numbers in station_groups(self.inventory, tiers).items():
            frame = QFrame()
            frame.setObjectName("slotInfo")
            layout = QVBoxLayout(frame)
            layout.setContentsMargins(7, 6, 7, 6)
            layout.setSpacing(3)
            heading = label(
                name + (f" × {len(numbers)}" if len(numbers) > 1 else ""), "blue"
            )
            layout.addWidget(heading)
            status = label(slot_summary(self.inventory, numbers), "muted")
            status.setWordWrap(True)
            layout.addWidget(status)
            reserved = label("", "muted")
            reserved.setWordWrap(True)
            reserved.hide()
            layout.addWidget(reserved)
            frame.setToolTip(
                "\n".join(
                    f"{name} #{n:02}  " + slot_summary(self.inventory, [n])
                    for n in numbers
                )
                + "\n工作中包含排队中的格子。只有整格完工并领取后才能腾出空位。"
            )
            self.detail.addWidget(frame)
            self.station_labels[name] = (numbers, heading, status, reserved)
        if not self.station_labels:
            self.paragraph("未读到可用建筑", "muted")

    def dining_grade(self, title, name, checked):
        rule = self.cfg["dining"]
        selected = set(dining.allowed(rule, title))
        if checked:
            selected.add(name)
        else:
            selected.discard(name)
        rule["grades"][title] = [n for n in dining.GROUPS[title] if n in selected]
        self.changed()

    def render_detail(self):
        self.detail_scroll.verticalScrollBar().setValue(0)
        self.side_title.setText("制作规则")
        self.choice_fields = {}
        self.material_totals = {}
        clear(self.detail)
        box = self.detail
        if not group_enabled(self.cfg, self.group):
            self.paragraph("此分类已暂停，勾选左侧分类开关后生效。", "tag")
        if self.group == "磨坊":
            self.mill_detail()
        elif self.group == "孵蛋":
            self.egg_detail()
        elif self.group == "耕作小屋":
            self.farm_detail()
        elif self.group == "奇波餐桌":
            self.side_title.setText("餐桌补给")
            if self.inventory.satiety:
                level, capacity = self.inventory.satiety
                self.paragraph(f"饱食度 {level:,} / {capacity:,}", "strong")
            rule = self.cfg["dining"]
            if self.pid in dining.GROUPS:
                title = self.pid
                variants = dining.GROUPS[title]
                self.paragraph(title, "strong")
                if len(variants) > 1:
                    self.paragraph("允许使用的品质 · 从低到高补充")
                    for name in variants:
                        quality = "普通" if name == title else name[:2]
                        check(
                            box,
                            f"{quality}    库存 {self.inventory.text(name)}    饱食度 +{dining.FOODS[name][1]}",
                            name in dining.allowed(rule, title),
                            lambda v, n=name: self.dining_grade(title, n, v),
                        )
                else:
                    self.paragraph(f"基础饱食度 +{dining.FOODS[title][1]}")

            def set_rule(k, v):
                rule[k] = v
                self.changed()

            row = line(box)
            row.addWidget(label("饱食度低于"))
            field = Field()
            field.setRange(0, 9999999)
            field.setValue(rule["below"])
            field.setAccessibleName("饱食度低于")
            field.valueChanged.connect(lambda n: set_rule("below", n))
            row.addWidget(field)
            self.paragraph(
                "按优先级整组放入，跳过没有库存的料理。达到目标或餐桌已满即停止。"
            )
            check(box, "自动制作奇波饼", rule["bake"], lambda v: set_rule("bake", v))
            self.paragraph(
                "没有食物可补充时，制饼优先于常规料理，无需等待磨坊。只用烹饪锅和普通金麦，可用磨坊预留的金麦，每格最多 100 份。"
            )
            self.paragraph("已在制作和待收的饼计入预计饱食度。")
        elif self.pid is None:
            self.paragraph("没有匹配的制品，请调整筛选条件。")
        else:
            pid = self.pid
            _, name, _, _cap, _output, flexible, costs = PRODUCTS[pid]
            if 24 in PRODUCTS[pid][2]:
                self.wait_mill_box = check(
                    self.detail,
                    "全部料理等本批磨完再做",
                    self.cfg["wait_mill"],
                    self.wait_mill,
                )
                self.wait_mill_box.setToolTip(
                    "常规料理等待本批磨完，餐桌自动制饼无需等待。中途新增原料留到下一批。"
                )
                if not group_enabled(self.cfg, "磨坊"):
                    self.wait_mill_box.setEnabled(False)
                    self.paragraph("磨坊已暂停，料理不等待磨坊出料。", "muted")
                if self.mill_cycle.note:
                    self.paragraph(self.mill_cycle.note, "blue")
            self.paragraph(cook.dish_name(pid), "sub")
            self.paragraph(
                "单格可做数量达到起做值，且成品库存低于设定值才开工。库存含待收和在制，低于起做填 0 不限。",
                "hint",
            )
            if pid in PARTICLES:
                limit = self.inventory.limits.get(name, 0)
                left = self.inventory.room(name)
                waiting = self.inventory.in_progress[name]
                self.paragraph(
                    f"容量 {limit:,}  ·  90% 停做线 {limit * 9 // 10:,}"
                    if limit
                    else "未读到容量，暂停制作",
                    "strong",
                )
                if limit:
                    self.paragraph(
                        f"在制及排队 {waiting:,}  ·  还可安排 {left:,} 份"
                        if left
                        else "库存与已排产量达到停做线，暂停制作。",
                        "green" if left else "tag",
                    )
            elif pid in cook.BASE:
                self.cooking_panel(pid)
                costs = cook.ingredients(pid, self.current_mix(pid))
            self.station_panel(PRODUCTS[pid][2])
            self.outcome = label("", "green")
            self.outcome.setWordWrap(True)
            box.addWidget(self.outcome)
            self.update_outcome()
            self.paragraph("材料要求", "strong")
            self.paragraph(
                "门槛等于每份用量时可用完。填得更高时，背包至少保留该数量。", "muted"
            )
            if 14 in PRODUCTS[pid][2] and pid != 400701:
                self.paragraph("按与制品同品质的原料预览。", "muted")
            slots = (
                cook.choices(pid)
                if pid in cook.BASE and cook.mode(pid, self.cfg) == "manual"
                else ()
            )
            for i, (mat, qty) in enumerate(costs.items()):
                self.material_row(mat, qty, slot=i if i < len(slots) else None)
            choices = alternatives(pid)
            if choices:
                stone = 7 in PRODUCTS[pid][2]
                if stone:
                    self.paragraph("可选微粒 · 每批使用一种", "blue")
                    self.balance_box = check(
                        self.detail,
                        "平均化",
                        balance_floor(self.cfg, pid) is not None,
                        lambda on: self.change_balance(pid, "enabled", on),
                    )
                    if self.balance_box.isChecked():
                        self.balance_panel(pid, choices)
                        box.addStretch()
                        return
                    self.paragraph(
                        "只使用已勾选的微粒。优先级数字越小越先用，不足时顺延。",
                        "muted",
                    )
                else:
                    self.paragraph(
                        "以下材料任选两种" if pid == 1600023 else "以下材料任选一种",
                        "blue",
                    )
                    self.paragraph(
                        "只用勾选的材料，优先选择可做份数最多的组合。", "muted"
                    )
                for mat, qty in choices.items():
                    self.material_row(mat, qty, optional=True)
                self.sync_choices()
            elif not costs or flexible:
                self.paragraph("材料选择待核实，暂不预排。", "muted")
        self.refresh_material_totals()
        box.addStretch()

    def refresh_material_totals(self):
        for total, qty in self.material_totals.values():
            total.setText(f"共计消耗 {cook.start_count(self.pid, self.cfg) * qty:,} 个")

    def current_mix(self, pid):
        return self.mixes.get(pid) or cook.selected_mix(
            pid, self.cfg, self.inventory.bag
        )

    def cooking_panel(self, pid):
        self.side_title.setText("料理工坊")
        self.project_mill = self.cfg["wait_mill"] and group_enabled(self.cfg, "磨坊")
        projected = mill.projected_stock(
            active_config(self.cfg), self.inventory, self.mill_cycle
        )
        self.projected = projected
        self.expected, first = cook.forecast(pid, self.cfg, projected)
        self.before_mill = (
            cook.forecast(pid, self.cfg, self.inventory.total)[0]
            if self.project_mill
            else self.expected
        )
        if pid not in self.assignments:
            self.mixes[pid] = first.get(pid) or cook.selected_mix(
                pid, self.cfg, projected
            )
        self.multi_panel(pid)
        self.strategy_buttons = {}
        self.grade_boxes = []
        if cook.target(pid) == 1:
            self.paragraph("普通固定用一星主料，100% 产出普通料理。", "muted")
            return
        grades = self.current_mix(pid)
        self.paragraph(f"{cook.GRADES[cook.target(pid) - 1]} · 配料策略", "strong")
        self.recipe_modes(pid, cook.distribution(pid, grades), cook.mode(pid, self.cfg))

    def wait_mill(self, enabled):
        self.cfg["wait_mill"] = enabled
        self.changed()
        self.fill()

    def include_grade(self, p, enabled):
        key = str(cook.BASE[p])
        selected = set(self.cfg["dish_multi"][key])
        if enabled:
            selected.add(p)
        else:
            selected.discard(p)
        if not selected:
            self.render_detail()
            return
        self.cfg["dish_multi"][key] = sorted(selected, reverse=True)
        if self.pid not in selected:
            self.switch_target(max(selected))
        else:
            self.changed()
            self.fill()

    def multi_panel(self, pid):
        base = cook.BASE[pid]
        selected = cook.targets(pid, self.cfg)
        if pid not in self.cfg["priority"]:
            self.paragraph("在左表勾选这道料理后才排产。当前仅预估产量。", "blue")
        else:
            self.paragraph("每档一格，共用起做数量。点品质查看配料。", "muted")
        basis = "当前 → 本批磨完后" if self.project_mill else "按背包和待收材料计算"
        self.paragraph(
            f"{basis}。高品质先用料，按概率合计后四舍五入。起做门槛仅影响排产。",
            "muted",
        )
        self.expected_labels = {}
        self.grade_checks = {}
        self.grade_buttons = [None] * 5
        for p in range(base + 4, base - 1, -1):
            row = line(self.detail)
            row.setSpacing(5)
            on = p in selected
            name = cook.GRADES[p - base]
            box = check(
                row, "", on, lambda enabled, q=p: self.include_grade(q, enabled)
            )
            box.setAccessibleName("制作" + name)
            box.setEnabled(not on or len(selected) > 1)
            self.grade_checks[p] = box
            button = QPushButton(name)
            button.setObjectName("grade")
            button.setCheckable(True)
            button.setChecked(p == pid)
            button.setEnabled(on)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(lambda _, q=p: self.switch_target(q))
            self.grade_buttons[p - base] = button
            row.addWidget(button)
            row.addStretch()
            amount = self.expected[p]
            before = cook.rounded(self.before_mill[p])
            value = label(
                f"期望产量 {before:,} → {cook.rounded(amount):,} 份"
                if self.project_mill
                else f"期望产量 {cook.rounded(amount):,} 份",
                "green" if amount else "muted",
            )
            value.setToolTip(
                f"本料理独立估计，不限空位。含其他档混料产出，未取整 {float(amount):.3f} 份。"
            )
            self.expected_labels[p] = value
            row.addWidget(value)

    def recipe_modes(self, pid, odds, mode):
        modes = line(self.detail)
        modes.setSpacing(4)
        self.strategy_buttons = {}
        for key, title in [
            ("safe", "保证品质"),
            ("yield", "期望产量"),
            ("manual", "手动选料"),
        ]:
            btn = QPushButton(title)
            btn.setObjectName("grade")
            btn.setCheckable(True)
            btn.setChecked(mode == key)
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _, v=key: self.select_mode(pid, v))
            self.strategy_buttons[key] = btn
            modes.addWidget(btn, 1)
        if mode != "safe":
            required = line(self.detail)
            required.addWidget(label("目标品质最低概率"))
            self.chance_input = Field()
            self.chance_input.setRange(1, 100)
            self.chance_input.setSuffix(" %")
            self.chance_input.setValue(cook.minimum(pid, self.cfg))
            self.chance_input.setKeyboardTracking(False)
            self.chance_input.setFixedWidth(92)
            self.chance_input.valueChanged.connect(
                lambda n: self.change_probability(pid, n)
            )
            required.addWidget(self.chance_input)
        info = {
            "safe": "只用目标同星主料，100% 产出该品质，保留其他星级主料。",
            "yield": "在概率达标的搭配中，优先让每格目标品质的期望份数最多。",
            "manual": "自行选择每种主料的品质。辅料不影响结果。",
        }
        self.paragraph(info[mode], "muted")
        outcome = "    ".join(
            f"{cook.GRADES[g - 1]} {float(p) * 100:g}%"
            if (p * 100).denominator == 1
            else f"{cook.GRADES[g - 1]} {float(p) * 100:.1f}%"
            for g, p in odds.items()
        )
        self.paragraph("当前配料概率 · " + outcome, "dishOdds")

    def switch_target(self, new):
        old = self.pid
        if new == old:
            self.render_detail()
            return
        self.cfg["dish_targets"][str(cook.BASE[old])] = new
        order = self.cfg["priority"]
        if old in order:
            order[order.index(old)] = new
        if old in self.ranks:
            self.ranks[new] = self.ranks.pop(old)
        for key in ("thresholds", "below"):
            data = self.cfg[key]
            if str(old) in data:
                data[str(new)] = data.pop(str(old))
            else:
                data.pop(str(new), None)
        self.pid = new
        self.sync_priority()
        self.changed()
        self.fill()

    def select_mode(self, pid, mode):
        mix = self.current_mix(pid)
        rule = self.cfg["cooking"].setdefault(str(pid), {})
        if mode == "manual":
            rule["grades"] = list(mix)
        rule["mode"] = mode
        self.changed()
        self.fill()

    def change_probability(self, pid, value):
        self.cfg["cooking"].setdefault(str(pid), {})["minimum"] = value
        self.changed()
        self.fill()

    def change_grade(self, pid, slot, grade):
        grades = list(cook.grades_for(pid, self.cfg))
        grades[slot] = grade
        self.set_mix(pid, grades)

    def set_mix(self, pid, grades):
        self.cfg["cooking"].setdefault(str(pid), {})["grades"] = list(grades)
        self.changed()
        old = self.detail_scroll.verticalScrollBar().value()
        self.fill()
        self.detail_scroll.verticalScrollBar().setValue(old)

    def change_balance(self, pid, key, value):
        rule = self.cfg["particle_balance"].setdefault(
            str(pid), {"enabled": False, "floor": 0}
        )
        rule[key] = value
        old = self.detail_scroll.verticalScrollBar().value()
        self.changed()
        self.pid = pid
        self.fill()
        self.detail_scroll.verticalScrollBar().setValue(old)

    def balance_panel(self, pid, choices):
        floor = balance_floor(self.cfg, pid)
        row = line(self.detail)
        row.addWidget(label("平均值底线", "strong"))
        row.addStretch()
        field = self.balance_input = Field()
        field.setAccessibleName("平均值底线")
        field.setRange(0, 999999999)
        field.setValue(floor)
        field.setKeyboardTracking(False)
        field.setFixedWidth(102)
        field.valueChanged.connect(lambda n: self.change_balance(pid, "floor", n))
        row.addWidget(field)
        self.paragraph(
            "自动从全部可选微粒中选库存最多的。每种至少留到底线，同量时先选消耗少的。",
            "muted",
        )
        if pid in PARTICLES:
            self.paragraph(
                "普通 → 光暗  10 换 1   ·   光暗互换  3 换 1"
                if pid >= 160009
                else "普通互换  3 换 1   ·   光暗 → 普通  1 换 1",
                "blue",
            )
        else:
            self.paragraph("每份消耗 1 个微粒。", "blue")
        if pid in self.balances:
            source, start, spend = self.balances[pid]
            self.paragraph(f"{source} · 每份消耗 {choices[source]} 个", "strong")
            self.paragraph(
                f"预计余量 {start:,} − {spend:,} = {start - spend:,}", "green"
            )

    def material_row(self, mat, qty, optional=False, slot=None):
        row = line(self.detail)
        row.addWidget(MaterialCard(mat, RARITIES.get(mat)))
        controls = QVBoxLayout()
        controls.setSpacing(3)
        row.addLayout(controls, 1)
        controls.addWidget(label(self.inventory.text(mat), "blue"))
        if self.pid in cook.BASE and self.project_mill:
            extra = self.projected[mat] - self.inventory.total[mat]
            if extra > 0:
                info = label(
                    f"待磨及在磨 +{extra:,}，合计 {self.projected[mat]:,}", "green"
                )
                info.setWordWrap(True)
                controls.addWidget(info)
        controls.addWidget(label(f"每份消耗 {qty} 个", "muted"))
        if self.pid not in mill.BASE:
            total = label("", "muted")
            total.setToolTip("按起做数量计算，实际制作会扣除保留量后按可用材料排产。")
            self.material_totals[mat] = (total, qty)
            controls.addWidget(total)
        if slot is not None:
            pid = self.pid
            combo = ComboBox()
            combo.setAccessibleName(mat + "品质")
            combo.setStyleSheet("QComboBox {padding:3px 20px 3px 5px;}")
            for grade, name in zip(cook.GRADES, cook.choices(pid)[slot], strict=True):
                combo.addItem(f"{grade}  {self.inventory.text(name)}")
            combo.setCurrentIndex(cook.grades_for(pid, self.cfg)[slot] - 1)
            combo.currentIndexChanged.connect(
                lambda n: self.change_grade(pid, slot, n + 1)
            )
            self.grade_boxes.append(combo)
            controls.addWidget(combo)
        if optional:
            choices = line(controls)
            choices.setSpacing(3)
            active = self.cfg["material_order"].get(str(self.pid), [])
            box = check(
                choices,
                "优先级" if furnace(self.pid) else "允许使用",
                mat in active,
                lambda on: self.choose_material(mat, on),
            )
            box.setAccessibleName("选用" + mat)
            rank = None
            if furnace(self.pid):
                rank = Field()
                rank.setButtonSymbols(QSpinBox.NoButtons)
                rank.setAlignment(Qt.AlignCenter)
                rank.setKeyboardTracking(False)
                rank.setFixedWidth(34)
                rank.setStyleSheet("QSpinBox {padding:2px 0px;}")
                rank.setAccessibleName(mat + "优先级")
                rank.setSpecialValueText("-")
                rank.setToolTip(
                    "同配方内按勾选顺序编号。输入已有数字可插入该位置，0 取消勾选。"
                )
                rank.valueChanged.connect(lambda n: self.move_material(mat, n))
                choices.addWidget(rank)
            self.choice_fields[mat] = (box, rank)
        limit = line(controls)
        limit.setSpacing(3)
        limit.addWidget(label("门槛", "muted"))
        field = Field()
        field.setRange(qty, 999999999)
        field.setButtonSymbols(QSpinBox.NoButtons)
        field.setStyleSheet("QSpinBox {padding:3px 5px;}")
        field.setMinimumWidth(0)
        field.setFixedWidth(68)
        field.setAccessibleName(mat + "开工门槛")
        field.setToolTip(f"填 {qty} 可用完。大于 {qty} 时，只使用超出门槛的背包材料。")
        pid = self.pid
        field.setKeyboardTracking(False)
        field.setValue(self.cfg["material_limits"].get(str(pid), {}).get(mat, 0))
        hint = label("", "muted")

        def explain(value):
            reserve = value if value > qty else 0
            hint.setText(f"至少留 {reserve:,} 个" if reserve else "可用完")
            hint.setObjectName(
                "green" if self.inventory.bag[mat] >= reserve + qty else "muted"
            )
            hint.setWordWrap(True)

        explain(field.value())
        controls.addWidget(hint)
        field.valueChanged.connect(explain)
        field.valueChanged.connect(lambda n: self.material_limit(pid, mat, n))
        limit.addWidget(field, 1)

    def choose_material(self, mat, on):
        order = self.cfg["material_order"].setdefault(str(self.pid), [])
        self.move_material(mat, len(order) + 1 if on else 0)

    def move_material(self, mat, rank):
        order = self.cfg["material_order"].setdefault(str(self.pid), [])
        if mat in order:
            order.remove(mat)
        if rank:
            order.insert(rank - 1, mat)
        self.sync_choices()
        if self.sort_col == 4:
            self.changed()
            self.fill()
            return
        self.table.item(self.ids.index(self.pid), 4).setText(
            str(capacity(PRODUCTS[self.pid], self.cfg, self.inventory))
        )
        self.changed()
        self.mixes = {}
        self.plan = self.preview_plan()
        self.update_outcome()

    def sync_choices(self):
        order = self.cfg["material_order"].get(str(self.pid), [])
        for name, (box, spin) in self.choice_fields.items():
            box.setChecked(name in order)
            if spin is None:
                continue
            spin.blockSignals(True)
            spin.setRange(0, len(order))
            spin.setValue(order.index(name) + 1 if name in order else 0)
            spin.setEnabled(name in order)
            spin.blockSignals(False)

    def material_limit(self, pid, mat, value):
        limits = self.cfg["material_limits"]
        key = str(pid)
        if value:
            limits.setdefault(key, {})[mat] = value
        elif key in limits:
            limits[key].pop(mat, None)
            if not limits[key]:
                del limits[key]
        self.changed()
        self.mixes = {}
        self.plan = self.preview_plan()
        if self.pid == pid:
            old = self.detail_scroll.verticalScrollBar().value()
            self.fill()
            self.detail_scroll.verticalScrollBar().setValue(old)

    def preview_plan(self, remaining=None):
        self.assignments = {}
        self.balances = {}
        plan_cfg = active_config(self.cfg)
        self.mill_cycle.update(plan_cfg, self.inventory)
        if self.paused:
            if remaining is not None:
                remaining.update(self.inventory.bag)
            return {
                p: self.paused
                for pid in self.cfg["priority"]
                for p in cook.targets(pid, self.cfg)
            }
        return dispatch(
            plan_cfg,
            self.mixes,
            self.inventory,
            remaining,
            cycle=self.mill_cycle,
            balances=self.balances,
            assignments=self.assignments,
        )

    def update_outcome(self):
        note = self.plan.get(self.pid, "勾选制品后参与分配")
        assigned = self.assignments.get(self.pid)
        earlier = []
        for p in self.plan:
            if p == self.pid:
                break
            if p in self.assignments:
                earlier.append(self.assignments[p])
        building = ""
        for name, (numbers, heading, _, reserved) in self.station_labels.items():
            title = name + (f" × {len(numbers)}" if len(numbers) > 1 else "")
            if assigned in numbers:
                title += f"   ·   本项使用 #{assigned:02}"
                building = name
            heading.setText(title)
            occupied = (
                sum(n in numbers for n in earlier) if self.pid in self.plan else 0
            )
            reserved.setVisible(bool(occupied))
            if occupied:
                left = sum(self.inventory.free_slots(n) for n in numbers) - occupied
                reserved.setText(f"前序预占 {occupied} 格 · 本项可用 {left} 格")
        if self.pid in cook.BASE and not self.mill_cycle.waiting and not self.paused:
            chance = cook.probability(self.pid, self.current_mix(self.pid))
            if chance * 100 < cook.minimum(self.pid, self.cfg):
                note = "目标品质概率不足，不安排生产"
            elif note.startswith("#"):
                note += " 份（总量）"
        prefix = "预分配"
        if self.pid in cook.BASE and str(cook.BASE[self.pid]) in self.cfg["dish_multi"]:
            prefix = cook.GRADES[cook.target(self.pid) - 1] + "预分配"
        self.outcome.setText(
            prefix + "   " + (building + " " if building else "") + note
        )

    def threshold(self, pid, amount, *, low=False):
        if self.updating:
            return
        if low:
            if amount or (pid in mill.BASE and self.cfg.get("mill_below")):
                self.cfg["below"][str(pid)] = amount
            else:
                self.cfg["below"].pop(str(pid), None)
        elif pid in mill.BASE:
            self.cfg["mill_starts"][str(pid)] = amount
        else:
            self.cfg["thresholds"][str(pid)] = amount
        self.changed()
        self.mixes = {}
        self.plan = self.preview_plan()
        if (
            self.sort_col in (5, 6)
            or pid in mill.BASE
            or pid in cook.BASE
            or balance_floor(self.cfg, pid) is not None
        ):
            self.pid = pid
            self.fill()
            return
        self.table.setCurrentCell(self.ids.index(pid), 2)
        self.refresh_material_totals()
        self.update_outcome()
