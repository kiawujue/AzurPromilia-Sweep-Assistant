-- Run from Navigator. Exercise the reader, including its lightweight ticks,
-- without invoking Unity, moving a character, or writing any game state.
local compile=loadstring or load
local function source(name)
    local file=assert(io.open(name..'.lua','rb'))
    local body=file:read('*a'):gsub('^\239\187\191','')
    file:close()
    return body
end
local request,running,passage
local S={IO={File={Exists=function(name)
    if name=='bg.active' then return running end
    if name=='airpath.sweep' then return passage~=nil end
    return request~=nil
end,ReadAllText=function(name) return name=='airpath.sweep' and passage or request end}}}
local U={Vector3=function() return setmetatable({},{__sub=function() return {magnitude=0} end}) end}
local token=string.rep('a',32)
local calls,reads,extra=0,0,0
local function slice()
    calls=calls+1
    if calls%3==0 then return 'BOARD' end
    return 'WAIT'
end
local body=source('airpath_session'):gsub('__PROFILE__',"''"):gsub('%-%- AIR_QUERY','return slice')
local poll=assert(compile('return function(S,U,emit,slice)\nlocal world,mode,player=100,"play",U.Vector3()\n'
                         ..body..'\nend'))()
local old=package.loaded.reader
package.loaded.reader='-- fake reader'
local reader=assert(compile(source('kibo.navigator/main')))()
package.loaded.reader=old
local current,published
local ready=true
local g={find=function() return {} end,get=function() return {} end}
function g.invoke(_,method,types,code,tag)
    if method=='get_Current' then return current end
    if method~='DoString' then return true end
    if tag=='@AzurLua/kibo.navigator.path' then
        extra=extra+1
        assert(compile(code))()
    elseif tag=='@AzurLua/kibo.navigator' then
        reads=reads+1
        poll(S,U,function(field,value)
            if field=='FOOT_SWEEP' then assert(value==1);return end
            current='P\t100\tplay\n'..field..'\t'..value..'\nEND\t100\n'
        end,slice)
    else
        assert(tag=='@AzurLua/kibo.navigator.stop')
        assert(compile(code))()
    end
    return true
end
local ctx={game=g,world_ready=function() return ready end,
           write_state=function(_,s) published=s end}
local function tick(dt) reader.on_tick(ctx,dt or 0.025) end
local suffix=' 100 EDIT 0 0 0 10 2 1 3.5'
request=token..suffix
tick()
assert(calls==1 and published:find(token..' WAIT',1,true))
tick();tick();tick()
assert(calls==3 and reads==1 and extra==3,'unexpected extra full reads or missing slices')
tick()
assert(calls==3 and reads==2 and published:find(token..' BOARD',1,true))
tick()
assert(extra==3,'idle reader still doing collision work')
request=string.rep('b',32)..suffix
tick(0.1)
assert(calls==4)
local oldAdvance=KiboAirPath.advance
request=string.rep('c',32)..suffix
tick()
assert(calls==4,'query kept running after being superseded')
tick(0.1)
oldAdvance()
assert(calls==5,'late tick advanced an obsolete query')
ready=false
tick()
assert(calls==5,'tick during loading')
ready=true
request=nil
tick()
tick(0.1)
assert(not KiboAirPath and calls==5 and published:find('READY',1,true))
request=string.rep('d',32)..suffix
tick(0.1)
assert(calls==6)
request=string.rep('e',32)..suffix
tick(0.1)
local interrupted=KiboAirPath.advance
local count=calls
running=true
interrupted()
tick(0.1)
assert(calls==count and not KiboAirPath and published:find('READY',1,true),
       'playback advanced a pending generation request')
passage=token..suffix
tick(0.1)
assert(calls==count and published:find('ERR request',1,true),'editor request in safety mailbox')
passage=token..' 100 SWEEP 1 2 3 4 5 6 3.5 4 1 2 3 4'
tick(0.1)
assert(calls==count+1 and published:find(token..' WAIT',1,true),'missing safety check')
local stopped=KiboAirPath.advance
passage=nil
stopped()
tick(0.1)
assert(calls==count+1 and not KiboAirPath,'stale sweep resumed during playback')
reader.on_stop(ctx)
assert(published=='STOP')
return 'ok: extra slices, no extra reads, completion, cancellation, loading and stop'
