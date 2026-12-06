# 无限暖暖自动化 · Infinity Nikki Automation

基于 [ok-script 3.0.5](https://github.com/ok-oldking/ok-script) 的《无限暖暖》国服自动化：
清日常、星海跑图（星之魄 / 星光结晶 / 星光微尘）、过剧情推进，外加一套独立的
**星海控制台**（监控 + 任务开关）。

> 全部操作只走 ok-script 的截屏与键鼠注入 API，不读写游戏内存、不改游戏文件。

---

## 0. 现在的真实状态（2026-12-04）

| 模块 | 状态 | 说明 |
|---|---|---|
| 离线测试 | ✅ 118 passed | `python -m unittest discover -s tests`（skipped=2） |
| 截屏 | ✅ 实测 | `ForegroundBitBlt`，1920×1080 |
| OCR | ✅ 实测 | onnxocr ppocrv6，HUD 15 段稳定可读 |
| 界面判据 | ✅ 离线 9/9 | `work/diag_classify_fixtures.py`，用包内截图验证 `classify()` |
| 提权链路 | ✅ 实测 | 计划任务 `OkScriptNikkiElevated`，零 UAC |
| 星海地图开关 | ✅ 实测 | `M` 开 / `M` 关，`to_world` / `open_map` / `close_map` 全 PASS |
| 美鸭梨菜单 | 🔧 **已定位根因** | 菜单键是 `Esc` 不是 `CapsLock`，代码已改回；待实机复验 |
| 挖掘界面 | ⏳ 待复验 | 根因修掉后应能进；`dig_button` 坐标已实测修正 |
| 地图三档计数 | ❌ 未读到 | OCR 只出体力 `178/350`，没有 `x/3`、`x/30`、`x/100` |
| 8 条跑图路线 | ⚠️ 仅底图标定 | 48 航点 / 41 地标，**未在实机走过一步** |
| 过剧情状态机 | ⚠️ 未实测 | `tasks/story.py` 五状态机写好了，没跑过真剧情 |
| 清日常端到端 | ⏳ 待跑 | 链路断点已修，`verify_ui` 7/7 之后才能端到端 |

一句话：**框架、监控台、路线坐标、测试全都在位；「美鸭梨打不开」的根因已查明并修复——
`CapsLock` 是折叠顶部图标栏的键，菜单键是 `Esc`——下一步只需实机复验一次。**

---

## 1. 目录结构

```
infinity-nikki/
├── config.py               ok-script 任务注册表（唯一入口）
├── map_frame.py            星海坐标唯一真源（origin / to_frame / A* 掩膜）
├── daily_plan.json         日常执行清单（做什么、消耗什么）
├── launcher.py             ok-script 启动壳
├── start_gui.py            Qt GUI 入口（关 MCP）
├── start_mcp.py            MCP 开发入口（开 MCP）
├── start_console.py        控制台 · 浏览器形态
├── start_console_app.py    控制台 · 桌面软件形态（WebView2）
├── start_desktop.py        桌面外壳实现
├── make_icon.py            生成 assets/star-console.ico
├── make_shortcut.py        生成桌面/开始菜单快捷方式
│
├── tasks/                  全部自动化任务
│   ├── daily.py            清日常全流程（DailyTask / Task）
│   ├── daily_ui.py         ★ 实机校准的界面导航层（按键/坐标/判据）
│   ├── starlight.py        星海拾光：六张任务卡 + 领奖
│   ├── stardust.py         星海采集进度（只读）
│   ├── stardust_route.py   星光微尘采集 + branch_route 按天规划
│   ├── dust_vision.py      地面微尘候选点视觉
│   ├── dust_path.py        微尘路径
│   ├── navigator.py        航点导航
│   ├── route_runner.py     按 routes/*.json 跑图
│   ├── story.py            过剧情五状态机（StoryRun / StoryTrigger）
│   ├── calibrate.py        星海锚点标定
│   ├── planner.py / claim_today.py / inspect_wishes.py
│   ├── exchange_visible.py / bubble_table.py
│
├── routes/                 星海路线（已标定）
│   ├── P1.json … P8.json   8 条路线：waypoints + legs
│   ├── _manifest.json      汇总
│   ├── _stations.json      5 个传送塔偏移
│   ├── _map-frame.png      960×495 底图（坐标参考帧）
│   └── README.md           标定方法与坐标约定
│
├── console/                星海控制台（Starlette + 原生前端）
│   ├── server.py           路由 + 同源校验
│   ├── data.py             只读数据层
│   ├── control.py          任务启停（走计划任务，零 UAC）
│   ├── static/             index.html / app.css / app.js
│   └── README.md           控制台说明
│
├── design-system/
│   └── star-console/MASTER.md   UI 唯一真源（配色 / 字号 / 组件）
│
├── work/                   诊断与提权工具（不是产品代码）
│   ├── setup_task.py       注册计划任务（一次性，会弹最后一次 UAC）
│   ├── run_worker.cmd      ASCII 无 BOM 的 cmd 包装
│   ├── elevated_worker.py  提权 worker（用 sys.executable）
│   ├── run_job.py          ★ 零 UAC 提交器
│   ├── run_ok_task.py      跑 config.py 里注册的任务
│   ├── daily_run.py        一键日常入口
│   ├── verify_ui.py        ★ 当前验证脚本（7 项检查）
│   └── diag_*.py           各种探针（只读，别加 MoveWindow）
│
├── tests/                  107 个离线测试 + 9 张实机截图夹具
├── docs/
│   ├── 环境与运行手册.md     ★ 实测环境事实与踩坑记录
│   ├── 项目上下文交接.md     ★ 需求脉络 / 决策 / 未完成项 / 下一步
│   └── V3运行与风控操作说明.md ★ V3.5 多路线分批验证、低频开图与控制台急停操作手册
├── assets/                 图标
├── logs/                   运行产物（不进包）
└── configs/                ok-script 配置
```

---

## 2. 三分钟跑起来

### 2.1 解释器

**用父目录的 venv**，不是本目录的 `.venv`（后者启动器证书被 Windows 吊销）：

```powershell
$py = "<项目父目录>\.venv-runtime\Scripts\python.exe"
cd <项目父目录>\infinity-nikki
& $py --version          # Python 3.12.16
```

重建环境（`uv` 会自己拉 3.12；本机若只有 3.15，`onnxruntime 1.32.0` 装不上）：

```powershell
& python -m pip install uv
cd <项目父目录>
& python -m uv venv --python 3.12 .venv-runtime
& python -m uv pip install --python .\.venv-runtime\Scripts\python.exe -r .\infinity-nikki\requirements.txt
```

> 别用 `python -m venv` + `pip install`：3.15 上 `ensurepip` 会失败（`No module named pip`）。

### 2.2 注册提权计划任务（只需一次，会弹最后一次 UAC）

```powershell
Start-Process -FilePath $py -ArgumentList "`"$PWD\work\setup_task.py`"" -Verb RunAs -Wait
schtasks /Query /TN OkScriptNikkiElevated /V /FO LIST | Select-String "Last Result"   # 0 = 成功
```

### 2.3 跑任何需要发按键的脚本（零 UAC）

```powershell
& $py work\run_job.py work\verify_ui.py --timeout 300 --tail 80
```

> ⚠️ **绝对不要** `& $py work\verify_ui.py` 直接跑——那样是非提权的，
> `Pynput` 会静默失败，所有按键都不生效，你会以为是游戏不响应。

### 2.4 打开控制台

```powershell
& $py start_console_app.py            # 桌面软件（推荐）
& $py start_console.py                # 浏览器版 → http://127.0.0.1:8770
```

### 2.5 跑测试

```powershell
& $py -m unittest discover -s tests        # 118 passed (skipped=2)
& $py -m unittest tests.test_daily_ui -v   # 11 passed，界面判据/按键映射
& $py work\diag_classify_fixtures.py       # 界面判据 9/9（用包内实机截图）
```

---

## 3. 核心机制（决定一切设计）

1. **必须提权**。游戏由启动器以管理员权限运行（高完整性进程）。
   Windows UIPI 禁止低完整性进程向高完整性进程注入输入：
   - `PostMessage` → `Access is denied (5)`
   - `Pynput` 非管理员 → `You must be an admin to use PynputInteraction`

   所以 `config.py` 里 `interaction` 必须是 `'Pynput'`，且进程必须是管理员。

2. **不能每次弹 UAC**。解决办法是注册 `HighestAvailable` + `InteractiveToken`
   的计划任务，由 Task Scheduler 服务拉起，绕过 UAC 检查。

3. **必须前台**。`ForegroundBitBlt` 在游戏被遮挡时返回 `None`。
   置前只调 `SetForegroundWindow` / `BringWindowToTop`，
   **绝不碰 `MoveWindow`**（上次把窗口推到 -25600,-25600，游戏卡死只能重启）。

4. **按键不可靠**。同一个键可能前 5 次都没反应。
   所有按键都要走 `_press_until()` 式重试，不能单发一次就判断。

5. **OCR 返回嵌套结构**。`[[[box, (text, score)], ...]]`，必须拍平，
   否则 34 段文字全被吞掉、日志显示空。

---

## 4. 已验证的按键映射

| 键 | 作用 | 实测 |
|---|---|---|
| `M` | 星海地图（再按关闭） | ✅ |
| `Tab` | 回大世界 | ✅ |
| `Esc` | **美鸭梨主菜单**；子界面逐层返回 | ✅ 截图键位实证 |
| `CapsLock` | 折叠/展开顶部图标栏（**不是菜单键**） | ✅ 截图键位实证 |
| `F` | 交互 / 确认 | ✅ |
| `X` | 技能 / 召唤 | ✅ |
| `P` | 大喵相机 | 未验证 |
| `Backspace` | 从副本回大世界 | 未验证 |

界面层级：

```
大世界 --Esc--> 美鸭梨菜单 --点「美鸭梨挖掘」--> 挖掘界面
挖掘界面 --Esc--> 美鸭梨菜单 --Esc--> 大世界
```

顶部图标栏键位（`world.png` 实测）：

```
商城 H | 共鸣 O | 奇迹之旅 J | 活动大厅 K | 奇想日历 L
无限之心 I | 任务 U | 设计图 Y | 换装 C
```

底部：`Z` `TAB` `X` `Q` `L.Shift` `Enter`；左上罗盘下沿 `M`。

---

## 5. 「打不开美鸭梨」—— 根因已查明（2026-12-04）

### 结论

**`CapsLock` 不是菜单键，它是折叠顶部图标栏的键。菜单键是 `Esc`。**

`tasks/daily.py` 的 `pearpal()` 原本用 `esc` 是对的。12-03 把它「修正」成
`CapsLock`，于是 `open_pearpal` 连按 8 次都只是折叠图标栏，状态永远停在 `world`。

### 证据：HUD 键位标签本身就写着

`tests/images/world.png` 放大后可直接读：

| 位置 | 图标 | 标签 |
|---|---|---|
| 左上角 | 美鸭梨吉祥物（黄鸟） | **`ESC`** |
| 顶部右端 | `<<` 折叠箭头 | **`CapsLock`** |
| 顶部图标栏 | 商城/共鸣/奇迹之旅/活动大厅/奇想日历/无限之心/任务/设计图/换装 | `H O J K L I U Y C` |

旁证：OCR 读到的 `CapsLock` 坐标是 **(1826, 214)** —— 屏幕右侧中间，
正是那个 `<<` 箭头的位置，根本不在顶部图标栏里。

### 之前的误判怎么来的

| 当时的观察 | 真实解释 |
|---|---|
| `diag_keys.py` 曾用 capslock「成功」开出美鸭梨 | 那次成功前刚按过 `m` 和 `esc`，菜单是被 `esc` 打开的 |
| `diag_probe.py` 按 `m` 画面大改 → 证明「按键能送到」 | 这条是对的；问题不是送不到，是送错了键 |
| 试了 CapsLock 周边 6 个偏移 + `奇迹之旅` + `共鸣` | 那些是图标栏功能入口，开的是各自面板 |
| 怀疑「任务追踪拦截」 | 与现象矛盾：按键被拦的话 `m` 也开不了地图，但 `open_map` 一直 PASS |

### 已修复的代码

| 文件 | 改动 |
|---|---|
| `tasks/daily_ui.py` | `open_pearpal()` 改回 `esc`；模块文档改正按键表 |
| `tasks/daily_ui.py` | `DeviceUI.send_key()` 补传 `down_time`（原来收了没传，实际用 0.01s） |
| `tasks/daily_ui.py` | `click_relative()` / `tap_px()` 补传 `down_time`，默认 0.18s |
| `tasks/daily_ui.py` | `COORDS['dig_button']` 实测修正 `(1160,925)` → `(1210,964)` |
| `tasks/starlight.py` | 「放置摆饰」分支 `capslock` → `esc` |
| `tests/test_daily_ui.py` | 新增 11 条离线回归，锁死「菜单键必须是 esc」 |

> `down_time` 是独立的第二个 bug：`PynputInteraction` 的 `send_key`/`click`
> 默认 `down_time=0.01`，适配器收了 `0.12` 却没往下传，等于所有输入都是 10ms。
> 对游戏 UI 太短，表现为「点了没反应」。

### 下一步：实机复验（唯一剩下的事）

```powershell
$py = "<项目父目录>\.venv-runtime\Scripts\python.exe"
cd <项目父目录>\infinity-nikki

# 1. 先钉死按键映射（只置前，不 MoveWindow）
& $py work\run_job.py work\verify_keys_live.py --timeout 300 --tail 80

# 2. 通过后跑完整 7 项
& $py work\run_job.py work\verify_ui.py --timeout 300 --tail 80
# 预期：4/7 -> 7/7
```

### 若实机仍打不开（备选，按顺序）

1. **合成点击被游戏拒绝** → 跑 `work/diag_sysclick.py`（系统级 `SetCursorPos` + `mouse_event`）。
2. **入口不在 HUD 上** → 从 `奇迹之旅` 二级菜单进；`down_time` 已提到 0.18s，值得重试。
3. **对话/任务状态拦截** → 仅当 esc 按下去 OCR 文字**完全没变**时才考虑，优先级最低。

### 离线验证（不需要游戏）

```powershell
& $py work\diag_classify_fixtures.py      # 界面判据 9/9
& $py -m unittest tests.test_daily_ui -v  # 11 passed
& $py -m unittest discover -s tests       # 118 passed (skipped=2)
```

---

## 6. 已知缺陷（代码层面）

| 文件 | 问题 | 修法 |
|---|---|---|
| `tasks/daily.py` 整体 | 与 `daily_ui.py` 两套坐标/按键，会漂移 | 让 `DailyTask` 复用 `DailyUI`，删掉重复实现 |
| `tasks/route_runner.py` | `IMPLEMENTED_ACTIONS = ('warp','collect')`，`photo`/`place`/`summon`/`claim` 只上报不执行 | 逐个补实现 |
| `routes/P*.json` | 航点是底图 A* 算出来的，**没在游戏里走过** | 实机逐条校正，见 `routes/README.md` |
| `work/diag_sysclick.py` | 写好但从未执行 | 见 §5 |

---

## 7. 绝对不要做的事

| 操作 | 后果 |
|---|---|
| 对游戏窗口 `MoveWindow` 到屏幕外 | 窗口卡在 `-25600,-25600`，`ShowWindow` / `SetWindowPlacement` 全 `Access denied`，游戏只能重启 |
| `ShowWindow(SW_MINIMIZE)` 后不恢复 | `ForegroundBitBlt` 拿不到帧，且难以恢复 |
| 用 `Stop-Process` 杀游戏 | 对受保护进程无效，需 `TerminateProcess` |
| 用 `& $py <脚本>` 直接跑发按键的脚本 | 非提权，`Pynput` 静默失败 |
| 覆盖 `routes/P*.json` 为随手写的坐标 | `tests/test_routes.py` 是权威契约，会全线失败 |

---

## 8. 延伸阅读

- [`docs/环境与运行手册.md`](docs/环境与运行手册.md) — 实测环境事实、提权链 4 个坑、OCR 坑、单实例锁
- [`docs/项目上下文交接.md`](docs/项目上下文交接.md) — 需求脉络、技术决策、未完成项、给下一个人的清单
- [`routes/README.md`](routes/README.md) — 路线标定方法（视频配准 + A*）、坐标约定
- [`console/README.md`](console/README.md) — 控制台架构与打包成 exe
- [`design-system/star-console/MASTER.md`](design-system/star-console/MASTER.md) — UI 唯一真源
- [`AGENTS.md`](AGENTS.md) — 协作约束与用户授权边界

---

## 9. 打包与还原

### 9.1 打包

```powershell
$py = "C:\Users\Axium\Documents\Codex\2026-11-17\new-chat-3\.venv-runtime\Scripts\python.exe"
cd C:\Users\Axium\Documents\Codex\2026-11-17\new-chat-3\infinity-nikki

& $py work\pack.py                 # → ..\infinity-nikki-<日期>.zip
& $py work\pack.py --list          # 只打印清单，不打包
& $py work\pack.py --with-logs     # 附带 logs 里的文本记录（不含 png）
& $py work\pack.py --out D:\x.zip  # 指定输出
```

当前包：**123 个文件，16.35 MB → 15.92 MB**。

包含：全部源码、`tests/`（含 9 张实机截图夹具）、`routes/`（含底图）、
`console/`、`design-system/`、`docs/`、`configs/`、`work/`、`assets/`、
`requirements.txt` / `requirements-lock.txt` / `.python-version`。

排除：`.venv*`（403 MB）、`cache/`（60 MB 的 onnxruntime 优化模型）、
`logs/`（1.1 GB）、`screenshots/`、`__pycache__`、`*.pyc`、`*.log`。

排除规则集中在 `work/pack.py` 顶部的 `EXCLUDE_DIRS` / `EXCLUDE_FILES` /
`EXCLUDE_PATTERNS`，改规则只改那一处。

### 9.2 在另一台机器上还原（2026-12-04 实测走通）

```powershell
# 1. 解压
Expand-Archive infinity-nikki-2026-12-04.zip -DestinationPath C:\work

# 2. 建虚拟环境（在项目的父目录，与原始布局一致）
#    先装 uv：任意现成 python 都行
& python -m pip install uv
cd C:\work
& python -m uv venv --python 3.12 .venv-runtime
& python -m uv pip install --python .\.venv-runtime\Scripts\python.exe -r .\infinity-nikki\requirements.txt

# 3. 跑离线测试（不需要游戏）
cd infinity-nikki
..\.venv-runtime\Scripts\python.exe -m unittest discover -s tests
# 实测：118 tests, OK (skipped=2)
# skipped=2 是因为包里没有 logs/，控制台的数据层测试会跳过——这是预期行为

# 4. 注册提权计划任务（一次性，会弹 UAC）
Start-Process -FilePath ..\.venv-runtime\Scripts\python.exe `
    -ArgumentList "`"$PWD\work\setup_task.py`"" -Verb RunAs -Wait

# 5. 启动控制台
..\.venv-runtime\Scripts\python.exe start_console_app.py
```

> **注意 Python 版本**：必须是 3.12。`onnxruntime==1.32.0` 的 wheel 只到 cp312，
> 用 3.13/3.15 会报 `No matching distribution found`。
> `uv venv --python 3.12` 会自动下载 cpython-3.12.16，不需要自己装。
>
> 也别用 `python -m venv`：3.15 上 `ensurepip` 会失败（`No module named pip`）。

### 9.3 包里没有的东西（需要目标机器自备）

| 缺什么 | 为什么 | 怎么补 |
|---|---|---|
| 游戏本体 | 不可能打包 | 装《无限暖暖》国服；路径不固定，搜 `X6Game-Win64-Shipping.exe` |
| `.venv-runtime`（403 MB） | 体积大且与本机绑定 | 按 9.2 第 2 步重建 |
| `cache/onnxruntime`（60 MB） | OCR 模型的优化缓存，可重建 | 首次跑 OCR 时自动生成（约 1 秒） |
| `logs/`（1.1 GB） | 运行产物，含实机截图 | 跑起来就会重新生成 |
| `screenshots/` | ok-script 运行期截图 | 同上 |
| 计划任务注册 | 与本机用户绑定 | 按 9.2 第 4 步重注册 |

> `tests/images/` 下的 9 张实机截图**在包里**（15 MB），因为 `test_recognition.py`
> 和 `test_stardust_route.py` 需要它们做视觉回归。这也是
> `work/diag_classify_fixtures.py` 能离线验证界面判据的前提。

