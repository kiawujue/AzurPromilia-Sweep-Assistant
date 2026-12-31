"""Region bosses and their corresponding encounter groups."""

import json
from dataclasses import dataclass
from functools import lru_cache

from PySide6.QtGui import QImage

from icons import portrait
from model import BASE, DAILY_BOSSES, Boss, DailyBoss, Spot


@dataclass(frozen=True)
class RegionBoss(Boss):
    object_id: int
    group_id: int


REGION_BOSSES = {
    boss.id: boss
    for boss in (
        RegionBoss(**row)
        for row in json.loads((BASE / "maps/region_bosses.json").read_text("utf8"))
    )
}
_OBJECTS = {(b.world, b.object_id): b for b in REGION_BOSSES.values()}
_FORMS = {(b.world, b.pet): b for b in REGION_BOSSES.values() if b.pet}


def boss_spawn(world, obj, group, pet):
    boss = _OBJECTS.get((world, obj))
    if boss and boss.group_id == group and boss.pet == pet:
        return boss
    return next((b for b in DAILY_BOSSES.get(world, ())
                 if (b.object_id, b.group_id, b.pet) == (obj, group, pet)), None)


def boss_site(spot):
    return bool(spot and any(boss_for(p) for p in spot.sites))


def boss_interlude(frame):
    """The game may hide the HUD or suspend player controls between phases."""
    return frame.mode == "busy" or (
        frame.mode == "play" and frame.top_page != "pageGetPet" and (
            frame.mount < 0 or not frame.current or not frame.team or (
                frame.mount == 0 and frame.mount_controls is False
                and frame.top_page not in ("", "pageMainCity")
            )
        )
    )


def wait_boss_hud(driver, frame, log):
    if not boss_interlude(frame):
        return frame
    driver.release_inputs()
    log("BOSS 过场或操作界面暂不可用，松开按键，等待恢复")
    current = driver.wait(
        lambda v: not boss_interlude(v) and (v.mode != "play" or v.current and v.team),
        timeout=90, msg="BOSS 操作界面长时间未恢复，已停止输入",
    )
    log("BOSS 操作界面恢复，重新核对现场")
    return current


def boss_for(spot: Spot) -> RegionBoss | DailyBoss | None:
    """Do not classify nearby regular spawns of the same species as bosses."""
    if spot.object_id:
        if getattr(spot, "kind", None) == "日常BOSS":
            return next((b for b in DAILY_BOSSES.get(spot.world, ())
                         if (b.object_id, b.group_id, b.pet) == (spot.object_id, spot.group_id, spot.pet)), None)
        boss = _OBJECTS.get((spot.world, spot.object_id))
        if boss and spot.pet == boss.pet and spot.group_id in (0, boss.group_id):
            return boss
        return None
    # Wiki-only points have no object ID. Allow only the map rounding error.
    boss = _FORMS.get((spot.world, spot.pet))
    if boss and boss.dist(spot) <= 0.24 and (spot.y is None or abs(boss.y - spot.y) <= 0.5):
        return boss
    return None


@lru_cache(maxsize=32)
def get_icon(boss: Boss) -> QImage:
    """Reuse the cached Wiki portraits and its 'bs' marker for unpictured bosses."""
    image = portrait(boss.pet)
    return QImage(str(BASE / "maps/boss.png")) if image.isNull() else image
