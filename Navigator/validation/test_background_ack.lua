-- No game required. Run from Navigator with Lua 5.1, LuaJIT or Lua 5.3+.
local src=assert(io.open("background.lua","rb"))
local body=src:read("*a"):gsub("^\239\187\191","")
src:close()
local cmd,reply,locked="aa 5 1200 buttons W",nil,true
local applies,writes=0,0
local file={
    Exists=function(name) return name=="bg.cmd" and cmd~=nil end,
    ReadAllText=function() return cmd end,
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
KiboBackground.dispose()
assert(not KiboBackground)
return "background acknowledgement checks passed"
