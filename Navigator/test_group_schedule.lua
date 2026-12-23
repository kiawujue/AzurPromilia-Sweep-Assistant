-- Run from Navigator with "lua test_group_schedule.lua". No game or state files.
local compile = loadstring or load
local source = assert(loadfile("kibo.navigator/reader.lua"))()
assert(compile(source))
-- Exercise the real list slicing, group/position loops, mode guard, cache and
-- publishing code. The fixture replaces game services with plain Lua tables.
local functions = assert(source:match("(local function bounds.-)\nlocal h=E%.Controlling"))
local gate = assert(source:match("(if mode=='play' and %(world==100 or world==101%) and %(groupPart.-)\nif mode=='play'"))
package.preload.reader = function()
    return [[
local w,mode,map,W,A,T,get,field,lines,emit,report=...
local world=w
]]..functions.."\n"..[[
sceneMap=function() return map end
]]..gate.."\n"..[[
report(refresh,scan,groupPart,slotPart)
]]
end

-- Four native markers may remain while only two groups still have sync data.
local markerTest=assert(compile([[
local W,field,emit,world,map,T,S=...
]]..functions.."\n"..[[
sceneMap=function() return map end
nativeMarkers(world)
]]))
local markers={Count=4}
function markers:GetEnumerator()
    local i=0
    return {MoveNext=function(self)
        i=i+1
        self.Current={Key=i,Value={WorldMapId=i}}
        return i<=4
    end}
end
local markerRows={}
markerTest({SpecialMonsterHudManager={m_MainScreenTipsTargets=markers}},
    function(o,k) return o[k] end,
    function(...) markerRows[#markerRows+1]=table.concat({...},",") end,
    101,{GetServerData=function(_,id)
        if id<=2 then
            return {mapId=101,objectId=id,_syncData={HaveSpecial=true,SpecialIndex=0,SpecialType=5}}
        end
    end},{TDWorldmapTable={GetData=function(id,w) return {id=id,cityId=w,expandId=42} end}},
    {Convert={ToInt32=tonumber}})
assert(table.concat(markerRows,"|")=="MARKER,101,1,42,0,5|MARKER,101,2,42,0,5|MARKER,101,3|MARKER,101,4")

local mod = assert(loadfile("kibo.navigator/main.lua"))()
local seq, world, mode, ready, result = 0, 100, "play", true, nil
local output, files, warnings = "", {}, {}
local sizes = {[100]=546,[101]=645}
local groups,positions,peakGroups,peakPositions = 0,0,0,0
local function reader(script)
    local rows = {"P\t"..world.."\t0\t0\t0\t1920\t1080\t"..mode}
    local function emit(...) rows[#rows+1]=table.concat({...},"\t") end
    local map,slots,lst = {},{},{}
    local size=sizes[world]
    for typ=1,2 do
        local base = typ==1 and 0 or size-37
        local ids={Count=typ==1 and size-37 or 37}
        for index=0,ids.Count-1 do
            local id=world*10000+base+index
            ids[index]=id
            slots[id]={[0]={pos={x=0,y=0,z=0}}, Count=1}
        end
        lst[typ]=ids
    end
    function slots:ContainsKey(id) positions=positions+1; return slots[id]~=nil end
    function map:GetObjectsIdByType(w,typ)
        if result=="error" then error("simulated list failure") end
        assert(w==world)
        return lst[typ]
    end
    function map:GetServerData(id)
        groups=groups+1
        if result=="empty" then return end
        local sync={HaveSpecial=false,RandomResults={
            Count=1,GetEnumerator=function() return {
                Current={Value=42},MoveNext=function() return true end,
            } end,
        }}
        return {active=true,mapId=world,objectId=id,_syncData=sync}
    end
    function map:IsObjectMemberActive() return true end
    local W={EnemyGroupMgr={m_GroupDataMgr={m_EnemyGroupSlots=slots}}}
    function W.EnemyGroupMgr:GetAllCreateEnemyGroupUnits()
        return {GetEnumerator=function() return {MoveNext=function() return false end} end}
    end
    local A={EWorldObjectType={FixedEnemies=1,RandomEnemies=2}}
    local T={TDWorldmapTable={},TDWorldEnemyGroupTable={}}
    function T.TDWorldmapTable.GetData(id,w)
        return {id=id,cityId=w,expandId=42,Position={x=id,y=1,z=1},Rotation={x=0,y=0,z=0,w=1}}
    end
    function T.TDWorldEnemyGroupTable.GetData()
        return {GetEnemyList=function() return {Count=1,[0]=42} end}
    end
    local function field(obj,name) return obj[name] end
    local function report(refresh,scan,groupPart,slotPart)
        if mode~="play" then assert(positions==0 and groups==0); return end
        assert(not (groupPart>0 and slotPart>0))
        if scan then assert(groupPart==0 and slotPart==0 and not refresh) end
        if refresh then
            assert(slotPart==0 and groupPart==0 and not scan)
            emit("N",world.."0001",1,1,0,0,0,"-","-","node")
        end
        if scan then emit("SCAN",1) end
    end
    if result=="slow" then emit("READMS",54) end
    assert(compile(script))(world,mode,map,W,A,T,field,field,rows,emit,report)
    if result=="wrong" then
        for i,row in ipairs(rows) do
            if row:match("^GROUPS\t") then rows[i]="GROUPS\t0\t1" end
        end
    end
    emit("END",world)
    return table.concat(rows,"\n")
end

local ctx = {
    world_ready = function() return ready end,
    log = function(line) warnings[#warnings+1]=line end,
    write_state = function(path,s)
        if path=="nav.txt" then output=s else files[path]=s end
    end,
    game = {
        find = function() return true end,
        get = function() return true end,
        invoke = function(value,method,types,script)
            if method=="DoString" then return reader(script) end
            if method=="MoveNext" then return true end
            return value
        end,
    },
}
local function tick(n)
    while seq<n do
        seq=seq+1
        positions,groups=0,0
        mod.on_tick(ctx,0.1)
        assert(output=="WAIT" or output:match("^"..seq.."\nP\t"..world.."\t"),seq)
        assert(not output:find("\nPART\t") and not output:find("\nSLOTS\t"))
        local _, count=output:gsub("\nGROUPS\t","")
        assert(count<=1)
        if count==1 then
            local _,members=output:gsub("\nG\t","")
            assert(members==sizes[world] and output:find("\nGROUPS\t"..world.."\t"..members.."\t",1,true))
            assert(not output:find("\nG\t"..(201-world).."0"))
        end
        assert(groups<=math.ceil(sizes[world]/4)+1 and positions<=math.ceil(sizes[world]/8)+1)
        peakGroups,peakPositions=math.max(peakGroups,groups),math.max(peakPositions,positions)
    end
end
local function cached(from)
    assert(output:find("\nGROUPS\t"..world.."\t"..sizes[world].."\t"..from.."\n",1,true),seq)
    assert(output:find("\nRARITY\t"..world.."0000\t42\t0\n",1,true))
end
local function absent()
    assert(not output:find("\nGROUPS\t") and not output:find("\nG\t"),seq)
end
tick(3); absent()
tick(6); cached(1)
tick(12); cached(1)
tick(13); cached(9)
tick(60); cached(45)
tick(87); cached(81)
assert(files["slots100.txt"]:match("^100\t546\n"))
assert(output:find("\nN\t1000001"))
mode="map"; tick(90); absent()
assert(not output:find("\nN\t"))
mode="play"; tick(91); absent()
tick(94); absent()
mode="busy"; tick(95); absent()
mode="play"; tick(98); absent()
world=101; tick(99); absent()
tick(109); cached(105)
tick(188)
assert(files["slots101.txt"]:match("^101\t645\n"))
result="empty"; tick(193); absent()
result="error"; tick(205); absent()
result="wrong"; tick(207); absent()
ready=false; tick(208); assert(output=="WAIT")
ready=true; result="slow"; tick(217); cached(213)
assert(#warnings==1)
result=nil
tick(219)
assert(output:find("\nN\t1010001"))
mod.on_stop(ctx); assert(output=="STOP")
print("Scheduling passed. Peak group lookups: "..peakGroups..", position lookups: "..peakPositions)
