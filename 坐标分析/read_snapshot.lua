-- 单次读取游戏 xLua 中的坐标，返回一段 TSV 文本。无定时器、文件写入或游戏状态修改。
-- 接口由本地参考插件推断，实际可见性取决于游戏版本和 xLua 绑定。
local function optional(fn)
    local ok, value = pcall(fn)
    if ok then return value end
    return nil
end

local function worldId()
    return optional(function() return CS.Lens.Gameplay.Modules.Azur.AzurWorld.Instance.CurWorldId end)
end

local function getData(handle)
    if handle == nil or not handle:IsValid() then return nil end
    return handle.entity.data
end

local function finite(n)
    return type(n) == "number" and n == n and math.abs(n) < math.huge
end

local function position(data)
    local p = data:GetPosition()
    local x, y, z = p.x, p.y, p.z
    assert(finite(x) and finite(y) and finite(z), "invalid Vector3")
    return x, y, z
end

local function snapshot()
    local em = CS.Lens.Gameplay.Modules.BigWorld.EntityManager
    local world = worldId()
    local player = optional(function() return getData(em.ControllingHeroEntity) end)
    local source = "ControllingHeroEntity"
    if not player then
        player = optional(function() return getData(em.MainPlayer) end)
        source = "MainPlayer"
    end
    assert(player, "player unavailable: check world loading, handle and xLua bindings")
    local px, py, pz = position(player)
    local lines = {"kind\tworldId\tentityId\tconfigId\tpetId\tx\ty\tz\tdistanceXZ\tlife"}
    local function row(kind, id, configId, petId, x, y, z, life)
        local dx, dz = x - px, z - pz
        lines[#lines + 1] = string.format("%s\t%s\t%s\t%s\t%s\t%.3f\t%.3f\t%.3f\t%.3f\t%s",
            kind, tostring(world or "?"), tostring(id or "?"), tostring(configId or "?"),
            tostring(petId or "?"), x, y, z, math.sqrt(dx * dx + dz * dz), life)
    end
    row("player", player.entityId, player.configId, nil, px, py, pz, "-")
    lines[#lines + 1] = "# playerSource=" .. source
    if not world then lines[#lines + 1] = "# worldId unavailable, do not match catalog" end

    local ok, list, count = pcall(function()
        local monsters = em.GetAllMonsters()
        return monsters, monsters.Count
    end)
    if not ok or not finite(count) or count < 0 or count % 1 ~= 0 then
        lines[#lines + 1] = "# GetAllMonsters/Count unavailable"
    else
        local candidates, dead, unresolved, failed = 0, 0, 0, 0
        local function readMonster(i)
            local handle = optional(function() return list[i] end)
            if handle == nil then handle = list:get_Item(i) end
            local data = assert(getData(handle), "invalid monster handle")
            local id = data.entityId
            local isDead = optional(function() return em.IsEntityDead(id) end)
            if isDead == true then dead = dead + 1 return end
            local petId = optional(function() return data.config.petId end)
            if not finite(petId) or petId <= 0 then
                unresolved = unresolved + 1
                return
            end
            local x, y, z = position(data)
            row("candidate", id, data.configId, petId, x, y, z, isDead == false and "alive" or "unknown")
            candidates = candidates + 1
        end
        for i = 0, count - 1 do
            local success, err = pcall(readMonster, i)
            if not success then
                failed = failed + 1
                if failed == 1 then lines[#lines + 1] = "# first error: " .. tostring(err) end
            end
        end
        lines[#lines + 1] = string.format("# handles=%d candidates=%d dead=%d noPetId=%d failed=%d",
            count, candidates, dead, unresolved, failed)
    end
    if worldId() ~= world then return "# world changed, snapshot discarded" end
    return table.concat(lines, "\n")
end

local ok, result = pcall(snapshot)
if not ok then return "# snapshot unavailable: " .. tostring(result) end
return result
