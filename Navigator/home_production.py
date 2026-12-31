"""Execute the saved workshop plan through the same mouse driver as collection."""

import json
from recovery import clock as time
from dataclasses import dataclass
from itertools import pairwise, takewhile

import win32con

import background
import home_cooking as cook
import home_dining as dining
import home_farm as farm
import home_hatch as hatch
import home_mill as mill
import home_orders as orders
import home_strip
from combat import Inputs
from home_idle import CENTER, button
from home_page import (
    PRODUCT_GROUP,
    PRODUCT_STATS,
    PRODUCTS,
    active_config,
    alternatives,
    dispatch,
    group_enabled,
    station_groups,
    product_stock,
    stock_limit,
    requires_max_button,
)
from userdata import DATA

MANAGER = "PageHomeBuildingManager"
PRODUCT = "pageProduct"
PICKER = "pageCookSelectMaterial"


@dataclass(frozen=True)
class Job:
    pid: int
    station: int
    count: int
    costs: dict
    for_order: bool = False

    def maximum(self, inv):
        """Amount shown by MAX for this recipe and the chosen materials."""
        return min([PRODUCT_STATS[self.pid][0],
                    *(inv.bag[k] // q for k, q in self.costs.items())])

    @property
    def name(self):
        return PRODUCTS[self.pid][1]

    @property
    def title(self):
        if self.pid in mill.BASE:
            return mill.title(mill.BASE[self.pid])
        return cook.dish_name(self.pid)


def releasable(inv, attempted=()):
    ready = {
        inv.building_ids.get(n, n): n
        for n in inv.slots
        if inv.free_slots(n, after_collection=True) > inv.free_slots(n)
    }
    return {
        key: ready[key[0]]
        for key in inv.completed.difference(attempted)
        if key[0] in ready
    }


def order_job(cfg, inv, excluded):
    if not cfg.get("orders"):
        return
    need = orders.shortages(inv)
    if not need:
        return
    for pid, (_, name, tiers, cap, output, _, costs) in PRODUCTS.items():
        if (
            not need.get(name)
            or pid in excluded
            or not group_enabled(cfg, PRODUCT_GROUP[pid])
        ):
            continue
        count = (need[name] + output - 1) // output
        # An order for a selected low-stock product can share the normal
        # full batch. Order-only recipes keep their exact requested amount.
        limit = stock_limit(cfg, pid)
        if limit and product_stock(cfg, inv, pid) >= limit:
            continue
        if limit and (pid in cfg["priority"] or mill.BASE.get(pid) in cfg.get("mill", ())):
            count = PRODUCT_STATS[pid][0]
        if pid in mill.BASE:
            # Orders respect the same mill minimum and wheat reserve.
            batch = mill.plan(
                dict(cfg, mill=[mill.BASE[pid]]),
                inv.bag,
                1,
                inv,
                excluded=set(mill.BASE) - {pid},
            )
            if batch:
                for n in inv.buildings.get("磨坊", []):
                    if inv.free_slots(n):
                        return Job(pid, n, min(count, batch[0].count), costs, True)
            continue
        # Orders change priority. The same batch and inventory gates still apply.
        plan = dict(
            cfg,
            priority=[pid],
            dish_multi={str(cook.BASE.get(pid)): [pid]},
        )
        batches = {}
        dispatch(plan, inventory=inv, cycle=mill.Cycle(), batches=batches)
        if pid in batches:
            station, maximum, materials = batches[pid]
            return Job(pid, station, min(maximum, count), materials, True)


def next_job(
    cfg, inv, cycle, done, skipped, preferred=(), attempted=(), *, working_station=None
):
    # A finished queue elsewhere does not invalidate the open recipe. Dispatch
    # still uses real free slots and bag stock, never projected harvests.
    ready = releasable(inv, attempted)
    if not cfg.get("master") or (
        ready and (working_station is None or working_station in ready.values())
    ):
        return None
    cfg = active_config(cfg)
    urgent = order_job(cfg, inv, done | skipped)
    if urgent:
        return urgent
    # Emergency food is evaluated before waiting for flour, normal recipe
    # priorities and any preference for the currently open workshop.
    satiety = cfg.get("_satiety") or inv.satiety
    if satiety and cfg.get("dining", {}).get("enabled") and dining.CAKE not in skipped:
        gates = cfg.get("material_limits", {}).get(str(dining.CAKE), {})
        order = dining.cake_job(cfg["dining"], inv, *satiety, dining.CAKE_SCORE, gates)
        limit = stock_limit(cfg, dining.CAKE)
        if (order and order[1] >= cook.start_count(dining.CAKE, cfg)
                and (not limit or product_stock(cfg, inv, dining.CAKE) < limit)):
            return Job(dining.CAKE, *order, {dining.WHEAT: 4})
    cycle.update(cfg, inv)
    batches = {}
    dispatch(cfg, inventory=inv, cycle=cycle, batches=batches, excluded=done | skipped)
    stations = [n for n in inv.buildings.get("磨坊", []) if inv.free_slots(n)]
    if stations and cfg.get("mill"):
        plan = cycle.plan(cfg, inv.bag, 1, inv, excluded=skipped)
        if plan:
            b = plan[0]
            batches[b.pid] = (stations[0], b.count, {b.raw: b.cost})
    # Keep the current workshop open while it can still run a planned recipe.
    # The initial dispatch already reserved shared ingredients in priority order.
    for station in preferred:
        if not inv.free_slots(station):
            continue
        for pid, (_, count, costs) in batches.items():
            groups = station_groups(inv, PRODUCTS[pid][2])
            if any(station in numbers for numbers in groups.values()):
                job = Job(pid, station, count, costs)
                if count < job.maximum(inv):
                    # A prior recipe can own part of this batch's stock.
                    # Avoid scrolling back to refill the same building, and
                    # never turn that reservation into a typed quantity.
                    owners = iter(batches)
                    if any(costs.keys() & batches[other][2].keys()
                           for other in takewhile(lambda other: other != pid, owners)):
                        continue
                return job
    if batches:
        pid = next(iter(batches))
        return Job(pid, *batches[pid])


def material_slots(job):
    if job.pid in cook.BASE:
        return [
            next(k for k in choices if k in job.costs)
            for choices in cook.choices(job.pid)
        ]
    if job.pid in mill.BASE and job.pid != mill.SALT:
        return list(job.costs)
    options = alternatives(job.pid)
    return [k for k in job.costs if k in options]


def slot_targets(job, rows):
    names = material_slots(job)
    targets = dict(enumerate(names, 1))
    # Alchemy's two herb slots are interchangeable. Retain a matching herb
    # even when the game put it in a different order from the planner.
    if job.pid == 1600023:
        keep = {}
        for slot in targets:
            for name in names:
                if name not in keep.values() and button(rows, f"@mat{slot}={name}"):
                    keep[slot] = name
        missing = iter(n for n in names if n not in keep.values())
        targets = {i: keep[i] if i in keep else next(missing) for i in targets}
    return targets


def output_pid(job):
    if job.pid not in cook.BASE:
        return job.pid
    grades = tuple(
        choices.index(name) + 1
        for choices, name in zip(
            cook.choices(job.pid), material_slots(job), strict=True
        )
    )
    return cook.BASE[job.pid] + min(cook.distribution(job.pid, grades)) - 1


def fits(stock, amount):
    if stock.endswith("万"):
        return abs(amount - round(float(stock[:-1]) * 10000)) < 1000
    return stock == str(amount)


def confirmed(job, before, after):
    for key, (pid, count) in after.jobs.items():
        if key[0] != job.station or key in before.jobs or count != job.count:
            continue
        if job.pid in cook.BASE:
            if cook.BASE.get(pid) != cook.BASE[job.pid]:
                continue
            # The server stores the base dish ID even for a high-quality mix.
            inputs = after.cooking_inputs.get(key)
            if inputs:
                if all(
                    inputs.get(k) == job.costs[k] for k in material_slots(job)
                ) and all(job.costs.get(k) == q for k, q in inputs.items()):
                    return True
                continue
        if pid == output_pid(job):
            return True
    return False


def matches(job, rows, inv, *, ready=True, verified=False):
    keys = {k for k, _, _ in rows}
    if any(
        k.startswith("@mat") and "=" in k and k.split("=", 1)[1] not in job.costs
        for k in keys
    ):
        return False
    if "=" + PRODUCTS[output_pid(job)][1] not in keys or "@start" not in keys:
        return False
    if (
        ready
        and "x" + str(job.count) not in keys
        and (
            PRODUCT_STATS[job.pid][0] != 1
            or job.count != 1
            or any(k.startswith("x") for k in keys)
        )
    ):
        return False
    if any(inv.bag[k] < q * job.count for k, q in job.costs.items()):
        return False
    options = alternatives(job.pid)
    if options or job.pid in cook.BASE or job.pid in mill.BASE:
        factor = (
            job.count
            if ready
            else next(
                (int(k[1:]) for k in keys if k.startswith("x") and k[1:].isdigit()), 1
            )
        )
        ratios = [k[1:].split("/") for k, _, _ in rows if k.startswith("!")]
        if len(ratios) != len(job.costs):
            return False
        remaining = set(job.costs)
        for stock, need in ratios:
            candidates = {
                k
                for k, v in (options | job.costs).items()
                if v * factor == int(need) and fits(stock, inv.bag[k])
            }
            if verified:
                candidates &= remaining
            if (
                not candidates
                or (not verified and len(candidates) != 1)
                or not candidates <= remaining
            ):
                return False
            remaining.remove(next(iter(candidates)))
    return True


class BuildingGrid:
    """Use actual visible tile coordinates, then the manager's NO. order."""

    def __init__(self):
        self.visible = ()
        self.direction = 0

    def observe(self, rows):
        tiles = sorted((y, x, int(k[1:])) for k, x, y in rows
                       if k.startswith("#") and k[1:].isdigit())
        visible = tuple(dict.fromkeys(n for _, _, n in tiles))
        if visible:
            if self.visible and min(visible) != min(self.visible):
                self.direction = 1 if min(visible) > min(self.visible) else -1
            self.visible = visible

    def order(self, stock, current=None, refill=()):
        # Inventory numbers come from the same hub tab list as NO. labels.
        # Do not jump back to a just-collected slot on an earlier screen.
        numbers = sorted(stock.capacities)
        first = [current] if current is not None else []
        if not self.visible:
            return list(dict.fromkeys([*first, *refill, *numbers]))
        visible = self.visible
        before = [n for n in reversed(numbers) if n < min(visible)]
        after = [n for n in numbers if n > max(visible)]
        between = [n for n in numbers if min(visible) <= n <= max(visible) and n not in visible]
        down = self.direction > 0 or (not self.direction and len(after) <= len(before))
        sides = (after, before) if down else (before, after)
        return list(dict.fromkeys([*first, *visible, *between, *sides[0], *sides[1]]))


class Workshop:
    def __init__(self, visit):
        self.v = visit
        self.station = None
        self.previous = None
        self.in_manager = False
        self.grid = BuildingGrid()

    def read_grid(self):
        self.manager()
        _, rows = self.view(MANAGER, "@grid")
        self.grid.observe(rows)

    def close_page(self, page, target):
        # A visible button can still be locked during the opening animation.
        for attempt in range(2):
            # Egg tiles and queue countdowns can keep changing even though
            # the return control is stable. Only Esc is sent on this screen.
            frame, _ = self.v.observe(
                lambda t, r: t == target or (t == page and button(r, "@back")),
                stable=lambda a, b: button(a, "@back") == button(b, "@back"),
            )
            if frame.top_page == target:
                return
            self.v.driver.key(win32con.VK_ESCAPE)
            try:
                self.v.observe(
                    lambda t, r: t == target, timeout=1.4 if not attempt else 5,
                    first=True,
                )
                return
            except TimeoutError:
                if attempt:
                    raise

    def manager(self):
        if self.station is not None:
            self.close_page(PRODUCT, MANAGER)
            self.station = self.previous = None
        elif not self.in_manager:
            self.tap(CENTER, "@manage")
        self.in_manager = True

    def collect_slots(self, inv):
        if not releasable(inv, self.v.claimed_slots):
            return inv
        self.manager()
        inv = self.v.stock()
        ready = releasable(inv, self.v.claimed_slots)
        if not ready:
            return inv
        frame, rows = self.view(MANAGER, "@claim")
        self.v.claimed_slots.update(ready)
        self.v.log("家园 · 复核整格完成 " + "、".join(f"#{n}" for n in ready.values()))
        self.v.claim(frame, button(rows, "@claim"), "@claim")
        current = self.v.stock()
        deadline = time.monotonic() + 2
        while current.completed.intersection(ready) and time.monotonic() < deadline:
            current = self.v.stock()
        self.v.log(
            f"家园 · 建筑管理收取后待收 {len(inv.completed)} → {len(current.completed)} 格"
        )
        return current

    def view(self, page, required=None, *, first=False, stable=None):
        return self.v.observe(
            lambda top, rows: (
                top == page and (not required or any(k == required for k, _, _ in rows))
            ),
            first=first,
            stable=stable,
        )

    def tap(self, page, key):
        frame, rows = self.view(page, key)
        self.v.click(frame, button(rows, key))

    def locate(self, page, key, area):
        prefix = "#" if page == MANAGER else ":"

        def tiles(rows):
            return [(k, x, y) for k, x, y in rows if k.startswith(prefix)]

        def settled(old, new):
            if button(old, area) != button(new, area):
                return False
            a, b = tiles(old), tiles(new)
            return (
                bool(a)
                and len(a) == len(b)
                and all(
                    left[:2] == right[:2] and abs(left[2] - right[2]) <= 2
                    for left, right in zip(a, b)
                )
            )

        previous = None
        reversed_list = False
        for _ in range(20):
            frame, rows = self.v.observe(
                lambda top, items: top == page and button(items, area) is not None,
                stable=settled,
            )
            if page == MANAGER:
                self.grid.observe(rows)
            pt = button(rows, key)
            if pt:
                self.v.click(frame, pt)
                return True
            if previous and settled(previous, rows):
                if page != PRODUCT or reversed_list:
                    break
                reversed_list = True
            previous = rows
            ys = sorted({y for _, _, y in tiles(rows)})
            steps = [b - a for a, b in pairwise(ys) if b - a > frame.height * 0.06]
            stride = min(steps) if steps else frame.height * 0.28
            distance = min(frame.height * 0.4, max(1, len(ys) - 1) * stride)
            if not reversed_list:
                distance *= -1
            if page == MANAGER:
                numbers = [int(k[1:]) for k, _, _ in rows if k.startswith("#")]
                if numbers:
                    target = int(key[1:])
                    if min(numbers) < target < max(numbers):
                        return False
                    direction = 1 if target < min(numbers) else -1
                    columns = len({x for _, x, _ in tiles(rows)})
                    gap = min(abs(n - target) for n in numbers)
                    lines = min(max(1, len(ys) - 1), 1 + (gap - 1) // columns)
                    distance = direction * min(frame.height * 0.56, lines * stride)
            self.v.driver.drag_list(
                frame,
                button(rows, area),
                round(distance),
                button(rows, "@blank"),
            )
        return False

    def choose(self, slot, name, inv):
        self.tap(PRODUCT, "@swap" + str(slot))

        def candidate(key):
            return key.startswith("?") and fits(key[1:].split("/")[0], inv.bag[name])

        for frame, rows in home_strip.scan(self, PICKER, "@choices", candidate):
            if button(rows, "=" + name):
                self.tap(PICKER, "@cancel")
                return True
            for key, x, y in rows:
                if not candidate(key):
                    continue
                self.v.click(frame, (x, y), delay=0.1)
                frame, updated = self.view(PICKER, "@choices")
                if button(updated, "=" + name):
                    self.tap(PICKER, "@use")
                    self.v.log(f"家园 · 原料位 {slot} 已选择 {name}")
                    return True
        self.tap(PICKER, "@cancel")
        self.v.log(f"家园 · 未找到指定原料 {name}")
        return False

    def prepare(self, job, inv):
        if self.station != job.station:
            self.manager()
            if not self.locate(MANAGER, "#" + str(job.station), "@grid"):
                return False
            self.station = job.station
        frame, rows = self.view(PRODUCT, "@start")
        self.previous = None
        tab = "商品" if PRODUCT_GROUP[job.pid] == "工艺" else "全部"
        if button(rows, "@" + tab) and not button(rows, "@selected" + tab):
            self.tap(PRODUCT, "@" + tab)
            frame, rows = self.view(PRODUCT, "@selected" + tab)
        same_family = job.pid in mill.BASE or job.pid in cook.BASE
        if not button(rows, "=" + job.name) and not (
            same_family
            and any(button(rows, "=" + grade + job.title) for grade in cook.GRADES)
        ):
            if not self.locate(PRODUCT, ":" + job.title, "@recipes"):
                return False
            frame, rows = self.view(PRODUCT, "@start")
        if any(inv.bag[k] < q * job.count for k, q in job.costs.items()):
            return False
        for slot, name in slot_targets(job, rows).items():
            if button(rows, f"@mat{slot}={name}"):
                self.v.log(f"家园 · 已选 {name}，沿用当前材料")
                continue
            if not button(rows, "@swap" + str(slot)) or not self.choose(
                slot, name, inv
            ):
                return False
            frame, rows = self.view(PRODUCT, "@start")
        if matches(job, rows, inv, verified=True):
            return True
        if not matches(job, rows, inv, ready=False, verified=True):
            return False
        return self.set_count(job, inv, frame, rows)

    def set_count(self, job, inv, frame, rows):
        maximum = job.maximum(inv)
        if job.count > maximum:
            return False
        if job.count == maximum:
            point = button(rows, "@max")
            if point:
                self.v.log(f"家园 · {job.name} 点击 MAX × {maximum}")
                self.v.click(frame, point, delay=0.08)
                return True
            if requires_max_button(job.pid):
                self.v.log(f"家园 · {job.name} 未读到 MAX，暂不提交")
                return False
        # Only a real cap (reserves, capacity or an exact order) should
        # require editing a low-stock batch. Never type around a missed MAX.
        return self.enter_count(job, rows)

    def background_count(self, page, target, anchor):
        kind = {"pageHomeCropBox": 1, PRODUCT: 2}[page]
        for _ in range(2):
            frame, rows = self.view(page, anchor)
            key = next(
                (k for k, _, _ in rows if k.startswith("x") and k[1:].isdigit()), None
            )
            if not key:
                return False
            if key == f"x{target}" and not button(rows, "@focused"):
                return True
            if not button(rows, "@focused"):
                self.v.click(frame, button(rows, key), delay=0.15)
            try:
                self.v.observe(
                    lambda t, r: (
                        t == page and button(r, anchor) and button(r, "@focused")
                    ),
                    timeout=1.2,
                )
            except TimeoutError:
                continue
            self.v.driver.guard()
            background.channel.send("quantity", target, kind, int(key[1:]))
            try:
                self.v.observe(
                    lambda t, r: (
                        t == page
                        and button(r, anchor)
                        and button(r, f"x{target}")
                        and not button(r, "@focused")
                    ),
                    timeout=1.2,
                )
                return True
            except TimeoutError:
                continue
        return False

    def enter_count(self, job, rows):
        key = next(
            (k for k, _, _ in rows if k.startswith("x") and k[1:].isdigit()), None
        )
        if not key:
            return False
        self.v.log(f"家园 · {job.name} 按本批计划输入 {job.count} 份")
        if background.enabled:
            return self.background_count(PRODUCT, job.count, "@start")
        self.tap(PRODUCT, key)
        # Deleting the last digit inserts a new 1. Replace the entire selection.
        self.view(PRODUCT, "@focused")
        controls = Inputs(self.v.driver)
        try:
            controls.press(win32con.VK_CONTROL)
            self.v.driver.key(ord("A"))
        finally:
            controls.clear()
        for code in (*map(ord, str(job.count)), win32con.VK_RETURN):
            self.view(PRODUCT, "@focused")
            self.v.driver.key(code)
        return True

    def back(self):
        if self.in_manager:
            self.manager()
            self.close_page(MANAGER, CENTER)
            self.in_manager = False
            self.grid.visible = ()
            self.grid.direction = 0
            self.v.hub()


def runtime_config(cfg):
    """Use identical category filters and dining overrides before and after entering."""
    mill.migrate(cfg)
    cfg = active_config(cfg)
    rule = cfg["dining"] = dining.settings(cfg.get("dining"))
    if rule["enabled"] and rule["bake"]:
        cfg["priority"] = [
            pid for pid in cfg["priority"] if cook.BASE.get(pid) != dining.CAKE
        ]
    return cfg


def produce(visit, inv, *, cycle=None):
    path = DATA / "home_preview.json"
    if not path.is_file():
        return
    saved = path.read_bytes()
    cfg = json.loads(saved)
    if not cfg.get("master"):
        return
    cfg = runtime_config(cfg)
    ui = Workshop(visit)
    if cfg.get("orders") and (not orders.current(inv) or orders.action(inv)):
        inv = orders.process(ui, lambda: path.read_bytes() == saved)
    rule = cfg["dining"]
    if 0 in cfg.get("buildings", []):
        rotation = farm.Rotation(DATA / "home_farm_daily")
        if inv.seed_slots is None or farm.next_seed(lambda: inv, cfg, rotation):
            farm.replenish(ui, cfg, rotation, lambda: path.read_bytes() == saved)
            inv = visit.stock()
        else:
            plan = farm.schedule(inv, cfg)
            visit.log(f"小屋 · 已占 {len(inv.seed_slots)}/12 格 · {plan.warning or f'预计可耕种 {plan.hours:.1f} 小时'}")
    if rule["enabled"]:
        inv, cfg["_satiety"] = dining.refill(ui, rule, inv)
    grid = ui.grid = BuildingGrid()
    visited_hatcheries = set()
    # The scheduler creates a fresh worker for each check. Keep the original
    # queue count until the last queue in this batch has been claimed.
    if cycle is None:
        cycle = mill.Cycle(DATA / "home_mill_cycle.json")
    made, skipped = set(), set()
    attempted = set()
    refill = []
    active_station = None
    conflicts = 0
    confirmed_at = 0

    def plan(stock, station):
        preferred = grid.order(stock, station, refill)
        return next_job(
            cfg,
            stock,
            cycle,
            set(),
            skipped,
            preferred,
            attempted,
            working_station=station,
        )

    for _ in range(sum(inv.capacities.values()) + len(inv.buildings.get("孵化桩", ()))
                   + len(cfg["priority"]) + 4):
        visit.driver.deadline = time.monotonic() + 95
        if path.read_bytes() != saved:
            visit.log("家园 · 配置已变更，本轮停止制作")
            break
        refill = [n for n in refill if inv.free_slots(n)]
        job = plan(inv, active_station)
        ready = releasable(inv, attempted)
        if ready and (not job or job.station != active_station):
            before = inv
            inv = ui.collect_slots(inv)
            attempted.update(ready)
            active_station = None
            for n in inv.capacities:
                gained = inv.free_slots(n) - before.free_slots(n)
                if gained > 0:
                    visit.log(f"家园 · #{n} 已腾出 {gained} 格，优先补产")
                    if n not in refill:
                        refill.append(n)
            skipped.clear()
            if releasable(inv, attempted):
                continue
            if cfg.get("orders") and orders.action(inv):
                inv = orders.process(ui, lambda: path.read_bytes() == saved)
                if releasable(inv, attempted):
                    continue
            if (
                rule["enabled"]
                and dining.candidates(rule, inv)
                and cfg["_satiety"][0] < dining.target(rule, cfg["_satiety"][1])
            ):
                ui.back()
                inv, cfg["_satiety"] = dining.refill(ui, rule, inv)
                if releasable(inv, attempted):
                    continue
            job = plan(inv, None)
        elif ready:
            visit.log(f"家园 · 其他建筑有待收，先继续 #{active_station} 制作")
        hatcheries = set(hatch.pending_stations(inv, cfg.get("eggs"))) - visited_hatcheries
        if (job or hatcheries) and not grid.visible and active_station is None:
            ui.read_grid()
            job = plan(inv, None)
        if hatcheries and not (job and (job.for_order or (rule["bake"] and job.pid == dining.CAKE))):
            order = grid.order(inv, active_station, refill)
            first = next((n for n in order if n in hatcheries or (job and n == job.station)), None)
            if first in hatcheries:
                visited_hatcheries.add(first)
                inv = hatch.run(ui, inv, cfg.get("eggs"), lambda: path.read_bytes() == saved, only=first)
                active_station = None
                continue
        if not job:
            if cycle.waiting:
                visit.log(f"家园 · 料理等待磨坊，{cycle.note}")
            for n in refill:
                visit.log(
                    f"家园 · #{n} 仍有 {inv.free_slots(n)} 格，无满足当前规则的制品"
                )
            visit.log(f"家园 · 本轮已确认 {len(made)} 种制品，暂无其他可执行配方")
            break
        task = (
            "订单优先补产"
            if job.for_order
            else "餐桌优先制饼"
            if job.pid == dining.CAKE and rule["bake"]
            else "准备"
        )
        visit.log(f"家园 · {task} #{job.station} {job.name} × {job.count}")
        repeat = ui.previous == job
        if repeat:
            frame, rows = ui.view(PRODUCT, "@start", first=True)
            repeat = matches(job, rows, inv, verified=True)
        if repeat:
            visit.log(f"家园 · 沿用当前配方和数量，继续生产 {job.name}")
            prepared = True
            # The last queue confirmation is also the next batch's stock check
            # when no navigation or input intervened. Prefer any newer sample.
            if time.monotonic() - confirmed_at <= 0.25:
                current = visit.reader.read() or inv
            else:
                current = visit.stock()
        else:
            prepared = ui.prepare(job, inv)
            current = visit.stock()
        if plan(current, job.station) != job:
            inv = current
            conflicts += 1
            visit.log("家园 · 队列或库存改变，重新核算")
            if conflicts >= 4:
                break
            continue
        if prepared and not repeat:
            frame, rows = ui.view(PRODUCT, "@start")
        # Some screens retain the previous quantity or ignore MAX during a transition.
        if (
            prepared
            and not matches(job, rows, current, verified=True)
            and matches(job, rows, current, ready=False, verified=True)
            and (ui.set_count(job, current, frame, rows) if requires_max_button(job.pid)
                 else ui.enter_count(job, rows))
        ):
            current = visit.stock()
            if plan(current, job.station) != job:
                inv = current
                conflicts += 1
                visit.log("家园 · 调整数量后队列或库存改变，重新核算")
                if conflicts >= 4:
                    break
                continue
            frame, rows = ui.view(PRODUCT, "@start")
        if not prepared or not matches(job, rows, current, verified=True):
            actual = (
                [k for k, _, _ in rows if k.startswith(("=", "@mat", "x", "!"))]
                if prepared
                else []
            )
            visit.log(
                f"家园 · 未核实 {job.name} × {job.count}，界面 {actual}，跳过该品质"
            )
            skipped.add(job.pid)
            inv = current
            continue
        if path.read_bytes() != saved:
            break
        visit.click(frame, button(rows, "@start"), delay=0, rapid=True)
        # Wait for the server without clicking a second time. Two fast reads
        # can both precede the queue update.
        deadline = time.monotonic() + 4
        while True:
            inv = visit.stock(confirming=True)
            if confirmed(job, current, inv) or time.monotonic() >= deadline:
                break
        if not confirmed(job, current, inv):
            visit.log(f"家园 · 未确认 {job.name} 新队列，停止本轮，避免重复提交")
            break
        ui.previous = job
        active_station = job.station
        confirmed_at = time.monotonic()
        conflicts = 0
        made.add(job.pid)
        label = PRODUCTS[output_pid(job)][1]
        if label != job.name:
            label = f"{label}（目标 {job.name}，实际品质以收获为准）"
        visit.log(f"家园 · 已确认入队 #{job.station} {label} × {job.count}")
    ui.back()
