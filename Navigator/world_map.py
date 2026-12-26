"""Switch the displayed world through visible localized map labels only."""

import time
from uuid import uuid4

from bridge import Endpoint
from model import BASE, READER_ID, ROOT, WORLDS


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

    def point(self, driver, page, name):
        previous = None
        end = time.monotonic() + 7
        while time.monotonic() < end:
            driver.pause(0.06)
            try:
                if abs(time.time() - self.file.stat().st_mtime) > 0.28:
                    continue
                stamp, top, *rows = self.file.read_text("utf-8-sig").strip().split("|")
                points = [
                    tuple(map(int, row.split(",")[1:])) for row in rows if row.split(",")[0] == name
                ]
                if top != page or len(points) != 1 or len(points[0]) != 2:
                    previous = None
                    continue
                if previous and previous[0] != stamp and previous[1] == points[0]:
                    return points[0]
                previous = stamp, points[0]
            except (ValueError, OSError):
                continue
        raise RuntimeError(f"未识别到稳定的「{name}」按钮，未点击")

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


def select_world(driver, page, world):
    labels = MapLabels()
    try:
        labels.start()
        for top, title in (("pageBigMap", "世界地图"), ("pageWorldAreaMap", WORLDS[world])):
            point = labels.point(driver, top, title)
            driver.click(page, point)
            driver.pause(0.45)
        return driver.wait(
            lambda v: v.mode == "map" and v.scene == world and v.nodes,
            12,
            "世界地图未切换到目标区域，未选择传送点",
            after=page.seq,
        )
    finally:
        labels.close()
