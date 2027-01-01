"""Recovery outcomes and a per-worker clock that excludes confirmed network waits."""

import math
import time as _time
import win32con
from contextvars import ContextVar

DEFERRED_SWEEP = 13


class DeferredStep(RuntimeError):
    """A known, uncompleted operation. Only resume a schedule after a confirmed pause."""


class MapPositionError(DeferredStep):
    """Map positioning failed before a transfer was sent."""


class DataTimeout(DeferredStep):
    """Fresh game frames arrived without the expected optional data."""


class _ActiveClock:
    _excluded = ContextVar("excluded_network_seconds", default=0.)

    def monotonic(self):
        return _time.monotonic() - self._excluded.get()

    def exclude(self, duration):
        self._excluded.set(self._excluded.get() + max(0., duration))

    def __getattr__(self, name):
        return getattr(_time, name)


clock = _ActiveClock()


def wait_data(driver, predicate, timeout, message, log, **options):
    """Only retry a specific readiness timeout, never cancellation or loss of focus."""
    try:
        return driver.wait(predicate, timeout=timeout, msg=message,
                           timeout_error=DataTimeout, **options)
    except DataTimeout:
        driver.release_inputs()
        log(f"{message} · 松键后重新读取一次")
        return driver.wait(predicate, timeout=timeout, msg=message,
                           timeout_error=DataTimeout, **options)


NETWORK_LIMIT = 180
NO_PROGRESS_LIMIT = 120


class NoProgress(RuntimeError):
    """Stop the active worker even if a nested action keeps renewing its deadline."""


class ProgressWatch:
    """Independent of input attempts, animation frames, camera motion and log output."""

    def __init__(self):
        self.next_check = 0
        self.mark()

    def mark(self):
        self.since = clock.monotonic()
        self.pages = set()
        self.locations = set()
        self.lowest = {}

    def check(self, read, now):
        if now < self.next_check:
            return
        self.next_check = now + 1
        try:
            frame = read()
        except (OSError, ValueError):
            frame = None
        if frame is not None:
            page = (frame.world, frame.mode, frame.top_page)
            location = (frame.world, math.floor(frame.x/3), math.floor(frame.y/3), math.floor(frame.z/3))
            changed = page not in self.pages or (frame.mode == "play" and location not in self.locations)
            self.pages.add(page)
            if frame.mode == "play":
                self.locations.add(location)
            if frame.in_battle and frame.target_hp:
                actor, hp = frame.target_hp
                if hp < self.lowest.get(actor, math.inf):
                    self.lowest[actor] = hp
                    changed = True
            if changed:
                self.since = now
        if now-self.since >= NO_PROGRESS_LIMIT:
            raise NoProgress(f"连续 {NO_PROGRESS_LIMIT} 秒未检测到任务进展 · {describe(frame)}")


class PageWaitTimeout(RuntimeError):
    """Only the requested transition timed out, not a cancellation or focus loss."""


def describe(frame):
    if frame is None:
        return "未收到新帧"
    return (f"页面 {frame.top_page or '未知'} · 模式 {frame.mode} · "
            f"地图 {frame.world} · 战斗 {frame.in_battle} · 捕捉 {frame.capture_active}")


def escape_page(driver, start, accepted, action, log, *, timeout_error=PageWaitTimeout,
                retry_source=None):
    """Retry a missed toggle once, only after two new frames on the same source page."""
    last = None

    def safe_source(frame):
        source = retry_source(frame) if retry_source else frame.mode == "play"
        return (frame.top_page == start.top_page and source
                and frame.in_battle is False and not frame.capture_active
                and not frame.network_wait and not frame.network_tip)

    def observe(current, *, recheck=False):
        nonlocal last
        previous, last = last, current
        if current.world != start.world:
            raise RuntimeError(f"{action}时地图已变化，停止输入")
        if accepted(current):
            return True
        return (recheck and previous is not None and current.seq != previous.seq
                and safe_source(previous) and safe_source(current))

    def wait(after, delay, recheck=False):
        return driver.wait(lambda f: observe(f, recheck=recheck), after=after,
                           timeout=delay, any_world=True, msg=action + "超时",
                           timeout_error=PageWaitTimeout)

    driver.key(win32con.VK_ESCAPE)
    try:
        return wait(start.seq, 2.5)
    except PageWaitTimeout:
        driver.release_inputs()
        log(f"{action}未确认 · {describe(last)}，松键后复核")
    if last is None:
        raise timeout_error(f"{action}超时 · 未收到新帧")
    driver.pause(0.25)
    after, last = last.seq, None
    try:
        current = wait(after, 5.5, recheck=True)
        if accepted(current):
            return current
        log(f"{action} · 已确认仍在 {current.top_page}，补按一次 Esc")
        driver.key(win32con.VK_ESCAPE)
        return wait(current.seq, 8)
    except PageWaitTimeout:
        raise timeout_error(f"{action}超时 · {describe(last)}") from None


def stop_message(error):
    """Give terminal failures a next step. Text is never used to authorize a retry."""
    text = str(error) or type(error).__name__
    if "用户已停止" in text or "用户已跳过" in text:
        return text
    reason = text.partition(" · 页面 ")[0].partition("，游戏已暂停")[0]
    if isinstance(error, PermissionError):
        hint = "关闭占用文件的程序，检查助手目录写入权限"
    elif isinstance(error, (ImportError, ArithmeticError, TypeError, LookupError)):
        hint = "保留运行日志和版本号，核对程序及资源是否完整"
    else:
        for words, hint in (
            (("进程", "焦点", "游戏窗口", "视口", "遮挡"), "切回原游戏窗口，核对游戏进程和窗口大小后重新连接"),
            (("重连", "网络", "Lua", "新帧", "后台输入", "会话"), "确认游戏联网且角色可操作，重新连接助手并核对位置更新"),
            (("星结卡", "投卡", "捕捉", "压血"), "先确认目标和捕捉结果，再检查卡片及保护设置"),
            (("领取", "拾取", "捡蛋", "奖励"), "先核对背包和点位状态，未领取的点位可单独重跑"),
            (("家园", "生产", "孵蛋"), "返回大世界，在家园中枢复核库存、空位和生产队列"),
            (("传送", "节点", "地图", "选区"), "返回大世界，核对当前区域、传送节点和地图筛选"),
            (("编队", "角色", "战斗", "特技", "锁定"), "确认角色存活、编队及目标状态，再检查战斗方案"),
            (("坐骑", "飞行", "路径", "路线", "受阻"), "回到可通行地面，核对坐骑和路线起点"),
            (("菜单", "页面", "弹窗", "界面", "暂停"), "手动处理当前弹窗，确认已回到大世界或暂停菜单"),
        ):
            if any(word in reason for word in words):
                break
        else:
            hint = "核对最后一条操作的结果，确认角色可操作后再运行未完成项"
    return f"{text} · 建议{hint}"
