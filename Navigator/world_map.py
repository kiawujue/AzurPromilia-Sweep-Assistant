"""Switch the displayed world through visible localized map labels only."""

import math

from bridge import Endpoint
from model import WORLDS
from recovery import DeferredStep, clock as time

BIG = "pageBigMap"
AREA = "pageWorldAreaMap"
CITY = "pageMainCity"


class MapTimeout(DeferredStep):
    """Only a failed, pre-transfer map interaction may be retried here."""


def ready(frame, world):
    return selectable(frame, BIG) and frame.scene == world and bool(frame.nodes)


def selectable(frame, page):
    return (frame.top_page == page and not frame.network_tip and not frame.network_wait
            and (page == AREA or (frame.mode == "map" and not frame.detail)))


class MapLabels(Endpoint):
    def start(self):
        self.subscribe("labels")

    def sample(self, page, name):
        if abs(time.time() - self.file.stat().st_mtime) > 0.4:
            raise ValueError("Lua 按钮数据过期")
        text = self.file.read_text("utf-8-sig").strip()
        if text.startswith("ERROR"):
            raise ValueError("Lua 查询失败 · " + text[6:126])
        stamp, top, *rows = text.split("|")
        if top != page:
            raise ValueError(f"当前顶层页面 {top or '未知'}，等待 {page}")
        points = [row.split(",")[1:] for row in rows if row.split(",")[0] == name]
        if len(points) != 1 or len(points[0]) != 2:
            raise ValueError(f"匹配到 {len(points)} 个同名按钮")
        return int(stamp), tuple(map(int, points[0]))

    def choose(self, driver, frame, name):
        page = frame.top_page
        previous = None
        reason = "未收到新样本"
        end = time.monotonic() + 6
        while time.monotonic() < end:
            # Let the opening animation settle before using the first pair.
            driver.pause(0.22 if previous is None else 0.09)
            try:
                stamp, point = self.sample(page, name)
            except (ValueError, OSError) as exc:
                reason = str(exc) if isinstance(exc, ValueError) else "按钮数据未就绪"
                previous = None
                continue
            if not (0 < point[0] < frame.width and 0 < point[1] < frame.height):
                previous, reason = None, "按钮超出游戏窗口"
                continue
            if previous and stamp > previous[0] and math.dist(previous[1], point) <= 2:
                reason = "未取得最新页面，或网络状态发生变化"

                def unchanged(current):
                    nonlocal reason
                    if (not selectable(current, page) or current.world != frame.world
                            or (page == BIG and current.scene != frame.scene)):
                        reason = (f"页面 {current.top_page} · 模式 {current.mode} · "
                                  f"地图 {current.scene} · 详情 {int(current.detail)}")
                        return False
                    if (current.width, current.height) != (frame.width, frame.height):
                        reason = "游戏窗口尺寸变化"
                        return False
                    try:
                        latest, at = self.sample(page, name)
                    except (OSError, ValueError) as exc:
                        reason = str(exc) if isinstance(exc, ValueError) else "按钮数据暂不可读"
                        return False
                    if latest < stamp or math.dist(at, point) > 2:
                        reason = f"坐标已变化 {point} → {at}" if latest >= stamp else "按钮样本已回退"
                        return False
                    return True

                if driver.click(frame, point, verify=unchanged):
                    return
                raise MapTimeout(f"取消点击「{name}」 · {reason}")
            reason = "样本未更新" if previous and stamp == previous[0] else "坐标尚未稳定"
            previous = stamp, point
        raise MapTimeout(f"未识别到稳定的「{name}」按钮 · {reason}")

    def wait_page(self, driver, page, timeout=4):
        previous = None
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            driver.pause(0.055)
            try:
                if abs(time.time() - self.file.stat().st_mtime) > 0.28:
                    continue
                stamp, top, *_ = self.file.read_text("utf-8-sig").strip().split("|")
                if top != page:
                    previous = None
                elif previous and previous != stamp:
                    return True
                else:
                    previous = stamp
            except (OSError, ValueError):
                previous = None
        return False


def select_world(driver, page, world, log=print):
    labels = MapLabels()
    target = WORLDS[world]

    def known(f):
        return (selectable(f, AREA)
                or (selectable(f, BIG) and f.scene in WORLDS and bool(f.nodes))
                or (f.mode == "play" and f.top_page == CITY and not f.network_tip and not f.network_wait))

    try:
        labels.start()
        for attempt in range(1, 4):
            try:
                # Always resume from the observed layer. Closing a layer here
                # restarts its animation and can undo a delayed transition.
                page = driver.wait(known, 5, "等待大地图或选区页超时",
                                   after=page.seq, timeout_error=MapTimeout)
                if page.top_page == CITY:
                    # M toggles the map. Recheck after a short transition before
                    # opening it, in case the selector or destination arrived.
                    driver.pause(.2)
                    page = driver.wait(known, 4, "打开地图前未确认当前页面",
                                       after=page.seq, timeout_error=MapTimeout)
                    if page.top_page == CITY:
                        driver.key(ord("M"))
                        page = driver.wait(lambda f: known(f) and f.top_page != CITY, 6,
                                           "未能重新打开大地图", after=page.seq, timeout_error=MapTimeout)
                if ready(page, world):
                    return page
                if page.top_page == BIG:
                    labels.choose(driver, page, "世界地图")
                    log("跨图 · 已点击「世界地图」，等待选区页")
                    page = driver.wait(lambda f: selectable(f, AREA) or ready(f, world), 6,
                                       "点击世界地图后未进入选区页", after=page.seq, timeout_error=MapTimeout)
                    if ready(page, world):
                        return page
                labels.choose(driver, page, target)
                log(f"跨图 · 已选择「{target}」，等待目标地图和节点就绪")
                return driver.wait(lambda f: ready(f, world), 12,
                                   f"点击「{target}」后目标地图或节点未就绪",
                                   after=page.seq, timeout_error=MapTimeout)
            except MapTimeout as exc:
                driver.release_inputs()
                log(f"跨图至{target} · 第 {attempt}/3 次未完成 · {exc}")
                if attempt == 3:
                    raise MapTimeout(f"跨图至{target}连续 3 次未完成 · {exc}") from exc
                driver.pause(0.35 * attempt)
    finally:
        labels.close()
