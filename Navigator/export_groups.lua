-- Read-only xLua query for rebuilding groups.json. One line per object and group.
local S = CS.System
local A = CS.Lens.Gameplay.Modules.Azur
local W = A.AzurWorld
local T = CS.Azur.Gameplay.Table
local flags=S.Enum.Parse(typeof(S.Reflection.BindingFlags),'Public, NonPublic, Instance, Static')
local sf=typeof(W):GetField('<service>k__BackingField',flags)
local scene=sf:GetValue(not sf.IsStatic and W.Instance or nil)
local prop=scene:GetType():GetProperty('map',flags)
local m=prop and prop:GetValue(scene,nil) or scene:GetType():GetField('<map>k__BackingField',flags):GetValue(scene)
local rows={}
local function print(tag,w,id,group,spawner,x,y,z,count,members)
    if tag=='done' then return end
    assert(tag=='G' or tag=='R','Unknown group '..tostring(w))
    local fmt='[%d, %d, %d, %d, %.3f, %.3f, %.3f, %d, [%s]]'
    rows[#rows+1]=string.format(fmt,w,id,group,spawner,x,y,z,count,members)
end
local ct=typeof(T.TDEnemy):GetMethod('CanCatchPet',flags)
local base=typeof(T.TDEnemy):GetMethod('GetBasePetId',flags)
local petcache={}
local function pet(pack)
 if petcache[pack] then return petcache[pack] end
 local pc=T.TDEnemyPackTable.GetData(pack)
 local e=T.TDEnemyTable.GetData(pc.enemyId)
 local id=base:Invoke(e,S.Reflection.BindingFlags.Default,nil,nil,nil)
 if not id or id<=0 or not ct:Invoke(e,S.Reflection.BindingFlags.Default,nil,nil,nil) then id=0 end
 petcache[pack]=id
 return id
end
for _,w in ipairs({100,101}) do
 for _,random in ipairs({false,true}) do
 local ids=m:GetObjectsIdByType(w,random and A.EWorldObjectType.RandomEnemies or A.EWorldObjectType.FixedEnemies)
 for i=0,ids.Count-1 do
  local id=ids[i]
  local c=T.TDWorldmapTable.GetData(id,w)
  local groups={[c.expandId]=true}
  if random then
   groups={}
   local r=T.TDWorldEnemyGroupRandomTable.GetData(c.expandId)
   for _,source in ipairs({r.enemyGroupRandom or '',r.conditionCompleteEnemyGroup or ''}) do
    for seq in source:gmatch('#([^|]+)') do
     for v in seq:gmatch('(%d+),%d+') do groups[tonumber(v)]=true end
    end
   end
  end
  for gid in pairs(groups) do
  local g=T.TDWorldEnemyGroupTable.GetData(gid)
  local lst=g:GetEnemyList()
  local pets={}
  for j=0,lst.Count-1 do pets[#pets+1]=pet(lst[j]) end
  if c.cityId==w and c.id==id and c.isstory==0 and g.id>0 and #pets>0 then
   local p=c.Position
   print(random and 'R' or 'G',w,id,g.id,c.spawnerId,p.x,p.y,p.z,g.displayCount,table.concat(pets,','))
  else print('skip',id,c.expandId,c.isstory,g.id) end
 end
end end end
print('done')
return '[\n'..table.concat(rows,',\n')..'\n]'
