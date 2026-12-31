"""Collect a temporary Lua feed while the user controls the game."""

import argparse
from recovery import clock as time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from bridge import Endpoint
from model import BASE, ROOT

# A rapid lock recovery can reopen the module before the manager observes
# its removal. The still-running reader must publish to the same destination.
_DEFENSE_FILE = uuid4().hex + ".txt"


class Feed(Endpoint):
    manifest = """[mod]
api=azlua1
id=kibo.skillscan
name=奇波技能采集 · 只读
version=0.1.0
description=记录附近奇波的技能和当前角色的受击时间
entry=main.lua
enabled=true
""".encode()

    def __init__(self, root=ROOT):
        self.folder = root / "mods/kibo.skillscan"
        self.source = None
        self.file = root / "state/kibo.skillscan" / (uuid4().hex + ".txt")

    def start(self, *, capture=True, feedback=False):
        if self.folder.exists():
            raise ValueError("已有采集模块，未覆盖")
        if not capture and not feedback:
            self.file = self.file.with_name(_DEFENSE_FILE)
        code = (BASE / "enemy_skill.lua").read_text("utf-8-sig")
        code = (
            f"local defenseFeedback={str(feedback).lower()}\nlocal captureTracks="
            + str(capture).lower()
            + "\n"
            + code.replace("-- DAMAGE_DATA", (BASE / "skill_data.lua").read_text("utf-8-sig"))
        )
        body = (BASE / "skill_bridge.lua").read_text("utf-8-sig")
        self.publish(
            (
                f"local keep={12 if capture else 2}\nlocal output='{self.file.name}'\nlocal script=[==[\n"
                + code
                + "\n]==]\n"
                + body
            ).encode()
        )

    def close(self):
        super().close()
        self.file.unlink(missing_ok=True)


def collect(seconds, directory):
    directory.mkdir(exist_ok=True, parents=True)
    path = directory / (datetime.now().strftime("session-%Y%m%d-%H%M%S") + ".log")
    print(path, flush=True)
    feed = Feed()
    start = time.monotonic()
    last = -1
    try:
        feed.start()
        with path.open("x", encoding="utf8") as out:
            while time.monotonic() - start < seconds and not path.with_suffix(".stop").exists():
                time.sleep(0.04)
                try:
                    data = feed.file.read_text("utf-8-sig")
                except (FileNotFoundError, PermissionError):
                    if last < 0 and time.monotonic() - start > 15:
                        raise RuntimeError("未收到游戏采样，请进入大世界并确认 AzurLua 运行中")
                    continue
                if data.startswith("ERROR"):
                    raise RuntimeError(data)
                for row in data.splitlines():
                    if not row:
                        continue
                    stamp = int(row.split(",")[0])
                    if stamp <= last:
                        continue
                    if last < 0:
                        print("Connected", row[:300], flush=True)
                    sample, *tracks = row.split("@")
                    if tracks:
                        with path.with_suffix(".tracks").open("a", encoding="utf8") as info:
                            for track in tracks:
                                info.write(track + "\n")
                    out.write(sample + "\n")
                    last = stamp
                out.flush()
    finally:
        feed.close()
        path.with_suffix(".stop").unlink(missing_ok=True)
    return path


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--seconds", type=int, default=180)
    cli.add_argument("--directory", type=Path, default=BASE / "skill_samples")
    cfg = cli.parse_args()
    from skill_book import build

    collect(cfg.seconds, cfg.directory)
    build(cfg.directory)
