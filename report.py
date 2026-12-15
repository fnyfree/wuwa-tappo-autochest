# -*- coding: utf-8 -*-
"""开箱战报：把开箱记录汇成一张网页。

不起服务器、不加载任何第三方资源：生成的是一个离线的 HTML 文件（tappo_report.html），
双击或 python tappo.py report 就能看。页面里唯一来自网上的内容是物品图片——用官方资源服务器上的地址；
python tappo.py report 会把这些图片各取一次存进本目录的 tappo_images/（见 images.py），
存下的就改用本地文件：之后看战报不联网，官方服务器上也少一批请求。生成网页本身从不联网（守护刷新它时也一样）。

数据来源：
  tappo_history.jsonl    每次开箱开了什么（rewards.record_opening 写的）
  tappo_items.json       物品的名称/类型/稀有度/图片
  tappo_bag.json         最近一次的背包快照（rewards.save_bag 写的）：「收集与合成」那一栏用它
  tappo_autochest.log    守护日志里的「开箱成功」行。记录功能是 1.1.0 才有的，
                         在那之前只有日志里有每天开了几箱
"""
import html
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

import images
import odds
import rewards

HERE = Path(__file__).resolve().parent
REPORT_FILE = HERE / "tappo_report.html"
LOG_FILE = HERE / "tappo_autochest.log"
DAYS = 30                       # 战报覆盖最近多少天（含今天）
COST_PER_CHEST = 1000           # 开一箱消耗的字元（与守护的 CLICK_COST 一致）
MAX_PER_DAY = 96                # 左右各 48 箱的理论上限，当纵轴刻度用
LOG_READ_LIMIT = 30 * 1024 * 1024     # 日志只读末尾这么多：足够覆盖 30 天，老日志再大也不拖慢
OPEN_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2}) \d{2}:\d{2}:\d{2}\] 开箱成功\[(left|right)\]")
OPEN_MARK = "开箱成功[".encode("utf-8")      # 日志按字节读，先用字节筛行再解码（日志有几十 MB）
WEEKDAYS = ("一", "二", "三", "四", "五", "六", "日")
RARITIES = ("epic", "rare", "uncommon", "common")
RARITY_RANK = {r: i for i, r in enumerate(RARITIES)}
MAX_CHIPS = 12                  # 每天的物品一栏先显示多少种，其余折叠
TIMELINE_ROWS = 60
UPGRADE_NEED = 10               # 升阶：同类型同稀有度的收集物 10 件 → 高一档随机 1 件（同游戏里「合成」页的规则）
SAME_NEED = 5                   # 平阶：同类型同稀有度的收集物 5 件 → 同档随机 1 件


def esc(value):
    return html.escape(str(value if value is not None else ""), quote=True)


def day_of(ts):
    try:
        return datetime.fromtimestamp(ts).date()
    except (OverflowError, OSError, ValueError):      # 时间戳离谱（文件被改坏）：当作窗口外
        return None


def clock_of(ts):
    try:
        return f"{datetime.fromtimestamp(ts):%m-%d %H:%M}"
    except (OverflowError, OSError, TypeError, ValueError):
        return "时刻未知"


def rarity_of(info):
    return info.get("rarity") if info.get("rarity") in RARITY_RANK else None


def _cell():
    return {"kinds": 0, "copies": 0, "spare": 0}


def bag_summary(bag):
    """背包快照 → 小计。合成规则同游戏里的「合成」页：每件收集物要留 1 件，多出来的（持有件数 − 1）
    才能当材料；材料必须同类型、同稀有度。
    by_type[t] / by_rarity[r] / total / unknown 都是 {kinds: 种数, copies: 件数, spare: 多出来的件数}，
    by_type[t]["rarity"] 是这个类型里各稀有度的种数，groups 是 {(类型, 稀有度): 多出来的件数}"""
    by_type = {t: dict(_cell(), rarity={}) for t in odds.TYPES}
    by_rarity = {r: _cell() for r in RARITIES}
    unknown, total, groups = _cell(), _cell(), {}
    for it in (bag or {}).get("items", {}).values():
        typ, rarity, spare = it["type"], it["rarity"], max(0, it["quantity"] - 1)
        cells = [total, by_rarity.get(rarity) or unknown]
        if typ in by_type:
            cells.append(by_type[typ])
            by_type[typ]["rarity"][rarity] = by_type[typ]["rarity"].get(rarity, 0) + 1
            if rarity in by_rarity and spare:
                groups[(typ, rarity)] = groups.get((typ, rarity), 0) + spare    # 只记有多出来的那些
        for cell in cells:
            cell["kinds"], cell["copies"], cell["spare"] = (cell["kinds"] + 1, cell["copies"] + it["quantity"],
                                                            cell["spare"] + spare)
    return {"total": total, "by_type": by_type, "by_rarity": by_rarity, "unknown": unknown, "groups": groups}


# ---------------------------------------------------------------------------
# 汇总
# ---------------------------------------------------------------------------
def log_volumes(log_file=None):
    """守护日志的卷，按时间序（旧 → 新）：轮转出来的备份在前、当前日志在后。
    守护按体积把主日志轮转成 tappo_autochest.1.log（单代备份）；这里两卷都读，
    30 天窗口里的历史箱数一条不丢。哪卷不存在就跳过"""
    main = Path(log_file) if log_file else LOG_FILE
    backup = main.with_name(f"{main.stem}.1{main.suffix}")
    out = []
    if backup.is_file():
        out.append(backup)
    if main.is_file():
        out.append(main)
    return out


def log_counts(days, log_file=None):
    """从守护日志里数出每天开了几箱：{date: {"left": n, "right": n}}，只数 days 里的日子。
    按时间序读多卷（旧备份 → 当前日志），同一卷只读末尾 LOG_READ_LIMIT 字节"""
    wanted = set(days)
    out = {}
    for path in log_volumes(log_file):
        try:
            size = path.stat().st_size
            with open(path, "rb") as f:
                if size > LOG_READ_LIMIT:
                    f.seek(size - LOG_READ_LIMIT)
                    if f.tell() > 0:
                        f.seek(f.tell() - 1)
                        if f.read(1) != b"\n":
                            f.readline()          # 落在行中间才丢半行；正好落在行首时
                                                     # 那是一整行，不丢（精确落行首曾误丢过一行）
                for raw in f:
                    if OPEN_MARK not in raw:
                        continue
                    m = OPEN_RE.match(raw.decode("utf-8", errors="replace"))
                    if not m:
                        continue
                    d = datetime.strptime(m.group(1), "%Y-%m-%d").date()
                    if d in wanted:
                        cell = out.setdefault(d, {"left": 0, "right": 0})
                        cell[m.group(2)] += 1
        except OSError:
            continue                               # 某一卷读不了（正被轮转/占用）：读得到的卷照算
    return out


def build(history, registry, counts, now=None, days=DAYS, bag=None, local=None):
    """把开箱记录、物品表、日志计数汇成一份可以直接画的数据；bag 是 rewards.load_bag 的结果（可以没有）；
    local 是 local_images() 的结果（{网上的地址: 缓存里的相对地址}，可以没有）"""
    today = now or datetime.now()
    start = (today - timedelta(days=days - 1)).date()
    days_list = [start + timedelta(days=i) for i in range(days)]
    items = (registry or {}).get("items") or {}
    alias = (registry or {}).get("alias") or {}

    def resolve(key):
        return rewards.resolve_key(key, alias)

    def info_of(key):
        return rewards.item_info(key, items)

    odds_total = odds.tally(history, registry)          # 爆率用全部记录算，不受上面这个窗口限制

    by_day = {}
    for r in history:
        d = day_of(r.get("ts"))
        if d is not None and start <= d <= days_list[-1]:
            by_day.setdefault(d, []).append(r)       # 窗口之外的记录不参与任何统计
    history = [r for recs in by_day.values() for r in recs]

    agg = {}          # 物品键 → 这段时间里的合计（entry）
    per_day = []
    total = {"chests": 0, "left": 0, "right": 0, "recorded": 0, "identified": 0, "new": 0,
             "rarity": {}, "first_record": None}
    for d in days_list:
        recs = by_day.get(d, [])
        hist_left = sum(1 for r in recs if r["side"] == "left")
        log = counts.get(d) or {}
        cell = {"date": d, "records": recs, "items": [], "new": 0, "rarity": {},
                "left": max(log.get("left", 0), hist_left),
                "right": max(log.get("right", 0), len(recs) - hist_left)}
        cell["total"] = cell["left"] + cell["right"]
        seen = {}
        for r in recs:
            key = resolve(r.get("item"))
            if key is None:
                continue                      # 开了，但没认出内容
            total["identified"] += 1
            is_new = r.get("new") is True
            g = agg.get(key)
            if g is None:
                g = agg[key] = {"item": {"key": key, "info": info_of(key)}, "count": 0, "new": 0,
                                "first": r["ts"], "last": r["ts"]}
            g["count"] += 1
            g["new"] += 1 if is_new else 0
            g["first"], g["last"] = min(g["first"], r["ts"]), max(g["last"], r["ts"])
            s = seen.get(key)
            if s is None:
                s = seen[key] = {"item": g["item"], "count": 0, "new": 0, "first": r["ts"]}
            s["count"] += 1
            s["new"] += 1 if is_new else 0
            if is_new:
                cell["new"] += 1
                total["new"] += 1
            rarity = rarity_of(g["item"]["info"])
            if rarity:
                cell["rarity"][rarity] = cell["rarity"].get(rarity, 0) + 1
                total["rarity"][rarity] = total["rarity"].get(rarity, 0) + 1
        cell["items"] = sorted(seen.values(), key=lambda s: (-s["new"], RARITY_RANK.get(rarity_of(s["item"]["info"]), 9),
                                                             -s["count"], s["first"]))
        per_day.append(cell)
        total["chests"] += cell["total"]
        total["left"] += cell["left"]
        total["right"] += cell["right"]
        total["recorded"] += len(recs)
        if recs:
            first = min(r["ts"] for r in recs)
            total["first_record"] = first if total["first_record"] is None else min(total["first_record"], first)
    for g in agg.values():
        g["item"]["label"] = g["item"]["info"].get("name") or g["item"]["key"]
    ordered = sorted(agg.values(), key=lambda g: (-(g["new"] > 0), RARITY_RANK.get(rarity_of(g["item"]["info"]), 9),
                                                  -g["count"], g["first"]))
    timeline = sorted(history, key=lambda r: r["ts"], reverse=True)[:TIMELINE_ROWS]
    return {
        "now": today, "days": days_list, "per_day": per_day, "total": total, "items": ordered,
        "distinct": len(agg), "today": per_day[-1], "timeline": timeline, "alias": alias, "items_map": items,
        "odds": odds_total, "bag": bag, "local_images": local or {},
        "has_data": bool(history) or any(c["total"] for c in per_day),
    }


# ---------------------------------------------------------------------------
# 网页
# ---------------------------------------------------------------------------
CSS = """
:root {color-scheme: light dark;
  --bg:#f5f6f8; --card:#ffffff; --text:#1c2230; --muted:#69707d; --line:#e3e6eb; --accent:#3b82f6;
  --common:#3fa974; --uncommon:#3f8ae0; --rare:#9a6ae0; --epic:#dfa62e; --unknown:#a3aab5; --none:#d7dbe1;}
@media (prefers-color-scheme: dark) {:root {
  --bg:#0e1116; --card:#161a21; --text:#e5e8ee; --muted:#8b94a3; --line:#262c37; --none:#2a313c;}}
* {box-sizing:border-box}
body {margin:0; background:var(--bg); color:var(--text);
  font:15px/1.6 "Segoe UI","Microsoft YaHei UI","Microsoft YaHei",system-ui,sans-serif;}
main {max-width:1100px; margin:0 auto; padding:28px 20px 64px;}
h1 {font-size:26px; margin:0 0 4px;}
h2 {font-size:18px; margin:36px 0 12px; padding-left:10px; border-left:4px solid var(--accent);}
.sub {color:var(--muted); margin:0; font-size:13px;}
.cards {display:grid; grid-template-columns:repeat(auto-fit,minmax(180px,1fr)); gap:12px; margin-top:22px;}
.card {background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px 18px;}
.card .num {font-size:30px; font-weight:700; line-height:1.2; font-variant-numeric:tabular-nums;}
.card .lbl {color:var(--muted); font-size:13px;}
.card .hint {font-size:12px; color:var(--muted); margin-top:6px;}
.card.today {border-color:var(--accent);}
.panel {background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 16px;}
svg {width:100%; height:auto; display:block;}
svg text {fill:var(--muted); font-size:11px;}
.legend {display:flex; flex-wrap:wrap; gap:6px 18px; font-size:13px; color:var(--muted); margin:10px 2px 0;}
.legend i {display:inline-block; width:11px; height:11px; border-radius:3px; margin-right:6px; vertical-align:-1px;}
table {width:100%; border-collapse:collapse; font-size:14px;}
th, td {padding:9px 8px; border-bottom:1px solid var(--line); text-align:left; vertical-align:top;}
th {color:var(--muted); font-weight:600; font-size:13px; white-space:nowrap;}
td.n {font-variant-numeric:tabular-nums; white-space:nowrap;}
tr.today td {background:rgba(59,130,246,.07);}
.chips {display:flex; flex-wrap:wrap; gap:6px; max-width:560px;}
.chip {display:inline-flex; align-items:center; gap:5px; padding:2px 9px 2px 3px; border-radius:999px;
  font-size:12.5px; border:1px solid var(--line); background:var(--bg); white-space:nowrap;}
.chip img {width:20px; height:20px; border-radius:50%; object-fit:cover;}
.chip img.off {display:none;}
.chip.new {border-color:var(--epic);}
.chip.r-common {border-color:var(--common);} .chip.r-uncommon {border-color:var(--uncommon);}
.chip.r-rare {border-color:var(--rare);} .chip.r-epic {border-color:var(--epic);}
.chip b {font-weight:600;}
.mini {display:inline-flex; height:9px; width:84px; border-radius:5px; overflow:hidden; background:var(--none); vertical-align:middle;}
.mini i {display:block; height:100%;}
details {font-size:12.5px; color:var(--muted); margin-top:4px;}
summary {cursor:pointer;}
.grid {display:grid; grid-template-columns:repeat(auto-fill,minmax(230px,1fr)); gap:10px;}
.item {display:flex; align-items:center; gap:12px; background:var(--card); border:1px solid var(--line);
  border-left-width:4px; border-radius:12px; padding:10px 12px;}
.item .thumb {width:56px; height:56px; flex:none; border-radius:12px; background:var(--bg); overflow:hidden;}
.item img {width:100%; height:100%; object-fit:contain;}
.item img.off {display:none;}
.item .name {font-weight:600; overflow-wrap:anywhere;}
.item .sub {font-size:12px; margin-top:2px;}
.item .num {font-size:12.5px; color:var(--muted); margin-top:2px; font-variant-numeric:tabular-nums;}
.badge {display:inline-block; font-size:11px; line-height:1.5; padding:0 6px; border-radius:6px; margin-left:4px;
  color:#fff; vertical-align:2px;}
.badge.new {background:var(--epic);}
ol.timeline {list-style:none; margin:0; padding:0;}
ol.timeline li {display:flex; align-items:center; gap:12px; padding:7px 4px; border-bottom:1px solid var(--line); font-size:14px;}
ol.timeline .t {color:var(--muted); font-variant-numeric:tabular-nums; width:88px; flex:none;}
ol.timeline .side {width:20px; flex:none; color:var(--muted);}
.item.r-common {border-left-color:var(--common);} .item.r-uncommon {border-left-color:var(--uncommon);}
.item.r-rare {border-left-color:var(--rare);} .item.r-epic {border-left-color:var(--epic);}
footer {color:var(--muted); font-size:12.5px; margin-top:44px; line-height:1.8;}
.empty {padding:28px 16px; text-align:center; color:var(--muted);}
.oddsbar {display:flex; height:18px; border-radius:9px; overflow:hidden; background:var(--none); margin:4px 0 14px;}
.oddsbar i {display:block; height:100%;}
.dot {display:inline-block; width:11px; height:11px; border-radius:3px; margin-right:8px; vertical-align:-1px;}
.panel h3 {font-size:15px; margin:22px 0 8px; color:var(--muted);}
.panel p.sub {margin:0 0 10px;}
"""


def _img(src, local=None):
    """物品图片：缓存里有就用本地的文件（不联网），没有就用官方资源服务器上的地址。
    地址先过 images.check_source 的白名单：不是官方图片服务器（或本机测试地址）上的
    位图地址一律不进网页——物品表被改过/串进了奇怪的地址时，宁可这格没图。
    加载失败就不占地方（文件被删了、断网、地址过期）"""
    if not src or images.check_source(src)[0] is None:
        return ""
    return (f'<img src="{esc(local or src)}" alt="" loading="lazy" referrerpolicy="no-referrer" '
            'onerror="this.classList.add(\'off\')">')
    # 标签本身没有 class，onerror 里加的 off 靠 .chip img.off / .item img.off 生效


def _chip(entry, local):
    info = entry["item"]["info"]
    rarity = rarity_of(info)
    new = entry["new"] > 0
    tip = "・".join(x for x in (rewards.TYPE_LABELS.get(info.get("type")), rewards.RARITY_LABELS.get(rarity),
                                "新增" if new else "重复收集") if x)
    return (f'<span class="chip{(" new" if new else "") + (" r-" + rarity if rarity else "")}" title="{esc(tip)}">'
            f'{_img(info.get("image"), local.get(info.get("image")))}{esc(entry["item"]["label"])} <b>×{entry["count"]}</b></span>')


def _segments(cell):
    """一天的开箱按来源拆成几段：(数量, 颜色, 名字)，从下往上画"""
    parts = [(cell["rarity"][r], f"var(--{r})", rewards.RARITY_LABELS[r])
             for r in reversed(RARITIES) if cell["rarity"].get(r)]
    unknown = len(cell["records"]) - sum(cell["rarity"].values())
    if unknown > 0:
        parts.append((unknown, "var(--unknown)", "没认出"))
    missing = cell["total"] - len(cell["records"])
    if missing > 0:
        parts.append((missing, "var(--none)", "未记录内容"))
    return parts


def _chart(per_day):
    width, height = 1000, 240
    left, top, bottom = 40, 12, 30
    plot_w, plot_h = width - left - 12, height - top - bottom
    ymax = max(MAX_PER_DAY, max((c["total"] for c in per_day), default=0))
    slot = plot_w / len(per_day)
    bar_w = max(5.0, slot * 0.62)
    out = [f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="每日开箱数">']
    for tick in range(0, ymax + 1, 24):
        y = top + plot_h - plot_h * tick / ymax
        out.append(f'<line x1="{left}" x2="{width - 12}" y1="{y:.1f}" y2="{y:.1f}" stroke="var(--line)"/>')
        out.append(f'<text x="{left - 8}" y="{y + 4:.1f}" text-anchor="end">{tick}</text>')
    label_every = max(1, (len(per_day) + 14) // 15)
    for i, c in enumerate(per_day):
        parts = _segments(c)
        tip = f"{c['date']:%m-%d}：{c['total']} 箱" + ("（" + "，".join(f"{name} {n}" for n, _, name in parts) + "）" if parts else "")
        x = left + i * slot + (slot - bar_w) / 2
        y = top + plot_h
        if not parts:
            y -= 2                      # 没开箱的日子画一条细线，占个位
            out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="2" fill="var(--none)"><title>{esc(tip)}</title></rect>')
        for n, color, _ in parts:
            y -= plot_h * n / ymax
            out.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w:.1f}" height="{plot_h * n / ymax:.2f}" fill="{color}">'
                       f'<title>{esc(tip)}</title></rect>')
        if (len(per_day) - 1 - i) % label_every == 0:          # 从右往左数着标，今天一定有标签，且不会和前一个挤在一起
            out.append(f'<text x="{x + bar_w / 2:.1f}" y="{height - 8}" text-anchor="middle">{c["date"]:%m-%d}</text>')
    out.append("</svg>")
    return "".join(out)

def _mini_bar(cell):
    parts = _segments(cell)
    if not parts or not cell["total"]:
        return ""
    segs = "".join(f'<i style="width:{100 * n / cell["total"]:.2f}%;background:{color}"></i>' for n, color, _ in parts)
    return f'<span class="mini">{segs}</span>'


def _odds_section(t):
    """爆率统计：按颜色（稀有度）的占比和置信区间，再按类型、左右箱各拆一次。数字来自 odds.py"""
    if not t["total"]:
        return '<div class="panel empty">要等记录功能记下第一箱认出内容的开箱，才有比例可算。</div>'
    n = t["total"]
    intro = f"基于 {n:,} 箱认出内容的开箱"
    if t["unidentified"]:
        intro += f"（另有 {t['unidentified']:,} 箱没认出内容，不计入）"
    if n < odds.SMALL_SAMPLE:
        intro += f"。样本还少（不到 {odds.SMALL_SAMPLE} 箱），数字波动会很大"
    out = [f'<div class="panel"><p class="sub">{esc(intro)}。区间是 95% 置信区间：样本越多越窄。</p>']
    out.append('<div class="oddsbar">' + "".join(
        f'<i style="width:{100 * t["rarity"][r] / n:.2f}%;background:var(--{r})"></i>' for r in odds.ORDER if t["rarity"].get(r))
        + "</div>")
    out.append('<table><thead><tr><th>颜色</th><th class="n">箱数</th><th class="n">占比</th>'
               '<th class="n">95% 区间</th><th class="n">平均多少箱出一个</th></tr></thead><tbody>')
    for r in odds.rows(t["rarity"]):
        out.append(f'<tr><td class="n"><span class="dot" style="background:var(--{r["rarity"]})"></span>'
                   f'{odds.label(r["rarity"])}</td><td class="n">{r["n"]:,}</td>'
                   f'<td class="n">{odds.pct(r["p"])}</td><td class="n">{odds.pct(r["lo"])} ~ {odds.pct(r["hi"])}</td>'
                   f'<td class="n">{r["every"]}</td></tr>')
    out.append("</tbody></table>")

    out.append('<h3>按类型</h3><table><thead><tr><th>类型</th><th class="n">箱数</th><th class="n">占全部</th>'
               + "".join(f'<th class="n">{odds.COLORS[r]}</th>' for r in odds.ORDER) + "</tr></thead><tbody>")
    for typ in odds.TYPES:
        counts = t["type"].get(typ)
        if not counts:
            continue
        m = sum(counts.values())
        out.append(f'<tr><td class="n">{rewards.TYPE_LABELS[typ]}</td><td class="n">{m:,}</td>'
                   f'<td class="n">{odds.pct(m / n)}</td>'
                   + "".join(f'<td class="n">{odds.pct(counts.get(r, 0) / m)}</td>' for r in odds.ORDER) + "</tr>")
    out.append("</tbody></table>")

    out.append('<h3>左箱 / 右箱</h3><table><thead><tr><th>位置</th><th class="n">箱数</th>'
               + "".join(f'<th class="n">{odds.COLORS[r]}</th>' for r in odds.ORDER) + "</tr></thead><tbody>")
    for side in odds.SIDES:
        counts = t["side"][side]
        if not counts:
            continue
        m = sum(counts.values())
        out.append(f'<tr><td class="n">{"左箱" if side == "left" else "右箱"}</td><td class="n">{m:,}</td>'
                   + "".join(f'<td class="n">{odds.pct(counts.get(r, 0) / m)}</td>' for r in odds.ORDER) + "</tr>")
    out.append("</tbody></table>")
    out.append('<p class="sub" style="margin-top:14px">表头的 金 / 紫 / 蓝 / 绿 = 史诗 / 稀有 / 精良 / 普通。'
               '想把自己的数据算进大家的总概率：运行 <code>python tappo.py export</code>，它只导出这里的汇总数字；'
               '<code>python tappo.py submit</code> 会先给你看要发的全部内容、确认后才发给社区服务器（见 README）。</p>')
    out.append("</div>")
    return "".join(out)


def _collect_row(label, cell, by_rarity):
    """「收集进度」表的一行：种数、件数、多出来的件数，再按稀有度拆出种数"""
    known = [by_rarity.get(r, 0) for r in RARITIES]
    unknown = cell["kinds"] - sum(known)
    return (f'<tr><td class="n">{esc(label)}</td><td class="n">{cell["kinds"]:,}</td>'
            f'<td class="n">{cell["copies"]:,}</td><td class="n">{cell["spare"]:,}</td>'
            + "".join(f'<td class="n">{n or ""}</td>' for n in known)
            + f'<td class="n">{unknown or ""}</td></tr>')


def _craft_text(spare, need):
    """按现在多出来的件数，合成 N 次；不够一次就说还差几件"""
    n, rest = divmod(spare, need)
    if n == 0:
        return f"还差 {need - rest} 件"
    return f"{n} 次" + (f"（再攒 {need - rest} 件多 1 次）" if rest else "")


def _bag_section(bag):
    """收集与合成：背包快照里已收集多少、多出来多少，按合成规则还能合成几次。快照只在本机，不进导出"""
    if not bag or not bag["items"]:
        return ('<div class="panel empty">还没有背包快照。守护每次开箱后会顺手记下页面自己刷新的背包列表；'
                '刚升级的话重启一次守护（python tappo.py restart），开过一箱之后这里就有内容。</div>')
    s = bag_summary(bag)
    t = s["total"]
    upgrade = sum(n // UPGRADE_NEED for n in s["groups"].values())
    same = sum(n // SAME_NEED for n in s["groups"].values())
    out = [f'<div class="panel"><p class="sub">背包快照：{clock_of(bag["ts"])} 取自页面自己刷新的背包列表，'
           f'守护每次开箱后更新。已收集 <b>{t["kinds"]:,}</b> 种，共 <b>{t["copies"]:,}</b> 件；'
           f'每件留 1 件，多出来的 <b>{t["spare"]:,}</b> 件可以当合成材料——'
           f'按现在的背包最多能升阶 <b>{upgrade}</b> 次、平阶 <b>{same}</b> 次。</p>']
    out.append('<table><thead><tr><th>类型</th><th class="n">已收集（种）</th><th class="n">共有（件）</th>'
               '<th class="n">多出来（件）</th>' + "".join(f'<th class="n">{odds.COLORS[r]}</th>' for r in RARITIES)
               + '<th class="n">未识别</th></tr></thead><tbody>')
    for typ in odds.TYPES:
        if s["by_type"][typ]["kinds"]:
            out.append(_collect_row(rewards.TYPE_LABELS[typ], s["by_type"][typ], s["by_type"][typ]["rarity"]))
    out.append(_collect_row("合计", t, {r: s["by_rarity"][r]["kinds"] for r in RARITIES}))
    out.append("</tbody></table>")

    out.append(f'<h3>还能合成几次</h3><p class="sub">规则同游戏里的「合成」页：同一类型、同一稀有度的收集物，'
               f'每 {UPGRADE_NEED} 件随机合成 1 件高一档的（升阶），每 {SAME_NEED} 件随机合成 1 件同档的（平阶）。'
               f'两者用的是同一批材料，次数不能相加。</p>')
    out.append('<table><thead><tr><th>类型</th><th>稀有度</th><th class="n">可用材料</th>'
               f'<th class="n">升阶（每 {UPGRADE_NEED} 件）</th><th class="n">平阶（每 {SAME_NEED} 件）</th>'
               '</tr></thead><tbody>')
    ordered = sorted(s["groups"].items(), key=lambda kv: (odds.TYPES.index(kv[0][0]), RARITY_RANK[kv[0][1]]))
    for (typ, rarity), spare in ordered:
        if not spare:
            continue
        out.append(f'<tr><td class="n">{rewards.TYPE_LABELS[typ]}</td>'
                   f'<td class="n"><span class="dot" style="background:var(--{rarity})"></span>{odds.label(rarity)}</td>'
                   f'<td class="n">{spare:,}</td><td class="n">{_craft_text(spare, UPGRADE_NEED)}</td>'
                   f'<td class="n">{_craft_text(spare, SAME_NEED)}</td></tr>')
    if not any(s["groups"].values()):
        out.append('<tr><td colspan="5" class="sub">还没有多出来的收集物，暂时合成不了。</td></tr>')
    out.append(f'<tr><td class="n">合计</td><td></td><td class="n">{t["spare"]:,}</td>'
               f'<td class="n">{upgrade} 次</td><td class="n">{same} 次</td></tr>')
    out.append("</tbody></table>")
    out.append('<p class="sub" style="margin-top:14px">稀有度最高的一档不能升阶。这里看不到图鉴的全貌，'
               '所以每一档都按能升阶算了：如果某个类型的「稀有」已经是最高一档，它的升阶次数要扣掉。</p>')
    out.append("</div>")
    return "".join(out)


def render(data):
    total, per_day, today = data["total"], data["per_day"], data["today"]
    local = data.get("local_images") or {}          # {网上的地址: 缓存里的相对地址}
    start, end = per_day[0]["date"], per_day[-1]["date"]
    out = ['<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">',
           '<meta name="viewport" content="width=device-width,initial-scale=1">',
           f'<title>Tappo 开箱战报 {end:%Y-%m-%d}</title>',
           f'<style>{CSS}</style></head><body><main>',
           '<h1>鸣潮 Tappo · 开箱战报</h1>',
           f'<p class="sub">{start:%Y-%m-%d} ~ {end:%Y-%m-%d}（近 {len(per_day)} 天）· 生成于 {data["now"]:%Y-%m-%d %H:%M}</p>']
    if not data["has_data"]:
        out.append('<div class="panel empty">还没有开箱记录。守护开过箱之后，双击「查看战报.bat」就能看到。</div>'
                   '</main></body></html>')
        return "".join(out)

    by_type = {}
    for g in data["items"]:
        if g["new"]:
            typ = g["item"]["info"].get("type")
            if typ in rewards.TYPE_LABELS:
                by_type[typ] = by_type.get(typ, 0) + 1
    type_hint = "、".join(f"{rewards.TYPE_LABELS[t]} {n}" for t, n in by_type.items())
    rarity_hint = "，".join(f"{rewards.RARITY_LABELS[r]} {total['rarity'][r]}" for r in RARITIES if total["rarity"].get(r))
    out.append('<div class="cards">')
    out.append(f'<div class="card"><div class="num">{total["chests"]:,}</div><div class="lbl">开箱总数</div>'
               f'<div class="hint">左 {total["left"]}・右 {total["right"]}，消耗字元 {total["chests"] * COST_PER_CHEST:,}</div></div>')
    out.append(f'<div class="card"><div class="num">{total["new"]}</div><div class="lbl">新增收集物</div>'
               f'<div class="hint">{esc(type_hint) or "要等记录功能记下第一箱"}</div></div>')
    out.append(f'<div class="card"><div class="num">{data["distinct"]}</div><div class="lbl">开出过的品种</div>'
               f'<div class="hint">{esc(rarity_hint) or "要等记录功能记下第一箱"}</div></div>')
    out.append(f'<div class="card today"><div class="num">{today["total"]}</div><div class="lbl">今天已开</div>'
               f'<div class="hint">上限 {MAX_PER_DAY} 箱{("，新增 " + str(today["new"])) if today["new"] else ""}</div></div>')
    out.append('</div>')

    out.append('<h2>每日开箱</h2><div class="panel">')
    out.append(_chart(per_day))
    out.append('<div class="legend">')
    for r in RARITIES:
        out.append(f'<span><i style="background:var(--{r})"></i>{rewards.RARITY_LABELS[r]}</span>')
    out.append('<span><i style="background:var(--unknown)"></i>开了但没认出</span>')
    out.append('<span><i style="background:var(--none)"></i>当时还没有记录功能（只有数量）</span></div></div>')

    out.append('<h2>爆率统计</h2>')
    out.append(_odds_section(data["odds"]))

    out.append('<h2>收集与合成</h2>')
    out.append(_bag_section(data["bag"]))

    out.append('<h2>每天开了什么</h2><div class="panel"><table><thead><tr>'
               '<th>日期</th><th>开箱</th><th>左 / 右</th><th>构成</th><th>物品</th></tr></thead><tbody>')
    for c in reversed(per_day):
        shown, more = c["items"][:MAX_CHIPS], c["items"][MAX_CHIPS:]
        if not c["total"]:
            cell_items = '<span class="sub">—</span>'
        elif not c["records"]:
            cell_items = f'<span class="sub">{c["total"]} 箱，当时还没有记录功能</span>'
        elif not c["items"]:
            cell_items = '<span class="sub">开了，但没认出内容</span>'
        else:
            cell_items = f'<div class="chips">{"".join(_chip(e, local) for e in shown)}'
            if more:
                cell_items += (f'<details><summary>还有 {len(more)} 种</summary>'
                               f'<div class="chips" style="margin:6px 0 2px">{"".join(_chip(e, local) for e in more)}</div></details>')
            cell_items += '</div>'
        new_txt = "，新增 " + str(c["new"]) if c["new"] else ""
        row_cls = ' class="today"' if c["date"] == today["date"] else ""
        out.append(f'<tr{row_cls}>'
                   f'<td class="n">{c["date"]:%m-%d}<span class="sub"> 周{WEEKDAYS[c["date"].weekday()]}</span></td>'
                   f'<td class="n">{c["total"]}{esc(new_txt)}</td>'
                   f'<td class="n">{c["left"]} / {c["right"]}</td><td>{_mini_bar(c)}</td><td>{cell_items}</td></tr>')
    out.append('</tbody></table></div>')

    out.append('<h2>开出的收集物</h2>')
    if data["items"]:
        out.append('<div class="grid">')
        for g in data["items"]:
            info = g["item"]["info"]
            rarity = rarity_of(info)
            sub = "・".join(x for x in (rewards.TYPE_LABELS.get(info.get("type")), rewards.RARITY_LABELS.get(rarity)) if x)
            badge = '<span class="badge new">新</span>' if g["new"] else ""
            out.append(f'<div class="item{" r-" + rarity if rarity else ""}"><div class="thumb">{_img(info.get("image"), local.get(info.get("image")))}</div>'
                       f'<div><div class="name">{esc(g["item"]["label"])}{badge}</div>'
                       f'<div class="sub">{esc(sub) or "还没认出类型"}</div>'
                       f'<div class="num">开出 {g["count"]} 次{("，其中新增 " + str(g["new"]) + " 次") if g["new"] else ""}'
                       f'，首次 {day_of(g["first"]):%m-%d}</div></div></div>')
        out.append('</div>')
    else:
        out.append('<div class="panel empty">记录功能记下第一箱之后，这里会列出开出过的每一件收集物。</div>')

    out.append('<h2>最近的开箱</h2><div class="panel">')
    rows = []
    for r in data["timeline"]:
        key = rewards.resolve_key(r.get("item"), data["alias"])
        info = data["items_map"].get(key) or {} if key else {}
        rarity = rarity_of(info) or "unknown"
        tag = "新增" if r.get("new") is True else ("重复" if r.get("new") is False else "")
        out_line = (f'<li><span class="t">{datetime.fromtimestamp(r["ts"]):%m-%d %H:%M}</span>'
                    f'<span class="side">{"左" if r["side"] == "left" else "右"}</span>'
                    f'<span class="chip r-{rarity}">{_img(info.get("image"), local.get(info.get("image")))}{esc(info.get("name") or key or "没认出内容")}'
                    + (f' <b>{tag}</b>' if tag else "") + '</span></li>')
        rows.append(out_line)
    out.append(f'<ol class="timeline">{"".join(rows)}</ol>' if rows else '<div class="empty">还没有记录。</div>')
    out.append('</div>')

    first = total["first_record"]
    out.append('<footer>数据来自本机的守护：开了几箱取自守护日志，开出的是什么取自开箱记录（tappo_history.jsonl）。')
    if first:
        out.append(f'记录功能自 {datetime.fromtimestamp(first):%Y-%m-%d %H:%M} 起生效，在那之前只有数量、没有内容。')
    out.append('<br>物品图片来自官方资源服务器：python tappo.py report 会把它们各取一次存进本目录的 tappo_images/，'
               '之后看战报不再联网；还没存下的仍然用网上的地址，断网时不显示。本页是一个离线文件：没有服务器、不加载任何第三方'
               '脚本。背包快照取自页面自己刷新的背包列表（tappo_bag.json），只在本机的这张网页里用。'
               '想看最新的：刷新即可（守护每次开箱后会自动更新这个文件），或者双击「查看战报.bat」。</footer>')
    out.append('</main></body></html>')
    return "".join(out)


# ---------------------------------------------------------------------------
# 对外
# ---------------------------------------------------------------------------
def local_images(registry, image_dir=None, html_dir=None):
    """{网上的图片地址: 缓存里的相对地址}：只看缓存里已经有的文件（image_dir，默认 images.IMAGE_DIR），
    相对地址是相对于网页所在的目录（html_dir）。不下载——守护刷新战报时走的也是这条路"""
    image_dir = Path(image_dir if image_dir is not None else images.IMAGE_DIR)
    try:
        base = os.path.relpath(image_dir, html_dir or REPORT_FILE.parent).replace("\\", "/")
    except ValueError:                                   # 网页和缓存不在同一个盘上：写不出相对地址，就用 file:/// 的绝对地址
        base = image_dir.resolve().as_uri()
    return {url: f"{base}/{path.name}" for url in images.sources(registry)[0]
            if (path := images.cached_path(url, image_dir)) is not None}


def generate(path=None, now=None, days=DAYS, history=None, registry=None, log_file=None, bag_file=None, image_dir=None):
    """生成战报网页，返回 (路径, 汇总数据)。数据文件读不了也不报错，页面照出（只是内容少）。
    物品图片：缓存里（image_dir，默认本目录的 tappo_images/）有的用本地文件，没有的用网上的地址；这里不下载"""
    path = Path(path) if path else REPORT_FILE
    today = now or datetime.now()
    start = (today - timedelta(days=days - 1)).date()
    days_list = [start + timedelta(days=i) for i in range(days)]
    if history is None:
        history = rewards.load_history()
    if registry is None:
        registry = rewards.load_registry()
    data = build(history, registry, log_counts(days_list, log_file), now=today, days=days,
                 bag=rewards.load_bag(bag_file),
                 local=local_images(registry, image_dir, path.parent) if path.parent.exists() else {})
    rewards._atomic_write_text(path, render(data))     # 同目录唯一临时文件 + 替换：并发/中断都不留半个文件
    return path, data


def refresh_if_exists(path=None, now=None):
    """守护每次开箱后调用：战报文件已经存在（用户用过这个功能）才重新生成，免得凭空多出文件。
    返回是否刷新了"""
    path = Path(path) if path else REPORT_FILE
    if not path.exists():
        return False
    generate(path, now=now)
    return True


def open_report(path=None):
    """用系统默认程序打开（.html 默认就是浏览器）"""
    os.startfile(str(Path(path) if path else REPORT_FILE))
