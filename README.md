# 蓝色星原·扫荡助手

在《蓝色星原》的新芽山谷和弗利斯城邦，按奇波名称或种族选择目标，预览路线，搭配战斗方案执行扫荡。也可以把多条路线排成定时任务，或单独收集野生宝箱。

**[下载 Windows x64 版](https://github.com/kiawujue/AzurPromilia-Sweep-Assistant/releases/latest) · [详细使用手册](Navigator/README.md) · [奇波进化与捕捉索引](Navigator/奇波进化与捕捉.md)**

**QQ 群 1121961344**　有什么问题，欢迎进群反馈。

> **必需依赖**
>
> 请自行下载带有 **AzurLua** 功能的 **Mod 管理器**，在管理器内启用 AzurLua，再启动游戏。本项目不提供管理器安装包或下载链接。运行助手时，游戏必须已加载 AzurLua，管理器无需常驻。

![蓝色星原·扫荡助手的奇波图鉴、刷新状态与扫荡路线](Navigator/validation/new-sweep.png)

## 第一次扫荡

1. 在 Releases 的 **Assets** 中下载 `蓝色星原·扫荡助手.exe`，放在可写入的文件夹中。EXE 已含 Python 运行环境，无需另装 Python。
2. 启用 AzurLua 后进入游戏大世界，关闭游戏内地图。启动助手并允许管理员权限，点击「连接游戏」。
3. 若未识别到游戏，选择对应窗口。若提示找不到 AzurLua，点击「选择运行目录」，选择 AzurLua、游戏或管理器所在文件夹。
4. 在「战斗方案」中确认编队和动作并保存。返回「奇波扫荡」，选择地图和目标，检查路线后点击「一键扫荡」。执行时保持游戏在前台，按 **Esc** 停止。

个人设置、刷新记录和录制路径保存在 EXE 旁的 `UserData` 文件夹。备份前请先退出助手。

## 功能

| 页面 | 用途 | 快捷键 |
| --- | --- | --- |
| [奇波扫荡](Navigator/validation/new-sweep.png) | 查存活数量、刷新状态与稀有度，规划跨图传送和飞行路线，编辑高度、录制路径、绕开其他首领。 | Ctrl+1 |
| [战斗方案](Navigator/validation/new-editor.png) | 配置编队、切人顺序、技能和循环，测试格挡、闪避与反击。 | Ctrl+2 |
| [定时任务](Navigator/validation/new-tasks.png) | 将多个目标和指定路线按顺序执行一次或循环执行，跳过已确认清空的路段。 | Ctrl+3 |
| [自动捕捉](Navigator/validation/new-capture.png) | 按种族和稀有度筛选目标，设置星结卡优先级，选择是否捕捉途中遇到的特殊奇波。 | Ctrl+4 |
| [野生宝箱](Navigator/validation/new-chests.png) | 查看两张地图的宝箱分布，录制、导入和导出路线，按日期记录已领取的宝箱。 | Ctrl+5 |
| [运行日志](Navigator/validation/new-log.png) | 跟踪本次任务进度，复制日志或停止运行。 | Ctrl+6 |

主窗口以 1420 × 850 为基准。拖动边框或四角时，窗口保持固定宽高比，文字、图标、表格和地图同步缩放。

## 从源码运行

使用 Windows x64 和 64 位 Python 3.11。在仓库根目录打开 PowerShell，保留 `Navigator` 和 `坐标分析` 的相对位置。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r Navigator\requirements.txt
.\.venv\Scripts\python.exe Navigator\app.py
```

Python 依赖为 `PySide6-Essentials`、`pywin32`、`mss`、`numpy`、`opencv-python-headless` 和 `scipy`，版本范围见 [requirements.txt](Navigator/requirements.txt)。首次从源码启动会计算默认路线并缓存到本地。源码版同样需要游戏加载 AzurLua。

本工具会向游戏发送键盘和鼠标输入。使用前请了解游戏规则及账号风险。
