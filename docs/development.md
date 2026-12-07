# 开发文档

面向想读懂、修改或适配这个项目的人。日常使用看 [README](../README.md) 就够了。

- [架构一览](#架构一览)
- [守护是怎么工作的](#守护是怎么工作的)
- [CDP 客户端](#cdp-客户端)
- [脚本与系统改动](#脚本与系统改动)
- [几个硬约定](#几个硬约定)
- [测试](#测试)
- [Tappo 更新后的适配流程](#tappo-更新后的适配流程)
- [踩过的坑](#踩过的坑)

## 架构一览

```text
  登录 Windows ──▶ 计划任务 WuwaTappoAutoChest ──▶ pythonw tappo_autochest.py（守护）
                                                        │
  tappo.py（CLI，双击的 .bat 也调用它）                  │ Chrome DevTools 协议
    ├─ install / uninstall  ──▶ 注册表值 + 计划任务       │ ws://127.0.0.1:9223
    ├─ start / stop / restart ─▶ scripts\daemon.ps1     ▼
    ├─ status / log / stats / report / config   WuwaTappo（Tauri + WebView2）
    └─ update ──▶ scripts\apply_update*.ps1     宠物页面 http://tauri.localhost/#/
                                                    │
                              每次开箱 ─▶ rewards.py（记下开了什么）─▶ report.py（战报网页）
```

| 文件 | 职责 |
|---|---|
| `tappo_autochest.py` | 守护本体。排程、开箱、攒字元、失败处理、单实例锁、看门狗。**只做和桌宠页面有关的事**，不碰注册表和计划任务 |
| `cdp.py` | DevTools 协议客户端：找一个可用的回环地址、从调试端口上的多个页面里挑出宠物页、收发命令。自带一个标准库 WebSocket 实现 |
| `rewards.py` | 开箱奖励：点击前后收集页面自己发出的那条开箱请求的响应（调试连接的 Network 域只在那一小段里开着）和奖励弹窗，查出物品中文名，把每次开箱追加到 `tappo_history.jsonl`，物品信息记在 `tappo_items.json` |
| `report.py` | 开箱战报：把开箱记录、物品表和日志里的数量汇成一张离线网页 `tappo_report.html`。守护每次开箱后刷新它（文件已存在才刷新） |
| `tappo.py` | 命令行入口。读系统现状（只读）、写/删兼容性标志（它唯一自己写注册表的地方）、调用 `scripts/` |
| `scripts/common.ps1` | 找 `pythonw.exe`、找 `WuwaTappo.exe`、找/停本目录的守护 |
| `scripts/daemon.ps1` | 计划任务的注册/删除、守护的启停。守护能通过任务启动就通过任务（这样任务计划的"失败自动重启"才管得到它） |
| `scripts/start_tappo.ps1` | 带调试端口启动 Tappo。先检查兼容性标志，没有就拒绝（否则会弹 UAC 且带不上端口） |
| `scripts/apply_update*.ps1` | 官方更新卡住时的修复，分非提权和提权两段 |
| `tools/scan_bundle.py` | Tappo 更新后核对前端依赖（只读） |

## 守护是怎么工作的

### 启动

1. 拿单实例锁（命名互斥体 `Local\WuwaTappoAutoChest`）。拿不到就写一行日志退出，退出码 0——
   计划任务不会把它当失败去重启。看门狗拉起的替代进程带 `--takeover`，会多等一会儿接手旧进程放掉的锁。
2. 读 `config.json`。有任何不合法或不认识的项就退出，退出码 2，一项常量都不改。
3. 载入 `tappo_watch_state.json` 里左右两侧上次开箱的时刻，作为排程基线。
4. 起一个看门狗线程，然后进主循环。

### 主循环

```text
连接 (connect_with_retry)
 ├─ 连得上 ──────────────────────────────▶ 内层循环
 ├─ 应用不在 ┬ 更新安装器在跑 ──▶ 让路，30 秒后再试
 │           ├ 用户关掉的 ────▶ 不拉起；连续 3 轮确认后守护退出
 │           └ 其他 ──────────▶ 用 start_tappo.ps1 拉起
 └─ 应用在但端口不通 ─▶ 接管：结束进程 → 重新拉起（10 分钟最多一次）；是管理员权限实例则只提示

内层循环 (cycle)，每一轮：
 读页面状态 ─▶ 掉登录处理 ─▶ 该盯箱了吗？ ─┬─ 是：找按钮 → 开箱 → 核对 → 记录时刻
                                          └─ 否：字元不足就攒一小批
 睡眠：盯箱期固定 15 秒一轮；静默期睡到最近的盯箱起点，但最多 30 秒醒一次做基础巡检
 连接断了 → 回到"连接"
```

### 页面里依赖的东西

守护把 JS 求值发到宠物页面（根路由 `http://tauri.localhost/#/`），依赖前端里的这些名字：

| 用途 | 依赖 |
|---|---|
| 状态 | Vue 应用的 Pinia：`#app.__vue_app__._context.config.globalProperties.$pinia` → store `GlobalState`；字段 `userInfo`、`userInfo.total_click_count`、`userInfo.total_click_consume`、`localClickCount`、`userInfo.left_treasure_chest`、`userInfo.right_treasure_chest` |
| 宝箱按钮 | `.reward-anchor--left button.reward-btn`、`.reward-anchor--right button.reward-btn`（未就绪时渲染的是倒计时圈，没有这个按钮） |
| 攒字元 | store 的方法 `incrementLocalClickCount()` |
| 奖励弹窗（战报用） | `.chest-reward-popup`：class 上的 `chest-reward-popup--<稀有度>` 和 `chest-reward-popup--<类型>`；`img.prize-image` 的 `src`（物品图片）；`.chest-reward-popup__label`（"新角色！/ 新配件！/ 新表情！/ 重复收集物"，带 `--new-type` 修饰符的是新增）。弹窗只停留约 2.5 秒 |
| 开箱接口（战报用） | 页面点击后自己请求 `api/frontend/chests/open`，响应 `data` 里的 `asset_name`（如 `role_1502_1001.png`、`accessory_1000.png`、`emote_1102_angry.png`）、`asset_type`、`asset_id`、`rarity_type` |
| 物品名称词典（战报用） | `localStorage['appearance_dict_assets_host_v1']` 是资源服务器地址；`<地址>/app/json-host/dict_host.json` 里的 `url.zh` 是中文词典（`character` / `series` / `accessory` / `emote` 四个分节） |

- 字元余额 = `total_click_count − total_click_consume`，和界面显示一致；有效余额再叠加尚未入账的 `localClickCount`。
- `left/right_treasure_chest` 只用来判断"刚才是不是开了"（值变了），**不能**当"下次就绪时间"用：实测它不随每次开箱刷新。
  可再开时间一律按"本地上次开箱时刻 + 30 分钟"估算。
- 开箱动作是 `button.click()`，走的是页面自己的处理链（登录校验 → 后端接口 → 扣字元 → 奖励弹窗）。
- 背包列表、图鉴、名称词典都在宠物组件 `<script setup>` 的闭包里：生产构建没有 `setupState`，`app._instance` 也是空的，
  从页面外面**读不到**。所以战报只用两样东西——DOM（弹窗）和网络响应（开箱接口），词典则让页面自己去读。

### 开箱与失败处理

`open_one()` 点击后最多等 12 秒核对（余额减了，或该侧就绪时间戳变了），没记录就再点，最多 3 次。返回四种结果：

| reason | 含义 | 处理 |
|---|---|---|
| `ok` | 开成了 | 记录时刻、存盘、清掉该侧退避 |
| `logout` | 点完登录态没了（令牌过期或页面重载） | 不退避。重新登录后下一轮就恢复，残留退避和入账监督一并清空 |
| `error` | 调试连接本身异常 | 不退避，重连后再试 |
| `noop` | 页面正常、登录正常，点了没开（实际只有网络超时） | 阶梯退避 60 → 180 → 600 秒；该侧 30 分钟没再失败就回到第一级 |

"掉登录"要连续 3 轮（约 45 秒）读不到登录态才判定，避免页面启动初期误报。

### 开箱内容是怎么记下来的

`open_one()` 点击之后的那十几秒，每 0.4 秒读一次页面（核对话记录还是每 2 秒一次）。多出来的这些次读取是为了
"顺手"收集这一箱开了什么，三样东西都是只读的：

1. **开箱接口的响应**（权威来源）。点击之前先 `Network.enable`，页面的 `chests/open` 请求落地后用
   `Network.getResponseBody` 取回正文，只留 `asset_name / asset_type / asset_id / rarity_type / click_consume`
   五个字段，开箱结束立刻 `Network.disable`。宠物页面很忙（Tauri 的 IPC 每秒好几次），Network 域常开着事件太多，
   所以只在开箱的这一小段里开。
2. **奖励弹窗**：物品图片、类型、稀有度、"新增/重复"。
3. **物品名称词典**：物品键（如 `role_1502_1001`）要靠页面资源服务器上的公开词典才能变成中文名。
   让页面自己 `fetch` 一份回来（页面启动时本来就读它），每个守护进程只读一次，失败一小时内不再试。
   名称的拼法照搬页面的 `resolve*DisplayName`：直接命中就用；角色是"角色名・系列名"，配件按编号查，
   表情是"角色名・表情名"。

接口和弹窗各自可能拿不到（网络慢、页面改版），所以物品键以接口为准；只有弹窗时按图片路径记成 `img:…` 的临时条目，
等哪次同时拿到接口字段，再并进正式条目（`tappo_items.json` 里的 `alias` 是图片路径 → 物品键的对照，旧记录靠它归位）。
任何一步出错都只写一行日志：**开箱已经完成，记录只是附带品**。`rewards.py` 是用到时才导入的，它坏了守护照常开箱。

### 攒字元

有效余额低于 `FARM_TOP_UP_TO` 时开始，攒到该值停。节奏是每 0.7~1.4 秒攒 2~6 次（平均约 3.8 次/秒），
模拟手速点击。两层保险：单日上限 `FARM_MAX_PER_DAY`；入账监督——攒了 `FARM_STALL_LIMIT_CLICKS` 次
而服务端总数一直没涨，就判定停滞并停止，总数恢复增长时自动解除。

盯箱期的攒字元时长由 `farm_budget()` 限制，保证"每 15 秒查一次按钮"的节奏不被挤占。

### 其他行为

- **关掉桌宠后跟随退出**（`follow_pet_exit`，默认开）：判断在 `connect_with_retry()` 里，必须排在拉起之前。
- **看门狗**：主循环每轮更新心跳；超过 `MAX_LOOP_SEC`（15 分钟）没更新，看门狗把线程栈写到 `tappo_hang_dump.log`，
  放掉单实例锁，拉起带 `--takeover` 的替代进程，然后以 0 退出（拉起失败才以 3 退出，让计划任务按失败重启）。

## CDP 客户端

`cdp.py` 不依赖任何第三方包，因为守护由计划任务用 `pythonw` 在后台拉起，第三方包装没装、装在哪个 Python 里
都是看不见的失败点。实际用到的协议子集很小，所以自己实现了一个约 150 行的 `_WebSocket`：

- 只有客户端到服务端的文本帧 + 随机掩码；接收方向处理 7/16/64 位长度、分片重组、自动回应 ping、Closing 握手。
- **没有后台线程**：只在 `recv()` 被调用时读 socket、回应 ping。Chromium 的 DevTools 服务端不发 ping，
  守护每 15~30 秒必有一次读取，所以够用（和 websocket-client 的行为一致）。
- 每一步都带超时，不会无限阻塞。超时后连接不作废：已经收到的半帧留在缓冲里，下次继续解析。
- 连接一旦不可用（对端关闭、收到关闭帧、解析不了的帧）就关掉 socket 再抛 `ConnectionClosed`，不留给垃圾回收。
- 握手不带 `Origin` 头：新版 Chromium 的 DevTools 端口拒绝带 Origin 的握手。
- **事件进缓冲**：`call()` 等回应期间收到的事件（没有 `id` 的消息）留在一个有上限的缓冲里，`take_events()` 取走即清空。
  没有后台线程，事件只会在等回应时被读出来，所以调用方要隔一会儿发一条命令才能把事件"带出来"。
  **处理事件的途中绝不能嵌套发命令**：嵌套的那次调用会把外层正在等的回应当成事件吃掉，外层就永远等下去
  （观察脚本踩过，只能强杀）——先 `take_events()`，再逐条处理、逐条发命令。

调试端口上同时挂着多个页面（about / oss-notice / toast / update / login / panel，更新时还有 installer），
`find_pet_ws()` 只认根路由，永远排除安装器页；认不出根路由时退回"最后一个非安装器页"。

## 脚本与系统改动

本工具对系统的改动只有两处，都在 README 的[表格](../README.md#它对系统做了什么)里。按文件划分：

| 文件 | 写操作 |
|---|---|
| `tappo.py` | `install`：写 `HKCU\…\AppCompatFlags\Layers` 下 `WuwaTappo.exe` 的值；`uninstall`：删它。`config set/unset`：写本目录的 `config.json` |
| `scripts/daemon.ps1` | `register`：注册/改写计划任务；`remove`：删除计划任务；各动作都会结束本目录启动的守护进程 |
| `scripts/start_tappo.ps1` | 启动 WuwaTappo 进程（并在自己的进程环境里设一个环境变量） |
| `scripts/apply_update.ps1` 及 `_elevated` | 结束守护、WuwaTappo、更新安装器进程；运行已下载的官方安装包；写本目录的 `tappo_update.log` |
| `tappo_autochest.py` | 只写本目录的日志和状态文件；会启动/结束 WuwaTappo 和卡死的旧安装器。开箱后调用下面两个模块记录奖励、刷新战报 |
| `rewards.py` | 追加本目录的 `tappo_history.jsonl`，改写本目录的 `tappo_items.json`（先写 `.tmp` 再替换）；点击宝箱前打开调试连接的 Network 域、取回页面自己那条开箱请求的响应、开箱结束后关掉；让页面 `fetch` 它自己资源服务器上的公开词典 |
| `report.py` | 只写本目录的 `tappo_report.html`（先写 `.tmp` 再替换） |
| `scripts/common.ps1`、`tools/scan_bundle.py`、`tests/*` | 无（`tests/test_scripts.py` 只写临时任务名、临时注册表键和临时目录，结束时清理） |

想自己核对一遍，在仓库里搜这些词就够了：`winreg`、`SetValueEx`、`DeleteValue`、`Register-ScheduledTask`、
`Unregister-ScheduledTask`、`Start-ScheduledTask`、`Stop-ScheduledTask`、`Stop-Process`、`taskkill`、`Start-Process`、`set_compat_flag`、
`Network.enable`、`getResponseBody`、`fetch(`。

## 几个硬约定

1. **`.bat` / `.ps1` 必须是纯 ASCII**。cmd 和 Windows PowerShell 5.1 都把无 BOM 的脚本按系统 ANSI 代码页
   （中文系统是 GBK）解析，含中文的 UTF-8 脚本会乱码中断或报"缺少右大括号"后静默失败。
   所以脚本里的提示文字一律用英文，中文说明写在 README 里。Python 文件没有这个限制。
2. **零第三方依赖**。不引入需要 `pip install` 的包，守护和测试都只用标准库
   （`tests/test_cdp.py` 的对照测试是例外：机器上有 `websockets` 才跑，没有就跳过）。
3. **不模拟键盘鼠标**。所有操作都通过调试协议在页面内完成，不占前台、不影响用户正在做的事。
4. **守护的子进程一律加 `CREATE_NO_WINDOW`**。守护跑在 `pythonw` 下没有控制台，否则每调一次
   `tasklist` / `powershell` 都会闪一个黑窗。同理，解析 `tasklist` 的输出按字节比较，不依赖编码。
5. **PowerShell 变量名不区分大小写**。脚本的参数名不要和局部变量撞名——`$action` 会覆盖 `-Action` 参数，
   一赋值就触发参数校验失败（这个坑真踩过，`scripts/daemon.ps1` 里因此用的是 `$taskAction`）。
6. **路径一律按脚本自身位置推导**，不写死任何机器相关的路径。
7. **对系统的改动只限上面那两处**。要新增任何系统级改动，先更新 README 的清单，再动代码。
8. **改了守护的失败/退避/排程逻辑，先跑 `python tests/test_failure_policy.py`**；重启守护用
   `python tappo.py restart`，不要直接起 `pythonw`。
9. **开箱记录和战报是"顺手"的功能**。它们出的任何错都只能记一行日志：不能让开箱失败，也不能让开箱变慢
   （读词典失败一小时内不再试，Network 域只在开箱的那几秒开着）。测试里它们只往临时目录写。

## 测试

```text
python tests/run_all.py
```

| 文件 | 测什么 | 怎么做到不碰真实环境 |
|---|---|---|
| `test_cdp.py` | 帧编解码向量、握手请求格式、超时后连接不作废、半帧不错位、分片重组、回应 ping、Closing 握手、事件缓冲、从多个页面里选宠物页 | 用假 socket 按脚本吐字节，不走网络。对照测试在回环地址上临时起一个服务端 |
| `test_report.py` | 奖励字段的整理、物品中文名的拼法、词典读取失败后的重试节流、本地记录文件（坏文件、写不了）、开箱接口响应的收集、战报的汇总/转义/折叠/日志计数 | 假连接按脚本给事件和响应正文；记录、物品表、网页、日志样本全在临时目录，并核对项目目录一个文件都没变 |
| `test_failure_policy.py` | 守护对各类失败的处理、开箱记录（T22~T28：没收集到、只有一边、连接抖动、奖励模块坏了、文件写不了）、配置校验、单实例锁（含跨进程、持锁进程被杀）、拉起失败的日志、跟随退出的判断顺序 | `FakeCDP` 按表达式分派；日志、状态文件、记录文件指向临时目录；锁用测试专用的名字 |
| `test_scripts.py` | 真的走一遍：计划任务注册/启动/停止/重启/删除、兼容性标志写/删、`config` 命令、`report` 命令、`.bat` 分发器 | **临时任务名**、**临时注册表键**、**临时目录**。目录里的"守护"是真实源码，只是入口换成睡眠。结束时清理，并核对真实的任务和标志前后完全一致 |

`test_scripts.py` 需要装了 WuwaTappo 才会跑安装/卸载那几项；没装会跳过它们。它不会在测试里拉起 Tappo。

想手动连一次真实页面看客户端是否正常：`python tests/test_cdp.py --live`（只读探测，会打印延迟）。

## Tappo 更新后的适配流程

1. 等官方更新装完（卡住就用 `python tappo.py update`）。
2. `python tools/scan_bundle.py`：它会拉取新版页面引用的全部 JS，核对上表里守护依赖的 8 个名字、
   以及战报依赖的 10 个名字是否还在，并统计反自动化检测相关的关键字。只读，不改任何东西；给了目录参数会把 JS 存下来（放进 `dev/`，不入库）。
3. `python tappo.py status` 和 `python tappo.py log -n 50`，确认在正常开箱。

两行结论都是"都在"就结束了。缺了依赖的话：

4. 在存下来的 JS 里找新的选择器 / 字段名 / 方法名。
5. 守护部分：改 `tappo_autochest.py` 里的 `STATE_JS`、`BUTTONS_JS`、`INCR_JS_TMPL` 和点击用的选择器。
   战报部分：改 `rewards.py` 里的 `POPUP_JS`、`DICT_JS`，以及 `parse_open_response` / `normalize_api` 认的字段名。
   同步更新 `tools/scan_bundle.py` 里的 `DEPS`、`REPORT_DEPS`。
6. 补一条回归用例到 `tests/test_failure_policy.py` 或 `tests/test_report.py`，跑 `python tests/run_all.py`。
7. 提交并在 CHANGELOG 里记一笔"适配 x.y.z"。

## 踩过的坑

都写在对应代码的注释里，这里列个索引，省得再踩一遍：

- **调试端口可能绑在 IPv6 回环上**：`localhost` 某天解析成 `::1` 之后只监听 `[::1]`。`cdp.py` 两个协议族都探测。
- **新版 Chromium 拒绝带 `Origin` 的 WebSocket 握手**（403）。客户端不发 `Origin`。
- **端口上挂着更新安装器的页面**：Tappo 拉起安装器时把调试端口的环境变量传了下去，应用退出后端口上是安装器页。
  把它当宠物页会误报"掉登录"。`is_installer_page()` 永远排除它。
- **安装器没提权装不上**：Tappo 被我们以普通权限运行，它拉起的安装器也写不了 Program Files
  （`INSTALL_FILE_REPLACE_FAILED`），窗口上却显示成"文件被占用"。提权装又会拉起一个管理员权限的 Tappo。
  `update` 命令一次处理完。
- **提权进程在普通权限的观察者眼里路径和命令行是空的**，只有创建时间读得到。判断"安装器是否在跑"用创建时间。
- **`tasklist` 在中文系统输出 GBK**，进程若带着 `PYTHONUTF8=1`（比如从 Git Bash 链式启动）按文本解码会崩，
  结果是误判"应用未在运行"。所以按字节比较。
- **页面的 `*_treasure_chest` 字段不随开箱刷新**，当"下次就绪时间"用会打印出几个小时前的旧值。
- **Windows 上 `seek(-N, SEEK_END)` 对小于 N 字节的文件直接报错**，读文件尾部要先取大小再定位。
- **`ForEach-Object { }` 里给外层变量赋值只改到局部副本**，要改外层就用 `foreach` 语句。
- **奖励弹窗只停留约 2.5 秒**，开箱记录又每 2 秒才核对一次，所以点击后改成每 0.4 秒读一次页面，不然会错过。
- **页面组件闭包里的状态从外面读不到**（生产构建没有 `setupState`，`app._instance` 是空的）：背包、图鉴、词典都拿不到。
  能用的只有 DOM 和网络响应；公开词典让页面自己 `fetch`。
- **处理调试事件时嵌套发命令会死等**：嵌套的调用把外层在等的回应吃掉了。先把事件取空，再逐条处理。
