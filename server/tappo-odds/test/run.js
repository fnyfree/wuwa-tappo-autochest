'use strict';
// tappo-odds 的本地测试：不需要云开发账号、不装依赖、不联网。数据库换成内存版。
// 用法：node test/run.js   （python tests/test_server.py 也会调用它，并另外和 Python 那边对拍）

const assert = require('assert');
const rules = require('../rules');
const badge = require('../badge');
const app = require('../index');

const results = [];
async function check(name, fn) {
  try {
    await fn();
    results.push([name, true]);
    console.log('PASS  ' + name);
  } catch (e) {
    results.push([name, false]);
    console.log('FAIL  ' + name + '\n      ' + (e && e.message));
  }
}

// 固定"现在"：2026-12-08 12:00（北京时间）
const NOW = Date.UTC(2026, 11, 8, 4);

// 手工拼一份合法的导出：counts = {颜色: 箱数}，全部算作左箱、配件、导出当月
function make(cid, day, counts, unidentified = 0) {
  const c = {};
  for (const r of Object.keys(counts)) if (counts[r]) c[r] = counts[r];
  return { schema: 1, tool: 'wuwa-tappo-autochest 1.3.0', generated: day, contributor: cid,
    recorded: Object.values(counts).reduce((a, b) => a + b, 0), unidentified,
    rarity: Object.assign({}, c), by_type: { accessory: Object.assign({}, c) },
    by_side: { left: Object.assign({}, c), right: {} }, new_vs_duplicate: { new: {}, duplicate: {} },
    by_month: { [day.slice(0, 7)]: { accessory: Object.assign({}, c) } } };
}

const A = '0123456789abcdef', B = 'fedcba9876543210';
const clone = (x) => JSON.parse(JSON.stringify(x));

// 内存版"数据库"：文档放在 Map 里，键是编号。接口（H 组）的测试用它，存储本身（S 组）另有假的 rdb 客户端
function memoryRaw() {
  const docs = new Map();
  const state = { docs };
  const sorted = () => [...docs.values()].sort((a, b) => (a._id < b._id ? -1 : a._id > b._id ? 1 : 0));
  state.raw = {
    get: async (id) => docs.get(String(id)) || null,
    put: async (doc) => { docs.set(String(doc._id), clone(doc)); },
    // 原子条件写：比较和写入之间没有 await——同一个事件循环里完成，并发提交插不进
    // 窗口（和 PostgreSQL 的 tappo_upsert_latest 同一语义）
    putIfNewer: async (doc, isNewerOrEqual) => {
      const old = docs.get(String(doc._id));
      if (old && !isNewerOrEqual(doc, old)) return false;   // 已有更新的一份：不覆盖
      docs.set(String(doc._id), clone(doc));
      return true;
    },
    remove: async (id) => (docs.delete(String(id)) ? 1 : 0),
    list: async (skip, limit) => sorted().slice(skip, skip + limit).map(clone),
    listAfter: async (after, limit) =>
      sorted().filter((d) => d._id > String(after)).slice(0, limit).map(clone),
  };
  return state;
}

// 假的 rdb 客户端：接口形状照着 SDK 里的 postgrest-js（from / select / upsert / delete / eq / order / range / maybeSingle，
// 可以 await）。行存在 Map 里；queries 记下每次查询的形状；fail 设了就当作数据库报的错（SDK 的习惯是返回 { error } 而不抛出）
function fakeDb() {
  const state = { rows: new Map(), queries: [], fail: null, table: null };
  const run = (q) => {
    state.queries.push(q);
    if (state.fail) return { data: null, error: state.fail, count: null, status: 400, statusText: '' };
    const hit = (row) => q.eq.every(([k, v]) => row[k] === v)
      && q.gt.every(([k, v]) => row[k] > v);
    let data = null;
    if (q.method === 'GET') {
      let found = [...state.rows.values()].filter(hit);
      if (q.order) found.sort((x, y) => (x[q.order] < y[q.order] ? -1 : x[q.order] > y[q.order] ? 1 : 0));
      if (q.range) found = found.slice(q.range[0], q.range[1] + 1);
      const pick = (row) => Object.fromEntries(Object.entries(row).filter(([k]) => q.columns.includes(k)));
      data = q.single === 'maybe' ? (found[0] ? pick(found[0]) : null) : found.map(pick);
    } else if (q.method === 'DELETE') {
      data = [];
      for (const [k, row] of state.rows) if (hit(row)) { state.rows.delete(k); data.push({ contributor: k }); }
    } else if (q.method === 'POST') {
      if (!q.options || q.options.onConflict !== 'contributor') throw new Error('测试里的假数据库只认"按 contributor 覆盖写"');
      state.rows.set(q.row.contributor, clone(q.row));
    } else if (q.method === 'RPC') {
      if (q.fn !== 'tappo_upsert_latest') throw new Error('测试里的假数据库不认识这个函数: ' + q.fn);
      // 和 schema.sql 里的 PL/pgSQL 同一语义：锁行 → 比较 → UPSERT → 返回有没有采用
      const { p_contributor: id, p_received: received, p_data: data_ } = q.params;
      const old = state.rows.get(id);
      const adopt = !old || data_.generated > old.data.generated
        || (data_.generated === old.data.generated && data_.recorded >= old.data.recorded);
      if (adopt) state.rows.set(id, { contributor: id, received, data: clone(data_) });
      data = adopt;
    }
    return { data, error: null, count: null, status: 200, statusText: '' };
  };
  const wrap = (q) => {
    const next = (patch) => wrap(Object.assign({}, q, patch));
    if (q.method === 'RPC') {
      return { then: (resolve, reject) => Promise.resolve().then(() => run(q)).then(resolve, reject) };
    }
    return {
      select: (columns) => next({ method: q.method || 'GET', columns: columns.split(',').map((c) => c.trim()) }),
      upsert: (row, options) => next({ method: 'POST', row, options }),
      delete: () => next({ method: 'DELETE' }),
      eq: (column, value) => next({ eq: q.eq.concat([[column, value]]) }),
      gt: (column, value) => next({ gt: q.gt.concat([[column, value]]) }),
      order: (column) => next({ order: column }),
      range: (from, to) => next({ range: [from, to] }),
      maybeSingle: () => next({ single: 'maybe' }),
      then: (resolve, reject) => Promise.resolve().then(() => run(q)).then(resolve, reject),
    };
  };
  state.db = {
    from: (table) => { state.table = table; return wrap({ table, method: null, eq: [], gt: [], columns: ['*'] }); },
    rpc: (fn, params) => wrap({ method: 'RPC', fn, params, eq: [], gt: [], columns: ['*'] }),
  };
  return state;
}

const post = (store, obj, now = NOW) => app.handle({ httpMethod: 'POST', body: JSON.stringify(obj) }, store, now);
const get = (store) => app.handle({ httpMethod: 'GET' }, store, NOW);
const parsed = (r) => JSON.parse(r.body);

(async () => {
  let mem, store;
  const fresh = () => { mem = memoryRaw(); store = app.makeStore(mem.raw); return store; };

  // ============================ R. 规则 ============================
  await check('R1 合法的导出通过校验，规范化后的内容和交来的一致', () => {
    const e = make(A, '2026-12-07', { epic: 1, rare: 2, common: 93 });
    assert.deepStrictEqual(rules.checkExport(e, NOW).clean, e);
  });
  await check('R2 多出来的键一律不要，也不回显内容', () => {
    const e = make(A, '2026-12-07', { common: 1 });
    e.nickname = '夹带的昵称';
    const r = rules.checkExport(e, NOW);
    assert.strictEqual(r.clean, undefined);
    assert.strictEqual(r.reason, '顶层的键和约定不一致（多了或少了）');
    assert.ok(!r.reason.includes('夹带'));
  });
  await check('R3 各种对不上 / 离谱的文件都被拒收，并说得出原因', () => {
    const base = () => make(A, '2026-12-07', { rare: 2, uncommon: 3, common: 5 });
    const cases = [
      ['夹带昵称', (o) => { o.nickname = 'x'; }, '顶层的键和约定不一致（多了或少了）'],
      ['布尔值', (o) => { o.rarity.common = true; }, 'rarity 不合格：只能有约定的键，值只能是非负整数'],
      ['负数', (o) => { o.unidentified = -1; }, 'unidentified 不是非负整数'],
      ['小数', (o) => { o.recorded += 0.5; }, 'recorded 不是非负整数'],
      ['总数对不上', (o) => { o.recorded += 1; }, 'rarity 的箱数合计和 recorded 对不上'],
      ['左箱的总数对不上', (o) => { o.by_side.left = {}; }, 'by_side 的箱数合计和 recorded 对不上'],
      ['月份对不上', (o) => { o.by_month = {}; }, 'by_month 的箱数合计和 recorded 对不上'],
      ['新增比总数还多', (o) => { o.new_vs_duplicate.new = { common: 100 }; }, '新增 + 重复 比 recorded 还多'],
      ['不认识的颜色', (o) => { o.rarity.legendary = 1; }, 'rarity 不合格：只能有约定的键，值只能是非负整数'],
      ['不认识的类型', (o) => { o.by_type.hat = { common: 1 }; }, 'by_type 不合格：只能有约定的键，值只能是非负整数'],
      ['月份带了日', (o) => { o.by_month = { '2026-12-07': o.by_month['2026-12'] }; }, 'by_month 的月份不是 YYYY-MM'],
      ['月份太早', (o) => { o.by_month = { '2026-11': o.by_month['2026-12'] }; },
        'by_month 里有不合理的月份：早于记录功能出现的月份，或者晚于导出当月'],
      ['日期不存在', (o) => { o.generated = '2026-02-30'; }, 'generated 不是一个真实存在的日期'],
      ['日期太早', (o) => { o.generated = '2026-12-06'; }, 'generated 的日期不合理：早于这个功能出现的日子，或者在未来'],
      ['日期在未来', (o) => { o.generated = '2026-12-11'; }, 'generated 的日期不合理：早于这个功能出现的日子，或者在未来'],
      ['编号不对', (o) => { o.contributor = 'ABC'; }, 'contributor 不是 16 位十六进制'],
      ['版本不对', (o) => { o.schema = 2; }, 'schema 不是 1（别的工具，或不兼容的版本）'],
      ['tool 里有尖括号', (o) => { o.tool = 'x <script>'; }, 'tool 字段的写法不对'],
      ['箱数超过一天的物理上限', (o) => { Object.assign(o, make(A, '2026-12-07', { common: 97 })); },
        '箱数超过了上限（每天最多 96 箱，1 天最多 96 箱）'],
      ['大得离谱', (o) => { o.unidentified = 1000001; }, 'unidentified 大得离谱（超过了 1,000,000）'],
    ];
    for (const [label, mutate, reason] of cases) {
      const o = base();
      mutate(o);
      const r = rules.checkExport(o, NOW);
      assert.strictEqual(r.clean, undefined, label);
      assert.strictEqual(r.reason, reason, label);
    }
    assert.strictEqual(rules.checkExport('x', NOW).reason, '不是一个 JSON 对象');
    assert.strictEqual(rules.checkExport(null, NOW).reason, '不是一个 JSON 对象');
  });
  await check('R3b 合法的缺省不误拒：没报重复、某一侧 0 箱、全 0、认出 + 没认出正好到上限', () => {
    const a = make(A, '2026-12-07', { rare: 2, common: 8 });
    a.by_side = { left: { rare: 2, common: 8 }, right: {} };   // 右箱一次没开
    delete a.new_vs_duplicate.duplicate;                       // 只报新增、没报重复
    assert.ok(rules.checkExport(a, NOW).clean);
    assert.ok(rules.checkExport(make(A, '2026-12-07', {}), NOW).clean);
    assert.ok(rules.checkExport(make(A, '2026-12-08', { common: 96 }, 96), NOW).clean);      // 两天：最多 192 箱
  });
  await check('R4 日期的上限按"现在"算：今天 + 2 天可以（留给时区和时钟不准），再往后不行', () => {
    const day = (n) => rules.dayInBeijing(NOW + n * 86400000);
    assert.strictEqual(day(0), '2026-12-08');
    assert.strictEqual(day(2), '2026-12-10');
    assert.ok(rules.checkExport(make(A, day(2), { common: 1 }), NOW).clean);
    assert.strictEqual(rules.checkExport(make(A, day(3), { common: 1 }), NOW).clean, undefined);
  });
  await check('R5 夹带 __proto__ / constructor 之类的键：一律拒收，也不污染任何东西', () => {
    assert.ok(!rules.checkExport(JSON.parse('{"__proto__":{"polluted":1},"constructor":{"prototype":{}}}'), NOW).clean);
    const e = make(A, '2026-12-07', { common: 1 });
    e.rarity = JSON.parse('{"common":1,"__proto__":{"x":1}}');
    assert.ok(!rules.checkExport(e, NOW).clean);
    assert.strictEqual({}.polluted, undefined);
    assert.strictEqual(Object.keys(rules.sumExports(new Map())).length, 9);
  });
  await check('R6 同一个人的多份只算最新的一份；合并 == 逐项相加', () => {
    const a1 = make(A, '2026-12-07', { epic: 1, rare: 2, common: 7 });
    const a2 = make(A, '2026-12-08', { epic: 3, rare: 6, uncommon: 4, common: 17 }, 4);
    const b = make(B, '2026-12-07', { rare: 5, uncommon: 5 });
    const sum = { epic: 3, rare: 11, uncommon: 9, common: 17 };
    const m = rules.sumExports(rules.pickLatest([a1, a2, b, a1]));
    assert.deepStrictEqual(m, { contributors: 2, total: 40, unidentified: 4, rarity: sum, type: { accessory: sum },
      side: { left: sum, right: {} }, new: {}, duplicate: {}, month: { '2026-12': { accessory: sum } } });
    assert.deepStrictEqual(rules.sumExports(new Map()), { contributors: 0, total: 0, unidentified: 0, rarity: {}, type: {},
      side: { left: {}, right: {} }, new: {}, duplicate: {}, month: {} });
    assert.ok(rules.isNewerOrEqual(a2, a1) && !rules.isNewerOrEqual(a1, a2) && rules.isNewerOrEqual(a1, clone(a1)));
  });
  await check('R7 非空但合计为 0 的小计（0 值键）：照常通过校验，规范化时 0 值键被丢弃（和 Python 的 odds._count_block 同口径）', () => {
    const e = make(A, '2026-12-07', { rare: 2, common: 8 });
    e.rarity.uncommon = 0;                     // 各处只添 0 值键：合计与分颜色都自洽
    e.by_type.emote = { common: 0 };
    e.by_side.right = { common: 0 };
    e.new_vs_duplicate.new = { common: 0 };
    e.by_month['2026-12'].emote = { common: 0 };
    const r = rules.checkExport(e, NOW);
    assert.ok(r.clean, JSON.stringify(r));
    assert.ok(!('uncommon' in r.clean.rarity));
    assert.deepStrictEqual(r.clean.by_type.emote, {});
    assert.deepStrictEqual(r.clean.by_side.right, {});
    assert.deepStrictEqual(r.clean.new_vs_duplicate.new, {});
    assert.deepStrictEqual(r.clean.by_month['2026-12'].emote, {});
  });
  await check('R8 总数相同但分颜色对不上 → 逐项拒收（和 Python 的逐色一致性校验同口径）', () => {
    const cases = [
      [(e) => { e.by_type.accessory = { epic: 10 }; }, 'by_type 的 epic 箱数和 rarity 对不上'],
      [(e) => { e.by_side.left = { rare: 10 }; }, 'by_side 的 rare 箱数和 rarity 对不上'],
      [(e) => { e.by_month['2026-12'].accessory = { common: 10 }; }, 'by_month 的 rare 箱数和 rarity 对不上'],
      [(e) => { e.new_vs_duplicate.new = { epic: 3 }; }, '新增 + 重复 的 epic 箱数比 rarity 还多'],
    ];
    for (const [mutate, reason] of cases) {
      const e = make(A, '2026-12-07', { rare: 2, common: 8 });
      mutate(e);
      assert.deepStrictEqual(rules.checkExport(e, NOW), { reason }, reason);
    }
  });

  // ============================ H. 接口 ============================
  await check('H1 还没有任何人提交：GET 返回 200、ok、0 位贡献者、全是 0', async () => {
    const s = fresh();
    const r = await get(s);
    assert.strictEqual(r.statusCode, 200);
    assert.deepStrictEqual(parsed(r), { ok: true, merged: rules.sumExports(new Map()) });
    assert.ok(/application\/json/.test(r.headers['Content-Type']));
    assert.strictEqual((await app.handle({ httpMethod: 'HEAD' }, s, NOW)).statusCode, 200);
  });
  await check('H2 POST 合法的导出：200、stored=true、汇总里有它；库里只存约定的字段 + _id + received', async () => {
    const r = await post(store, make(A, '2026-12-07', { rare: 2, common: 8 }, 1));
    assert.strictEqual(r.statusCode, 200);
    const body = parsed(r);
    assert.strictEqual(body.ok, true);
    assert.strictEqual(body.stored, true);
    assert.strictEqual(body.merged.contributors, 1);
    assert.strictEqual(body.merged.total, 10);
    assert.strictEqual(body.merged.unidentified, 1);
    const doc = await store.get(A);
    assert.deepStrictEqual(Object.keys(doc).sort(), ['_id', 'contributor', 'generated', 'received', 'recorded', 'rarity',
      'by_month', 'by_side', 'by_type', 'new_vs_duplicate', 'schema', 'tool', 'unidentified'].sort());
    assert.strictEqual(doc._id, A);
    assert.strictEqual(doc.received, '2026-12-08');
  });
  await check('H3 同一个人再提交：更新的一份覆盖旧的；更旧的不计（stored=false）；一模一样的算已提交', async () => {
    const older = await post(store, make(A, '2026-12-07', { rare: 1, common: 2 }));
    assert.strictEqual(parsed(older).stored, false);
    assert.strictEqual((await store.get(A)).recorded, 10);
    assert.strictEqual(parsed(await post(store, make(A, '2026-12-07', { rare: 2, common: 8 }, 1))).stored, true);
    const newer = await post(store, make(A, '2026-12-08', { epic: 1, rare: 2, common: 7 }));
    assert.strictEqual(parsed(newer).stored, true);
    assert.strictEqual((await store.get(A)).rarity.epic, 1);
    const more = await post(store, make(A, '2026-12-08', { epic: 1, rare: 2, common: 17 }));   // 同一天：箱数多的那份算
    assert.strictEqual(parsed(more).stored, true);
    assert.strictEqual(parsed(more).merged.total, 20);
  });
  await check('H4 第二个人提交后：GET = 两个人的最新的一份合在一起（没有 stored 字段）', async () => {
    await post(store, make(B, '2026-12-07', { uncommon: 5 }));
    const body = parsed(await get(store));
    assert.deepStrictEqual(body, { ok: true,
      merged: rules.sumExports(rules.pickLatest([await store.get(A), await store.get(B)])) });
    assert.strictEqual(body.merged.contributors, 2);
    assert.strictEqual(body.merged.total, 25);
    assert.strictEqual(body.stored, undefined);
  });
  await check('H5 不合格的请求：没有正文 / 不是 JSON / 太大 / 校验不过 → 400、413，带原因，库里不变', async () => {
    const before = (await store.list(0, 100)).length;
    const cases = [
      [{ httpMethod: 'POST' }, 400, '请求里没有正文'],
      [{ httpMethod: 'POST', body: '{not json' }, 400, '不是一个合法的 JSON'],
      [{ httpMethod: 'POST', body: 'x'.repeat(70 * 1024) }, 413, '正文太大'],
      [{ httpMethod: 'POST', body: '[]' }, 400, '不是一个 JSON 对象'],
      [{ httpMethod: 'POST', body: JSON.stringify(Object.assign(make(A, '2026-12-07', { common: 5 }), { nickname: 'x' })) },
        400, '顶层的键和约定不一致（多了或少了）'],
    ];
    for (const [event, code, reason] of cases) {
      const r = await app.handle(event, store, NOW);
      assert.strictEqual(r.statusCode, code, reason);
      assert.deepStrictEqual(parsed(r), { ok: false, reason });
    }
    assert.strictEqual((await store.list(0, 100)).length, before);
  });
  await check('H6 base64 编码的正文也能收', async () => {
    const e = make('ffffffffffffffff', '2026-12-07', { common: 3 });
    const r = await app.handle({ httpMethod: 'POST', body: Buffer.from(JSON.stringify(e)).toString('base64'),
      isBase64Encoded: true }, store, NOW);
    assert.strictEqual(parsed(r).stored, true);
    await store.remove('ffffffffffffffff');
  });
  await check('H7 方法：PUT → 405；OPTIONS → 204；没有方法 → 405', async () => {
    assert.strictEqual((await app.handle({ httpMethod: 'PUT', body: '{}' }, store, NOW)).statusCode, 405);
    assert.strictEqual((await app.handle({ httpMethod: 'OPTIONS' }, store, NOW)).statusCode, 204);
    assert.strictEqual((await app.handle({}, store, NOW)).statusCode, 405);
  });
  await check('H8 管理删除：没设密钥 / 密钥不对 → 403，什么都没删；编号不对 → 400；对了 → 删除并返回删了几条', async () => {
    const call = (key, id) => app.handle({ httpMethod: 'DELETE', queryStringParameters: { contributor: id },
      headers: key === null ? {} : { 'X-Admin-Key': key } }, store, NOW);
    delete process.env.ADMIN_KEY;
    assert.strictEqual((await call('nope', B)).statusCode, 403);
    process.env.ADMIN_KEY = 's3cret';
    assert.strictEqual((await call('wrong', B)).statusCode, 403);
    assert.strictEqual((await call(null, B)).statusCode, 403);
    assert.strictEqual((await call('s3cret', '../x')).statusCode, 400);
    assert.ok(await store.get(B));
    assert.deepStrictEqual(parsed(await call('s3cret', B)), { ok: true, removed: 1 });
    assert.strictEqual(await store.get(B), null);
    assert.deepStrictEqual(parsed(await call('s3cret', B)), { ok: true, removed: 0 });
    delete process.env.ADMIN_KEY;
  });

  // ============================ N. 新版 HTTP 网关的入口格式 ============================
  // 云函数 V2 的环境走新版网关：JSON 正文解析好后直接当 event（不是 JSON 的给原始字符串，空正文给 {}），
  // 方法、地址、请求头在 context.httpContext 里，请求头名都是小写。下面按实测到的样子造事件。
  const v2 = (method, url = '/', headers = {}) => ({ eventType: 'http', httpContext: { url, httpMethod: method, headers } });
  await check('N1 新版网关：GET / POST / DELETE / OPTIONS / PUT，结果和旧版一样', async () => {
    const s = fresh();
    assert.deepStrictEqual(parsed(await app.handle({}, s, NOW, v2('GET', '/?x=1'))), { ok: true, merged: rules.sumExports(new Map()) });
    const r = await app.handle(make('ffffffffffffffff', '2026-12-07', { rare: 1 }), s, NOW, v2('POST', '/', { 'content-type': 'application/json' }));
    assert.deepStrictEqual([parsed(r).stored, parsed(r).merged.total, r.statusCode], [true, 1, 200]);
    assert.strictEqual((await app.handle({}, s, NOW, v2('HEAD'))).statusCode, 200);
    assert.strictEqual((await app.handle({}, s, NOW, v2('OPTIONS'))).statusCode, 204);
    assert.strictEqual((await app.handle({}, s, NOW, v2('PUT'))).statusCode, 405);
    assert.strictEqual((await app.handle({}, s, NOW, v2('DELETE', '/?contributor=ffffffffffffffff'))).statusCode, 403);   // 没带密钥
    process.env.ADMIN_KEY = 's3cret';
    try {
      const gone = await app.handle({}, s, NOW, v2('DELETE', '/?contributor=ffffffffffffffff', { 'x-admin-key': 's3cret' }));
      assert.deepStrictEqual(parsed(gone), { ok: true, removed: 1 });
      assert.strictEqual(await s.get('ffffffffffffffff'), null);
    } finally {
      delete process.env.ADMIN_KEY;
    }
  });
  await check('N2 新版网关：各种不像话的正文 → 400 / 413，带原因；库里不变', async () => {
    const s = fresh();
    const extra = Object.assign(make(A, '2026-12-07', { common: 5 }), { nickname: 'x' });
    const cases = [
      [{}, 400, '请求里没有正文'],                          // 空正文：网关交给函数的是 {}
      ['', 400, '请求里没有正文'],
      ['{not json', 400, '不是一个合法的 JSON'],            // 不是 JSON 的正文：网关原样给字符串
      ['[]', 400, '不是一个 JSON 对象'],
      [[1, 2], 400, '不是一个 JSON 对象'],
      ['null', 400, '不是一个 JSON 对象'],
      [extra, 400, '顶层的键和约定不一致（多了或少了）'],
    ];
    for (const [event, code, reason] of cases) {
      const r = await app.handle(event, s, NOW, v2('POST'));
      assert.deepStrictEqual([r.statusCode, parsed(r)], [code, { ok: false, reason }]);
    }
    const big = {};
    for (let i = 0; i < 9000; i++) big['key' + i] = 1;       // 解析好的正文重新拼起来 100 KB 上下，超过 64 KB 的上限
    const tooBig = await app.handle(big, s, NOW, v2('POST'));
    assert.deepStrictEqual([tooBig.statusCode, parsed(tooBig)], [413, { ok: false, reason: '正文太大' }]);
    assert.deepStrictEqual(await s.list(0, 10), []);
  });
  await check('N3 两种入口格式的转换：查询参数里的中文和特殊字符照常解出来；地址读不懂也不崩；旧格式的 base64 照旧能收', async () => {
    const q = app.requestOf({}, { httpContext: { httpMethod: 'GET', headers: { 'x-admin-key': 'k' },
      url: '/tappo-odds?contributor=ffffffffffffffff&note=%E4%BD%A0%E5%A5%BD%26x%3D1&empty=&dup=1&dup=2' } });
    assert.deepStrictEqual([q.method, q.body, q.headers, q.query], ['GET', '', { 'x-admin-key': 'k' },
      { contributor: 'ffffffffffffffff', note: '你好&x=1', empty: '', dup: '2' }]);
    const broken = app.requestOf({}, { httpContext: { httpMethod: 'DELETE', headers: {}, url: 'http://[读不懂' } });
    assert.deepStrictEqual([broken.method, broken.query], ['DELETE', {}]);
    assert.strictEqual((await app.handle({}, fresh(), NOW, { httpContext: broken })).statusCode, 405);   // 上下文本身不像 HTTP 请求：当旧格式
    const old = app.requestOf({ httpMethod: 'post', queryStringParameters: { a: '1' }, body: Buffer.from('{"b":2}').toString('base64'), isBase64Encoded: true });
    assert.deepStrictEqual([old.method, old.query, old.body], ['POST', { a: '1' }, '{"b":2}']);
    assert.deepStrictEqual([app.requestOf(null), app.requestOf({}, v2('GET'))], [
      { method: '', path: '/', headers: {}, query: {}, body: '' },
      { method: 'GET', path: '/', headers: {}, query: {}, body: '' }]);
  });

  // ============================ U. 可选的 UID 记号 + 名单 ============================
  // uid_hint = 游戏 UID 的首两位 + 末三位（5 个数字），提交的人自己选要不要带。只是给人看的记号，不拿去去重
  const C = 'aaaaaaaaaaaaaaaa';
  const stored = (id, day, counts, received = '2026-12-08') =>
    Object.assign({ _id: id, received }, make(id, day, counts));             // 直接放进库里的文档（S 组也用）
  const withHint = (obj, hint) => Object.assign({}, obj, { uid_hint: hint });
  const wantMembers = (event) => Object.assign({}, event, { headers: Object.assign({ 'x-tappo-members': '1' }, event.headers || {}) });
  await check('U1 uid_hint：带了对就原样留下，不带就没有这个键', async () => {
    const r1 = rules.checkExport(make(A, '2026-12-07', { rare: 1 }));
    assert.strictEqual('uid_hint' in r1.clean, false);
    const r2 = rules.checkExport(withHint(make(A, '2026-12-07', { rare: 1 }), '12678'));
    assert.strictEqual(r2.clean.uid_hint, '12678');
    assert.deepStrictEqual(Object.keys(r2.clean).slice(-1), ['uid_hint']);             // 排在最后，别的顺序不变
    assert.strictEqual(rules.checkExport(withHint(make(A, '2026-12-07', { rare: 1 }), '00000')).clean.uid_hint, '00000');
  });
  await check('U2 uid_hint：不是恰好 5 个数字的一律拒收，并说原因（数字型的、4 位、6 位、带字母、带空格、空的、null、数组、全角）', async () => {
    const base = make(A, '2026-12-07', { rare: 1 });
    for (const bad of [12678, '1267', '126789', '1267a', '12 678', '', null, ['12678'], '１２６７８', true, {}]) {
      assert.deepStrictEqual(rules.checkExport(withHint(base, bad)), { reason: 'uid_hint 不是 5 个数字' }, String(bad));
    }
    assert.strictEqual(rules.checkExport(withHint(base, '00000')).clean.uid_hint, '00000');       // 全 0 也算 5 个数字
  });
  await check('U3 多出来的别的键照样拒收：可选的只有 uid_hint 一个', async () => {
    const r = rules.checkExport(Object.assign(make(A, '2026-12-07', { rare: 1 }), { nickname: 'x' }));
    assert.deepStrictEqual(r, { reason: '顶层的键和约定不一致（多了或少了）' });
    const r2 = rules.checkExport(withHint(Object.assign(make(A, '2026-12-07', { rare: 1 }), { uid: '123456789' }), '12678'));
    assert.deepStrictEqual(r2, { reason: '顶层的键和约定不一致（多了或少了）' });        // 完整的 UID 永远不收
  });
  await check('U4 名单：带了请求头才随汇总回；只有带了记号的人出现，箱数多的在前；不带记号的人照常算进总数', async () => {
    const s = fresh();
    assert.strictEqual(parsed(await post(s, withHint(make(A, '2026-12-07', { rare: 2, common: 8 }), '12678'))).merged.members, undefined);
    const stored = parsed(await app.handle(wantMembers({ httpMethod: 'POST', body: JSON.stringify(withHint(make(B, '2026-12-07', { rare: 20 }), '98765')) }), s, NOW));
    assert.deepStrictEqual(stored.merged.members, [{ uid_hint: '98765', recorded: 20 }, { uid_hint: '12678', recorded: 10 }]);
    await post(s, make(C, '2026-12-07', { rare: 5 }));                                // 第三个人：没带记号
    const both = await Promise.all([get(s), app.handle(wantMembers({ httpMethod: 'GET' }), s, NOW), app.handle({}, s, NOW, v2('GET', '/', { 'x-tappo-members': '1' }))]);
    assert.deepStrictEqual(both.map((r) => [parsed(r).merged.contributors, parsed(r).merged.total, parsed(r).merged.members]),
      [[3, 35, undefined], [3, 35, [{ uid_hint: '98765', recorded: 20 }, { uid_hint: '12678', recorded: 10 }]],
       [3, 35, [{ uid_hint: '98765', recorded: 20 }, { uid_hint: '12678', recorded: 10 }]]]);
    assert.deepStrictEqual(parsed(both[1]).merged.members.map((m) => Object.keys(m)), [['uid_hint', 'recorded'], ['uid_hint', 'recorded']]);
  });
  await check('U5 记号不拿去去重：两个人带上一样的记号，各算各的；同一个人后来提交不带记号的一份，名单里就不再有这个人', async () => {
    const s = fresh();
    await post(s, withHint(make(A, '2026-12-07', { rare: 3 }), '55555'));
    await post(s, withHint(make(B, '2026-12-07', { rare: 4 }), '55555'));
    let m = parsed(await app.handle(wantMembers({ httpMethod: 'GET' }), s, NOW)).merged;
    assert.deepStrictEqual([m.contributors, m.total, m.members], [2, 7, [{ uid_hint: '55555', recorded: 4 }, { uid_hint: '55555', recorded: 3 }]]);
    await post(s, make(B, '2026-12-07', { rare: 9 }));                                // 更新的一份，没带记号
    m = parsed(await app.handle(wantMembers({ httpMethod: 'GET' }), s, NOW)).merged;
    assert.deepStrictEqual([m.total, m.members], [12, [{ uid_hint: '55555', recorded: 3 }]]);
    const gone = await app.handle(wantMembers({ httpMethod: 'DELETE', queryStringParameters: { contributor: A },
      headers: { 'x-tappo-members': '1' } }), s, NOW);                                 // 名单的请求头对删除没有影响
    assert.strictEqual(gone.statusCode, 403);
  });
  await check('U6 名单最多列 2000 位；名单本身不受箱数排序以外的内容影响', async () => {
    const f = fakeDb();
    const s = app.pgStore(f.db);
    for (let i = 0; i < 2005; i++) await s.put(withHint(stored(String(i).padStart(5, '0'), '2026-12-07', { common: (i % 7) + 1 }), String(i).padStart(5, '0')));
    const list = rules.members(await (async () => {
      const docs = [];
      for (let skip = 0; ; skip += 200) { const b = await s.list(skip, 200); docs.push(...b); if (b.length < 200) break; }
      return rules.pickLatest(docs);
    })());
    assert.strictEqual(list.length, rules.MAX_MEMBERS);
    assert.deepStrictEqual(list.slice(0, 2), [{ uid_hint: '00006', recorded: 7 }, { uid_hint: '00013', recorded: 7 }]);
    assert.ok(list.every((m, i) => i === 0 || list[i - 1].recorded >= m.recorded));
  });

  // ============================ B. 图片 ============================
  const empty = rules.sumExports(new Map());
  await check('B1 图片：还没有人时也是一张完整的图；数字只有 0 和固定的几句话', async () => {
    const svg = badge.render(empty, NOW);
    assert.ok(svg.startsWith('<svg xmlns="http://www.w3.org/2000/svg"') && svg.endsWith('</svg>'));
    for (const needle of ['还没有人提交', '更新于 2026-12-08 12:00', '—', '还没有数据', '带 UID 记号的 0 位']) assert.ok(svg.includes(needle), needle);
    assert.ok(!/NaN|undefined|Infinity/.test(svg));
    assert.strictEqual((svg.match(/<text /g) || []).length, 3 + 4 * 4 + 2);             // 标题三行 + 每种颜色四个数 + 脚注两行
  });
  await check('B2 图片：有数据时画出占比、区间和箱数；Wilson 区间和手算的一样，全中 / 全不中时也包得住占比', async () => {
    const [lo, hi] = badge.wilson(50, 100);
    assert.ok(Math.abs(lo - 0.403827) < 1e-5 && Math.abs(hi - 0.596173) < 1e-5);
    assert.deepStrictEqual(badge.wilson(3, 0), [0, 0]);
    for (const n of [1, 2, 10, 96, 1000]) {
      for (const k of [0, 1, n - 1, n]) {
        if (k < 0) continue;
        const [a, b] = badge.wilson(k, n);
        assert.ok(0 <= a && a <= k / n && k / n <= b && b <= 1, `${k}/${n}`);
      }
    }
    const latest = rules.pickLatest([withHint(make(A, '2026-12-07', { epic: 1, rare: 2, uncommon: 3, common: 94 }, 2), '12678')]);
    const svg = badge.render(Object.assign(rules.sumExports(latest), { members: rules.members(latest) }), NOW);
    // 100 箱里金 1 箱的 Wilson 区间手算约 0.18% ~ 5.45%，图上留一位小数
    for (const needle of ['1 位贡献者 · 100 箱认出内容（另有 2 箱没认出）', '1.0%', '0.2% ~ 5.4%', '94 箱',
      '带 UID 记号的 1 位', '#f5b942', '#6fd99a']) {
      assert.ok(svg.includes(needle), needle);
    }
    assert.ok(!/NaN|undefined|Infinity/.test(svg));
  });
  await check('B3 路由：/badge.svg 是图片（两代网关、带不带前缀都认），其它路径还是 JSON；对图片 POST → 405', async () => {
    const s = fresh();
    assert.deepStrictEqual(['/badge.svg', 'badge.svg', '/tappo-odds/badge.svg', '/tappo-odds/badge.svg/'].map((p) => app.routeOf({ path: p })), ['badge.svg', 'badge.svg', 'badge.svg', 'badge.svg']);
    assert.deepStrictEqual(['/', '', '/tappo-odds', 'tappo-odds/', '/tappo-odds/'].map((p) => app.routeOf({ path: p })), ['', '', '', '', '']);
    const outs = await Promise.all([
      app.handle({}, s, NOW, v2('GET', '/badge.svg')),
      app.handle({ httpMethod: 'GET', path: '/tappo-odds/badge.svg' }, s, NOW),
      app.handle({}, s, NOW, v2('HEAD', '/tappo-odds/badge.svg')),
    ]);
    for (const r of outs) {
      assert.strictEqual(r.statusCode, 200);
      assert.strictEqual(r.headers['Content-Type'], 'image/svg+xml; charset=utf-8');
      assert.strictEqual(r.headers['Cache-Control'], 'public, max-age=600');
      assert.ok(r.body.startsWith('<svg'));
    }
    assert.strictEqual(parsed(await get(s)).ok, true);                                 // JSON 接口不受影响
    assert.strictEqual((await app.handle({}, s, NOW, v2('GET', '/', { accept: 'image/svg+xml' }))).headers['Content-Type'],
      'application/json; charset=utf-8');
    const bad = await app.handle({}, s, NOW, v2('POST', '/badge.svg'));
    assert.deepStrictEqual([bad.statusCode, parsed(bad)], [405, { ok: false, reason: '图片只接受 GET' }]);
    assert.strictEqual((await app.handle({}, s, NOW, v2('DELETE', '/badge.svg'))).statusCode, 405);
  });
  await check('B4 图片的缓存：十分钟内再看不重新读表，过了十分钟才重读；每次的内容跟着数据走', async () => {
    const s = fresh();
    let reads = 0;
    const counting = { get: (id) => s.get(id), put: (d) => s.put(d), remove: (id) => s.remove(id),
      list: (skip, limit) => s.list(skip, limit),
      listAfter: async (after, limit) => { reads++; return s.listAfter(after, limit); } };
    const draw = app.badgeKeeper(600000);
    const t0 = Date.UTC(2026, 11, 8, 4);
    await post(s, make(A, '2026-12-07', { rare: 1 }));
    const first = await draw(counting, t0);
    await post(s, make(B, '2026-12-07', { rare: 2 }));
    const second = await draw(counting, t0 + 599000);                                   // 还在十分钟内：还是旧图
    assert.strictEqual(reads, 1);
    assert.strictEqual(second.body, first.body);
    assert.ok(first.body.includes('1 位贡献者'));
    const third = await draw(counting, t0 + 600001);                                    // 过期：重读
    assert.strictEqual(reads, 2);
    assert.ok(third.body.includes('2 位贡献者') && third.body.includes('更新于 2026-12-08 12:10'));
  });

  // ============================ S. 存储（PostgreSQL） ============================
  await check('S1 PostgreSQL：存进去的是一行三列（编号、收到的那天、导出的字段），读出来还原成原来的文档；覆盖写、排序、分页、删除都对', async () => {
    const f = fakeDb();
    const s = app.pgStore(f.db);
    assert.strictEqual(f.table, null);                            // 没查询之前不去碰表
    assert.strictEqual(await s.get(A), null);                     // 没有 → null
    const doc = stored(A, '2026-12-07', { rare: 2 });
    await s.put(doc);
    assert.strictEqual(f.table, 'tappo_submissions');
    const row = f.rows.get(A);
    assert.deepStrictEqual(Object.keys(row).sort(), ['contributor', 'data', 'received']);
    assert.strictEqual(row.contributor, A);
    assert.strictEqual(row.received, '2026-12-08');
    assert.deepStrictEqual(Object.keys(row.data).sort(), Object.keys(make(A, '2026-12-07', {})).sort());   // 只有导出里那 11 个字段
    assert.deepStrictEqual(await s.get(A), doc);                  // 还原成 put 时的文档
    assert.deepStrictEqual(f.queries.map((q) => `${q.table}:${q.method}${q.single ? '+maybeSingle' : ''}`),
      ['tappo_submissions:GET+maybeSingle', 'tappo_submissions:POST', 'tappo_submissions:GET+maybeSingle']);
    assert.deepStrictEqual(f.queries[2].columns.slice().sort(), ['contributor', 'data', 'received']);
    assert.deepStrictEqual(f.queries[2].eq, [['contributor', A]]);
    // 同一个人再存：整份替换
    const newer = stored(A, '2026-12-08', { epic: 1 }, '2026-12-09');
    await s.put(newer);
    assert.strictEqual(f.rows.size, 1);
    assert.deepStrictEqual(await s.get(A), newer);
    assert.deepStrictEqual(f.queries[3].options, { onConflict: 'contributor' });
    // 第二个人；列表按编号排好序，按 range 分页
    const second = stored(B, '2026-12-08', { common: 4 }, '2026-12-09');
    await s.put(second);
    assert.deepStrictEqual((await s.list(0, 10)).map((d) => d._id), [A, B]);
    let last = f.queries[f.queries.length - 1];
    assert.deepStrictEqual([last.method, last.order, last.range, last.single], ['GET', 'contributor', [0, 9], undefined]);
    assert.deepStrictEqual(await s.list(1, 1), [second]);
    last = f.queries[f.queries.length - 1];
    assert.deepStrictEqual([last.range, last.columns.slice().sort()], [[1, 1], ['contributor', 'data', 'received']]);
    // 删除：返回删了几行
    assert.strictEqual(await s.remove(B), 1);
    assert.strictEqual(await s.remove(B), 0);
    assert.strictEqual(f.queries[f.queries.length - 2].method, 'DELETE');
    assert.strictEqual(await s.get(B), null);
  });
  await check('S2 PostgreSQL：数据库报错 → SDK 返回的 { error } 变成抛出（码前面加 PG）；最外层回 500，日志只有错误码和一句说明', async () => {
    const f = fakeDb();
    const s = app.pgStore(f.db);
    f.fail = { message: 'permission denied for table tappo_submissions', details: 'x'.repeat(500), hint: '改一下权限', code: '42501' };
    await assert.rejects(s.get(A), (e) => e.code === 'PG42501' && e.message === 'permission denied for table tappo_submissions');
    await assert.rejects(s.list(0, 10), (e) => e.code === 'PG42501');
    await assert.rejects(s.put(stored(A, '2026-12-07', { rare: 1 })), (e) => e.code === 'PG42501');
    assert.strictEqual(f.rows.size, 0);                           // 报错的那次没有真的写进去
    await assert.rejects(get(s), (e) => e.code === 'PG42501');    // handle 自己不兜底
    // 最外层（serve）兜底：回 500，日志里只有错误码和 message，没有 details / hint
    const logged = [];
    const original = console.error;
    console.error = (...parts) => { logged.push(parts.join(' ')); };
    try {
      const r = await app.serve({ httpMethod: 'GET' }, () => s);
      assert.deepStrictEqual([r.statusCode, parsed(r)], [500, { ok: false, reason: '服务器内部错误' }]);
      const p = await app.serve({ httpMethod: 'POST', body: JSON.stringify(make(A, '2026-12-07', { rare: 1 })) }, () => s);
      assert.deepStrictEqual([p.statusCode, parsed(p)], [500, { ok: false, reason: '服务器内部错误' }]);
      // 数据库正常时 serve 就是个透明的外壳
      f.fail = null;
      assert.strictEqual(parsed(await app.serve({ httpMethod: 'GET' }, () => s)).ok, true);
    } finally {
      console.error = original;
    }
    assert.strictEqual(logged.length, 2);
    assert.ok(logged.every((line) => line.includes('PG42501') && line.includes('permission denied for table')));
    assert.ok(!logged.join('\n').includes('xxxx') && !logged.join('\n').includes('改一下权限'));
  });
  await check('S3 PostgreSQL：接口接到它上面整条走通 —— 提交、覆盖、更旧的不计、合起来算总账、翻页', async () => {
    const f = fakeDb();
    const s = app.pgStore(f.db);
    assert.deepStrictEqual(parsed(await get(s)), { ok: true, merged: rules.sumExports(new Map()) });
    assert.strictEqual(parsed(await post(s, make(A, '2026-12-07', { rare: 2, common: 8 }, 1))).stored, true);
    assert.strictEqual(parsed(await post(s, make(A, '2026-12-07', { rare: 1 }))).stored, false);
    assert.strictEqual(parsed(await post(s, make(B, '2026-12-08', { epic: 3 }))).stored, true);
    const body = parsed(await get(s));
    assert.strictEqual(body.merged.contributors, 2);
    assert.strictEqual(body.merged.total, 13);
    assert.deepStrictEqual(body.merged, rules.sumExports(rules.pickLatest([await s.get(A), await s.get(B)])));
    // 人多到要翻页：一行一行都读到，一个不少，一个不重（游标分页：contributor > 上一页末尾，
    // 不再用无界 OFFSET——并发删除时 OFFSET 会漏行，游标不会）
    for (let i = 0; i < 450; i++) await s.put(stored(i.toString(16).padStart(16, '0'), '2026-12-07', { common: 1 }));
    const pages = parsed(await get(s)).merged;
    assert.strictEqual(pages.contributors, 452);
    assert.strictEqual(pages.total, 13 + 450);
    const pageQueries = f.queries.filter((q) => q.method === 'GET' && q.gt.length).slice(-3);   // 最后一次汇总的 3 页
    assert.strictEqual(f.queries.filter((q) => q.method === 'GET' && q.gt.length).length >= 3, true);
    assert.ok(pageQueries.every((q) => q.range[0] === 0));                    // 每页都从头取 limit 条
    assert.deepStrictEqual(pageQueries.map((q) => q.gt[0][1]),                // 游标接着上一页末尾
      ['', '00000000000000c7', '000000000000018f']);
  });

  // ============================ T. 第 3 批：并发写 / 缓存失效 / 404 / single-flight ============================
  await check('T1 并发提交的 TOCTOU：读-比-写的窗口里旧份晚到也不再覆盖新份（原子条件写）。'
    + '旧 1、并发 5 与 4：无论到达顺序，库里最终留 5；新份拿 stored=true、旧份拿 stored=false', async () => {
    const old1 = make(A, '2026-12-07', { common: 1 });   // 同日更少箱数 = 更旧（日期早于 FIRST_DAY 的过不了校验）
    const big5 = make(A, '2026-12-07', { common: 5 });
    const back4 = make(A, '2026-12-07', { common: 4 });
    // 顺序一：新份先到，旧份后到 → 旧份 stored=false
    const s1 = fresh();
    await post(s1, big5);
    const late = parsed(await post(s1, old1));
    assert.strictEqual(late.stored, false);
    assert.strictEqual((await s1.get(A)).recorded, 5);
    // 顺序二：并发（Promise.all）按到达顺序 old1 → big5 → back4：
    // old1 首写采用、big5 覆盖采用、back4 更旧拒绝——stored 逐一可判定（原子条件写下
    // 结果与到达顺序一一对应，不存在「后写的无条件覆盖」）
    const s2 = fresh();
    const outs = await Promise.all([post(s2, old1), post(s2, big5), post(s2, back4)]);
    const flags = outs.map((r) => JSON.parse(r.body).stored);
    assert.deepStrictEqual(flags, [true, true, false]);
    const kept = await s2.get(A);
    assert.strictEqual(kept.recorded, 5);                       // big5 胜出（同日箱数多）
    assert.strictEqual(parsed(await get(s2)).merged.total, 5);
    // 顺序三：同一位新贡献者的两份并发【首写】（都从空表出发，两个到达顺序都试）——
    // 条件 UPSERT 的语义：无论谁先落盘，最终留新份
    const s3 = fresh();
    await Promise.all([post(s3, back4), post(s3, big5)]);
    assert.strictEqual((await s3.get(A)).recorded, 5);
    const s4 = fresh();
    await Promise.all([post(s4, big5), post(s4, back4)]);       // 反向首写顺序
    assert.strictEqual((await s4.get(A)).recorded, 5);
  });
  await check('T1b 同分允许改 UID 记号：同一天同样箱数再提交（带记号）→ stored=true 且记号更新', async () => {
    const s = fresh();
    await post(s, withHint(make(A, '2026-12-07', { rare: 2 }), '11111'));
    const again = parsed(await post(s, withHint(make(A, '2026-12-07', { rare: 2 }), '22222')));
    assert.strictEqual(again.stored, true);
    assert.strictEqual((await s.get(A)).uid_hint, '22222');
  });
  await check('T2 写入成功后立即失效 badgeOf 缓存：POST stored=true 之后马上看图是新数字；'
    + 'stored=false 的旧份与被拒（400）的提交都【不动缓存】——用读表计数证明', async () => {
    const s = fresh();
    let reads = 0;
    const counting = { get: (id) => s.get(id), put: (d) => s.put(d), putIfNewer: (d, f) => s.putIfNewer(d, f),
      remove: (id) => s.remove(id), list: (skip, limit) => s.list(skip, limit),
      listAfter: async (after, limit) => { reads++; return s.listAfter(after, limit); } };
    const t0 = Date.UTC(2026, 11, 8, 4);
    await app.handle({ httpMethod: 'POST', body: JSON.stringify(make(A, '2026-12-08', { rare: 2 })) },
      counting, t0);
    const first = await app.handle({ httpMethod: 'GET', path: '/tappo-odds/badge.svg' }, counting, t0 + 1);
    assert.ok(first.body.includes('1 位贡献者'));
    // stored=false 的旧份：不失效缓存
    const stale = parsed(await app.handle({ httpMethod: 'POST',
      body: JSON.stringify(make(A, '2026-12-07', { rare: 1 })) }, counting, t0 + 2000));
    assert.strictEqual(stale.stored, false);
    // 400 被拒的提交：不失效缓存
    const rejected = await app.handle({ httpMethod: 'POST', body: JSON.stringify({ junk: 1 }) },
      counting, t0 + 3000);
    assert.strictEqual(rejected.statusCode, 400);
    let before = reads;                     // 提交自身算汇总也会读表：只量【看图】那次有没有重读
    const still = await app.handle({ httpMethod: 'GET', path: '/badge.svg' }, counting, t0 + 4000);
    assert.ok(still.body.includes('1 位贡献者'));
    assert.strictEqual(reads, before, '缓存没被清：不动缓存的提交之后看图不重读表');
    // stored=true：失效 → 重读出新数字
    await app.handle({ httpMethod: 'POST', body: JSON.stringify(make(B, '2026-12-08', { rare: 2 })) },
      counting, t0 + 5000);
    before = reads;
    const fresh2 = await app.handle({ httpMethod: 'GET', path: '/badge.svg' }, counting, t0 + 6000);
    assert.ok(fresh2.body.includes('2 位贡献者'), '写后立即出新图（不用等 TTL）');
    assert.strictEqual(reads, before + 1, '写成功后缓存已失效：看图重读了一次表');
  });
  await check('T2b DELETE 删掉数据后图片缓存同样立即失效', async () => {
    const s = fresh();
    await post(s, make(A, '2026-12-07', { rare: 1 }));
    await post(s, make(B, '2026-12-07', { rare: 2 }));
    const t0 = Date.UTC(2026, 11, 8, 4);
    await app.handle({ httpMethod: 'GET', path: '/badge.svg' }, s, t0);
    process.env.ADMIN_KEY = 's3cret';
    try {
      await app.handle({ httpMethod: 'DELETE', queryStringParameters: { contributor: B },
        headers: { 'X-Admin-Key': 's3cret' } }, s, t0 + 1000);
      const after = await app.handle({ httpMethod: 'GET', path: '/badge.svg' }, s, t0 + 2000);
      assert.ok(after.body.includes('1 位贡献者'), '删除后立即回到 1 位');
    } finally {
      delete process.env.ADMIN_KEY;
    }
  });
  await check('T3 严格路由 404：白名单之外的子路径回标准 404（不再落回 GET 触发全表扫描回 200）', async () => {
    const s = fresh();
    await post(s, make(A, '2026-12-07', { rare: 1 }));
    for (const [event, ctx] of [
      [{ httpMethod: 'GET', path: '/tappo-odds/favicon.ico' }, undefined],
      [{ httpMethod: 'GET', path: '/favicon.ico' }, undefined],
      [{ httpMethod: 'GET', path: '/tappo-odds/api/v2/totals' }, undefined],
      [{}, v2('GET', '/tappo-odds/favicon.ico')]]) {
      const r = await app.handle(event, s, NOW, ctx);
      assert.deepStrictEqual([r.statusCode, parsed(r).ok], [404, false]);
    }
    // 白名单内的照常
    assert.strictEqual((await get(s)).statusCode, 200);
    assert.strictEqual((await app.handle({ httpMethod: 'GET', path: '/badge.svg' }, s, NOW)).statusCode, 200);
  });
  await check('T4 badgeKeeper single-flight：缓存过期的一瞬来了几个并发请求只读一次表', async () => {
    const s = fresh();
    await post(s, make(A, '2026-12-07', { rare: 1 }));
    let reads = 0;
    const counting = { get: (id) => s.get(id), put: (d) => s.put(d), remove: (id) => s.remove(id),
      list: (skip, limit) => s.list(skip, limit),
      listAfter: async (after, limit) => { reads++; return s.listAfter(after, limit); } };
    const draw = app.badgeKeeper(600000);
    const t0 = Date.UTC(2026, 11, 8, 4);
    const outs = await Promise.all([draw(counting, t0), draw(counting, t0), draw(counting, t0)]);
    assert.strictEqual(reads, 1, '三个并发只读一次表');
    assert.ok(new Set(outs.map((o) => o.body)).size === 1);
  });
  await check('T5 pgStore.putIfNewer 走 rpc（tappo_upsert_latest），比较口径与 rules 一致', async () => {
    const f = fakeDb();
    const s = app.pgStore(f.db);
    const doc = (day, total, hint) => Object.assign({ _id: A, received: '2026-12-08' },
      make(A, day, { common: total }), hint ? { uid_hint: hint } : {});
    assert.strictEqual(await s.putIfNewer(doc('2026-12-07', 1), rules.isNewerOrEqual), true);
    assert.strictEqual(await s.putIfNewer(doc('2026-12-01', 9), rules.isNewerOrEqual), false);   // 更旧：不覆盖
    assert.strictEqual(await s.putIfNewer(doc('2026-12-07', 1, '99999'), rules.isNewerOrEqual), true); // 同分：改记号
    const row = f.rows.get(A);
    assert.strictEqual(row.data.recorded, 1);
    assert.strictEqual(row.data.uid_hint, '99999');
    const rpcs = f.queries.filter((q) => q.method === 'RPC');
    assert.strictEqual(rpcs.length, 3);
    assert.ok(rpcs.every((q) => q.fn === 'tappo_upsert_latest'));
    // 假 rpc 只认这一个函数（换别的函数名会 throw）；参数三件齐全且不夹带 _id/received 进 data
    assert.ok(rpcs.every((q) => Object.keys(q.params).sort().join(',') === 'p_contributor,p_data,p_received'));
    assert.ok(rpcs.every((q) => !('_id' in q.params.p_data) && !('received' in q.params.p_data)));
  });

  await check('T6 在途读期间 invalidate（同一个缓存实例，经 app.handle 走全局 badgeOf）：'
    + '看图请求的读表卡在半路，并发 POST stored=true 触发 invalidate——卡住的请求不抛 500，'
    + '放行后下一次看图必重读出新数字（在途旧读不回填缓存）。撤掉 gen 保护或改回读 kept.body 本测试必失败', async () => {
    const s = fresh();
    await post(s, make(A, '2026-12-08', { rare: 1 }));
    let openGate;
    const gate = new Promise((r) => { openGate = r; });
    const gated = { get: (id) => s.get(id), put: (d) => s.put(d), putIfNewer: (d, f) => s.putIfNewer(d, f),
      remove: (id) => s.remove(id), list: (skip, limit) => s.list(skip, limit),
      // 先把【此刻的旧表】读进手里、再挂到门闩上：放行时它交出的是写前的旧数据
      // （正是「在途读」的真实形态：数据已到手、缓存还没回填）
      listAfter: async (after, limit) => {
        const out = await s.listAfter(after, limit);
        if (gate) await gate;
        return out;
      } };
    const t0 = Date.UTC(2026, 11, 8, 4);
    // 看图走 app.handle → 全局 badgeOf（生产用的那一个缓存实例）：开画后它的读表
    // 立刻拿到旧数据（1 位），然后挂在门闩上等回填
    const pending = app.handle({ httpMethod: 'GET', path: '/tappo-odds/badge.svg' }, gated, t0);
    await new Promise((r) => setImmediate(r));           // 等 handle 把旧数据读进手里
    // 并发写入第 2 位（走真 store）→ handle 里 stored=true → invalidate 作用在同一个缓存上
    await app.handle({ httpMethod: 'POST', body: JSON.stringify(make(B, '2026-12-08', { rare: 9 })) },
      s, t0 + 500);
    openGate();                                          // 放行在途读：它交出旧数据（1 位）
    const out = await pending;                           // 不崩（200），正文是它自己拿到的局部变量
    assert.ok(out.statusCode === 200 && out.body.includes('1 位贡献者'));
    // 在途旧读不得回填缓存：下一次看图（还在 TTL 内也）必须重读出新数字
    const next = await app.handle({ httpMethod: 'GET', path: '/badge.svg' }, s, t0 + 1000);
    assert.ok(next.statusCode === 200 && next.body.includes('2 位贡献者'),
      '下一次看图是新数字（在途旧读没把旧图锁 10 分钟）');
  });
  await check('T6b 在途读期间 DELETE 也 invalidate（同一缓存实例）：不崩、不回填', async () => {
    const s = fresh();
    await post(s, make(A, '2026-12-08', { rare: 1 }));
    await post(s, make(B, '2026-12-08', { rare: 2 }));
    let openGate;
    const gate = new Promise((r) => { openGate = r; });
    const gated = { get: (id) => s.get(id), put: (d) => s.put(d), putIfNewer: (d, f) => s.putIfNewer(d, f),
      remove: (id) => s.remove(id), list: (skip, limit) => s.list(skip, limit),
      listAfter: async (after, limit) => { if (gate) await gate; return s.listAfter(after, limit); } };
    const t0 = Date.UTC(2026, 11, 8, 4);
    const pending = app.handle({ httpMethod: 'GET', path: '/badge.svg' }, gated, t0);
    await new Promise((r) => setImmediate(r));
    process.env.ADMIN_KEY = 's3cret';
    try {
      await app.handle({ httpMethod: 'DELETE', queryStringParameters: { contributor: B },
        headers: { 'X-Admin-Key': 's3cret' } }, s, t0 + 500);   // removed>0 → invalidate
    } finally {
      delete process.env.ADMIN_KEY;
    }
    openGate();
    const out = await pending;
    assert.strictEqual(out.statusCode, 200);
    const next = await app.handle({ httpMethod: 'GET', path: '/badge.svg' }, s, t0 + 1000);
    assert.ok(next.body.includes('1 位贡献者'), '删除后下一次看图已回到 1 位');
  });
  await check('T6c 未知子路径的 OPTIONS 也回 404（不再 204）', async () => {
    const s = fresh();
    const r = await app.handle({}, s, NOW, v2('OPTIONS', '/tappo-odds/favicon.ico'));
    assert.deepStrictEqual([r.statusCode, parsed(r).ok], [404, false]);
    const ok = await app.handle({}, s, NOW, v2('OPTIONS', '/tappo-odds'));
    assert.strictEqual(ok.statusCode, 204);              // 根路径的 OPTIONS 照常
  });

  const failed = results.filter(([, ok]) => !ok).map(([n]) => n);
  console.log(`\n${results.length - failed.length}/${results.length} 通过` + (failed.length ? `，失败: ${failed.join('；')}` : ''));
  process.exit(failed.length ? 1 : 0);
})().catch((e) => {
  console.error('测试脚本自己出错了：', e);
  process.exit(2);
});
