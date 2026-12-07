'use strict';
// 云函数 tappo-odds ——「社区总概率」的服务端（鸣潮 Tappo 自动开箱工具 wuwa-tappo-autochest 的配套）。
//
// 挂在 HTTP 访问服务上（路径 /tappo-odds）：
//   GET      大家合在一起的总概率（JSON）
//   POST     提交一份去敏导出（python tappo.py submit 发来的）。校验通过才存；每个贡献者只留
//            最新的一份，同一个人再提交就覆盖上一次的
//   DELETE   管理用：删掉某个贡献者的数据（要带管理密钥，见 README）
//
// 存的只有导出里约定的那 11 个字段，外加收到的那一天（received）。不记 IP、不记请求头。
// 校验与合并的规则在 rules.js，和工具里的 odds.py 一致。
//
// 数据库只用到下面这几个方法（store），测试里换成内存版：
//   get(贡献者编号)        → 那个人的文档，没有就 null
//   put(文档)              → 按 _id 整份替换，没有就新建
//   remove(贡献者编号)     → 删掉，返回删了几条
//   list(跳过几条, 取几条) → 文档数组
//   ensureCollection()     → 集合不存在就建一个

const crypto = require('crypto');
const rules = require('./rules');

const COLLECTION = 'tappo_submissions';
const MAX_BODY = 64 * 1024;      // 一份导出不到 4 KB
const PAGE = 1000;               // 数据库一次最多取这么多条

function reply(code, obj, headers) {
  return { statusCode: code,
    headers: Object.assign({ 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'no-store' }, headers),
    body: JSON.stringify(obj) };
}

// 集合要先建才能写。第一次遇到"集合不存在"就建一个再重来一次
function makeStore(raw) {
  let present = false;
  const text = (e) => `${e && e.code} ${e && e.message}`;
  const missing = (e) => /COLLECTION_NOT_EXIST/i.test(text(e));
  const ensureCollection = async () => {
    if (present) return;
    try {
      await raw.createCollection();
    } catch (e) {
      // 别的实例刚好也建了一次：这种"已经存在"不算错。其余的建不出来就原样报错，不假装建成了
      if (!/ALREADY|COLLECTION_EXIST/i.test(text(e))) throw e;
    }
    present = true;
  };
  const guarded = async (fn) => {
    try {
      return await fn();
    } catch (e) {
      if (!missing(e)) throw e;
      present = false;
      await ensureCollection();
      return fn();
    }
  };
  return {
    async get(id) {
      const doc = await guarded(() => raw.get(id));
      return doc || null;
    },
    put: (doc) => guarded(() => raw.put(doc)),
    async remove(id) {
      return Number(await guarded(() => raw.remove(id))) || 0;
    },
    list: (skip, limit) => guarded(() => raw.list(skip, limit)),
    ensureCollection,
  };
}

// 云开发里的实现（@cloudbase/node-sdk）。用到时才 require：本地测试不装这个依赖
function openDb() {
  const cloud = require('@cloudbase/node-sdk');
  const db = cloud.init({ env: cloud.SYMBOL_CURRENT_ENV }).database();
  const col = () => db.collection(COLLECTION);
  return makeStore({
    createCollection: () => db.createCollection(COLLECTION),
    get: async (id) => (await col().doc(id).get()).data[0],
    put: async (doc) => col().doc(doc._id).set(doc),
    remove: async (id) => (await col().doc(id).remove()).deleted,
    list: async (skip, limit) => (await col().skip(skip).limit(limit).get()).data || [],
  });
}

async function totals(store) {
  const docs = [];
  for (let skip = 0; ; skip += PAGE) {
    const batch = await store.list(skip, PAGE);
    docs.push(...batch);
    if (batch.length < PAGE) break;
  }
  return rules.sumExports(rules.pickLatest(docs));
}

function header(event, name) {
  const headers = (event && event.headers) || {};
  const key = Object.keys(headers).find((k) => k.toLowerCase() === name);
  return key === undefined ? '' : String(headers[key]);
}

// 管理密钥的比较不因第一个不同的字符提前返回（时长一样）
function sameSecret(given, expected) {
  const a = Buffer.from(given), b = Buffer.from(expected);
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

async function adminRemove(event, store) {
  const expected = process.env.ADMIN_KEY || '';
  const id = String((event.queryStringParameters && event.queryStringParameters.contributor) || '');
  if (!expected || !sameSecret(header(event, 'x-admin-key'), expected)) {
    return reply(403, { ok: false, reason: '需要管理密钥' });
  }
  if (!/^[0-9a-f]{16}$/.test(id)) return reply(400, { ok: false, reason: 'contributor 不对' });
  return reply(200, { ok: true, removed: await store.remove(id) });
}

async function handle(event, store, now = Date.now()) {
  const method = String((event && event.httpMethod) || '').toUpperCase();
  if (method === 'OPTIONS') return { statusCode: 204, headers: { Allow: 'GET, POST, DELETE, OPTIONS' } };
  // GET 和 POST 的回复都是 { ok, merged（汇总）, stored（仅 POST：这份数据有没有被采用） }
  if (method === 'GET' || method === 'HEAD') return reply(200, { ok: true, merged: await totals(store) });
  if (method === 'DELETE') return adminRemove(event, store);
  if (method !== 'POST') {
    return reply(405, { ok: false, reason: '只接受 GET 和 POST' }, { Allow: 'GET, POST' });
  }

  let body = event.body;
  if (typeof body !== 'string') return reply(400, { ok: false, reason: '请求里没有正文' });
  if (event.isBase64Encoded) body = Buffer.from(body, 'base64').toString('utf8');
  if (Buffer.byteLength(body, 'utf8') > MAX_BODY) return reply(413, { ok: false, reason: '正文太大' });
  let obj;
  try {
    obj = JSON.parse(body);
  } catch (e) {
    return reply(400, { ok: false, reason: '不是一个合法的 JSON' });
  }
  const { clean, reason } = rules.checkExport(obj, now);
  if (!clean) return reply(400, { ok: false, reason });

  const old = await store.get(clean.contributor);
  let stored = true;
  if (old && !rules.isNewerOrEqual(clean, old)) {
    stored = false;                       // 这个人已经有一份更新的：这一份不计
  } else {
    const doc = Object.assign({ _id: clean.contributor }, clean, { received: rules.dayInBeijing(now) });
    await store.put(doc);
  }
  return reply(200, { ok: true, stored, merged: await totals(store) });
}

exports.main = async (event, context) => {
  try {
    return await handle(event, openDb());
  } catch (e) {
    console.error('[tappo-odds] 失败：', (e && e.code) || '', (e && e.message) || e);   // 不打印提交内容
    return reply(500, { ok: false, reason: '服务器内部错误' });
  }
};

exports.handle = handle;
exports.makeStore = makeStore;
exports.reply = reply;
