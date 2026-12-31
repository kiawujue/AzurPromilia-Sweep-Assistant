-- In-game route test. Movement is armed only by Tab on the game HUD.
do
    liveRows=false
    local key='KiboAirPath'
    local V=U.Vector3
    -- The destination is the measured support. Only the mounted segment
    -- stops above it. The last vertical segment belongs to the hero.
    local target=V(-654.202,153.345978,-49.287)
    local arrival=target+V(0,3.2,0)
    local function begin(world,tx,ty,tz,lift,radius,...)
        -- AIR_QUERY
    end
    local function query(path,preview,ride)
        local b=path[#path]
        return begin(world,b.x,b.y,b.z,0,3.5,{fromGround=false,toGround=false,
            preview=preview,mountedOnly=not not ride,base=path[1],drawn=path,sweep="SWEEP"})
    end
    local function length(p)
        local d=0
        for i=2,#p do d=d+(p[i]-p[i-1]).magnitude end
        return d
    end
    local function fmt(p) return string.format('%.3f %.3f %.3f',p.x,p.y,p.z) end
    local function below(a)
        local origin=a+V(0,.45,0)
        local hits=U.Physics.RaycastAll(origin,V(0,-1,0),360,4097,U.QueryTriggerInteraction.Ignore)
        local first
        for i=0,hits.Length-1 do
            local h=hits[i]
            if not first or h.point.y>first.point.y then first=h end
        end
        if first and first.normal.y>=.60 then return first.point end
    end
    -- DRIVE_MODULE
    -- FOLLOW_MODULE
    -- Each native query owns its callback. Preserve World endpoints too:
    -- the API may return only a partial path to the requested point.
    local function network(n,a,t,ride)
        if drive.pin and n.path then return n.path end
        if not a then
            n.path,n.from,n.job=nil,nil,nil
            n.note='地面未确认'
            return
        end
        local dest=n.walk and target or arrival
        local moved=not n.from or (a-n.from).magnitude>=(n.walk and 1.25 or 2.5)
        if n.path and (a-n.origin).magnitude>8 then n.path=nil end
        if not n.job and t>=n.next and (moved or not n.path or t-n.sent>=4) then
            n.from,n.sent,n.pending=a,t,nil
            n.job=query({a,dest},function(_,graph,_,_,_,_,editAir)
                if n.walk then n.pending=graph(a,dest,true,true)
                else n.pending=editAir(a,dest) end
                return 'OK'
            end,ride)
        end
        if n.job and n.job()~='WAIT' then
            n.job=nil
            n.count=n.count+1
            n.path,n.origin=n.pending,n.from
            if (a-n.from).magnitude>8 then n.path=nil end
            n.note=n.path and '' or '系统未返回路线'
            n.next=math.max(n.sent+.3,t+(n.path and 0 or .5))
        end
        if n.path then
            local p={n.walk and n.path[1] or a}
            for i=2,#n.path do p[i]=n.path[i] end
            return p
        end
    end
    local function draw(rows,n,p)
        local name=n.walk and '步行' or '飞行'
        local id=n.walk and 'walk' or 'air'
        local color=n.walk and 'G' or 'B'
        if not p then return name..' · '..(n.note or '查询中') end
        local dist=length(p)
        local total=dist+(n.walk and 0 or (target-arrival).magnitude)
        local text=string.format('%s %.1f m',name,total)
        local gap=(p[#p]-target).magnitude
        local incomplete=n.walk and gap>1.25
        if incomplete then
            text=string.format('步行已返回 %.1f m · 距终点 %.1f m',dist,gap)
        elseif n.walk and flat(p[1],n.origin)>1.25 then
            text=text..' · 起点偏移'
        end
        rows[#rows+1]='G '..id
        rows[#rows+1]=n.walk and 'L 8' or 'L 5'
        local pos=p[1]
        local remain=dist*(n.walk and .40 or .57)
        for i,v in ipairs(p) do
            rows[#rows+1]='P '..fmt(v)
            if i>1 and remain>=0 then
                local edge=v-p[i-1]
                local d=edge.magnitude
                if d>.001 and d>=remain then pos=p[i-1]+edge*(remain/d);remain=-1
                else remain=remain-d end
            end
        end
        if not n.walk and not drive.airTarget then rows[#rows+1]='P '..fmt(target) end
        rows[#rows+1]='M '..id..':m '..color..' '..fmt(pos)..' '..text
        if incomplete then rows[#rows+1]='M walk:stop G '..fmt(p[#p])..' 步行路线中断' end
        return text
    end
    local function update()
        if mode~='play' or world~=100 or not S.IO.File.Exists(folder..'preview.status') then return end
        local hero=h.entity
        local mount=hero.data.mountPetEntity
        local ride=hero.data.OnMount and mount and mount:IsValid() and mount.entity or nil
        local c=hero.characterMovement.collider
        if not c or not c.enabled or c.isTrigger then return end
        local b=c.bounds
        if b.size.y<.1 then return end
        local a=V(b.center.x,b.min.y,b.center.z)
        if ride and heroSole then a=heroSole(hero,a) end
        local t=U.Time.realtimeSinceStartup
        -- The publisher replaces this file atomically. Keep its previous
        -- heartbeat for at most one sample if Windows briefly locks it.
        local ok,status=pcall(function() return S.IO.File.ReadAllText(folder..'preview.status') end)
        if ok then
            drive.header,drive.headerAt=status,t
        elseif drive.header and t-drive.headerAt<=.18 and tostring(status):find('Sharing violation',1,true) then
            status=drive.header
        else
            return
        end
        v.liveHeader=status
        local token=status:match('^%d+ (%S+) ') or '-'
        drive.allowed=token:match('^front')~=nil and v.seen and t-v.seen<2.1
        drive.seen=t
        if not drive.allowed then
            drive.event=nil;drive.armed=false;drive.ready=false;drive.pause()
        end
        if not drive.initialised then
            local x,y,z=token:match('pin,([%d.%-]+),([%d.%-]+),([%d.%-]+)')
            if x then drive.pin=V(tonumber(x),tonumber(y),tonumber(z)) end
            drive.initialised=true
        end
        local evt=drive.event
        drive.event=nil
        if evt and drive.ready and drive.allowed and U.Application.isFocused and t-evt.at<.35 then
            if evt.key=='F' then
                drive.resume=nil
                drive.fixed=nil
                if drive.pin then drive.pin=nil;drive.message('F · 已恢复跟随')
                else drive.pin=evt.pos;drive.message('F · 已固定起点') end
            elseif evt.key=='V' then
                local floor=below(evt.pos)
                if floor then
                    drive.resume=nil
                    drive.fixed=nil
                    drive.target=floor
                    drive.airTarget=ride and evt.pos.y-floor.y>2.0 and evt.pos or nil
                    drive.message(drive.airTarget and 'V · 已设置空中终点及地面投影' or 'V · 已设置地面终点')
                else drive.message('V · 未找到地面，保留旧终点') end
            elseif evt.key=='Tab' then
                drive.start(a,ride)
            end
        end
        target=drive.target or target
        arrival=drive.airTarget or target+V(0,3.2,0)
        local live=a
        local pin=drive.pin
        if pin then a=pin end
        local s=rawget(_G,key)
        if not s or s.pin~=pin or s.hero~=hero or s.ride~=ride or not s.air or t-s.seen>1
                or s.revision~=drive.seq or s.active~=drive.active then
            s={pin=pin,revision=drive.seq,active=drive.active,hero=hero,ride=ride,air={next=0,count=0,walk=false},walk={next=0,count=0,walk=true}}
            if pin and drive.fixed then
                -- The two original polylines are immutable while pinned.
                -- Carry only their geometry across Tab and mount changes.
                for _,name in ipairs({'air','walk'}) do
                    local n,cached=s[name],drive.fixed[name]
                    if cached then n.path,n.origin=cached.path,cached.origin end
                end
            end
            rawset(_G,key,s)
            s.advance=function()
                if U.Time.realtimeSinceStartup-s.seen<.4 and rawget(_G,key)==s then
                    for _,name in ipairs({'search','boostCheck'}) do
                        local job=drive[name]
                        if job and not job.result then stepJob(job);return end
                    end
                end
            end
        end
        s.seen=t
        local air=network(s.air,a,t,ride)
        local foot=pin and s.walk.origin or below(a)
        local walk=network(s.walk,foot,t,ride)
        if pin then
            drive.fixed=drive.fixed or {}
            for _,name in ipairs({'air','walk'}) do
                local n=s[name]
                if n.path and not drive.fixed[name] then
                    drive.fixed[name]={path=n.path,origin=n.origin}
                end
            end
        end
        local liveFoot=foot
        if pin and drive.active then liveFoot=below(live) end
        guide(s,hero,ride,live,liveFoot,air,walk,t)
        local rows={'G endpin','M endpin:end B '..fmt(target)..' 地面终点'}
        if drive.airTarget then rows[#rows+1]='M endpin:air B '..fmt(arrival)..' 空中终点' end
        if pin then rows[#rows+1]='M endpin:start B '..fmt(a)..' 固定起点 · F 恢复跟随' end
        local atext=draw(rows,s.air,air)
        local wtext=draw(rows,s.walk,walk)
        local link=drive.link
        if link then
            rows[#rows+1]='G join'
            rows[#rows+1]='L 3'
            for _,pt in ipairs(link.path) do rows[#rows+1]='P '..fmt(pt) end
            rows[#rows+1]='M join:end B '..fmt(link.path[#link.path])..' 飞行接入点'
        end
        rows[#rows+1]='G drive'
        rows[#rows+1]='M drive:status B 0 0 0 '..drive.banner()
        emit('DRIVE',drive.ready and 1 or 0,drive.active and 1 or 0,pin and 1 or 0,drive.seq,fmt(target),drive.banner(),tostring(drive.error or '-'):gsub('[\t\r\n]',' '):sub(1,120))
        liveRows=table.concat(rows,'\n')..'\n'
        emit('DYNAMIC',fmt(a),atext,wtext,air and #air-2 or -1,walk and #walk-2 or -1)
        emit('AIRPATH',(drive.search
            or drive.boostCheck and not drive.boostCheck.result) and 'abc123 WAIT' or 'READY')
        return true
    end
    local ok,active=pcall(update)
    if not ok or not active then
        if not ok then
            drive.error=tostring(active):sub(1,120)
            drive.stop('导航异常')
        else drive.pause() end
        drive.event=nil;drive.allowed=false;drive.armed=false;drive.ready=false
        rawset(_G,key,nil)
        if not ok then emit('PREVIEWERR',tostring(active):gsub('[\t\r\n]',' '):sub(1,150)) end
    end
end
