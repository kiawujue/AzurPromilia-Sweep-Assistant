"""Hatchery input uses visible tiles, selected egg GUIDs and the white card only."""

import time

import win32con

import home_eggs as eggs
from home_idle import button
from model import read

PRODUCT = "pageProduct"
CARDS = "pageSelectCard"
ANIMATION = {"pageExclusive", "pageGetPet"}
CLICK_INTERVAL = 0.1
WHITE = "@card1000001"


def collect_first(ui, frame, rows, station, inv, active):
    """Allow one double-click per confirmed first-slot reward."""
    first = button(rows, "@firstBasket")
    if first is None:
        raise RuntimeError(f"孵蛋 · #{station} 未找到第一格领取图标")
    visit = ui.v
    driver = visit.driver
    size = frame.width, frame.height
    guid = inv.building_ids[station]
    building = f"@building{guid}"
    waiting = None
    quiet = None
    reward_since = None
    escaped = False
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
        sample = visit.labels_now()
        return (
            sample
            and sample[1] == PRODUCT
            and button(sample[2], building)
            and button(sample[2], "@firstBasket") == first
        )

    def follow_up(f):
        if f.top_page in ANIMATION:
            return safe(f) and active()
        return inv.slots.get(station) == waiting and ready(f)

    def refresh():
        nonlocal inv
        fresh = visit.reader.read()
        if fresh is not None:
            if fresh.building_ids.get(station) != guid:
                raise RuntimeError("孵蛋 · 孵化桩编号变化，停止领取")
            inv = fresh
        return fresh is not None

    driver.move(frame, *first)
    driver.pause(0.06)
    while time.monotonic() < deadline:
        driver.pause(0.04)
        current = read()
        if not safe(current) or not active():
            raise RuntimeError(f"孵蛋 · 页面或配置变化，停止领取 · {current.top_page}")
        now = time.monotonic()
        if current.top_page != "pageGetPet":
            reward_since = None
        if current.top_page in ANIMATION:
            quiet = None
            # Never keep clicking the slot to dismiss a delayed reward.
            if current.top_page == "pageGetPet" and not escaped:
                if reward_since is None:
                    reward_since = now
                elif now - reward_since >= 1.0:
                    driver.key(win32con.VK_ESCAPE)
                    escaped = True
            continue
        sample = visit.labels_now()
        if not sample or sample[1] != PRODUCT or not button(sample[2], building):
            quiet = None
            continue
        if not refresh():
            continue
        used, pending = inv.slots.get(station, (0, 0))
        basket = button(sample[2], "@firstBasket")
        if waiting is not None:
            # Another egg may finish while claiming, keeping the done count unchanged.
            if used >= waiting[0] and pending >= waiting[1]:
                continue
            # pageProduct can briefly reappear before the reward animation.
            if quiet is None:
                quiet = now
            if now - quiet < 0.5:
                continue
        if not pending:
            if basket is None:
                visit.log(f"孵蛋 · #{station} 已领完")
                return inv
            continue
        if basket != first:
            continue
        started = time.monotonic()
        if not driver.click(current, first, rapid=True, verify=ready, stationary=True):
            continue
        waiting = used, pending
        quiet = None
        escaped = False
        deadline = started + 20
        driver.pause(max(0, started + CLICK_INTERVAL - time.monotonic()))
        second = read()
        refresh()

        if follow_up(second):
            driver.click(second, first, rapid=True, verify=follow_up, stationary=True)
        visit.log(f"孵蛋 · #{station} 第一格领取一枚，等待队列更新")
    raise RuntimeError(f"孵蛋 · #{station} 未确认领取完成，停止点击第一格")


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


def run(ui, inv, config, active):
    rule = eggs.settings(config)
    if not rule["order"]:
        return inv
    stations = inv.buildings.get("孵化桩", [])
    # Visit completed stations first. Within each, finished eggs move to slot one.
    for n in sorted(stations, key=lambda k: not inv.slots.get(k, (0, 0))[1]):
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
            frame, rows = ui.v.observe(
                lambda page, r, building=building: (
                    page == PRODUCT
                    and button(r, building)
                    and button(r, "@firstBasket")
                )
            )
            inv = collect_first(ui, frame, rows, n, inv, active)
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
