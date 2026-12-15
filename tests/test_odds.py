# -*- coding: utf-8 -*-
"""爆率统计、去敏导出、合并的离线测试：比例和置信区间算得对不对、导出里到底有什么、
合并时怎么去重和拒收。不连真实应用；登记表、导出文件、合并工具的输出都只写临时目录，
真实的 tappo_history.jsonl / tappo_items.json / tappo_export.json 一个字都不会被碰到。
用法：python tests/test_odds.py"""
import copy
import json
import os
import random
import subprocess
import sys
import tempfile
import unicodedata
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):   # 默认 GBK 控制台/管道打不出「・」(U+30FB) 会崩，统一按 UTF-8 容错输出
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import odds
import rewards

# 合成数据横跨 2026 年 9~11 月，比「记录功能出现」还早。这个文件里临时把校验的合理范围放宽到 9 月；
# 命令行那一项（C 系列）另起进程、用的是真实范围，所以那几份文件都写成 12 月 7 日
REAL_FIRST_DAY, REAL_FIRST_MONTH = odds.FIRST_DAY, odds.FIRST_MONTH
odds.FIRST_DAY, odds.FIRST_MONTH = date(2026, 9, 1), "2026-09"

_tmp = Path(tempfile.mkdtemp(prefix="tappo_odds_test_"))
REG = _tmp / "items.json"


def listing():
    """项目目录里的文件（名字、大小、修改时间）。守护一直在写的运行数据不算：日志、开箱记录、物品表、战报、状态文件"""
    return sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in ROOT.iterdir()
                  if not (p.name.startswith("tappo_") and p.suffix in (".log", ".json", ".jsonl", ".html")))


before_files = listing()
results = []


def check(name, cond):
    results.append((name, bool(cond)))
    print(("PASS  " if cond else "FAIL  ") + name)


# ============================ W. 置信区间 ============================
def wilson_by_solving(k, n, z=odds.Z95):
    """独立算法：Wilson 区间的两个端点就是方程 (p̂ − p)² = z²·p(1−p)/n 的两个根，直接二分求根"""
    phat = k / n

    def f(p):
        return (phat - p) ** 2 - z * z * p * (1 - p) / n

    def root_up(a, b):                 # f(a) ≤ 0 < f(b)
        for _ in range(200):
            m = (a + b) / 2
            if f(m) > 0:
                b = m
            else:
                a = m
        return (a + b) / 2

    def root_down(a, b):               # f(a) ≥ 0 > f(b)
        for _ in range(200):
            m = (a + b) / 2
            if f(m) < 0:
                b = m
            else:
                a = m
        return (a + b) / 2

    return (0.0 if k == 0 else root_down(0.0, phat)), (1.0 if k == n else root_up(phat, 1.0))


ok = True
for k, n in [(0, 10), (1, 10), (5, 10), (10, 10), (81, 100), (0, 1), (1, 1), (37, 1000), (0, 5000),
             (1234, 5678), (3, 96), (2, 2), (99, 100)]:
    p, lo, hi = odds.wilson(k, n)
    r_lo, r_hi = wilson_by_solving(k, n)
    ok = ok and abs(lo - r_lo) < 1e-9 and abs(hi - r_hi) < 1e-9 and p == k / n and lo <= p <= hi
check("W1 Wilson 95% 区间：和「直接解方程求根」的独立算法逐个端点一致（含 0 次、全中、大小样本）", ok)
check("W1b n = 0 时占比和区间都是 0；区间端点不会越出 [0, 1]", odds.wilson(0, 0) == (0.0, 0.0, 0.0)
      and all(0 <= odds.wilson(k, 7)[i] <= 1 for k in range(8) for i in (1, 2)))
check("W1c 样本越多区间越窄；一次都没出的上界不是 0（10 次全没出 ≠ 概率为 0），但样本大了会收紧",
      (odds.wilson(50, 100)[2] - odds.wilson(50, 100)[1]) > (odds.wilson(500, 1000)[2] - odds.wilson(500, 1000)[1])
      and abs(odds.wilson(0, 10)[2] - 0.2775) < 0.001 and odds.wilson(0, 1000)[2] < 0.004)

# ============================ T. 小计 ============================
CAT = [("accessory:accessory_1", "accessory", "epic"), ("accessory:accessory_2", "accessory", "rare"),
       ("accessory:accessory_3", "accessory", "uncommon"), ("accessory:accessory_4", "accessory", "common"),
       ("character_skin:role_1_1001", "character_skin", "common"), ("character_skin:role_2_1002", "character_skin", "rare"),
       ("emote:emote_1_a", "emote", "common"), ("emote:emote_2_b", "emote", "uncommon"),
       ("hat:x", "hat", "common"),               # 类型不认识 → 不计入
       ("misc:thing", "accessory", None)]        # 稀有度未知 → 不计入
WEIGHTS = [2, 10, 25, 60, 30, 5, 40, 12, 3, 7]
REGISTRY = {"v": 1, "alias": {"emote_atlas/z.png": "emote:emote_1_a", "accessory_atlas/q.png": "img:accessory_atlas/q"},
            "items": {key: {"type": typ, "rarity": rar, "name": f"名字{i}"}
                      for i, (key, typ, rar) in enumerate(CAT)}}
REGISTRY["items"]["img:accessory_atlas/q"] = {"type": "accessory", "rarity": "rare"}
rng = random.Random(20261207)
BASE = datetime(2026, 9, 3, 8, 0, 0).timestamp()
records = []
for i in range(6000):
    key, _typ, _rar = rng.choices(CAT, WEIGHTS)[0]
    rec = {"ts": BASE + i * 900.0, "side": "left" if i % 2 else "right", "item": key,
           "new": rng.choice([True, False, None])}
    if i % 97 == 0:
        rec["item"] = None                                    # 没认出内容
    if i % 89 == 0:
        rec["item"] = "img:emote_atlas/z.png"                 # 只在弹窗里见过：靠对照表认出
    if i % 83 == 0:
        rec["item"] = "img:accessory_atlas/q.png"             # 对照表指向的仍是临时条目，但条目里有稀有度
    if i % 79 == 0:
        rec["item"] = "accessory:bare_5"                      # 登记表里没有：类型能推出来，稀有度推不出来
    if i % 71 == 0:
        rec["side"] = "up"                                    # 坏记录：整条不算
    records.append(rec)
records.append({"side": "right", "item": "accessory:accessory_1"})      # 没有时刻：照常数，月份记成 unknown


def expected(recs):
    """独立写法的小计：先用最直白的规则给每条记录定性，再用 Counter 数"""
    c = {"total": 0, "unidentified": 0, "rarity": Counter(), "type": Counter(), "side": Counter(),
         "new": Counter(), "duplicate": Counter(), "month": Counter()}
    for r in recs:
        if r.get("side") not in ("left", "right"):
            continue
        key = r.get("item")
        if isinstance(key, str) and key.startswith("img:"):
            key = REGISTRY["alias"].get(key[4:], key)
        known = REGISTRY["items"].get(key) or {}
        typ = known.get("type") or (key.split(":")[0] if key and not key.startswith("img:") else None)
        rar = known.get("rarity")
        if typ not in ("character_skin", "accessory", "emote") or rar not in ("epic", "rare", "uncommon", "common"):
            c["unidentified"] += 1
            continue
        c["total"] += 1
        c["rarity"][rar] += 1
        c["type"][(typ, rar)] += 1
        c["side"][(r["side"], rar)] += 1
        if r.get("new") is True:
            c["new"][rar] += 1
        if r.get("new") is False:
            c["duplicate"][rar] += 1
        month = datetime.fromtimestamp(r["ts"]).strftime("%Y-%m") if "ts" in r else "unknown"
        c["month"][(month, typ, rar)] += 1
    return c


t = odds.tally(records, REGISTRY)
e = expected(records)
flat_type = {}
for (typ, rar), n in e["type"].items():
    flat_type.setdefault(typ, Counter())[rar] += n
flat_side = {}
for (s, rar), n in e["side"].items():
    flat_side.setdefault(s, Counter())[rar] += n
flat_month = {}
for (m, typ, rar), n in e["month"].items():
    flat_month.setdefault(m, {}).setdefault(typ, Counter())[rar] += n
check("T1 小计：认出的总数、没认出的数、各颜色箱数，和独立写法的结果一致",
      t["total"] == e["total"] == sum(e["rarity"].values()) and t["unidentified"] == e["unidentified"]
      and t["rarity"] == dict(e["rarity"]) and t["total"] > 5000 and t["unidentified"] > 100)
check("T1b 按类型、左右箱、新增/重复、月份的小计都对得上；没有时刻的那一箱归到 unknown 月份",
      {k: dict(v) for k, v in t["type"].items()} == {k: dict(v) for k, v in flat_type.items()}
      and {k: dict(v) for k, v in t["side"].items()} == {k: dict(v) for k, v in flat_side.items()}
      and t["new"] == dict(e["new"]) and t["duplicate"] == dict(e["duplicate"])
      and {m: {typ: dict(c) for typ, c in b.items()} for m, b in t["month"].items()}
      == {m: {typ: dict(c) for typ, c in b.items()} for m, b in flat_month.items()}
      and sorted(t["month"]) == ["2026-09", "2026-10", "2026-11", "unknown"])
check("T1c 每一条记录的定性：认出的类型和颜色和独立规则一致；没认出的那几类各自都被排除",
      all(odds.classify(r, REGISTRY) == (REGISTRY["items"][r["item"]]["type"], REGISTRY["items"][r["item"]]["rarity"])
          for r in records if isinstance(r, dict) and r.get("item") in REGISTRY["items"]
          and r["item"] != "hat:x" and r["item"] != "misc:thing" and r.get("side") in odds.SIDES)
      and odds.classify({"side": "left", "item": None}, REGISTRY) is None
      and odds.classify({"side": "left", "item": ""}, REGISTRY) is None
      and odds.classify({"side": "left", "item": "img:never_seen.png"}, REGISTRY) is None
      and odds.classify({"side": "left", "item": "hat:x"}, REGISTRY) is None
      and odds.classify({"side": "left", "item": "misc:thing"}, REGISTRY) is None
      and odds.classify({"side": "left", "item": "accessory:bare_5"}, REGISTRY) is None
      and odds.classify({"side": "left", "item": "img:emote_atlas/z.png"}, REGISTRY) == ("emote", "common")
      and odds.classify({"side": "left", "item": "img:accessory_atlas/q.png"}, REGISTRY) == ("accessory", "rare")
      and odds.classify({"side": "left"}, None) is None)
truth = Counter()                                   # 各颜色的真实概率 = 这种颜色的物品权重之和 / 全部
for (_, typ, rar), w in zip(CAT, WEIGHTS):
    if rar and typ != "hat":
        truth[rar] += w
tot_w = sum(truth.values())
n = t["total"]
ok = True
for i, r in enumerate(odds.ORDER):
    p_true = truth[r] / tot_w
    row = odds.rows(t["rarity"])[i]
    ok = ok and row["n"] == t["rarity"][r] and row["p"] == t["rarity"][r] / n and row["color"] == odds.COLORS[r]
    ok = ok and abs(row["p"] - p_true) < 4 * (p_true * (1 - p_true) / n) ** 0.5     # 抽样误差范围内
check("T2 用已知分布造 6000 箱：四种颜色的观测比例都落在真实概率的抽样误差内（4 个标准差）", ok)
rows_ = odds.rows(t["rarity"])
check("T2b 逐行数字：顺序金→绿、占比合计为 1、区间包含占比；「平均多少箱出一个」= 1/占比（10 箱以上取整，以内留一位小数）",
      [r["rarity"] for r in rows_] == list(odds.ORDER) and abs(sum(r["p"] for r in rows_) - 1) < 1e-12
      and all(r["lo"] <= r["p"] <= r["hi"] for r in rows_)
      and odds.every_text(0.5) == "约 2.0 箱" and odds.every_text(1) == "约 1.0 箱"
      and odds.every_text(0.0105) == "约 95 箱" and odds.every_text(0.6995) == "约 1.4 箱" and odds.every_text(0) == "—"
      and all(r["every"] == odds.every_text(r["p"]) for r in rows_))
check("T2c 一次都没出的颜色：占比 0、区间上界不为 0（「没见过」不等于「不可能」）、没有平均间隔",
      odds.rows({"common": 50})[0]["p"] == 0 and odds.rows({"common": 50})[0]["hi"] > 0
      and odds.rows({"common": 50})[0]["every"] == "—" and odds.rows({})[0]["n"] == 0
      and odds.rows({"epic": 1, "common": 2})[0]["every"] == "约 3.0 箱"
      and odds.rows({"epic": 4})[0]["every"] == "约 1.0 箱")
check("T3 时间戳离谱的记录不会让小计崩掉（归到 unknown 月份）；不是字典的、没有左右箱的记录整条不算；认不出内容的照常计入「没认出」",
      odds.tally([{"ts": 10 ** 20, "side": "left", "item": "accessory:accessory_1"},
                  {"ts": None, "side": "right", "item": "accessory:accessory_1"}], REGISTRY)["month"]
      == {"unknown": {"accessory": {"epic": 2}}}
      and odds.tally([None, "x", {"ts": 1}, {"side": "up", "item": "accessory:accessory_1"},
                      {"side": "left", "item": 5}, {"side": "left", "item": ["a"]}], REGISTRY)
      == dict(odds.tally([], None), unidentified=2)
      and odds.tally([], None) == odds.tally([], {}))

# ============================ E. 去敏导出 ============================
cid = "0123456789abcdef"
exp = odds.build_export(records, REGISTRY, cid, "9.9.9", today=datetime(2026, 12, 7, 13, 24, 56))
check("E1 导出的键就是这 11 个，没有别的",
      set(exp) == {"schema", "tool", "generated", "contributor", "recorded", "unidentified", "rarity",
                   "by_type", "by_side", "new_vs_duplicate", "by_month"}
      and exp["schema"] == 1 and exp["tool"] == "wuwa-tappo-autochest 9.9.9" and exp["contributor"] == cid)
check("E1b 日期只到天：生成时刻的时分秒不进文件", exp["generated"] == "2026-12-07"
      and odds.build_export(records, REGISTRY, cid, "1", today=datetime(2026, 12, 9, 3, 4, 5))["generated"] == "2026-12-09")


def leaves(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from leaves(v, path + "/" + str(k))
    else:
        yield path, obj


string_leaves = {p for p, v in leaves(exp) if isinstance(v, str)}
check("E2 导出里的每个值要么是非负整数，要么是那 3 个说明性的字符串；没有小数（时间戳）、列表、空值、布尔值",
      all(type(v) is int and v >= 0 for p, v in leaves(exp) if p not in string_leaves)
      and string_leaves == {"/tool", "/generated", "/contributor"}
      and not any(isinstance(v, (float, list, type(None), bool)) for _, v in leaves(exp)))
dumped = json.dumps(exp, ensure_ascii=False)
check("E2b 导出里没有任何物品：物品键、物品名、图片路径都不出现；时间最细只到月",
      not any(s in dumped for s in ("accessory_1", "role_1_1001", "emote_1_a", "名字", "atlas", ".png", "img:", "bare"))
      and all(m == "unknown" or odds.MONTH_RE.fullmatch(m) for m in exp["by_month"])
      and ":" not in exp["generated"] and "unknown" in exp["by_month"])
check("E2c 小计和 tally 一致：每一块的总数都等于认出内容的箱数；为 0 的项不写",
      sum(exp["rarity"].values()) == exp["recorded"] == t["total"] and exp["unidentified"] == t["unidentified"]
      and sum(sum(c.values()) for c in exp["by_type"].values()) == exp["recorded"]
      and sum(sum(c.values()) for c in exp["by_side"].values()) == exp["recorded"]
      and sum(sum(c.values()) for m in exp["by_month"].values() for c in m.values()) == exp["recorded"]
      and sum(sum(c.values()) for c in exp["new_vs_duplicate"].values()) <= exp["recorded"]
      and exp["rarity"] == t["rarity"] and all(0 not in c.values() for c in exp["by_type"].values())
      and exp["by_type"]["character_skin"] == {"rare": t["type"]["character_skin"]["rare"],
                                               "common": t["type"]["character_skin"]["common"]}
      and set(exp["by_side"]) == {"left", "right"} and "hat" not in exp["by_type"])
exp2 = odds.build_export(records, REGISTRY, cid, "9.9.9", today=datetime(2026, 12, 7, 23, 59, 59))
check("E2d 同样的记录、同一天导出 → 文件内容完全一样（可以复核：重跑一遍结果不变）", exp == exp2)
tiny = odds.build_export([], {"v": 1, "items": {}, "alias": {}}, cid, "1.2.0", today=datetime(2026, 12, 7))
check("E2e 一箱都没记录：导出是全 0 的合法文件，不报错",
      tiny["recorded"] == 0 and tiny["rarity"] == {} and tiny["by_month"] == {} and tiny["by_type"] == {}
      and tiny["by_side"] == {"left": {}, "right": {}})

# ============================ U. 可选的 UID 记号 ============================
check("U1 uid_hint_of：只取首两位 + 末三位（中间的空格不要）；全角数字、带字母、不足 8 位（中间藏不住 3 位）、不是字符串 → None",
      odds.uid_hint_of("123456789") == "12789" and odds.uid_hint_of(" 10 0000 678 ") == "10678"
      and odds.uid_hint_of("1234567890") == "12890" and odds.uid_hint_of("12345678") == "12678"
      and odds.uid_hint_of("１２３４５６７８９") is None and odds.uid_hint_of("1234567a9") is None
      and odds.uid_hint_of("1234567") is None and odds.uid_hint_of("12 34 56 7") is None
      and odds.uid_hint_of("") is None and odds.uid_hint_of("  ") is None and odds.uid_hint_of(None) is None
      and odds.uid_hint_of(123456789) is None and odds.UID_MIN_DIGITS == 8)
no_hint = odds.export_from_tally(odds.tally([], None), cid, "1.5.0", today=datetime(2026, 12, 7))
with_hint = odds.export_from_tally(odds.tally([], None), cid, "1.5.0", today=datetime(2026, 12, 7), uid_hint="12889")
check("U2 带记号的导出：只多一个 uid_hint 键（排在最后），其余 11 个键和不带时完全一样；"
      "记号没给 / 不合格（位数不对、全角、不是字符串）→ 没有这个键",
      list(with_hint) == list(odds.EXPORT_KEYS) + ["uid_hint"] and with_hint["uid_hint"] == "12889"
      and {k: v for k, v in with_hint.items() if k != "uid_hint"} == no_hint
      and list(no_hint) == list(odds.EXPORT_KEYS)
      and all("uid_hint" not in odds.export_from_tally(odds.tally([], None), cid, "1.5.0", today=datetime(2026, 12, 7), uid_hint=bad)
              for bad in (None, "", "1234", "123456", "１２３４５", 12345, True)))
check("U2b mask_hint：12****889 这样的写法（只是提醒中间藏了位数）；不合格的记号 → 空串",
      odds.mask_hint("12889") == "12****889" and odds.mask_hint("00000") == "00****000"
      and odds.mask_hint("1234") == "" and odds.mask_hint(None) == "")

# ============================ E. 贡献者编号 ============================
def _raises(exc, fn, *args):
    try:
        fn(*args)
    except exc:
        return True
    except Exception:
        return False
    return False


c1 = odds.ensure_contributor(REG)
c2 = odds.ensure_contributor(REG)
saved = json.loads(REG.read_text(encoding="utf-8"))
check("E3 贡献者编号：16 位十六进制的随机数，第一次生成后记在物品表里，之后一直是同一个",
      odds.CONTRIBUTOR_RE.fullmatch(c1) and c1 == c2 == saved["contributor"] and saved.get("v") == 1
      and saved["items"] == {} and saved["alias"] == {})
d = rewards.Names()
d.sections = {"accessory": {"1000": "阿布"}}
rewards.record_opening(None, "left", api={"asset_name": "accessory_1000", "asset_type": "accessory"},
                       ts=1700000000, history_path=_tmp / "h.jsonl", registry_path=REG, dictionary=d)
check("E3b 守护开箱后改写物品表，贡献者编号还在（登记表的其它内容也还在）",
      json.loads(REG.read_text(encoding="utf-8")).get("contributor") == c1
      and "accessory:accessory_1000" in json.loads(REG.read_text(encoding="utf-8"))["items"])
c3 = odds.ensure_contributor(_tmp / "other.json")
check("E3c 另一台电脑（另一份物品表）得到的是另一个编号；编号里只有 0-9a-f",
      c3 != c1 and odds.CONTRIBUTOR_RE.fullmatch(c3) and c3 == c3.lower()
      and c3 == json.loads((_tmp / "other.json").read_text(encoding="utf-8"))["contributor"])
REG2 = _tmp / "bad.json"
REG2.write_text('{"v":1,"items":{},"contributor":"not-a-valid-id"}', encoding="utf-8")
check("E3d 物品表里的编号格式不对 → 重新生成一个合格的", odds.CONTRIBUTOR_RE.fullmatch(odds.ensure_contributor(REG2)))
check("E3e 物品表写不进去：抛 OSError（调用方据此报错，而不是悄悄换一个编号）",
      _raises(OSError, odds.ensure_contributor, _tmp / "nope" / "items.json"))


# ============================ V. 导出文件的校验 ============================
clean = odds.validate_export(json.loads(dumped))
check("V1 自己导出的文件能通过校验，校验后的内容和导出的一致", clean is not None and clean == json.loads(dumped))
check("V1b 全 0 的导出也合格", odds.validate_export(tiny) is not None)
check("V0 默认的合理范围：导出日期不早于 1.2.0 发布的那天（2026-12-07），月份不早于记录功能出现的月份（2026-12）",
      REAL_FIRST_DAY == date(2026, 12, 7) and REAL_FIRST_MONTH == "2026-12" and odds.MAX_COUNT == 1_000_000)


def reject(mutate):
    obj = json.loads(dumped)
    mutate(obj)
    return odds.validate_export(obj) is None


def bump_all(obj, k=1):
    """给各块同时加上 k 箱普通配件，让总数保持自洽"""
    obj["recorded"] += k
    obj["rarity"]["common"] = obj["rarity"].get("common", 0) + k
    obj["by_type"]["accessory"]["common"] += k
    obj["by_side"]["left"]["common"] = obj["by_side"]["left"].get("common", 0) + k
    obj["by_month"]["2026-09"]["accessory"]["common"] += k


def consistent_unknown_type(obj):
    """加一种不认识的类型，同时把各处的总数都对齐：这份文件唯一的毛病就是那个键"""
    bump_all(obj)
    obj["by_type"]["hat"] = {"common": 1}


cases = [
    ("多了一个顶层键（比如夹带昵称）", lambda o: o.__setitem__("nickname", "x")),
    ("布尔值冒充整数", lambda o: o["rarity"].__setitem__("common", True)),
    ("负数", lambda o: (bump_all(o), o.__setitem__("unidentified", -1))),
    ("小数", lambda o: o.__setitem__("recorded", o["recorded"] + 0.5)),
    ("认出内容的总数和明细对不上", lambda o: o.__setitem__("recorded", o["recorded"] + 1)),
    ("左右箱的总数和明细对不上", lambda o: o["by_side"].__setitem__("right", {})),
    ("月份的总数和明细对不上", lambda o: o["by_month"].__setitem__("2026-09", {})),
    ("类型的总数和明细对不上", lambda o: o["by_type"].__setitem__("emote", {})),
    ("新增+重复比总数还多", lambda o: o["new_vs_duplicate"].__setitem__("new", {"common": 10 ** 6})),
    ("不认识的颜色名", lambda o: o["rarity"].__setitem__("legendary", 1)),
    ("颜色块里多了一个键", lambda o: o["by_type"]["accessory"].__setitem__("secret", "hi")),
    ("不认识的类型", consistent_unknown_type),
    ("月份的写法带了日", lambda o: o["by_month"].__setitem__("2026-09-07", o["by_month"].pop("2026-09"))),
    ("月份里多了一层", lambda o: o["by_month"].__setitem__("2026-09", {"accessory": {"common": {"x": 1}}})),
    ("生成时间带了时分秒", lambda o: o.__setitem__("generated", "2026-12-07T13:24:56")),
    ("不存在的日期", lambda o: o.__setitem__("generated", "2026-13-01")),
    ("贡献者编号不对", lambda o: o.__setitem__("contributor", "ABC")),
    ("版本号不是 1", lambda o: o.__setitem__("schema", 2)),
    ("少了顶层键", lambda o: o.pop("by_side")),
    ("小计不是对象", lambda o: o.__setitem__("rarity", [1, 2])),
    ("箱数大得离谱", lambda o: o.__setitem__("unidentified", odds.MAX_COUNT + 1)),
    ("导出日期早于这个功能出现", lambda o: o.__setitem__("generated", (odds.FIRST_DAY - timedelta(days=1)).isoformat())),
    ("导出日期在未来", lambda o: o.__setitem__("generated", "2099-01-01")),
    ("月份早于记录功能出现", lambda o: o["by_month"].__setitem__("2026-08", o["by_month"].pop("2026-09"))),
    ("月份晚于导出当月", lambda o: o["by_month"].__setitem__("2027-01", {"accessory": {"common": 1}})),
]
check("V2 结构被改过 / 夹带内容 / 数字对不上 / 数值离谱的文件，逐类都被拒收：" + "；".join(label for label, _ in cases),
      all(reject(fn) for _, fn in cases))
check("V2c 拒收时说得出原因，而且不回显文件里的内容",
      odds.check_export({"nickname": "夹带的昵称"}) == (None, "顶层的键和约定不一致（多了或少了）")
      and odds.check_export([])[1] == "不是一个 JSON 对象"
      and odds.check_export(dict(exp, nickname="夹带的昵称"))[1] == "顶层的键和约定不一致（多了或少了）"
      and "夹带的昵称" not in odds.check_export(dict(exp, nickname="夹带的昵称"))[1]
      and odds.check_export(dict(exp, rarity=dict(exp["rarity"], legendary=1)))[1].startswith("rarity 不合格")
      and odds.check_export(dict(exp, recorded=exp["recorded"] + 1))[1] == "rarity 的箱数合计和 recorded 对不上"
      and odds.check_export(exp)[1] is None and odds.check_export(exp)[0] == clean)
check("V2b 不是对象、是 None：拒收", odds.validate_export("x") is None and odds.validate_export(None) is None
      and odds.validate_export([]) is None)
ok = True
for obj in (json.loads(dumped), tiny):
    obj = copy.deepcopy(obj)
    obj["new_vs_duplicate"] = {"new": obj["new_vs_duplicate"]["new"]}          # 只报新增、没报重复：允许
    ok = ok and odds.validate_export(obj) is not None
obj = copy.deepcopy(tiny)
obj["by_side"] = {"left": {}}                                                  # 右箱一次没开：允许
ok = ok and odds.validate_export(obj) is not None
obj["by_side"] = {}
ok = ok and odds.validate_export(obj) is not None
obj["tool"] = "别的工具 v1 <script>"
ok = ok and odds.validate_export(obj) is None                                   # tool 字段不许乱写
check("V3 合法的缺省（没报重复、某一侧 0 箱）不会被误拒；tool 字段里有尖括号/脚本 → 拒收", ok)
BAD_HINT = "uid_hint 不是 5 个数字"
check("V5 可选的 uid_hint：合格的通过（规范化后保留记号）；4 位 / 6 位 / 全角数字 / 混了字母 / 带空格 / 空串 / 是数字 / 是布尔 → 拒收，原因不回显内容",
      odds.check_export(dict(exp, uid_hint="12889")) == (dict(clean, uid_hint="12889"), None)
      and odds.check_export(dict(tiny, uid_hint="00000"))[1] is None
      and all(odds.check_export(dict(exp, uid_hint=v)) == (None, BAD_HINT)
              for v in ("1234", "123456", "１２３４５", "1234５", "12a45", "1234 ", "", "12 34", 12345, True))
      and "123456" not in odds.check_export(dict(exp, uid_hint="123456"))[1])
check("V5b uid_hint 之外的多余键照旧算夹带；缺了必填键也照旧拒收；数字对不上时先报数字的毛病（记号排在最后查）",
      odds.check_export(dict(exp, uid_hint="12889", nickname="x")) == (None, "顶层的键和约定不一致（多了或少了）")
      and odds.check_export({k: v for k, v in dict(exp, uid_hint="12889").items() if k != "by_side"})[1]
      == "顶层的键和约定不一致（多了或少了）"
      and odds.check_export(dict(exp, uid_hint="1234", recorded=exp["recorded"] + 1))[1] == "rarity 的箱数合计和 recorded 对不上")

# ============================ M. 合并 ============================
def make(cid, day, recs, unidentified=0):
    """手工拼一份合法的导出：recs = {颜色: 箱数}，全部算作左箱、配件、2026-12"""
    counts = {r: n for r, n in recs.items() if n}
    return {"schema": 1, "tool": "wuwa-tappo-autochest 1.2.0", "generated": day, "contributor": cid,
            "recorded": sum(recs.values()), "unidentified": unidentified,
            "rarity": counts, "by_type": {"accessory": dict(counts)},
            "by_side": {"left": dict(counts), "right": {}}, "new_vs_duplicate": {"new": {}, "duplicate": {}},
            "by_month": {"2026-12": {"accessory": dict(counts)}}}


A_ID, B_ID, C_ID = "0123456789abcdef", "fedcba9876543210", "0123456789abcdee"       # 三个假编号
A1 = make(A_ID, "2026-12-01", {"epic": 1, "rare": 2, "common": 7})
A2 = make(A_ID, "2026-12-08", {"epic": 3, "rare": 6, "common": 21}, unidentified=4)        # 同一人更新后的
B = make(B_ID, "2026-12-05", {"rare": 5, "uncommon": 5})
odds.FIRST_DAY = REAL_FIRST_DAY                 # 物理上限按真实的第一天（2026-12-07）算
try:
    check("V4 箱数有物理上限（每天最多 96 箱，接口是匿名的，这一条挡住编出来的数据）：一天开不出 97 箱；"
          "认出的和没认出的合起来算；跨天按天数放宽",
          odds.MAX_PER_DAY == 96 and odds.validate_export(make(A_ID, "2026-12-07", {"common": 96})) is not None
          and odds.check_export(make(A_ID, "2026-12-07", {"common": 97}))[1]
          == "箱数超过了上限（每天最多 96 箱，1 天最多 96 箱）"
          and odds.validate_export(make(A_ID, "2026-12-08", {"common": 97}, unidentified=95)) is not None
          and odds.check_export(make(A_ID, "2026-12-08", {"common": 97}, unidentified=96))[1]
          == "箱数超过了上限（每天最多 96 箱，2 天最多 192 箱）")
finally:
    odds.FIRST_DAY = date(2026, 9, 1)
merged, rejected = odds.merge_exports([A1, A2, B, {"junk": True}, "x"])
check("M1 同一个贡献者的多份导出只算最新的一份（不重复累计）；坏文件拒收并计数",
      rejected == 2 and merged["contributors"] == 2 and merged["total"] == 40
      and merged["unidentified"] == 4 and merged["rarity"] == {"epic": 3, "rare": 11, "uncommon": 5, "common": 21}
      and merged["side"]["left"] == merged["rarity"] and merged["month"]["2026-12"] == {"accessory": merged["rarity"]}
      and merged["type"] == {"accessory": merged["rarity"]})
m2, _ = odds.merge_exports([A1, A2])
m3, _ = odds.merge_exports([A2, A1])
m_same_day, _ = odds.merge_exports([make(C_ID, "2026-12-08", {"common": 10}), make(C_ID, "2026-12-08", {"common": 30})])
check("M1b 先后顺序不影响结果；同一天的两份取箱数多的那份",
      m2 == m3 and m2["total"] == 30 and m_same_day["total"] == 30 and m_same_day["contributors"] == 1)
check("M1c 一份都没有：全 0、0 位贡献者", odds.merge_exports([]) == (
    {"contributors": 0, "total": 0, "unidentified": 0, "rarity": {}, "type": {}, "side": {"left": {}, "right": {}},
     "new": {}, "duplicate": {}, "month": {}}, 0))
parts = [records[:2000], records[2000:4000], records[4000:]]
exports = [odds.build_export(p, REGISTRY, f"{i:016x}", "1.2.0", today=datetime(2026, 12, 7)) for i, p in enumerate(parts)]
merged, rejected = odds.merge_exports(exports + [exports[1]])                  # 第二个人交了两次
whole = odds.tally(records, REGISTRY)
same = all(merged[k] == whole[k] for k in ("total", "unidentified", "rarity", "type", "side", "new", "duplicate", "month"))
check("M2 三个人各交一份导出 → 合并结果 == 把三个人的原始记录放在一起直接数（每一块都相同）",
      rejected == 0 and merged["contributors"] == 3 and same and len(parts) == 3)
H1, H_B, H_C = dict(A2, uid_hint="12889"), dict(B, uid_hint="10678"), dict(make(C_ID, "2026-12-05", {"common": 4}), uid_hint="12889")
latest = odds.pick_latest([A1, H1, H_B, H_C])
marked = odds.members(latest)
check("M3 带记号的导出照常合并（记号不参与任何计算）；members()：只列带记号的人，箱数多的在前、一样多按记号排；"
      "两个人记号一样也各算一位（记号不用来去重）；不带记号的不出现；没有人就返回空列表",
      odds.merge_exports([H1, H_B, H_C])[0] == odds.merge_exports([A2, B, make(C_ID, "2026-12-05", {"common": 4})])[0]
      and marked == [{"uid_hint": "12889", "recorded": 30}, {"uid_hint": "10678", "recorded": 10}, {"uid_hint": "12889", "recorded": 4}]
      and len(odds.pick_latest([H1, H_C])) == 2 and odds.members({}) == [] and odds.members(odds.pick_latest([A1, B])) == []
      and odds.members(odds.pick_latest([dict(A1, uid_hint="1234")])) == [])       # 不合格的记号进不了名单
crowd = {f"{i:016x}": dict(make(f"{i:016x}", "2026-12-07", {"common": i % 50 + 1}), uid_hint=f"{i:05d}") for i in range(2500)}
crowd_list = odds.members(crowd)
check("M3b 名单最多 MAX_MEMBERS 位：留下的都是箱数多的，顺序照旧", odds.MAX_MEMBERS == 2000 and len(crowd_list) == 2000
      and min(m["recorded"] for m in crowd_list) == 11 and crowd_list[0]["recorded"] == 50
      and crowd_list == sorted(crowd_list, key=lambda m: (-m["recorded"], m["uid_hint"])))

# ============================ X. 文本输出 ============================
def cells(text):
    """显示宽度：汉字两格、ASCII 一格（和 odds.pad 相互独立的一份实现）"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


lines = odds.text_lines(whole)
months = odds.month_lines(whole)
color_rows = lines[3:7]
ok = len(color_rows) == 4
for r, line in zip(odds.rows(whole["rarity"]), color_rows):
    interval = f"{odds.pct(r['lo'])} ~ {odds.pct(r['hi'])}"
    at = line.index(interval)
    ok = ok and cells(line[:at]) + len(interval) == 48 and line[at + len(interval):] == " " + r["every"] \
        and line.startswith(odds.label(r["rarity"]))
check("X1 颜色表：四种颜色各一行，箱数/占比/区间的右边缘都落在同一格（表头 65 格宽，数据行区间止于第 48 格）",
      ok and cells(lines[2]) == 48 + 1 + 16 and lines[2].startswith("颜色") and "认出内容" in lines[0]
      and "箱没认出，不计入" in lines[0] and len(lines) == 12)
check("X1b 类型表和月份表：表头与每一行显示宽度相同（70 格 / 58 格）；时刻未知的那几箱单独一行；没有宽度看环境的字符",
      lines[8].startswith("类型") and all(cells(l) == 70 for l in lines[8:12])
      and len(months) == 6 and all(cells(l) == 58 for l in months[1:]) and "2026-11" in months[-2]
      and "时刻未知" in months[-1] and "unknown" not in "".join(months)
      and not any(unicodedata.east_asian_width(ch) == "A" for l in lines + months for ch in l))
md = odds.markdown(whole)
tables = [l for l in md if l.startswith("|")]
text = "\n".join(md)
check("X1c Markdown：颜色总表（四行、每行五个格），另有按类型、左箱 / 右箱、按月份三张表，同一张表里每行的格数相同",
      md[0].startswith("**认出内容") and md[2].startswith("| 颜色 |") and md[4].startswith("| 金（史诗） |")
      and sum(l.count("|") == 6 for l in tables) == 6 and tables.count("|---|---:|---:|---|---:|") == 1
      and "**按类型**" in text and "**左箱 / 右箱**" in text and "**按月份**" in text
      and sum(l.count("|") == 8 for l in tables) == 2 + len(whole["type"])            # 类型表七列
      and sum(l.count("|") == 7 for l in tables) == 2 + len(whole["side"]) + 2 + len(whole["month"])
      and "| 时刻未知 |" in text and "unknown" not in text and "| 左箱 |" in text and "| 配件 |" in text)
check("X1d 没有数据时给一句说明，不输出空表；月份表没有数据就不输出",
      odds.text_lines(odds.merge_exports([])[0]) == ["还没有认出内容的开箱，算不出比例。"]
      and odds.markdown(odds.merge_exports([])[0]) == ["还没有认出内容的开箱，算不出比例。"]
      and odds.month_lines(odds.merge_exports([])[0]) == [])
check("X1e pad 按显示宽度对齐：汉字（和全角的「・」）两格、字母一格；太长的原样返回；宽度看环境的字符（「–」）按一格算，所以表格里不用它",
      odds.pad(" ab", 6) == " ab   " and odds.pad("颜色", 6, True) == "  颜色" and odds.pad("abc", 2) == "abc"
      and odds.pad("金（史诗）", 12) == "金（史诗）  " and odds.pad("・", 4) == "・  " and odds.pad("–", 4) == "–   "
      and unicodedata.east_asian_width("–") == "A")

# ============================ X. 名单的文本 ============================
marked_merged = dict(odds.sum_exports(latest), members=marked)
marked_lines = odds.member_lines(marked_merged)
check("X1f 名单的文本：空行 + 一行表头 + 每人一行（序号、12****889 式的记号、右对齐的箱数）；"
      "没有名单就不输出；里面没有宽度看环境的字符",
      marked_lines[0] == "" and marked_lines[1].startswith("带 UID 记号的贡献者") and "真假无法验证" in marked_lines[1]
      and marked_lines[2:] == [f"  {i:>3}  {m}  {n:>2,} 箱" for i, (m, n) in enumerate([("12****889", 30), ("10****678", 10), ("12****889", 4)], 1)]
      and odds.member_lines(odds.sum_exports(latest)) == [] and odds.member_lines(dict(marked_merged, members=[])) == []
      and not any(unicodedata.east_asian_width(ch) == "A" for l in marked_lines for ch in l))
long_list = odds.member_lines(dict(marked_merged, members=crowd_list))
check("X1g 名单超过 MEMBER_SHOW 位：只列前这么多位，最后一行报其余人数",
      odds.MEMBER_SHOW == 20 and long_list[:2] == marked_lines[:2] and len(long_list) == 2 + 20 + 1
      and long_list[-1] == f"       另有 {len(crowd_list) - 20} 位没有列出" and crowd_list[19]["uid_hint"][-3:] in long_list[21]
      and all(row["uid_hint"] not in "".join(long_list) for row in crowd_list))        # 名单里只出现打星的记号
marked_md = odds.markdown(marked_merged)
marked_text = "\n".join(marked_md)
plain_text = "\n".join(odds.markdown(odds.sum_exports(latest)))
check("X1h Markdown：名单单独一节（序号 / UID 记号 / 箱数 三列，记号是打星的写法，原始记号不出现），排在最后；没有名单就没有这一节",
      "**带 UID 记号的贡献者**" in marked_text and "| # | UID 记号 | 箱数 |" in marked_md and marked_md[-3] == "| 1 | 12****889 | 30 |"
      and marked_md[-2:] == ["| 2 | 10****678 | 10 |", "| 3 | 12****889 | 4 |"]
      and "12889" not in marked_text and "10678" not in marked_text
      and all(l.count("|") == 4 for l in marked_md if "****" in l)
      and marked_text.index("**带 UID 记号的贡献者**") > marked_text.index("**按月份**")
      and "带 UID 记号的贡献者" not in plain_text and "****" not in plain_text)
crowd_md = odds.markdown(dict(marked_merged, members=crowd_list))
check("X1h2 Markdown 的名单最多列 MEMBER_SHOW_MD 位，其余的报人数",
      odds.MEMBER_SHOW_MD == 200 and sum("****" in l for l in crowd_md) == 200
      and crowd_md[-1] == f"|  | 另有 {len(crowd_list) - 200} 位 |  |" and crowd_md[-2] == "| 200 | " + odds.mask_hint(crowd_list[199]["uid_hint"])
      + f" | {crowd_list[199]['recorded']:,} |")

# ============================ C. 合并工具的命令行 ============================
box = _tmp / "submissions"
box.mkdir()
# 这个进程用的是真实的合理范围（日期不早于 2026-12-07）：所以这几份都写成 12 月 7 日
CLI_NEW = make(A_ID, "2026-12-07", {"epic": 3, "rare": 6, "common": 21}, unidentified=4)
CLI_OLD = make(A_ID, "2026-12-07", {"epic": 1, "rare": 2, "common": 7})        # 同一天、箱数更少的那一份
CLI_B = dict(make(B_ID, "2026-12-07", {"rare": 5, "uncommon": 5}), uid_hint="10678")     # 这一位带了 UID 记号
for i, obj in enumerate([CLI_NEW, CLI_B, {"nickname": "夹带"}, CLI_OLD]):
    (box / f"{i}.json").write_text(json.dumps(obj), encoding="utf-8")
(box / "broken.json").write_text("{not json", encoding="utf-8")
(box / "deep.json").write_text("[" * 2000 + "]" * 2000, encoding="utf-8")      # 嵌套深得离谱的 JSON
(box / "notes.txt").write_text("not json, ignored", encoding="utf-8")
env = dict(os.environ, PYTHONIOENCODING="utf-8")
TOOL = str(ROOT / "tools" / "merge_stats.py")
r = subprocess.run([sys.executable, TOOL, str(box), "--out", str(_tmp / "merged.json"), "--md", str(_tmp / "summary.md")],
                   capture_output=True, timeout=120, env=env)
out = r.stdout.decode("utf-8", errors="replace")
md_file = (_tmp / "summary.md").read_text(encoding="utf-8")
merged_file = json.loads((_tmp / "merged.json").read_text(encoding="utf-8"))
check("C1 merge_stats.py：读目录里的 .json——合格 3 份、拒收 3 份（并逐个说明原因），同一个人的旧版本标明不计；打印汇总，写出合并结果和表格",
      r.returncode == 0 and "文件 6 份：合格 3 份，拒收 3 份，来自 2 位贡献者" in out
      and "拒收  2.json：顶层的键和约定不一致" in out and "拒收  broken.json：读不了，或不是合法的 JSON" in out
      and "拒收  deep.json：读不了，或不是合法的 JSON" in out
      and "01234567  2026-12-07        30 箱  0.json" in out and "fedcba98  2026-12-07        10 箱  1.json  UID 记号 10****678" in out
      and "3.json   ← 这个人有更全的一份，这份不计" in out
      and "金（史诗）" in out and merged_file["total"] == 40
      and "| 金（史诗）" in md_file and "来自 2 位贡献者的 40 箱" in md_file
      and set(merged_file) <= set(odds.tally([], {})) | {"contributors", "members"}
      and odds.check_merged(merged_file)[1] is None)
check("C1c 带 UID 记号的贡献者：命令行里列出来（打星的记号），合并结果里带 members，表格文件里有这一节；原始记号不出现在任何输出里",
      "带 UID 记号的贡献者" in out and "    1  10****678  10 箱" in out.split("合并后的数字已写到")[0]
      and merged_file["members"] == [{"uid_hint": "10678", "recorded": 10}]
      and "| # | UID 记号 | 箱数 |" in md_file and md_file.rstrip("\n").endswith("| 1 | 10****678 | 10 |")
      and "10678" not in out and "10678" not in md_file)
r = subprocess.run([sys.executable, TOOL], capture_output=True, timeout=60, env=env)
r2 = subprocess.run([sys.executable, TOOL, str(_tmp / "nope.json")], capture_output=True, timeout=60, env=env)
r3 = subprocess.run([sys.executable, TOOL, "--wat"], capture_output=True, timeout=60, env=env)
r4 = subprocess.run([sys.executable, TOOL, str(box / "0.json"), str(box / "1.json"), "--out"], capture_output=True,
                    timeout=60, env=env)
check("C1b 没有输入 / 输入不存在 / 参数不认识 / --out 后面没文件名：说明用法并以非 0 退出，不写任何文件",
      all(x.returncode != 0 for x in (r, r2, r3, r4)) and b"--out" in r.stderr
      and not (_tmp / "nope.json").exists() and not list(_tmp.glob("*.tmp")) and b"--out" in r4.stderr)

# ============================ V7. 非空但合计为 0 的小计（0 分母防护） ============================
# 0 值键本身合法（非负整数），但一个"非空却合计为 0"的小计块会让渲染侧 / 按类型占比除零。
# 校验侧（Python 与 Node 两端同口径）把 0 值键在规范化时丢弃：合计不变、旧数据照常能过；
# 渲染侧另有一层兜底，没过校验的数据直接进渲染也不崩
zeroed = make(A_ID, "2026-12-08", {"epic": 3, "rare": 6, "common": 21}, unidentified=4)
zeroed["rarity"]["uncommon"] = 0        # 各处只添 0 值键：合计与分颜色都自洽
zeroed["by_type"]["emote"] = {"common": 0}
zeroed["by_side"]["right"] = {"common": 0}
zeroed["by_month"]["2026-12"]["emote"] = {"common": 0}
zeroed["new_vs_duplicate"]["new"] = {"common": 0}
clean_z = odds.validate_export(zeroed)
merged_z, _ = odds.merge_exports([zeroed])
check("V7 非空但合计为 0 的小计块：校验照常通过，规范化把 0 值键丢弃（合计与分颜色都不变）；合并同样吃不到 0 值键",
      clean_z is not None and "uncommon" not in clean_z["rarity"]
      and clean_z["by_type"].get("emote") == {} and clean_z["by_side"]["right"] == {}
      and clean_z["by_month"]["2026-12"].get("emote") == {}
      and clean_z["new_vs_duplicate"]["new"] == {}
      and merged_z["side"]["right"] == {} and merged_z["type"].get("emote", {}) == {})

# ---- V8 总数相同但分颜色互相挪动 → 拒收（逐色一致性）----
def color_mismatched(mutate):
    obj = make(A_ID, "2026-12-08", {"epic": 3, "rare": 6, "common": 21})
    mutate(obj)
    return obj


cases = [
    ("by_type", lambda o: o["by_type"].__setitem__("accessory", {"epic": 30})),
    ("by_side", lambda o: o["by_side"].__setitem__("left", {"rare": 30})),
    ("by_month", lambda o: o["by_month"]["2026-12"].__setitem__("accessory", {"common": 30})),
]
rejected = {name: odds.check_export(color_mismatched(fn)) for name, fn in cases}
nvd_bad = color_mismatched(lambda o: o["new_vs_duplicate"].__setitem__("new", {"epic": 4}))
check("V8 总箱数相同、分颜色对不上 → 逐项拒收并说得出是哪个维度哪种颜色；"
      "新增按颜色超过该颜色总数也拒收（旧的只比总数会放行这些矛盾数据）",
      all(rejected[n] == (None, f"{n} 的 epic 箱数和 rarity 对不上")
          if n != "by_month" else rejected[n] == (None, f"{n} 的 epic 箱数和 rarity 对不上")
          for n in rejected)
      and odds.check_export(nvd_bad) == (None, "新增 + 重复 的 epic 箱数比 rarity 还多"))
check("V8b check_merged 对合并汇总同样逐色核对",
      odds.check_merged(dict(merged_z, type=dict(merged_z["type"],
                                                 accessory={"epic": 30})))[1]
      == "type 的 epic 箱数和 rarity 对不上")

zsum = {"total": 3, "unidentified": 0, "rarity": {"common": 3},
        "type": {"accessory": {"common": 3}, "emote": {"common": 0}},
        "side": {"left": {"common": 3}, "right": {"common": 0}},
        "new": {}, "duplicate": {},
        "month": {"2026-12": {"accessory": {"common": 3}, "emote": {"common": 0}},
                  "unknown": {"emote": {"common": 0}}}}
try:
    z_lines = "\n".join(odds.text_lines(zsum))
    z_months = "\n".join(odds.month_lines(zsum))
    z_md = "\n".join(odds.markdown(zsum))
    z_crashed = False
except ZeroDivisionError:
    z_crashed = True
check("V7b 渲染侧兜底：合计为 0 的空壳类型/侧/月份（未过校验的旧数据直接进渲染）不触发除零，整行跳过",
      not z_crashed and "配件" in z_lines and "表情" not in z_lines
      and "| 左箱 |" in z_md and "| 右箱 |" not in z_md and "| 表情 |" not in z_md
      and "2026-12" in z_months
      and "时刻未知" not in z_months and "unknown" not in z_months)

after_files = listing()
check("Z 整个测试没有在项目目录里新增或改动任何文件（登记表、导出、合并输出都只写临时目录）", after_files == before_files)

failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} 通过" + (f"，失败: {failed}" if failed else ""))
import shutil
shutil.rmtree(_tmp, ignore_errors=True)
sys.exit(1 if failed else 0)
