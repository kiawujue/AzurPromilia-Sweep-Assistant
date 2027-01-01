-- From Navigator, run with Lua 5.3+. Exercise the production render callback
-- with a movable map transform and no game process or desktop input.
local source=assert(io.open('waypoint.lua','rb'))
local body=source:read('*a')
source:close()
local callback,content,icon,caption
local function vec(x,y,z) return {x=x,y=y,z=z} end
local function object()
    return {AddComponent=function(_,kind)
        local t={transform={SetParent=function() end},rectTransform={},preferredWidth=140}
        if kind=='text' then
            if not icon then icon=t else caption=t end
        end
        return t
    end,GetComponent=function() return {rect={size=vec(1000,600)}} end}
end
local projected=vec(700,100,3)
local U={
    Time={frameCount=0,realtimeSinceStartup=0},Screen={width=1000,height=600},
    Vector2=vec,Vector3=vec,Color=vec,GameObject=object,
    Object={Destroy=function(t) t.dead=true end},
    Camera={main={WorldToScreenPoint=function(_,p)
        assert(p.x==3 and p.z==4)
        return projected
    end}},
    Canvas={preWillRenderCanvases=function(op,fn)
        if op=='+' then assert(not callback); callback=fn
        else assert(callback==fn); callback,icon,caption=nil,nil,nil end
    end},
    RenderMode={},Font={CreateDynamicFontFromOSFont=object},TextAnchor={},
    UI={Text='text'},RectTransformUtility={WorldToScreenPoint=function(_,p) return p end},
}
local S={IO={File={Exists=function() return content~=nil end,ReadAllText=function() return content end}}}
local v={}
local setup=assert(load('local v,U,S,folder,alive,typeof,field=...\n'..body))
setup(v,U,S,'',function(t) return t and not t.dead end,function(t) return t end,
      function(obj,key) return obj[key] end)
local player=vec(0,0,0)
local shift,zoom=80,2
local page={
    mapData={sceneId=100,WorldToLocal=function(_,p) return vec(p.x,p.z) end},
    m_imgMap={
        GetComponentInParent=function() return {rootCanvas={}} end,
        TransformPoint=function(_,p) return vec(p.x*zoom+shift,p.y*zoom+50) end,
    }
}
local function render()
    U.Time.frameCount=U.Time.frameCount+1
    callback()
end
local function update(mode,world)
    U.Time.realtimeSinceStartup=U.Time.realtimeSinceStartup+.11
    local err=v.updatePin(world or 100,mode,player,page)
    assert(not err,err)
    if callback then render() end
end
content='1 100 3 12 4 宝箱 #2'
update('play')
assert(icon.text=='◆' and caption.text=='宝箱 #2  ·  13.0 m')
assert(icon.raycastTarget==false and caption.raycastTarget==false)
assert(icon.rectTransform.anchoredPosition.x==700)
player.y=12
projected=vec(-250,300,1)
update('play')
assert(icon.text=='←' and caption.text:match('5%.0 m$'))
projected.z=-1
render()
assert(icon.text=='→')
update('map')
assert(icon.text=='◆' and icon.rectTransform.anchoredPosition.x==86)
shift,zoom=95,3
render()
assert(icon.rectTransform.anchoredPosition.x==104 and icon.rectTransform.anchoredPosition.y==62)
page.mapData.sceneId=101
update('map')
assert(not callback)
content='2 101 3 - 4 新目标'
update('map')
assert(caption.text=='新目标  ·  跨地图')
update('play')
assert(not callback)
update('play',101)
assert(caption.text=='新目标  ·  水平 5.0 m')
update('busy')
assert(not callback)
update('play',101)
U.Time.realtimeSinceStartup=U.Time.realtimeSinceStartup+6
render()
assert(not callback)
update('play',101)
assert(not callback)
content='3 101 3 - 4 新目标'
update('play',101)
assert(callback)
content=nil
update('play',101)
assert(not callback)
print('Waypoint render checks passed')
