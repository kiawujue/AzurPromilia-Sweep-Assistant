-- Pass bridge.feed_source(root) as the first argument. No game or file access.
local compile=loadstring or load
local feedSource=...
local requests,ready='',true
local writes,queries,samples={},{},{}
local ctx,g={},{}
local function token(c) return string.rep(c,32) end
local function request(kind,c,args) return kind..' '..token(c)..(args or '')..'\n' end
local function output(c) return writes[token(c)..'.txt'] end

CS={System={IO={File={
    Exists=function() return requests~='' end,
    ReadAllText=function() return requests end,
}}}}
function ctx.write_state(name,text) writes[name]=text end
function ctx.world_ready() return ready end
ctx.game=g
function g.find() assert(ready);return true end
function g.get() return true end
function g.invoke(obj,method,types,body,name)
    if method=='get_PlayerManager' then return true end
    if method=='GetEnumerator' or method=='get_Current' then return obj end
    if method=='MoveNext' then return true end
    if method=='Call' then return obj() end
    assert(method=='DoString',method)
    if name=='@AzurLua/kibo.navigator' then return 'P\t100\tplay\nEND\t0\n' end
    local kind=assert(name:match('%.([a-z]+)$'))
    local chunk=assert(compile(body))
    queries[kind]=(queries[kind] or 0)+1
    if kind=='requests' then return chunk() end
    if kind=='flight' then assert(body:find('radius=101,1.250000,2.000000,3.000000,5.500000,3.500000',1,true)) end
    if kind=='workstock' then assert(body:find('local worker=true',1,true)) end
    if kind=='defense' then assert(body:find('local captureTracks=false',1,true)) end
    if kind=='skills' then assert(body:find('local captureTracks=true',1,true)) end
    return function()
        samples[kind]=(samples[kind] or 0)+1
        if kind=='catch' then error('deliberate failure') end
        if kind=='flight' and samples[kind]==1 then return 'WAIT' end
        return kind..samples[kind]
    end
end
azml=ctx
package.preload.feeds=assert(compile(feedSource))
package.preload.reader=function() return '' end
local mod=assert(loadfile('kibo.navigator/main.lua'))()
local function tick(dt) mod.on_tick(ctx,dt or .05) end
tick()
assert(not samples.egg and writes['nav.txt'])
requests=request('egg','a')..request('egg','b')..request('chest','c')..
    request('workstock','d')..request('defense','e')..request('catch','f')..
    request('tricks','1')..request('flight','2',' 101 1.25 2 3 5.5 3.5')
tick()
assert(output('a')=='egg1\n' and output('a')==output('b'))
assert(output('c')=='chest1\n' and output('d')=='workstock1\n')
assert(output('e')=='defense1\n' and writes['tricks.txt']=='tricks1\n')
assert(not output('2'))
tick(.026)
assert(output('e')=='defense1\ndefense2\n')
assert(output('2')=='flight2')
for i=1,10 do tick() end
assert(samples.flight==2 and queries.egg==1 and output('f'):find('ERROR'))
assert(writes['nav.txt']:find('P\t100'))
local old=output('a')
requests=request('egg','b')..request('skills','3')..request('flight','4',' 101 1 2 3 0 3.5;error()')
tick()
assert(output('a')==old and output('b')~=old and queries.egg==1)
assert(not output('3') and not output('4') and queries.flight==1)
tick()
assert(output('3')=='skills1\nskills2\n')
ready=false
tick(.1)
ready=true
tick(.1)
assert(queries.egg==2 and output('3')=='skills3\n')
requests=''
local last=output('b')
tick(.1)
assert(output('b')==last)
print('session feeds OK')
