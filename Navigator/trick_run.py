"""One-team Abyss automation. Inputs go through the assistant's Python driver."""

from recovery import clock as time

from combat import Inputs
from model import STATUS_READ_ERRORS, game_pid
from tricks import PREPARATION, SLOTS, Reader, fill_empty, lineup, pending, with_party

INTRO = "pageAbbysBuffInfo"
HUD = "pageMainCity"
PAUSE = "pageAbbysInsideSinglePause"
TIP = "pageCommonTip"


def paused(s):
    return s.page == PAUSE and "retry" in s.points


def adjustment(s):
    return (
        s.page == TIP
        and "confirm" in s.points
        and set(s.prompt.splitlines())
        == {
            "编队调整",
            "编队调整后，关卡将被重置，是否放弃当前挑战",
        }
    )


class Challenge:
    def __init__(self, driver, reader, log):
        self.driver = driver
        self.reader = reader
        self.log = log
        self.level = None
        self.heroes = None
        self.interrupted = driver.interrupted

    def guard(self):
        self.driver.guard()
        if self.driver.interrupted != self.interrupted:
            raise RuntimeError("游戏失去焦点，请重新启动奇波特技")

    def wait(self, predicate, message, timeout=6, *, stable=False):
        end = time.monotonic() + timeout
        self.driver.deadline = end + 5
        previous = None
        last = ""
        reviewed = False
        while True:
            if time.monotonic() >= end:
                if reviewed or timeout < 3:
                    break
                reviewed = True
                previous = None
                self.log(f"{message} · 再等 3 秒复核界面，不重复操作")
                end = time.monotonic() + 3
                self.driver.deadline = end + 5
            self.guard()
            s = self.reader.read()
            if s is None:
                self.driver.pause(0.03)
                continue
            last = s.page
            if predicate(s):
                if not stable or previous == self.identity(s):
                    return s
                previous = self.identity(s)
            else:
                previous = None
        suffix = f" · 当前界面 {last}" if last else " · Lua 数据未更新"
        raise RuntimeError(message + suffix)

    @staticmethod
    def identity(s):
        return (
            s.page,
            s.world,
            s.width,
            s.height,
            s.level,
            s.teams,
            s.lists,
            s.heroes,
            s.pets,
            s.editing,
            s.box,
            s.points,
            s.prompt,
            tuple((i, q.hero, q.species) for i, q in sorted(s.skills.items()))
            if s.page == INTRO
            else (),
        )

    def check_session(self):
        # These pauses are interruptible. No input has been sent, so only
        # retry reading the host's status, never a potentially delivered click.
        for delay in (0, 0.08, 0.16, 0.32, 0.6):
            if delay:
                self.driver.pause(delay)
            self.guard()
            try:
                pid = game_pid()
            except STATUS_READ_ERRORS as exc:
                if not delay:
                    self.log("特技恢复 · 暂时读不到 AzurLua 状态，正在重新核对")
                failure = exc
                continue
            if pid != self.driver.pid:
                raise RuntimeError("游戏进程已改变")
            if delay:
                self.log("特技恢复 · AzurLua 状态已恢复，重新确认当前界面")
            return
        raise RuntimeError(
            "持续无法读取 AzurLua 的 status.json，未点击，请检查连接"
        ) from failure

    def click(self, s, key, *, settle=True):
        if key not in s.points:
            raise RuntimeError("未找到可用的深渊控件")
        self.check_session()
        # Never re-use coordinates after a transition, scroll or focus change.
        fresh = self.wait(
            lambda f: self.identity(f) == self.identity(s), "点击前界面已变化", 1
        )
        self.driver.click(fresh, fresh.points[key])
        if settle:
            self.driver.pause(0.19)

    def check_team(self, s):
        if reason := s.blocker():
            raise RuntimeError(reason)
        if self.level is None:
            self.level, self.heroes = s.level, s.heroes
        if s.level != self.level or self.heroes != s.heroes:
            raise RuntimeError("关卡或出战角色已改变，停止调整编队")
        return s

    def ready(self, predicate=lambda s: True, message="未确认单编队选角页", timeout=6):
        def matches(s):
            if s.page != PREPARATION:
                return False
            if s.teams > 1 or s.lists > 1 or s.box < 0 or s.editing < 0:
                self.check_team(s)
            return not s.blocker() and predicate(self.check_team(s))

        return self.wait(matches, message, timeout, stable=True)

    def select(self, s, slot, task):
        self.log(f"特技选宠 · {slot} 号位 · {task.name} · {task.position}")
        if s.editing != slot:
            self.click(s, f"slot{slot}")
            s = self.ready(
                lambda f: f.editing == slot and f.box > 0 and "scroll" in f.points,
                f"未能打开 {slot} 号位的奇波小屋",
            )
        while s.box != task.house:
            if s.editing != slot or s.box <= 0:
                raise RuntimeError("小屋或所选槽位发生变化")
            step = 1 if s.box < task.house else -1
            target = s.box + step
            for attempt in range(3):
                self.click(s, "next" if step > 0 else "prev")
                # An opening animation can absorb the first arrow click. Only
                # retry if the same box is still fully displayed.
                before = s
                until = time.monotonic() + 1.1
                s = self.ready(
                    lambda f, target=target, until=until: (
                        f.editing == slot
                        and "scroll" in f.points
                        and (f.box == target or time.monotonic() >= until)
                    ),
                    f"未能切换到 {target} 号小屋",
                )
                if s.box == target:
                    break
                if s.box != before.box or attempt == 2:
                    raise RuntimeError(f"未能切换到 {target} 号小屋，已停止选宠")

        key = "pet" + task.guid
        if key not in s.points:
            if "scroll" not in s.points:
                raise RuntimeError("小屋列表尚未加载")
            self.driver.move(s, *s.points["scroll"])
            self.driver.pause(0.12)
            direction = -1 if task.box % 100 > 15 else 1
            for _ in range(10):
                self.guard()
                self.driver.scroll_interaction(direction)
                self.driver.pause(0.05)
            self.driver.pause(0.28)
            s = self.ready(
                lambda f: f.editing == slot and f.box == task.house and key in f.points,
                f"没有在 {task.house} 号小屋找到「{task.name}」，请核对筛选和位置",
            )
        if (
            s.editing != slot
            or s.box != task.house
            or s.tasks[task.species].guid != task.guid
        ):
            raise RuntimeError("奇波位置发生变化，取消选宠")
        self.click(s, key)
        return self.ready(
            lambda f: f.pets.get(slot) == task.guid,
            f"未确认 {slot} 号位已换为「{task.name}」",
        )

    def prepare(self, s, team):
        self.check_team(s)
        planned = team | fill_empty(s, team)
        for slot, task in planned.items():
            if s.pets.get(slot) != task.guid:
                if task.slot or not task.box or task.guid == "0":
                    raise RuntimeError(f"{slot} 号位奇波已变化，请重新核对编队")
                s = self.select(s, slot, task)
        for slot, task in planned.items():
            if s.pets.get(slot) != task.guid or (
                slot in team and not s.tasks[task.species].ready
            ):
                raise RuntimeError(f"开始前核对失败 · {slot} 号位「{task.name}」")
        return s

    def battle_frame(self, s, team):
        if s.page != HUD or s.world != self.arena or not s.active:
            raise RuntimeError(f"深渊战斗界面已变化 · {s.page}")
        if set(s.skills) != set(SLOTS) or s.active not in {
            q.hero for q in s.skills.values()
        }:
            raise RuntimeError("未确认当前角色和全部 3 个奇波技能")
        for slot, task in team.items():
            skill = s.skills.get(slot)
            if not skill or skill.species != task.species:
                raise RuntimeError(f"战斗中未确认 {slot} 号位「{task.name}」")
        return s

    def advance(self, s, team):
        controls = Inputs(self.driver)
        self.driver.deadline = time.monotonic() + 15
        start = time.monotonic()
        dashes = 0
        missing = 0
        last_seen = start
        try:
            controls.press(ord("W"))
            while time.monotonic() - start < 4:
                self.guard()
                fresh = self.reader.read()
                if fresh:
                    last_seen = time.monotonic()
                    s = self.battle_frame(fresh, team)
                    # A marker can blink out for a frame between distance updates.
                    missing = missing + 1 if s.distance < 0 else 0
                    if not s.standby and (0 <= s.distance <= 8 or missing >= 2):
                        return s
                if time.monotonic() - last_seen > 0.8:
                    raise RuntimeError("前进时 Lua 数据中断")
                if dashes < 2 and time.monotonic() - start >= 0.2 + 0.25 * dashes:
                    self.driver.key(0xA0)  # Left Shift
                    dashes += 1
                self.driver.pause(0.02)
        finally:
            controls.clear()
        raise RuntimeError("前进后仍未确认进入战斗区域，停止输入")

    def cast(self, s, slot, team):
        initial = s.skills[slot]
        attempts = switches = ready_samples = 0
        retry_q = retry_switch = 0
        self.driver.deadline = time.monotonic() + 20
        until = time.monotonic() + 12
        last_seen = time.monotonic()
        while time.monotonic() < until:
            self.guard()
            now = time.monotonic()
            fresh = self.reader.read()
            if fresh is None:
                if now - last_seen > 1.5:
                    raise RuntimeError("等待施放时 Lua 数据中断")
                self.driver.pause(0.015)
                continue
            last_seen = now
            s = self.battle_frame(fresh, team)
            q = s.skills.get(slot)
            if (
                not q
                or q.hero != initial.hero
                or q.species != initial.species
                or not q.alive
            ):
                raise RuntimeError(f"{slot} 号位角色或奇波已发生变化或倒地")
            # Command animation, lost readiness and a key-down are not proof.
            # Only the pet's own ultimate or its fresh cooldown confirms the cast.
            if attempts and (q.casting or (q.cooling and not q.ordering)):
                evidence = "奇波施放" if q.casting else "奇波进入冷却"
                name = (
                    s.tasks[q.species].name if q.species in s.tasks else str(q.species)
                )
                self.log(f"特技施放 · {slot} 号位 · {name} · 已确认{evidence}")
                return s
            if s.active != q.hero:
                if attempts:
                    raise RuntimeError(f"{slot} 号位施放尚未确认，当前角色已改变")
                if not q.switching and now >= retry_switch and switches < 5:
                    self.driver.key(ord(str(slot)))
                    switches += 1
                    retry_switch = now + 0.9
            elif (
                q.ready
                and not q.switching
                and not q.ordering
                and not q.cooling
                and not q.casting
            ):
                ready_samples += 1
                if not attempts or (
                    now >= retry_q and attempts < 3 and ready_samples >= 3
                ):
                    self.driver.key(ord("Q"))
                    attempts += 1
                    retry_q = now + 1.0
                    ready_samples = 0
            else:
                ready_samples = 0
        raise RuntimeError(f"{slot} 号位未确认奇波特技施放，未计入本轮")

    def dismiss_intro(self, intro):
        # An entrance animation can absorb a click. Retry only after new
        # frames still show the very same prompt and the same three pets.
        expected = self.identity(intro)
        for attempt in range(3):
            self.click(intro, "dismiss", settle=False)
            retry_at = time.monotonic() + 1.5 if attempt < 2 else float("inf")

            def result(f, retry_at=retry_at):
                if f.world != self.arena:
                    raise RuntimeError("关闭入场提示时深渊场景已变化")
                if f.page == HUD and f.active:
                    return True
                if f.page == TIP:
                    raise RuntimeError("出现其他确认框，停止关闭入场提示")
                return time.monotonic() >= retry_at and self.identity(f) == expected

            frame = self.wait(result, "未能关闭深渊入场提示")
            if frame.page == HUD:
                self.log("特技入场 · 已确认关闭入场提示")
                return frame
            self.log("特技恢复 · 入场提示仍在，重新核对「点击任意处关闭」")
            intro = frame
        raise RuntimeError("未能关闭深渊入场提示")

    def play(self, intro, team):
        if intro.page != INTRO or "dismiss" not in intro.points or not intro.active:
            raise RuntimeError("未确认深渊入场提示")
        self.arena = intro.world
        if any(
            i not in intro.skills or intro.skills[i].species != t.species
            for i, t in team.items()
        ):
            raise RuntimeError("入场奇波与本队目标不符")
        if set(intro.skills) != set(SLOTS):
            raise RuntimeError("未确认 3 个出战奇波，停止挑战")
        s = self.dismiss_intro(intro)
        self.battle_frame(s, team)
        s = self.advance(s, team)
        for slot in SLOTS:
            s = self.cast(s, slot, team)
        return s

    def menu(self, team):
        self.driver.deadline = time.monotonic() + 15
        for _ in range(5):
            latest = self.wait(
                lambda f: f.page in (HUD, PAUSE), "未确认深渊战斗界面", 2
            )
            if latest.page == PAUSE:
                return self.wait(paused, "未识别到深渊重试菜单", stable=True)
            self.battle_frame(latest, team)
            self.driver.key(27)
            end = time.monotonic() + 0.9
            while time.monotonic() < end:
                self.driver.pause(0.04)
                s = self.reader.read()
                if not s:
                    continue
                if s.page != HUD:
                    return self.wait(paused, "未识别到深渊重试菜单", stable=True)
                self.battle_frame(s, team)
        raise RuntimeError("未确认深渊暂停菜单")

    def enter(self, s, team):
        if s.page == PREPARATION:
            self.check_team(s)
            self.click(s, "start")
        elif paused(s) and s.world == self.arena:
            self.click(s, "retry")
        else:
            raise RuntimeError("当前界面不允许开始或重试挑战")

        def loaded(f):
            if f.page == TIP:
                raise RuntimeError("开始挑战时出现额外确认，请手动检查编队")
            return (
                f.page == INTRO
                and "dismiss" in f.points
                and f.active
                and set(f.skills) == set(SLOTS)
            )

        intro = self.wait(loaded, "未确认入场提示和 3 个奇波技能", 45, stable=True)
        self.play(intro, team)
        return self.menu(team)

    def reconfigure(self, s):
        if not paused(s) or s.world != self.arena:
            raise RuntimeError("未确认本轮暂停菜单，停止换队")
        if "adjust" not in s.points:
            s = self.wait(
                lambda f: paused(f) and f.world == self.arena and "adjust" in f.points,
                "未确认编队调整按钮，停止换队",
                stable=True,
            )
        self.log("特技换队 · 返回单编队选角页")
        self.click(s, "adjust")
        tip = self.wait(adjustment, "未确认编队调整提示，未点击确认", stable=True)
        self.click(tip, "confirm")
        return self.ready(timeout=35)

    def confirmed(self, before, team):
        def synced(s):
            if s.page != PAUSE or s.world != self.arena:
                raise RuntimeError("回读图鉴时已离开深渊暂停菜单")
            return (
                paused(s)
                and s.book_stamp > before.book_stamp
                and all(
                    s.tasks[t.species].count > before.tasks[t.species].count
                    for t in team.values()
                )
            )

        return self.wait(synced, "本轮特技已施放，但图鉴次数未全部增加，已停止重试", 8)

    def run(self):
        self.driver.focus_game()
        s = self.ready()
        rounds = 0
        while todo := pending(s.tasks):
            team = lineup(s, todo)
            s = self.prepare(s, team)
            while True:
                rounds += 1
                names = "、".join(t.name for t in team.values())
                self.log(f"特技挑战 · 第 {rounds} 轮 · {names}")
                before = s
                self.enter(s, team)
                s = self.confirmed(before, team)
                self.driver.mark_progress()
                actual = [s.tasks[t.species] for t in team.values()]
                self.log(
                    "特技进度 · " + "、".join(f"{t.name} {t.progress}" for t in actual)
                )
                # The pause screen has no slot controls. Retain the species
                # verified on entry, including pets with no copy in a house.
                party = {slot: t.species for slot, t in team.items()}
                current = with_party(s.tasks, party)
                remaining = pending(current)
                if not remaining:
                    self.log(f"特技结束 · 已核对 {rounds} 轮图鉴进度，停在深渊暂停菜单")
                    return
                replacements = [
                    t for t in remaining[:3] if t.species not in party.values()
                ]
                if replacements:
                    names = "、".join(f"{t.name} {t.progress}" for t in replacements)
                    self.log(f"特技换队 · 下一批待刷 · {names}")
                    s = self.reconfigure(s)
                    break
                # All three still cast. Only unfinished tasks need a fresh
                # increment, so completed teammates can stay for every retry.
                team = {
                    slot: current[species]
                    for slot, species in party.items()
                    if not current[species].done
                }
                if len(team) < len(party):
                    self.log(
                        f"特技进度 · 无待换奇波，原队继续刷 {len(team)} 种未完成任务"
                    )
        self.log("特技结束 · 没有可出战的未完成任务")


def run(driver, log):
    try:
        Challenge(driver, Reader(), log).run()
    finally:
        driver.release_inputs()
