"""Personal files live beside the distributed EXE. Source runs keep their old paths."""

import os
import shutil
import tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("KIBO_USER_DATA", BASE))
DEFAULT_STRICT_HEIGHT = 3.0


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
            # A first launch must not import old route libraries, recordings
            # or terrain caches from another version of the assistant.
            files.extend(file for file in routes.glob("*.json")
                         if file.name == "avoid-boss.json"
                         or file.name.startswith(("ignored-","manual-ignored-","invalid-")))
            files.extend((routes / "chests").glob("*.json"))
            for file in files:
                dest = stage / file.relative_to(source)
                if file.is_file() and not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(file, dest)
        stage.rename(target)
