"""Shared home checkpoints for route workers and scheduled pauses."""

import json
from recovery import clock as time, escape_page, describe
from contextlib import closing
from copy import copy

import win32con

from home_inventory import SnapshotReader
from model import ROOT, read
from userdata import DATA
from world_map import MapLabels

MENU = "pageMainMenu"
WORLD = "pageMainCity"
HUB = {"建筑管理", "货品出售"}
CENTER = "pageHomeCenterNew"
REWARDS = "PageHomeReapRewards"
LEVEL_UP = "PageHomeLevelUp"
SOURCES = {"@building": "建筑及耕作小屋", "@ranch": "牧场"}
HOME_PAGES = {CENTER, REWARDS, LEVEL_UP, "PageHomeBuildingManager", "pageProduct",
              "pageCookSelectMaterial", "PageHomeExchangeOrder", "pageHomeCropPet",
              "pageHomeCropBox", "pageSatiety", "pageSelectCard"}


class HomePageTimeout(TimeoutError):
    """UI confirmation expired. Do not replay a possibly submitted order."""


def play_ui_ready(frame):
    return (frame.mode == "play" and not frame.capture_active
            and not frame.network_tip and not frame.network_wait)


def paused_menu(frame):
    # The world behind a paused menu can retain its last combat flag.
    return frame.top_page == MENU and play_ui_ready(frame)


class EntryBattle(Exception):
    """Raised only before the home button has been clicked."""
    def __init__(self, frame):
        self.frame = frame


def check_entry(frame):
    if frame.top_page in (WORLD, MENU) and play_ui_ready(frame) and frame.in_battle is True:
        raise EntryBattle(frame)
    return menu_ready(frame)


class QuietWorld:
    """Require fresh, consecutive idle samples after a fight or a character swap."""
    def __init__(self):
        self.since = self.last = self.seq = self.world = None
        self.skills = {}

    def ready(self, frame):
        now = time.monotonic()
        if frame.seq == self.seq:
            return False
        if self.world != frame.world or self.last is None or now - self.last > .65:
            self.since = None
            self.skills.clear()
        self.last, self.seq, self.world = now, frame.seq, frame.world
        active = False
        skills = {}
        for hero in frame.team:
            # A benched caster can still deal damage after the opener returns.
            # Frozen skill IDs alone aren't evidence of an ongoing cast.
            if hero.skill > 0:
                skills[hero.entity] = (hero.skill, hero.skill_frame)
                active |= self.skills.get(hero.entity) != skills[hero.entity]
            active |= bool(hero.q_active or hero.switching)
        self.skills = skills
        if (active or not frame.team or frame.in_battle is not False or frame.top_page != WORLD
                or not play_ui_ready(frame) or frame.scene not in (0, frame.world) or frame.mount < 0):
            self.since = None
            return False
        if self.since is None:
            self.since = now
        return now - self.since >= 1.2


def pause_ready(frame):
    return paused_menu(frame) or (
        frame.top_page == WORLD and frame.in_battle is False and play_ui_ready(frame)
    )


def menu_ready(frame):
    return paused_menu(frame) and frame.in_battle is False


def pause_game(driver):
    driver.focus_game()
    frame = driver.wait(
        pause_ready, timeout=60, any_world=True,
        msg="未确认脱战或暂停菜单，未开始挂机",
    )
    if frame.top_page == WORLD:
        return escape_page(driver, frame, paused_menu, "挂机 · 打开暂停菜单", driver.log)
    return frame


def button(rows, key):
    points = {(x, y) for name, x, y in rows if name == key}
    if len(points) > 1:
        raise RuntimeError(f"家园按钮 {key} 不唯一，未点击")
    return next(iter(points), None)


class HomeLabels(MapLabels):
    def start(self):
        self.subscribe("homebuttons")


class Visit:
    def __init__(self, driver, labels, log):
        self.driver = driver
        self.file = labels.file if labels else None
        self.log = log
        self.reader = None
        self.claimed_slots = set()
        self.restart_labels = None
        self.label_status = ""

    def labels_now(self):
        """Read one UI sample without waiting through an animation."""
        try:
            if abs(time.time() - self.file.stat().st_mtime) > 0.45:
                self.label_status = "界面数据未更新"
                return None
            line = self.file.read_text("utf-8-sig").strip()
            if line.startswith("ERROR "):
                self.label_status = "界面读取异常 " + line[6:126]
                return None
            stamp, top, *items = line.split("|")
            rows = [
                (label, int(x), int(y)) for label, x, y in (v.split(",") for v in items)
            ]
            self.label_status = ""
            return stamp, top, rows
        except (OSError, ValueError) as exc:
            self.label_status = type(exc).__name__
            return None

    def dismiss_level_up(self, frame, rows, attempt):
        # An upgrade can replace the rewards, cover them, or arrive after
        # returning to the hub. Never replay the original collection click.
        point = None
        for key in ("@levelClose", "@levelHint", "@levelBackdrop"):
            targets = {(x, y) for name, x, y in rows if name == key}
            if len(targets) == 1:
                point = targets.pop()
                break
        if point and attempt % 2:
            self.log(f"家园 · 检测到家园升级，点击关闭提示（第 {attempt} 次）")
            # If the overlay vanished during the mouse move, re-observe
            # instead of clicking through to the page beneath it.
            self.driver.click(
                frame,
                point,
                rapid=True,
                verify=lambda f: (
                    f.in_battle is False
                    and f.top_page == LEVEL_UP
                    and (f.width, f.height) == (frame.width, frame.height)
                ),
            )
        else:
            self.log(f"家园 · 检测到家园升级，按 Esc 关闭（第 {attempt} 次）")
            self.driver.key(win32con.VK_ESCAPE)
        self.driver.pause(0.45)

    def observe(self, accept, timeout=6, *, stable=None, first=False, entry=False):
        end = time.monotonic() + timeout
        last = None
        top = ""
        upgrades = 0
        closing_upgrade = False
        missing = None
        while time.monotonic() < end:
            self.driver.pause(0.015 if first else 0.07)
            sample = self.labels_now()
            if not sample:
                last = None
                if self.restart_labels and timeout >= 5:
                    if missing is None:
                        missing = time.monotonic()
                    elif time.monotonic()-missing > 1.5:
                        restart, self.restart_labels = self.restart_labels, None
                        self.log(f"家园 · {self.label_status}，重新连接界面读取，继续等待当前页面")
                        restart()
                continue
            missing = None
            stamp, top, rows = sample
            try:
                frame = read()
            except (OSError, ValueError):
                continue
            if entry:
                check_entry(frame)
            if frame.in_battle is not False:
                if entry:
                    raise HomePageTimeout("家园入口未确认脱战，取消进入")
                raise RuntimeError("家园操作中未能确认脱战，停止输入")
            if frame.top_page != top:
                last = None
                continue
            if top == LEVEL_UP:
                if not closing_upgrade:
                    closing_upgrade = True
                    end = max(end, time.monotonic() + 6)
                if not last or last[1] != top or last[0] == stamp or last[2] != rows:
                    last = (stamp, top, rows)
                    continue
                if upgrades >= 8:
                    raise RuntimeError("家园 · 升级弹窗仍未关闭，停止输入，避免误操作")
                upgrades += 1
                self.dismiss_level_up(frame, rows, upgrades)
                last = None
                continue
            if closing_upgrade:
                self.log(f"家园 · 升级提示已关闭，继续核对页面 {top}")
                closing_upgrade = False
                end = time.monotonic() + timeout
                last = None
            if not accept(top, rows):
                last = None
                continue
            if first:
                return frame, rows
            if (
                last
                and last[0] != stamp
                and last[1] == top
                and (stable(last[2], rows) if stable else last[2] == rows)
            ):
                return frame, rows
            last = (stamp, top, rows)
        raise HomePageTimeout(f"家园界面确认超时 · 最近页面 {top or '未知'} · {self.label_status or '等待界面稳定'}")

    def click(self, frame, point, *, delay=0.55, rapid=False):
        if not self.driver.click(
            frame,
            point,
            **({"rapid": True} if rapid else {}),
            verify=lambda f: (
                f.in_battle is False
                and f.top_page == frame.top_page
                and (f.width, f.height) == (frame.width, frame.height)
            ),
        ):
            raise RuntimeError("家园页面已变化，取消点击")
        if delay:
            self.driver.pause(delay)

    def hub(self):
        return self.observe(
            lambda top, rows: (
                top == CENTER and HUB.issubset({name for name, _, _ in rows})
            )
        )

    def enter(self):
        frame, rows = self.observe(
            lambda top, rows: top == MENU and any(n == "家园中枢" for n, _, _ in rows),
            entry=True,
        )
        points = {(x, y) for n, x, y in rows if n == "家园中枢"}
        if len(points) != 1:
            raise RuntimeError("家园中枢入口不唯一，未点击")
        # Driver.click reads again after moving the pointer, just before button down.
        def verify(current):
            return (current.world == frame.world and check_entry(current)
                    and (current.width, current.height) == (frame.width, frame.height))
        if not self.driver.click(frame, points.pop(), verify=verify):
            raise HomePageTimeout("家园入口状态变化，取消点击")
        self.driver.pause(.55)
        self.hub()
        self.log("家园 · 已确认进入中枢")

    def stock(self, *, confirming=False):
        if self.reader is None:
            self.reader = SnapshotReader(ROOT, worker=True)
        elif not confirming:
            # Discard any snapshot published before this action finished.
            self.reader.read()
        deadline = time.monotonic() + 7
        restarted = False
        while time.monotonic() < deadline:
            self.driver.pause(0.02 if confirming else 0.07)
            inv = self.reader.read()
            if inv is not None:
                return inv
            if not restarted and time.monotonic() >= deadline - 3:
                self.log("家园 · 库存更新延迟，重新订阅并复核，未重复收获或生产")
                self.reader.close()
                self.reader = SnapshotReader(ROOT, worker=True)
                restarted = True
        raise HomePageTimeout("家园库存或空位尚未稳定，停止本轮生产")

    def close(self):
        if self.reader is not None:
            self.reader.close()
            self.reader = None

    def claim(self, frame, point, key):
        source = SOURCES.get(key, "建筑管理")
        self.log(f"家园 · 点击{source}收获")
        self.click(frame, point, delay=0.16)
        try:
            self.observe(lambda t, r: t == REWARDS, timeout=2.5, first=True)
        except TimeoutError:
            self.observe(lambda t, r: t == frame.top_page)
            self.log(f"家园 · {source}未出现奖励页，复核库存")
            return
        for attempt in range(1, 5):
            self.driver.key(win32con.VK_ESCAPE)
            result, _ = self.observe(
                lambda t, r: t in (frame.top_page, REWARDS),
                stable=lambda a, b: True,
            )
            self.log(f"家园 · {source}收取 Esc 第 {attempt} 次后页面 {result.top_page}")
            if result.top_page == frame.top_page:
                return
        self.observe(lambda t, r: t == frame.top_page, timeout=2)

    def collect(self):
        inv = self.stock()
        attempted = False
        for key in SOURCES:
            frame, rows = self.hub()
            point = button(rows, key)
            if point:
                attempted = True
                if key == "@building":
                    self.claimed_slots.update(inv.completed)
                self.claim(frame, point, key)
        if attempted:
            updated = self.stock()
            self.log(
                f"家园 · 收获后复核，生产建筑待收 {len(inv.completed)} → {len(updated.completed)} 格"
            )
            return updated
        return inv

    def leave(self, *, idle=False):
        before, _ = self.hub()
        frame = escape_page(
            self.driver, before, lambda f: pause_ready(f) and (idle or f.in_battle is False),
            "家园 · 离开中枢", self.log, timeout_error=HomePageTimeout,
        )
        if frame.top_page == WORLD:
            pause_game(self.driver)
        self.log("家园 · 已回到暂停菜单")


def work_reason(cfg, inv, cycle):
    """Decide without opening the hub. Only the post-claim snapshot authorizes production."""
    from home_production import (
        dining,
        farm,
        hatch,
        next_job,
        orders,
        runtime_config,
    )

    if not cfg.get("master"):
        return ""
    cfg = runtime_config(cfg)
    if cfg.get("orders") and orders.action(inv, after_collect=True):
        return "有可刷新或提交的订单"
    eggs = hatch.eggs.settings(cfg.get("eggs"))
    if eggs["order"] and (
        any(inv.slots.get(n, (0, 0))[1] for n in inv.buildings.get("孵化桩", []))
        or hatch.eggs.plan(inv, eggs)[2]
    ):
        return "孵化桩可领取或补蛋"
    if 0 in cfg.get("buildings", []) and inv.seed_slots is not None:
        rotation = farm.Rotation(DATA / "home_farm_daily")
        if farm.next_seed(lambda: inv, cfg, rotation):
            return "小屋可按料理缺口调种"
    rule = cfg["dining"]
    projected = inv.after_claim()
    if rule["enabled"] and inv.satiety:
        level, capacity = inv.satiety
        if level < dining.target(rule, capacity) and dining.candidates(rule, projected):
            return "餐桌可补充"
    # Persist only observed mill activity. A simulated collection must never
    # release a saved milling batch before the player has actually collected it.
    cycle.update(cfg, inv)
    preview = copy(cycle)
    preview.budget = cycle.budget.copy()
    preview.checkpoint = None
    job = next_job(cfg, projected, preview, set(), set())
    if job:
        return f"预计收获后 #{job.station} 可制作 {job.name} × {job.count}"
    return ""


class HomeCheck:
    def __init__(self, driver, log):
        self.driver = driver
        self.log = log
        self.visit = Visit(driver, None, log)
        self.retry_after = 0.

    def close(self):
        self.visit.close()

    def check(self, reason, *, idle=False):
        result = None
        for attempt in range(2):
            try:
                return self._check(reason, idle=idle) or result
            except EntryBattle as exc:
                self.log("家园 · 打开中枢前重新进入战斗，取消点击，先处理参战敌人")
                result = self.driver.finish_before_pause(exc.frame)
                if idle:
                    pause_game(self.driver)
                    result = None
                if attempt:
                    self.log("家园 · 再次遇敌，已脱战，本次不再尝试进入中枢")
        return result

    def _check(self, reason, *, idle):
        if self.retry_after and time.monotonic() < self.retry_after:
            return
        path = DATA / "home_preview.json"
        if not path.is_file():
            return
        driver = self.driver
        expected = MENU if idle else WORLD

        def safe(frame):
            return frame.in_battle is False and frame.top_page == expected and play_ui_ready(frame)

        try:
            raw = path.read_bytes()
            cfg = json.loads(raw)
            if not cfg.get("master"):
                return
            initial = read()
            if not safe(initial):
                return
            if self.visit.reader is None:
                driver.focus_game()
            inv = self.visit.stock()
            from home_mill import Cycle

            cycle = Cycle(DATA / "home_mill_cycle.json")
            work = work_reason(cfg, inv, cycle)
            if not work:
                self.log(f"家园 · {reason} · 收获后仍无可执行任务，跳过中枢")
                return
            before = read()
            if before.world != initial.world:
                return
            check_entry(before)
            if not safe(before) or path.read_bytes() != raw:
                return
            if not idle:
                quiet = QuietWorld()
                # Do not open the menu while a delayed hit can start a new fight.
                # Return immediately to the sweep when combat actually resumes.
                def settled(f):
                    if f.world == before.world:
                        check_entry(f)
                    return not safe(f) or f.world != before.world or quiet.ready(f)
                driver.wait(settled, after=before.seq, timeout=8, any_world=True,
                            timeout_error=TimeoutError, msg="等待技能结束和稳定脱战超时")
                current = read()
                if current.world != before.world:
                    return
                check_entry(current)
                if not safe(current) or path.read_bytes() != raw:
                    self.log("家园 · 状态变化，跳过本次检查，交回扫荡复核")
                    return
        except (OSError, ValueError, KeyError, TimeoutError) as exc:
            self.log(f"家园 · {reason} · 未能复核，跳过本次检查 · {exc}")
            return

        self.log(f"家园 · {reason} · {work}")
        return self.execute(cycle, idle=idle)

    def recover(self, idle, origin=None):
        """Use the independent page reader. Never confirm, click or submit here."""
        driver = self.driver
        driver.release_inputs()
        last = observed = None
        escaped = set()
        end = time.monotonic()+14.
        while time.monotonic() < end:
            driver.pause(.12)
            try:
                current = read()
            except (OSError, ValueError):
                last = None
                continue
            observed = current
            page = current.top_page
            if origin is not None and current.world != origin:
                raise RuntimeError("家园 · 恢复时地图已变化，停止输入")
            if (not page or not play_ui_ready(current)
                    or (current.in_battle is not False and not (idle and page == MENU))):
                last = None
                continue
            if last is None or page != last.top_page or current.seq == last.seq:
                last = current
                continue
            if page == WORLD:
                if idle:
                    pause_game(driver)
                    return
                self.log("家园 · 已确认返回大世界，交回扫荡复核战斗状态")
                return current
            if page == MENU:
                return None if idle else driver.resume_menu(current)
            if page in HOME_PAGES and page not in escaped:
                escaped.add(page)
                self.log(f"家园 · 已确认 {page}，退出本次家园操作")
                driver.key(win32con.VK_ESCAPE)
                driver.pause(.5)
                last = None
        raise RuntimeError(f"家园退出时仍未确认大世界或菜单 · {describe(observed)}")

    def execute(self, cycle, *, idle):
        driver = self.driver
        driver.release_inputs()
        resume, deadline = driver.auto_resume, driver.deadline
        started = time.monotonic()
        driver.auto_resume = False
        driver.deadline = started + 95
        origin = None
        try:
            if not idle:
                frame = read()
                check_entry(frame)
                if (
                    frame.in_battle is not False
                    or frame.top_page != WORLD or frame.network_tip or frame.network_wait
                    or frame.mode != "play"
                    or frame.capture_active
                ):
                    return
                origin = frame.world
                escape_page(driver, frame, check_entry, "家园 · 打开暂停菜单",
                            self.log, timeout_error=HomePageTimeout)
            with closing(HomeLabels()) as labels:
                labels.start()
                self.visit.file = labels.file
                def restart():
                    labels.close()
                    labels.start()
                self.visit.restart_labels = restart
                self.visit.claimed_slots.clear()
                self.visit.enter()
                from home_production import produce

                produce(self.visit, self.visit.collect(), cycle=cycle)
                self.visit.leave(idle=idle)
            if not idle:
                return driver.resume_menu(read())
        except HomePageTimeout as exc:
            self.retry_after = time.monotonic()+120.
            self.log(f"家园 · {exc}，跳过本轮生产，稍后重新读取库存")
            return self.recover(idle, origin)
        finally:
            self.visit.restart_labels = None
            driver.release_inputs()
            driver.deadline = deadline + time.monotonic() - started
            driver.auto_resume = resume


def checkpoint(driver, reason):
    check = getattr(driver, "home_check", None)
    if isinstance(check, HomeCheck):
        return check.check(reason)


def run(driver, home, log):
    try:
        if driver.pause_targets is not None:
            driver.focus_game()
            driver.finish_before_pause()
        frame = pause_game(driver)
        if frame.in_battle is True:
            # A hit may land between the final world sample and the menu.
            driver.finish_before_pause(frame)
            frame = pause_game(driver)
        log("挂机 · 已确认游戏暂停")
        if home and not menu_ready(frame):
            log("挂机 · 暂停菜单仍未确认脱战，跳过本次家园检查，继续计时")
            return
        if home:
            with closing(HomeCheck(driver, log)) as check:
                check.check("定时检测", idle=True)
    finally:
        driver.release_inputs()
