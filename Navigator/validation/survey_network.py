"""Read-only map survey. No input or route-edit APIs are used here."""
import json
import time
from pathlib import Path

import airpath
import model
import terrain_routes
from dataclasses import replace


def script(world, groups, output):
    # Only the world ID and finite numeric triples are embedded in the request.
    coords = []
    for pairs in groups:
        values = [float(v) for key in pairs for v in key.split(",")]
        assert len(values) == len(pairs)*6 and all(abs(v)<10000 for v in values)
        coords.append("'" + " ".join(str(v) for v in values) + "'")
    planner = Path("airpath.lua").read_text("utf-8-sig")
    source = f"""local output='{output}'
local script=[==[
local function begin(world,tx,ty,tz,lift,radius,...)
{planner}
end
local inputs={{{','.join(coords)}}}
local index,job=1,nil
return function()
    if not job then
        local values,pts={{}},{{}}
        for x in inputs[index]:gmatch('%S+') do values[#values+1]=tonumber(x) end
        for i=1,#values,3 do pts[#pts+1]=CS.UnityEngine.Vector3(values[i],values[i+1],values[i+2]) end
        local p=pts[#pts]
        job=begin({int(world)},p.x,p.y,p.z,0,3.5,{{base=pts[1],drawn=pts,fromGround=false,
            toGround=false,mountedOnly=true,sweep='ROUTES'}})
    end
    local answer=job()
    if answer=='WAIT' then return answer end
    local result=index..' '..answer
    index=index+1
    job=nil
    return result
end
]==]
"""
    bridge = Path("airpath_bridge.lua").read_text("utf8")
    bridge = bridge.replace("    done=true\n    query=nil",
        f"    if not ok or s:match('^{len(groups)} ') then done=true;query=nil end")
    return (source+bridge).encode()


def survey(world, names, file, batch=36):
    file = Path(file)
    data = json.loads(file.read_text("utf8")) if file.exists() else {}
    keys = [k for k in dict.fromkeys(names) if k not in data]
    if not keys:
        return data
    groups = [keys[i:i+batch] for i in range(0,len(keys),batch)]
    f = model.read()
    assert f.world==world and f.mode=='play' and not f.in_battle and f.mount>=0
    endpoint = airpath.Query()
    assert not endpoint.folder.exists() and not airpath.SWEEP.exists()
    begin = last = time.monotonic()
    seen = 0
    try:
        endpoint.publish(script(world,groups,endpoint.output.name))
        while seen < len(groups):
            time.sleep(.08)
            if (file.parent/"stop.flag").exists() or airpath.SWEEP.exists():
                raise InterruptedError("survey interrupted")
            if time.monotonic()-last>13:
                raise TimeoutError("survey timeout")
            try:
                row = endpoint.output.read_text("utf-8-sig").strip()
            except (PermissionError, FileNotFoundError):
                continue
            if not row:
                continue
            seq, _, reply = row.partition(" ")
            if not seq.isdecimal():
                raise ValueError(row[:180])
            if int(seq)<=seen:
                continue
            seen = int(seq)
            last = time.monotonic()
            f = model.read()
            if f.world != world or f.mode != 'play' or f.in_battle:
                raise InterruptedError((f.world,f.mode,f.in_battle))
            pairs = groups[seen-1]
            points = [p for key in pairs for p in terrain_routes.endpoints(key)]
            probe = airpath.Passage(f,points,kind="ROUTES")
            probe.deadline = last+5
            result = probe.check(replace(f,airpath=probe.token+' '+reply))
            assert result is not None
            for name,turns in zip(pairs,result,strict=True):
                if turns is not None:
                    data[name] = [[p.x,p.y,p.z] for p in turns]
            tmp = file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data,separators=(',',':')), "utf8")
            tmp.replace(file)
            print(world,seen,len(groups),len(data),len(pairs)-result.count(None),round(last-begin,2),flush=True)
    finally:
        endpoint.close()
    return data
