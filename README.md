# 鸣潮 Tappo 自动开宝箱（WuwaTappo AutoChest）

WuwaTappo（鸣潮 Tappo 桌宠）左右各有一个宝箱，每个 30 分钟冷却一次，开启消耗 **1000 字元**。
字元来自桌宠的"鼓掌"计数：你敲一下键盘或点一下鼠标，桌宠拍一次手，计数加一，攒够一定数量由官方入账。
不在电脑前，宝箱就只能空转——这个工具让它一到冷却就自动开启，字元不够时自动补上：开机登录即运行，
装好不用管，实测稳定 **96 箱/天**（左右各 48 箱）。

![鸣潮 Tappo 宝箱 · 社区爆率](community/badge.svg)

> **非官方的粉丝工具，与库洛游戏没有任何关系。** 它会调用桌宠页面里的计数接口来攒字元，
> 这不是官方认可的获取方式——使用前请读一遍 [风险与免责声明](#风险与免责声明)。
> 只想要"自动开箱、字元靠自己打字"的话，一条命令就能关掉攒字元。

- **零第三方依赖**：Windows + Python 就行，不用 `pip install`
- **对系统只改两处**（一条注册表值、一个计划任务），`uninstall` 全部还原，[明细](#它对系统做了什么)
- **不模拟键鼠、不改游戏文件**；守护从不联网，也不上报任何数据
- 每开一箱都记下开了什么：一张[战报网页](#开箱战报)，带[爆率统计](#爆率统计)和[收集与合成](#收集与合成)
- [社区总概率](#社区总概率)：把自己的去敏汇总交上去，和大家的合在一起看

更细的说明在 `docs/` 里：[功能详解](docs/features.md) · [系统改动与官方更新](docs/system.md) ·
[排障与常见问题](docs/troubleshooting.md) · [开发文档](docs/development.md)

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
3. 把本仓库下载或 `git clone` 到一个以后不来回挪动的本地目录。路径里有中文、空格都没问题——
   所有脚本都按自己所在位置推导路径。
4. 双击 **`安装开机自启.bat`**（或运行 `python tappo.py install`）。它会依次做四件事并打印结果：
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

- **关掉桌宠 → 守护跟着退出**，不会把宠物复活。发现宝箱没在自动开了，`python tappo.py status` 会告诉你原因，
  双击 `重启守护.bat` 即可。
- **别自己手动打开 Tappo**：那样启动的桌宠不带调试端口，守护连不上，会把它关掉重新拉起。让守护来开就好。
- **电脑睡眠或关机**：这段时间不开箱，醒来后按存盘的节奏继续，错过的箱子不补。
- **登录令牌约 3 天过期一次**：日志出现「已掉登录」，在桌宠上登录一次即可，守护 15 秒内自动恢复。
- **目录搬家或改名之后**要重新运行一次 `安装开机自启.bat`（计划任务里记的是绝对路径）。

## 开箱战报

双击 **`查看战报.bat`**（或运行 `python tappo.py report`），浏览器会打开一张离线网页 `tappo_report.html`：
最近 30 天每天开了几箱、爆率统计、收集与合成、每天开了什么、开出过的每一件收集物、最近的开箱时间线。

- 这是一张**离线网页**：不起服务器、不加载任何第三方脚本。战报文件生成过一次之后，**守护每次开箱都会自动更新它**。
- 物品图片会从官方资源服务器**各取一次**，存进本目录的 `tappo_images/`，之后看战报不再联网。
  这是 `report` 命令里唯一会联网的一步：取之前会说明取几张、从哪台服务器；`--no-download` 可以不取，
  走代理很慢的话加 `--direct` 直连。
- 记录是守护"顺手"记的，任何一步出问题都只是把那一箱记成"没认出"，**开箱本身不受影响**。

数据从哪来、口径、相关文件：[功能详解 · 开箱战报](docs/features.md#开箱战报)。

## 爆率统计

战报里有一节**爆率统计**：金 / 紫 / 蓝 / 绿各占多少，按类型和左右箱再拆一次。`python tappo.py export`
在命令行里看同样的数字，并写出一份去敏导出 `tappo_export.json`。

- 只统计**认出了内容**的开箱；占比后面跟的是 **95% 置信区间**——样本越少区间越宽，不到 200 箱时页面会提醒"样本还少"。
- 导出里**只有汇总后的整数**、导出日期（只到天）和一个随机的贡献者编号：没有账号、昵称、设备信息、时间戳，
  也没有任何一件物品的名字。
- **一个人一天最多 96 箱**，靠自己得不到靠得住的数字——所以可以把大家的合起来算：[社区总概率](#社区总概率)，
  或者用 `tools/merge_stats.py` 在本机合并。

口径、导出文件的每个字段、合并的规则：[功能详解 · 爆率统计](docs/features.md#爆率统计)。

## 收集与合成

战报里还有一节**收集与合成**：守护每次开箱后顺手记下页面自己刷新的背包列表（`tappo_bag.json`），战报据此显示
已收集多少种、共多少件，以及按游戏里的合成规则（同类型同稀有度，10 件升阶 / 5 件平阶，每件留一件）最多还能合成几次。

快照**只留在本机**：它是你整个背包的清单，不进导出，`submit` 也不发送它。数字怎么算的：[功能详解 · 收集与合成](docs/features.md#收集与合成)。

## 社区总概率

把上一节的导出交到一个社区服务器，它按同样的规则校验、去重、合并，任何人都能看到合在一起的总概率。页面最上面那张图就是它。

```text
python tappo.py submit --dry-run     只看会发出什么，不发
python tappo.py submit               提交：先摆出要发的全部内容，回车确认后才发；会先问一句要不要带 UID 记号
python tappo.py community            看大家的总概率和带 UID 记号的贡献者名单（只下载）
```

- **你会交出什么**：`export` 导出的那 11 个字段——汇总后的整数、导出日期和一个随机的贡献者编号。
  `submit` 发送前会把 JSON 原样打印出来；任何联网都会让服务器看到你当前的 IP 地址和提交时间。不想发就不发，功能一点不少。
- **UID 记号是可选的**：带上的是你游戏 UID 的**首两位 + 末三位**（显示成 `10****678`），只为了在公开的贡献者名单里认出自己。
  完整的 UID 不保存、不发送、不显示；直接回车就是不带。
- **数字真假无法验证**：谁都可以提交，看的时候请带着区间看。
- **图片和快照**：`…/tappo-odds/badge.svg` 是一张可以贴进 README / 帖子的实时图片；本仓库的 [`community/`](community/README.md)
  目录每天存一份快照（图片 + 数字 + 说明页），数字变了才更新。

服务器存什么、怎么自己部署一台、快照怎么用：[功能详解 · 社区总概率](docs/features.md#社区总概率)、
[server/tappo-odds/](server/tappo-odds/)。

## 配置

所有可调项都在目录下的 `config.json` 里，**没有这个文件时全部使用内置默认值**，所以不配置也完全能用。

```text
python tappo.py config                        查看每一项的当前值、来源和允许范围
python tappo.py config set farm_enable false  修改（这个例子 = 只自动开箱、不自动攒字元）
python tappo.py config unset farm_enable      删掉某一项，回到默认值
```

改完要 `python tappo.py restart` 才生效。文件里有不认识的项或不合法的值时，守护**拒绝启动**并在日志里写明原因——
这是故意的：想关掉攒字元却把键名写错时，带着默认值悄悄继续跑才是最坏的结果。

有哪些配置项、每一项的含义和允许范围：[功能详解 · 配置](docs/features.md#配置)。

## 它对系统做了什么

这个工具对系统的全部改动就下面这些，`uninstall` 会还原前两处，第三处删掉目录即可：

| # | 改动 | 谁写入 | 谁移除 |
|---|---|---|---|
| 1 | **注册表的一个值**：`HKCU\…\AppCompatFlags\Layers` 下给 `WuwaTappo.exe` 加 `RUNASINVOKER`——让它按普通权限启动，调试端口才会生效 | `install` | `uninstall` |
| 2 | **一个计划任务** `WuwaTappoAutoChest`：登录 Windows 时以普通权限运行 `pythonw.exe tappo_autochest.py` | `install` | `uninstall` |
| 3 | **本目录里的文件**：日志、开箱记录、物品表、背包快照、战报、图片缓存、可选的 `config.json` | 守护 / `tappo.py` | 删除整个目录 |

**网络**：守护只连接本机的 `127.0.0.1:9223`（桌宠的调试端口），**从不连别的地址、不上报任何数据**。
会连外部服务器的只有三条命令，而且只在你运行它们的时候：`submit` 把去敏汇总发到社区服务器，`community`
从那里下载总概率，`report` 把物品图片从官方图片服务器各取一次。连接走系统的代理设置，不跟随重定向。

**它不会做的事**：不需要管理员权限（`update` 那一步除外）；不安装 pip 包；不注册服务、驱动、防火墙规则、
开机启动项、环境变量；不修改 Tappo 的程序文件，不碰游戏客户端；不模拟键盘鼠标。

逐条明细、读写了哪些东西、关于调试端口的安全提示：[系统改动与官方更新](docs/system.md)。

## Tappo 官方更新时怎么办

**更新卡住时：双击 `更新Tappo.bat`（或 `python tappo.py update`），弹出的 UAC 点「是」，等它自己跑完。**
为什么会卡、哪几个坑别踩、更新完之后要核对什么：[系统改动与官方更新](docs/system.md#tappo-官方更新时怎么办)。

## 排障

**拿不准就先运行 `python tappo.py status`**，它会列出发现的问题和对应的命令。最常遇到的几种：

| 现象 | 处理 |
|---|---|
| 日志里反复出现「暂无就绪宝箱」「静默巡检」 | 正常状态（冷却中），不用处理 |
| 「已掉登录」 | 令牌约 3 天过期一次：在桌宠上重新登录，守护 15 秒内自动恢复 |
| 日志长时间不更新、`status` 说守护没在运行 | `python tappo.py start`（或双击 `重启守护.bat`） |
| `status` 说任务指向别的目录 | 目录搬家/改名了：`python tappo.py install` |

完整的对照表（战报、提交、服务器、配置……）：[排障与常见问题](docs/troubleshooting.md#排障)。

## 常见问题

**会被封号吗？** 自动开箱等同于挂机点击。自动攒字元不是官方认可的获取方式，存在理论风险，
见 [风险与免责声明](#风险与免责声明)。介意就 `python tappo.py config set farm_enable false`。

**导出的文件会不会泄露我的账号？** 不会：`tappo_export.json` 里只有十几个整数、导出日期（到天）和一个随机编号。

**能开多少箱？关了电脑还计时吗？** 上限是左右各 48 箱/天；关机期间的箱子不补。

**怎么彻底删掉？** `卸载开机自启.bat`，然后把整个目录删掉。Tappo 本身、它的数据、你的字元都不受影响。

更多（exe、代理、多台电脑、UID 记号……）：[排障与常见问题](docs/troubleshooting.md#常见问题)。

## 项目结构

```text
.
├── tappo.py                 统一命令行入口（安装 / 启停 / 体检 / 战报 / 导出 / 提交 / 配置 / 更新）
├── tappo_autochest.py       守护本体：开箱、攒字元、排程、失败处理、看门狗
├── rewards.py               读出"这一箱开了什么"，记下开箱记录和背包快照
├── report.py                开箱战报网页（含爆率统计、收集与合成）
├── odds.py                  爆率统计：占比、置信区间、去敏导出、合并时的校验
├── community.py             社区总概率的客户端（提交 / 查询 / 取图片）
├── images.py                物品图片的本地缓存
├── cdp.py                   Chrome DevTools 协议客户端（标准库实现）
├── 安装开机自启.bat 等 9 个  双击即用的入口
├── scripts/                 对系统做实际操作的 PowerShell 脚本
├── server/tappo-odds/       社区总概率的服务端（云函数，不在本机运行）
├── tools/                   merge_stats.py（本机合并）、community_snapshot.py（快照）、scan_bundle.py（前端兼容性扫描）
├── community/               社区总概率的每日快照（自动生成）
├── tests/                   自动测试
└── docs/                    功能详解、系统改动与官方更新、排障与常见问题、开发文档
```

工作原理一句话：桌宠界面是一个 WebView2 页面，守护通过本机调试端口读取页面状态、在宝箱就绪时触发按钮自己的
点击逻辑——和手动点击走的是同一条应用内链路。细节见 [docs/development.md](docs/development.md)。

## 开发与测试

```text
python tests/run_all.py
```

七个测试文件，全部不需要连真实的 Tappo（服务端那几项需要机器上有 Node.js，没装会跳过）：
`test_cdp.py`（协议客户端）、`test_report.py`（开箱奖励与战报）、`test_odds.py`（爆率统计与合并）、
`test_images.py`（图片缓存）、`test_failure_policy.py`（守护的失败处理）、`test_server.py`（社区总概率的两端）、
`test_scripts.py`（把"安装 → 启停 → 配置 → 导出 → 卸载"在沙箱里真的跑一遍）。

架构、约定、Tappo 更新后的适配流程见 [docs/development.md](docs/development.md)。

## English

Unofficial automation for **WuwaTappo** (Kuro Games' Wuthering Waves desktop pet, CN version): opens both
treasure chests the moment their 30-minute cooldown ends and tops up the "字元" currency when it runs low
(96 chests/day measured, the theoretical maximum). Every chest is logged and turned into an offline **loot report**
with **drop-rate statistics** (share and 95% confidence interval per rarity) and a **collection / synthesis** panel.
`python tappo.py export` produces a de-identified file of aggregate counts only; `submit` / `community` share it
through an optional community server (code in `server/tappo-odds`), which also renders the badge shown at the top.

- Windows 10/11 + Python 3.8+, **no third-party packages**; one entry point, `python tappo.py` (plus `.bat` wrappers)
- Touches the system in exactly two places — one `HKCU` compatibility-flag value and one scheduled task —
  both reverted by `uninstall`. The daemon talks only to the pet's own DevTools port on `127.0.0.1`, simulates no input
  and never contacts any other host; only commands you run yourself use the network.
- **Use at your own risk.** The currency top-up calls the pet page's own click counter and is not an officially
  sanctioned way to earn currency. Disable it with `python tappo.py config set farm_enable false`.
- Documentation is in Chinese (the app itself is Chinese-only).

## 许可证

[MIT](LICENSE)。WuwaTappo、《鸣潮》及相关名称归库洛游戏所有；本仓库不包含任何来自官方应用的文件。
