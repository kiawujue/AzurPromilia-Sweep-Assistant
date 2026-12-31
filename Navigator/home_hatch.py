"""Hatchery input uses visible tiles, selected egg GUIDs and the white card only."""

from recovery import clock as time

import win32con

import home_eggs as eggs
from home_idle import button
from model import read

PRODUCT = "pageProduct"
CARDS = "pageSelectCard"
ANIMATION = {"pageExclusive", "pageGetPet"}
REWARD_RETRY = 0.22
REWARD_ESCAPE = 0.52
TRANSITION_GUARD = 0.35
CLAIM_ACK_SECONDS = 3.5
WHITE = "@card1000001"


def finished_eggs(inv, station):
    return frozenset(guid for n, guid in inv.ready_eggs if n == station)


def queue_state(inv, station):
    jobs = tuple((guid, job) for (n, guid), job in inv.jobs.items() if n == station)
    return jobs, finished_eggs(inv, station)


class ClaimUnconfirmed(RuntimeError):
    """Still on the original station, with no reward or queue acknowledgement."""

    def __init__(self, station, pending):
        super().__init__(f"孵蛋 · #{station} 未确认领取完成，停止点击第一格")
        self.pending = pending


def collect_first(ui, frame, rows, station, inv, active, *, expected=None):
    """Claim once per queue entry. Advance each reward page as soon as it opens."""
    first = button(rows, "@firstBasket")
    if first is None:
        raise RuntimeError(f"孵蛋 · #{station} 未找到第一格领取图标")
    visit = ui.v
    driver = visit.driver
    size = frame.width, frame.height
    guid = inv.building_ids[station]
    building = f"@building{guid}"
    waiting = None
    sent_at = None
    unchanged = 0
    settled_at = None
    last_animation = None
    reward_since = None
    attempts = 0
    deadline = time.monotonic() + 20

    def safe(f):
        return (
            f.in_battle is False
            and (f.width, f.height) == size
            and (f.top_page in ANIMATION or f.top_page == PRODUCT)
        )

    def ready(f):
        if not safe(f) or f.top_page != PRODUCT or not active():
            return False
        # A receipt can arrive while the pointer is moving.
        if refresh() and queue_state(inv, station) != target:
            return False
        sample = visit.labels_now()
        return (
            sample
            and sample[1] == PRODUCT
            and button(sample[2], building)
            and button(sample[2], "@firstBasket") == first
        )

    def on_reward(f):
        return safe(f) and f.top_page == last_animation and active()

    def refresh():
        nonlocal inv
        fresh = visit.reader.read()
        if fresh is not None:
            if fresh.building_ids.get(station) != guid:
                raise RuntimeError("孵蛋 · 孵化桩编号变化，停止领取")
            inv = fresh
        return fresh is not None

    while time.monotonic() < deadline:
        driver.pause(0.025)
        current = read()
        if not safe(current) or not active():
            raise RuntimeError(f"孵蛋 · 页面或配置变化，停止领取 · {current.top_page}")
        now = time.monotonic()
        if current.top_page in ANIMATION:
            settled_at = None
            if waiting is None:
                raise RuntimeError("孵蛋 · 尚未领取就出现动画，停止点击")
            if current.top_page != last_animation:
                last_animation = current.top_page
                reward_since = now
                attempts = 0
            age = now - reward_since
            # Click the blank area, never the queue beneath a fading overlay.
            # The result page can ignore the first press during its fade-in.
            result = current.top_page == "pageGetPet"
            if attempts == 0 or (result and attempts == 1 and age >= REWARD_RETRY):
                blank = round(current.width * 0.5), round(current.height * 0.94)
                if driver.click(current, blank, rapid=True, verify=on_reward):
                    attempts += 1
            elif result and attempts == 2 and age >= REWARD_ESCAPE and on_reward(read()):
                driver.key(win32con.VK_ESCAPE)
                attempts += 1
            continue
        sample = visit.labels_now()
        if not sample or sample[1] != PRODUCT or not button(sample[2], building):
            unchanged = 0
            continue
        if not refresh():
            continue
        used, pending = inv.slots.get(station, (0, 0))
        basket = button(sample[2], "@firstBasket")
        state = queue_state(inv, station)
        done = state[1]
        if expected is not None and state != expected:
            raise ClaimUnconfirmed(station, None)
        if waiting is not None:
            # A second egg may mature while the reward is open. Compare
            # completed queue IDs as well as occupied and finished counts.
            if used >= waiting[0] and pending >= waiting[1] and waiting[2] <= done:
                if not last_animation and basket == first and state == target:
                    unchanged += 1
                    if unchanged >= 3 and now - sent_at >= CLAIM_ACK_SECONDS:
                        raise ClaimUnconfirmed(station, target)
                else:
                    unchanged = 0
                continue
            # A one-frame product page can separate the two reward layers.
            # Once the actual result has closed, there is no fixed cooldown.
            if last_animation != "pageGetPet":
                if settled_at is None:
                    settled_at = now
                if now - settled_at < TRANSITION_GUARD:
                    continue
        if not pending:
            if basket is None:
                visit.log(f"孵蛋 · #{station} 已领完")
                return inv
            continue
        if not basket or not done:
            continue
        # Allow the pointer to settle on the actual live basket, including
        # after the queue shifts. Reward overlays still use rapid clicks.
        first = basket
        target = state
        if not driver.click(current, first, rapid=False, verify=ready):
            continue
        expected = None
        waiting = used, pending, done
        sent_at = time.monotonic()
        unchanged = 0
        settled_at = last_animation = reward_since = None
        deadline = time.monotonic() + 20
        visit.log(f"孵蛋 · #{station} 已点击第一格，待领 {pending} 枚，等待队列更新")
    # If the original product page is still open, skip this hatchery on
    # stale UI, missing snapshots or an animation without a queue receipt.
    # An unexpected overlay must never receive navigation keystrokes.
    sample = visit.labels_now()
    if (current.top_page == PRODUCT and sample and sample[1] == PRODUCT
            and button(sample[2], building)):
        raise ClaimUnconfirmed(station, None)
    raise RuntimeError(f"孵蛋 · #{station} 未确认领取完成，当前页面 {current.top_page}")


def white_card(ui, rows, count):
    if button(rows, WHITE):
        return True
    if not button(rows, "@cardPicker"):
        return False
    ui.tap(PRODUCT, "@cardPicker")
    frame, choices = ui.view(CARDS, "@cancel")
    for key, x, y in choices:
        if key == "?" + str(count):
            ui.v.click(frame, (x, y))
            frame, selected = ui.view(CARDS, "@cancel")
            if button(selected, "=" + eggs.WHITE_CARD) and button(selected, "@use"):
                ui.tap(CARDS, "@use")
                return True
    ui.tap(CARDS, "@cancel")
    return False


def start(ui, station, egg, inv, active):
    selected = "@eggSelected" + str(egg.guid)
    building = "@building" + str(inv.building_ids[station])
    _, rows = ui.view(PRODUCT, building)
    if not button(rows, selected):
        if not ui.locate(PRODUCT, ":egg" + str(egg.guid), "@eggGrid"):
            return None
        _, rows = ui.view(PRODUCT, building)
    if not button(rows, selected) or not white_card(ui, rows, inv.bag[eggs.WHITE_CARD]):
        return None
    before = ui.v.stock()
    if (
        not before.free_slots(station)
        or egg not in (before.eggs or ())
        or before.bag[eggs.WHITE_CARD] < 1
    ):
        return None
    frame, rows = ui.view(PRODUCT, building)
    if (
        not all(button(rows, k) for k in (selected, WHITE, "=" + egg.name, "@开始孵化"))
        or not active()
    ):
        return None
    ui.v.click(frame, button(rows, "@开始孵化"), delay=0.18)
    end = time.monotonic() + 4
    prompted = False
    while time.monotonic() < end:
        if not prompted and read().top_page == "pageCommonTip":
            tip, choices = ui.view("pageCommonTip", "@cancel")
            if (
                not button(choices, "@whiteOnly")
                or not button(choices, "@confirm")
                or not active()
            ):
                ui.v.click(tip, button(choices, "@cancel"))
                return None
            ui.v.click(tip, button(choices, "@confirm"), delay=0.2)
            prompted = True
        after = ui.v.stock()
        if (
            after.eggs is not None
            and not any(e.guid == egg.guid for e in after.eggs)
            and after.free_slots(station) < before.free_slots(station)
            and after.bag[eggs.WHITE_CARD] == before.bag[eggs.WHITE_CARD] - 1
        ):
            return after
    return None


def pending_stations(inv, config):
    rule = eggs.settings(config)
    if not rule["order"]:
        return []
    jobs = eggs.plan(inv, rule)[2]
    return [n for n in inv.buildings.get("孵化桩", []) if n in inv.building_ids
            and (inv.slots.get(n, (0, 0))[1] or (inv.free_slots(n) and jobs))]


def claim_ready(ui, station, inv, active):
    """Retry a missed press only after reopening and matching the same queue."""
    guid = inv.building_ids[station]
    building = f"@building{guid}"
    expected = None
    for attempt in range(2):
        try:
            frame, rows = ui.v.observe(
                lambda page, r: page == PRODUCT and button(r, building) and button(r, "@firstBasket"),
                stable=lambda before, after: button(before, "@firstBasket") == button(after, "@firstBasket"),
                timeout=3,
            )
        except TimeoutError:
            # Do not send a blind Esc into an unexpected overlay.
            ui.view(PRODUCT, building)
            ui.v.log(f"孵蛋 · #{station} 未看到第一格领取图标，本轮跳过")
            return ui.v.stock(), False
        try:
            return collect_first(ui, frame, rows, station, inv, active, expected=expected), True
        except ClaimUnconfirmed as exc:
            if attempt or not exc.pending or not active():
                inv = ui.v.stock()
                if inv.building_ids.get(station) == guid and not inv.slots.get(station, (0, 0))[1]:
                    ui.v.log(f"孵蛋 · #{station} 复核已领完")
                    return inv, True
                ui.v.log(f"孵蛋 · #{station} 仍无领取回执，保留待领，继续其他建筑")
                return inv, False
            ui.v.log(f"孵蛋 · #{station} 点击无回执，重新打开并核对队列")
            ui.manager()
            if not active() or not ui.locate("PageHomeBuildingManager", "#" + str(station), "@grid"):
                return ui.v.stock(), False
            ui.station = station
            ui.view(PRODUCT, building)
            inv = ui.v.stock()
            if inv.building_ids.get(station) != guid:
                raise RuntimeError("孵蛋 · 孵化桩编号变化，停止领取")
            expected = exc.pending
            if queue_state(inv, station) != expected:
                ui.v.log(f"孵蛋 · #{station} 队列已变，取消重试")
                return inv, not inv.slots.get(station, (0, 0))[1]
            if not active():
                return inv, False


def run(ui, inv, config, active, *, only=None):
    rule = eggs.settings(config)
    stations = pending_stations(inv, config)
    # Within a hatchery always clear completed eggs before assigning a new one.
    for n in sorted(stations, key=lambda k: not inv.slots.get(k, (0, 0))[1]):
        if only is not None and only != n:
            continue
        pending = inv.slots.get(n, (0, 0))[1]
        jobs = eggs.plan(inv, rule)[2]
        if not pending and not (inv.free_slots(n) and jobs):
            continue
        if n not in inv.building_ids or not active():
            break
        ui.v.driver.deadline = time.monotonic() + 95
        ui.manager()
        if not ui.locate("PageHomeBuildingManager", "#" + str(n), "@grid"):
            continue
        ui.station = n
        building = "@building" + str(inv.building_ids[n])
        ui.view(PRODUCT, building)
        inv = ui.v.stock()
        if inv.slots.get(n, (0, 0))[1] and active():
            inv, confirmed = claim_ready(ui, n, inv, active)
            if not confirmed:
                continue
        for _ in range(inv.free_slots(n)):
            jobs = eggs.plan(inv, rule)[2]
            if not jobs or not active() or inv.slots.get(n, (0, 0))[1]:
                break
            egg = jobs[0][1]
            after = start(ui, n, egg, inv, active)
            if after is None:
                ui.v.log(f"孵蛋 · 未确认 {egg.name} 或白卡，停止本轮孵化")
                return ui.v.stock()
            inv = after
            ui.v.log(
                f"孵蛋 · #{n} 已用白卡孵化 {egg.name}，剩余 {inv.bag[eggs.WHITE_CARD]} 张"
            )
    return inv
