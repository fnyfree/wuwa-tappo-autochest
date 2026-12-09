# 开发文档

面向想读懂、修改或适配这个项目的人。日常使用看 [README](../README.md) 就够了。

文档按层分开，各管一层，改了代码记得把对应的那份一起改：

| 文件 | 写什么 |
|---|---|
| [README](../README.md) | 首页：是什么、怎么装、怎么用，每件事只留摘要，细节都链到下面几份 |
| [features.md](features.md) | 功能详解：每个功能怎么算的、哪些数据会离开电脑、命令行怎么用 |
| [system.md](system.md) | 对系统的每一处改动、会连哪些服务器、Tappo 官方更新卡住时怎么办 |
| [troubleshooting.md](troubleshooting.md) | 排障对照表和常见问题 |
| 本页 | 架构、约定、测试、适配流程 |

- [架构一览](#架构一览)
- [守护是怎么工作的](#守护是怎么工作的)
- [爆率统计与去敏导出](#爆率统计与去敏导出)
- [收集与合成：背包快照](#收集与合成背包快照)
- [社区总概率：客户端与服务端](#社区总概率客户端与服务端)
- [CDP 客户端](#cdp-客户端)
- [脚本与系统改动](#脚本与系统改动)
- [几个硬约定](#几个硬约定)
- [测试](#测试)
- [Tappo 更新后的适配流程](#tappo-更新后的适配流程)
- [踩过的坑](#踩过的坑)

## 架构一览

```text
  登录 Windows ──▶ 计划任务 WuwaTappoAutoChest ──▶ pythonw tappo_autochest.py（守护）   ← 守护从不联网
                                                        │
  tappo.py（CLI，双击的 .bat 也调用它）                  │ Chrome DevTools 协议
    ├─ install / uninstall  ──▶ 注册表值 + 计划任务       │ ws://127.0.0.1:9223
    ├─ start / stop / restart ─▶ scripts\daemon.ps1     ▼
    ├─ status / log / stats / export           WuwaTappo（Tauri + WebView2）
    ├─ submit / community ──▶ community.py ── HTTPS ──▶ 宠物页面 http://tauri.localhost/#/
    ├─ report ──▶ report.py（物品图片只读本地缓存 tappo_images/；第一次经 images.py ─ HTTPS ─▶ 官方图片服务器）
    └─ update ──▶ scripts\apply_update*.ps1     │
                                    server/tappo-odds（云函数，只在用户主动运行命令时才被连）
                              每次开箱 ─▶ rewards.py（记下开了什么 + 背包快照）─▶ report.py（战报网页）
                                                                          │
                                    odds.py（纯计算：占比、置信区间、去敏导出、合并时的校验）
```

| 文件 | 职责 |
|---|---|
| `tappo_autochest.py` | 守护本体。排程、开箱、攒字元、失败处理、单实例锁、看门狗。**只做和桌宠页面有关的事**，不碰注册表和计划任务，不联网 |
| `cdp.py` | DevTools 协议客户端：找一个可用的回环地址、从调试端口上的多个页面里挑出宠物页、收发命令。自带一个标准库 WebSocket 实现 |
| `rewards.py` | 开箱奖励：点击前后收集页面自己发出的那条开箱请求的响应（调试连接的 Network 域只在那一小段里开着）和奖励弹窗，查出物品中文名，把每次开箱追加到 `tappo_history.jsonl`，物品信息记在 `tappo_items.json`；开箱后把页面自己刷新背包的那条响应存成 `tappo_bag.json` |
| `report.py` | 开箱战报：把开箱记录、物品表、背包快照和日志里的数量汇成一张离线网页 `tappo_report.html`。守护每次开箱后刷新它（文件已存在才刷新）。物品图片优先用 `images.py` 本地缓存里已有的文件 |
| `odds.py` | 爆率统计：小计、Wilson 置信区间、去敏导出的构造、合并多份导出时的校验与相加、对"合并后的汇总"的校验。**纯计算**：不读文件、不联网、自己不写任何东西（贡献者编号是让 `rewards.save_registry` 写的） |
| `community.py` | 社区总概率的客户端：`submit()` 把去敏导出 POST 到服务器，`fetch_totals()` 取回汇总，`fetch_image()` 取回服务器出的图片（先过 `check_image()`）。**会联网的两个模块之一**（另一个是 `images.py`），而且只有 `tappo.py submit / community` 和快照工具会用到它。只用标准库 |
| `images.py` | 物品图片的本地缓存：把战报用到的图片从官方图片服务器各取一次，存进本目录的 `tappo_images/`。只有 `tappo.py report` 会下载（`sync()`）；`report.py` 只调用不联网的 `sources()` / `cached_path()`。只用标准库 |
| `tappo.py` | 命令行入口。读系统现状（只读）、写/删兼容性标志（它唯一自己写注册表的地方）、调用 `scripts/` |
| `server/tappo-odds/` | 社区总概率的服务端：腾讯云开发 CloudBase 上的一枚 Event 云函数（云函数 V2，Node.js 24），挂在 HTTP 网关上，数据在环境里 PostgreSQL 的一张表（`schema.sql`）。不在本机运行，也不属于"零第三方依赖"的范围（它依赖 `@cloudbase/node-sdk` 4.x，部署时在云端安装）。`rules.js` 是 `odds.py` 校验与合并部分的 JS 版，有对拍测试；`badge.js` 把汇总画成 SVG（纯函数） |
| `scripts/common.ps1` | 找 `pythonw.exe`、找 `WuwaTappo.exe`、找/停本目录的守护 |
| `scripts/daemon.ps1` | 计划任务的注册/删除、守护的启停。守护能通过任务启动就通过任务（这样任务计划的"失败自动重启"才管得到它） |
| `scripts/start_tappo.ps1` | 带调试端口启动 Tappo。先检查兼容性标志，没有就拒绝（否则会弹 UAC 且带不上端口） |
| `scripts/apply_update*.ps1` | 官方更新卡住时的修复，分非提权和提权两段 |
| `tools/scan_bundle.py` | Tappo 更新后核对前端依赖（只读） |
| `tools/merge_stats.py` | 把大家导出的 `tappo_export.json` 合起来算总概率：逐份校验、去重、相加。只读输入文件，只写命令行里指定的 `--out` / `--md` |
| `tools/community_snapshot.py` | 把社区总概率存成快照（图片 + 数字 + 一页说明），放进 Git 仓库给人看。会联网（两个 GET），只写命令行里指定的目录；数字没变就不写 |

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
| 背包列表接口（战报用） | 开箱后页面自己请求 `api/frontend/bags/list`（连着两次，约 160 KB），响应 `data` 是数组，每项的 `asset_name`、`asset_type`、`rarity`（大小写不统一：`common` / `Uncommon` / `Rare`）、`quantity`（持有件数，列表里只有 > 0 的）。只取回正文，不替页面发请求。每项还有 `role_id`（4 位数字、每件各不相同——**不是**游戏 UID，所以 UID 记号没法从页面里自动识别） |
| 物品名称词典（战报用） | `localStorage['appearance_dict_assets_host_v1']` 是资源服务器地址；`<地址>/app/json-host/dict_host.json` 里的 `url.zh` 是中文词典（`character` / `series` / `accessory` / `emote` 四个分节） |

- 字元余额 = `total_click_count − total_click_consume`，和界面显示一致；有效余额再叠加尚未入账的 `localClickCount`。
- `left/right_treasure_chest` 只用来判断"刚才是不是开了"（值变了），**不能**当"下次就绪时间"用：实测它不随每次开箱刷新。
  可再开时间一律按"本地上次开箱时刻 + 30 分钟"估算。
- 开箱动作是 `button.click()`，走的是页面自己的处理链（登录校验 → 后端接口 → 扣字元 → 奖励弹窗）。
- 背包列表、图鉴、名称词典都在宠物组件 `<script setup>` 的闭包里：生产构建没有 `setupState`，`app._instance` 也是空的，
  从页面外面**读不到**。所以战报只用两样东西——DOM（弹窗）和网络响应（开箱接口、背包列表接口），词典则让页面自己去读。
- 合成的规则（每件留 1 件、升阶 10 件、平阶 5 件、材料同类型同稀有度）取自前端 `MainPanelExchangeTab` 那一段
  （`Math.max(0, quantity - 1)`、`Es = 10`、`Pc = 5`）；图鉴里每个类型的最高稀有度也从那里来，但图鉴列表我们拿不到。

### 开箱与失败处理

`open_one()` 点击后最多等 12 秒核对（余额减了，或该侧就绪时间戳变了），没记录就再点，最多 3 次。返回四种结果：

| reason | 含义 | 处理 |
|---|---|---|
| `ok` | 开成了 | 记录时刻、存盘、清掉该侧退避 |
| `logout` | 点完登录态没了（令牌过期或页面重载） | 不退避。重新登录后下一轮就恢复，残留退避和入账监督一并清空 |
| `error` | 调试连接本身异常 | 不退避，重连后再试 |
| `noop` | 页面正常、登录正常，点了没开（实际只有网络超时） | 阶梯退避 60 → 180 → 600 秒；该侧 30 分钟没再失败就回到第一级 |

"掉登录"要连续 3 轮（约 45 秒）读不到登录态才判定，避免页面启动初期误报。

核对确认开箱之后，弹窗和接口响应都到手了就立刻返回；还差一样就再等一小会儿（最多 3 秒，`POPUP_GRACE_SEC`）。
**确认的时刻只记第一次**：每 2 秒一次的核对回回都会看到"余额动了"，要是每次都刷新这个时刻，"最多再等 3 秒"
就永远等不到头，会把 12 秒等满，记下的开箱时刻（下一箱排程的基线）也晚好几秒。

### 开箱内容是怎么记下来的

`open_one()` 点击之后的那十几秒，每 0.4 秒读一次页面（核对开箱记录还是每 2 秒一次）。多出来的这些次读取是为了
"顺手"收集这一箱开了什么，四样东西都是只读的：

1. **开箱接口的响应**（权威来源）。点击之前先 `Network.enable`，页面的 `chests/open` 请求落地后用
   `Network.getResponseBody` 取回正文，只留 `asset_name / asset_type / asset_id / rarity_type / click_consume`
   五个字段，开箱结束立刻 `Network.disable`。宠物页面很忙（Tauri 的 IPC 每秒好几次），Network 域常开着事件太多，
   所以只在开箱的这一小段里开。
2. **奖励弹窗**：物品图片、类型、稀有度、"新增/重复"。
3. **物品名称词典**：物品键（如 `role_1502_1001`）要靠页面资源服务器上的公开词典才能变成中文名。
   让页面自己 `fetch` 一份回来（页面启动时本来就读它），每个守护进程只读一次，失败一小时内不再试。
   名称的拼法照搬页面的 `resolve*DisplayName`：直接命中就用；角色是"角色名・系列名"，配件按编号查，
   表情是"角色名・表情名"。
4. **背包列表的响应**：见下一节。

接口和弹窗各自可能拿不到（网络慢、页面改版），所以物品键以接口为准；只有弹窗时按图片路径记成 `img:…` 的临时条目，
等哪次同时拿到接口字段，再并进正式条目（`tappo_items.json` 里的 `alias` 是图片路径 → 物品键的对照，旧记录靠它归位）。
任何一步出错都只写一行日志：**开箱已经完成，记录只是附带品**。`rewards.py` 是用到时才导入的，它坏了守护照常开箱。

### 收集与合成：背包快照

页面每开完一箱，会自己请求两次 `api/frontend/bags/list` 刷新背包（开箱后 1 秒内）。`OpenCapture` 本来就在这几秒里
开着 Network 域等开箱接口的响应，顺手把这两条也认出来（`requestId` 上带着"开箱 / 背包"的标记），正文落地后取回、
解析，留最后拿到的那个存进 `capture.bag`。没有为它多发任何请求。

- **时序**：确认开箱之后，弹窗和接口响应都到手了本来就该返回；这时如果背包的响应还没到，再多等最多 2 秒
  （`BAG_WAIT_SEC`，每 0.4 秒看一次）。开箱已经完成，等多久都不影响开箱，也不改变下一箱的时间。
- **顺序**：`_record_opening()` 里先 `rewards.save_bag()`，再 `report.refresh_if_exists()`——战报刷新时读到的
  才是这一箱之后的背包。存不上只记一行日志。
- **存什么**：`parse_bag_response()` 只留每件的 `key / type / rarity / quantity`（类型别名归一、稀有度小写），
  件数不大于 0 的、类型不认识的一律丢掉；`save_bag()` 写 `{"v": 1, "ts": …, "items": {物品键: {type, rarity, quantity}}}`，
  先写 `.tmp` 再替换。`load_bag()` 读的时候再规范化一遍，坏文件返回 `None`（战报只是少了这一栏）。
- **快照只在本机**：它是整个背包的清单，所以不进 `export`，`submit` 也不发它，并且和别的运行数据一样不入库。
- **合成规则**（`report.bag_summary()`）：每件收集物留 1 件，多出来的（`quantity − 1`）才能当材料；
  材料必须同类型、同稀有度；升阶每 10 件、平阶每 5 件。所以"可合成次数"按（类型, 稀有度）归堆后做整除。
  图鉴里每个类型的最高稀有度不能升阶，而图鉴列表拿不到，所以每一档都算了，页面上注明了这一点。
- **口径**：快照是"上一次自动开箱那一刻"的背包，不是实时的。

### 爆率统计与去敏导出

`odds.py` 只做纯计算：输入是"一批开箱记录 + 物品表"或者"一份汇总"，输出是数字。它不读文件、不联网。
三处用它：`report.py` 的「爆率统计」一节、`tappo.py export`、`tools/merge_stats.py`。

- **口径**：`tally()` 把记录数成 `{total, unidentified, rarity, type, side, new, duplicate, month}`。
  一条记录算"认出了内容"，条件是物品键（经物品表的 `alias` 归位）能查到已知的类型和稀有度；否则计入
  `unidentified`，不参与任何比例。没有左右侧的记录（坏行）整条不算。时刻缺失或离谱的归到月份 `unknown`。
- **Wilson 95% 区间**：`wilson(k, n)` 是闭式公式，端点夹到 [0, 1]，并保证包住占比本身
  （全中 / 全不中时，浮点误差会让端点比占比差出去一丁点）。测试里用"直接解方程求根"的独立算法逐个端点对照。
- **网页用全部记录**：`report.build()` 在 30 天窗口过滤**之前**先对全部记录 `tally`，所以爆率不受窗口限制。
- `rows()` 把一种小计摊成逐行的 `{rarity, color, n, p, lo, hi, every}`。`every` 是"平均多少箱出一个"的显示文本：
  10 箱以上取整，10 箱以内留一位小数（不然 50% 和 70% 都是"约 1 箱"）。

**去敏导出**（`export_from_tally()`，写出 `tappo_export.json`，schema 1）是按白名单**构造**的：
从一份小计里只挑整数，放进固定的 11 个键。没有"先复制再删敏感字段"这一步，所以不存在漏删。
时间只留导出日期（到天）和月份。唯一的非计数字段是 `contributor`——`ensure_contributor()` 用
`secrets.token_hex(8)` 生成，记在物品表里。它是个假名：不含账号信息，只用来认出"同一个人的再次导出"。
`tests/test_odds.py` 里有一条反向的检查：遍历导出的每一个值，出现约定之外的字符串、小数、列表、空值、
布尔值，或者任何物品的键和名字，测试就失败。

**可选的 `uid_hint`**（1.5.0 起）不在这 11 个键里：`export_from_tally()` 只有在调用方明确传了合格的记号
（恰好 5 个 ASCII 数字）时才多放这一个键，`export` 命令从来不传。记号由 `uid_hint_of()` 从使用者输入的完整 UID
现取——首两位 + 末三位；不足 `UID_MIN_DIGITS`（8）位、不是纯 ASCII 数字的一律返回 `None`（中间至少得藏住 3 位）。
完整的 UID 不落盘、不进日志、不回显（`tappo.py` 用 `getpass` 读）。记号只是给人看的：`members()` 把带记号的贡献者
列成名单（箱数多的在前，最多 `MAX_MEMBERS` 位），**不参与去重**——5 位数字会撞，两个人记号一样各算一位。
`mask_hint()` 是显示用的写法（`12****678`），名单在任何输出里都只出现打星的写法。

**合并**（`tools/merge_stats.py`）把别人交来的文件当**不可信输入**：

1. `check_export()`：顶层键必须包含那 11 个，此外只允许可选的 `uid_hint`（只认 5 个 ASCII 数字，`[0-9]` 而不是 `\d`：
   Python 的 `\d` 认全角数字，JS 的不认，两边要对得上）；各块只认约定的键和非负整数（`type(x) is int`，布尔值不行）；
   每一块的箱数合计必须等于 `recorded`；新增 + 重复不能超过 `recorded`；导出日期不早于功能上线的那天
   （`FIRST_DAY`）、不在未来；箱数不超过 `MAX_COUNT`；**箱数还不能超过物理上限**——每天最多 `MAX_PER_DAY`（96）箱，
   从 `FIRST_DAY` 到导出那天一共几天就乘几（接口是匿名的，这一条挡住"一天开出一万箱"那种编出来的数据）；
   月份不早于 `FIRST_MONTH`、不晚于导出当月（`unknown` 除外）。
   不合格时返回原因，原因里只说哪一块不对，不回显文件里的内容（免得拿终端转义序列捣乱）。
2. `pick_latest()`：同一个 `contributor` 只留 `(generated, recorded)` 最大的那份。
3. `sum_exports()`：逐项相加，结果的结构和 `tally()` 一样，另加 `contributors`。

`check_merged()` 是反方向的同一件事：校验一份**合并后的汇总**（结构同 `sum_exports()` 的结果，外加可选的 `members`：
`[{uid_hint, recorded}]`，人数不能超过贡献者数）。它用在服务器回给客户端的数字上——服务器发来的东西同样不可信，
结构不对就不显示。`members` 会打到终端上，所以记号只认 5 个 ASCII 数字：藏不进控制字符。

工具把每一份文件的处理结果逐行打印出来，是为了让汇总可以被核对：数字本身验证不了真假，谁都能手写一份 JSON。

### 社区总概率：客户端与服务端

`merge_stats.py` 是"大家把文件交到 Issue 里、维护者在本机合并"。社区服务器把它自动化：
`python tappo.py submit` 把导出 POST 到服务器，服务器用同一套规则校验、按贡献者去重、合并，任何人 `python tappo.py community` 都能看到结果。
**会联网的只有这两个命令（还有 `report` 第一次取物品图片），只在它们被运行时发生**；守护从不联网。

| 部分 | 文件 | 说明 |
|---|---|---|
| 客户端 | `community.py` | `check_url()`：地址必须是 `https`（只有回环地址可以是 `http`，给本地试运行和测试用），不能带用户名密码、查询串、`#`。`submit()`：先在本地过一遍 `odds.check_export()`，发出去的是校验后的那份；`fetch_totals()`：GET。回复一律先过 `check_reply()`（只认 `ok` 和 `merged`，`merged` 交给 `odds.check_merged`）。每个请求都带请求头 `x-tappo-members: 1`（新版服务器才随汇总附上名单）。`fetch_image()`：GET `<地址>/badge.svg`，取回的 SVG 先过 `check_image()`——它会被存进仓库、被浏览器当图片渲染，所以只认一张"素" SVG：必须以 `<svg` 开头，元素只能是 `svg / g / rect / text`，属性只能是一张固定的名单（颜色只认 `#hex` / `none`，数字只认数字），注释、处理指令、DOCTYPE 一律不收。连接器不跟随重定向（数据只发给填写的那个地址），回环地址不走系统代理 |
| 命令 | `tappo.py` 的 `submit` / `community` | 地址来源：`--to` > 本目录 `community.json` 里的 `url` > `community.DEFAULT_URL`。`submit` 先把要发的 JSON 原样打印出来、写明"服务器看得到 IP 和提交时间"，回车确认后才发；`--dry-run` 只显示；`--yes` 不问。UID 记号：`--uid` 给了就用它（不合格直接报错退出）；没给 `--yes`、没给 `--dry-run`、而且 `sys.stdin.isatty()` 时用 `getpass` 问一句（直接回车 = 不带）；其余情况一律不带。`community --save-image 文件` 把服务器出的图片存到本地 |
| 服务端 | `server/tappo-odds/rules.js` | `checkExport / isNewerOrEqual / pickLatest / sumExports`，和 `odds.py` 一一对应（纯函数，不碰 SDK） |
| 服务端 | `server/tappo-odds/index.js` | HTTP 接口和数据库存取。`requestOf()` 把两代网关交给函数的格式统一成一个请求对象；`pgStore()` 把四个读写方法映射到 PostgreSQL（`app.rdb()`，用法同 Supabase 的 postgrest-js）；`serve()` 是最外层，失败一律回 500。`openDb()` 才 require `@cloudbase/node-sdk`，所以本地测试不需要它。`totals(store, withMembers)` 汇总，带了请求头才附名单；`badge.svg` 路由交给 `badgeKeeper()`：结果在活着的实例里缓存十分钟（`Cache-Control: public, max-age=600`） |
| 服务端 | `server/tappo-odds/badge.js` | `render(merged, now)`：汇总 → SVG 文本（纯函数，图上只有数字）。`wilson()` 和 `odds.wilson` 同一个公式 |

**协议**（路径 `/tappo-odds`，请求和回复都是 JSON）：

- `GET` → `{"ok": true, "merged": {contributors, total, unidentified, rarity, type, side, new, duplicate, month}}`；
  带请求头 `x-tappo-members: 1` 时 `merged` 里另附 `members: [{uid_hint, recorded}]`
- `GET` `/badge.svg` → 图片（`image/svg+xml`）；别的请求方法 → `405`
- `POST`，正文 = 一份导出 → `{"ok": true, "stored": true|false, "merged": …}`。`stored` 为 `false` 表示服务器上
  已有这个人更新的一份，这一份没覆盖。校验不过 → `400 {"ok": false, "reason": "…"}`；正文超过 64 KB → `413`
- `DELETE ?contributor=<编号>`，请求头 `x-admin-key`：管理用，删掉某一位的数据。没设环境变量 `ADMIN_KEY` 时永远是 403

**部署的实情**（2026-12-07 第一次部署时踩出来的，操作步骤和额度的账都在 `server/tappo-odds/README.md`）：

- 新开通的云开发环境是**云函数 V2**（环境信息里 `Backend` 是 `cbf`）：只有 Node.js 24；没有文档数据库，只有 PostgreSQL；
  函数访问数据库要配一把环境的 API Key（环境变量 `CLOUDBASE_APIKEY`），不像 V1 那样自动下发临时密钥。
- **新版 HTTP 网关交给函数的格式变了**：JSON 正文解析好后直接当 `event`，方法、地址、请求头在第二个参数的
  `context.httpContext` 里，请求头名全是小写，查询参数要从 `url` 里取。不是合法 JSON、或者不是对象 / 数组的正文，
  网关自己就回 400，到不了函数。函数两种格式都认，`requestOf()` 是唯一的分岔点。
- **平台默认让 `anon` 能读 public 里新建的表**。`schema.sql` 里打开行级安全、不设策略，再把 `anon` / `authenticated`
  的权限收掉；少了这两句，拿着环境公开密钥的任何人都能直接读写那张表。
- **按实例运行时长计费**，一次零星调用至少算一分钟（体验版的额度折合每月一千多次）。所以服务端每次请求只做
  "读表、相加"这一件事，客户端也不轮询。

**威胁模型与取舍**（改动这部分之前先读一遍）：

- 交上来的导出、服务器回给客户端的汇总，两头都当**不可信输入**。两边的校验都只认白名单里的键和非负整数，
  多出来的键一律不要——这样夹带的昵称之类的东西不会被存下，也不会在合并后被原样发布出去。
- 客户端不把服务器发来的文字原样打到终端上：出错原因会过一遍 `clean_text()`（去掉控制字符、限长）；
  汇总里的数字是本机按整数重新算的。
- 匿名接口挡不住"认真地编数据"：物理上限只挡得住最离谱的，一个人也可以换着编号提交很多份。
  这里没有做鉴权、限流或验证码——那是另一档复杂度，也和"不收集任何身份信息"冲突。数字的可信度靠样本量稀释，
  所以页面上永远带着置信区间。
- 服务器**不存** IP、请求头、UA。云平台自己的访问日志我们管不了。存的是导出里那 11 个字段（和提交的人自己选择带上的
  `uid_hint`）加收到的那一天（`received`，只为维护时好认）。
- **UID 记号是使用者自己选择公开的**，而且只是 UID 的一角（首两位 + 末三位，中间至少藏 3 位）：单凭它认不出一个人，
  但它会出现在公开的名单里，所以 (a) 可选，直接回车就是不带；(b) 提交之前把"会出现在公开的贡献者名单里"写明白；
  (c) 完整的 UID 在工具里只经过 `uid_hint_of()` 一次，不落盘、不进日志；(d) 不参与任何计算，只进名单。
- **服务器出的图片也是不可信输入**：`check_image()` 按白名单收（见上表），因为那张图会被提交进仓库、被浏览器渲染。
- **取物品图片**（`images.py`）：只认物品表里记下的、官方图片服务器（`kurogames.com` / `kurogames-global.com` 及其子域）上的
  `https` 位图地址；请求只带域名 + 路径（查询串去掉）和 `User-Agent`，不带 cookie、Referer，不跟随重定向；
  只收 PNG / JPEG / GIF / WebP（按文件头认），网页和 SVG 一律不存（缓存里的文件会被浏览器从本地打开，SVG 里可以带脚本）。
  缓存文件名是路径的哈希，不含任何原始地址。默认按系统的代理设置走——不替使用者绕过它自己配的代理；`--direct` 才直连。
- 同一个人的两次提交几乎同时到达时，"读旧的 → 比较 → 整份替换"不是原子的，后写的那份可能是旧的。
  没有用事务：这个窗口只有一次双击那么大，而且这个人下次提交就会纠正。
- 日志里不打印提交内容，只打印错误码和状态。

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

本工具对系统的改动只有两处，明细在[系统改动与官方更新](system.md#它对系统做了什么)（README 上是摘要）。按文件划分：

| 文件 | 写操作 |
|---|---|
| `tappo.py` | `install`：写 `HKCU\…\AppCompatFlags\Layers` 下 `WuwaTappo.exe` 的值；`uninstall`：删它。`config set/unset`：写本目录的 `config.json`。`export`：写本目录的 `tappo_export.json`（先写 `.tmp` 再替换），第一次导出时把贡献者编号记进 `tappo_items.json`。`submit` / `community`：**联网**（见[社区总概率](#社区总概率客户端与服务端)），自己不写文件（`community --save-image` 写指定的那个文件）。`report`：生成战报，并把缺的物品图片存进本目录的 `tappo_images/`（**联网**，见 `images.py`；`--no-download` 不取） |
| `scripts/daemon.ps1` | `register`：注册/改写计划任务；`remove`：删除计划任务；各动作都会结束本目录启动的守护进程 |
| `scripts/start_tappo.ps1` | 启动 WuwaTappo 进程（并在自己的进程环境里设一个环境变量） |
| `scripts/apply_update.ps1` 及 `_elevated` | 结束守护、WuwaTappo、更新安装器进程；运行已下载的官方安装包；写本目录的 `tappo_update.log` |
| `tappo_autochest.py` | 只写本目录的日志和状态文件；会启动/结束 WuwaTappo 和卡死的旧安装器。开箱后调用下面几个模块记录奖励、存背包快照、刷新战报。**不联网** |
| `rewards.py` | 追加本目录的 `tappo_history.jsonl`，改写本目录的 `tappo_items.json` 和 `tappo_bag.json`（先写 `.tmp` 再替换）；点击宝箱前打开调试连接的 Network 域、取回页面自己那条开箱请求和背包列表请求的响应、开箱结束后关掉；让页面 `fetch` 它自己资源服务器上的公开词典。自己不联网 |
| `report.py` | 只写本目录的 `tappo_report.html`（先写 `.tmp` 再替换）；读 `tappo_bag.json` 和 `tappo_images/` 里已经有的图片。不联网 |
| `odds.py` | 自己不写任何东西（`ensure_contributor` 是调用 `rewards.save_registry` 写物品表）。不联网 |
| `community.py` | **联网**：`submit` 向服务器 POST 一份去敏导出，`fetch_totals` GET 汇总，`fetch_image` GET 图片。自己不写文件 |
| `images.py` | **联网**：`fetch()` 向官方图片服务器 GET 一张图片（只带域名 + 路径和 `User-Agent`）。`sync()` 写本目录的 `tappo_images/`（先写 `.tmp` 再替换）；只有 `tappo.py report` 会调它 |
| `tools/merge_stats.py` | 只写命令行里用 `--out` / `--md` 指定的两个文件（不给就不写）。不联网 |
| `tools/community_snapshot.py` | **联网**：向社区服务器发两个 GET（汇总、图片）。只写命令行里指定的那个目录（数字没变就不写） |
| `server/tappo-odds/*` | 不在本机运行（部署在云上）。在本机只被测试调用，数据库换成内存版，只监听 `127.0.0.1` |
| `scripts/common.ps1`、`tools/scan_bundle.py`、`tests/*` | 无（`tests/test_scripts.py` 只写临时任务名、临时注册表键和临时目录，结束时清理；`tests/test_server.py` 只连本机回环地址上自己起的临时服务） |

想自己核对一遍，在仓库里搜这些词就够了：`winreg`、`SetValueEx`、`DeleteValue`、`Register-ScheduledTask`、
`Unregister-ScheduledTask`、`Start-ScheduledTask`、`Stop-ScheduledTask`、`Stop-Process`、`taskkill`、`Start-Process`、`set_compat_flag`、
`Network.enable`、`getResponseBody`、`fetch(`、`urlopen`、`build_opener`、`.open(`。
`urlopen` 只应出现在 `cdp.py`（连本机的调试端口列页面）和测试里；`build_opener` 只应出现在 `community.py` 和 `images.py` 里
（两个模块的连接器都是 `community.build_opener()` 造的：不跟随重定向）。

## 几个硬约定

1. **`.bat` / `.ps1` 必须是纯 ASCII**。cmd 和 Windows PowerShell 5.1 都把无 BOM 的脚本按系统 ANSI 代码页
   （中文系统是 GBK）解析，含中文的 UTF-8 脚本会乱码中断或报"缺少右大括号"后静默失败。
   所以脚本里的提示文字一律用英文，中文说明写在 README 和 `docs/` 里。Python 文件没有这个限制。
2. **零第三方依赖**。本工具（守护、命令行、测试）只用标准库，不引入需要 `pip install` 的包。
   （`tests/test_cdp.py` 的对照测试是例外：机器上有 `websockets` 才跑，没有就跳过。`server/tappo-odds/` 是另一回事：
   它跑在云上、跑在 Node.js 里，依赖在部署时由云端安装；本机的测试不装它也能跑，没装 Node.js 就跳过那几项。）
3. **不模拟键盘鼠标**。所有操作都通过调试协议在页面内完成，不占前台、不影响用户正在做的事。
4. **守护的子进程一律加 `CREATE_NO_WINDOW`**。守护跑在 `pythonw` 下没有控制台，否则每调一次
   `tasklist` / `powershell` 都会闪一个黑窗。同理，解析 `tasklist` 的输出按字节比较，不依赖编码。
5. **PowerShell 变量名不区分大小写**。脚本的参数名不要和局部变量撞名——`$action` 会覆盖 `-Action` 参数，
   一赋值就触发参数校验失败（这个坑真踩过，`scripts/daemon.ps1` 里因此用的是 `$taskAction`）。
6. **路径一律按脚本自身位置推导**，不写死任何机器相关的路径。
7. **对系统的改动只限上面那两处**。要新增任何系统级改动，先更新 [system.md](system.md#它对系统做了什么) 的清单
    （README 上那张表是它的摘要），再动代码。
8. **改了守护的失败/退避/排程逻辑，先跑 `python tests/test_failure_policy.py`**；重启守护用
   `python tappo.py restart`，不要直接起 `pythonw`。
9. **开箱记录、背包快照和战报是"顺手"的功能**。它们出的任何错都只能记一行日志：不能让开箱失败，也不能让开箱变慢
   （读词典失败一小时内不再试，Network 域只在开箱的那几秒开着；等背包响应的那最多 2 秒排在开箱完成之后）。
   测试里它们只往临时目录写。
10. **去敏导出的内容只能按白名单构造**。要加一个字段，先想清楚它会不会把一份数据和某个人对上，
    再同时改 `odds.EXPORT_KEYS`、`check_export()` 和 `tests/test_odds.py` 里的 E2 / V2 两组检查。
    背包快照（`tappo_bag.json`）永远不进导出：它是整个背包的清单。
    唯一可有可无的键是 `uid_hint`（提交的人自己选择带上的 UID 记号）：它不进 `export` 写出的文件，不参与去重和任何计算；
    完整的 UID 在工具里只经过 `odds.uid_hint_of()` 一次，任何地方都不许落盘、记日志或回显。
11. **联网只能发生在用户主动运行的命令里**。守护和测试都不连外网（测试只连 `127.0.0.1` 上自己起的临时服务）。
    `report.py` 被守护调用，所以它只能用 `images.py` 里不联网的那几个函数（`sources` / `cached_path`），
    下载（`fetch` / `sync`）只许 `tappo.py report` 调。要新增联网的功能，先更新 [system.md](system.md#它对系统做了什么) 和
    README 里的"网络"那一段，再动代码；
    新功能得像 `submit` 一样，发什么、服务器能看到什么，先摆出来——要发出使用者数据的还得问一句；
    只下载公开内容的，至少先说清楚取什么、从哪台服务器取、怎么不要这一步（`report` 取图片就是这样做的）。
12. **导出的格式或校验规则改了，三处要一起改**：`odds.py`、`server/tappo-odds/rules.js`，还有两边各自的对拍用例
    （`tests/test_server.py` 的 P 系列会让 Python 和 JS 对同一批数据各算一遍，逐份比对收 / 拒、原因和合并结果）。

## 测试

```text
python tests/run_all.py
```

| 文件 | 测什么 | 怎么做到不碰真实环境 |
|---|---|---|
| `test_cdp.py` | 帧编解码向量、握手请求格式、超时后连接不作废、半帧不错位、分片重组、回应 ping、Closing 握手、事件缓冲、从多个页面里选宠物页 | 用假 socket 按脚本吐字节，不走网络。对照测试在回环地址上临时起一个服务端 |
| `test_report.py` | 奖励字段的整理、物品中文名的拼法、词典读取失败后的重试节流、本地记录文件（坏文件、写不了）、开箱接口响应的收集、背包列表响应的解析与快照的存取、战报的汇总/转义/折叠/日志计数、爆率统计和收集与合成两节 | 假连接按脚本给事件和响应正文；记录、物品表、快照、网页、日志样本全在临时目录，并核对项目目录一个文件都没变 |
| `test_images.py` | 哪些图片地址肯取、缓存文件名、只收位图、取图时的请求、把缓存补齐的流程（已有的不再取、上限、歇息、目录建不出来）、战报怎么用本地文件（含跨盘）、`report` 的说明文字和 `--direct` / `--no-download`、守护那条路从不下载 | 缓存目录、物品表、战报都写临时目录，并核对项目目录里没有多出 `tappo_images/`。只有一项对着本机回环地址上自己起的假服务器发真请求 |
| `test_odds.py` | 置信区间（和独立算法逐个端点对照）、已知分布的抽样核对、小计的每一块、导出里到底有什么、可选的 UID 记号（取法、校验、名单、打星的显示）、逐类拒收（含物理上限）、去重、命令行工具 | 纯计算 + 临时目录；贡献者编号、合并输出都写临时目录；命令行工具另起进程跑在临时目录上 |
| `test_failure_policy.py` | 守护对各类失败的处理、开箱记录与背包快照（T22~T29：没收集到、只有一边、连接抖动、奖励模块坏了、文件写不了、背包响应早到 / 晚到 / 不来 / 取不回 / 存不下、确认时刻只记第一次）、配置校验、单实例锁（含跨进程、持锁进程被杀）、拉起失败的日志、跟随退出的判断顺序 | `FakeCDP` 按表达式分派；日志、状态文件、记录文件指向临时目录；锁用测试专用的名字 |
| `test_server.py` | 服务端的本地测试（调 `node server/tappo-odds/test/run.js`）；对拍：二十来份合格的和八百多份改坏的导出，Python 的 `check_export / merge_exports / members` 和服务端的 `rules.js` 逐份比对；UID 记号与名单的校验；客户端的地址检查、各种出错的措辞、不跟随重定向、`check_image` 对各种 SVG 的收 / 拒；在本机回环地址上把服务端跑起来，`submit` → 服务器 → `community` 真的走一遍（含交互问 UID、`--uid`、图片、快照工具），`tappo.py submit` 的确认流程也走一遍 | 数据库换成内存版；只连 `127.0.0.1` 上测试自己起的临时服务（设了 `NO_PROXY`，系统代理不插手）；`submit` 用的是临时目录里的合成记录，真实的记录和物品表不碰。没装 Node.js 就跳过要起服务端的几项 |
| `test_scripts.py` | 真的走一遍：计划任务注册/启动/停止/重启/删除、兼容性标志写/删、`config` 命令、`report` 命令、`export` 命令、`submit --dry-run`（默认地址有和没有两种）、`.bat` 分发器 | **临时任务名**、**临时注册表键**、**临时目录**。目录里的"守护"是真实源码，只是入口换成睡眠。结束时清理，并核对真实的任务和标志前后完全一致 |

`test_scripts.py` 需要装了 WuwaTappo 才会跑安装/卸载那几项；没装会跳过它们。它不会在测试里拉起 Tappo。
每个测试文件跑完都会删掉自己的临时目录，不在 `%TEMP%` 里留东西（新增测试文件时记得照做）。
"项目目录一个文件都没变"的那条检查要把守护自己的运行数据（`tappo_*.log/json/jsonl/html`）排除在外：
守护每几十秒就写一行日志，测试一长就会撞上，那是误报。

想手动连一次真实页面看客户端是否正常：`python tests/test_cdp.py --live`（只读探测，会打印延迟）。
想在本机试服务端：`node server/tappo-odds/test/serve.js 8787`（内存数据库，只监听 `127.0.0.1`），
然后 `python tappo.py community --to http://127.0.0.1:8787/tappo-odds`。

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
- **新的数据处理链要从头到尾走一遍**。`by_month` 是三层（月份 → 类型 → 颜色），别的小计是两层，
  校验函数拿两层的方法去算它的总数，一跑就 `TypeError`——而只跑到"导出"为止的冒烟测试发现不了。
  导出 → 校验 → 合并，每一环都要真的走过。
- **自己导出的文件必须能通过自己的校验**。时刻离谱的记录归到月份 `unknown`，校验就得认这个月份；
  否则记录文件被改坏过的用户，导出会被合并工具拒收，还不知道为什么。
- **终端表格里别放东亚宽度为"A（待定）"的字符**（`–`、`—`、`·`）：中文终端里占两格、英文终端里占一格，
  对齐随环境变。只用汉字和 ASCII，宽度只取决于字符本身。
- **解析不可信的 JSON 要多防一手**：嵌套太深时 `json.loads` 抛的是 `RecursionError`（不是 `ValueError`）；
  大到 10^400 的整数是合法 JSON，带进浮点运算会 `OverflowError`。所以校验时先卡合理范围，再计算。
- **Git Bash 的 `/tmp` 和原生 Python 看到的不是同一个目录**：`> /tmp/x.json` 之后 Python 打不开它。
  要在 shell 和 Python 之间传文件，用 `$TEMP`，或者干脆用 `subprocess` 取输出。
- **确认开箱的时刻只能记第一次**（1.2.0 及之前有这个毛病）：核对每 2 秒一次，回回都看到"余额动了"。
  每次都刷新确认时刻的话，"最多再等 3 秒"就永远等不到头，实际是把 12 秒等满，排程基线也晚了好几秒。
  只有弹窗或接口响应缺了的时候才暴露得出来，所以一直没发现。
- **Python 和 JS 读同一个 JSON，读出来的不一定一样**：`1.0` 在 Python 里是小数（校验拒收），JS 里就是整数 `1`；
  `1e400` 在 Python 里是整数，在 JS 里是 `Infinity`。对拍用例要绕开这两种写法，并把它们记成"两边都拒收、措辞可以不同"。
  `\w` 也不一样：Python 的认 Unicode，JS 的默认只认 ASCII，所以 JS 那边写成了 `[\p{L}\p{N}_]`。
- **JSON 里可以夹带 `"__proto__"`、`"constructor"` 这样的键**：`JSON.parse` 会把它们当成普通的自有属性，
  `Object.keys()` 看得到。只要键和值都走白名单，就不会出事；危险的是 `obj[key] += 1` 这种照着来路不明的键去写的代码。
- **SDK 出错不抛异常，而是返回 `{ error }`**（`@cloudbase/node-sdk` 的 `rdb()`）：每一处读写都要检查，否则失败的读写
  看起来就像"没有数据"。`pgStore()` 里的 `run()` 把它统一成抛出，错误码前面加 `PG`。
- **PostgREST 一次返回的行数有上限，超了会悄悄截断**：分页时每批要的行数不能顶着上限要，否则"这一批不满"会被当成
  "没有下一页"。`PAGE` 取 200。
- **用 CloudBase 的 AI 工具前先看版本**：ZCode 自带的插件钉在 `@cloudbase/cloudbase-mcp@2.23.11`，不认云函数 V2——
  建函数报"未找到指定的Namespace"，还把没有文档数据库的环境错报成有。要 2.38 及以上（临时用可以 `npm install` 到
  `%TEMP%` 下的独立目录，再自己写十几行 MCP 客户端去调，登录凭证和插件那份是共用的）。
- **探测网关交给函数的格式，用回显函数**：临时换上一段把 `event` / `context` 的结构回显出来的代码——只回显字段名和形状，
  请求头、环境变量这类可能带 IP 或密钥的只报"有没有"——看完立刻换回。官方文档站搜索索引里不少链接是 404，不如实测。
- **别在 bash 的 heredoc 里写带反斜杠的 JSON**（Windows 路径）：`\\` 会被吃成 `\`，JSON 解析报 "Bad escaped character"。
  改用正斜杠，或者用 Node / Python 生成参数文件。
- **urllib 的 `ProxyHandler({})` 不会出现在 opener 的 `handlers` 里**（它一个 `*_open` 方法都没有，`build_opener`
  压根不登记它），但效果是有的：默认的那个 `ProxyHandler` 被它顶掉了。要断言"不走代理"，看的是
  "没有带代理的 ProxyHandler"，而不是"有一个空的"。回环地址要走这种连接器——有的机器上系统代理不放过 `127.0.0.1`。
- **Windows 会复用 PID**：刚退出的进程的 PID 可能马上分给新进程。判断"换成新进程了没有"要按启动时刻，
  不能按 PID（`tests/test_scripts.py` 的 S6c 偶发失败就是这么来的）。
- **给 Node 的进程发终止信号要用 `terminate()`**（Windows 上就是 `TerminateProcess`）并在测试收尾时做；
  用 `&` 起在 shell 里的调试服务器记得关——`node x.js` 在 Windows 上其实是两个进程（启动器 + 本体）。
- **`http.server` 的假服务器和 `urllib` 都要防系统代理**：测试里设 `NO_PROXY=127.0.0.1,localhost`。
- **测试里绝不能让 `getpass` 碰到真的控制台**：有的运行环境里 `sys.stdin.isatty()` 恒为真（哪怕输入被重定向了），
  Windows 上 `getpass.getpass()` 又是直接读控制台的——一调用就永远等下去（整个测试文件挂死，只能按进程名去结束它）。
  所以命令本身只在"是终端、没加 `-y`、不是 `--dry-run`"时才问；测试里把 `sys.stdin` 换成 `isatty()` 可控的替身，
  把 `getpass.getpass` 也换成替身。
- **别在同一个表达式里给局部变量起和模块级函数一样的名字**：`markdown()` 里加了个局部变量 `rows`，
  把模块级的 `rows()` 函数遮住了，一跑到就 `UnboundLocalError`。
- **".gitignore 里不带斜杠的模式在每一层目录都生效"**：`community.json` 把快照目录里的同名文件也挡掉了。
  只想挡根目录那一个就写 `/community.json`。
- **`os.path.relpath()` 跨盘会抛 `ValueError`**（网页在 C:、缓存在 D:）：退回 `Path.as_uri()` 的 `file:///` 绝对地址。
- **取官方图片走系统代理时一张要 9~15 秒，直连 0.5~1.6 秒**（真机量的）。默认不替使用者绕过它自己配的代理，
  所以第一次取几十张图要等几分钟——命令里先说清楚"可能要等几分钟"，并给一个 `--direct`。
- **网关回来的 HTTP 头名字可能是小写的**：`dict(resp.headers)` 之后按 `Content-Type` 去取会得到 `None`，取回复头要不分大小写
  （Node 自己起的服务总是规范成首字母大写，本地测试发现不了）。
- **背包列表响应里的 `role_id` 不是游戏 UID**（4 位、每件物品各不相同）。想自动带 UID 记号这条路走不通，
  记号只能在提交时由使用者自己输入。页面的 localStorage 里也没有游戏 UID（只有登录账号的 cuid，那个不能当 UID 用）。
