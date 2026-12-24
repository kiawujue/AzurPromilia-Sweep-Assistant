-- Run the actual optional state reader with ordinary Lua fixtures.
local reader = assert(loadfile('kibo.navigator/reader.lua'))()
local snippet = assert(reader:match('(%-%- Optional API%..-)\n    if scan then'))
local read = assert((loadstring or load)('local h,emit=...\n'..snippet))
local function check(hero, expected)
    local value
    read({entity=hero}, function(tag,v) if tag=='SWIM' then value=v end end)
    assert(value==expected, tostring(value)..' vs '..tostring(expected))
end
check({data={isSwimming=true}},1)
check({data={IsSwimming=function(self) return self.flag end,flag=false}},0)
check({characterMovement={IsSwimming=function() return true end}},1)
check({data={isSwimming=1},characterMovement={isGrounded=false}},nil)
check({data={moveState='Swimming'}},1)
check({characterMovement={movementMode='Falling'}},nil)
check({data=setmetatable({},{__index=function() error('unavailable') end}),isSwim=true},1)
check({},nil)
print('Swim reader fixtures passed')
