'use strict';
// 云函数 tappo-odds ——「社区总概率」的服务端（鸣潮 Tappo 自动开箱工具 wuwa-tappo-autochest 的配套）。
//
// 挂在 HTTP 网关上（路径 /tappo-odds；新旧两种网关交给函数的格式都认，见 requestOf）：
//   GET      大家合在一起的总概率（JSON）。带请求头 x-tappo-members: 1 的新版客户端另附「带 UID 记号的贡献者名单」
//   GET      …/badge.svg  同一份汇总画成的图片（SVG），给 README、帖子引用
//   POST     提交一份去敏导出（python tappo.py submit 发来的）。校验通过才存；每个贡献者只留
//            最新的一份，同一个人再提交就覆盖上一次的
//   DELETE   管理用：删掉某个贡献者的数据（要带管理密钥，见 README）
//
// 存的只有导出里约定的那 11 个字段（外加可选的 uid_hint：提交的人自愿带的 UID 记号），和收到的那一天（received）。
// 不记 IP、不记请求头。
// 校验与合并的规则在 rules.js，和工具里的 odds.py 一致。
//
// 数据存在这个环境的 PostgreSQL 里（表 tappo_submissions，建表语句在 schema.sql），用 @cloudbase/node-sdk
// 的 rdb() 读写。对上只暴露下面这几个方法（store），测试里换成内存版：
//   get(贡献者编号)        → 那个人的文档，没有就 null
//   put(文档)              → 按 _id 整份替换，没有就新建
//   remove(贡献者编号)     → 删掉，返回删了几条
//   list(跳过几条, 取几条) → 按编号排好序的文档数组

const crypto = require('crypto');
const rules = require('./rules');
const badge = require('./badge');

const TABLE = 'tappo_submissions';
const MAX_BODY = 64 * 1024;      // 一份导出不到 4 KB
const PAGE = 200;                // 每次读这么多行。不取整千：服务端对一次返回的行数有上限，要得太多会被悄悄截断

function reply(code, obj, headers) {
  return { statusCode: code,
    headers: Object.assign({ 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' }, headers),
    body: JSON.stringify(obj) };
}

// 存储的统一形状就是上面那四个方法（另加两个新方法）。这里只包一层：编号一律当字符串，get 拿不到时统一成 null
function makeStore(raw) {
  return {
    get: async (id) => (await raw.get(String(id))) || null,
    put: (doc) => raw.put(doc),
    // 原子条件写：只有没有更新的一份时才落盘（同分允许覆盖，比如改 UID 记号）。
    // 返回这一份有没有被采用——读-比-写的竞态窗口（TOCTOU：并发提交旧份晚到把新份
    // 覆盖掉）在这里面消灭掉
    putIfNewer: (doc, isNewerOrEqual) => raw.putIfNewer(doc, isNewerOrEqual),
    async remove(id) {
      return Number(await raw.remove(String(id))) || 0;
    },
    list: (skip, limit) => raw.list(skip, limit),
    // 游标分页：按编号排好序，取编号【大于】after 的前 limit 条。无界 OFFSET 翻页在
    // 并发删除时会漏行，游标不会
    listAfter: (after, limit) => raw.listAfter(after, limit),
  };
}

// PostgreSQL 里的实现。rdb() 的用法和 Supabase 的 postgrest-js 一样；表有三列：
// contributor（主键）、received（收到的那一天）、data（导出的字段，含可选的 uid_hint；jsonb）。
// 读出来时还原成 { _id, …导出的字段, received }，和交给 put 的文档一个样
function pgStore(db) {
  const COLUMNS = 'contributor, received, data';
  const from = () => db.from(TABLE);
  // 这个 SDK 出错时不抛异常，而是返回 { error }：这里改成抛出，错误码前面加上 "PG"，交给上层按失败处理
  const run = async (query) => {
    const { data, error } = await query;
    if (error) {
      const e = new Error(String((error && error.message) || '数据库操作失败').slice(0, 300));   // 只带 message
      e.code = 'PG' + ((error && error.code) || '');
      throw e;
    }
    return data;
  };
  const toDoc = (row) => (row ? Object.assign({ _id: row.contributor }, row.data, { received: row.received }) : null);
  const dataOf = (doc) => {
    const data = {};
    for (const [key, value] of Object.entries(doc)) if (key !== '_id' && key !== 'received') data[key] = value;
    return data;
  };
  return makeStore({
    get: async (id) => toDoc(await run(from().select(COLUMNS).eq('contributor', id).maybeSingle())),
    put: async (doc) => {
      await run(from().upsert({ contributor: doc._id, received: doc.received, data: dataOf(doc) },
        { onConflict: 'contributor' }));
    },
    // 原子条件写在数据库里完成（tappo_upsert_latest，见 schema.sql）：SELECT ... FOR UPDATE
    // 锁行后比较新旧再 UPSERT，返回这一份有没有被采用。比较口径和 rules.isNewerOrEqual
    // 一致（同一天且箱数相同算不旧——允许改 UID 记号）
    putIfNewer: async (doc, isNewerOrEqual) => {
      const got = await run(db.rpc('tappo_upsert_latest',
        { p_contributor: String(doc._id), p_received: doc.received, p_data: dataOf(doc) }));
      return got === true;
    },
    remove: async (id) => ((await run(from().delete().eq('contributor', id).select('contributor'))) || []).length,
    list: async (skip, limit) =>
      ((await run(from().select(COLUMNS).order('contributor').range(skip, skip + limit - 1))) || []).map(toDoc),
    listAfter: async (after, limit) =>
      ((await run(from().select(COLUMNS).order('contributor').gt('contributor', String(after))
        .range(0, limit - 1))) || []).map(toDoc),
  });
}

// 云开发里的实现（@cloudbase/node-sdk 4.x）。用到时才 require：本地测试不装这个依赖。
// 云函数 V2 不自动下发密钥：SDK 自己从环境变量 TCB_ENV、CLOUDBASE_APIKEY 读环境 ID 和密钥（见 README）
let _db = null;                       // 暖实例内复用：每次请求都新建 init().rdb() 客户端是
                                     // 白付的连接开销（实例回收时自然释放）
function openDb() {
  if (_db) return _db;
  const cloud = require('@cloudbase/node-sdk');
  _db = pgStore(cloud.init({ env: cloud.SYMBOL_CURRENT_ENV }).rdb());
  return _db;
}

// 表里的行全部读出来 → 每个人最新的一份。按编号游标翻页（contributor > 上一页末尾）：
// 无界 OFFSET 在并发删除时会漏行，游标每页都从确定的位置接着读
async function latestOf(store) {
  const docs = [];
  let after = '';
  for (;;) {
    const batch = await store.listAfter(after, PAGE);
    docs.push(...batch);
    if (batch.length < PAGE) break;
    after = batch[batch.length - 1]._id;      // 按编号排序：末尾就是下一页的游标
  }
  return rules.pickLatest(docs);
}

// 汇总。带了请求头 x-tappo-members: 1 的人（新版客户端）才附带"带 UID 记号的贡献者名单"——
// 老客户端的校验只认原来那几个键，多了会当成看不懂的回复
async function totals(store, withMembers) {
  const latest = await latestOf(store);
  const merged = rules.sumExports(latest);
  if (withMembers) merged.members = rules.members(latest);
  return merged;
}

const BADGE_TTL_MS = 10 * 60 * 1000;      // 图片十分钟内不重画：引用它的人多，变的东西少，每次重画都要读一遍表

// 图片的缓存只在活着的实例里（实例被回收就没了，下次再读表就是）。
// inflight：缓存过期的一瞬间来了好几个请求时只读一次表（single-flight），
// 其余的等同一次读表完成，不给数据库叠穿透。
// invalidate()：写入成功后立即失效缓存——不然实时 JSON 配着十分钟前的旧 SVG，
// 引用图片的人要等 TTL 到期才看到新数字
function badgeKeeper(ttlMs = BADGE_TTL_MS) {
  let kept = null;
  let inflight = null;
  let gen = 0;                         // 版本号：invalidate 递增。在途的读只在版本号没变时
                                       // 才允许回填缓存——旧读回填会把旧图锁 10 分钟
  const draw = async (store, now) => {
    let body;
    if (kept && now - kept.at <= ttlMs) {
      body = kept.body;
    } else {
      if (!inflight) {
        const myGen = gen;
        const p = (async () => {
          const rendered = badge.render(await totals(store, true), now);
          if (gen === myGen) kept = { at: now, body: rendered };   // 等待期间有人 invalidate 过：不回填
          return rendered;
        })().finally(() => { if (inflight === p) inflight = null; });
        inflight = p;
      }
      body = await inflight;           // 直接拿局部变量：绝不回头读共享的 kept（那可能已被
                                       // invalidate 置空，读它会 500）
    }
    return { statusCode: 200,
      headers: { 'Content-Type': 'image/svg+xml; charset=utf-8', 'Cache-Control': 'public, max-age=600' },
      body };
  };
  draw.invalidate = () => { gen++; kept = null; inflight = null; };   // 断开在途读：旧读完成也不回填
  return draw;
}
const badgeOf = badgeKeeper();

// 图片和 JSON 接口挂在同一个路径下：/tappo-odds 是 JSON，/tappo-odds/badge.svg 是图片。
// 网关可能把触发路径的前缀剥掉，也可能原样传过来，这里两种都认
function routeOf(req) {
  return String(req.path || '').replace(/^\/+/, '').replace(/^tappo-odds(?:\/|$)/, '').replace(/^\/+/, '').replace(/\/+$/, '');
}

function header(event, name) {
  const headers = (event && event.headers) || {};
  const key = Object.keys(headers).find((k) => k.toLowerCase() === name);
  return key === undefined ? '' : String(headers[key]);
}

// 两种网关的入口格式统一成一个请求对象 { method, path, headers, query, body }：
//   旧版 HTTP 访问服务：event = { httpMethod, path, headers, queryStringParameters, body, isBase64Encoded }
//   新版 HTTP 网关（云函数 V2 的环境）：JSON 正文解析好后直接当 event 交过来（不是 JSON 的给原始字符串），
//     方法、地址、请求头在 context.httpContext = { httpMethod, url, headers } 里，查询参数要从 url 里取
function requestOf(event, context) {
  const http = context && context.httpContext;
  if (http && typeof http.httpMethod === 'string') {
    let body = '';
    if (typeof event === 'string') body = event;
    else if (event && typeof event === 'object' && Object.keys(event).length) body = JSON.stringify(event);
    const query = {};
    let path = '/';
    try {
      const url = new URL(String(http.url || '/'), 'http://localhost');
      for (const [k, v] of url.searchParams) query[k] = v;
      path = url.pathname;
    } catch (e) { /* 地址读不懂就当没有查询参数 */ }
    return { method: http.httpMethod.toUpperCase(), path, headers: http.headers || {}, query, body };
  }
  const e = event && typeof event === 'object' ? event : {};
  let body = typeof e.body === 'string' ? e.body : '';
  if (e.isBase64Encoded) body = Buffer.from(body, 'base64').toString('utf8');
  return { method: String(e.httpMethod || '').toUpperCase(), path: String(e.path || '/'), headers: e.headers || {},
    query: e.queryStringParameters || {}, body };
}

// 管理密钥的比较不因第一个不同的字符提前返回（时长一样）
function sameSecret(given, expected) {
  const a = Buffer.from(given), b = Buffer.from(expected);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

async function adminRemove(req, store) {
  const expected = process.env.ADMIN_KEY || '';
  const id = String((req.query && req.query.contributor) || '');
  if (!expected || !sameSecret(header(req, 'x-admin-key'), expected)) {
    return reply(403, { ok: false, reason: '需要管理密钥' });
  }
  if (!/^[0-9a-f]{16}$/.test(id)) return reply(400, { ok: false, reason: 'contributor 不对' });
  return reply(200, { ok: true, removed: await store.remove(id) });
}

async function handle(event, store, now = Date.now(), context) {
  const req = requestOf(event, context);
  const method = req.method;
  const route = routeOf(req);
  // 路由白名单：根（JSON 接口）和 badge.svg 之外一律标准 404——爬虫乱探的子路径
  // （/tappo-odds/favicon.ico 之类，任何方法含 OPTIONS）不再落回 GET 触发一次全表扫描还回 200
  if (route !== '' && route !== 'badge.svg') {
    return reply(404, { ok: false, reason: '没有这个地址' });
  }
  if (method === 'OPTIONS') return { statusCode: 204, headers: { Allow: 'GET, POST, DELETE, OPTIONS' } };
  if (route === 'badge.svg') {                         // 图片：只给 GET / HEAD，别的请求方法回 405
    if (method !== 'GET' && method !== 'HEAD') return reply(405, { ok: false, reason: '图片只接受 GET' }, { Allow: 'GET' });
    return badgeOf(store, now);
  }
  // GET 和 POST 的回复都是 { ok, merged（汇总）, stored（仅 POST：这份数据有没有被采用） }
  const withMembers = header(req, 'x-tappo-members') === '1';
  if (method === 'GET' || method === 'HEAD') return reply(200, { ok: true, merged: await totals(store, withMembers) });
  if (method === 'DELETE') {
    const removed = await adminRemove(req, store);
    if (removed.statusCode === 200 && removed.body && JSON.parse(removed.body).removed > 0) {
      badgeOf.invalidate();             // 数据删掉了：图片缓存立即失效
    }
    return removed;
  }
  if (method !== 'POST') {
    return reply(405, { ok: false, reason: '只接受 GET 和 POST' }, { Allow: 'GET, POST' });
  }

  const body = req.body;
  if (!body) return reply(400, { ok: false, reason: '请求里没有正文' });
  if (Buffer.byteLength(body, 'utf8') > MAX_BODY) return reply(413, { ok: false, reason: '正文太大' });
  let obj;
  try {
    obj = JSON.parse(body);
  } catch (e) {
    return reply(400, { ok: false, reason: '不是一个合法的 JSON' });
  }
  const { clean, reason } = rules.checkExport(obj, now);
  if (!clean) return reply(400, { ok: false, reason });

  // 原子条件写：读-比-写的窗口里再来一份并发提交也不会把新份覆盖掉（谁新谁留下，
  // 同一天同样箱数算不旧——允许改 UID 记号）。旧份晚到只会拿到 stored=false
  const doc = Object.assign({ _id: clean.contributor }, clean, { received: rules.dayInBeijing(now) });
  const stored = await store.putIfNewer(doc, rules.isNewerOrEqual);
  if (stored) badgeOf.invalidate();      // 数据变了：图片缓存立即失效，别让实时 JSON 配旧 SVG
  return reply(200, { ok: true, stored, merged: await totals(store, withMembers) });
}

// 最外面的一层：不管里面怎么失败，都回 500。日志里只记错误码和一句说明（不记 details / hint），不记提交内容
async function serve(event, open, context) {
  try {
    return await handle(event, open(), undefined, context);
  } catch (e) {
    console.error('[tappo-odds] 失败：', (e && e.code) || '', String((e && e.message) || e).slice(0, 300));
    return reply(500, { ok: false, reason: '服务器内部错误' });
  }
}

exports.main = (event, context) => serve(event, openDb, context);

exports.handle = handle;
exports.requestOf = requestOf;
exports.routeOf = routeOf;
exports.badgeKeeper = badgeKeeper;
exports.makeStore = makeStore;
exports.pgStore = pgStore;
exports.serve = serve;
exports.reply = reply;
