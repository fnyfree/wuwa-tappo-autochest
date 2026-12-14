# -*- coding: utf-8 -*-
"""爆率统计：从开箱记录里数出各种颜色（稀有度）出现的频率。

三处共用这里的计算：战报网页里的「爆率统计」、去敏导出（python tappo.py export）、
把大家的导出合起来算总概率（tools/merge_stats.py）。

口径：
  - 只统计"认出了内容"的开箱（物品的稀有度已知）；没认出的另计数，不参与比例
  - 比例后面的区间是 Wilson 95% 置信区间：样本越少区间越宽，别拿几箱的数据下结论
  - 新增 / 重复不是开箱本身的概率（取决于这个人已经有多少收集物），只是照实计数

去敏导出里只有汇总后的整数：没有账号、设备、时间戳，也没有任何一件物品的名字。
唯一的例外是可选的 uid_hint：提交的人自己选择带上的「UID 记号」（首两位 + 末三位），见 uid_hint_of()。
"""
import math
import re
import secrets
import unicodedata
from datetime import date, datetime, timedelta

import rewards

ORDER = ("epic", "rare", "uncommon", "common")          # 颜色从高到低
COLORS = {"epic": "金", "rare": "紫", "uncommon": "蓝", "common": "绿"}
TYPES = tuple(rewards.TYPE_LABELS)                       # character_skin / accessory / emote
SIDES = ("left", "right")
Z95 = 1.959963984540054                                  # 标准正态的 97.5% 分位（95% 区间用）
SCHEMA = 1
CONTRIBUTOR_RE = re.compile(r"[0-9a-f]{16}")
MONTH_RE = re.compile(r"\d{4}-(0[1-9]|1[0-2])$")
DATE_RE = re.compile(r"\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")
UNKNOWN_MONTH = "unknown"                               # 时刻缺失或离谱的记录在按月小计里的归处
SMALL_SAMPLE = 200                                        # 少于这么多箱时页面上提醒一句
EXPORT_FILE = rewards.HERE / "tappo_export.json"          # python tappo.py export 的输出
# 校验别人交来的文件时用的合理范围：超出的要么是坏文件，要么是改过的
FIRST_DAY = date(2026, 12, 7)                             # 去敏导出是 1.2.0 才有的：日期更早的一定不是这个工具导出的
FIRST_MONTH = "2026-12"                                   # 开箱记录是 1.1.0 才有的
MAX_COUNT = 1_000_000                                     # 一天最多 96 箱，一百万箱要一万多天
MAX_PER_DAY = 96                                          # 左右各 48 箱（每箱冷却 30 分钟）：一天物理上开不出更多
# 可选的 uid_hint = 游戏 UID 的首两位 + 末三位（5 个数字）。提交的人自己选要不要带；只是给人看的记号，
# 不用来去重（5 位数字会撞：两个人带上一样的记号时不能当成同一个人）。完整的 UID 哪里都不存
UID_HINT_RE = re.compile(r"[0-9]{5}")                     # 只认 ASCII 数字：服务端的 \d 也不认全角数字，两边要一致
UID_MIN_DIGITS = 8                                        # UID 至少这么多位才取记号：中间至少藏住 3 位
MAX_MEMBERS = 2000                                        # 名单最多列这么多位（带记号的贡献者一般远不到这个数）
MEMBER_SHOW = 20                                          # 命令行里最多列这么多位，其余的只报个数
MEMBER_SHOW_MD = 200                                      # Markdown（贴进文档的）里最多列这么多位


# ---------------------------------------------------------------------------
# 计算
# ---------------------------------------------------------------------------
def wilson(k, n, z=Z95):
    """n 次里出现 k 次的占比，和它的 Wilson 置信区间 → (占比, 下限, 上限)。n 为 0 时三个都是 0"""
    if n <= 0:
        return 0.0, 0.0, 0.0
    p, z2 = k / n, z * z
    centre = (p + z2 / (2 * n)) / (1 + z2 / n)
    half = z * math.sqrt(p * (1 - p) / n + z2 / (4 * n * n)) / (1 + z2 / n)
    # 区间必须包住占比本身：全中 / 全不中时，端点在浮点误差下可能比占比差出去一丁点
    return p, max(0.0, min(centre - half, p)), min(1.0, max(centre + half, p))


def classify(record, registry):
    """一条开箱记录 → (类型, 稀有度)；认不出（没有物品，或物品的稀有度未知）返回 None"""
    registry = registry or {}
    key = rewards.resolve_key(record.get("item"), registry.get("alias") or {})
    if not key:
        return None
    item = rewards.item_info(key, registry.get("items"))
    typ, rarity = item.get("type"), item.get("rarity")
    if typ not in TYPES or rarity not in ORDER:
        return None
    return typ, rarity


def month_of(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m")


def _bump(table, key):
    table[key] = table.get(key, 0) + 1


def tally(records, registry):
    """把一批开箱记录数成各种小计。返回的结构的键和 merge_exports() 的一样（除了没有 contributors）"""
    out = {"total": 0, "unidentified": 0, "rarity": {}, "type": {}, "side": {"left": {}, "right": {}},
           "new": {}, "duplicate": {}, "month": {}}
    for rec in records:
        if not isinstance(rec, dict) or rec.get("side") not in SIDES:
            continue
        cls = classify(rec, registry)
        if cls is None:
            out["unidentified"] += 1
            continue
        typ, rarity = cls
        out["total"] += 1
        _bump(out["rarity"], rarity)
        _bump(out["type"].setdefault(typ, {}), rarity)
        _bump(out["side"][rec["side"]], rarity)
        if rec.get("new") is True:
            _bump(out["new"], rarity)
        elif rec.get("new") is False:
            _bump(out["duplicate"], rarity)
        try:
            month = month_of(rec.get("ts"))
        except (TypeError, ValueError, OverflowError, OSError):
            month = UNKNOWN_MONTH                    # 没有时刻、或时刻离谱（文件被改坏）
        _bump(out["month"].setdefault(month, {}).setdefault(typ, {}), rarity)
    return out


def every_text(p):
    """「平均多少箱出一个」：10 箱以上取整，10 箱以内留一位小数
    （不留的话 50% 和 70% 都是「约 1 箱」，看不出差别）"""
    if not p:
        return "—"
    n = 1 / p
    return f"约 {n:,.0f} 箱" if n >= 10 else f"约 {n:.1f} 箱"


def rows(counts):
    """一种小计 → 按颜色从高到低的逐行数字：箱数、占比、区间、平均多少箱出一个"""
    n = sum(counts.values())
    out = []
    for rarity in ORDER:
        k = counts.get(rarity, 0)
        p, lo, hi = wilson(k, n)
        out.append({"rarity": rarity, "color": COLORS[rarity], "n": k, "p": p, "lo": lo, "hi": hi,
                    "every": every_text(p)})
    return out


# ---------------------------------------------------------------------------
# 去敏导出
# ---------------------------------------------------------------------------
def _compact(counts):
    """只留非零项，按颜色从高到低排，全部是 int"""
    return {r: int(counts[r]) for r in ORDER if counts.get(r)}


def build_export(records, registry, contributor, tool_version, today=None):
    """开箱记录 → 可以公开的导出内容（dict）：先小计，再交给 export_from_tally()"""
    return export_from_tally(tally(records, registry), contributor, tool_version, today)


def uid_hint_of(uid):
    """游戏 UID → 记号（首两位 + 末三位）。不是纯 ASCII 数字、或者不足 UID_MIN_DIGITS 位（中间藏不住 3 位）→ None。
    完整的 UID 只在这里经过一下，调用方不留、不显示"""
    digits = "".join(uid.split()) if isinstance(uid, str) else ""
    if len(digits) < UID_MIN_DIGITS or not digits.isascii() or not digits.isdigit():
        return None
    return digits[:2] + digits[-3:]


def export_from_tally(t, contributor, tool_version, today=None, uid_hint=None):
    """一份小计 → 可以公开的导出内容（dict）。里面只有汇总后的整数和一个随机的贡献者编号。

    不放进去的：账号和昵称、任何时间戳（只有导出日期，到天）、每箱开在几点、
    每一件物品的名字和件数、文件路径、机器信息。按月的小计是最细的时间粒度。
    uid_hint（可选）：合格的记号才放在最后，不合格或者没给就没有这个键"""
    out = {
        "schema": SCHEMA,
        "tool": f"wuwa-tappo-autochest {tool_version}",
        "generated": (today or datetime.now()).strftime("%Y-%m-%d"),
        "contributor": contributor,
        "recorded": t["total"],
        "unidentified": t["unidentified"],
        "rarity": _compact(t["rarity"]),
        "by_type": {typ: _compact(t["type"][typ]) for typ in TYPES if typ in t["type"]},
        "by_side": {side: _compact(t["side"][side]) for side in SIDES},
        "new_vs_duplicate": {"new": _compact(t["new"]), "duplicate": _compact(t["duplicate"])},
        "by_month": {month: {typ: _compact(t["month"][month][typ]) for typ in TYPES if typ in t["month"][month]}
                     for month in sorted(t["month"])},
    }
    if isinstance(uid_hint, str) and UID_HINT_RE.fullmatch(uid_hint):
        out["uid_hint"] = uid_hint
    return out


def ensure_contributor(registry_path=None):
    """贡献者编号：16 位十六进制的随机数，第一次导出时生成，记在物品表里之后沿用。
    合并的人靠它认出"同一个贡献者的再次导出"（取最新的那份，不重复累计）。
    它是纯随机数，和账号、机器信息没有任何关系。
    读改写在 rewards.registry_lock 下、用 strict 读：表读不了/读坏了就抛错，
    绝不悄悄换一个新编号（那会让同一个贡献者在社区服务器上被算成两个人）"""
    with rewards.registry_lock(registry_path):
        registry = rewards.load_registry(registry_path, strict=True)
        cid = registry.get("contributor")
        if not (isinstance(cid, str) and CONTRIBUTOR_RE.fullmatch(cid)):
            cid = secrets.token_hex(8)
            registry["contributor"] = cid
            rewards.save_registry(registry, registry_path)
        return cid


# ---------------------------------------------------------------------------
# 合并多份导出
# ---------------------------------------------------------------------------
def _count_block(obj, allowed):
    """{键: 非负整数}，键只能出现在 allowed 里；不合格返回 None。
    值为 0 的键直接丢弃（和导出侧 _compact 的口径一致）：一个"非空但合计为 0"的小计块
    会在渲染侧触发除零——这里在门口就把它化成空块（合计不变，旧数据照常能过）"""
    if not isinstance(obj, dict):
        return None
    out = {}
    for key, value in obj.items():
        if key not in allowed or type(value) is not int or value < 0:
            return None
        if value > 0:
            out[key] = value
    return out


def _nested(obj, outer, inner):
    """{外层键: {内层键: 非负整数}}；不合格返回 None"""
    if not isinstance(obj, dict):
        return None
    out = {}
    for key, block in obj.items():
        if key not in outer:
            return None
        clean = _count_block(block, inner)
        if clean is None:
            return None
        out[key] = clean
    return out


def _total(blocks):
    """{键: {键: 数量}} 里所有数量之和"""
    return sum(sum(b.values()) for b in blocks.values())


def _total_months(blocks):
    """by_month 是三层：{月份: {类型: {颜色: 数量}}}"""
    return sum(_total(block) for block in blocks.values())


def _color_totals(blocks):
    """{键: {颜色: 数量}} 按颜色加总 → {颜色: 数量}（跨外层键逐色求和）"""
    out = {}
    for block in blocks.values():
        for rarity, n in block.items():
            out[rarity] = out.get(rarity, 0) + n
    return out


def _color_totals_months(blocks):
    """by_month（三层）按颜色加总 → {颜色: 数量}"""
    out = {}
    for block in blocks.values():
        for rarity, n in _color_totals(block).items():
            out[rarity] = out.get(rarity, 0) + n
    return out


def _check_color_consistency(clean, names, month_name=None):
    """各维度按颜色加总后必须和总表（rarity）逐色相等，新增+重复也逐色不得超过总表。
    只比总数不够：总数相同、颜色互相挪动的矛盾数据照样是坏文件。返回拒收原因或 None"""
    rarity = clean["rarity"]
    dims = [(names[0], _color_totals(clean[names[0]])),
            (names[1], _color_totals(clean[names[1]])),
            (month_name, _color_totals_months(clean[month_name]))]
    for name, per in dims:
        for r in ORDER:
            if per.get(r, 0) != rarity.get(r, 0):
                return f"{name} 的 {r} 箱数和 rarity 对不上"
    nvd = clean.get("new_vs_duplicate") or {}
    for r in ORDER:
        if (nvd.get("new", {}).get(r, 0) + nvd.get("duplicate", {}).get(r, 0)
                > rarity.get(r, 0)):
            return f"新增 + 重复 的 {r} 箱数比 rarity 还多"
    return None


def _count_block_types(block):
    """by_month 里某一个月：{类型: {颜色: 非负整数}}；不合格返回 None"""
    if not isinstance(block, dict):
        return None
    out = {}
    for typ, counts in block.items():
        if typ not in TYPES:
            return None
        clean = _count_block(counts, ORDER)
        if clean is None:
            return None
        out[typ] = clean
    return out


EXPORT_KEYS = ("schema", "tool", "generated", "contributor", "recorded", "unidentified",
               "rarity", "by_type", "by_side", "new_vs_duplicate", "by_month")
OPTIONAL_EXPORT_KEYS = ("uid_hint",)                  # 可有可无的键：只有这些，别的一律算夹带
TOOL_RE = re.compile(r"[\w.\- ]{1,60}")


def check_export(obj):
    """检查一份导出文件 → (规范化后的内容或 None, 不合格的原因或 None)。
    文件是别人交上来的，**不可信**：只认 EXPORT_KEYS 里的键和非负整数——多出来的键一律不要，
    免得有人夹带昵称之类的内容，合并后再被原样发布出去。原因里只说哪一块不对，不回显文件里的内容"""
    if not isinstance(obj, dict):
        return None, "不是一个 JSON 对象"
    keys = set(obj)
    if not set(EXPORT_KEYS) <= keys or not keys <= set(EXPORT_KEYS + OPTIONAL_EXPORT_KEYS):
        return None, "顶层的键和约定不一致（多了或少了）"
    if type(obj["schema"]) is not int or obj["schema"] != SCHEMA:
        return None, f"schema 不是 {SCHEMA}（别的工具，或不兼容的版本）"
    if not isinstance(obj["tool"], str) or not TOOL_RE.fullmatch(obj["tool"]):
        return None, "tool 字段的写法不对"
    if not isinstance(obj["generated"], str) or not DATE_RE.fullmatch(obj["generated"]):
        return None, "generated 不是 YYYY-MM-DD"
    try:
        day = datetime.strptime(obj["generated"], "%Y-%m-%d").date()
    except ValueError:
        return None, "generated 不是一个真实存在的日期"
    if not FIRST_DAY <= day <= date.today() + timedelta(days=2):      # 留两天给时区和时钟不准
        return None, "generated 的日期不合理：早于这个功能出现的日子，或者在未来"
    if not isinstance(obj["contributor"], str) or not CONTRIBUTOR_RE.fullmatch(obj["contributor"]):
        return None, "contributor 不是 16 位十六进制"
    for key in ("recorded", "unidentified"):
        if type(obj[key]) is not int or obj[key] < 0:
            return None, f"{key} 不是非负整数"
        if obj[key] > MAX_COUNT:
            return None, f"{key} 大得离谱（超过了 {MAX_COUNT:,}）"
    span = (day - FIRST_DAY).days + 1                 # 从有记录的第一天到导出那天，一共多少天
    if obj["recorded"] + obj["unidentified"] > MAX_PER_DAY * span:
        # 服务器是匿名的：这一条挡住"一天开出一万箱"那种编出来的数据
        return None, f"箱数超过了上限（每天最多 {MAX_PER_DAY} 箱，{span} 天最多 {MAX_PER_DAY * span:,} 箱）"
    clean = {k: obj[k] for k in EXPORT_KEYS[:6]}
    clean["rarity"] = _count_block(obj["rarity"], ORDER)
    clean["by_type"] = _nested(obj["by_type"], TYPES, ORDER)
    clean["by_side"] = _nested(obj["by_side"], SIDES, ORDER)
    nvd = obj["new_vs_duplicate"]
    clean["new_vs_duplicate"] = (_nested(nvd, ("new", "duplicate"), ORDER)
                                 if isinstance(nvd, dict) and set(nvd) <= {"new", "duplicate"} else None)
    for name in ("rarity", "by_type", "by_side", "new_vs_duplicate"):
        if clean[name] is None:
            return None, f"{name} 不合格：只能有约定的键，值只能是非负整数"
    months = obj["by_month"]
    if not isinstance(months, dict) or any(
            not (isinstance(m, str) and (m == UNKNOWN_MONTH or MONTH_RE.fullmatch(m))) for m in months):
        return None, "by_month 的月份不是 YYYY-MM"
    if any(m != UNKNOWN_MONTH and not FIRST_MONTH <= m <= obj["generated"][:7] for m in months):
        return None, "by_month 里有不合理的月份：早于记录功能出现的月份，或者晚于导出当月"
    clean["by_month"] = {}
    for month in months:
        block = _count_block_types(months[month])     # 每个月：{类型: {颜色: 非负整数}}
        if block is None:
            return None, f"by_month 里 {month} 不合格"
        clean["by_month"][month] = block
    # 各个小计必须和总数对得上：对不上的文件要么是坏的，要么是改过的
    recorded = clean["recorded"]
    totals = (("rarity", _total({"r": clean["rarity"]})), ("by_type", _total(clean["by_type"])),
              ("by_side", _total(clean["by_side"])), ("by_month", _total_months(clean["by_month"])))
    for name, total in totals:
        if total != recorded:
            return None, f"{name} 的箱数合计和 recorded 对不上"
    if _total(clean["new_vs_duplicate"]) > recorded:
        return None, "新增 + 重复 比 recorded 还多"
    why = _check_color_consistency(clean, ("by_type", "by_side"), "by_month")
    if why:
        return None, why
    if "uid_hint" in obj:
        hint = obj["uid_hint"]
        if not isinstance(hint, str) or not UID_HINT_RE.fullmatch(hint):
            return None, "uid_hint 不是 5 个数字"
        clean["uid_hint"] = hint
    return clean, None


def validate_export(obj):
    """检查一份导出文件：合格返回规范化后的副本，否则 None。想知道为什么不合格用 check_export()"""
    return check_export(obj)[0]


MERGED_KEYS = ("contributors", "total", "unidentified", "rarity", "type", "side", "new", "duplicate", "month")
OPTIONAL_MERGED_KEYS = ("members",)                    # 带 UID 记号的贡献者名单（见 members()）：新版服务器才随汇总一起回


def _check_members(value, contributors):
    """汇总里可选的 members → [{uid_hint, recorded}] 的副本；不合格返回 None。
    名单里的记号会打到终端上，所以只认 5 个 ASCII 数字：藏不进控制字符"""
    if not isinstance(value, list) or len(value) > min(MAX_MEMBERS, contributors):
        return None
    rows = []
    for row in value:
        if (not isinstance(row, dict) or set(row) != {"uid_hint", "recorded"}
                or not isinstance(row["uid_hint"], str) or not UID_HINT_RE.fullmatch(row["uid_hint"])
                or type(row["recorded"]) is not int or row["recorded"] < 0):
            return None
        rows.append(dict(row))
    return rows


def check_merged(obj):
    """检查一份合并后的汇总（结构同 sum_exports()）→ (规范化后的汇总或 None, 原因或 None)。
    用在服务器回给 python tappo.py submit / community 的数字上：服务器发来的东西同样不可信，
    结构不对就不显示，免得把乱七八糟的内容打到终端上"""
    if not isinstance(obj, dict):
        return None, "汇总的键和约定不一致（多了或少了）"
    keys = set(obj)
    if not set(MERGED_KEYS) <= keys or not keys <= set(MERGED_KEYS + OPTIONAL_MERGED_KEYS):
        return None, "汇总的键和约定不一致（多了或少了）"
    for key in ("contributors", "total", "unidentified"):
        if type(obj[key]) is not int or obj[key] < 0:
            return None, f"{key} 不是非负整数"
    clean = dict(obj)
    if "members" in obj:
        rows = _check_members(obj["members"], obj["contributors"])
        if rows is None:
            return None, "members 不合格：只能是 {uid_hint, recorded} 的列表，人数不超过贡献者数"
        clean["members"] = rows
    clean["rarity"] = _count_block(obj["rarity"], ORDER)
    clean["type"] = _nested(obj["type"], TYPES, ORDER)
    clean["new"], clean["duplicate"] = _count_block(obj["new"], ORDER), _count_block(obj["duplicate"], ORDER)
    clean["side"] = (_nested(obj["side"], SIDES, ORDER)
                     if isinstance(obj["side"], dict) and set(obj["side"]) == set(SIDES) else None)
    months = obj["month"]
    if not isinstance(months, dict) or any(
            not (isinstance(m, str) and (m == UNKNOWN_MONTH or MONTH_RE.fullmatch(m))) for m in months):
        return None, "month 的月份不是 YYYY-MM"
    clean["month"] = {m: _count_block_types(months[m]) for m in months}
    if any(clean[k] is None for k in ("rarity", "type", "side", "new", "duplicate")) or any(
            b is None for b in clean["month"].values()):
        return None, "小计不合格：只能有约定的键，值只能是非负整数"
    total = clean["total"]
    counts = (("rarity", _total({"r": clean["rarity"]})), ("type", _total(clean["type"])),
              ("side", _total(clean["side"])), ("month", _total_months(clean["month"])))
    for name, n in counts:
        if n != total:
            return None, f"{name} 的箱数合计和 total 对不上"
    if _total({"n": clean["new"], "d": clean["duplicate"]}) > total:
        return None, "新增 + 重复 比 total 还多"
    why = _check_color_consistency(
        dict(clean, rarity=clean["rarity"], type=clean["type"], side=clean["side"],
             new_vs_duplicate={"new": clean["new"], "duplicate": clean["duplicate"]},
             month=clean["month"]), ("type", "side"), "month")
    if why:
        return None, why
    return clean, None


def pick_latest(exports):
    """一批已通过校验的导出 → {贡献者编号: 这个人最新的一份}。同一天的两份取箱数多的"""
    latest = {}
    for e in exports:
        old = latest.get(e["contributor"])
        if old is None or (e["generated"], e["recorded"]) > (old["generated"], old["recorded"]):
            latest[e["contributor"]] = e
    return latest


def sum_exports(latest):
    """把 pick_latest() 的结果逐项相加 → 汇总（结构和 tally() 一样，另加 contributors）"""
    merged = {"contributors": len(latest), "total": 0, "unidentified": 0, "rarity": {}, "type": {},
              "side": {"left": {}, "right": {}}, "new": {}, "duplicate": {}, "month": {}}

    def add(dst, src):
        for key, value in src.items():
            dst[key] = dst.get(key, 0) + value

    for e in latest.values():
        merged["total"] += e["recorded"]
        merged["unidentified"] += e["unidentified"]
        add(merged["rarity"], e["rarity"])
        for typ, counts in e["by_type"].items():
            add(merged["type"].setdefault(typ, {}), counts)
        for side in SIDES:
            add(merged["side"][side], e["by_side"].get(side, {}))
        for kind in ("new", "duplicate"):
            add(merged[kind], e["new_vs_duplicate"].get(kind, {}))
        for month, block in e["by_month"].items():
            for typ, counts in block.items():
                add(merged["month"].setdefault(month, {}).setdefault(typ, {}), counts)
    return merged


def merge_exports(objs):
    """合并一批导出文件的内容（没校验过的也行）→ (汇总, 被拒绝的份数)"""
    objs = list(objs)
    kept = [clean for clean, _ in map(check_export, objs) if clean]
    return sum_exports(pick_latest(kept)), len(objs) - len(kept)


def members(latest):
    """带了 UID 记号的贡献者的名单 → [{uid_hint, recorded}]：箱数多的在前，一样多按记号排，最多 MAX_MEMBERS 位。
    没带记号的人不出现，所以名单比总人数短是正常的；记号不用来去重，两个人记号一样就各算一位"""
    rows = [{"uid_hint": e["uid_hint"], "recorded": e["recorded"]}
            for e in latest.values() if UID_HINT_RE.fullmatch(e.get("uid_hint") or "")]
    return sorted(rows, key=lambda m: (-m["recorded"], m["uid_hint"]))[:MAX_MEMBERS]


# ---------------------------------------------------------------------------
# 文本表格（命令行和合并工具用）
# ---------------------------------------------------------------------------
def pct(x):
    return f"{x * 100:.2f}%"


def label(rarity):
    """一种颜色的名字：金（史诗）、紫（稀有）、蓝（精良）、绿（普通）"""
    return f"{COLORS[rarity]}（{rewards.RARITY_LABELS[rarity]}）"


def pad(text, width, right=False):
    """按显示宽度补空格。表格里只用汉字和 ASCII：这两类的宽度只取决于字符本身（汉字两格、
    ASCII 一格），不看终端的语言设置，所以对齐不会随环境变。别往表格里放「–」「—」这类
    东亚宽度是「待定」的字符——中文终端里占两格、英文终端里占一格"""
    shown = sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)
    fill = " " * max(0, width - shown)
    return fill + text if right else text + fill


COLOR_W = 7                                  # 百分比那一列的宽度：刚好放下 100.00%


def _splits(counts, n):
    """一行按颜色的小计占比。n <= 0（非空但合计为 0 的坏数据）时全部按 0 计，不除零"""
    return "   ".join(pad(pct(counts.get(r, 0) / n if n > 0 else 0.0), COLOR_W, True) for r in ORDER)


def _color_head():
    return "   ".join(pad(COLORS[r], COLOR_W, True) for r in ORDER)


def text_lines(t):
    """一份小计 → 逐行的文本表格"""
    if not t["total"]:
        return ["还没有认出内容的开箱，算不出比例。"]
    head = f"认出内容 {t['total']:,} 箱"
    if t["unidentified"]:
        head += f"（另有 {t['unidentified']:,} 箱没认出，不计入）"
    if t.get("contributors"):
        head += f"，来自 {t['contributors']} 位贡献者"
    out = [head, "", pad("颜色", 12) + pad("箱数", 8, True) + pad("占比", 9, True)
           + pad("95% 区间", 19, True) + " " + "平均多少箱出一个"]
    for r in rows(t["rarity"]):
        out.append(pad(label(r["rarity"]), 12) + pad(f"{r['n']:,}", 8, True) + pad(pct(r["p"]), 9, True)
                   + pad(f"{pct(r['lo'])} ~ {pct(r['hi'])}", 19, True) + " " + r["every"])
    out.append("")
    out.append(pad("类型", 12) + pad("箱数", 8, True) + pad("占全部", 10, True) + "   " + _color_head())
    for typ in TYPES:
        counts = t["type"].get(typ)
        if not counts or sum(counts.values()) <= 0:
            continue                     # 合计为 0 的空壳类型：没有可算的比例，跳过不崩
        n = sum(counts.values())
        out.append(pad(rewards.TYPE_LABELS[typ], 12) + pad(f"{n:,}", 8, True)
                   + pad(pct(n / t["total"]), 10, True) + "   " + _splits(counts, n))
    return out


def _merge_blocks(blocks):
    """{类型: {颜色: 数量}} → {颜色: 数量}"""
    counts = {}
    for block in blocks.values():
        for r, n in block.items():
            counts[r] = counts.get(r, 0) + n
    return counts


def month_lines(t):
    """按月的小计 → 逐行文本（看掉率有没有随时间、随版本变化）"""
    months = sorted(t["month"])
    if not months:
        return []
    out = ["", pad("月份", 10) + pad("箱数", 8, True) + "   " + _color_head()]
    for month in months:
        counts = _merge_blocks(t["month"][month])
        n = sum(counts.values())
        if n <= 0:
            continue                     # 合计为 0 的空壳月份：没有可算的比例，跳过不崩
        out.append(pad("时刻未知" if month == UNKNOWN_MONTH else month, 10)
                   + pad(f"{n:,}", 8, True) + "   " + _splits(counts, n))
    return out


def _cells(counts, n):
    """一列按颜色的小计占比。n <= 0（非空但合计为 0 的坏数据）时全部按 0 计，不除零"""
    return [pct(counts.get(r, 0) / n if n > 0 else 0.0) for r in ORDER]


def mask_hint(hint):
    """记号 12389 → 12****389（四颗星只是提醒中间藏着位数，藏的位数不一定正好是 4）；不合格的记号 → 空串"""
    return f"{hint[:2]}****{hint[2:]}" if UID_HINT_RE.fullmatch(hint or "") else ""


def member_lines(t):
    """汇总里可选的「带 UID 记号的贡献者」名单 → 逐行文本（最多列 MEMBER_SHOW 位）；没有名单就不输出"""
    rows = t.get("members") or []
    if not rows:
        return []
    width = max(len(f"{row['recorded']:,}") for row in rows)
    out = ["", "带 UID 记号的贡献者（记号 = 自己愿意提供的 UID 首两位 + 末三位，真假无法验证；箱数多的在前）："]
    out += [f"  {i:>3}  {mask_hint(row['uid_hint'])}  {row['recorded']:>{width},} 箱" for i, row in enumerate(rows[:MEMBER_SHOW], 1)]
    if len(rows) > MEMBER_SHOW:
        out.append(f"       另有 {len(rows) - MEMBER_SHOW} 位没有列出")
    return out


def markdown(t):
    """一份小计 → 可以直接贴进文档的 Markdown：颜色总表，再按类型、左右箱、月份各一张"""
    if not t["total"]:
        return ["还没有认出内容的开箱，算不出比例。"]
    head = f"认出内容 {t['total']:,} 箱"
    if t["unidentified"]:
        head += f"（另有 {t['unidentified']:,} 箱没认出内容，不计入）"
    if t.get("contributors"):
        head += f"，来自 {t['contributors']} 位贡献者"
    lines = [f"**{head}**", "", "| 颜色 | 箱数 | 占比 | 95% 区间 | 平均多少箱出一个 |", "|---|---:|---:|---|---:|"]
    for r in rows(t["rarity"]):
        lines.append(f"| {label(r['rarity'])} | {r['n']:,} | {pct(r['p'])} "
                     f"| {pct(r['lo'])} ~ {pct(r['hi'])} | {r['every']} |")
    split_head = "| " + " | ".join(COLORS[r] for r in ORDER) + " |"      # 金 | 紫 | 蓝 | 绿
    split_rule = "|---:" * len(ORDER) + "|"
    lines += ["", "**按类型**（各列是该类型内部的占比）", "", "| 类型 | 箱数 | 占全部 " + split_head,
              "|---|---:|---:" + split_rule]
    for typ in TYPES:
        counts = t["type"].get(typ)
        if counts and sum(counts.values()) > 0:      # 合计为 0 的空壳类型不输出（防除零）
            n = sum(counts.values())
            lines.append(f"| {rewards.TYPE_LABELS[typ]} | {n:,} | {pct(n / t['total'])} "
                         + "| " + " | ".join(_cells(counts, n)) + " |")
    lines += ["", "**左箱 / 右箱**", "", "| 位置 | 箱数 " + split_head, "|---|---:" + split_rule]
    for side in SIDES:
        counts = t["side"].get(side) or {}
        if counts and sum(counts.values()) > 0:      # 合计为 0 的空壳侧不输出（防除零）
            n = sum(counts.values())
            lines.append(f"| {'左箱' if side == 'left' else '右箱'} | {n:,} "
                         + "| " + " | ".join(_cells(counts, n)) + " |")
    months = sorted(t["month"])
    if months:
        lines += ["", "**按月份**（看掉率有没有随时间、随版本变化）", "", "| 月份 | 箱数 " + split_head,
                  "|---|---:" + split_rule]
        for month in months:
            counts = _merge_blocks(t["month"][month])
            n = sum(counts.values())
            if n <= 0:                               # 合计为 0 的空壳月份不输出（防除零）
                continue
            lines.append(f"| {'时刻未知' if month == UNKNOWN_MONTH else month} | {n:,} "
                         + "| " + " | ".join(_cells(counts, n)) + " |")
    marked = t.get("members") or []
    if marked:
        lines += ["", "**带 UID 记号的贡献者**（记号 = 自己愿意提供的 UID 首两位 + 末三位，真假无法验证）", "",
                  "| # | UID 记号 | 箱数 |", "|---:|---|---:|"]
        lines += [f"| {i} | {mask_hint(row['uid_hint'])} | {row['recorded']:,} |"
                  for i, row in enumerate(marked[:MEMBER_SHOW_MD], 1)]
        if len(marked) > MEMBER_SHOW_MD:
            lines.append(f"|  | 另有 {len(marked) - MEMBER_SHOW_MD} 位 |  |")
    return lines
