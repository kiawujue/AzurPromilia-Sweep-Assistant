# 蓝色星原·扫荡助手

> [!WARNING]
> **账号风险提醒**　使用第三方注入和自动化操作可能导致账号受到限制或封禁。后台模式会增加账号风险。请先了解游戏规则，自行评估风险。
>
> 助手采用 **Python + Lua**，通过 AzurLua 将 Lua 脚本注入游戏，读取角色位置、奇波刷新和战斗状态等数据。**读取模块不直接写入或修改这些游戏数据。** Python 端通过模拟键盘和鼠标执行操作。开启路线预览时会在游戏内绘制临时标记，配置和日志保存在本地。

在《蓝色星原》的新芽山谷和弗利斯城邦，按奇波名称或种族选择目标，预览路线，搭配战斗方案执行扫荡。也可以把多条路线排成定时任务，或单独收集野生宝箱。

**[下载 Windows x64 版](https://github.com/kiawujue/AzurPromilia-Sweep-Assistant/releases/latest) · [详细使用手册](Navigator/README.md) · [奇波进化与捕捉索引](Navigator/奇波进化与捕捉.md)**

**QQ 群 1121961344**　有什么问题，欢迎进群反馈。

> **必需依赖**
>
> 游戏需要已加载 **AzurLua**。可[下载 AzurModToolbox v1.0.7（Windows x64）](https://github.com/kiawujue/AzurModToolbox/releases/download/v1.0.7/AzurModToolbox-v1.0.7-win-x64.zip)，按[管理器说明](https://github.com/kiawujue/AzurModToolbox#首次使用)检查启动入口并启用 AzurLua，再启动游戏。管理器无需常驻。

## 第一次扫荡

1. 在 Releases 的 **Assets** 中下载 `AzurPromilia-Sweep-Assistant-v1.1.4.exe`，将它放在可写入的文件夹中。EXE 已含 Python 运行环境，无需另装 Python。
2. 启用 AzurLua 后进入游戏大世界，关闭游戏内地图。启动助手并允许管理员权限，点击「连接游戏」选择前台或后台模式。点击「已连接」可断开。
3. 若未识别到游戏，选择对应窗口。若提示找不到 AzurLua，点击「选择运行目录」，选择 AzurLua、游戏或管理器所在文件夹。
4. 在「战斗方案」中确认编队和动作并保存。返回「奇波扫荡」，选择地图和目标，检查路线后点击「一键扫荡」。前台模式按 **Esc** 停止。后台模式按 **Ctrl+F5** 停止，请勿最小化游戏。后台任务运行时，助手会隔离游戏内的手动键鼠输入，并尝试关闭游戏窗口的任务栏悬停大图预览。任务栏按钮保留。

个人设置、刷新记录和录制路径保存在 EXE 旁的 `UserData` 文件夹。备份前请先退出助手。

## 六个功能页面

[奇波扫荡](#奇波扫荡) · [战斗方案](#战斗方案) · [定时任务](#定时任务) · [自动捕捉](#自动捕捉) · [野生宝箱](#野生宝箱) · [运行日志](#运行日志)

拖动窗口边框或四角，文字、图标、表格和地图会按固定比例一起缩放。下图的任务、库存、宝箱点位和日志使用模拟数据。

### 奇波扫荡

左侧按名称或种族查找奇波，中间查看各点位的数量、刷新状态和稀有度。点击一行，右侧地图会定位到对应站点。可以勾选「忽略」跳过某个点，或用「录制路径」保存自己走过的路线。

![奇波扫荡页面，左侧选择迅狼，中间显示站点，右侧预览传送和飞行路线](Navigator/validation/new-sweep.png)

### 战斗方案

先套用当前编队，再为每个角色安排技能、重击和等待时间。拖动行首手柄调整顺序，在「末尾循环」里选择重复动作和结束条件。保存前可点击「测试当前方案」。

![战斗方案页面，按角色排列动作序列并设置末尾循环](Navigator/validation/new-editor.png)

### 定时任务

点击「新建」和「添加任务」，可组合一键扫图、奇波扫荡、野生宝箱扫荡与特殊奇波捕捉。建议先扫图刷新图鉴，再执行全图捕捉。每日一次的扫图会跳过当天已扫过的普通传送点和 BOSS 点。

![定时任务页面，六项跨图扫荡按顺序循环执行](Navigator/validation/new-tasks.png)

### 自动捕捉

这里的自动捕捉仅在扫荡中生效。要全图捕捉，请在定时任务中添加「特殊奇波捕捉」。

点击「新建捕捉项」，选择种族、稀有度和要使用的星结卡。右侧显示各类卡片库存。想在赶路时也捕捉其他种族的特殊奇波，可以打开顶部的「抓任意特殊奇波」。

![自动捕捉页面，四条捕捉规则分别设置目标、星结卡优先级与启用状态](Navigator/validation/new-capture.png)

### 野生宝箱

点击左侧宝箱可在地图上定位，点击「完整路线」回到全览。图中 12 个宝箱已有 3 个领取，当天再次扫荡会跳过这 3 个。每张地图可以分别录制、导入或导出路线。

![野生宝箱页面，待领取和已领取的宝箱与地图编号对应](Navigator/validation/new-chests.png)

### 运行日志

按时间查看传送、战斗、跳过站点和停止运行的原因。遇到问题时，在启动下一次任务前点击「复制日志」，保留本次运行记录。

![运行日志页面，示例任务按时间显示传送、跳过空站点、战斗与停止原因](Navigator/validation/new-log.png)

## 从源码运行

使用 Windows x64 和 64 位 Python 3.11。在仓库根目录打开 PowerShell，保留 `Navigator` 和 `坐标分析` 的相对位置。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r Navigator\requirements.txt
.\.venv\Scripts\python.exe Navigator\app.py
```

Python 依赖为 `PySide6-Essentials`、`pywin32`、`mss`、`numpy`、`opencv-python-headless` 和 `scipy`，版本范围见 [requirements.txt](Navigator/requirements.txt)。首次从源码启动会计算默认路线并缓存到本地。源码版同样需要游戏加载 AzurLua。
