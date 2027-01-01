"""Dynamic Kibo eggs. The scanner and selection never use chest history."""
import json
from contextlib import closing
import re
from datetime import date
from recovery import clock as time, wait_data
from dataclasses import dataclass

import chests
import home_idle
import rotation
import sweep
from aiming import Aim
from fixed_sweep import distance, landing_preview, remember_station
from model import BOSSES, DATA, WORLDS, Spot, transfer_nodes
from travel import RetrySegment, MountUnavailable, flight_feet

TYPES = {
    "EggPlain": ("普通蛋", "#ffffff"),
    "EggElement": ("元素蛋", "#ad64f5"),
    "EggRare": ("稀有普通蛋", "#338cff"),
    "EggSpecial": ("特殊蛋", "#ff3333"),
}


def validate(types):
    keys = set(types)
    if not keys or keys - TYPES.keys():
        raise ValueError("请勾选有效的奇波蛋类型")
    return tuple(k for k in TYPES if k in keys)


@dataclass(frozen=True)
class Egg(chests.Chest):
    @property
    def point(self):
        return Spot(self.world, 0, TYPES[self.kind][0], self.kind, self.id, self.x, self.y, self.z)


@dataclass
class Sample(chests.Sample):
    hint: tuple | None = None


def decode(line, f):
    data, _, result = line.strip().partition("#")
    sample = chests.decode(data, f, kinds=TYPES, factory=Egg)
    hint = None
    if result:
        page, x, y = result.split(",")
        if page == f.top_page and 0 < int(x) < f.width and 0 < int(y) < f.height:
            hint = (page, int(x), int(y))
    return Sample(**vars(sample), hint=hint)


OVERVIEW = DATA / "egg-overview.json"


def cached(world):
    """Preview only. Workers always re-read a live sample before pickup."""
    try:
        raw = json.loads(OVERVIEW.read_text("utf8"))
        if raw["day"] == date.today().isoformat():
            items = (Egg(**row) for row in raw["maps"][str(world)])
            return {e.id: e for e in items if e.world == world and e.kind in TYPES}
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


class EggFeed(chests.ChestFeed):
    channel = "egg"

    def sample(self, f):
        try:
            if 0 <= time.time() - self.file.stat().st_mtime < .4:
                sample = decode(self.file.read_text("utf-8-sig"), f)
                maps = {f.world: sample.active}
                if sample.remote is not None:
                    maps[next(w for w in WORLDS if w != f.world)] = sample.remote
                signature = date.today().isoformat(), maps
                if getattr(self, "_overview", None) != signature:
                    import sharing
                    try:
                        sharing.write_json(OVERVIEW, {"day": signature[0], "maps": {
                            w: [vars(e) for e in items.values()] for w, items in maps.items()}})
                        self._overview = signature
                    except OSError:
                        pass
                return sample
        except (OSError, ValueError):
            pass
        return None


def selected(active, types):
    return {i: egg for i, egg in active.items() if egg.kind in types}


def route(world, active):
    nodes = {i: n for i, n in transfer_nodes(world).items()
             if n.y is not None and getattr(n, "unlocked", None) is not False}
    targets = [active[i].point for i in sorted(active) if not chests.in_boss_zone(active[i])]
    legs = sweep.plan(None, targets, preview_nodes=nodes, overhead=0.,
                      destination_zones=chests.approach_zones)
    return legs, nodes


class EggInput(chests.PickupInput):
    on_foot = True
    press_limit = None  # The live selection and worker deadline bound egg retries.

    def ready_on_foot(self, frame, sample):
        # Ground contact may be reported before the dismount action unlocks.
        return frame.walk_enabled is not False and super().ready_on_foot(frame, sample)

    @property
    def label(self):
        return f"奇波蛋 #{self.number}"


def snapshot(driver, feed):
    sample = None
    def ready(f):
        nonlocal sample
        if (f.mode != "play" or f.top_page != "pageMainCity" or f.mount < 0
                or not f.forward or f.in_battle is None):
            return False
        sample = feed.sample(f)
        return sample is not None
    frame = wait_data(driver, ready, 14, "未收到奇波蛋点位", getattr(driver, "log", print))
    return frame, sample


def finish_animation(mover, feed, egg, f, *, recovery=None):
    """Retry an ignored F only while the same live pickup remains selected."""
    driver, pickup, log = mover.d, mover.pickup, mover.log
    pressed = pickup.last_press
    aim = Aim()
    retry_since = None
    result_seen = False
    end = time.monotonic() + 24
    confirmed = clicked = False
    last_click = 0.
    settled = None
    missing = set()
    class ReceiptDeadline(RuntimeError):
        pass

    s = None
    while (remaining := end - time.monotonic()) > 0:
        # A normal frame interval can exceed the final fraction of a second.
        # Keep the last fresh observation for the route retry in that case.
        try:
            f = driver.wait(after=f.seq, timeout=min(5, remaining),
                            timeout_error=ReceiptDeadline if remaining < .35 else RuntimeError,
                            msg="捡蛋动画期间未收到角色状态")
        except ReceiptDeadline:
            break
        if f.world != egg.world:
            raise RuntimeError("拾取期间地图已变化")
        page = f.top_page
        specific = "egg" in (page or "").lower() or page == "pageGetPet"
        if specific:
            result_seen = True
        s = feed.sample(f)
        if not s or s.ms <= pressed:
            retry_since = None
            continue
        now = time.monotonic()
        confirmed |= egg.id in s.complete
        # Reserve the final two seconds for a late receipt. A last-tick F
        # would leave no fresh sample to tell an ignored input from success.
        can_retry = not confirmed and not result_seen and not clicked and end - now > 2
        if recovery:
            # A vanished prompt can be a successful pickup animation. Wait for
            # the receipt first and never move after seeing a result screen.
            if (can_retry and s.ms-pressed >= 3000
                    and s.active.get(egg.id) == egg and s.ready != egg.id and egg.id not in s.choices
                    and chests.exploring(f) and pickup.ready_on_foot(f,s) and egg.distance(f) <= 3):
                recovery.step(mover, f, s, aim)
                mover.keys()
                retry_since = None
                continue
            recovery.close()
        # The key-up is not a receipt. A successful pickup normally hides
        # the prompt while the character animates. Never use a timer alone.
        if (can_retry and chests.exploring(f) and pickup.ready_on_foot(f, s)
                and s.active.get(egg.id) == egg and s.ready == egg.id):
            if retry_since is None:
                retry_since = s.ms
            elif s.ms - retry_since >= 120 and s.ms - pressed >= chests.PICKUP_INTERVAL_MS:
                pickup.press(mover, s, f)
                if pickup.last_press != pressed:
                    pressed = pickup.last_press
                    retry_since = None
        else:
            retry_since = None
        if page != "pageMainCity":
            settled = None
            # Accept a game-specific result panel, or an explicit dismissal
            # hint on a new reward panel after the server receipt.
            if (not page or page in ("pageMainMenu", "pageBigMap", "pageCommonTip", "pageExclusive")
                    or f.mode != "play" or now - last_click < .85):
                continue
            hint = s.hint if s.hint and s.hint[0] == page else None
            if not (hint and (confirmed or specific) or specific and confirmed and s.ms - pressed >= 1200):
                continue
            point = hint[1:] if hint else (round(f.width * .5), round(f.height * .86))
            def same_panel(frame):
                return (frame.world == egg.world and frame.top_page == page and frame.mode == "play"
                        and frame.width == f.width and frame.height == f.height)
            if driver.click(f, point, verify=same_panel, rapid=True):
                if not clicked:
                    log("奇波蛋 · 点击关闭拾取结果")
                clicked = True
                last_click = now
            continue
        if not chests.exploring(f):
            settled = None
            continue
        if clicked and egg.id not in s.active:
            missing.add(s.ms)
        else:
            missing.clear()
        if clicked and (confirmed or len(missing) >= 3):
            return f
        # Also support a result dismissed by the player. Allow time for a
        # delayed panel even if the server marked the egg immediately.
        if confirmed and not clicked:
            if settled is None:
                settled = now
            if now - settled > 6:
                return f
    if (not result_seen and not confirmed and not clicked and s and s.ms > pressed
            and s.active.get(egg.id) == egg and chests.exploring(f)
            and not f.in_battle and f.top_page == "pageMainCity"):
        raise chests.PickupStalled(f"{pickup.label} · 拾取未确认，保留待拾取状态")
    raise RuntimeError(f"{pickup.label} · 已发出 F {pickup.presses} 次，"
                       f"拾取或弹窗关闭未确认，已停止 · {f.top_page}")


def collect(mover, feed, egg, number, f):
    with landing_preview(egg, number), closing(chests.FootRecovery(mover.pickup, mover.zones)) as recovery:
        result = _collect(mover, feed, egg, number, f, recovery)
        mover.d.mark_progress()
        remember_station(mover.d, egg.point)
        return result


def _collect(mover, feed, egg, number, f, recovery):
    pickup = mover.pickup
    driver, log = mover.d, mover.log
    aim = Aim()
    limit = time.monotonic() + 22
    try:
        while time.monotonic() < limit:
            # A prompt observed during a walking recovery can already have
            # sent F. Take ownership of the receipt before any further input.
            if pickup.last_press is not None:
                mover.keys()
                recovery.close()
                recovery.started = None
                return finish_animation(mover, feed, egg, f, recovery=recovery)
            if f.world != egg.world or f.mode != "play" or f.top_page != "pageMainCity":
                raise RuntimeError("拾取前已离开大世界")
            if f.in_battle is True:
                mover.keys()
                recovery.close()
                recovery.started = None
                f = mover.finish_battle(f)
                limit = time.monotonic() + 22
                continue
            sample = feed.sample(f)
            if not f.mounted and chests.exploring(f) and not (sample and egg.id in sample.complete):
                if recovery.started is None:
                    recovery.started = time.monotonic()
                recovery.check_timeout(time.monotonic())
            if not sample or not chests.exploring(f):
                mover.keys()
            elif egg.id in sample.complete:
                return f
            elif sample.active.get(egg.id) != egg:
                raise RetrySegment("奇波蛋类型或位置已变化")
            elif f.mounted:
                f = pickup.approach_landing(mover, f, sample)
                continue
            elif not pickup.ready_on_foot(f, sample):
                mover.keys()
            elif sample.ready == egg.id or egg.id in sample.choices:
                recovery.close()
                mover.keys()
                pickup.press(mover, sample, f)
                if pickup.last_press is not None:
                    continue
            elif egg.distance(f) > 10:
                raise RetrySegment("下坐骑后离奇波蛋过远")
            else:
                resumed = recovery.step(mover, f, sample, aim)
                if resumed is not None:
                    f = resumed
                    continue
            # Only this loop can send F. The flight observer may stop W
            # on a prompt but must never interact during dismount/animation.
            f = driver.wait(after=f.seq, timeout=.5, msg="捡蛋时角色位置没有更新")
        raise chests.PickupStalled(f"奇波蛋 #{number} 未出现可拾取提示")
    finally:
        mover.keys()


def approach(mover, feed, egg, number, f, sample):
    """Both scheduled insertions and ordinary legs use this same flight and pickup."""
    if f.world != egg.world or sample.active.get(egg.id) != egg:
        raise RetrySegment("奇波蛋类型或位置已变化")
    mover.pickup, mover.pickup_feed = EggInput(egg, number), feed
    mover.fixed_pickup = True
    mover.zones = chests.approach_zones(egg.point)
    if egg.id != sample.ready and egg.id not in sample.choices and distance(f, egg.point) > (8 if f.mounted else 4):
        f = mover.fly(f, egg.point, mover.zones)
    return collect(mover, feed, egg, number, f)


def after_pickup(driver, number):
    return home_idle.checkpoint(driver, f"奇波蛋扫荡 · #{number} 拾取完成")


def execute(driver, token, types, log):
    if token != "scheduled" and not re.fullmatch("[a-f0-9]{32}", token):
        raise ValueError("无效的奇波蛋会话")
    types = validate(types)
    driver.pet = None
    plan = rotation.load()
    driver.mount_mode = plan.mount_mode
    if token == "scheduled":
        with EggFeed() as feed:
            return run_worlds(driver, feed, types, plan, log)
    feed = EggFeed()
    feed.file = feed.file.with_name(token + ".txt")
    return run_worlds(driver, feed, types, plan, log)


def run_worlds(driver, feed, types, plan, log):
    from model import read
    from mixed_sweep import map_order
    initial = read()
    if initial.world not in WORLDS:
        raise ValueError("请先进入新芽山谷或弗利斯城邦")
    driver.spot = Spot(initial.world, 0, "奇波蛋", "奇波蛋", 0, initial.x, initial.y, initial.z)
    collector = chests.Collector(feed, True, log, plan=plan)
    done = skipped = 0
    for world in (initial.world, *(w for w in WORLDS if w != initial.world)):
        driver.deadline = time.monotonic() + 180
        f, s = snapshot(driver, feed)
        landed = None
        if world != f.world:
            remote = selected(s.remote or {}, types)
            if s.remote is not None and not remote:
                log(f"{WORLDS[world]} · 没有勾选类型的奇波蛋")
                continue
            preview, nodes = route(world, remote)
            if getattr(getattr(driver, "mixed", None), "enabled", False) is True:
                preview = map_order(preview)
            if preview:
                goal, landed = preview[0].spot, preview[0].node
            else:
                node = next((n for n in nodes.values() if n.id not in BOSSES and n.id not in sweep.BORDERS), None)
                if node is None:
                    raise RuntimeError("未找到可进入另一张地图的传送点")
                landed = node.id
                goal = Spot(world, 0, "奇波蛋", "奇波蛋", 0, node.x, node.y, node.z)
            log(f"跨图前往{WORLDS[world]} · 传送点 #{landed}")
            driver.spot = goal
            driver.transfer(goal, f, landed)
            driver.wait(lambda a: a.world == world and a.groups_ready and a.team and a.mount >= 0,
                        timeout=30, msg="跨图后角色数据尚未恢复")
            driver.pause(.7)
            f, s = snapshot(driver, feed)
        if f.world != world:
            raise RuntimeError("未到达奇波蛋所在地图")
        active = selected(s.active, types)
        legs, nodes = route(world, active)
        mixed = getattr(driver, "mixed", None)
        if getattr(mixed, "enabled", False) is True:
            from mixed_sweep import Stop, sections
            legs = (mixed.order_pickups(world, legs, nodes, "e")
                    if getattr(mixed, "pickup_runs_enabled", False) is True else map_order(legs))
            paths = sections([leg.spot for leg in legs], {
                leg.spot.line: nodes[leg.node] for leg in legs if leg.node in nodes}, {})
            mixed.bind(world, paths, {i: f"{world}:e{i}" for i in paths})
        else:
            mixed = None
        skipped += len(active) - len(legs)
        log(f"{WORLDS[world]} · 奇波蛋扫荡 {len(legs)} 个 · 绕开 BOSS 区域 {len(active)-len(legs)} 个")
        previous = None
        for number, leg in enumerate(legs, 1):
            if mixed and getattr(mixed, "pickup_side", None):
                f, s = snapshot(driver, feed)
                if mixed.between_pickups(driver, f, leg.spot.line):
                    landed = None
            goal = driver.spot = leg.spot
            egg = active[goal.line]
            log(f"奇波蛋 {number}/{len(legs)} · {goal.name} · 距离 {egg.distance(f):.1f} 米")
            node = leg.node
            zones = chests.approach_zones(goal)
            origin, previous = previous, None
            if not node and not origin:
                node = chests.recovery_node(nodes, f, goal, zones)
            force_transfer = False
            for retry in (False, True):
                driver.deadline = time.monotonic() + 180
                mover = collector.mover(driver)
                try:
                    f, s = snapshot(driver, feed)
                    if s.active.get(egg.id) != egg:
                        skipped += 1
                        log(f"奇波蛋 #{number} · 传送前点位已变化，跳过")
                        break
                    here = not f.swimming and (s.ready == egg.id or egg.id in s.choices or distance(f, goal) <= (8 if f.mounted else 4))
                    at_node = (node in nodes and not f.swimming and nodes[node].y is not None
                               and distance(f, nodes[node]) <= 6)
                    if force_transfer and s.ready != egg.id and egg.id not in s.choices:
                        here = False
                    if not here and node and (force_transfer or not at_node and (node != landed or retry or f.swimming)):
                        driver.transfer(goal, f, node)
                        f, s = snapshot(driver, feed)
                    elif not node and origin and f.swimming:
                        f = mover.swim_back(f, origin)
                    if s.active.get(egg.id) != egg:
                        skipped += 1
                        log(f"奇波蛋 #{number} · 点位已变化，跳过")
                        break
                    mover.departure = bool(node)
                    if mixed and not here:
                        mover.capture_check = mixed.monitor(None, True, egg.id)
                        f, _ = mixed.prepare_leg(mover, f, egg.id, Stop("奇波蛋扫荡", goal, egg.id, egg, True))
                        f, s = snapshot(driver, feed)
                    f = approach(mover, feed, egg, number, f, s)
                except (RetrySegment, MountUnavailable, chests.ChestFlightStalled) as exc:
                    mover.keys()
                    f, s = snapshot(driver, feed)
                    if egg.id in s.complete or s.active.get(egg.id) != egg:
                        log(f"奇波蛋 #{number} · 目标状态已变化，取消重走")
                        skipped += 1
                        break
                    if retry or (egg.distance(flight_feet(f)) <= 5 and not isinstance(exc, chests.PickupStalled)):
                        skipped += 1
                        log(f"奇波蛋 #{number} · {exc}，保留未确认状态")
                        break
                    try:
                        fallback = chests.recovery_node(nodes, f, goal, zones)
                    except RetrySegment:
                        fallback = node
                    # A confirmed stall has already exhausted local repairs.
                    # The same node is usable even when the mount never left it.
                    force_transfer = isinstance(exc, (chests.ChestFlightStalled, chests.PickupStalled)) and bool(fallback)
                    if not fallback or (not force_transfer and (fallback == node or isinstance(exc, MountUnavailable))):
                        node = None
                        log(f"奇波蛋 #{number} · {exc}，从当前位置重试")
                    else:
                        node = fallback
                        log(f"奇波蛋 #{number} · {exc}，从 #{node} 重试")
                else:
                    # A home visit cannot cause the pickup to be retried.
                    previous = goal
                    done += 1
                    log(f"已确认奇波蛋 #{number} 已拾取 · {goal.name}")
                    f = after_pickup(driver, number) or f
                    break
                finally:
                    landed = None
                    mover.keys()
        if mixed and getattr(mixed, "pickup_side", None):
            f, _ = snapshot(driver, feed)
            mixed.between_pickups(driver, f, None)
    driver.finish_summary = f"两图奇波蛋扫荡结束 · 已确认拾取 {done} 个 · 未确认或跳过 {skipped} 个"
    return done
