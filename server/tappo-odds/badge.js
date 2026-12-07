'use strict';
// 社区爆率的图片（SVG）：给 README、论坛帖子里引用 —— ![](https://…/tappo-odds/badge.svg)。
// 纯函数：汇总 + 时间 → 一段 SVG 文本。图上只有数字和这里写死的几句话，不出现任何交上来的原文。
// 中文靠看图的人自己机器上的字体；数字用等宽排法，所以中英文系统下都不会错位得太难看。

const ORDER = ['epic', 'rare', 'uncommon', 'common'];
const COLOR = { epic: '#f5b942', rare: '#b892ff', uncommon: '#59a7ff', common: '#6fd99a' };
const NAME = { epic: '金', rare: '紫', uncommon: '蓝', common: '绿' };
const Z95 = 1.959964;                     // 和 odds.py 的 Z95 一样
const WIDTH = 720;

// 和 odds.wilson 同一个公式：n 次里出现 k 次的占比的 Wilson 置信区间 → [下限, 上限]。n 为 0 时是 [0, 0]
function wilson(k, n, z = Z95) {
  if (!n) return [0, 0];
  const p = k / n, z2 = z * z, d = 1 + z2 / n;
  const centre = (p + z2 / (2 * n)) / d;
  const half = z * Math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / d;
  // 区间必须包住占比本身：全中 / 全不中时，端点在浮点误差下可能比占比差出去一丁点
  return [Math.max(0, Math.min(centre - half, p)), Math.min(1, Math.max(centre + half, p))];
}

const pct = (x) => (x * 100).toFixed(1);
const num = (x) => Number(x || 0).toLocaleString('en-US');
const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
  .replace(/"/g, '&quot;');
// 北京时间，到分钟
const stamp = (now) => new Date(now + 8 * 3600 * 1000).toISOString().slice(0, 16).replace('T', ' ');
const text = (x, y, body, attrs) => `<text x="${x}" y="${y}" ${attrs}>${esc(body)}</text>`;

// 汇总（sumExports 的结构，可带 members）→ SVG
function render(merged, now = Date.now()) {
  const total = Number(merged.total) || 0;
  const top = 104, step = 44;
  const trackX = 196, trackW = 318;
  const rows = ORDER.map((r, i) => {
    const k = Number(merged.rarity[r]) || 0;
    const [lo, hi] = wilson(k, total);
    const y = top + i * step;
    const share = total ? k / total : 0;
    return `<rect x="28" y="${y}" width="44" height="26" rx="13" fill="${COLOR[r]}"/>`
      + text(50, y + 18, NAME[r], 'text-anchor="middle" font-size="15" font-weight="700" fill="#10141d"')
      + text(84, y + 20, total ? `${pct(share)}%` : '—', 'font-size="20" font-weight="700" fill="#e8ecf3"')
      + `<rect x="${trackX}" y="${y + 9}" width="${trackW}" height="8" rx="4" fill="#252d3d"/>`
      + (total ? `<rect x="${(trackX + lo * trackW).toFixed(1)}" y="${y + 9}" width="${Math.max(4, (hi - lo) * trackW).toFixed(1)}" height="8" rx="4" fill="${COLOR[r]}"/>` : '')
      + text(trackX + trackW + 14, y + 19, total ? `${pct(lo)}% ~ ${pct(hi)}%` : '还没有数据',
        'font-size="13" fill="#9aa6bb"')
      + text(WIDTH - 28, y + 19, `${num(k)} 箱`, 'text-anchor="end" font-size="13" fill="#c6cedb"');
  }).join('');
  const marked = Array.isArray(merged.members) ? merged.members.length : 0;
  const foot = top + ORDER.length * step + 12;
  const height = foot + 66;
  const subtitle = total
    ? `${num(merged.contributors)} 位贡献者 · ${num(total)} 箱认出内容${merged.unidentified ? `（另有 ${num(merged.unidentified)} 箱没认出）` : ''} · 更新于 ${stamp(now)}`
    : `还没有人提交 · 更新于 ${stamp(now)}`;
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${WIDTH}" height="${height}" viewBox="0 0 ${WIDTH} ${height}" role="img" aria-label="鸣潮 Tappo 宝箱社区爆率">`
    + `<rect width="${WIDTH}" height="${height}" rx="14" fill="#0f1420"/>`
    + `<rect x="0.5" y="0.5" width="${WIDTH - 1}" height="${height - 1}" rx="14" fill="none" stroke="#2a3346"/>`
    + `<g font-family="'Microsoft YaHei','PingFang SC','Noto Sans CJK SC','Source Han Sans SC',sans-serif">`
    + text(28, 40, '鸣潮 Tappo 宝箱 · 社区爆率', 'font-size="20" font-weight="700" fill="#e8ecf3"')
    + text(28, 68, subtitle, 'font-size="13" fill="#9aa6bb"')
    + text(28, 86, '各颜色占比和 95% 置信区间', 'font-size="12" fill="#6f7c93"')
    + rows
    + text(28, foot + 22, `新增 ${num(merged.new && Object.values(merged.new).reduce((a, b) => a + b, 0))} 箱 / 重复 `
      + `${num(merged.duplicate && Object.values(merged.duplicate).reduce((a, b) => a + b, 0))} 箱 · 带 UID 记号的 ${num(marked)} 位`,
      'font-size="12" fill="#9aa6bb"')
    + text(28, foot + 46, '由 wuwa-tappo-autochest 汇总 · 数字是玩家自愿提交的，真假无法验证，请连着区间一起看',
      'font-size="12" fill="#6f7c93"')
    + '</g></svg>';
}

module.exports = { render, wilson, ORDER, COLOR };
