'use strict';
// 「社区总概率」服务端的校验与合并规则，和工具里的 odds.py 一一对应
// （tests/test_server.py 会拿同一批数据让 Python 和这里各算一遍对拍）。
// 这里只放纯函数：不碰数据库、不碰云开发的 SDK，方便在本地测。

const SCHEMA = 1;
const MAX_COUNT = 1000000;      // 一天最多 96 箱，一百万箱要一万多天
const MAX_PER_DAY = 96;         // 左右各 48 箱（每箱冷却 30 分钟）：一天物理上开不出更多
const ORDER = ['epic', 'rare', 'uncommon', 'common'];
const TYPES = ['character_skin', 'accessory', 'emote'];
const SIDES = ['left', 'right'];
const UNKNOWN_MONTH = 'unknown';
const FIRST_DAY = '2026-12-07'; // 去敏导出是 1.2.0 才有的：日期更早的一定不是这个工具导出的
const FIRST_MONTH = '2026-12';  // 开箱记录是 1.1.0 才有的
const EXPORT_KEYS = ['schema', 'tool', 'generated', 'contributor', 'recorded', 'unidentified',
  'rarity', 'by_type', 'by_side', 'new_vs_duplicate', 'by_month'];
// 可选的键：uid_hint = 游戏 UID 的首两位 + 末三位（5 个数字）。提交的人自己选要不要带；
// 只是给人看的记号，不用来去重（5 位数字会撞：两个人带上一样的记号时不能当成同一个人）
const OPTIONAL_KEYS = ['uid_hint'];
const MERGED_KEYS = ['contributors', 'total', 'unidentified', 'rarity', 'type', 'side', 'new', 'duplicate', 'month'];
const MAX_MEMBERS = 2000;        // 名单最多列这么多位（带的 UID 记号的贡献者一般远不到这个数）

const DATE_RE = /^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$/;
const MONTH_RE = /^\d{4}-(0[1-9]|1[0-2])$/;
const CONTRIBUTOR_RE = /^[0-9a-f]{16}$/;
const UID_HINT_RE = /^\d{5}$/;
// 和 Python 的 [\w.\- ]{1,60} 对应：\w = 文字、数字、下划线（两边都认 Unicode 的字母和数字）
const TOOL_RE = /^[\p{L}\p{N}_.\- ]{1,60}$/u;

const isObject = (x) => x !== null && typeof x === 'object' && !Array.isArray(x);
const isCount = (x) => Number.isInteger(x) && x >= 0;

// {键: 非负整数}，键只能出现在 allowed 里；不合格返回 null。
// 值为 0 的键直接丢弃（和 Python 侧 odds._count_block 的口径一致）：一个「非空但合计为 0」
// 的小计块会在渲染侧触发除零——在门口就把它化成空块（合计不变，旧数据照常能过）
function countBlock(obj, allowed) {
  if (!isObject(obj)) return null;
  const out = {};
  for (const key of Object.keys(obj)) {
    if (!allowed.includes(key) || !isCount(obj[key])) return null;
    if (obj[key] > 0) out[key] = obj[key];
  }
  return out;
}

// {外层键: {内层键: 非负整数}}；不合格返回 null
function nested(obj, outer, inner) {
  if (!isObject(obj)) return null;
  const out = {};
  for (const key of Object.keys(obj)) {
    if (!outer.includes(key)) return null;
    const clean = countBlock(obj[key], inner);
    if (clean === null) return null;
    out[key] = clean;
  }
  return out;
}

// by_month 里某一个月：{类型: {颜色: 非负整数}}；不合格返回 null
function countBlockTypes(block) {
  if (!isObject(block)) return null;
  const out = {};
  for (const typ of Object.keys(block)) {
    if (!TYPES.includes(typ)) return null;
    const clean = countBlock(block[typ], ORDER);
    if (clean === null) return null;
    out[typ] = clean;
  }
  return out;
}

const total = (blocks) => Object.values(blocks).reduce((sum, b) => sum + Object.values(b).reduce((x, y) => x + y, 0), 0);
const totalMonths = (blocks) => Object.values(blocks).reduce((sum, b) => sum + total(b), 0);
// {键: {颜色: 数量}} 按颜色加总 → {颜色: 数量}（和 Python 的 odds._color_totals 一致）
const colorTotals = (blocks) => {
  const out = {};
  for (const block of Object.values(blocks)) {
    for (const [r, n] of Object.entries(block)) out[r] = (out[r] || 0) + n;
  }
  return out;
};
// by_month（三层）按颜色加总 → {颜色: 数量}
const colorTotalsMonths = (blocks) => {
  const out = {};
  for (const block of Object.values(blocks)) {
    for (const [r, n] of Object.entries(colorTotals(block))) out[r] = (out[r] || 0) + n;
  }
  return out;
};
// 各维度按颜色加总后必须和总表（rarity）逐色相等，新增+重复也逐色不得超过总表。
// 只比总数不够：总数相同、颜色互相挪动的矛盾数据照样是坏文件。返回拒收原因或 null
function checkColorConsistency(clean, typeKey, sideKey, monthKey, nvdKey) {
  const rarity = clean.rarity;
  const dims = [[typeKey, colorTotals(clean[typeKey])], [sideKey, colorTotals(clean[sideKey])],
    [monthKey, colorTotalsMonths(clean[monthKey])]];
  for (const [name, per] of dims) {
    for (const r of ORDER) {
      if ((per[r] || 0) !== (rarity[r] || 0)) return { reason: `${name} 的 ${r} 箱数和 rarity 对不上` };
    }
  }
  const nvd = clean[nvdKey] || {};
  for (const r of ORDER) {
    if (((nvd.new || {})[r] || 0) + ((nvd.duplicate || {})[r] || 0) > (rarity[r] || 0)) {
      return { reason: `新增 + 重复 的 ${r} 箱数比 rarity 还多` };
    }
  }
  return null;
}
const withCommas = (n) => n.toLocaleString('en-US');

function isRealDate(s) {
  const [y, m, d] = s.split('-').map(Number);
  const leap = (y % 4 === 0 && y % 100 !== 0) || y % 400 === 0;
  return d <= [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][m - 1];
}

// 这一天按北京时间算（使用者都在这个时区；和 odds.py 里"今天 + 2 天"的宽限对得上）
function dayInBeijing(now) {
  return new Date(now + 8 * 3600 * 1000).toISOString().slice(0, 10);
}

function shiftDays(day, n) {
  const t = new Date(Date.UTC(+day.slice(0, 4), +day.slice(5, 7) - 1, +day.slice(8, 10) + n));
  return t.toISOString().slice(0, 10);
}

const daysBetween = (a, b) => Math.round((Date.parse(b + 'T00:00:00Z') - Date.parse(a + 'T00:00:00Z')) / 86400000);

// 检查一份交上来的导出 → { clean }（规范化后的内容）或 { reason }（不合格的原因）。
// 导出是别人交上来的，不可信：只认约定的键和非负整数，多出来的键一律不要（可选的 uid_hint 只认 5 个数字）。
// 原因里只说哪一块不对，不回显文件里的内容
function checkExport(obj, now = Date.now()) {
  if (!isObject(obj)) return { reason: '不是一个 JSON 对象' };
  const keys = Object.keys(obj);
  if (!EXPORT_KEYS.every((k) => keys.includes(k)) || !keys.every((k) => EXPORT_KEYS.includes(k) || OPTIONAL_KEYS.includes(k))) {
    return { reason: '顶层的键和约定不一致（多了或少了）' };
  }
  if (!Number.isInteger(obj.schema) || obj.schema !== SCHEMA) {
    return { reason: `schema 不是 ${SCHEMA}（别的工具，或不兼容的版本）` };
  }
  if (typeof obj.tool !== 'string' || !TOOL_RE.test(obj.tool)) return { reason: 'tool 字段的写法不对' };
  if (typeof obj.generated !== 'string' || !DATE_RE.test(obj.generated)) return { reason: 'generated 不是 YYYY-MM-DD' };
  if (!isRealDate(obj.generated)) return { reason: 'generated 不是一个真实存在的日期' };
  if (!(FIRST_DAY <= obj.generated && obj.generated <= shiftDays(dayInBeijing(now), 2))) {
    return { reason: 'generated 的日期不合理：早于这个功能出现的日子，或者在未来' };
  }
  if (typeof obj.contributor !== 'string' || !CONTRIBUTOR_RE.test(obj.contributor)) {
    return { reason: 'contributor 不是 16 位十六进制' };
  }
  for (const key of ['recorded', 'unidentified']) {
    if (!isCount(obj[key])) return { reason: `${key} 不是非负整数` };
    if (obj[key] > MAX_COUNT) return { reason: `${key} 大得离谱（超过了 ${withCommas(MAX_COUNT)}）` };
  }
  const span = daysBetween(FIRST_DAY, obj.generated) + 1;     // 从有记录的第一天到导出那天，一共多少天
  if (obj.recorded + obj.unidentified > MAX_PER_DAY * span) {
    // 接口是匿名的：这一条挡住"一天开出一万箱"那种编出来的数据
    return { reason: `箱数超过了上限（每天最多 ${MAX_PER_DAY} 箱，${span} 天最多 ${withCommas(MAX_PER_DAY * span)} 箱）` };
  }

  const clean = {};
  for (const k of EXPORT_KEYS.slice(0, 6)) clean[k] = obj[k];
  clean.rarity = countBlock(obj.rarity, ORDER);
  clean.by_type = nested(obj.by_type, TYPES, ORDER);
  clean.by_side = nested(obj.by_side, SIDES, ORDER);
  clean.new_vs_duplicate = (isObject(obj.new_vs_duplicate)
    && Object.keys(obj.new_vs_duplicate).every((k) => k === 'new' || k === 'duplicate'))
    ? nested(obj.new_vs_duplicate, ['new', 'duplicate'], ORDER) : null;
  for (const name of ['rarity', 'by_type', 'by_side', 'new_vs_duplicate']) {
    if (clean[name] === null) return { reason: `${name} 不合格：只能有约定的键，值只能是非负整数` };
  }

  const months = obj.by_month;
  if (!isObject(months) || !Object.keys(months).every((m) => m === UNKNOWN_MONTH || MONTH_RE.test(m))) {
    return { reason: 'by_month 的月份不是 YYYY-MM' };
  }
  if (!Object.keys(months).every((m) => m === UNKNOWN_MONTH || (FIRST_MONTH <= m && m <= obj.generated.slice(0, 7)))) {
    return { reason: 'by_month 里有不合理的月份：早于记录功能出现的月份，或者晚于导出当月' };
  }
  clean.by_month = {};
  for (const m of Object.keys(months)) {
    const block = countBlockTypes(months[m]);
    if (block === null) return { reason: `by_month 里 ${m} 不合格` };
    clean.by_month[m] = block;
  }

  // 各个小计必须和总数对得上：对不上的文件要么是坏的，要么是改过的
  const recorded = clean.recorded;
  const sums = [['rarity', total({ r: clean.rarity })], ['by_type', total(clean.by_type)],
    ['by_side', total(clean.by_side)], ['by_month', totalMonths(clean.by_month)]];
  for (const [name, n] of sums) {
    if (n !== recorded) return { reason: `${name} 的箱数合计和 recorded 对不上` };
  }
  if (total({ n: clean.new_vs_duplicate.new || {}, d: clean.new_vs_duplicate.duplicate || {} }) > recorded) {
    return { reason: '新增 + 重复 比 recorded 还多' };
  }
  // 分颜色也要对得上（和 Python 的 odds._check_color_consistency 同口径）
  const why = checkColorConsistency(clean, 'by_type', 'by_side', 'by_month', 'new_vs_duplicate');
  if (why) return why;
  if (obj.uid_hint !== undefined) {
    if (typeof obj.uid_hint !== 'string' || !UID_HINT_RE.test(obj.uid_hint)) return { reason: 'uid_hint 不是 5 个数字' };
    clean.uid_hint = obj.uid_hint;
  }
  return { clean };
}

// a 不比 b 旧（按导出日期、再按箱数）：同一个人的两份，新的那份才算数
function isNewerOrEqual(a, b) {
  return a.generated > b.generated || (a.generated === b.generated && a.recorded >= b.recorded);
}

// 一批已通过校验的导出 → Map {贡献者编号: 这个人最新的一份}。和 odds.pick_latest 一样：
// 严格更新才替换，所以同一天的两份里先遇到的那份留着
function pickLatest(list) {
  const latest = new Map();
  for (const e of list) {
    const old = latest.get(e.contributor);
    if (old === undefined || (e.generated > old.generated
      || (e.generated === old.generated && e.recorded > old.recorded))) {
      latest.set(e.contributor, e);
    }
  }
  return latest;
}

// pickLatest() 的结果逐项相加 → 汇总（结构和 odds.sum_exports() 的一样）
function sumExports(latest) {
  const list = [...latest.values()];
  const merged = { contributors: list.length, total: 0, unidentified: 0, rarity: {}, type: {},
    side: { left: {}, right: {} }, new: {}, duplicate: {}, month: {} };
  const add = (dst, src) => { for (const k of Object.keys(src)) dst[k] = (dst[k] || 0) + src[k]; };
  for (const e of list) {
    merged.total += e.recorded;
    merged.unidentified += e.unidentified;
    add(merged.rarity, e.rarity);
    for (const typ of Object.keys(e.by_type)) add(merged.type[typ] || (merged.type[typ] = {}), e.by_type[typ]);
    for (const side of SIDES) add(merged.side[side], e.by_side[side] || {});
    for (const kind of ['new', 'duplicate']) add(merged[kind], e.new_vs_duplicate[kind] || {});
    for (const m of Object.keys(e.by_month)) {
      const block = merged.month[m] || (merged.month[m] = {});
      for (const typ of Object.keys(e.by_month[m])) add(block[typ] || (block[typ] = {}), e.by_month[m][typ]);
    }
  }
  return merged;
}

// 带了 UID 记号的贡献者的名单：[{uid_hint, recorded}]，箱数多的在前，一样多按记号排。
// 要的人（请求头 x-tappo-members: 1）才随汇总一起回；不带记号的人不出现，所以这份名单比总人数短是正常的
function members(latest) {
  const list = [...latest.values()].filter((e) => UID_HINT_RE.test(e.uid_hint || ''))
    .map((e) => ({ uid_hint: e.uid_hint, recorded: e.recorded }));
  list.sort((a, b) => b.recorded - a.recorded || (a.uid_hint < b.uid_hint ? -1 : a.uid_hint > b.uid_hint ? 1 : 0));
  return list.slice(0, MAX_MEMBERS);
}

module.exports = { SCHEMA, ORDER, TYPES, SIDES, MERGED_KEYS, OPTIONAL_KEYS, MAX_MEMBERS, UID_HINT_RE, checkExport,
  isNewerOrEqual, pickLatest, sumExports, members, dayInBeijing };
