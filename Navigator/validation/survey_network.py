"""Read-only map survey. No input or route-edit APIs are used here."""
import json
import time
from pathlib import Path

import airpath
import model
import terrain_routes

def survey(world, names, file, batch=36):
    file = Path(file)
    data = json.loads(file.read_text("utf8")) if file.exists() else {}
    keys = [k for k in dict.fromkeys(names) if k not in data]
    if not keys:
        return data
    groups = [keys[i:i+batch] for i in range(0,len(keys),batch)]
    f = model.read()
    assert f.world==world and f.mode=='play' and not f.in_battle and f.mount>=0
    begin = time.monotonic()
    for seen, pairs in enumerate(groups, 1):
        points = [p for key in pairs for p in terrain_routes.endpoints(key)]
        probe = airpath.Passage(f, points, kind="ROUTES")
        if airpath.SWEEP.exists() or (file.parent/"stop.flag").exists():
            raise InterruptedError("survey interrupted")
        try:
            probe.begin()
            probe.deadline = time.monotonic() + 13
            while True:
                time.sleep(.08)
                if (file.parent/"stop.flag").exists() or not airpath.SWEEP.read_text("utf8").startswith(probe.token + " "):
                    raise InterruptedError("survey interrupted")
                f = model.read()
                if f.world != world or f.mode != 'play' or f.in_battle:
                    raise InterruptedError((f.world, f.mode, f.in_battle))
                result = probe.check(f)
                if result is not None:
                    break
        finally:
            probe.close()
        for name, turns in zip(pairs, result, strict=True):
            if turns is not None:
                data[name] = [[p.x,p.y,p.z] for p in turns]
        tmp = file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data,separators=(',',':')), "utf8")
        tmp.replace(file)
        print(world, seen, len(groups), len(data), len(pairs)-result.count(None),
              round(time.monotonic()-begin,2), flush=True)
    return data
