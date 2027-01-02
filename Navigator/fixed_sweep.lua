-- One request per station. The reader computes intent only. The foreground
-- or background Python driver remains the sole owner of movement keys.
local function fixedPoll(state,kind,coords)
    local V=U.Vector3
    local hero=h.entity
    local mob=hero.data.mountPetEntity
    local ride=hero.data.OnMount and mob and mob:IsValid() and mob.entity or nil
    local testWalk=kind=='FIXEDT'
    local walking=testWalk or kind=='FIXEDW'
    if (not testWalk and walking==(ride~=nil)) or (hero.data.OnMount and not ride) then return 'WAIT' end
    local c=hero.characterMovement.collider
    if not c or not c.enabled or c.isTrigger or c.bounds.size.y<.1 then return 'WAIT' end
    local b=c.bounds
    local pos=V(b.center.x,b.min.y,b.center.z)
    if ride and heroSole then pos=heroSole(hero,pos) end
    local t=U.Time.realtimeSinceStartup
    local function below(a)
        local hits=U.Physics.RaycastAll(a+V(0,.45,0),V(0,-1,0),360,4097,U.QueryTriggerInteraction.Ignore)
        local first
        for i=0,hits.Length-1 do
            local hit=hits[i]
            if not first or hit.point.y>first.point.y then first=hit end
        end
        if first and first.normal.y>=.60 then return first.point end
    end
    local foot=walking and below(pos) or nil
    local n=state.fixed
    if not n then
        if testWalk and ride then
            if not foot or pos.y-foot.y>6 then return 'NO_WALK' end
        elseif walking and (not foot or not hero.characterMovement.isGrounded) then return 'WAIT' end
        local params,cache=coords:match('^(.-) | (.+)$')
        local a={}
        for num in (params or coords):gmatch('%S+') do
            local value=tonumber(num)
            assert(value and math.abs(value)<=10000)
            a[#a+1]=value
        end
        assert(#a>=5 and a[4]>0 and a[4]<=7 and a[5]%1==0 and a[5]>=0 and a[5]<=64)
        local first=6+a[5]*3
        local height
        if not walking and (#a-first+1)%4==1 then
            height=table.remove(a)
            assert(height>0 and height<=12)
        end
        assert(#a>=first-1 and (#a-first+1)%4==0)
        n={target=V(a[1],a[2],a[3]),radius=a[4],height=height,origin=foot or pos,via={},zones={},
            hero=hero,ride=ride}
        for i=6,first-1,3 do n.via[#n.via+1]=V(a[i],a[i+1],a[i+2]) end
        for i=first,#a,4 do
            n.zones[#n.zones+1]={x=a[i],z=a[i+1],top=a[i+2],r=a[i+3]}
        end
        if cache=='-' then
            n.record=true
        elseif cache then
            n.join=cache:sub(1,2)=='J '
            if n.join then cache=cache:sub(3) end
            local nums={}
            for word in cache:gmatch('%S+') do
                local v=tonumber(word)
                if not v or not (math.abs(v)<=10000) or #nums>=1440 then return 'ERR cache' end
                nums[#nums+1]=v
            end
            if #nums<6 or #nums%3~=0 then return 'ERR cache' end
            n.cached={}
            for i=1,#nums,3 do n.cached[#n.cached+1]=V(nums[i],nums[i+1],nums[i+2]) end
        end
        state.fixed=n
    end
    if testWalk and n.path and n.ride and not ride then
        if not foot or not hero.characterMovement.isGrounded then return 'WAIT' end
        if (foot-n.origin).magnitude>4 then return 'ERR landing' end
        n.ride=nil
    end
    if n.hero~=hero or n.ride~=ride then return 'ERR rig' end
    local target=n.target
    local arrival=target+V(0,math.min(3.2,n.radius*.8),0)
    if FlightLane.arrived(pos-target,n.radius,n.height) and not (testWalk and ride) then return 'DONE' end
    local function query(path,preview,mount)
        local goal=path[#path]
        return begin(world,goal.x,goal.y,goal.z,0,3.5,{fromGround=false,toGround=false,
            preview=preview,mountedOnly=not not mount,base=path[1],drawn=path,sweep="SWEEP",zones=n.zones,
            pickupEnd=not walking and arrival or nil,pickupRadius=n.radius})
    end
    -- Splice only the verified foot connection. Keep the rest of the World
    -- path intact and never authorize T before the support check finishes.
    local function joinWalk(p,walkLine,protected)
        local closest,index,point=math.huge
        for i=2,#p do
            local d=p[i]-p[i-1]
            local u=V.Dot(n.origin-p[i-1],d)/math.max(.0001,d.sqrMagnitude)
            local q=p[i-1]+d*math.max(0,math.min(1,u))
            local dist=(q-n.origin).magnitude
            if dist<closest then closest,index,point=dist,i,q end
        end
        for i=index-1,math.min(#p,index+5) do
            local q=i<index and point or p[i]
            if (q-n.origin).magnitude<=16 and not protected(n.origin,q)
                    and walkLine(n.origin,q,true) then
                local path={n.origin}
                if (q-n.origin).magnitude>.05 then path[#path+1]=q end
                for k=i+1,#p do
                    if (p[k]-path[#path]).magnitude>.05 then path[#path+1]=p[k] end
                end
                return path
            end
        end
    end
    if not n.path then
        if not n.job then
            local dest=walking and target or arrival
            local function plan(_,graph,_,_,walkLine,protected,editAir)
                local p
                if n.cached then
                    -- Keep live collision handling and arena guards. Do not
                    -- submit a World or Air query for an accepted polyline.
                    p=n.cached
                    if n.join and walking then
                        p=joinWalk(p,walkLine,protected)
                        if not p then return 'ERR join' end
                    end
                    if not walking then n.guard=protected end
                elseif walking then p=graph(n.origin,dest,true,true)
                else
                    p,n.edited,n.pending=editAir(n.origin,dest,n.via,nil,n.retry)
                    if p and #p>2 then
                        local cost,detour=FlightLane.cost(p,n.origin,dest)
                        if detour then
                            -- Keep the original graph if either join fails or
                            -- the climb costs more than the avoided backtrack.
                            local alt,edited,pending=editAir(n.origin,dest,n.via,7,true)
                            if alt and #alt>=2 and (alt[1]-n.origin).magnitude<=1.25
                                    and (alt[#alt]-dest).magnitude<=1.25
                                    and FlightLane.cost(alt,n.origin,dest)<cost then
                                p,n.edited,n.pending=alt,edited,pending
                            end
                        end
                    end
                    if not p then
                        -- A collision on the unchanged approach invalidates
                        -- every bypass at that level. Recheck both joins too.
                        for _,height in ipairs({3,7,12,15,18}) do
                            p,n.edited,n.pending=editAir(n.origin,dest,n.via,height,true)
                            if p then break end
                        end
                    end
                    n.guard=protected
                end
                local limit=n.join and not walking and 40 or 1.25
                if not p or #p<2 or (p[1]-n.origin).magnitude>limit
                    or (p[#p]-dest).magnitude>1.25 then return 'ERR incomplete' end
                for i=2,#p do
                    if protected(p[i-1],p[i]) then return 'ERR zone' end
                    if n.cached and walking and not walkLine(p[i-1],p[i],true) then return 'ERR cache' end
                end
                n.path=p
                return 'OK'
            end
            n.job=query({n.origin,dest},plan,ride)
        end
        local status=n.job()
        if status=='WAIT' then return status end
        n.job=nil
        if not n.path then
            if n.join then return 'ERR join' end
            return walking and 'NO_WALK' or 'ERR graph'
        end
    end
    local function refreshLine()
        local rows={'G fixed',walking and 'L 8' or 'L 5'}
        for _,q in ipairs(n.path) do
            rows[#rows+1]=string.format('P %.3f %.3f %.3f',q.x,q.y,q.z)
        end
        if n.record and #n.path<=480 then
            n.sample=table.concat(rows,' ',3):gsub('P ','')
            n.samples=0
        end
        -- The optional caption belongs to the station, never to the steering cursor.
        pcall(function()
            local file=path:gsub('airpath%.request$','navigation.route')
            if not S.IO.File.Exists(file) then return end
            local id,body=S.IO.File.ReadAllText(file):match('^(%d+)\nG fixed\n(.*)$')
            if tonumber(id)~=world then return end
            if body:sub(1,8)=='Q mixed\n' then
                -- Preserve the movement mode for the foot indicator. The
                -- overview and world renderer consume the same repaired points.
                n.mapLine=table.concat(rows,' ',3):gsub('P ','')
                table.insert(rows,2,'Q mixed')
            elseif body:sub(1,9)=='Q normal\n' then
                n.mapLine=(walking and 'walk ' or 'air ')..table.concat(rows,' ',3):gsub('P ','')
            end
            for row in body:gmatch('[^\r\n]+') do
                local x,y,z=row:match('^M fixed:end [KH] (%S+) (%S+) (%S+) .+$')
                if not x and ride then
                    x,y,z=row:match('^Z [CS] (%S+) (%S+) (%S+) %S+ %S+ ?[%d%.]*$')
                end
                if x and (V(tonumber(x),tonumber(y),tonumber(z))-target).magnitude<.01 then
                    rows[#rows+1]=row
                end
            end
        end)
        n.rows=table.concat(rows,'\n')..'\n'
    end
    if not n.rows then refreshLine() end
    if testWalk and ride then return 'DISMOUNT' end
    if not n.drive then
        n.drive={active=true,pin=n.origin,ride=ride,progress=t,since=t,lastPos=pos,
            cachedFlight=n.cached~=nil and not walking,
            initialJoin=n.join and not walking,
            radius=n.radius,landingHeight=n.height,sweep=true,guard=n.guard,pickupEnd=not walking and arrival or nil}
    end
    local drive=n.drive
    -- FOLLOW_MODULE
    local dx,dy,keys,ms,after,brake,result=0,0,'',0,'',0,nil
    drive.pan=function(x,y) dx,dy=x or 0,y or 0;return true end
    drive.release=function() keys,after,ms='','',0 end
    drive.brake=function() if drive.wDown then brake=1 end end
    drive.hold=function(list,seconds,tail)
        keys,ms,after=list or '',math.floor((seconds or 0)*1000+.5),tail or ''
    end
    drive.stop=function(reason) result=reason=='已到达终点' and 'DONE' or 'ERR '..reason end
    guide({air=n,walk=n},hero,ride,pos,foot,n.path,n.path,t)
    if drive.repaired then
        drive.repaired=nil
        refreshLine()
    end
    if result=='ERR collision' and not n.retry then
        if n.cached then return 'ERR cache' end
        n.origin,n.retry=pos,true
        n.sample=nil
        n.drive,n.path,n.rows,n.guard=nil,nil,nil,nil
        return 'MOVE 0 0 - 0 - 1'
    end
    if result then return result end
    drive.wDown=string.find(ms>0 and after or keys,'W',1,true)~=nil
    return string.format('MOVE %.2f %.2f %s %d %s %d%s',dx,dy,keys~='' and keys or '-',
        ms,after~='' and after or '-',brake,drive.pull and ' JOIN' or '')
end
