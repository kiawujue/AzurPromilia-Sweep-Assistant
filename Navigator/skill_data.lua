-- Only query configurations already available to the client.
local flags=S.Enum.Parse(typeof(S.Reflection.BindingFlags),'NonPublic, Public, Instance, Static')
local emptyArgs=S.Array.CreateInstance(typeof(S.Object),0)
local manager=B.SkillConfigManager
local readDamage
local parameters={}
local function damageFlag(eid)
    if parameters[eid] then return parameters[eid] end
    local obj=manager.GetElementExist(eid)
    if not obj or not obj.isValid then return '?' end
    if obj.runtimeType.Name~='ConfigTDamageElementParams' then return '-' end
    if not readDamage then
        readDamage=obj:GetType():GetMethod('TryReadAs'):MakeGenericMethod(obj.runtimeType)
    end
    local data=readDamage:Invoke(obj,flags,nil,emptyArgs,nil)
    if not data.isValidConfig then return '?' end
    local flag=data.useCountermeasures and 'P' or 'D'
    parameters[eid]=flag
    return flag
end
local function classify(list,entries,seen)
    local result=''
    for j=0,list.Count-1 do
        local e=list[j]
        local eid=type(e)=='number' and e or tonumber(e:ToLogString():match('ast_(%d+)'))
        local flag=eid and damageFlag(eid) or '?'
        if flag~='-' then
            if entries and not seen[eid or 0] then
                entries[#entries+1]=tostring(eid or 0)..':'..flag
                seen[eid or 0]=true
            end
            if result=='' then result=flag elseif result~=flag then result='?' end
        end
    end
    return result
end
local function resource(skill,shot)
    local maps=manager.GetSkillResourceMap(skill)
    local entries,seen={},{}
    if maps then
        for i=0,maps.Count-1 do
            if not shot then classify(maps[i].elements,entries,seen) end
            classify(maps[i].bulletElements,entries,seen)
        end
    end
    return table.concat(entries,'+')
end
