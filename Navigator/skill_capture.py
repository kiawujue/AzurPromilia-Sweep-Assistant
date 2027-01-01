"""Collect a temporary Lua feed while the user controls the game."""

import argparse
from recovery import clock as time
from datetime import datetime
from pathlib import Path

from bridge import Endpoint, Session
from model import BASE, ROOT, READER_ID

class Feed(Endpoint):
    def start(self, *, capture=True, feedback=False):
        if capture:
            self.subscribe("recordfeedback" if feedback else "skills")
        else:
            self.subscribe("feedback" if feedback else "defense")


def collect(seconds, directory):
    directory.mkdir(exist_ok=True, parents=True)
    path = directory / (datetime.now().strftime("session-%Y%m%d-%H%M%S") + ".log")
    print(path, flush=True)
    session = Session()
    feed = Feed()
    start = time.monotonic()
    last = -1
    try:
        if not (ROOT / "mods" / READER_ID / "mod.ini").is_file():
            session.connect()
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
        try:
            feed.close()
        finally:
            session.close()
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
