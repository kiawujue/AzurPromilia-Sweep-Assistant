"""Personal files live beside the distributed EXE. Source runs keep their old paths."""

import os
import shutil
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("KIBO_USER_DATA", BASE))
STRICT_NAVIGATION = DATA / "routes" / "strict-navigation"
STRICT_HEIGHT_FILE = DATA / "routes" / "strict-height.json"
DEFAULT_STRICT_HEIGHT = 3.0
HEIGHT_RANGE = (0.1, 99.9)


def read_strict_height():
    try:
        value = float(STRICT_HEIGHT_FILE.read_text("utf8"))
        if HEIGHT_RANGE[0] <= value <= HEIGHT_RANGE[1]:
            return round(value, 1)
    except (OSError, ValueError):
        pass
    return DEFAULT_STRICT_HEIGHT


SETTINGS = ("rotation.json", "tasks.json", "catch_rules.json", "refresh.json")


def initialize(target, *sources):
    """Import old profiles once, in priority order. Never merge into an existing profile."""
    if target.is_dir():
        return
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".kibo-") as tmp:
        stage = Path(tmp) / "UserData"
        stage.mkdir()
        for source in sources:
            routes = source / "routes"
            files = [source / name for name in SETTINGS]
            files.extend(routes.glob("*.json"))
            files.extend((routes / "chests").glob("*.json"))
            for file in files:
                dest = stage / file.relative_to(source)
                if file.is_file() and not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(file, dest)
        stage.rename(target)


def precise_navigation():
    import sys

    if "--scheduled" in sys.argv:
        if "--precise" in sys.argv:
            return True
        if "--normal-navigation" in sys.argv:
            return False
    return STRICT_NAVIGATION.is_file()
