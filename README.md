# 鸣潮 Tappo 自动开宝箱（WuwaTappo AutoChest）

不在电脑前，也能让 [WuwaTappo](#环境要求) 桌宠的宝箱一到冷却就自动开启；字元不够时自动补上。
装好之后不用管：开机登录即运行，实测稳定 **96 箱/天**（左右各 48 箱，即 30 分钟冷却一格不落）。

> **非官方的粉丝工具，与库洛游戏没有任何关系。** 它会调用桌宠页面里的计数接口来攒字元，
> 这不是官方认可的获取方式——使用前请读一遍 [风险与免责声明](#风险与免责声明)。
> 只想要"自动开箱、字元靠自己打字"的话，一条命令就能关掉攒字元。

- 零第三方依赖：只需要 Windows + Python，不用 `pip install` 任何东西
- 对系统的改动只有两处（一条注册表值、一个计划任务），`uninstall` 全部还原，[明细在此](#它对系统做了什么)
- 不模拟键盘鼠标，不改游戏客户端，不读游戏文件；守护**从不联网**，不向任何服务器发送数据
  （会联网的只有你主动运行的三个命令：`submit` / `community`，和 `report` 第一次取物品图片，
  见[社区总概率](#社区总概率)、[开箱战报](#开箱战报)）
- 每开一箱都记下开了什么，一张[战报网页](#开箱战报)看清每天开了多少、得了什么
- 金 / 紫 / 蓝 / 绿各出多少，[爆率统计](#爆率统计)直接看；能导出一份不含任何账号信息的汇总，用来合算大家的总概率
- [收集与合成](#收集与合成)：已收集多少、多出来多少、按游戏里的合成规则还能升阶 / 平阶几次（背包快照只留在本机）
- 社区总概率有一张**可以贴进 README / 帖子的图片**，也能存成快照放到 GitHub 上给人看；提交时可选带上 UID 记号

## 目录

- [它能做什么](#它能做什么)
- [风险与免责声明](#风险与免责声明)
- [环境要求](#环境要求)
- [快速开始](#快速开始)
- [日常使用](#日常使用)
- [开箱战报](#开箱战报)
- [爆率统计](#爆率统计)
- [收集与合成](#收集与合成)
- [社区总概率](#社区总概率)
- [配置](#配置)
- [它对系统做了什么](#它对系统做了什么)
- [Tappo 官方更新时怎么办](#tappo-官方更新时怎么办)
- [排障](#排障)
- [常见问题](#常见问题)
- [项目结构](#项目结构)
- [开发与测试](#开发与测试)
- [English](#english)
- [许可证](#许可证)

## 它能做什么

WuwaTappo（鸣潮 Tappo 桌宠）左右各有一个宝箱，每个 30 分钟冷却一次，开启消耗 **1000 字元**。
字元来自桌宠的"鼓掌"计数：你敲一下键盘或点一下鼠标，桌宠拍一次手，计数加一，攒够一定数量由官方入账。

| 功能 | 说明 |
|---|---|
| 自动开箱 | 到点就开。开完记录时刻，下一次冷却还剩 15 秒时开始每 15 秒看一眼，其余时间不碰宝箱 |
| 自动攒字元 | 字元余额不足 2000 时，按"手速点击"的节奏（平均约 3.8 次/秒）调用页面里的计数接口补齐；有单日上限和停滞保护 |
| 开箱核对 | 点击后 12 秒内核对是否真的开了（字元扣了 / 就绪时间变了），没开就再点，最多 3 次 |
| 失败自动恢复 | 网络超时按 60 → 180 → 600 秒阶梯重试；掉登录、调试连接断开**不**计入失败，恢复后立刻继续 |
| 开机自启 | 登录 Windows 后由计划任务拉起守护，守护再把桌宠带起来 |
| 自我保护 | 同一时间只会有一个守护；主循环卡死超过 15 分钟自动转储现场并重启自己 |
| 开箱战报 | 每开一箱记下开出的物品、稀有度、是新增还是重复；`python tappo.py report`（或双击 `查看战报.bat`）生成一张离线网页，物品图片存在本地缓存里，见 [开箱战报](#开箱战报) |
| 爆率统计 | 各颜色（稀有度）的占比和置信区间，在战报网页里直接看；`python tappo.py export` 导出一份只有汇总数字的文件，见 [爆率统计](#爆率统计) |
| 收集与合成 | 每次开箱后顺手记下页面自己刷新的背包列表；战报里看已收集多少、各颜色多少、按合成规则还能升阶 / 平阶几次。快照只在本机，不进导出，见 [收集与合成](#收集与合成) |
| 社区总概率 | `python tappo.py submit` 把去敏导出交到社区服务器，自动和大家的合在一起（可选带一个 UID 记号）；`community` 只看不交。有一张可以贴出去的图片，见 [社区总概率](#社区总概率) |
| 官方更新修复 | Tappo 官方更新卡住时一键完成（见 [Tappo 官方更新时怎么办](#tappo-官方更新时怎么办)） |
| 体检 | `status` 一条命令看清全局，发现问题直接给出对应的处理命令 |

工作原理一句话：桌宠界面是一个 WebView2 页面，守护通过本机调试端口（`127.0.0.1:9223`）读取页面状态、
在宝箱就绪时触发按钮自己的点击逻辑——和手动点击走的是完全同一条应用内链路。
更细的说明见 [docs/development.md](docs/development.md)。

## 风险与免责声明

- **自动开箱**只是替你"在场点击"，性质等同于挂机。
- **自动攒字元**是直接调用页面内的计数接口，相当于凭空产生打字/点击计数。速率做成了拟人水平、
  有单日上限，本地长期实测都能正常入账，但它**不是官方认可的获取方式**，理论上存在被判定为
  活动异常的可能（活动奖励被回收、账号受限之类——我没有遇到过，也无法替你保证）。
  介意的话关掉它，只保留自动开箱：

  ```bat
  python tappo.py config set farm_enable false
  python tappo.py restart
  ```

- 本工具按"现状"提供，不附带任何形式的担保。是否使用、如何使用由你决定，后果由你承担。

## 环境要求

| 项目 | 要求 |
|---|---|
| 操作系统 | Windows 10 / 11（x64） |
| WuwaTappo | **国服**官方桌宠，用官方安装包默认方式安装（装到 `C:\Program Files\WuwaTappo`）。在 1.0.4 / 1.0.5 / 1.0.6 上验证过 |
| Python | 3.8 或更新（在 3.11 / 3.12 上测试过）。从 [python.org](https://www.python.org/downloads/) 安装时勾选 **Add python.exe to PATH**。**不需要安装任何第三方包** |
| 权限 | 普通用户权限即可。只有"官方更新修复"那一步需要点一次 UAC |

## 快速开始

1. 安装 WuwaTappo 并在桌宠上**登录**一次。
2. 安装 Python（见上表）。
3. 把本仓库下载或 `git clone` 到一个以后不来回挪动的本地目录，例如 `D:\Tools\wuwa-tappo-autochest`。
   路径里有中文、空格都没问题——所有脚本都按自己所在位置推导路径。
4. 双击 **`安装开机自启.bat`**（或在目录里运行 `python tappo.py install`）。它会依次做四件事并打印结果：
   检查环境 → 写兼容性标志 → 注册开机自启任务并启动守护 → 体检确认。
5. 完事。守护会自己把桌宠带起来，之后每次登录 Windows 自动运行。

想确认状态，双击 **`查看状态.bat`**，最后一行是 `[OK] 一切正常` 就没问题。

> 杀毒软件如果对"计划任务启动 pythonw"报警：这是本工具唯一的行为模式，代码全部在本仓库里，
> 没有混淆、没有联网下载，可以对照 [它对系统做了什么](#它对系统做了什么) 逐条核对。

## 日常使用

### 双击就能用

| 我想…… | 双击这个 |
|---|---|
| 安装 / 重装（目录搬家之后） | `安装开机自启.bat` |
| 看看是不是一切正常 | `查看状态.bat` |
| 看最近发生了什么 | `查看日志.bat` |
| 看每天开了什么 | `查看战报.bat` |
| 把自己的数据算进大家的总概率 | `提交爆率数据.bat` |
| 看大家合在一起的总概率 | `查看社区爆率.bat` |
| 重启守护 | `重启守护.bat` |
| Tappo 官方更新卡住了 | `更新Tappo.bat` |
| 彻底卸载 | `卸载开机自启.bat` |

### 命令行

上面的 `.bat` 调用的都是同一个入口 `tappo.py`：

```text
python tappo.py install             安装：检查环境 → 兼容性标志 → 开机自启任务 → 启动守护
python tappo.py uninstall           卸载：删任务、停守护、移除兼容性标志（Tappo 本体和数据不动）
python tappo.py start|stop|restart  启停守护（不动 Tappo）
python tappo.py status              只读体检，有问题会直接给出对应的处理命令
python tappo.py log [-n 行数] [-f]  看日志（-f 持续跟踪，Ctrl+C 退出）
python tappo.py stats [天数]         每天开了多少箱、周期踩得准不准
python tappo.py report               生成开箱战报网页（每天开了什么、各颜色占比）并用浏览器打开
                                     物品图片各取一次存进本地（只有这一步联网；--no-download 不取，--direct 不经代理）
python tappo.py export [--stdout]    去敏导出爆率统计：只有汇总数字，可以公开
python tappo.py submit [--uid UID]   把去敏导出提交到社区服务器（会联网：先摆出要发的内容，确认后才发）
                                     UID 记号是可选的：不加参数会问一句，直接回车就是不带
python tappo.py community            看大家合在一起的总概率（会联网，只下载）；--save-image 把图片存到本地
python tappo.py config [set|unset]  查看 / 修改 config.json
python tappo.py update              Tappo 官方更新卡住时一键完成（需要点一次 UAC）
python tappo.py run [--once]        前台运行守护，看实时输出（调试用）
```

`status` 和 `config` 的输出是中文；`.bat` / `.ps1` 里的提示是英文（原因见 [开发约定](docs/development.md#几个硬约定)）。

### 装好之后，它会这样运转

- **关掉桌宠 → 守护跟着退出。** 在托盘图标上退出 Tappo 后，守护一两分钟内自己也停掉，不会把宠物复活。
  想恢复：双击 `重启守护.bat`（会一并把宠物带起来），或者重启电脑。
  守护分不清是你关的还是 Tappo 自己崩了，所以两种情况都会退出——发现宝箱没在自动开了，
  `python tappo.py status` 会告诉你，双击 `重启守护.bat` 即可。想让守护"只要自己在跑就把桌宠拉回来"：
  `python tappo.py config set follow_pet_exit false`。
- **守护在、桌宠不在 → 自动把桌宠带起来**（以正确的方式：普通权限 + 调试端口）。
- **自己手动打开了 Tappo**（开始菜单 / 桌面图标）：这样启动的桌宠不带调试端口，守护连不上，
  最多 10 分钟一次会把它关掉再重新拉起，期间桌宠会闪一下。所以装了本工具之后，**让守护来开 Tappo 就好**。
- **电脑睡眠或关机**：这段时间不开箱。醒来后守护按存盘的节奏继续，错过的箱子不补。
- **登录令牌约 3 天过期一次**：日志出现「已掉登录」，在桌宠上登录一次即可，守护 15 秒内自动恢复，不用重启。
- **永远只有一个守护**：重复启动、计划任务自动重启、看门狗拉起的替代进程，后到的都会自己退出。
- **目录搬家或改名之后要重新运行一次 `安装开机自启.bat`**：计划任务里记的是绝对路径。
  忘了也不要紧，`status` 会发现任务指向旧目录并提醒你。

## 开箱战报

双击 **`查看战报.bat`**（或运行 `python tappo.py report`），会用浏览器打开一张网页 `tappo_report.html`，内容包括：

- **每日开箱**：最近 30 天每天开了几箱，按稀有度（史诗 / 稀有 / 精良 / 普通）分层
- **爆率统计**：各颜色占多少、按类型和左右箱再拆一次，见下一节
- **收集与合成**：背包里已收集多少、多出来多少、还能合成几次，见[收集与合成](#收集与合成)
- **每天开了什么**：每一天开出过的物品、各多少次、哪几次是新增
- **开出的收集物**：这段时间开出过的每一件（图片、中文名、类型、稀有度、次数、首次得到的日期）
- **最近的开箱**：一条时间线

几个要点：

- 这是一张**离线网页**：不起服务器、不加载任何第三方脚本。页面里唯一来自网上的内容是物品图片，
  本工具会把它们**存一份在本机**：`python tappo.py report` 把战报用到的图片从官方资源服务器各取一次，
  存进本目录的 `tappo_images/`，之后看战报不再联网，官方服务器上也少一批请求。
  - 取图之前会先说明要取几张、已经有多少张、从哪台服务器取；一张一张地取（不并发），已有的不再取。
    第一次要把用到的图都取一遍，可能要等几分钟，之后只补新开出的。
  - 只取图片本身：不带 cookie、账号信息，不跟随重定向；只收 PNG / JPEG / GIF / WebP，网页和 SVG 一律不存。
  - 连接默认按系统的代理设置走。走代理时每张图可能要十几秒——嫌慢可以加 `--direct`，不经代理直连官方图片服务器。
  - 不想要这一步：`python tappo.py report --no-download`。还没存下的图片照旧用网上的地址，断网时只是不显示。
- 战报文件生成过一次之后，**守护每次开箱都会自动更新它**——页面开着的话刷新一下就是最新的。
- 网页只覆盖最近 30 天的"每天开了什么"；**爆率统计用的是全部记录**，不受这 30 天限制。
- "开了几箱"取自守护日志，从装上本工具第一天起就有；"开出的是什么"取自开箱记录，**从 1.1.0 起**才有。
  所以升级前的日子在战报里只有数量（图里是浅灰色），没有物品。
- 每次开箱，守护会记下页面自己发出的那条开箱请求的响应（物品名、类型、稀有度）和奖励弹窗
  （图片、新增还是重复），以及页面紧接着自己刷新背包的那条请求的响应（每件收集物的类型、稀有度、件数）。
  物品的中文名靠页面从它自己的资源服务器读一份公开的静态词典。
  这些都是只读的，Tappo 更新后如果结构变了，战报会如实显示"没认出"，**开箱本身不受影响**。
- 相关文件都在本目录：`tappo_history.jsonl`（开箱记录，每箱一行）、`tappo_items.json`（物品名称表）、
  `tappo_bag.json`（最近一次的背包快照）、`tappo_images/`（物品图片的本地缓存）。删掉它们只是丢掉历史，
  守护会从头记；删掉 `tappo_images/` 只是下次看战报时重新取一遍图。

## 爆率统计

战报网页里「每日开箱」下面有一节**爆率统计**：金 / 紫 / 蓝 / 绿（史诗 / 稀有 / 精良 / 普通）各占多少，
再按类型（角色 / 配件 / 表情）和左箱 / 右箱各拆一次。想在命令行里看同样的数字：

```text
python tappo.py export
```

**怎么算的**——口径很重要，先看一眼再下结论：

- 只统计**认出了内容**的开箱；没认出的（接口响应和弹窗都没抓到）单独计数，不参与比例。
  没认出是抓取时的随机失败，和开出的是什么无关，所以不会把某种颜色系统性地数多或数少。
- 占比后面跟的是 **95% 置信区间**（Wilson 区间）：真实概率多半落在区间里。样本越少区间越宽——
  4 箱算出的"紫色 25%"，区间是 4.6% ~ 69.9%，等于什么都没说。**认出内容的开箱不到 200 箱时，页面上会提醒样本还少。**
- "平均多少箱出一个"只是 1 ÷ 占比，不是保底。官方有没有保底、概率会不会随账号或活动变化，本工具不知道；
  "按月份"那张表能看出掉率有没有随版本变过。
- **新增 / 重复不是开箱概率**：同一件物品算新增还是重复，取决于你已经有哪些收集物。

**一个人一天最多 96 箱**，靠一个人的数据得不到靠得住的数字：假如金色只占 1%，想把区间收窄到
±20%（0.8% ~ 1.2%），大约需要 9600 箱——一个人按 96 箱/天要攒 100 天。所以可以把大家的数字合起来算，
第一步是把自己的数据去敏导出：

```text
python tappo.py export              写出 tappo_export.json，并在屏幕上打出表格
python tappo.py export --stdout     只打印 JSON，不写文件
```

导出文件里**只有**下面这些，全部是整数：

| 字段 | 内容 |
|---|---|
| `schema` / `tool` / `generated` | 格式版本（`1`）、工具名和版本、导出日期（**只到天**） |
| `contributor` | 16 位十六进制的随机编号（见下） |
| `recorded` / `unidentified` | 认出内容的箱数 / 没认出的箱数 |
| `rarity` | 各颜色的箱数 |
| `by_type` / `by_side` | 按类型、按左右箱各拆一次 |
| `new_vs_duplicate` | 新增 / 重复各多少箱 |
| `by_month` | 按月的箱数（**时间最细只到月**） |
| `uid_hint`（可选） | **不在 `export` 写出的文件里**。只有 `submit` 时你自己选择带上才会有：游戏 UID 的首两位 + 末三位，见[社区总概率](#社区总概率) |

**没有的**：账号和昵称、设备信息、任何时间戳或"几点开的箱"、任何一件物品的名字和件数、文件路径。
导出不联网，只读本目录里的两个记录文件。想核对就直接用文本编辑器打开 `tappo_export.json`：
它很短，一眼能看完；内容只取决于记录，同一天重复导出，结果一个字节都不差。

`contributor` 是个**假名**：它不含账号信息，但能让合并的人认出"这是同一个人的又一份导出"，
于是只算最新的一份，不会重复累计。介意的话删掉 `tappo_items.json` 里的 `contributor` 一项，
下次导出会生成一个新的——代价是新旧两份导出会被当成两个人。

想把自己的数据算进大家的总概率，两条路，任选：

- **自动**：`python tappo.py submit`（或双击 `提交爆率数据.bat`）把导出交到社区服务器，服务器按同样的规则校验、合并。
  这是会联网的几个命令之一，见[社区总概率](#社区总概率)。
- **手动**：在本仓库新建一个「提交爆率数据」Issue，把 `tappo_export.json` 的全文贴进去（模板会提醒你先自己打开看一遍），
  维护者用下面的工具合并。贴之前请确认文件里只有上表那些内容。

**合并大家的数据**（维护汇总的人用，`submit` 的服务器端用的也是这一套规则）：

```text
python tools/merge_stats.py 提交/                       打印汇总，以及每一份文件的处理结果
python tools/merge_stats.py 提交/ --out 合并结果.json     另存合并后的数字
python tools/merge_stats.py 提交/ --md 总概率.md          另存成可以直接贴进文档的表格（带了 UID 记号的人另列一节）
```

- 别人交来的文件是**不可信输入**。只认上表那 11 个键里的非负整数（外加可有可无的 `uid_hint`，而且只认 5 个数字）：
  多一个键（比如夹带昵称）、少一个键、各块的箱数和总数对不上、日期或箱数不合理，整份拒收，并说明是哪一块不对。
- 箱数还有**物理上限**：一天最多 96 箱（左右各 48 箱），所以"记录功能上线才一天就开了两千箱"的文件一定是编的。
- 同一个 `contributor` 的多份导出只算**最新**的一份；同一天的取箱数多的。
- 数字的真假没法验证——谁都可以手写一份 JSON，物理上限只挡得住最离谱的。所以工具会把每一份的处理结果逐行打印出来
  （谁的、哪天的、多少箱、有没有算进去），发布汇总时把这些行一并附上，别人才能核对。

## 收集与合成

战报网页里「爆率统计」下面有一节**收集与合成**。每次开箱后，页面自己会刷新一次背包列表；守护顺手把那条响应记下来
（只留每件收集物的类型、稀有度、持有件数），存成本目录的 `tappo_bag.json`，战报据此显示：

- **收集进度**：已收集多少种、共多少件，按类型（角色 / 配件 / 表情）和颜色再拆一次。
- **还能合成几次**：规则同游戏里的「合成」页——同一类型、同一稀有度的收集物，每 10 件随机合成 1 件高一档的（升阶），
  每 5 件随机合成 1 件同档的（平阶）；每件要留 1 件，多出来的（持有件数 − 1）才能当材料。

几个要点：

- 快照**只留在本机**：它是你整个背包的清单，不进 `export` 的导出，`submit` 也不会发送它。
- 两种合成用的是同一批材料，次数不能相加；这里算的是"按现在的背包最多能合成几次"的上限。
- 该类型里稀有度最高的一档不能升阶。本工具看不到图鉴的全貌，所以每一档都按能升阶算了——如果某个类型的「稀有」
  已经是最高一档，它的升阶次数要扣掉。
- 页面只在开箱后刷新背包，所以快照停在**上一次自动开箱那一刻**：你自己合成过、或者刚得到新东西，要等下一箱开完才会更新。
- 刚升级、守护还没开过箱时这一栏只有一句提示，开过一箱之后才有内容。守护要是升级前就启动着，先 `python tappo.py restart`。
- 这一步出任何错都只记一行日志，不影响开箱。删掉 `tappo_bag.json` 只是丢掉快照，下次开箱会重新记。

## 社区总概率

一个人一天最多 96 箱，[靠一个人的数据得不到靠得住的数字](#爆率统计)。把上一节的导出交到一个社区服务器上，
它按同样的规则校验、去重、合并，任何人都能随时看到合在一起的总概率。

> **只有你主动运行下面两个命令时才联网**（另一个会联网的地方是 `report` 第一次取物品图片，见[开箱战报](#开箱战报)）。
> 守护从不联网；生成战报、`export`、`merge_stats.py` 都只读写本目录里的文件。

```text
python tappo.py submit --dry-run              只看会发出什么，不发
python tappo.py submit                        提交：先摆出要发的全部内容，回车确认后才发；会先问一句要不要带 UID 记号
python tappo.py submit --uid 游戏 UID          自己指定 UID 记号，不再问
python tappo.py community                     只看大家的总概率和带 UID 记号的贡献者名单（只下载，不发送自己的数据）
python tappo.py community --save-image 文件.svg   把下面说的那张图片存到本地
```

双击 `提交爆率数据.bat` / `查看社区爆率.bat` 也是一样的。

**你会交出什么**：就是 `python tappo.py export` 导出的那 11 个字段（见[爆率统计](#爆率统计)里的表）——汇总后的整数、
导出日期和一个随机的贡献者编号。没有账号和昵称、没有设备信息、没有时间戳、没有任何一件物品的名字；
背包快照（`tappo_bag.json`）也不会发。`submit` 发送之前会把要发的 JSON 原样打印出来，并说明下面这条，然后等你确认：

> **服务器看得到你当前的 IP 地址和提交时间。** 导出文件本身不含这些，但任何联网都免不了这一条。

**UID 记号是可选的**。提交时可以带一个"记号"——你游戏 UID 的**首两位 + 末三位**（UID 是 `100123678` 的话，
名单里显示成 `10****678`）。它只是给人看的：会出现在公开的贡献者名单里（`community` 命令打印的名单、GitHub 上的展示页），
让你能在名单里认出自己。几点先说清楚：

- **完整的 UID 不保存、不发送、不显示**：输入时屏幕上不回显，工具当场只取那 5 位。UID 不足 8 位（中间藏不住 3 位）的不收。
- 记号**不用来去重**：5 位数字会撞，两个人记号一样各算一位。去重靠的始终是那个随机的贡献者编号。
- **不带完全可以**，功能一点不少：被问到时直接回车，或者用 `submit -y`。
- 介意的话别把 UID 写在命令行里（会留在终端的历史记录里）；交互运行时它会问一句，那样不留痕。
- 单凭记号认不出一个人，但它是你自己选择公开的——带不带，你自己决定。

**服务器怎么处理**（代码在 [`server/tappo-odds/`](server/tappo-odds/)，可以自己读，也可以自己部署一台）：

- 先校验，规则和 `tools/merge_stats.py` 完全一样（含物理上限）。不合格的正文直接拒收，并把原因告诉提交的人。
- 每个 `contributor` 只留最新的一份；再提交就覆盖上一次的，不会重复累计。
- 存的只有导出里那 11 个字段（和你自己选择带上的 UID 记号）和收到的那一天。不记 IP、不记请求头。
- `GET` 返回大家合在一起的总概率；客户端收到后先校验结构，不对就不显示。
- 名单（带 UID 记号的贡献者各开了多少箱）只回给声明"要名单"的新版客户端，老客户端收到的和以前一模一样。

**一张可以贴出去的图片**：服务器把总概率画成一张图，地址是服务器地址加 `/badge.svg`，
README、论坛帖子里这样引用（`community` 命令最后也会打印出这个地址）：

```markdown
![鸣潮 Tappo 宝箱社区爆率](https://exclusive-walrus-d6ew42fe4d659ab-1252942714.ap-shanghai.app.tcloudbase.com/tappo-odds/badge.svg)
```

服务器十分钟才重画一次（引用的人再多，也不会每次都去读表）；图上只有汇总的数字，不出现任何记号。
外站不让引用外部图片的话，`python tappo.py community --save-image 文件.svg` 存一份下来再上传。

**在 GitHub 上展示**：GitHub 的 README 会经由它自己的图片代理加载外部图片，不一定及时。想在仓库里稳定地展示，
用快照工具把数字和图片存进仓库（放在仓库首页，或者单独开一个小仓库都行）：

```text
python tools/community_snapshot.py community/    存进 community/：badge.svg（图片）、totals.json（数字）、README.md（说明页）
```

它只向服务器发两个 GET，什么都不提交；图片先过一遍检查（只认固定的几种元素和属性）；数字没变就不写文件，
免得仓库里全是空提交。仓库里带了配套的工作流 `.github/workflows/community-snapshot.yml`：默认只认手动触发
（Actions 页面点 **Run workflow**）；想每天自动更新，在仓库的 **Settings → Secrets and variables → Actions → Variables**
里加一个变量 `TAPPO_SNAPSHOT` = `true`。要不要公开、公开在哪个仓库，由仓库的主人决定。

**数字的真假没法验证**——匿名接口谁都能提交编好的数据。物理上限只挡得住最离谱的；贡献者多起来之后，
个别造假的影响会被稀释，但不会消失。看总概率时也请带着区间看。

**地址**：社区服务器的地址写在 `community.py` 的 `DEFAULT_URL` 里——现在填的是维护者部署在腾讯云开发上的那一台
（2026-12-07 上线，一个每月额度有限的体验版环境，账算在 [server/tappo-odds/README.md](server/tappo-odds/README.md) 里）。
想自己用一台（或者自己部署一台，步骤见同一个 README）：在本目录建一个 `community.json`，写一行
`{"url": "https://你的地址/tappo-odds"}`；或者每次用 `--to 地址` 指定。
地址必须是 `https`，不跟随重定向——数据只发给这个地址。连接走系统的代理设置。

不想把数据发到任何地方？完全可以：Issue + `merge_stats.py` 那条路照常可用，这两个命令不运行就一个包都不发。

## 配置

所有可调项都在目录下的 `config.json` 里。**没有这个文件时全部使用内置默认值**，所以不配置也完全能用。

```text
python tappo.py config                        查看每一项的当前值、来源和允许范围
python tappo.py config set farm_enable false  修改
python tappo.py config unset farm_enable      删掉某一项，回到默认值
```

| 配置项 | 默认 | 含义 | 允许范围 |
|---|---|---|---|
| `follow_pet_exit` | `true` | 关掉桌宠后，守护是否跟着退出。`false` = 只要守护在跑，桌宠不在就把它拉回来 | `true` / `false` |
| `farm_enable` | `true` | 字元不足时是否自动攒字元。`false` = 只自动开箱 | `true` / `false` |
| `farm_top_up_to` | `2000` | 有效余额低于此值开始攒，攒到此值停止 | 1000 ~ 10000000 的整数 |
| `farm_max_per_day` | `100000` | 单日最多攒多少次（保险丝；双箱满负荷一天约需 9.6 万） | 0 ~ 1000000 的整数 |
| `farm_chunk_sec` | `15` | 静默期每轮攒多少秒。**不要调低**：供给会跟不上消耗，宝箱会晚开 | 15 ~ 60 的整数 |
| `farm_watch_chunk_sec` | `8` | 盯箱期每轮最多攒多少秒（不能挤占"每 15 秒查一次按钮"的节奏） | 0 ~ 13 的整数 |

- 配置在守护启动时读取，**改完要 `python tappo.py restart` 才生效**。
- 配置文件里有任何不认识的项或不合法的值时，守护**拒绝启动**并在日志里写明原因，`status` 也会指出来。
  这是故意的：想关掉攒字元却把键名写错时，带着默认值悄悄继续跑才是最坏的结果。

## 它对系统做了什么

这个工具对系统的全部改动就下面这些，`uninstall` 会把前两处还原，第三处删掉目录即可：

| # | 改动 | 具体内容 | 谁写入 | 谁移除 |
|---|---|---|---|---|
| 1 | **注册表的一个值** | `HKCU\Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers` 下新增值：`C:\Program Files\WuwaTappo\WuwaTappo.exe` = `RUNASINVOKER`。作用：Tappo 的程序清单要求管理员权限，这个标志让它按普通权限启动——这是调试端口能生效、守护能接管它的前提。只影响 Tappo 这一个程序 | `install` | `uninstall`（如果这个值里还带有你自己的其他兼容性设置，只摘掉 `RUNASINVOKER`，其余保留） |
| 2 | **一个计划任务** | 名为 `WuwaTappoAutoChest`：当前用户登录时，以普通权限运行 `pythonw.exe <本目录>\tappo_autochest.py`，工作目录是本目录；不限运行时长；失败后每 2 分钟重启、最多 3 次；已在运行时不重复启动 | `install` | `uninstall` |
| 3 | **本目录里的文件** | `tappo_autochest.log`（运行日志）、`tappo_watch_state.json`（开箱时刻）、`config.json`（可选配置）、`tappo_history.jsonl` + `tappo_items.json`（开箱记录和物品名称表；后者里还有一个随机的贡献者编号）、`tappo_bag.json`（最近一次的背包快照：每件收集物的类型、稀有度、件数）、`tappo_report.html`（战报网页，生成过才有）、`tappo_export.json`（去敏导出的汇总数字，跑过 `export` 才有）、`tappo_images/`（物品图片的本地缓存，跑过 `report` 才有）、`community.json`（自己指定社区服务器地址才建，可选）、`tappo_update.log`（跑过 update 才有）、`tappo_hang_dump.log`（守护卡死才有） | 守护 / `tappo.py` | 删除整个目录 |

除此之外它还会**启动和结束一些进程**，范围仅限于：

- 启动：守护自己、WuwaTappo。
- 结束：本工具自己的守护；不带调试端口的 WuwaTappo（关掉后立刻用正确方式重开）；卡死并占着调试端口的旧更新安装器。
- `update` 命令（你主动运行、点过 UAC 的那一步）：结束 WuwaTappo 和更新安装器、运行已经下载好的官方安装包。

启动 Tappo 时用到一个环境变量 `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=9223`，
它**只存在于启动 Tappo 的那个 PowerShell 进程里**，随进程传给 Tappo，不写进系统或用户的环境变量。

**只读取、不写入**的东西：Tappo 自己的卸载登记（用来找安装位置）、更新安装器的日志
（`%TEMP%\WuwaTappoInstaller\installer-shell-debug.log`）、进程列表、计划任务定义；
另外为了记下开箱内容，会读页面的奖励弹窗、读页面 localStorage 里的资源服务器地址（一个网址），
并在点击宝箱前后的几秒钟内打开调试连接的 Network 域，只为看页面自己发出的那条开箱请求的响应、
以及它紧接着刷新背包的那条请求的响应（都是取回页面自己收到的正文，不替页面发请求）。

**网络**：守护只连接本机的 `127.0.0.1:9223` / `[::1]:9223`（桌宠的调试端口），**从不连别的地址、不上报任何数据**
——字元入账是 Tappo 自己完成的。唯一的例外是取名：记下物品后，会让桌宠页面去它自己的资源服务器读一份
公开的静态词典（`dict_host.json` → `zh.json`，页面启动时本来就读它），不带账号信息。
生成战报、`export`、`merge_stats.py` 都只读写本目录里的文件，**不联网**（`report` 命令里取物品图片的那一步除外，见下）。

**会连外部服务器的只有三条命令，而且只在你运行它们的时候**：`submit` 把去敏导出的汇总数字发到社区服务器，
`community` 从那里下载总概率（地址见[社区总概率](#社区总概率)）；`report` 把战报要用的物品图片从官方图片服务器
各取一次，存进本目录的 `tappo_images/`（取之前会说明取几张、从哪台服务器；`--no-download` 可以不取）。
连接走系统的代理设置（取图片可以加 `--direct` 直连），不跟随重定向。数据要不要发出去，由你自己决定。

**它不会做的事**：

- 不需要管理员权限（`update` 那一步除外），不申请、不提权
- 不安装任何 pip 包，不往 Python 的 `site-packages` 或系统任何目录写文件
- 不注册服务、驱动、防火墙规则、开机启动项（`Run` 键）、系统级或用户级环境变量
- 不修改 Tappo 的程序文件，不读写 Tappo 的数据，不碰游戏客户端和游戏文件
- 不模拟键盘鼠标，不占用前台窗口

> **关于调试端口的安全提示**：`9223` 只监听本机回环地址，局域网访问不到。但本机上的任何程序
> （包括同一台电脑上的其他用户账户）都可以通过它操作 Tappo 页面，而页面里带着你的登录态。
> 在多人共用的电脑上使用时请留意这一点。

## Tappo 官方更新时怎么办

**更新卡住时：双击 `更新Tappo.bat`（或 `python tappo.py update`），弹出的 UAC 点「是」，等它自己跑完。**

### 为什么会卡

Tappo 的程序清单要求管理员权限，而本工具为了拿到调试端口，用兼容性标志让它以**普通权限**运行
（见上表第 1 项）。于是它自己拉起的更新安装器也是普通权限，**写不了 `C:\Program Files`**。
v1.0.6 起安装器窗口会显示「无法替换应用文件，文件可能仍被其他程序占用……请退出 WuwaTappo 后点击重试安装」——
这条提示是错的，真实原因在 `%TEMP%\WuwaTappoInstaller\installer-shell-debug.log`
（`拒绝访问。 (os error 5)` / `INSTALL_FILE_REPLACE_FAILED`）。所以下面这些都没用：点「重试安装」、
`卸载开机自启.bat`、`重启守护.bat`。

用管理员权限装又能装上，但安装器装完会把 Tappo 以管理员身份重新拉起来，守护既连不上也关不掉它。
所以 `update` 一次做完，只需点一次 UAC：

1. 停掉守护，免得它在安装中途把 Tappo 拉起来抢文件
2. 以管理员权限：关掉 Tappo 和卡住的安装器 → 用官方同样的参数静默安装已下载好的安装包
   （`/P /UPDATE /OTAEXE=… /ARGS`）→ 关掉安装器重新拉起的**管理员权限 Tappo**
3. 重启守护，由它把新版 Tappo 以正确方式（普通权限 + 调试端口）拉起来

### 几个别踩的坑

- **装完后 Tappo 在、守护却没反应**：这是安装器以管理员身份拉起的实例。运行 `python tappo.py update` 即可——
  它认得已经装好的版本，只做关闭和重启。`重启守护.bat` 解决不了，它同样没有管理员权限。
- UAC 点了「否」：再跑一次就行。
- 更新窗口还开着、显示"正在安装"时**先等它**：安装器在干活时守护会主动让路，装完自己恢复。
  只有它卡住不动（日志停在失败状态）才需要 `update`。

### 守护这边不用你操作

- 检测到更新安装器正在运行：主动让路，不抢着启动 Tappo
- 安装器没权限卡死：日志里直接写明真实原因，并提示用 `更新Tappo.bat`
- 卡死的旧安装器占着调试端口：拉起 Tappo 前先把它关掉
- 卡死超过 10 分钟：守护把当前版本的 Tappo 拉回来继续开箱

### 更新完成之后

Tappo 更新可能改动前端（宝箱按钮的选择器、字元计数接口的名字）。在目录里跑一遍：

```text
python tools/scan_bundle.py
```

它会拉取新版页面引用的全部 JS，核对守护依赖的 8 个选择器 / 字段、以及战报依赖的 10 个名字（奖励弹窗的结构、
开箱接口地址和返回的字段、词典的位置）是否还在，并统计反自动化检测相关的关键字，
最后给出结论（只读，不改任何东西）。结论是"都在"就可以继续用：缺了守护依赖的，守护需要适配；缺了战报依赖的，
只是战报会记成"没认出"，开箱不受影响。
反检测关键字里 `devtools` 的命中来自 Vue i18n 的开发钩子和一个构建开关（`is_devtools_hotkeys_build`），
不是检测逻辑；需要留意的是 `isTrusted`、`webdriver` 这类出现非零计数。

## 排障

**拿不准就先运行 `python tappo.py status`**，它会列出发现的问题和对应的命令。下面是常见情况：

| 现象 | 原因 | 处理 |
|---|---|---|
| 日志反复出现「暂无就绪宝箱」或「静默巡检」 | 正常状态（30 分钟冷却中） | 不用处理 |
| 「已掉登录」 | 令牌过期（约 3 天一次），属正常 | 在桌宠上重新登录一次。守护 15 秒内自动恢复 |
| 「点击未生效，N 秒后重试」 | 网络超时（Tappo 自己的日志里是 `chests/open timeout`） | 守护会自动重试，不用处理 |
| 「已有守护实例在运行，本实例直接退出」 | 单实例保护生效 | 不用处理 |
| 「启动脚本失败……RUNASINVOKER compatibility flag is not set」 | 兼容性标志丢了（例如手动清过注册表） | `python tappo.py install` |
| 「无法接管：当前 Tappo 实例是管理员权限」 | 更新安装器以管理员身份拉起了 Tappo | `python tappo.py update` |
| 「Tappo 在运行但调试端口不通」且过一会儿桌宠闪了一下 | 你手动开了 Tappo，守护正在关掉它重新拉起 | 正常，不用处理；以后让守护来开 |
| 日志长时间不更新、`status` 说守护没在运行 | 守护被结束了 | `python tappo.py start`（或双击 `重启守护.bat`） |
| `status` 说任务指向别的目录 | 目录搬家/改名了 | `python tappo.py install` |
| 战报里某一天只有数量、是浅灰色 | 那天还没有记录功能（1.1.0 之前） | 不用处理，之后的日子都有内容 |
| 战报里写「开了，但没认出内容」或图例里的「开了但没认出」 | Tappo 更新后弹窗结构或接口字段变了 | `python tools/scan_bundle.py` 看缺了什么；开箱不受影响 |
| 战报的「爆率统计」写着样本还少 | 认出内容的开箱还不到 200 箱，区间很宽 | 不用处理，记录多了区间自己会收窄 |
| 战报里没有「爆率统计」这一节 | 守护还是 1.2.0 之前启动的，或者还没生成过战报 | `python tappo.py restart`，再双击 `查看战报.bat` |
| 战报的「收集与合成」只有一句提示 | 守护还是 1.3.0 之前启动的，或者升级后还没开过箱 | `python tappo.py restart`，开过一箱之后再 `查看战报.bat` |
| 「收集与合成」里的数字是旧的 | 快照停在上一箱开完那一刻；你自己合成过或刚得到新东西 | 等下一箱开完自动更新（想立刻看就在游戏里合成后开一箱） |
| `submit` / `community` 说「还没有配置社区服务器的地址」 | 用的是 1.3.0 或更早的版本（那时内置地址是空的），本目录也没有 `community.json` | 升级到 1.4.0 或更新；或者按[社区总概率](#社区总概率)建 `community.json`，或用 `--to 地址` 指定 |
| `submit` 说「要提交的数据没通过本地校验」 | 导出内容和约定对不上（记录文件被改坏过，或工具版本混用） | 什么都没发。先跑 `python tappo.py export` 看报什么，仍不对就提 Issue |
| `submit` 说「服务器拒收（HTTP 400：…）」 | 服务器那边校验没过（本地校验和它是一套规则，正常不会发生） | 把那句话和 `python tappo.py export --stdout` 的输出发个 Issue |
| `submit` / `community` 说「连不上服务器」 | 网络 / 代理问题；或者服务器停了（社区服务器是每月额度有限的体验版，额度用完或环境到期就会停，过一阵再试） | 浏览器直接打开那个地址试试；`--to` 换地址 |
| 「服务器返回 404」或「服务器的回复看不懂」 | 地址指到了别的东西（填错、填了旧域名），或者那一台的服务端是别的版本 | 核对地址；部署见 [server/tappo-odds/README.md](server/tappo-odds/README.md) |
| `python tappo.py export` 说物品表写不进去 | 目录只读，或被别的程序占着 | 贡献者编号存不下来就没法导出；处理好后重试 |
| `report` 卡在「取图片」很久，或者说「有 N 张没取到」 | 官方图片服务器连不上，或者走了很慢的代理 | 战报照常生成，没取到的图用网上的地址，下次运行会再试；代理慢就加 `--direct` |
| `community --save-image` / 快照工具说「取图片失败」 | 那一台服务端还是 1.4.0 或更早的版本，没有出图片 | 按 server README 更新服务端；或先不用这个参数 |
| `submit` 问「游戏 UID」 | 这是可选的 UID 记号（见[社区总概率](#社区总概率)） | 不想带就直接回车 |
| `tools/merge_stats.py` 拒收了某份文件 | 结构和约定不一致：被改过、不是本工具导出的、版本不兼容 | 看它打印的原因；让对方用 `python tappo.py export` 重新导出 |
| `status` 说 `config.json` 有误 | 配置写错，守护拒绝启动 | 按提示改好，`python tappo.py config` 可直接看到每一项，然后 `restart` |
| 想知道某次失败的真正原因 | — | 打开 `%LOCALAPPDATA%\com.kuro.wuwatappo.cn\logs\Wuwa Tappo.log`（**时间是 UTC**，要 +8 小时），搜 `chests/open`：`network_error=timeout` 是网络问题，`code=10002` 是令牌过期 |
| 完全重置 | — | `卸载开机自启.bat`，再 `安装开机自启.bat` |

**在任务管理器里结束 `pythonw.exe` 之前先看路径**：命令行里带 `tappo_autochest.py` 的才是本守护
（内存十几 MB，结束它宝箱就不自动开了）。别的 `pythonw.exe` 可能是你电脑上其他软件的后台，不要顺手结束。
命令行一栏是空的通常是权限更高的进程，那不是守护。

## 常见问题

**会被封号吗？**
自动开箱等同于挂机点击。自动攒字元不是官方认可的获取方式，存在理论风险，见 [风险与免责声明](#风险与免责声明)。
我没有遇到过问题，但无法替你保证。介意就 `python tappo.py config set farm_enable false`。

**为什么不做成双击就能用的 exe？**
那样要么引入打包工具和几十 MB 的体积，要么容易被杀毒软件误报。现在的形态是"几个能直接读的脚本 + 一个统一入口"，
所有行为一目了然，也便于在 Tappo 更新后马上修。代价是需要装 Python。

**电脑锁屏 / 在玩游戏时能用吗？**
能。它不占用前台，不模拟键鼠，只在后台和本机的 Tappo 页面通信。

**能开多少箱？**
上限是左右各 48 箱/天（共 96）。`python tappo.py stats 7` 可以看每天的实际情况，`查看战报.bat` 能看每天开了什么。

**关了电脑还会计时吗？**
不会。它是按"上次开箱时刻 + 30 分钟"本地排程的，关机期间的箱子不补。

**导出的文件会不会泄露我的账号？**
不会。`tappo_export.json` 里只有十几个整数、导出日期（到天）和一个随机编号：没有账号和昵称、没有设备信息、
没有时间戳、没有任何一件物品的名字。自动测试里有一条专门盯着这一点：导出里除了那三个说明性的字符串
（工具名、日期、编号）之外出现别的字符串、小数、列表，或者任何物品的键和名字，测试就失败。
文件很短，导出后自己打开看一遍最踏实。要不要把它发出去，完全由你决定。

**「提交爆率数据」会不会泄露我的什么？**
文件里只有上面说的那些汇总数字。但联网本身会让服务器看到你当前的 **IP 地址和提交时间**——任何上传都免不了这一条，
所以 `submit` 会先把要发的 JSON 原样摆出来、把这一点写明白，等你确认才发；回 `n` 就什么都不发。
贡献者编号是个随机数，不含账号信息，服务器靠它认出"同一个人的再次提交"，只留最新的一份。
**提交之后尽量别换编号**：换了之后服务器会把新旧两份当成两个人，旧的那份得让维护者删掉。
不想发就不发：Issue + `merge_stats.py` 那条路一直在。详见[社区总概率](#社区总概率)。

**UID 记号会不会暴露我的游戏 UID？**
记号只有 UID 的首两位和末三位，中间至少藏 3 位；完整的 UID 不保存、不发送、不显示（输入时也不回显）。
单凭记号认不出一个人，但它会出现在公开的贡献者名单里——所以它是可选的，直接回车就是不带。

**看战报还会去官方服务器拉图片吗？**
第一次会：`report` 把用到的图片各取一次存进 `tappo_images/`。之后战报里的图片都读本地文件，不再联网。
守护每次开箱后刷新战报时也只用本地已有的文件，从不下载。

**「收集与合成」里的次数准吗？**
规则照搬游戏里的「合成」页（同类型同稀有度、10 件升阶 / 5 件平阶、每件留一件），算的是"按现在的背包最多能合成几次"。
两种合成用的是同一批材料，次数不能相加；该类型里稀有度最高的一档不能升阶，而本工具看不到图鉴，
所以每一档都按能升阶算了。快照停在上一箱开完那一刻，见[收集与合成](#收集与合成)。

**为什么我的爆率和别人的不一样？**
多半是样本少。不到几百箱，比例的波动本来就大，先看置信区间重不重叠；其次是记录时间不同
（掉率可能随版本或活动变化，按月份的表能看出来）。左箱和右箱如果差得很远，也值得留意。

**换电脑 / 多台电脑怎么办？**
每台电脑各自安装一份即可，互不影响。但同一个账号同时只能登录一台——请在要用的那台桌宠上登录。

**怎么彻底删掉？**
`卸载开机自启.bat`（还原注册表值、删除计划任务、停止守护），然后把整个目录删掉。
Tappo 本身、它的数据、你的字元都不受影响；之后手动启动 Tappo 会恢复官方的启动方式（每次弹 UAC）。

## 项目结构

```text
.
├── tappo.py                 统一命令行入口：安装 / 卸载 / 启停 / 体检 / 日志 / 统计 / 战报 / 导出 / 提交 / 配置 / 更新
├── tappo.bat                给双击用的 .bat 调用的分发器（负责找到 Python）
├── tappo_autochest.py       守护本体：开箱、攒字元、排程、失败处理、看门狗
├── rewards.py               开箱奖励：读出"这一箱开了什么"、顺手记下背包快照、查物品中文名、写本地记录
├── report.py                开箱战报：把记录汇成一张离线网页（含爆率统计、收集与合成）
├── odds.py                  爆率统计：占比和置信区间、去敏导出、合并多份导出时的校验
├── community.py             社区总概率的客户端：提交去敏导出、取回大家的汇总和那张图片（会联网的两个模块之一）
├── images.py                物品图片的本地缓存：只有 report 命令会下载，守护刷新战报时只读（会联网的两个模块之一）
├── cdp.py                   Chrome DevTools 协议客户端（含一个约 150 行的标准库 WebSocket 实现）
├── 安装开机自启.bat 等 9 个  双击即用的入口，见上面的表格
├── scripts/                 对系统做实际操作的 PowerShell 脚本
│   ├── common.ps1             公共函数：找 Python、找 Tappo、找/停守护
│   ├── daemon.ps1             守护与开机自启任务的管理（register / start / stop / restart / remove）
│   ├── start_tappo.ps1        带调试端口启动 Tappo（守护调用；会先检查兼容性标志）
│   ├── apply_update.ps1       官方更新修复（非提权部分）
│   └── apply_update_elevated.ps1  官方更新修复（提权部分，由上一个脚本拉起）
├── server/tappo-odds/       社区总概率的服务端：腾讯云开发 CloudBase 上的一枚云函数（不在本机运行）
│   ├── rules.js               校验与合并的规则，和 odds.py 一一对应（有对拍测试）
│   ├── index.js               HTTP 接口和数据库存取（新旧两种网关的入口格式都认）
│   ├── badge.js               把汇总画成一张 SVG 图片（纯函数）
│   ├── schema.sql             建表语句：数据放在环境里 PostgreSQL 的一张表，带行级安全
│   └── test/                  本地测试、对拍脚本、本机试运行用的小服务器
├── cloudbase/migrations/     用 CloudBase 工具建表时留下的记录（内容和 schema.sql 一致），换个环境部署时工具靠它对账
├── tools/
│   ├── scan_bundle.py       Tappo 更新后的前端兼容性扫描（只读）
│   ├── merge_stats.py       把大家导出的爆率统计合起来算总概率（只读输入文件）
│   └── community_snapshot.py 把社区总概率存成快照（图片 + 数字 + 说明页），放进仓库给人看
├── .github/ISSUE_TEMPLATE/ 提交爆率数据用的 Issue 模板
├── .github/workflows/       社区总概率的每日快照（默认只认手动触发）
├── tests/                   自动测试，`python tests/run_all.py`
└── docs/
    └── development.md       原理细节、开发约定、测试说明
```

运行后目录里还会多出日志、`tappo_watch_state.json`、开箱记录（`tappo_history.jsonl`、`tappo_items.json`）、
背包快照（`tappo_bag.json`）、物品图片缓存（`tappo_images/`）、可选的 `config.json` / `community.json`、
战报网页和去敏导出（`tappo_export.json`），这些都已在 `.gitignore` 里。

## 开发与测试

```text
python tests/run_all.py
```

七个测试文件，全部不需要连真实的 Tappo：

| 文件 | 覆盖内容 |
|---|---|
| `tests/test_cdp.py` | WebSocket 客户端：帧编解码向量、握手、超时后连接不作废、分片重组、回应 ping、Closing 握手、事件缓冲。机器上如果装有第三方库 `websockets`，会多跑一项拿它当服务端的严格对照测试 |
| `tests/test_report.py` | 开箱奖励：接口响应和弹窗字段的整理、物品中文名的拼法、本地记录文件、背包快照的解析 / 存取、战报网页的内容与转义（含收集与合成那一节） |
| `tests/test_odds.py` | 爆率统计：置信区间（和独立算法逐个端点对照）、已知分布的抽样核对、导出文件里到底有什么、可选的 UID 记号、带记号的名单、合并时的去重和拒收、合并工具的命令行 |
| `tests/test_images.py` | 物品图片缓存：哪些地址肯取、缓存文件名、只收位图、取图时的请求、补齐缓存的流程、战报怎么用本地文件、`report` 的说明文字、守护那条路从不下载。只连本机回环地址上自己起的假服务器 |
| `tests/test_failure_policy.py` | 守护的失败处理（掉登录 / 重登 / 网络超时 / 连接异常 / 入账停滞）、开箱记录与背包快照（存不上也不影响开箱）、配置校验、单实例锁、拉起失败的日志 |
| `tests/test_server.py` | 社区总概率的两端：服务端的本地测试、和 Python 逐份对拍（含 800 份随机改坏的）、UID 记号与名单、客户端的各种出错、服务器出的图片（只认"素" SVG）、在本机回环地址上真的走一遍 `submit` → 服务器 → `community` 和快照工具 |
| `tests/test_scripts.py` | 脚本与命令行的沙箱测试：用临时的任务名、临时注册表键和临时目录把"安装 → 启停 → 配置 → 战报 → 导出 → 卸载"真的跑一遍，并核对真实的任务和标志全程没被碰过 |

`test_server.py` 里连服务端的那几项需要机器上有 Node.js（服务端的运行时）；没装会跳过它们，其余照常。
它只连 `127.0.0.1` 上测试自己起的临时服务，不连外网。

架构、约定、Tappo 更新后的适配流程见 [docs/development.md](docs/development.md)。

## English

Unofficial automation for **WuwaTappo** (Kuro Games' Wuthering Waves desktop pet, CN version): opens both
treasure chests the moment their 30-minute cooldown ends and tops up the "字元" currency when it runs low,
so chests keep opening while you are away (96/day measured, the theoretical maximum).
It also logs what every chest gave and turns that into an offline **loot report** web page, with
**drop-rate statistics** per rarity (share, 95% confidence interval) and a **collection / synthesis** panel
(how many collectibles you own and how many more upgrades the in-game fusion rules allow, from a local bag snapshot).
`python tappo.py export` produces a de-identified file of aggregate counts only (no account, no timestamps, no item names);
`tools/merge_stats.py` combines such files offline, and `python tappo.py submit` / `community` do the same through an
optional community server (code in `server/tappo-odds`, a Tencent CloudBase function backed by a PostgreSQL table;
the address of the deployed instance is in `community.py`). The server also renders the combined numbers as an
embeddable SVG badge (`…/tappo-odds/badge.svg`), and `tools/community_snapshot.py` stores a snapshot of it in a Git repository.
Submitting may carry an **optional UID hint** (first two + last three digits of the game UID, typed by the user, never stored in full).

- Windows 10/11 + Python 3.8+, **no third-party packages**
- One entry point: `python tappo.py install|uninstall|start|stop|restart|status|log|stats|report|export|submit|community|config|update|run`
  (plus double-click `.bat` wrappers with Chinese file names)
- Touches the system in exactly two places — one `HKCU` compatibility-flag value and one scheduled task —
  both reverted by `uninstall`. No admin rights needed (one UAC prompt only in the optional update fixer).
  The daemon talks only to `127.0.0.1:9223`, the pet's own DevTools port, simulates no keyboard/mouse input,
  and never contacts any other host. Only commands you run yourself use the network: `submit`, `community`,
  and the one-time item-image fetch of `report` (cached in `tappo_images/`, so the loot report works offline afterwards).
- **Use at your own risk.** The currency top-up calls the pet page's own click counter; it is not an
  officially sanctioned way to earn currency. Disable it with `python tappo.py config set farm_enable false`.
- Documentation is in Chinese (the app itself is Chinese-only).

## 许可证

[MIT](LICENSE)。WuwaTappo、《鸣潮》及相关名称归库洛游戏所有；本仓库不包含任何来自官方应用的文件。
