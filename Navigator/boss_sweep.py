"""One pass per world per round. Only current-world Lua snapshots authorize a fight."""
from recovery import clock as time, wait_data
from dataclasses import dataclass

import home_idle
import model
import sweep
from mixed_sweep import map_key
from region_bosses import REGION_BOSSES, boss_for

TYPES = {"elite": "精英BOSS", "normal": "普通BOSS", "daily": "日常BOSS"}
RESPAWN = 60


def validate(types):
    if (not isinstance(types, (list, tuple)) or not types
            or not all(isinstance(k, str) and k in TYPES for k in types)
            or len(set(types)) != len(types)):
        raise ValueError("请选择有效的 BOSS 类型")
    return tuple(k for k in TYPES if k in types)


def kind(boss):
    if isinstance(boss, model.DailyBoss):
        return "daily"
    return "elite" if boss.id in model.BOSS_MAP_PINS else "normal"


def selected(world, types):
    for b in (*REGION_BOSSES.values(), *model.DAILY_BOSSES.get(world, ())):
        if b.world == world and kind(b) in types:
            yield b


def owns(spot, types):
    """Only the actual encounter is reserved, never the whole family."""
    if not types:
        return False
    if spot.kind == "日常BOSS":
        # A claimed head may already have disappeared from the live list.
        return "daily" in types
    boss = boss_for(spot)
    return boss is not None and kind(boss) in types


def site(boss):
    # Build just this one station. The uncapturable giant bird has no pet form.
    family = model.FORMS[boss.pet]["chain"][0] if boss.pet else 0
    line = ((boss.world * 100_000_000 + boss.object_id) * 1_000_000 + boss.group_id) * 1_000_000 + family
    return model.Spot(boss.world, boss.pet, boss.name, TYPES[kind(boss)], line,
                      boss.x, boss.y, boss.z, object_id=boss.object_id, group_id=boss.group_id,
                      center=(boss.x, boss.y, boss.z), exact=True)


def quota(boss, frame):
    if not frame or frame.world != boss.world or frame.mode != "play":
        return None
    if kind(boss) == "daily":
        if not frame.daily_known:
            return None
        live = boss in model.DAILY_BOSSES.get(frame.world, ())
        return int(live), live
    return getattr(frame, "boss_counts", {}).get(boss.object_id)


@dataclass
class Visit:
    boss: object
    left: int
    ready: float = 0
    pending: bool = False

    def observe(self, frame):
        sample = quota(self.boss, frame)
        if sample is None:
            raise RuntimeError(f"{self.boss.name} 次数暂不可用，停止以免重复挑战")
        left, live = sample
        self.left = min(self.left, left)
        return live and self.left > 0


def snapshot(driver, world, types):
    fixed = {b.object_id for b in selected(world, types) if kind(b) != "daily"}
    def complete(f):
        return (f.mode == "play" and f.world == world and f.scene in (0, world)
                and f.groups_ready and f.mount >= 0 and f.team
                and ("daily" not in types or f.daily_known)
                and fixed <= f.boss_counts.keys())
    return wait_data(driver, complete, 30, "等待地图和 BOSS 次数超时", getattr(driver, "log", print))


def departure(spot, nodes):
    legs = sweep.system_path([spot], nodes, avoid_boss=True, include_boss=True)
    if not legs:
        raise RuntimeError(f"{spot.name} 没有可用的传送路线")
    return legs[0].node


def approach(spot, frame):
    nodes = model.transfer_nodes(spot.world, frame.nodes if frame.world == spot.world else None)
    return departure(spot, nodes)


def cross(driver, frame, world, first):
    if first is not None:
        goal = site(first)
        node = approach(goal, frame)
    else:
        # Daily heads are unknown until the destination has actually loaded.
        nodes = model.transfer_nodes(world)
        pad = next(n for n in nodes.values() if n.id not in model.BOSSES)
        goal = model.Spot(world, 0, pad.name, "传送", pad.id, pad.x, pad.y, pad.z)
        node = pad.id
    driver.spot = goal
    driver.transfer(goal, frame, node)
    return node


def boss_hud(boss, frame):
    return (frame.world == boss.world and frame.scene in (0, boss.world)
            and frame.top_page == home_idle.WORLD and home_idle.play_ui_ready(frame))


def settle_combat(driver, boss):
    """A cleared boss can leave other attackers or a delayed hit behind."""
    driver.release_inputs()
    driver.deadline = time.monotonic() + 180
    frame = driver.wait(lambda f: boss_hud(boss, f), timeout=90,
                        msg="BOSS 战后未返回大世界主界面，停止后续操作")
    return driver.finish_before_pause(frame, reason="BOSS 战后复核")


def confirm(driver, visit, before):
    # A finished navigation leg or an empty group alone is not a kill.
    driver.release_inputs()
    def spent(f):
        data = quota(visit.boss, f)
        return data is not None and data[0] < before
    try:
        # Quota updates can lag behind a new fight. Don't stand idle for
        # the entire sync window when another enemy has already engaged.
        latest = driver.wait(lambda f: spent(f) or (f.in_battle is True and boss_hud(visit.boss, f)),
                             timeout=8, timeout_error=TimeoutError)
        if not spent(latest):
            settle_combat(driver, visit.boss)
            latest = driver.wait(spent, timeout=8, timeout_error=TimeoutError)
    except TimeoutError:
        # Some servers update the spent counter only on respawn. Do not stall
        # other visits, and do not authorize another fight on an old count.
        if kind(visit.boss) != "daily":
            frame = driver.wait(lambda f: quota(visit.boss, f) is not None)
            left, live = quota(visit.boss, frame)
            if left < before:
                visit.observe(frame)
                visit.ready = time.monotonic() + RESPAWN
                return True
            if not live and model.alive(site(visit.boss), frame) == 0:
                visit.pending = True
                visit.ready = time.monotonic() + RESPAWN
        return False
    visit.observe(latest)
    visit.ready = time.monotonic() + RESPAWN
    return True


def home_after_boss(driver, boss):
    """Run once at a safe world HUD, even if the quota sync is still pending."""
    frame = settle_combat(driver, boss)
    if not boss_hud(boss, frame) or frame.in_battle is not False:
        raise RuntimeError("BOSS 战后未确认在大世界安全脱战，停止后续操作")
    home_idle.checkpoint(driver, f"BOSS 扫荡 · {boss.name} 脱战")


def execute(driver, types, log):
    types = validate(types)
    driver.focus_game()
    frame = driver.wait(lambda f: f.mode == "play" and f.world in model.WORLDS, any_world=True)
    driver.spot = model.Spot(frame.world, 0, "起点", "传送", 0, frame.x, frame.y, frame.z)
    order = [frame.world, *(w for w in model.WORLDS if w != frame.world)]
    queues = {}
    total = rounds = 0
    skipped = []
    while order:
        rounds += 1
        for world in order:
            driver.deadline = time.monotonic() + 180
            driver.release_inputs()
            pending = queues.get(world)
            first = pending[0].boss if pending else next(selected(world, types), None)
            log(f"BOSS 第 {rounds} 轮 · {model.WORLDS[world]}")
            landed = cross(driver, frame, world, first) if frame.world != world else None
            frame = snapshot(driver, world, types)
            if pending is None:
                pending = queues[world] = []
                for boss in selected(world, types):
                    left, live = quota(boss, frame)
                    if left:
                        pending.append(Visit(boss, left))
                # Visit live bosses first; retain this order for subsequent rounds.
                if getattr(getattr(driver, "mixed", None), "enabled", False) is True:
                    pending.sort(key=lambda v: map_key(v.boss))
                else:
                    pending.sort(key=lambda v: not quota(v.boss, frame)[1])
            for visit in pending:
                driver.deadline = time.monotonic() + 180
                boss = visit.boss
                spot = site(boss)
                frame = snapshot(driver, world, types)
                if visit.pending:
                    # The last visit ended with a despawn but no quota update.
                    # At most one delayed recheck, even if the server stays stale.
                    remaining = max(0, visit.ready - time.monotonic())
                    log(f"{boss.name} · 复核上轮剩余次数")
                    try:
                        frame = driver.wait(
                            lambda f: (data := quota(boss, f)) is not None and data[0] < visit.left,
                            timeout=remaining + 8, timeout_error=TimeoutError)
                    except TimeoutError:
                        skipped.append(boss.name)
                        visit.left = 0
                        log(f"{boss.name} 次数未变化，本次不再尝试")
                        continue
                    visit.pending = False
                    total += 1
                    driver.mark_progress()
                active = visit.observe(frame)
                if not visit.left:
                    continue
                delay = visit.ready - time.monotonic()
                if delay > 0:
                    log(f"等待 {boss.name} 刷新 · {delay:.0f} 秒")
                    driver.pause(delay)
                    frame = snapshot(driver, world, types)
                    active = visit.observe(frame)
                if not visit.left:
                    continue
                if not active or model.alive(spot, frame) != 1:
                    # Joining during cooldown, or the slower group reader is one sample behind.
                    def refreshed(f):
                        data = quota(boss, f)
                        return data and (not data[0] or data[1] and model.alive(spot, f) == 1)
                    try:
                        frame = driver.wait(refreshed, timeout=8 if visit.ready else RESPAWN + 5,
                                            timeout_error=TimeoutError)
                    except TimeoutError:
                        skipped.append(boss.name)
                        log(f"{boss.name} 未确认刷新，本次不再尝试")
                        visit.left = 0
                        continue
                    if not visit.observe(frame):
                        continue
                before = visit.left
                log(f"{TYPES[kind(boss)]} · {boss.name} · 今日剩余 {before} 次")
                node = approach(spot, frame)
                driver.run_sweep([spot.line], spot.pet, drawing=[spot.line], transfers=[node],
                                 system=True, scheduled=True, avoid_boss=True, include_boss=True,
                                 landed_node=landed, boss_target=spot)
                landed = None
                driver.deadline = time.monotonic() + 180
                confirmed = confirm(driver, visit, before)
                if confirmed:
                    total += 1
                    driver.mark_progress()
                    log(f"{boss.name} · 已确认消耗次数 · 剩余 {visit.left} 次")
                elif visit.pending:
                    log(f"{boss.name} 已消失，下一轮确认次数")
                else:
                    skipped.append(boss.name)
                    visit.left = 0
                    log(f"{boss.name} 次数未变化，本次不再尝试")
                home_after_boss(driver, boss)
                frame = snapshot(driver, world, types)
                mixed = getattr(driver, "mixed", None)
                if confirmed and getattr(mixed, "enabled", False) is True:
                    mixed.continue_after_boss(driver, frame, spot)
                    frame = snapshot(driver, world, types)
            queues[world] = [v for v in pending if v.left]
        order = [w for w in order if queues[w]]
    driver.skip_finish_pause = False
    driver.finish_summary = f"BOSS 扫荡 · {rounds} 轮 · 已确认 {total} 次"
    if skipped:
        driver.finish_summary += " · 未确认 " + "、".join(skipped)
    log(driver.finish_summary)
    return total
