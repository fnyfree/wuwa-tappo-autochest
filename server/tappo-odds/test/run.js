'use strict';
// tappo-odds 的本地测试：不需要云开发账号、不装依赖、不联网。数据库换成内存版。
// 用法：node test/run.js   （python tests/test_server.py 也会调用它，并另外和 Python 那边对拍）

const assert = require('assert');
const rules = require('../rules');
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

// 内存版"数据库"：集合一开始不存在，第一次用要报"集合不存在"
function memoryRaw() {
  const docs = new Map();
  const state = { exists: false, creates: 0, calls: 0 };
  const need = () => {
    state.calls++;
    if (!state.exists) {
      const e = new Error('collection not exists');
      e.code = 'DATABASE_COLLECTION_NOT_EXIST';
      throw e;
    }
  };
  state.raw = {
    createCollection: async () => { state.creates++; state.exists = true; return { requestId: 'r' }; },
    get: async (id) => { need(); return docs.get(String(id)) || null; },
    put: async (doc) => { need(); docs.set(String(doc._id), clone(doc)); return { updated: 1 }; },
    remove: async (id) => { need(); return docs.delete(String(id)) ? 1 : 0; },
    list: async (skip, limit) => { need(); return [...docs.values()].slice(skip, skip + limit).map(clone); },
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

  // ============================ H. 接口 ============================
  await check('H1 还没有任何人提交：GET 返回 200、ok、0 位贡献者、全是 0；集合不存在就顺手建一个', async () => {
    const s = fresh();
    const r = await get(s);
    assert.strictEqual(r.statusCode, 200);
    assert.deepStrictEqual(parsed(r), { ok: true, merged: rules.sumExports(new Map()) });
    assert.ok(/application\/json/.test(r.headers['Content-Type']));
    assert.strictEqual(mem.creates, 1);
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
    assert.strictEqual(mem.creates, 1);                        // 建过一次就够了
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

  // ============================ S. 存储 ============================
  await check('S1 存储：集合不存在 → 建一次、重来一次就成功；之后不再报；别的错误原样抛出、不重试', async () => {
    const s = fresh();
    assert.deepStrictEqual(await s.list(0, 10), []);
    await s.put({ _id: A, x: 1 });
    assert.deepStrictEqual(await s.get(A), { _id: A, x: 1 });
    assert.strictEqual(await s.remove('nope'), 0);
    assert.strictEqual(mem.creates, 1);
    assert.strictEqual(mem.calls, 5);                          // 四个操作，加上第一次查询失败后重来的一次
    let calls = 0;
    const boom = new Error('network'); boom.code = 'ECONNRESET';
    const s2 = app.makeStore({ createCollection: async () => { calls++; }, get: async () => { calls++; throw boom; },
      put: async () => { calls++; }, remove: async () => { calls++; return 0; }, list: async () => { calls++; return []; } });
    await assert.rejects(s2.get('x'), boom);
    assert.strictEqual(calls, 1);                              // 不是"集合不存在"：没有去建集合，也没有重试
  });
  await check('S2 存储：建集合本身失败 → 原样抛出，不再重试', async () => {
    const denied = new Error('denied'); denied.code = 'ACCESS_DENIED';
    const absent = () => { const e = new Error('collection not exists'); e.code = 'DATABASE_COLLECTION_NOT_EXIST'; throw e; };
    let gets = 0;
    const s = app.makeStore({ createCollection: async () => { throw denied; }, get: async () => { gets++; absent(); },
      put: async () => absent(), remove: async () => absent(), list: async () => absent() });
    await assert.rejects(s.get('x'), denied);
    assert.strictEqual(gets, 1);
  });

  const failed = results.filter(([, ok]) => !ok).map(([n]) => n);
  console.log(`\n${results.length - failed.length}/${results.length} 通过` + (failed.length ? `，失败: ${failed.join('；')}` : ''));
  process.exit(failed.length ? 1 : 0);
})().catch((e) => {
  console.error('测试脚本自己出错了：', e);
  process.exit(2);
});
