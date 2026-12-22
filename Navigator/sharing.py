"""Exchange a single catalogue route or combat plan without replacing local entries."""

import json
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

import route_book as book
import sweep
from path_library import Library


def filename(title):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", title) + ".json"


def unique_name(name, existing, limit):
    if not isinstance(name, str) or not name.strip() or not name.isprintable():
        raise ValueError("文件中的名称无效")
    taken = {n.casefold() for n in existing}
    index = 1
    while True:
        suffix = "" if index == 1 else f" ({index})"
        candidate = name.strip()[:limit - len(suffix)].rstrip() + suffix
        if candidate.casefold() not in taken:
            return candidate
        index += 1


def write_json(path, data):
    path = Path(path)
    text = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    pending = None
    try:
        with NamedTemporaryFile("w", encoding="utf8", dir=path.parent, delete=False) as temp:
            pending = Path(temp.name)
            temp.write(text)
        pending.replace(path)
    finally:
        if pending:
            pending.unlink(missing_ok=True)


def route_document(app):
    if not app.pet or not app.path:
        raise ValueError("请选择有可用路径的奇波")
    category = "种族" if app.mode == book.FAMILY else "名称"
    title = book.title(app.pet, app.mode)
    if app.system.isChecked():
        name = f"{title} · 默认路径"
        data = {
            "schema": 3,
            "lines": app.path,
            "transfers": app.transfers,
            "stations": sweep.coordinates(app.path, app.chart.spots),
            "edits": app.chart.shape.edits(current_only=True),
        }
    else:
        record = app.library.records[app.library.selected]
        name, data = record["name"], record["data"]
    return {
        "format": "kibo.sweep",
        "version": 1,
        "world": app.world,
        "category": category,
        "pet": app.pet,
        "title": title,
        "name": name,
        "data": data,
    }


def import_route(path, catalogue, pools):
    try:
        doc = json.loads(Path(path).read_text("utf-8-sig"))
        if doc["format"] != "kibo.sweep" or doc["version"] != 1:
            raise ValueError("请选择助手导出的扫荡路径文件")
        world, pet = doc["world"], doc["pet"]
        mode = {"名称": book.NAME, "种族": book.FAMILY}[doc["category"]]
        if type(world) is not int or type(pet) is not int:
            raise ValueError("地图或奇波编号无效")
        entry = catalogue[world, mode][pet]
        excluded = {
            s.line for s in entry.spots
            if sweep.member_ids(s, None if mode == book.FAMILY else pet) <= entry.ignored
        }
        data = doc["data"]
        lines, _, transfers = sweep.decode_user(data, entry.spots, excluded)
        if not lines or any(n is not None and (type(n) is not int or n not in pools[world])
                            for n in transfers):
            raise ValueError("传送点或站点与当前地图不匹配")
        name = doc["name"]
    except (KeyError, IndexError, TypeError, AttributeError, OverflowError, RecursionError) as exc:
        raise ValueError("无法识别路径，请核对地图、奇波类别和站点") from exc
    file = sweep.drawing(world, pet, mode)
    legacy = file.with_name(f"sweep-{world}-{pet}-0.json") if mode == book.NAME else None
    lib = Library(file, legacy)
    name = unique_name(name, (r["name"] for r in lib.records.values()), 40)
    lib.save(name, data)
    return world, mode, pet, name
