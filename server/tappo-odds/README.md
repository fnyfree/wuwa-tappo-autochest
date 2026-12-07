# tappo-odds ——「社区总概率」的服务端

一枚跑在腾讯云开发 CloudBase 上的云函数，给 [wuwa-tappo-autochest](../../README.md#社区总概率) 的
`python tappo.py submit` / `community` 当后端。服务端只有两个文件（`index.js`、`rules.js`，不到 300 行），
不依赖云开发以外的任何东西，想换别的平台照着下面的协议自己实现也不难。

## 接口

路径 `/tappo-odds`，请求和回复都是 JSON：

| 方法 | 说明 |
|---|---|
| `GET` | 大家合在一起的总概率：`{"ok": true, "merged": {…}}` |
| `POST` | 提交一份去敏导出，正文就是 `tappo_export.json` 的内容。合格 → `{"ok": true, "stored": true 或 false, "merged": {…}}`（`stored` 为 `false` 表示服务器上已有这个人更新的一份，这一份没覆盖）；校验不过 → `400 {"ok": false, "reason": "…"}`；正文超过 64 KB → `413` |
| `DELETE` | 管理用：`/tappo-odds?contributor=<16 位编号>`，删掉某一位的数据。请求头 `x-admin-key` 必须等于环境变量 `ADMIN_KEY`，否则 `403`；没设这个环境变量时永远是 `403` |
| 其它方法 | `405`；`OPTIONS` → `204` |

`merged` 的结构同 `tools/merge_stats.py` 的合并结果：
`contributors / total / unidentified / rarity / type / side / new / duplicate / month`。客户端收到后先过 `odds.check_merged()`，
结构不对就不显示。

## 规则

`rules.js` 是工具里 `odds.py` 那部分的 JS 版，一一对应——`tests/test_server.py` 会让 Python 和 JS 对同一批数据
（合格的 + 逐类改坏的 + 六百多份随机改坏的）各算一遍，逐份比对收 / 拒、原因、规范化后的内容和合并结果。

1. **校验**（`checkExport`）：顶层键必须恰好是约定的 11 个；各块只认约定的键和非负整数；每一块的箱数合计必须等于 `recorded`；
   新增 + 重复不能超过 `recorded`；导出日期不早于 2026-12-07、不在未来（留两天给时区和时钟不准）；
   箱数不超过一百万，也不能超过物理上限（每天 96 箱 × 从 2026-12-07 到导出那天的天数——接口是匿名的，
   这一条挡住"一天开出一万箱"那种编出来的数据）；月份不早于 2026-12、不晚于导出当月（`unknown` 除外）。
   不合格时拒收并把原因告诉提交的人。原因里只说哪一块不对，不回显文件里的内容。
2. **去重**：每个 `contributor` 只留最新的一份（按导出日期、再按箱数）；再提交就整份覆盖上一次的。
3. **合并**：每次请求把库里的文档全读出来，逐项相加。几百位贡献者也就几百次读，所以没有做缓存。

和 Python 那边仅有的差别在 JSON 的读法上：`1.0` 在 JS 里就是整数 `1`（Python 里是小数，会拒收），
`1e400` 在 JS 里是 `Infinity`。官方工具导出的文件里不会出现这两种写法。

## 存什么

文档数据库里的集合 `tappo_submissions`，每个贡献者一个文档：`_id` 是贡献者编号，字段就是导出里那 11 个，
外加 `received`（收到的那一天，北京时间，只为维护时好认）。**不存 IP、请求头、UA。**
集合不存在时第一次读写会自动建。云平台自己的访问日志不在我们的控制范围内。

## 在本机试一下

不需要云开发账号，也不用 `npm install`（数据库换成内存版，`@cloudbase/node-sdk` 用到时才加载）：

```text
node test/run.js             测试（17 项）
node test/serve.js 8787      把服务端跑在本机（只监听 127.0.0.1，端口写 0 就随机挑一个）
```

另开一个窗口：

```text
python tappo.py community --to http://127.0.0.1:8787/tappo-odds
python tappo.py submit --to http://127.0.0.1:8787/tappo-odds --dry-run
```

整个仓库的 `python tests/run_all.py` 也会调起它做端到端测试（没装 Node.js 就跳过这几项）。

## 部署到腾讯云开发

前提：一个腾讯云账号，开通云开发。个人玩用的额度很小（每次请求读几百条文档），新账号一般落在免费额度里，
以控制台显示的为准。下面按控制台的操作写（<https://tcloudbase.cloud.tencent.com>），名称以官方文档为准：

1. **建环境**（已有就跳过）。
2. **建云函数**：名称 `tappo-odds`，事件函数，运行环境 Node.js 18.15，入口 `index.main`，超时 10 秒。
   上传本目录里的 `index.js`、`rules.js`、`package.json`（不用传 `test/` 和这个 README），选"云端安装依赖"
   （要装 `@cloudbase/node-sdk`）。
3. **环境变量**（建议设）：`ADMIN_KEY`，一串长随机密码。不设的话管理删除永远是 403（更安全，只是删数据得去控制台）。
4. **HTTP 访问服务**：新建一条路径 `/tappo-odds`，指向云函数 `tappo-odds`，路径鉴权关掉（匿名可访问）。
5. **放开调用权限**：云函数的"权限控制"（安全规则）默认只让已登录用户调用，从 HTTP 访问服务来的匿名请求会被拒。
   给这一枚函数放行：
   ```json
   { "*": { "invoke": "auth != null" }, "tappo-odds": { "invoke": true } }
   ```
6. **试一下**：浏览器或 `curl` 打开 `https://<默认域名>/tappo-odds`，应该返回 `{"ok":true,"merged":{"contributors":0,…}}`。
   再提交一份编造的数据试试 `POST`，看完用 `DELETE` 删掉。
7. **把地址写进客户端**：`community.py` 里的 `DEFAULT_URL`，发一个新版本。在那之前，
   使用者可以自己建 `community.json` 或用 `--to 地址`。

用 CloudBase 的命令行或 AI 助手部署，对应的动作是：
`manageFunctions(createFunction)`（`functionRootPath` 指向 `server/` 这个目录，`runtime: Nodejs18.15`，
`handler: index.main`，云端安装依赖）→ `manageGateway(createAccess, type: Event, path: /tappo-odds, auth: false)`
→ `managePermissions(updateResourcePermission, resourceType: function)`。

## 日常维护

- **看数据**：控制台 → 数据库 → `tappo_submissions`。每个文档就是一份导出，一眼能看完。
- **删掉某一位**（比如有人换了贡献者编号，旧的那份成了重复）：
  `curl -X DELETE -H "x-admin-key: <ADMIN_KEY>" "https://<域名>/tappo-odds?contributor=<编号>"`
- **更新代码**：重新上传那三个文件。改了校验规则的话，客户端那边的 `odds.py` 要一起改（见 [开发文档](../../docs/development.md#几个硬约定) 第 12 条）。
- **别把 `ADMIN_KEY` 写进仓库**：它是服务端唯一的秘密，只放在云函数的环境变量里。
