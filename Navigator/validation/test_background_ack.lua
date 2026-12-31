-- No game required. Run from Navigator with Lua 5.1, LuaJIT or Lua 5.3+.
local src=assert(io.open("background.lua","rb"))
local body=src:read("*a"):gsub("^\239\187\191","")
src:close()
do
    -- Exercise the production callbacks without a game, device or key events.
    local get=assert(body:match("(local function getKeyboard%(%)%s+.-)%s+%-%- PageBigMap"))
    local hold=assert(body:match("(local function sustain%(.-)%s+local function apply%("))
    local claim=assert(body:match("(local function claim%(.-)%s+local function syncInput%("))
    local header="local b,input,U,keyboard,submitKeyboard,onMount=...\n"
    local setup=assert((loadstring or load)(header..get.."\n"..hold.."\n"..claim.."\nreturn sustain,claim"))
    local kb={enabled=true,wKey={isPressed=false},aKey={isPressed=true}}
    local input={Keyboard={current=kb},Key={W="W",A="A",S="S",D="D",Space="Space",LeftCtrl="LeftCtrl"},
                 InputSystem={EnableDevice=function(d) d.enabled=true end}}
    local game={Time={frameCount=7,realtimeSinceStartup=5}}
    local bg={isolated=true,keys=kb,virtual=kb,untilTime=5.9,keyList="W"}
    local sent={}
    local function state() return {Press=function(t,k) t[k]=true end} end
    local function send(device,s) assert(device==kb);sent[#sent+1]=s end
    local sustain,claimNow=setup(bg,input,game,state,send,function() return true end)
    sustain(kb,"W",-1,true)
    assert(#sent==2 and sent[1].W and sent[1].A and sent[2].W and not sent[2].A)
    for _,key in ipairs({"Space","LeftCtrl"}) do
        bg.keyList=key
        sent={}
        sustain(kb,key,0,true)
        assert(#sent==0)
        sustain(kb,key,0,false)
        assert(#sent==1 and sent[1][key],"interrupted vertical direction")
    end
    sent={}
    for _,list in ipairs({"T","Space","W,LeftCtrl","W,A"}) do
        bg.keyList=list
        kb.enabled=false
        claimNow()
        claimNow()
        game.Time.frameCount=game.Time.frameCount+1
    end
    assert(#sent==1 and sent[1].W and sent[1].A,"reapplied an unsafe or stale input")
    game.Time.realtimeSinceStartup=8
    kb.enabled=false
    claimNow()
    assert(#sent==1 and not kb.enabled,"expired hold was still active")
end
do
    local pair=assert(body:match("(local function nativePair%(.-)%s+local function restore%("))
    local factory=assert((loadstring or load)("local b,input,typeof=...\n"..pair.."\nreturn nativePair,restorePair"))
    local kb={enabled=true,added=true,native=true}
    local ms={enabled=true,added=true,native=true}
    local p={enabled=true,currentControlScheme="Keyboard&Mouse",devices={Count=2,[0]=kb,[1]=ms}}
    local players={Count=1,[0]=p}
    local input={PlayerInput={all=players},Keyboard=kb,Mouse=ms}
    local paired=0
    function p:SwitchCurrentControlScheme(s,k,m)
        assert(s=="Keyboard&Mouse" and k==kb and m==ms)
        paired=paired+1
    end
    local bg={}
    local save,restore=factory(bg,input,function(t)
        return {IsInstanceOfType=function(_,other) return t==other end}
    end)
    save()
    assert(bg.originalPair and bg.originalPair[1]==p)
    restore(bg.originalPair)
    p.hasMissingRequiredDevices=true
    ms.enabled=false
    restore(bg.originalPair)
    ms.enabled=true
    players[0]={}
    restore(bg.originalPair)
    players[0]=p
    p.currentControlScheme="Gamepad"
    restore(bg.originalPair)
    assert(paired==0)
    p.currentControlScheme="Keyboard&Mouse"
    restore(bg.originalPair)
    assert(paired==1)
    bg.originalPair=nil
    save()
    assert(not bg.originalPair)
    p.hasMissingRequiredDevices=false
    ms.native=false
    save()
    assert(not bg.originalPair)
end
local cmd,reply,locked="aa 5 1200 buttons W",nil,true
local applies,writes=0,0
local removed=false
local marker,blocked
local file={
    Exists=function(name) return name=="bg.cmd" and cmd~=nil or name=="bg.active" and marker~=nil end,
    ReadAllText=function(name)
        if name=="bg.active" then
            if blocked then error("sharing violation") end
            return marker
        end
        if removed then error("command already consumed") end
        return cmd
    end,
    WriteAllText=function(name,value)
        assert(name=="bg.ack")
        writes=writes+1
        if locked then error("sharing violation") end
        reply=value
    end
}
local S={IO={File=file},Diagnostics={Process={GetCurrentProcess=function() return {Id=5} end}},
         DateTimeOffset={UtcNow={ToUnixTimeMilliseconds=function() return 1200 end}}}
local U={Time={realtimeSinceStartup=0,frameCount=0}}
local function apply(op)
    applies=applies+1
    if op=="fail" then error("rejected") end
end
local header='local S,U,apply=...\n'
body=body:gsub("__PROFILE__", "''"):gsub("local function apply%(op,list,.-local function acknowledge%(",
                                         "local function acknowledge(")
body=body:gsub("local function isolate%(%)%s+prepare%(%).-local function claim%(",
               "local function isolate() b.isolated=true end local function claim(")
local poll=assert((loadstring or load)(header..body))
local function tick()
    U.Time.frameCount=U.Time.frameCount+1
    U.Time.realtimeSinceStartup=U.Time.realtimeSinceStartup+0.02
    poll(S,U,apply)
end
tick()
assert(applies==1 and writes==1 and not reply)
locked=false
tick()
tick()
assert(applies==1 and writes==2 and reply=="aa OK")
cmd="bb 5 1200 fail -"
locked=true
tick()
locked=false
tick()
assert(applies==2 and writes==4 and reply:match("^bb ERR .-rejected\n$"))
cmd="cc 5 200 buttons W"
tick()
assert(applies==2 and reply:find("Expired input"))
cmd="dd 5 1200 buttons S"
locked=true
tick()
cmd="ee 5 1200 buttons -"
locked=false
tick()
assert(applies==4 and writes==7 and reply=="ee OK")
-- Python can remove the acknowledged command between Exists and ReadAllText.
-- The next tick must leave the virtual input and the original expiry intact.
KiboBackground.isolated=true
KiboBackground.untilTime=0.82
removed=true
tick()
assert(KiboBackground.isolated and KiboBackground.untilTime==0.82)
assert(applies==4 and writes==7)
local bg=KiboBackground
bg.bound=true
cmd=nil
local function refresh()
    bg.nextCheck=nil
    tick()
end
local function start()
    marker,blocked="5 1200",false
    refresh()
    assert(bg.isolated)
    bg.keys=true
    bg.untilTime=1.1
end
start()
blocked=true
refresh()
assert(bg.isolated and bg.keys and bg.untilTime==1.1)
blocked=false
refresh()
assert(bg.isolated and bg.keys and bg.untilTime==1.1)
blocked=true
refresh()
refresh()
assert(not bg.isolated and not bg.keys)
for _,bad in ipairs({"6 1200","invalid","5 4400"}) do
    start()
    marker=bad
    refresh()
    assert(not bg.isolated and not bg.keys)
end
start()
marker=nil
refresh()
assert(not bg.isolated and not bg.keys)
start()
blocked=true
bg.untilTime=U.Time.realtimeSinceStartup
refresh()
assert(not bg.keys and not bg.untilTime)
KiboBackground.dispose()
assert(not KiboBackground)
return "background acknowledgement checks passed"
