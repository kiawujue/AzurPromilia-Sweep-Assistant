"""Refresh only the Region Bosses layer of the public Azur Promilia Wiki map.

Run manually with Python. The game and the route planner never need the network.
An optional local map.json allows the same validation against an archived export.
"""

import json
import math
import subprocess
import sys
from pathlib import Path

from model import BASE, BOSS_MAP_PINS, FORMS, MAPS

PAGE = "https://azurpromiliawiki.net/en/map/"
SOURCE = "https://azurpromiliawiki.net/data/map.json"
OUTPUT = BASE / "maps/region_bosses.json"


def collect(data):
    types = {key for key, value in data["types"].items() if value["c"] == "boss"}
    groups = [
        row
        for row in json.loads((BASE / "groups.json").read_text("utf8"))
        if row[0] in MAPS and row[3] == 99013
    ]
    pins = {(b.world, b.wiki): b for b in BOSS_MAP_PINS.values()}
    result = {}
    for world, (image, cx, cz, size) in MAPS.items():
        region = Path(image).stem
        for marker in data["maps"][region]:
            if marker[0] not in types:
                continue
            _, u, v, key, title, *pet = marker
            x, z = cx + u * size / 8192, cz + v * size / 8192
            # The site rounds each axis to one pixel of an 8192-wide map.
            nearby = [
                g
                for g in groups
                if g[0] == world
                and math.hypot(g[4] - x, g[6] - z) <= size / 8192 / math.sqrt(2) + 0.001
            ]
            if len(nearby) != 1:
                raise ValueError(f"{region}/{key} {title} 的本地首领坐标匹配数为 {len(nearby)}")
            _, obj, gid, _, x, y, z, _, pets = nearby[0]
            if len(pets) != 1 or (pet and int(pet[0]) != pets[0]):
                raise ValueError(f"{region}/{key} {title} 的奇波编号与本地数据不符")
            pin = pins.pop((world, key), None)
            # Negative IDs are local markers only. A Wiki entry is not a teleport.
            ident = pin.id if pin else -obj
            if ident in result:
                raise ValueError(f"重复的首领编号 {ident}")
            result[ident] = {
                "world": world,
                "id": ident,
                "name": pin.name if pin else FORMS[pets[0]]["name"],
                "x": x,
                "y": y,
                "z": z,
                "pet": pets[0],
                "wiki": key,
                "conditional": bool(data["info"].get(f"{region}:{key}")),
                "object_id": obj,
                "group_id": gid,
            }
    if pins or len(result) != len(groups) or not result:
        raise ValueError("地区首领与本地首领或传送点未完全匹配，保留上次结果")
    return list(result.values())


if __name__ == "__main__":
    raw = (
        Path(sys.argv[1]).read_bytes()
        if len(sys.argv) > 1
        else subprocess.check_output(
            ["curl.exe", "-fsSL", "--max-time", "30", "--referer", PAGE, SOURCE]
        )
    )
    bosses = collect(json.loads(raw))
    tmp = OUTPUT.with_suffix(".tmp")
    tmp.write_text(json.dumps(bosses, ensure_ascii=False, indent=2) + "\n", "utf8")
    tmp.replace(OUTPUT)
    print(f"已核对 {len(bosses)} 个地区首领，写入 {OUTPUT}")
