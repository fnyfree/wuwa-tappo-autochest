# tappo-odds ——「社区总概率」的服务端

一枚跑在腾讯云开发 CloudBase 上的云函数，给 [wuwa-tappo-autochest](../../README.md#社区总概率) 的
`python tappo.py submit` / `community` 当后端。服务端只有三个源码文件（`index.js`、`rules.js`、`badge.js`，五百行上下），
数据放在同一个环境 PostgreSQL 的一张表里，不依赖云开发以外的任何东西，想换别的平台照着下面的协议自己实现也不难。

**现在的实例**：<https://exclusive-walrus-d6ew42fe4d659ab-1252942714.ap-shanghai.app.tcloudbase.com/tappo-odds>
（2026-12-07 部署在一个体验版环境上，额度的账算在下面「额度与费用」里）。

## 接口

路径 `/tappo-odds`（图片在它下面的 `/badge.svg`），请求和回复都是 JSON：

| 方法 | 说明 |
|---|---|
| `GET` | 大家合在一起的总概率：`{"ok": true, "merged": {…}}`。带请求头 `x-tappo-members: 1` 的新版客户端，`merged` 里另附 `members`：带 UID 记号的贡献者名单 `[{uid_hint, recorded}]`（箱数多的在前，最多 2000 位）。老客户端的校验只认原来那几个键，所以默认不给 |
| `GET` `/badge.svg` | 同一份汇总画成的一张图片（SVG，720 像素宽）：`200`，`Content-Type: image/svg+xml`，`Cache-Control: public, max-age=600`。函数自己十分钟才重画一次（结果只留在活着的实例里）；别的请求方法回 `405`。图上只有数字，不出现任何记号 |
| `POST` | 提交一份去敏导出，正文就是 `tappo_export.json` 的内容。合格 → `{"ok": true, "stored": true 或 false, "merged": {…}}`（`stored` 为 `false` 表示服务器上已有这个人更新的一份，这一份没覆盖）；校验不过 → `400 {"ok": false, "reason": "…"}`；正文超过 64 KB → `413` |
| `DELETE` | 管理用：`/tappo-odds?contributor=<16 位编号>`，删掉某一位的数据。请求头 `x-admin-key` 必须等于环境变量 `ADMIN_KEY`，否则 `403`；没设这个环境变量时永远是 `403` |
| 其它方法 | `405`；`OPTIONS` → `204` |

`merged` 的结构同 `tools/merge_stats.py` 的合并结果：
`contributors / total / unidentified / rarity / type / side / new / duplicate / month`（可带 `members`）。客户端收到后先过 `odds.check_merged()`，
结构不对就不显示。

云开发有两代网关，交给函数的东西不一样，这个函数两种都认（`index.js` 的 `requestOf`）：

- **旧版 HTTP 访问服务**：`event = { httpMethod, headers, queryStringParameters, body, isBase64Encoded }`。
- **新版 HTTP 网关**（云函数 V2 的环境，现在新开通的都是）：JSON 正文**解析好后直接当 `event`**（不是 JSON 的给原始字符串，
  空正文给 `{}`；JSON 本身不合法时网关自己就回 `400`，到不了函数）；方法、地址、请求头在第二个参数
  `context.httpContext = { httpMethod, url, headers }` 里，请求头名都是小写，查询参数要从 `url` 里取。

两种网关的返回写法一样：`{ statusCode, headers, body }`。

## 规则

`rules.js` 是工具里 `odds.py` 那部分的 JS 版，一一对应——`tests/test_server.py` 会让 Python 和 JS 对同一批数据
（合格的 + 逐类改坏的 + 八百多份随机改坏的）各算一遍，逐份比对收 / 拒、原因、规范化后的内容、合并结果和名单。

1. **校验**（`checkExport`）：顶层键必须包含约定的 11 个，此外只允许可选的 `uid_hint`（恰好 5 个 ASCII 数字，别的写法都拒收）；
   各块只认约定的键和非负整数；每一块的箱数合计必须等于 `recorded`；
   新增 + 重复不能超过 `recorded`；导出日期不早于 2026-12-07、不在未来（留两天给时区和时钟不准）；
   箱数不超过一百万，也不能超过物理上限（每天 96 箱 × 从 2026-12-07 到导出那天的天数——接口是匿名的，
   这一条挡住"一天开出一万箱"那种编出来的数据）；月份不早于 2026-12、不晚于导出当月（`unknown` 除外）。
   不合格时拒收并把原因告诉提交的人。原因里只说哪一块不对，不回显文件里的内容。
   `uid_hint` 是提交的人自己选择带上的"UID 记号"（游戏 UID 的首两位 + 末三位），只给 `members` 名单用：完整的 UID 服务器见不到。
   它**不参与去重**——5 位数字会撞，两个人记号一样各算一位；去重始终靠 `contributor`。
2. **去重**：每个 `contributor` 只留最新的一份（按导出日期、再按箱数）；再提交就整份覆盖上一次的。
   所以一个人某次没带记号，名单里就不再有他。
3. **合并**：每次请求把表里的行全读出来（每批 200 行），逐项相加。几百位贡献者也就几次读，所以合并结果不做缓存；
   只有图片十分钟重画一次（引用它的人可能很多）。

和 Python 那边仅有的差别在 JSON 的读法上：`1.0` 在 JS 里就是整数 `1`（Python 里是小数，会拒收），
`1e400` 在新版网关上到不了函数（网关只收对象和数组），到了也会被当成不合格。官方工具导出的文件里不会出现这两种写法。

## 存什么

环境里 PostgreSQL 的一张表 `tappo_submissions`，每个贡献者一行：

| 列 | 内容 |
|---|---|
| `contributor` | 去敏导出里的贡献者编号（16 位小写十六进制），主键 |
| `received` | 服务器收到这份导出的那一天（北京时间），只为维护时好认 |
| `data` | 导出里那 11 个字段，外加提交的人自己选择带上的 `uid_hint`（如果有；jsonb） |

**不存 IP、请求头、UA。** 云平台自己的访问日志不在我们的控制范围内。

建表语句在 [`schema.sql`](schema.sql)，里面做了两道锁：打开行级安全且不设任何策略，再把平台默认发给
`anon`、`authenticated` 这两个客户端角色的权限收掉。这个平台默认让匿名用户能读新建的表，少了这两句，
拿着环境公开密钥（Publishable Key）的任何人都能直接读这张表（甚至改、删）。上了锁之后只有带密钥的服务端能读写。

## 在本机试一下

不需要云开发账号，也不用 `npm install`（数据库换成内存版，`@cloudbase/node-sdk` 用到时才加载）：

```text
node test/run.js             测试（31 项）
node test/serve.js 8787      把服务端跑在本机（只监听 127.0.0.1，端口写 0 就随机挑一个）
```

另开一个窗口：

```text
python tappo.py community --to http://127.0.0.1:8787/tappo-odds
python tappo.py submit --to http://127.0.0.1:8787/tappo-odds --dry-run
```

整个仓库的 `python tests/run_all.py` 也会调起它做端到端测试（没装 Node.js 就跳过这几项）。
本机试跑用的是旧版网关的事件格式；新版网关的格式在 `test/run.js` 的 N 组里按实测到的样子单独测。

## 部署到腾讯云开发

现在新开通的环境用的是**云函数 V2**（环境信息里 `Backend` 是 `cbf`），和网上多数教程写的 V1 有三处不同，下面都标出来了：
只有 Node.js 24；访问数据库要给函数配一把 API Key；新版网关交给函数的格式变了（见上面「接口」）。
按控制台的操作写（<https://tcloudbase.cloud.tencent.com>），名称以官方文档为准：

1. **建环境**（已有就跳过）。开通时要是让你选套餐，体验版的额度见下一节。
2. **建表**：在数据库控制台执行一遍 [`schema.sql`](schema.sql)。
3. **建云函数**：名称 `tappo-odds`，普通云函数（事件函数），运行环境 Node.js 24.11，入口 `index.main`，超时 10 秒，默认规格即可。
   上传本目录里的 `index.js`、`rules.js`、`badge.js`、`package.json`（不用传 `test/`、`schema.sql` 和这个 README），
   选"云端安装依赖"（要装 `@cloudbase/node-sdk` **4.x**，3.x 在 V2 里连不上数据库）。
4. **配 API Key（V2 必须）**：函数配置 → 环境变量 → 打开"API Key 设置"，选一把本环境的 API Key（没有就新建）→ 保存。
   保存后函数里会多出环境变量 `CLOUDBASE_APIKEY`，SDK 自己会读。**这把钥匙是这个环境的管理员级凭证**，
   只放在云函数的环境变量里，不要写进代码或仓库。没配的话每次请求都回 500。
5. **开网址**：HTTP 网关 → 路由管理 → 新建：路径 `/tappo-odds`，关联资源选云函数 `tappo-odds`，鉴权关掉（匿名可访问）。
6. **试一下**：浏览器打开 `https://<默认域名>/tappo-odds`，应该返回 `{"ok":true,"merged":{"contributors":0,…}}`；
   打开 `https://<默认域名>/tappo-odds/badge.svg` 应该看到一张图（还没有人提交时写着"还没有人提交"）。
   再提交一份编造的数据试试 `POST`，看完删掉那一行。
7. **把地址写进客户端**：`community.py` 里的 `DEFAULT_URL`，发一个新版本。在那之前，
   使用者可以自己建 `community.json` 或用 `--to 地址`。

用 CloudBase 的 AI 工具部署，对应的动作是：`managePgDatabase(applyMigration)`（SQL 就是 `schema.sql`；工具会把这次建表
记在仓库根目录的 `cloudbase/migrations/` 里）→ `manageFunctions(createFunction)`（`functionRootPath` 指向 `server/` 这个目录，
`runtime: Nodejs24.11`，`handler: index.main`，云端安装依赖）→ `manageAppAuth(createApiKey)` 加
`manageFunctions(updateFunctionConfig, envVariables: { CLOUDBASE_APIKEY })`（不要用会打印参数的方式调用，密钥不该出现在对话记录里）
→ `manageGateway(createRoute, upstreamResourceType: SCF, path: /tappo-odds, auth: false)`。
**要用 2.38 及以上的 `@cloudbase/cloudbase-mcp`**：2.23 那一版不认 V2，建函数时报"未找到指定的Namespace"，
还会把"没有文档数据库"的环境错报成有。

### 额度与费用

云函数 V2 按**实例运行时长**计费，不按调用次数：一次零星调用至少按 1 分钟算，默认规格（0.5 核 1 GB）一分钟约 1.83 资源点；
同一分钟内到达的请求共用同一个实例，不重复计。体验版每月 3,000 资源点，折算下来**每月大约 1,600 次零星调用**
——小圈子够用，人多了当月额度会用完。体验版不允许超量，用完服务停到下个月，不会多扣钱（以控制台显示的为准）。
要省额度，最有效的是别让客户端频繁查询：`community` 看一次就是一次调用，写进战报或文章里让别人看结果更划算。
图片（`/badge.svg`）在活着的实例里缓存十分钟，实例被回收后的下一次请求才会重画（读一遍表）——所以把图片贴出去，
比让每个人都去运行 `community` 省额度；想做到看的人再多也不碰服务器，就用仓库里的快照工具
（`tools/community_snapshot.py`）把图和数字存进 Git 仓库。

## 日常维护

- **看数据**：控制台 → 数据库 → `public.tappo_submissions`。每一行就是一份导出，一眼能看完。
- **删掉某一位**（比如有人换了贡献者编号，旧的那份成了重复）：直接在数据库控制台删那一行。
  也可以给函数加环境变量 `ADMIN_KEY`（一串长随机密码）后走接口：
  `curl -X DELETE -H "x-admin-key: <ADMIN_KEY>" "https://<域名>/tappo-odds?contributor=<编号>"`。
  现在这个实例没有设 `ADMIN_KEY`，所以接口删除永远是 403。
- **看运行情况**：控制台 → 日志监控。函数出错时日志里只有一行 `[tappo-odds] 失败：` 加错误码和一句说明，不记提交内容。
- **更新代码**：重新上传那四个文件（`index.js`、`rules.js`、`badge.js`、`package.json`）。改了校验规则的话，客户端那边的 `odds.py` 要一起改（见 [开发文档](../../docs/development.md#几个硬约定) 第 12 条）。
- **别把钥匙写进仓库**：`CLOUDBASE_APIKEY`、`ADMIN_KEY` 都只放在云函数的环境变量里。
- **环境到期**：体验版有有效期，到期且不续费的话服务器就停了，客户端会提示连不上（数据都还在表里）。
