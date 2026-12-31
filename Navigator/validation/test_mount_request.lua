-- Exercise the reader's actual validator without a game session.
local source=dofile('kibo.navigator/reader.lua')
local body=assert(source:match('(local function mountPermission.-)\nif mode=='))
local count,file,deny=0,nil,false
local data={CheckMyPlayerIsMountCD=function() return false end,
            GetPlayerIsRidingMount=function() return false end}
local manager={curRideState=0,GetEquipMountId=function() return 123 end,
    CheckCanRideMount=function()
        count=count+1
        return not deny
    end}
local env=setmetatable({
    W={playerMgr={myPlayerId=1,myPlayerData=data},mountMgr=manager},
    CS={Azur={Gameplay={PlayerModule={EMountRideState={Idle=0}}}}},
    S={IO={File={Exists=function() return file~=nil end,ReadAllText=function() return file end}}},
    h={entity={data={entityId=23}}},E={},world=101,readStart=1.2,__PROFILE__='',
    get=function(o,n) return o[n] end,
    C_MountUtil={CheckMountSystemOpen=function() return true end,
        CheckSceneCanMount=function() return true end,CheckMountCanFly=function() return true end,
        CheckSpaceAreaCanMount=function() return true end}
},{__index=_G})
env._G=env
local check=assert(load(body..'\nreturn mountPermission','mount','t',env))()
for i=1,500 do assert(check(false)=='idle') end
local id=('a'):rep(32)
for _,row in ipairs({' 100 23 1000',' 101 22 1000',' 101 23 1300',' 101 23 1000 extra'}) do
    file=id..row
    assert(check(false)=='idle')
end
file=id..' 101 23 1000'
assert(check(true)=='idle' and count==0)
for i=1,50 do
    local state,reply=check(i>1)
    assert(state=='ready' and reply==id)
end
assert(count==1)
manager.curRideState=1
assert(check(false)=='transition')
manager.curRideState=0
deny=true
file=('b'):rep(32)..' 101 23 1000'
for i=1,100 do assert(check(false)=='denied') end
assert(count==2)
env.readStart=4.5
assert(check(false)=='idle')
file=nil
for i=1,500 do assert(check(false)=='idle') end
assert(count==2)
return 'ok: 1000 idle frames, 2 requests, exactly 2 ride checks'
