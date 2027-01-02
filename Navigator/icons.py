"""Use the Wiki's original WebP sprite grids directly in Qt."""

import json
from functools import lru_cache

from PySide6.QtGui import QImage

from model import BASE

ASSETS = BASE / "maps"
PORTRAITS = {
    int(pet): slot
    for pet, slot in json.loads((ASSETS / "portraits.json").read_text("utf8")).items()
}


@lru_cache(maxsize=2)
def atlas(name):
    return QImage(str(ASSETS / f"sprite_{name}.webp"))


@lru_cache(maxsize=256)
def portrait(pet):
    # Full-resolution Mimic portrait from https://azurpromiliawiki.net/en/k/500602/
    if pet == 500602:
        image = QImage(str(ASSETS / "500602.webp"))
        if not image.isNull():
            return image
    if pet not in PORTRAITS:
        return QImage(str(ASSETS / f"{pet}.webp")) if pet else QImage()
    row, col = divmod(PORTRAITS[pet], 20)
    return atlas("kibo").copy(col * 88, row * 88, 88, 88)


@lru_cache(maxsize=2)
def transfer_icon(simple):
    # The travel icons occupy columns 4 and 6 of the second row.
    return atlas("mark").copy(216 if simple else 360, 72, 72, 72)
