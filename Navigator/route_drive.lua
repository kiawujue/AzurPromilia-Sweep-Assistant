-- Dedicated to the in-game preview. F/V/Tab are read from the physical
-- keyboard only in the active gameplay HUD. No desktop input is generated.
local function makeDriver()
    local D={version=7,seq=0,armed=false,active=false,notice='',untilTime=0,ready=false}
    local I=U.InputSystem
    local function time() return U.Time.realtimeSinceStartup end
    local function message(s)
        D.notice=s
        D.untilTime=time()+3
    end
    D.message=message
    -- The same Unity keyboard state sender as the existing movement driver.
    -- Pair an extra device only while moving, leaving real devices enabled.
    local function prepare()
        if D.device then return end
        local players=I.PlayerInput.all
        assert(players.Count==1 and players[0].user.valid,'无活动玩家')
        local methods=typeof(I.InputSystem):GetMethods(S.Enum.Parse(typeof(S.Reflection.BindingFlags),'Public, Static'))
        for i=0,methods.Length-1 do
            local m=methods[i]
            if m.Name=='QueueStateEvent' and m.IsGenericMethodDefinition and m:GetParameters().Length==3 then
                D.post=m:MakeGenericMethod(typeof(I.LowLevel.KeyboardState))
                D.panPost=m:MakeGenericMethod(typeof(I.LowLevel.MouseState))
                break
            end
        end
        assert(D.post,'无法提交移动')
        D.args=S.Array.CreateInstance(typeof(S.Object),3)
        D.args[2]=S.Double.Parse('-1')
        D.flags=S.Enum.Parse(typeof(S.Reflection.BindingFlags),'Default')
        D.device=I.InputSystem.AddDevice('Keyboard','RouteGuide',nil)
        assert(D.device and D.device.enabled,'移动设备不可用')
        D.user=I.Users.InputUser.PerformPairingWithDevice(D.device,players[0].user,I.Users.InputUserPairingOptions.None)
    end
    -- Pair a mouse only for ground turns. Never send a desktop mouse event
    -- or switch the player's control scheme.
    local function pan(dx,dy)
        prepare()
        if not D.mouse then
            D.previousMouse=I.Mouse.current
            D.mouse=I.InputSystem.AddDevice('Mouse','RouteView',nil)
            assert(D.mouse and D.mouse.enabled,'视角输入不可用')
            I.Users.InputUser.PerformPairingWithDevice(D.mouse,D.user,I.Users.InputUserPairingOptions.None)
        end
        if I.Mouse.current~=D.mouse then D.mouse:MakeCurrent() end
        local state=I.LowLevel.MouseState()
        state.delta=U.Vector2(dx,dy or 0)
        state.position=U.Vector2(U.Screen.width*.5,U.Screen.height*.5)
        D.args[0],D.args[1]=D.mouse,state
        D.panPost:Invoke(nil,D.flags,nil,D.args,nil)
    end
    local function send(list)
        if list=='' and not D.device then return end
        prepare()
        if D.list==list then return end
        local state=I.LowLevel.KeyboardState()
        for key in list:gmatch('%a+') do state:Press(S.Enum.Parse(typeof(I.Key),key)) end
        D.args[0],D.args[1]=D.device,state
        D.post:Invoke(nil,D.flags,nil,D.args,nil)
        -- Time the actual W state, including W+A, W+D, sprint and brief
        -- altitude corrections. Changing any other key is not a W-up.
        if list:find('W',1,true) then
            D.wDown=D.wDown or time()
            if D.active and D.ride and not D.cruiseTap then D.ranForward=true end
        else D.wDown=nil end
        D.list=list
    end
    -- Deliberate flight stop: release, wait until Unity reports W up,
    -- tap once to cancel cruise, then release again.
    function D.brake()
        if not D.active or not D.ride or not D.ranForward or D.cruiseTap then return end
        send('')
        D.order,D.after=nil,nil
        D.cruiseTap={phase='up',started=time(),device=D.device}
    end
    function D.release()
        D.turn,D.wGap,D.cruiseTap=nil,nil,nil
        if D.mouse then
            pcall(function() if D.user and D.user.valid then D.user:UnpairDevice(D.mouse) end end)
            pcall(function() I.InputSystem.RemoveDevice(D.mouse) end)
            pcall(function()
                if D.previousMouse and D.previousMouse.added and D.previousMouse.enabled then
                    D.previousMouse:MakeCurrent()
                end
            end)
        end
        D.mouse,D.previousMouse,D.panPost=nil,nil,nil
        if D.device then
            pcall(send,'')
            -- A queued neutral state may not run before device removal.
            -- Reset only the temporary keyboard, never the physical one.
            pcall(function() I.InputSystem.ResetDevice(D.device,true) end)
            pcall(function() if D.user and D.user.valid then D.user:UnpairDevice(D.device) end end)
            pcall(function() I.InputSystem.RemoveDevice(D.device) end)
        end
        D.device,D.user,D.list,D.args,D.post=nil,nil,nil,nil,nil
        D.wDown=nil
    end
    function D.stop(reason)
        local finish=D.active and D.ride and D.device and (D.ranForward or D.cruiseTap)
            and D.ready and D.allowed and U.Application.isFocused and reason
            and reason~='手动接管' and reason~='进入战斗 · 已停止'
            and reason~='骑乘状态改变' and reason~='已暂停 · Tab 继续'
        -- Stop route updates immediately. Keep the same paired keyboard
        -- until all three transitions are visible to Unity's input system.
        if finish then
            D.brake()
            D.cruiseTap.finish=reason
            message('正在停止前飞')
        else
            D.release()
            if D.active and reason then message(reason) end
        end
        if D.active then D.resume=nil end
        if D.active and D.fly then
            D.lastFlight={reason=reason,index=D.index,pitch=D.fly.pitch,target=D.fly.wanted,
                grade=D.fly.grade,actual=D.fly.actual,height=D.fly.height,adjust=D.fly.adjust}
        end
        D.active=false
        D.ranForward=nil
        D.walk,D.join,D.sweep=nil,nil,nil
        D.fly,D.link,D.search,D.repairs,D.boostCheck,D.after=nil,nil,nil,nil,nil,nil
        D.path,D.index,D.best,D.improved,D.settle,D.state=nil,nil,nil,nil,nil,nil
        D.order,D.since,D.lastPos,D.landing,D.stalled,D.ride,D.progress,D.waiting=nil,nil,nil,nil,nil,nil,nil,nil
    end
    local function brakeFrame(now)
        local tap=D.cruiseTap
        if not tap then return end
        local device=tap.device
        if not device or device~=D.device or not device.added or not device.enabled
                or now-tap.started>1.2 then
            D.error='未能确认 W 松开和补按，请手动停止前飞'
            D.stop()
            return
        end
        local down=device.wKey.isPressed
        if tap.phase=='up' then
            if down then tap.up=nil;return end
            tap.up=tap.up or now
            if now-tap.up<.09 then return end
            send('W')
            tap.phase='down'
        elseif tap.phase=='down' then
            if not down then return end
            tap.down=tap.down or now
            if now-tap.down<.065 then return end
            send('')
            tap.phase='final'
        else
            if down then return end
            tap.final=tap.final or now
            if now-tap.final<.035 then return end
            D.lastBrake={up=tap.up,down=tap.down,final=tap.final,reason=tap.finish}
            D.cruiseTap,D.ranForward=nil,nil
            if tap.finish then
                D.release()
                message(tap.finish)
            else D.wGap=now+.06 end
        end
    end
    function D.pause()
        local save
        if D.active and D.pin and D.path and D.index and not D.link then
            save={path=D.path,index=D.index,ride=D.ride,pos=D.lastPos}
        end
        D.stop('已暂停 · Tab 继续')
        if save then D.resume=save end
    end
    local function inGame()
        if not D.allowed or not U.Application.isFocused or time()-(D.seen or 0)>.4 then return false end
        local group=S.Enum.GetValues(typeof(CS.Azur.Gameplay.EUIGroup))[0]
        local page=C_UIMgr.GetTopPage(group)
        return page and (page.pageName or page.name)=='pageMainCity'
    end
    function D.pan(dx,dy)
        if not D.active or not D.ready or not inGame() then D.pause();return false end
        local ok,err=pcall(pan,dx,dy)
        if not ok then D.error=tostring(err):sub(1,120);D.stop('视角输入不可用') end
        return ok
    end
    local function keyPoll()
        if not inGame() then
            D.ready=false
            D.armed=false
            D.event=nil
            D.pause()
            return
        end
        local kb=D.physical
        if not kb or not kb.added or not kb.enabled then
            kb=I.Keyboard.current
            if not kb or kb==D.device or not kb.enabled then
                D.ready=false; D.armed=false; D.stop('键盘不可用'); return
            end
            D.physical=kb
        end
        D.ready=true
        local f=kb.fKey.isPressed or kb.fKey.wasPressedThisFrame
        local vkey=kb.vKey.isPressed or kb.vKey.wasPressedThisFrame
        local tab=kb.tabKey.isPressed or kb.tabKey.wasPressedThisFrame
        local manual=kb.wKey.isPressed or kb.aKey.isPressed or kb.sKey.isPressed or kb.dKey.isPressed
        local pending=D.event and D.event.key=='Tab'
        if kb.escapeKey.isPressed or ((D.active or pending or tab or D.cruiseTap) and (manual or kb.spaceKey.isPressed)) then
            D.stop('手动接管');D.event=nil;D.armed=false;return
        end
        if D.active and time()>(D.lease or 0) then D.stop('移动指令已过期') end
        local now=time()
        if D.wGap and now>=D.wGap then D.wGap=nil end
        if D.cruiseTap then
            if kb.altKey.isPressed then D.pause();return end
            local finishing=D.cruiseTap.finish
            brakeFrame(now)
            if finishing then D.armed=not (f or vkey or tab);return end
        end
        if D.order and time()>D.order then
            send(D.after or '')
            D.order,D.after=nil,nil
        end
        if not f and not vkey and not tab then D.armed=true;return end
        if kb.altKey.isPressed then D.armed=false;return end
        if not D.armed then return end
        D.armed=false
        local key=f and 'F' or vkey and 'V' or 'Tab'
        D.seq=D.seq+1
        D.error=nil
        if key=='Tab' and pending then
            D.event=nil
            message('已取消导航')
            return
        end
        if D.active then
            D.stop('已停止导航')
            if key=='Tab' then D.event=nil;return end
        end
        local b=E.ControllingHeroEntity.entity.characterMovement.collider.bounds
        D.event={key=key,pos=V(b.center.x,b.min.y,b.center.z),at=time()}
    end
    function D.frame()
        local ok,err=pcall(keyPoll)
        if not ok then D.stop();D.ready=false;D.error=tostring(err):sub(1,120) end
    end
    function D.start(pos,ride)
        if not D.ready or not inGame() then return end
        D.active=true
        D.lastBrake,D.ranForward=nil,nil
        D.since=time()
        D.lease=time()+.45
        D.lastPos=pos
        D.progress=time()
        D.ride=ride
        if D.resume and D.resume.ride==ride and (pos-D.resume.pos).magnitude<3 then
            D.path,D.index=D.resume.path,D.resume.index
        end
        D.resume=nil
        D.notice=''
        D.untilTime=0
    end
    function D.hold(list,seconds,after)
        if not D.active or not D.ready or not inGame() then D.pause();return end
        D.lease=time()+.4
        if D.wGap or D.cruiseTap then return end
        if D.after and D.order and after then
            -- A delayed render frame must release the preceding pulse
            -- instead of extending it into the next control interval.
            list,seconds,after=D.after,nil,nil
        end
        local ok,err=pcall(send,list)
        if not ok then D.error=tostring(err):sub(1,120);D.stop('移动输入不可用');return end
        D.order=seconds and time()+seconds or nil
        D.after=seconds and after or nil
    end
    function D.banner()
        local text=D.active and ((D.pin and '固定 · ' or '动态 · ')..(D.state or '规划中')) or (D.pin and '路线已固定' or '起点跟随中')
        if time()<D.untilTime then text=D.notice end
        if D.error then text='输入异常 · 查看测试窗口' end
        if not D.ready and not D.error then text='未激活 · 请回到游戏主界面' end
        return string.format('%s  #%d   |   F 起点   V 终点   Tab %s',text,D.seq,D.active and '取消' or D.resume and '继续' or '开始')
    end
    return D
end
if not v.driver or v.driver.version~=7 then
    local previous=v.driver
    if previous then previous.stop() end
    v.driver=makeDriver()
    if previous then
        v.driver.pin,v.driver.target,v.driver.airTarget=previous.pin,previous.target,previous.airTarget
        v.driver.initialised=previous.initialised
    end
    rawset(_G,key,nil)
end
local drive=v.driver
