"""A complete home snapshot replaces the previous one, including claimed queues."""

from collections import Counter, defaultdict
from copy import copy
from pathlib import Path
from uuid import uuid4

from home_eggs import Egg
from home_sample import RECIPES

PRODUCTS = {r[0]: r for r in RECIPES}
MILL_VARIANTS = {
    (pid // 100, raw): pid
    for pid, _, tiers, _, _, _, costs in RECIPES
    if 14 in tiers
    for raw in costs
}


def stock_text(bag, pending):
    return f"{bag:,}+{pending:,}" if pending else f"{bag:,}"


def material_reserve(gates, name, cost):
    """The minimum field value is one recipe unit and means no reserve."""
    value = gates.get(name, 0)
    return value if value > cost else 0


def spendable(stock, gates, name, cost):
    return max(0, stock.get(name, 0) - material_reserve(gates, name, cost))


class Inventory:
    def __init__(
        self, bag, queues, buildings, limits=None, capacities=None, building_ids=None
    ):
        self.sample_key = None
        self.seed_slots = None
        self.crop_specs = {}
        self.seed_returns = {}
        self.growing = Counter()
        self.fields = None
        self.growth_reduction = 0
        self.extra_yield = 0
        self.satiety = None
        self.eggs = None
        self.orders = None
        self.order_refreshes = 0
        self.order_end = 0
        self.bag = Counter(bag)
        self.limits = limits or {}
        self.in_progress = Counter()
        self.mill_jobs = {}
        self.cooking_jobs = set()
        self.pending = Counter()
        self.slots = {}
        self.capacities = (
            {n: 4 for n in buildings} if capacities is None else capacities
        )
        self.completed = set()
        self.ready_eggs = set()
        self.jobs = {}
        self.cooking_inputs = {}
        self.states = defaultdict(Counter)
        self.buildings = defaultdict(list)
        self.building_ids = building_ids or {}
        for number, name in buildings.items():
            self.buildings[name].append(number)
        seen = set()
        for number, guid, pid, finished, remaining, *status in queues:
            if (number, guid) in seen:
                continue
            seen.add((number, guid))
            used, done = self.slots.get(number, (0, 0))
            # Older offline snapshots lack the Lua state. Live rows always supply it.
            state = (
                status[0]
                if status
                else (4 if finished and not remaining else 3 if finished else 1)
            )
            self.states[number][state] += 1
            self.jobs[number, guid] = (pid, finished + remaining)
            complete = state == 4 and remaining == 0 and finished > 0
            if complete and buildings.get(number) == "孵化桩":
                self.ready_eggs.add((number, guid))
            if complete and buildings.get(number) != "孵化桩":
                self.completed.add(
                    ((building_ids or {}).get(number, number), guid, pid)
                )
            self.slots[number] = (used + 1, done + int(complete))
            if pid in PRODUCTS:
                product = PRODUCTS[pid]
                job = ((building_ids or {}).get(number, number), guid, pid)
                if buildings.get(number) == "磨坊" and 14 in product[2]:
                    self.mill_jobs[job] = (pid, finished + remaining)
                if 24 in product[2]:
                    self.cooking_jobs.add(job)
                self.pending[product[1]] += finished * product[4]
                self.in_progress[product[1]] += remaining * product[4]
        self.total = self.bag.copy()
        self.total.update(self.pending)
        self.seeds = sorted(
            ((n, q) for n, q in self.bag.items() if n.endswith("种子") and q),
            key=lambda x: -x[1],
        )

    def free_slots(self, number, *, after_collection=False):
        used, done = self.slots.get(number, (0, 0))
        total = self.capacities.get(number, 0)
        return max(0, total - used + (done if after_collection else 0))

    def after_claim(self):
        """Planning only. Collect finished units, but free only completed production queues."""
        if not self.pending and not self.completed:
            return self
        preview = copy(self)
        preview.bag = self.bag.copy()
        preview.bag.update(self.pending)
        preview.pending = Counter()
        preview.slots = self.slots.copy()
        released = Counter(guid for guid, _, _ in self.completed)
        for number, (used, done) in self.slots.items():
            count = released[self.building_ids.get(number, number)]
            if count:
                preview.slots[number] = used - count, done - count
        preview.mill_jobs = {
            job: v for job, v in self.mill_jobs.items() if job not in self.completed
        }
        preview.cooking_jobs = self.cooking_jobs - self.completed
        preview.completed = set()
        return preview

    def room(self, name):
        stop = self.limits.get(name, 0) * 9 // 10
        return max(0, stop - self.total[name] - self.in_progress[name])

    def text(self, name):
        return stock_text(self.bag[name], self.pending[name])

    @classmethod
    def parse(cls, raw):
        parts = raw.strip().split("|")
        if parts[0] != "HOME" or parts[-1] != "END":
            raise ValueError("不完整的库存数据")
        bag = {}
        queues = []
        mill_inputs = {}
        cooking_inputs = {}
        buildings = {}
        capacities = {}
        building_ids = {}
        limits = {}
        seed_slots = None
        crops, growing = {}, {}
        farm = None
        satiety = None
        eggs = {}
        orders = {}
        order_count = None
        egg_count = None
        for row in parts[1:-1]:
            fields = row.split("~")
            if fields[0] == "ORDERS" and len(fields) == 4:
                end_time, refreshes, order_count = map(int, fields[1:])
            elif fields[0] == "ORDER" and len(fields) == 5:
                _, key, item, quantity, name = fields
                orders.setdefault(key, []).append((int(item), name, int(quantity)))
            elif fields[0] == "EGGS" and len(fields) == 2:
                egg_count = int(fields[1])
            elif fields[0] == "E" and len(fields) == 6:
                _, guid, quality, name, locked, traits = fields
                egg = Egg(
                    int(guid),
                    int(quality),
                    name,
                    locked != "0",
                    None
                    if traits == "?"
                    else frozenset(int(x) for x in traits.split(",") if x),
                )
                eggs[egg.guid] = egg
            elif fields[0] == "T" and len(fields) == 3:
                level, capacity = map(int, fields[1:])
                if capacity > 0 and 0 <= level <= capacity:
                    satiety = level, capacity
            elif fields[0] == "Y" and len(fields) in (7, 9):
                _, key, name, *values = fields
                grade, seconds, amount, upgrade, *returns = map(int, values)
                if (
                    name
                    and 1 <= grade <= 5
                    and seconds > 0
                    and amount > 0
                    and 0 <= upgrade <= 10000
                ):
                    crops[key] = ((name, grade), (seconds, amount, upgrade), returns)
            elif fields[0] == "G" and len(fields) == 3:
                growing[fields[1]] = int(fields[2])
            elif fields[0] == "F" and len(fields) == 4:
                farm = tuple(map(int, fields[1:]))
            elif fields == ["H", "12"]:
                seed_slots = {}
            elif fields[0] == "S" and len(fields) == 5:
                index, stars, qty = map(int, fields[1:4])
                if (
                    seed_slots is None
                    or index in seed_slots
                    or not 1 <= index <= 12
                    or not 1 <= stars <= 5
                    or qty <= 0
                ):
                    raise ValueError("种子槽位数据不完整")
                seed_slots[index] = (fields[4], stars, qty)
            elif fields[0] == "L" and len(fields) == 3:
                limits[fields[1]] = int(fields[2])
            elif fields[0] == "C" and len(fields) == 5:
                key = int(fields[1]), int(fields[2])
                cooking_inputs.setdefault(key, {})[fields[3]] = int(fields[4])
            elif fields[0] == "M" and len(fields) == 4:
                mill_inputs[int(fields[1]), int(fields[2])] = fields[3]
            elif fields[0] == "Q" and len(fields) in (6, 7):
                queues.append(tuple(map(int, fields[1:])))
            elif fields[0] == "B" and len(fields) in (3, 4, 5):
                buildings[int(fields[1])] = fields[2]
                capacities[int(fields[1])] = int(fields[3]) if len(fields) >= 4 else 4
                if len(fields) == 5:
                    building_ids[int(fields[1])] = int(fields[4])
            else:
                name, qty = fields
                bag[name] = int(qty)
        if not bag or not buildings:
            raise ValueError("家园或背包尚未加载")
        # The mill reports the base recipe for every quality, even after restart.
        for index, (station, guid, pid, *counts) in enumerate(queues):
            material = mill_inputs.get((station, guid))
            if material and buildings.get(station) == "磨坊":
                queues[index] = (
                    station,
                    guid,
                    MILL_VARIANTS.get((pid // 100, material), pid),
                    *counts,
                )
        snapshot = cls(bag, queues, buildings, limits, capacities, building_ids)
        snapshot.sample_key = raw
        snapshot.cooking_inputs = cooking_inputs
        snapshot.seed_slots = seed_slots
        if farm and 0 <= farm[1] < 10000 and min(farm) >= 0:
            snapshot.fields, snapshot.growth_reduction, snapshot.extra_yield = farm
            for key, (plant, spec, returns) in crops.items():
                if returns and min(returns) >= 0 and sum(returns) < 10000:
                    snapshot.seed_returns[plant] = tuple(returns)
                snapshot.crop_specs[plant] = spec
                if growing.get(key, 0) > 0:
                    snapshot.growing[plant] += growing[key]
        snapshot.satiety = satiety
        if order_count == len(orders):
            snapshot.orders = orders
            snapshot.order_refreshes = refreshes
            snapshot.order_end = end_time
        if egg_count == len(eggs):
            snapshot.eggs = tuple(eggs.values())
        return snapshot


class ProductionReview:
    """Recheck before each action. Keep only server-confirmed submissions across replans."""

    def __init__(self):
        self.awaiting = set()
        self.submitted = set()

    def observe(self, snapshot):
        # New completions during collection require a second pass.
        self.awaiting = snapshot.completed.copy()
        return bool(self.awaiting)

    def before_step(self, ui, make_plan):
        """UI adapter must confirm navigation, collection animation and stable reads."""
        for attempt in range(4):
            if not ui.out_of_combat():
                return None
            snapshot = ui.read_stable()
            if snapshot is None:
                return None
            previous = self.awaiting
            if not self.observe(snapshot):
                return make_plan(snapshot, self.submitted.copy())
            if attempt == 3 or (attempt and previous == self.awaiting):
                return None
            if not ui.out_of_combat() or not ui.return_to_hub():
                return None
            if not ui.out_of_combat() or not ui.collect_all():
                return None


class SnapshotReader:
    def __init__(self, root, *, worker=False):
        from bridge import Endpoint

        parent = Path(__file__).parent
        self.last_sample = None
        self.endpoint = Endpoint(root)
        module = "kibo.homeworkstock" if worker else "kibo.homestock"
        self.endpoint.folder = root / "mods" / module
        self.endpoint.manifest = self.endpoint.manifest.replace(
            b"kibo.endpoint", module.encode()
        )
        self.file = root / "state" / module / (uuid4().hex + ".txt")
        script = (parent / "home_inventory.lua").read_text("utf8")
        bridge = (
            (parent / "skill_bridge.lua")
            .read_text("utf8")
            .replace("kibo.skillscan", module)
        )
        code = (
            f"local keep=1\nlocal output='{self.file.name}'\nlocal script=[==[\nlocal worker={str(worker).lower()}\n{script}\n]==]\n"
            + bridge
        )
        self.endpoint.publish(code.encode())

    def read(self):
        if not self.file.exists():
            return None
        try:
            text = self.file.read_text("utf-8-sig")
        except (PermissionError, FileNotFoundError):
            # A sample can be exclusively held during publication. Retry next tick.
            return None
        if text.startswith("ERROR"):
            raise ValueError("游戏未能读取家园数据")
        if text.strip().endswith("|END"):
            stamp, sep, payload = text.partition("#")
            if not sep or stamp == self.last_sample:
                return None
            self.last_sample = stamp
            return Inventory.parse(payload)

    def close(self):
        self.endpoint.close()
        self.file.unlink(missing_ok=True)
