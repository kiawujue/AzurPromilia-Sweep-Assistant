"""Switch the displayed world through visible localized map labels only."""

import math
from uuid import uuid4

from bridge import Endpoint
from model import BASE, READER_ID, ROOT, WORLDS
from recovery import DeferredStep, clock as time

BIG = "pageBigMap"
AREA = "pageWorldAreaMap"
CITY = "pageMainCity"


class MapTimeout(DeferredStep):
    """Only a failed, pre-transfer map interaction may be retried here."""


def ready(frame, world):
    return (frame.top_page == BIG and frame.mode == "map" and frame.scene == world
            and bool(frame.nodes) and not frame.detail and not frame.network_tip)


def selectable(frame, page):
    return (frame.top_page == page and not frame.network_tip
            and (page == AREA or (frame.mode == "map" and not frame.detail)))


class MapLabels(Endpoint):
    manifest = f"""[mod]
api=azlua1
id=kibo.maplabels
name=Map labels
version=0.1.0
entry=main.lua
enabled=true
depends={READER_ID}
""".encode()

    def __init__(self):
        self.folder = ROOT / "mods/kibo.maplabels"
        self.file = ROOT / "state/kibo.maplabels" / (uuid4().hex + ".txt")
        self.source = None

    def start(self, script="map_labels.lua"):
        code = (BASE / script).read_text("utf8")
        self.start_source(code)

    def start_source(self, code):
        bridge = (
            (BASE / "skill_bridge.lua")
            .read_text("utf8")
            .replace("kibo.skillscan", "kibo.maplabels")
        )
        self.publish(
            (
                f"local keep=1\nlocal output='{self.file.name}'\nlocal script=[==[\n"
                + code
                + "\n]==]\n"
                + bridge
            ).encode()
        )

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
            driver.pause(0.06)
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
                def unchanged(current):
                    if (not selectable(current, page) or current.world != frame.world
                            or (current.width, current.height) != (frame.width, frame.height)
                            or (page == BIG and current.scene != frame.scene)):
                        return False
                    try:
                        latest, at = self.sample(page, name)
                        return latest >= stamp and math.dist(at, point) <= 2
                    except (OSError, ValueError):
                        return False
                if driver.click(frame, point, verify=unchanged):
                    return
                raise MapTimeout(f"点击「{name}」前页面或坐标已变化，取消点击")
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

    def close(self):
        super().close()
        self.file.unlink(missing_ok=True)


def select_world(driver, page, world, log=print):
    labels = MapLabels()
    target = WORLDS[world]
    reset = None
    try:
        labels.start()
        for attempt in range(1, 4):
            try:
                # The region selector itself reports mode=busy. Only its top
                # page identifies it. Never dismiss an unrelated overlay.
                page = driver.wait(
                    lambda f: not f.network_tip and
                    (selectable(f, AREA) or (selectable(f, BIG) and f.nodes)
                     or (f.mode == "play" and f.top_page == CITY)),
                    5, "等待大地图或选区页超时", after=page.seq, timeout_error=MapTimeout)
                if ready(page, world):
                    return page
                if page.top_page == reset:
                    log(f"跨图 · 重新打开{target}所在的地图选择页")
                    driver.key(27 if reset == AREA else ord("M"))
                    page = driver.wait(
                        lambda f: not f.network_tip and ((selectable(f, BIG) and reset == AREA)
                            or (f.mode == "play" and f.top_page == CITY)),
                        4, "地图未按预期收起", after=page.seq, timeout_error=MapTimeout)
                reset = None
                if page.top_page == CITY:
                    driver.key(ord("M"))
                    page = driver.wait(lambda f: selectable(f, BIG) and f.nodes, 6,
                                       "未能重新打开大地图", after=page.seq, timeout_error=MapTimeout)
                if ready(page, world):
                    return page
                if page.top_page == BIG:
                    reset = BIG
                    labels.choose(driver, page, "世界地图")
                    reset = None
                    page = driver.wait(lambda f: selectable(f, AREA) or ready(f, world), 4,
                                       "点击世界地图后未进入选区页", after=page.seq, timeout_error=MapTimeout)
                    if ready(page, world):
                        return page
                reset = AREA
                labels.choose(driver, page, target)
                reset = None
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
