# -*- coding: utf-8 -*-
"""「社区总概率」的离线测试（不连外网、不需要云开发账号）：
  N  服务端的本地测试：node server/tappo-odds/test/run.js（数据库是内存版）
  P  对拍：同一批导出让 Python 的 odds.check_export / merge_exports 和服务端的 rules.js 各算一遍，
     逐份的收 / 拒、原因、规范化后的内容、合并后的汇总都必须一致（含随机改坏的几百份）
  C  客户端 community.py：地址检查、提交 / 查看（用假的连接）、回复的校验、出错时怎么说
  E  端到端：用 node 把服务端在本机回环地址上跑起来，客户端用真的 urllib 走一遍；再让
     python tappo.py submit 对着它提交（用的是临时目录里的合成记录，真实的记录和物品表不碰）
没装 Node.js 的话跳过 N、P 和 E 里要起服务端的几项（打印 SKIP），其余照常。
用法：python tests/test_server.py"""
import contextlib
import copy
import http.client
import io
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

for _stream in (sys.stdout, sys.stderr):   # 默认 GBK 控制台/管道打不出「・」(U+30FB) 会崩，统一按 UTF-8 容错输出
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import community
import odds
import rewards
import tappo as cli

SERVER = ROOT / "server" / "tappo-odds"
NODE = shutil.which("node")
_tmp = Path(tempfile.mkdtemp(prefix="tappo_server_test_"))
os.environ["NO_PROXY"] = "127.0.0.1,localhost"       # 这个测试只连回环地址：别让系统代理插一手
results = []
probes = []                                          # 结束时要关掉的东西


def check(name, cond):
    results.append((name, bool(cond)))
    print(("PASS  " if cond else "FAIL  ") + name)


def listing():
    """项目目录里的文件（名字、大小、修改时间）。守护一直在写的运行数据不算：日志、开箱记录、物品表、战报、状态文件"""
    return sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in ROOT.iterdir()
                  if not (p.name.startswith("tappo_") and p.suffix in (".log", ".json", ".jsonl", ".html")))


def raises(fn, *args, **kwargs):
    """fn 抛 CommunityError 就返回那句话；不抛返回 None；抛别的异常也如实返回（那是 bug）"""
    try:
        fn(*args, **kwargs)
    except community.CommunityError as e:
        return str(e)
    except Exception as e:
        return f"<不是 CommunityError：{e!r}>"
    return None


def http_call(url, data=None, headers=None, method=None):
    """不经 community.py，直接用 urllib 发一个请求 → (状态码, 回复里的 JSON)"""
    status, _, body = http_raw(url, data=data, headers=headers, method=method)
    return status, json.loads(body)


def http_raw(url, data=None, headers=None, method=None, body=None):
    """不经 community.py，直接用 urllib 发一个请求 → (状态码, 回复头, 回复的原始字节)"""
    payload = (json.dumps(data).encode("utf-8") if data is not None
               else body.encode("utf-8") if isinstance(body, str) else body)
    req = urllib.request.Request(url, data=payload, method=method or ("POST" if payload is not None else "GET"),
                                 headers=dict({"Content-Type": "application/json"} if payload is not None else {},
                                              **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


before_files = listing()

# ============================ N. 服务端的本地测试 ============================
if NODE:
    r = subprocess.run([NODE, str(SERVER / "test" / "run.js")], capture_output=True, encoding="utf-8", timeout=120)
    lines = (r.stdout or "").strip().splitlines()
    check("N  服务端本地测试（node test/run.js）全部通过 —— " + (lines[-1] if lines else "(没有输出)"),
          r.returncode == 0 and "FAIL" not in r.stdout and "/43 通过" in r.stdout)
    if r.returncode or "FAIL" in r.stdout:
        print(r.stdout, r.stderr)
else:
    print("SKIP  N  没装 Node.js：服务端的本地测试跳过")

# ============================ P. 和 Python 对拍 ============================
A_ID, B_ID, C_ID, G_ID = "0123456789abcdef", "fedcba9876543210", "0123456789abcdee", "aaaaaaaaaaaaaaaa"


def make(cid, day, counts, unidentified=0):
    """手工拼一份合法的导出：counts = {颜色: 箱数}，全部算作左箱、配件、当月"""
    counts = {r: n for r, n in counts.items() if n}
    return {"schema": 1, "tool": "wuwa-tappo-autochest 1.3.0", "generated": day, "contributor": cid,
            "recorded": sum(counts.values()), "unidentified": unidentified, "rarity": dict(counts),
            "by_type": {"accessory": dict(counts)}, "by_side": {"left": dict(counts), "right": {}},
            "new_vs_duplicate": {"new": {}, "duplicate": {}}, "by_month": {"2026-12": {"accessory": dict(counts)}}}


CAT = [("accessory:accessory_1", "accessory", "epic"), ("accessory:accessory_2", "accessory", "rare"),
       ("accessory:accessory_3", "accessory", "uncommon"), ("accessory:accessory_4", "accessory", "common"),
       ("character_skin:role_1_1001", "character_skin", "common"), ("character_skin:role_2_1002", "character_skin", "rare"),
       ("emote:emote_1_a", "emote", "common"), ("emote:emote_2_b", "emote", "uncommon")]
REGISTRY = {"v": 1, "alias": {}, "items": {key: {"type": typ, "rarity": rar, "name": f"名字{i}"}
                                           for i, (key, typ, rar) in enumerate(CAT)}}
BASE = datetime(2026, 12, 7, 8, 0, 0).timestamp()
records = [{"ts": BASE + i * 1800.0, "side": "left" if i % 2 else "right", "item": CAT[i % 8][0],
            "new": [True, False, None][i % 3]} for i in range(60)]
records.append({"side": "right", "item": "accessory:accessory_1"})            # 没有时刻：月份记成 unknown
G = odds.build_export(records, REGISTRY, G_ID, "1.3.0", today=datetime(2026, 12, 8))     # 真实管线产出的样子

A1 = make(A_ID, "2026-12-07", {"epic": 1, "rare": 2, "common": 7})
A2 = make(A_ID, "2026-12-08", {"epic": 3, "rare": 6, "uncommon": 4, "common": 17}, unidentified=4)
A0 = make(A_ID, "2026-12-08", {"epic": 3, "rare": 6, "uncommon": 4, "common": 10})      # 同一天、箱数更少：旧的
B = make(B_ID, "2026-12-07", {"rare": 5, "uncommon": 5})


def changed(base, fn):
    obj = copy.deepcopy(base)
    fn(obj)
    return obj


def bump_all(obj, k=1):
    """给各块同时加上 k 箱普通配件，让总数保持自洽"""
    obj["recorded"] += k
    obj["rarity"]["common"] = obj["rarity"].get("common", 0) + k
    obj["by_type"]["accessory"]["common"] += k
    obj["by_side"]["left"]["common"] += k
    obj["by_month"]["2026-12"]["accessory"]["common"] += k


A2H = dict(A2, uid_hint="12889")                   # 同一天、同样箱数：先遇到的那份留着 → A 的最新一份带着记号
D_ID = "bbbbbbbbbbbbbbbb"

valid = [G, A1, A2H, A2, A0, B,
         make(C_ID, "2026-12-07", {"common": 96}),                                  # 一天的物理上限：正好
         make(C_ID, "2026-12-08", {"common": 96}, unidentified=96),                  # 两天：正好
         changed(make(C_ID, "2026-12-07", {"rare": 2, "common": 8}),
                 lambda o: o["new_vs_duplicate"].pop("duplicate")),                   # 只报新增、没报重复
         changed(make(C_ID, "2026-12-07", {"common": 3}),
                 lambda o: o["by_side"].update({"right": o["by_side"].pop("left")})),   # 只开过右箱
         changed(make(C_ID, "2026-12-07", {"common": 3}), lambda o: o.update(tool="别的工具 1.3")),
         changed(make(C_ID, "2026-12-07", {"common": 3}),
                 lambda o: o["by_month"].update({"unknown": o["by_month"].pop("2026-12")})),
         make(C_ID, "2026-12-07", {}),                                                # 全 0
         dict(make(D_ID, "2026-12-08", {"common": 96}, 96), uid_hint="10678")]       # 可选的 UID 记号
HINT_BAD = "uid_hint 不是 5 个数字"
bad = [
    ("夹带昵称", lambda o: o.update(nickname="夹带的昵称")),
    ("布尔值冒充整数", lambda o: o["rarity"].update(common=True)),
    ("负数", lambda o: (bump_all(o), o.update(unidentified=-1))),
    ("小数", lambda o: o.update(recorded=o["recorded"] + 0.5)),
    ("认出的总数对不上", lambda o: o.update(recorded=o["recorded"] + 1)),
    ("左右箱对不上", lambda o: o["by_side"].update(right={})),
    ("月份对不上", lambda o: o["by_month"].update({"2026-12": {}})),
    ("类型对不上", lambda o: o["by_type"].update(emote={})),
    ("新增+重复比总数还多", lambda o: o["new_vs_duplicate"].update(new={"common": 10 ** 6})),
    ("不认识的颜色", lambda o: o["rarity"].update(legendary=1)),
    ("颜色块里多了键", lambda o: o["by_type"]["accessory"].update(secret="hi")),
    ("不认识的类型", lambda o: (bump_all(o), o["by_type"].update(hat={"common": 1}))),
    ("月份带了日", lambda o: o["by_month"].update({"2026-12-07": o["by_month"].pop("2026-12")})),
    ("月份不存在", lambda o: o["by_month"].update({"2026-13": o["by_month"].pop("2026-12")})),
    ("月份早于记录功能出现", lambda o: o["by_month"].update({"2026-11": o["by_month"].pop("2026-12")})),
    ("月份晚于导出当月", lambda o: o["by_month"].update({"2027-01": {"accessory": {"common": 1}}})),
    ("月份里多了一层", lambda o: o["by_month"].update({"2026-12": {"accessory": {"common": {"x": 1}}}})),
    ("月份的值不是对象", lambda o: o["by_month"].update({"2026-12": []})),
    ("不存在的日期", lambda o: o.update(generated="2026-02-30")),
    ("日期早于这个功能出现", lambda o: o.update(generated="2026-12-06")),
    ("日期在未来", lambda o: o.update(generated=(date.today() + timedelta(days=4)).isoformat())),
    ("编号是大写", lambda o: o.update(contributor="0123456789ABCDEF")),
    ("编号少一位", lambda o: o.update(contributor="0123456789abcde")),
    ("版本号不是 1", lambda o: o.update(schema=2)),
    ("版本号是字符串", lambda o: o.update(schema="1")),
    ("少了顶层键", lambda o: o.pop("by_side")),
    ("小计不是对象", lambda o: o.update(rarity=[1, 2])),
    ("箱数大得离谱", lambda o: o.update(unidentified=odds.MAX_COUNT + 1)),
    ("tool 里有尖括号", lambda o: o.update(tool="x <script>")),
    ("tool 太长", lambda o: o.update(tool="a" * 61)),
    ("tool 是空的", lambda o: o.update(tool="")),
    ("超过一天的物理上限", lambda o: o.update(make(A_ID, "2026-12-07", {"common": 97}))),
    ("超过两天的物理上限", lambda o: o.update(make(A_ID, "2026-12-08", {"common": 97}, 96))),
    ("新增重复里多了键", lambda o: o["new_vs_duplicate"].update(other={"common": 1})),
    ("夹带 __proto__", lambda o: o.update(json.loads('{"__proto__": {"polluted": 1}}'))),
    ("uid_hint 只有 4 位", lambda o: o.update(uid_hint="1234")),
    ("uid_hint 有 6 位", lambda o: o.update(uid_hint="123456")),
    ("uid_hint 是全角数字", lambda o: o.update(uid_hint="１２３４５")),
    ("uid_hint 是数字", lambda o: o.update(uid_hint=12345)),
    ("uid_hint 是布尔", lambda o: o.update(uid_hint=True)),
    ("uid_hint 是 null", lambda o: o.update(uid_hint=None)),
    ("uid_hint 带空格", lambda o: o.update(uid_hint="1234 ")),
    ("uid_hint 是空串", lambda o: o.update(uid_hint="")),
    ("uid_hint 是列表", lambda o: o.update(uid_hint=[1, 2, 3, 4, 5])),
    ("uid_hint 夹带换行", lambda o: o.update(uid_hint="12345\n")),
    ("uid_hint 少一位还带换行", lambda o: o.update(uid_hint="1234\n")),
    ("记号合格但数字对不上", lambda o: (o.update(uid_hint="12889"), o.update(recorded=o["recorded"] + 1))),
    ("记号合格但夹带昵称", lambda o: o.update(uid_hint="12889", nickname="x")),
]
corpus, labels, loose = [], [], set()            # loose：两边都拒收、但原因的措辞允许不同的那几份
for i, obj in enumerate(valid):
    corpus.append(copy.deepcopy(obj))
    labels.append(f"合格的 {i + 1}")
for label, fn in bad:
    corpus.append(changed(A1, fn))
    labels.append(label)
for label, obj in (("不是对象（数组）", []), ("不是对象（字符串）", "x"), ("不是对象（null）", None)):
    corpus.append(obj)
    labels.append(label)
loose.add(len(corpus))                           # JSON 里的大数：Python 读成整数、JS 读成无穷大，措辞不同
corpus.append(changed(A1, lambda o: o.update(recorded=10 ** 400)))
labels.append("数字大到 JS 读不成整数")

# 随机改坏：往任意一层换一个值 / 删一个键 / 加一个键（含 __proto__、constructor 这类）
rng = random.Random(20261207)
PATHS = [(), ("rarity",), ("by_type", "accessory"), ("by_side", "left"), ("new_vs_duplicate", "new"),
         ("new_vs_duplicate", "duplicate"), ("by_month", "2026-12"), ("by_month", "2026-12", "accessory")]
VALUES = [None, True, False, -3, 0, 1, 7, 10 ** 12, 0.5, "", "x", "common", [], {}, {"common": 1}]
KEYS = ["nickname", "legendary", "hat", "__proto__", "constructor", "2026-13", "common", "epic", "emote", "uid_hint"]
for i in range(800):
    obj = copy.deepcopy(rng.choice([A1, B, G, dict(A1, uid_hint="12889")]))
    node = obj
    for key in rng.choice(PATHS):
        node = node.setdefault(key, {})
    roll = rng.random()
    if roll < 0.5:
        node[rng.choice(list(node) + ["?"])] = copy.deepcopy(rng.choice(VALUES))
    elif roll < 0.75 and node:
        node.pop(rng.choice(list(node)))
    else:
        node.setdefault(rng.choice(KEYS), {})
    corpus.append(obj)
    labels.append(f"随机改坏 {i}")
corpus = json.loads(json.dumps(corpus, ensure_ascii=False))      # 和交给 Node 的是同一份

if NODE:
    path = _tmp / "corpus.json"
    path.write_text(json.dumps({"now": int(time.time() * 1000), "exports": corpus}, ensure_ascii=False), encoding="utf-8")
    r = subprocess.run([NODE, str(SERVER / "test" / "parity.js"), str(path)], capture_output=True,
                       encoding="utf-8", timeout=120)
    js = json.loads(r.stdout) if r.returncode == 0 else None
    if js is None:
        print(r.stdout, r.stderr)
    py = [odds.check_export(o) for o in corpus]
    wrong = []
    for i, ((clean, why), item) in enumerate(zip(py, (js or {}).get("results", []))):
        if item["ok"] != (clean is not None):
            wrong.append(f"{labels[i]}：{'JS 收、Python 拒' if item['ok'] else 'JS 拒、Python 收'}")
        elif clean is not None and item["clean"] != clean:
            wrong.append(f"{labels[i]}：规范化后的内容不同")
        elif clean is None and i not in loose and item["reason"] != why:
            wrong.append(f"{labels[i]}：原因不同")
    expected = odds.sum_exports(odds.pick_latest([c for c, _ in py if c]))
    check(f"P  对拍：{len(valid)} 份合格的、{len(corpus) - len(valid)} 份改坏的，Python 和服务端逐份的"
          f"收 / 拒、原因、规范化后的内容都一致" + ("；" + "；".join(wrong[:5]) if wrong else ""),
          js is not None and not wrong and len(js["results"]) == len(py))
    check("P2 对拍：合并后的汇总两边完全相同（每个人的最新一份、逐项相加）；带 UID 记号的名单两边也完全相同；"
          "这份汇总自己也过得了 check_merged",
          js is not None and js["merged"] == expected and expected["contributors"] == 5
          and js["members"] == odds.members(odds.pick_latest([c for c, _ in py if c]))
          == [{"uid_hint": "10678", "recorded": 96}, {"uid_hint": "12889", "recorded": 30}]
          and odds.check_merged(js["merged"])[1] is None
          and odds.check_merged(dict(js["merged"], members=js["members"]))[1] is None)
    bad_members = [[{"uid_hint": h, "recorded": 1} for h in ("１２３４５", "1234", "123456", "12a45", "1234\x1b", 12345)],
                   [{"uid_hint": "12345"}], [{"uid_hint": "12345", "recorded": True}], [{"uid_hint": "12345", "recorded": -1}],
                   [{"uid_hint": "12345", "recorded": 1.0}], [dict(m, nickname="x") for m in js["members"]],
                   ["x"], "nope", None, js["members"] * 8]          # 最后一个：人数比贡献者还多
    why_members = "members 不合格：只能是 {uid_hint, recorded} 的列表，人数不超过贡献者数"
    check("P3b check_merged：可选的 members 是 [{uid_hint, recorded}] 时通过；多了键 / 少了键 / 记号不是 5 个 ASCII 数字"
          "（全角、字母、带控制字符、是数字）/ 箱数不是非负整数 / 不是列表 / 人数比贡献者还多 → 拒收并说得出原因",
          all(odds.check_merged(dict(js["merged"], members=m)) == (None, why_members) for m in bad_members)
          and odds.check_merged(dict(js["merged"], members=[]))[1] is None
          and odds.check_merged(dict(odds.sum_exports({}), members=[]))[1] is None
          and odds.check_merged(dict(odds.sum_exports({}), members=[{"uid_hint": "12345", "recorded": 0}]))[1] == why_members
          and odds.MAX_MEMBERS == 2000 and len(js["members"]) == 2)
else:
    print("SKIP  P / P2  没装 Node.js：对拍跳过")

# ============================ K. 快照产物的完整性（tools/community_snapshot.py） ============================
# 导入 tools 前禁写字节码（try/finally 恢复）：裸跑本测试（没有 PYTHONDONTWRITEBYTECODE）时
# 生成 tools/__pycache__ 会改变目录时间，Z 用例的目录清单校验会失败
_saved_dwb = sys.dont_write_bytecode
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "tools"))
try:
    import community_snapshot as snap_mod
finally:
    sys.dont_write_bytecode = _saved_dwb

snap_dir = _tmp / "snapshot"
MERGED = odds.merge_exports([A1])[0]
SVG = ('<svg xmlns="http://www.w3.org/2000/svg">community badge · '
       + f"{MERGED['contributors']} 位贡献者 · {MERGED['total']:,} 箱认出内容"
       + " · 更新于 2026-12-08 09:20</svg>")          # 图上的头必须和 merged 一致（同源校验）
MERGED_M = dict(odds.sum_exports(odds.pick_latest([A1, B])), members=[])


def run_snap(**kw):
    kw.setdefault("out_dir", snap_dir)
    kw.setdefault("merged", MERGED)
    kw.setdefault("server", "https://example/tappo-odds")
    kw.setdefault("repo", None)
    kw.setdefault("image", SVG)
    kw.setdefault("when", "2026-12-08 09:25")
    return snap_mod.snapshot(**kw)


STAMPED_SVG = SVG.replace("更新于 2026-12-08 09:20", "更新于 2026-12-09 09:24")   # 只有时刻不同的同头图
check("K1 快照三件产物齐全写出；同源再跑一次（数字、图片、说明页都没变）什么都不写；"
      "隔天取回的图只多了「更新于」时刻、说明页只多了「取于」时刻 → 剥掉时间戳后一样，仍不重写（不空提交）",
      run_snap() is True and sorted(p.name for p in snap_dir.iterdir()) == ["README.md", "badge.svg", "totals.json"]
      and (snap_dir / "badge.svg").read_text(encoding="utf-8") == SVG
      and json.loads((snap_dir / "totals.json").read_text(encoding="utf-8"))["merged"] == MERGED
      and run_snap() is False and run_snap(when="2026-12-09 09:25") is False     # 时刻变了也不空提交
      and run_snap(image=STAMPED_SVG) is False                                     # 图上多了新时刻：一样
      and (snap_dir / "badge.svg").read_text(encoding="utf-8") == SVG              # 且没被重写（磁盘上还是旧的）
      )
(snap_dir / "badge.svg").write_text("<svg>损坏的旧图</svg>", encoding="utf-8")
check("K2 只比对 totals 会漏掉的坏图：SVG 和这次取回的对不上 → 只重写 SVG（totals.json 不动）",
      run_snap() is True and (snap_dir / "badge.svg").read_text(encoding="utf-8") == SVG
      and json.loads((snap_dir / "totals.json").read_text(encoding="utf-8"))["fetched_at"] == "2026-12-08 09:25")
WRONG_SVG = '<svg xmlns="http://www.w3.org/2000/svg">1 位贡献者 · 999 箱认出内容 · 更新于 2026-12-09 09:24</svg>'
caught = None
try:
    snap_mod.snapshot(snap_dir, MERGED, "https://example/tappo-odds", None, WRONG_SVG, "2026-12-09 09:25")
except ValueError:
    caught = True
check("K2b 错图拦截：取回的 SVG 头和 merged 对不上（两次请求之间数据变了）→ 抛 ValueError，"
      "一张盘都不写（0 箱 JSON 配 217 箱图的错图进不了仓库）",
      caught is True and (snap_dir / "badge.svg").read_text(encoding="utf-8") == SVG
      and json.loads((snap_dir / "totals.json").read_text(encoding="utf-8"))["fetched_at"] == "2026-12-08 09:25")
(snap_dir / "README.md").unlink()
check("K3 缺文件修复：README 被删 → 补回（不再只看 totals.json 就跳过缺失文件）",
      run_snap() is True and (snap_dir / "README.md").is_file()
      and "社区爆率" in (snap_dir / "README.md").read_text(encoding="utf-8"))
(snap_dir / "README.md").write_text("内容损坏的说明页：链接还在", encoding="utf-8")
check("K3b 内容损坏的 README（不是缺失、链接没坏）→ 全文比对发现对不上，重写修复",
      run_snap() is True and "社区爆率" in (snap_dir / "README.md").read_text(encoding="utf-8"))
# 跨日修复 README：数字没变、只有 README 坏了 → 修复它，但 fetched_at 沿用磁盘上的旧值（不前移），
# 图上的「更新于」和 totals.json 都不动
(snap_dir / "README.md").write_text("又一次损坏", encoding="utf-8")
check("K3c 跨日修复 README：数字没变只修说明页 → fetched_at 沿用磁盘旧值（2026-12-08），"
      "repair 用的时刻不前移进 totals.json / badge.svg（不会为修复产生空提交以外的变化）",
      run_snap(when="2026-12-30 09:25") is True and "社区爆率" in (snap_dir / "README.md").read_text(encoding="utf-8")
      and json.loads((snap_dir / "totals.json").read_text(encoding="utf-8"))["fetched_at"] == "2026-12-08 09:25"
      and "2026-12-08 09:20" in (snap_dir / "badge.svg").read_text(encoding="utf-8"))
check("K4 --repo 变更：说明页里的仓库链接对不上 → 重写说明页带上新链接；旧快照里没写过链接也重写",
      run_snap(repo="https://github.com/new/repo") is True
      and "(https://github.com/new/repo)" in (snap_dir / "README.md").read_text(encoding="utf-8")
      and run_snap(repo="https://github.com/new/repo") is False)
(snap_dir / "totals.json").unlink()
SVG_M = ('<svg xmlns="http://www.w3.org/2000/svg">community badge · '
         + f"{MERGED_M['contributors']} 位贡献者 · {MERGED_M['total']:,} 箱认出内容"
         + " · 更新于 2026-12-09 09:24</svg>")       # 新数字配同源的新图
check("K5 totals 缺失或数字变了 → 三件全重写（说明页跟着新数字走）",
      run_snap(merged=MERGED_M, image=SVG_M) is True
      and json.loads((snap_dir / "totals.json").read_text(encoding="utf-8"))["merged"] == MERGED_M
      and run_snap(merged=MERGED_M, image=SVG_M) is False)

one, two = odds.merge_exports([A1]), odds.merge_exports([A1, A2, B])
BAD_KEYS = "汇总的键和约定不一致（多了或少了）"
BAD_BLOCK = "小计不合格：只能有约定的键，值只能是非负整数"
check("P3 odds.check_merged：sum_exports 的结果合格（含 0 位贡献者的空汇总）；改坏任何一块都被拒收并说得出原因",
      odds.check_merged(two[0])[1] is None and odds.check_merged(one[0])[1] is None
      and odds.check_merged(odds.sum_exports({}))[1] is None
      and odds.check_merged("x") == (None, BAD_KEYS) and odds.check_merged(None) == (None, BAD_KEYS)
      and odds.check_merged(dict(one[0], nickname="x")) == (None, BAD_KEYS)
      and odds.check_merged(dict(one[0], contributors=True))[1] == "contributors 不是非负整数"
      and odds.check_merged(dict(one[0], total=-1))[1] == "total 不是非负整数"
      and odds.check_merged(dict(one[0], total=99))[1] == "rarity 的箱数合计和 total 对不上"
      and odds.check_merged(dict(one[0], side={"left": one[0]["side"]["left"]}))[1] == BAD_BLOCK
      and odds.check_merged(dict(one[0], month={"2026-13": {}}))[1] == "month 的月份不是 YYYY-MM"
      and odds.check_merged(dict(one[0], month={"2026-12": []}))[1] == BAD_BLOCK
      and odds.check_merged(dict(one[0], rarity={"epic": "1"}))[1] == BAD_BLOCK
      and odds.check_merged(dict(one[0], new=dict(one[0]["new"], common=10 ** 6)))[1] == "新增 + 重复 比 total 还多"
      and odds.check_merged(dict(one[0], type={"hat": {}}))[1] == BAD_BLOCK)


def reply(merged=None, stored=None, **extra):
    """服务器的一个合格回复（字节串）"""
    body = {"ok": True, "merged": MERGED_A1 if merged is None else merged}
    if stored is not None:
        body["stored"] = stored
    body.update(extra)
    return json.dumps(body, ensure_ascii=False).encode("utf-8")


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def read(self, n=-1):
        return self.body if n is None or n < 0 else self.body[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    """假的连接：按顺序吐出准备好的结果（字节串 = 响应正文，异常 = 直接抛出），并记下每个请求"""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def open(self, req, timeout=None):
        self.calls.append((req, timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return FakeResponse(outcome)


def http_error(code, body=b""):
    return urllib.error.HTTPError(URL, code, "err", {}, io.BytesIO(body))


URL = "https://example.com/tappo-odds"
MERGED_A1 = odds.merge_exports([A1])[0]

# ============================ C. 客户端 ============================
good_urls = [URL, "https://例え.テスト/経路", "https://example.com", "http://127.0.0.1:8787/x", "http://localhost/x",
             "http://[::1]:8787/x"]
bad_urls = ["http://example.com/x", "ftp://example.com/x", "https://user:pw@example.com/x", "https://example.com/x?a=1",
            "https://example.com/x#f", "https://exa mple.com/x", "https://example.com:abc/x", "https://example.com:0/x",
            "https://example.com/\\x", " https://example.com/x", "", None, 5, "//example.com/x", "https:///x", "tappo-odds"]
check("C  地址检查：https 通过（原样返回）；只有本机地址可以是 http；带密码 / 查询串 / # / 空格 / 端口不对 / 空的都不行",
      all(community.check_url(u) == (u, None) for u in good_urls)
      and all(community.check_url(u)[0] is None and community.check_url(u)[1] for u in bad_urls))

cfg = _tmp / "community.json"
saved_default, saved_cfg = community.DEFAULT_URL, community.CONFIG_FILE
try:
    community.CONFIG_FILE = cfg
    community.DEFAULT_URL = "  " + URL + " "
    ok = community.resolve_url("https://to.example.com/t") == ("https://to.example.com/t", None)
    ok = ok and community.resolve_url(None) == (URL, None) and community.resolve_url(" ") == (URL, None)
    cfg.write_text(json.dumps({"url": "https://cfg.example.com/t"}), encoding="utf-8-sig")
    ok = ok and community.resolve_url(None) == ("https://cfg.example.com/t", None)
    cfg.write_text("{not json", encoding="utf-8")                     # 配置文件坏了：当没有，回落到默认地址
    ok = ok and community.resolve_url(None) == (URL, None)
    cfg.write_text(json.dumps({"url": 5}), encoding="utf-8")
    ok = ok and community.resolve_url(None) == (URL, None)
    cfg.write_text(json.dumps({"url": "http://x.example.com/"}), encoding="utf-8")     # 写了个不合格的地址：明说
    ok = ok and community.resolve_url(None)[0] is None and "https" in community.resolve_url(None)[1]
    cfg.unlink()
    community.DEFAULT_URL = ""
    ok = ok and community.resolve_url(None) == (None, None) and community.resolve_url("") == (None, None)
    check("C2 地址的来源：--to > community.json > 默认地址；配置文件坏了 / 写得不对就当没有；都没写就是「没配置」", ok)
finally:
    community.DEFAULT_URL, community.CONFIG_FILE = saved_default, saved_cfg

check("C3 服务器发来的文字去掉控制字符后才显示（转义序列、方向控制符、零宽字符），并限长",
      community.clean_text("拒收\x1b[31m：\u202e改\u200b了" + "长" * 300) == ("拒收[31m：改了" + "长" * 300)[:120] + "…"
      and community.clean_text("正常") == "正常")

op = FakeOpener(reply(stored=True))
merged, stored = community.submit(A1, URL, opener=op, agent="wuwa-tappo-autochest/9.9.9")
req, timeout = op.calls[0]
sent = json.loads(req.data.decode("utf-8"))
check("C4 提交：POST 一段 JSON（只有约定的 11 个键，和 export 导出的内容相同）、Content-Type、User-Agent、超时；"
      "返回 (汇总, 是否被采用)",
      len(op.calls) == 1 and req.get_method() == "POST" and req.full_url == URL and timeout == community.TIMEOUT_SEC
      and req.get_header("Content-type") == "application/json; charset=utf-8"
      and req.get_header("User-agent") == "wuwa-tappo-autochest/9.9.9"
      and req.get_header("X-tappo-members") == "1"
      and list(sent) == list(odds.EXPORT_KEYS) and sent == A1
      and req.data == json.dumps(sent, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
      and merged == MERGED_A1 and stored is True)
check("C4b 回复说没被采用（服务器上已有更新的一份）：stored=False；没有 stored 字段也当没被采用；汇总照样返回",
      community.submit(A1, URL, opener=FakeOpener(reply(stored=False))) == (MERGED_A1, False)
      and community.submit(A1, URL, opener=FakeOpener(reply())) == (MERGED_A1, False)
      and community.submit(A1, URL, opener=FakeOpener(reply(stored="yes"))) == (MERGED_A1, False))

op = FakeOpener(reply(stored=True))
community.submit(A2H, URL, opener=op)
sent_h = json.loads(op.calls[0][0].data.decode("utf-8"))
check("C4c 带 UID 记号的导出：发出去的 JSON 只多一个 uid_hint（排在最后），其余 11 个键和没带时一样；请求头声明要名单",
      list(sent_h) == list(odds.EXPORT_KEYS) + ["uid_hint"] and sent_h["uid_hint"] == "12889"
      and {k: v for k, v in sent_h.items() if k != "uid_hint"} == A2
      and op.calls[0][0].get_header("X-tappo-members") == "1")
check("C4d 记号不合格（位数不对）的导出不往外发：本地校验先拦下，连接次数不增加",
      "本地校验" in (raises(community.submit, dict(A2, uid_hint="1234"), URL, opener=op) or "") and len(op.calls) == 1
      and raises(community.submit, dict(A2, uid_hint="12889", nickname="x"), URL, opener=op) is not None and len(op.calls) == 1)

op = FakeOpener(reply())
message = raises(community.submit, dict(A1, nickname="x"), URL, opener=op)
check("C5 自己都通不过校验的数据不往外发（一次连接都没有），并说明原因", "本地校验" in message and "没有发送" in message
      and op.calls == [])

op = FakeOpener(reply())
community.fetch_totals(URL, opener=op)
req = op.calls[0][0]
check("C6 查看大家的总概率：GET、不带正文、只带 Accept / User-Agent / 要名单的请求头",
      req.get_method() == "GET" and req.data is None and req.get_header("Accept") == "application/json"
      and req.get_header("Content-type") is None and req.get_header("User-agent") == community.UA
      and req.get_header("X-tappo-members") == "1")

garbage = [("不是一个 JSON 对象", b"[1, 2]"), ("不是一个 JSON 对象", b'"x"'), ("不是合法的 JSON", b"{nope"),
           ("不是合法的 JSON", b"\xff\xfe\x00"), ("不是合法的 JSON", reply()[:-3]),       # 被截断的回复
           ("没有 ok 标记", b"{}"), ("没有 ok 标记", json.dumps({"ok": "true", "merged": MERGED_A1}).encode()),
           ("看不懂", json.dumps({"ok": True}).encode()),
           ("rarity 的箱数合计和 total 对不上", json.dumps({"ok": True, "merged": dict(MERGED_A1, total=5)}).encode()),
           ("看不懂", json.dumps({"ok": True, "merged": dict(MERGED_A1, injected="<script>")}).encode()),
           ("看不懂", json.dumps({"ok": True, "merged": [1]}).encode()),
           ("大得离谱", b" " * (community.MAX_REPLY + 1))]
messages = [raises(community.fetch_totals, URL, opener=FakeOpener(body)) or "(没报错)" for _, body in garbage]
check("C7 回复看不懂就明说，不把内容打到终端上：不是 JSON / 不是对象 / 没有 ok / 汇总不合格 / 大得离谱",
      all(needle in m for (needle, _), m in zip(garbage, messages))
      and "<script>" not in " ".join(messages) and "[1, 2]" not in " ".join(messages))

cases = [
    ("拒收", http_error(400, json.dumps({"ok": False, "reason": "顶层的键和约定不一致\x1b[2J"}).encode("utf-8")),
     ["HTTP 400", "顶层的键和约定不一致"]),
    ("404", http_error(404, b"not found"), ["404", "没有社区汇总服务"]),
    ("重定向", http_error(302), ["重定向", "没有跟随"]),
    ("5xx", http_error(502, b"<html><body>no</body></html>"), ["服务器出了毛病", "HTTP 502"]),
    ("超时", urllib.error.URLError(TimeoutError("timed out")), ["连不上服务器", "timed out"]),
    ("被断开", http.client.RemoteDisconnected("Connection closed"), ["连不上服务器"]),
    ("证书不对", urllib.error.URLError(OSError("certificate verify failed")), ["连不上服务器", "certificate verify failed"]),
]
messages = [raises(community.fetch_totals, URL, opener=FakeOpener(err)) or "(没报错)" for _, err, _ in cases]
check("C8 连不上 / 被拒收 / 404 / 重定向 / 5xx：各有一句说得清的话；服务器带的原因去掉控制字符后才显示",
      all(needle in m for (_, _, needles), m in zip(cases, messages) for needle in needles)
      and "\x1b" not in " ".join(messages))
message = raises(community.submit, A1, URL, opener=FakeOpener(http_error(400)))
check("C8b 提交后出错也是同一套说法", message is not None and "HTTP 400" in message)

proxies = lambda opener: [h.proxies for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)]   # noqa: E731
list_two = dict(odds.merge_exports([A2, B])[0], members=odds.members(odds.pick_latest([A2H, B])))
check("C9 表格只画数字；名单也只画打星的记号和箱数；默认的连接器不跟随重定向（数据只发给填写的那个地址）；回环地址不走系统代理",
      "认出内容 40 箱（另有 4 箱没认出，不计入），来自 2 位贡献者" in "\n".join(community.text_lines(odds.merge_exports([A2, B])[0]))
      and "\n".join(community.text_lines(odds.merge_exports([])[0])).startswith("还没有认出内容的开箱")
      and community.text_lines(list_two)[-1] == "    1  12****889  30 箱" and "12889" not in "\n".join(community.text_lines(list_two))
      and "带 UID 记号" not in "\n".join(community.text_lines(odds.merge_exports([A2, B])[0]))
      and all(any(isinstance(h, community._NoRedirect) for h in community.build_opener(local).handlers) for local in (False, True))
      and any(isinstance(h, urllib.request.ProxyHandler) for h in community.build_opener().handlers)    # 平时：按系统的代理设置
      and not any(proxies(community.build_opener(local=True))))                                # 回环地址：不走代理

# ============================ I. 服务器出的图片 ============================
SVG = ('<svg xmlns="http://www.w3.org/2000/svg" width="720" height="330" viewBox="0 0 720 330" role="img" aria-label="鸣潮 Tappo 宝箱社区爆率">'
       '<rect width="720" height="330" rx="14" fill="#0f1420"/><rect x="0.5" y="0.5" width="719" height="329" rx="14" fill="none" stroke="#2a3346"/>'
       '<g font-family="\'Microsoft YaHei\',\'PingFang SC\',sans-serif"><rect x="28" y="104" width="44" height="26" rx="13" fill="#f5b942"/>'
       '<text x="50" y="122" text-anchor="middle" font-size="15" font-weight="700" fill="#10141d">金</text>'
       '<text x="84" y="124" font-size="20" font-weight="700" fill="#e8ecf3">12.5% &amp; 3,000 箱</text></g></svg>')
check("I  check_image：服务器出的那种素 SVG 通过（原样返回）；图片的地址 = 服务器地址 + /badge.svg",
      community.check_image(SVG.encode("utf-8")) == (SVG, None)
      and community.image_url("https://example.com/tappo-odds") == "https://example.com/tappo-odds/badge.svg"
      and community.image_url("https://example.com/tappo-odds/") == "https://example.com/tappo-odds/badge.svg")
PLAIN = "不是一张素 SVG 图片"
bad_images = [
    (b"<html><body>nope</body></html>", PLAIN), (b"{}", PLAIN), (b"", PLAIN), (b"\xff\xfe\x00<svg/>", "不是 UTF-8 文本"),
    ('<?xml version="1.0"?><svg/>', PLAIN), ('<svg xmlns="http://www.w3.org/2000/svg"><!-- hi --></svg>', PLAIN),
    ('<!DOCTYPE svg [<!ENTITY a "a">]><svg/>', PLAIN),
    ('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "图片里有不认识的元素"),
    ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
     '<foreignObject/><style>@import url(x)</style><a xlink:href="javascript:x"/></svg>', "图片里有不认识的元素"),
    ('<svg xmlns="http://www.w3.org/2000/svg"><text><tspan>x</tspan></text></svg>', "图片里有不认识的元素"),
    ('<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>', "图片里有不认识的属性"),
    ('<svg xmlns="http://www.w3.org/2000/svg"><rect x="1" onclick="x" style="fill:red"/></svg>', "图片里有不认识的属性"),
    ('<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1" href="#x"/></svg>', "图片里有不认识的属性"),
    ('<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1" fill="url(#x)"/></svg>', "图片里的颜色写得不对"),
    ('<svg xmlns="http://www.w3.org/2000/svg"><rect width="1" height="1" fill="red;"/></svg>', "图片里的颜色写得不对"),
    ('<svg xmlns="http://www.w3.org/2000/svg"><rect x="1e3" width="1" height="1"/></svg>', "图片里的数字写得不对"),
    ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10; onload=x"/>', "图片里的数字写得不对"),
    ('<svg xmlns="http://www.w3.org/2000/svg" width="1" width="2"/>', "图片的内容不是合法的 XML"),
    ('<svg xmlns="http://www.w3.org/2000/svg"><rect></svg>', "图片的内容不是合法的 XML"),
    ('<svg xmlns="http://www.w3.org/1999/xhtml"/>', "图片里有不认识的元素"),
    ('<svg xmlns="http://www.w3.org/2000/svg"><rect xmlns="http://www.w3.org/1999/xhtml"/></svg>', "图片里有不认识的元素"),
]
as_bytes = lambda x: x if isinstance(x, bytes) else x.encode("utf-8")   # noqa: E731
got = [community.check_image(as_bytes(s)) for s, _ in bad_images]
check("I2 别的东西一律不收：网页 / JSON / 空的 / 不是 UTF-8 / 带 XML 声明、注释、DOCTYPE / 脚本、样式、外链、foreignObject、"
      "tspan、xhtml 元素 / 事件、style、href 属性 / url() 颜色 / 指数写法的数字 / 坏掉的 XML —— 每一种都拒收并说得出原因，不回显内容",
      all(image is None and why == want for (image, why), (_, want) in zip(got, bad_images)) and len(got) == len(bad_images)
      and "alert(1)" not in " ".join(why or "" for _, why in got))
op = FakeOpener(SVG.encode("utf-8"))
image = community.fetch_image("https://example.com/tappo-odds", opener=op, agent="wuwa-tappo-autochest/9.9.9")
req = op.calls[0][0]
check("I3 fetch_image：GET 服务器地址 + /badge.svg（不带正文、声明要 SVG、带 User-Agent 和要名单的请求头），返回过了 check_image 的文本",
      image == SVG and len(op.calls) == 1 and req.get_method() == "GET" and req.data is None
      and req.full_url == "https://example.com/tappo-odds/badge.svg" and "image/svg+xml" in req.get_header("Accept")
      and req.get_header("User-agent") == "wuwa-tappo-autochest/9.9.9" and req.get_header("X-tappo-members") == "1")
check("I4 取图片出错也是说得清的话：服务器给的不是图片 / 404 / 连不上 —— 都抛 CommunityError",
      "图片不对" in (raises(community.fetch_image, URL, opener=FakeOpener(b"<html/>")) or "")
      and "取图片失败" in (raises(community.fetch_image, URL, opener=FakeOpener(http_error(404))) or "")
      and "404" in (raises(community.fetch_image, URL, opener=FakeOpener(http_error(404))) or "")
      and "连不上服务器" not in (raises(community.fetch_image, URL, opener=FakeOpener(http_error(502))) or "")
      and "连不上服务器" in (raises(community.fetch_image, URL, opener=FakeOpener(urllib.error.URLError(OSError("x")))) or "")
      and "大得离谱" in (raises(community.fetch_image, URL, opener=FakeOpener(b" " * (community.MAX_REPLY + 1))) or ""))

# ============================ E. 端到端（本机回环地址） ============================
class Tiny(BaseHTTPRequestHandler):
    """最小的假服务器：只用来试重定向 / 404 / 拒收这几种回复"""
    hits = []

    def do_GET(self):
        Tiny.hits.append(self.path)
        if self.path == "/redir":
            self.send_response(302)
            self.send_header("Location", "/target")
            self.end_headers()
        elif self.path == "/gone":
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"nope")
        else:
            body = json.dumps({"ok": False, "reason": "拒收\x1b[2J原因"}, ensure_ascii=False).encode("utf-8")
            self.send_response(400)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, *args):
        pass


tiny = ThreadingHTTPServer(("127.0.0.1", 0), Tiny)
threading.Thread(target=tiny.serve_forever, daemon=True).start()
tiny_base = f"http://127.0.0.1:{tiny.server_address[1]}"
ok = "重定向" in (raises(community.fetch_totals, tiny_base + "/redir") or "") and "/target" not in Tiny.hits
ok = ok and "404" in (raises(community.fetch_totals, tiny_base + "/gone") or "")
ok = ok and "HTTP 400" in (raises(community.fetch_totals, tiny_base + "/bad") or "")
tiny.shutdown()
tiny.server_close()
check("E  真的 urllib 对着一个真的（本机）服务器：302 不跟随、目标地址一次都没被请求；404、400 说得清", ok)

if NODE:
    proc = subprocess.Popen([NODE, str(SERVER / "test" / "serve.js"), "0"], stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, env=dict(os.environ, ADMIN_KEY="test-key"))
    probes.append(lambda: (proc.terminate(), proc.wait(10)))
    line = proc.stdout.readline().decode("utf-8", errors="replace").strip()      # PORT=端口
    port = int(line[5:]) if line.startswith("PORT=") and line[5:].isdigit() else 0
else:
    port = 0
    print("SKIP  E2~E9  没装 Node.js：端到端跳过")

if port:
    base = f"http://127.0.0.1:{port}/tappo-odds"

    def expect(*exports):
        """本机算的「新版客户端该收到的回复」：汇总 + 带 UID 记号的名单"""
        latest = odds.pick_latest(list(exports))
        return dict(odds.sum_exports(latest), members=odds.members(latest))

    MERGED_ABG = odds.merge_exports([A2H, B, G])[0]                 # 不带要名单的请求头的老客户端收到的：没有 members 键
    check("E2 提交 → 服务器校验、入库、回汇总：客户端用真的 urllib 走通；汇总 == 本机用 merge_stats 那套算法算出来的；"
          "带记号的那一份入库后，名单里就有这个人",
          community.check_url(base) == (base, None)
          and community.fetch_totals(base) == expect()
          and community.submit(A1, base) == (expect(A1), True)
          and community.submit(A2H, base) == (expect(A2H), True) and community.submit(A2H, base)[0]["members"]
          == [{"uid_hint": "12889", "recorded": 30}]
          and community.submit(A0, base) == (expect(A2H), False)        # 更旧的一份：不计
          and community.submit(B, base) == (expect(A2H, B), True)
          and community.fetch_totals(base) == expect(A2H, B)
          and community.submit(G, base) == (expect(A2H, B, G), True))
    check("E3 服务器把不合格的正文拒之门外（夹带内容、不是对象、超过物理上限、记号不合格），原因说得清，库里不添人；"
          "不合格的数据在客户端就被拦下",
          http_call(base, dict(A1, nickname="x")) == (400, {"ok": False, "reason": "顶层的键和约定不一致（多了或少了）"})
          and http_call(base, []) == (400, {"ok": False, "reason": "不是一个 JSON 对象"})
          and http_call(base, make(C_ID, "2026-12-07", {"common": 97}))
          == (400, {"ok": False, "reason": "箱数超过了上限（每天最多 96 箱，1 天最多 96 箱）"})
          and http_call(base, dict(A1, uid_hint="1234")) == (400, {"ok": False, "reason": "uid_hint 不是 5 个数字"})
          and "本地校验" in (raises(community.submit, {"junk": 1}, base) or "")
          and http_call(base, "{" * 70000)[0] == 413
          and http_call(base + "/", data=None) == (200, {"ok": True, "merged": MERGED_ABG})
          and community.fetch_totals(base)["contributors"] == 3)
    with_list = dict(MERGED_ABG, members=[{"uid_hint": "12889", "recorded": 30}])
    check("E3b 老客户端（不带要名单的请求头）拿到的汇总里没有 members 键，和以前一模一样；带了的才附上名单",
          http_call(base, A1) == (200, {"ok": True, "stored": False, "merged": MERGED_ABG})
          and http_call(base, data=A1, headers={"x-tappo-members": "1"})
          == (200, {"ok": True, "stored": False, "merged": with_list})
          and http_call(base, headers={"X-Tappo-Members": "1"}) == (200, {"ok": True, "merged": with_list})
          and http_call(base, headers={"x-tappo-members": "0"}) == (200, {"ok": True, "merged": MERGED_ABG}))

    # python tappo.py submit / community：记录、物品表、配置都指向临时目录（合成数据）
    saved = rewards.HISTORY_FILE, rewards.ITEMS_FILE, community.CONFIG_FILE, community.DEFAULT_URL
    rewards.HISTORY_FILE, rewards.ITEMS_FILE = _tmp / "history.jsonl", _tmp / "items.json"
    community.CONFIG_FILE, community.DEFAULT_URL = _tmp / "community.json", ""
    (_tmp / "items.json").write_text(json.dumps(REGISTRY, ensure_ascii=False), encoding="utf-8")
    (_tmp / "history.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")

    class FakeStdin:
        """替身 stdin：isatty() 要什么给什么（submit 只在终端里交互运行时才问 UID）"""

        def __init__(self, tty):
            self.tty = tty

        def isatty(self):
            return self.tty

    def run_cli(args, answer="y", tty=False, typed=""):
        """跑一条 python tappo.py 命令 → (退出码, 输出, 问了几次 UID)。tty=True 模拟在终端里交互运行；
        typed 是用户在「游戏 UID」那一行输入的东西（getpass 换成替身：真的 getpass 会去读真正的控制台）"""
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch("builtins.input", return_value=answer), \
                mock.patch.object(sys, "stdin", FakeStdin(tty)), \
                mock.patch("getpass.getpass", return_value=typed) as asked:
            try:
                code = cli.main(list(args))
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else 1
        return code, out.getvalue(), asked.call_count

    try:
        code, out, asked = run_cli(["submit", "--to", base, "--dry-run"])
        _, _, rest = out.partition(f"地址  {base}\n")
        body = json.loads(rest.split("\n以上就是要发送的全部内容")[0].strip())
        parts = [("退出码", code == 0), ("说明", "要把这份去敏数据提交到社区服务器" in out),
                 ("11 个键", list(body) == list(odds.EXPORT_KEYS)), ("能通过校验", odds.check_export(body)[1] is None),
                 ("箱数 = 记录数", body["recorded"] == 60),          # 61 条里有一条没有时刻，读记录时会被跳过
                 ("版本", body["tool"] == f"wuwa-tappo-autochest {cli.__version__}"),
                 ("提到 IP", "IP 地址和提交时间" in out), ("声明没有发送", "没有发送任何东西" in out),
                 ("不是终端就不问 UID", asked == 0 and "UID 记号是可选的" not in out and "加 --uid" in out),
                 ("服务器没多出人", community.fetch_totals(base)["contributors"] == 3)]
        check("E4 python tappo.py submit --dry-run：列出地址和要发送的完整 JSON（只有约定的 11 个键、能通过校验、"
              "箱数 = 记录数），说明服务器看得到 IP，然后声明没有发送；重定向运行（不是终端）时不问 UID"
              + "".join(f"；没做到：{name}" for name, cond in parts if not cond), all(c for _, c in parts))
        code, out, asked = run_cli(["submit", "--to", base, "--dry-run", "--uid", "100123678"])
        hinted = json.loads(out.partition(f"地址  {base}\n")[2].split("\n以上就是要发送的全部内容")[0].strip())
        code_bad, out_bad, _ = run_cli(["submit", "--to", base, "--dry-run", "--uid", "1234"])
        parts = [("退出码", code == 0), ("12 个键", list(hinted) == list(odds.EXPORT_KEYS) + ["uid_hint"]),
                 ("记号 = 首两位 + 末三位", hinted.get("uid_hint") == "10678"), ("其余不变", {k: v for k, v in hinted.items() if k not in ("uid_hint", "generated")}
                  == {k: v for k, v in body.items() if k != "generated"}), ("说明会公开", "10****678" in out and "公开的贡献者名单" in out),
                 ("完整的 UID 不显示", "100123678" not in out and "23678" not in out), ("没有发送", "没有发送任何东西" in out),
                 ("--uid 太短：退出码 1、说明要求、不发送", code_bad == 1 and "至少 8 位" in out_bad and "地址" not in out_bad
                  and "1234" not in out_bad.split("至少 8 位")[0]),
                 ("服务器没多出人", community.fetch_totals(base)["contributors"] == 3)]
        check("E4b submit --uid 游戏 UID --dry-run：要发送的 JSON 多一个 uid_hint（只取首两位和末三位），说明它会被公开；"
              "完整的 UID 不出现在任何输出里；--uid 不足 8 位 → 说明要求并以 1 退出"
              + "".join(f"；没做到：{name}" for name, cond in parts if not cond), all(c for _, c in parts))
        code, out, _ = run_cli(["submit", "--to", base], answer="n")
        after_n = community.fetch_totals(base)
        code2, out2, _ = run_cli(["submit", "--to", base], answer="")
        local = dict(body, contributor=odds.ensure_contributor(_tmp / "items.json"))
        got = community.fetch_totals(base)
        check("E5 回 n：取消、什么都不发；直接回车（没问 UID）：提交，打印「已提交」和大家的总概率（本机的那份也算进去了）",
              code == 0 and "已取消，没有发送任何东西" in out and after_n["contributors"] == 3
              and code2 == 0 and "已提交。" in out2 and f"现在一共有 {got['contributors']} 位贡献者" in out2
              and "认出内容" in out2 and got == expect(A2H, B, G, local)
              and body["contributor"] == local["contributor"] and got["members"] == [{"uid_hint": "12889", "recorded": 30}]
              and "    1  12****889  30 箱" in out2)
        code, out, asked = run_cli(["submit", "--to", base], answer="", tty=True, typed="100 123678")
        got = community.fetch_totals(base)
        parts = [("问了 UID", asked == 1), ("说明", "UID 记号是可选的" in out and "完整的 UID 不保存、不发送" in out),
                 ("退出码", code == 0), ("已提交", "已提交。" in out), ("显示打星的记号", "10****678" in out),
                 ("完整的 UID 不显示", "100123678" not in out and "00123678" not in out),
                 ("名单 = 本机算的", got == expect(A2H, B, G, dict(local, uid_hint="10678"))
                  and got["members"] == [{"uid_hint": "10678", "recorded": 60}, {"uid_hint": "12889", "recorded": 30}]),
                 ("名单打印出来", "    1  10****678  60 箱" in out and "    2  12****889  30 箱" in out)]
        check("E5b 在终端里交互运行：先问一句 UID（输入时不回显）——输入完整 UID → 只带走记号（首两位 + 末三位），"
              "服务器上的名单里出现这位；完整的 UID 不出现在输出里"
              + "".join(f"；没做到：{name}" for name, cond in parts if not cond), all(c for _, c in parts))
        code, out, asked = run_cli(["submit", "--to", base], answer="", tty=True, typed="")
        got = community.fetch_totals(base)
        code2, out2, asked2 = run_cli(["submit", "--to", base], answer="", tty=True, typed="abc")
        code3, out3, asked3 = run_cli(["submit", "--to", base, "--yes"], tty=True)
        check("E5c 直接回车 = 不带：照常提交，服务器上这个人的记号被去掉（名单里不再有）；输入不合要求的 UID → 提醒一句、这次不带；"
              "-y 不问（连 UID 也不问）",
              asked == 1 and code == 0 and "已提交。" in out and got == expect(A2H, B, G, local)
              and "uid_hint" not in out.partition("地址  ")[2].split("\n以上就是要发送的全部内容")[0]
              and asked2 == 1 and code2 == 0 and "这次不带记号" in out2 and community.fetch_totals(base) == expect(A2H, B, G, local)
              and asked3 == 0 and code3 == 0 and "已提交。" in out3 and "UID 记号是可选的" not in out3
              and community.fetch_totals(base) == expect(A2H, B, G, local))
        code, out, _ = run_cli(["community", "--to", base])
        check("E6 python tappo.py community：只下载，打印大家的总概率、带 UID 记号的名单（打星的写法）、图片的地址",
              code == 0 and f"大家的总概率：{got['contributors']} 位贡献者" in out and "python tappo.py submit" in out
              and "    1  12****889  30 箱" in out and "12889" not in out
              and f"图片：{base}/badge.svg" in out)
        image_path = _tmp / "社区爆率" / "badge.svg"
        image_path.parent.mkdir()
        code, out, _ = run_cli(["community", "--to", base, "--save-image", str(image_path)])
        saved_svg = image_path.read_text(encoding="utf-8") if image_path.exists() else ""
        check("E6b community --save-image：把服务器出的图片存到本地（内容先过 check_image，不合格就不存）",
              code == 0 and saved_svg.startswith("<svg") and f"图片已存到 {image_path}" in out
              and community.check_image(saved_svg.encode("utf-8"))[1] is None and "带 UID 记号的 1 位" in saved_svg)
        code, out, _ = run_cli(["community", "--to", base, "--save-image", str(_tmp / "nope" / "x.svg")])
        check("E6c 图片写不进去（目录不存在）：说得清、退出码 1", code == 1 and "写不进去" in out and not (_tmp / "nope").exists())
        (_tmp / "community.json").write_text(json.dumps({"url": base}), encoding="utf-8")
        code, out, _ = run_cli(["submit", "--yes"])
        (_tmp / "community.json").unlink()
        check("E7 地址写在 community.json 里就不用 --to；--yes 不再询问；再提交一次不添人",
              code == 0 and "已提交。" in out and got["contributors"] == community.fetch_totals(base)["contributors"] == 4)
        code, out, _ = run_cli(["submit", "--dry-run"])
        code2, out2, _ = run_cli(["community", "--to", "http://example.com/x"])
        code3, out3, _ = run_cli(["community", "--to", "http://127.0.0.1:1/x"])
        check("E8 没配置地址：说明怎么配置、退出码 1；地址不合格：明说哪里不对；连不上：说得清",
              code == 1 and "还没有配置社区服务器的地址" in out and "server/tappo-odds" in out
              and code2 == 1 and "地址不对" in out2 and code3 == 1 and "连不上服务器" in out3)
    finally:
        rewards.HISTORY_FILE, rewards.ITEMS_FILE, community.CONFIG_FILE, community.DEFAULT_URL = saved

    status, head, svg = http_raw(base + "/badge.svg")
    check("E10 图片：GET …/badge.svg 回 200、Content-Type 是 image/svg+xml、带十分钟缓存的 Cache-Control；内容是一张素 SVG；"
          "别的请求方法 → 405；客户端 fetch_image 取回的也是这一份；图上只有人数，不出现任何记号",
          status == 200 and head.get("Content-Type") == "image/svg+xml; charset=utf-8"
          and head.get("Cache-Control") == "public, max-age=600" and community.check_image(svg)[0] == svg.decode("utf-8")
          and community.fetch_image(base) == svg.decode("utf-8") and "带 UID 记号的 1 位" in svg.decode("utf-8")
          and "12889" not in svg.decode("utf-8") and "4 位贡献者" in svg.decode("utf-8")
          and http_raw(base + "/badge.svg", method="POST", body="{}")[0] == 405
          and http_raw(base + "/badge.svg", method="DELETE")[0] == 405
          and http_raw(base + "/badge.svg/", method="HEAD")[0] == 200
          and http_raw(f"http://127.0.0.1:{port}/tappo-odds/badge.svg")[0] == 200      # 带前缀的单份路径照常
          and http_raw(base + "/tappo-odds/badge.svg")[0] == 404)                       # 双份前缀不再落回 GET 回 200

    # ============================ S. 快照工具（tools/community_snapshot.py） ============================
    import importlib.util

    snap = _tmp / "community"
    TOOL = ROOT / "tools" / "community_snapshot.py"
    env = dict(os.environ, PYTHONIOENCODING="utf-8", NO_PROXY="127.0.0.1,localhost")

    def run_tool(*extra, folder=snap):
        r = subprocess.run([sys.executable, str(TOOL), str(folder), "--to", base, *extra], capture_output=True,
                           timeout=120, env=env)
        return r.returncode, (r.stdout + r.stderr).decode("utf-8", errors="replace")

    def marks(folder=snap):
        return {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in folder.iterdir()} if folder.exists() else {}

    final = expect(A2H, B, G, local)                      # 此时服务器上：A（带记号）、B、G、本机的那份
    code, text = run_tool("--repo", "https://github.com/example/tool")
    first = marks()
    names = sorted(first)
    totals = json.loads(first["totals.json"][1].decode("utf-8")) if "totals.json" in first else {}
    page = first["README.md"][1].decode("utf-8") if "README.md" in first else ""
    check("S  快照工具：对着服务器写出三个文件（badge.svg、totals.json、README.md，没有 .tmp）；图片就是服务器出的那张；"
          "数字 = 本机算的汇总 + 名单 + 取回的时刻 + 服务器地址",
          code == 0 and names == ["README.md", "badge.svg", "totals.json"] and "已写入" in text
          and first["badge.svg"][1].decode("utf-8") == community.fetch_image(base)
          and community.check_image(first["badge.svg"][1])[1] is None
          and set(totals) == {"fetched_at", "server", "merged"} and totals["server"] == base and totals["merged"] == final
          and re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}", totals.get("fetched_at", "")) is not None)
    check("S2 说明页：标题、图片、表格、带 UID 记号的名单（打星的写法）、工具仓库的链接、实时图片的引用方法、"
          "数字从哪来和「真假无法验证」的提醒、快照时刻；不出现任何原始记号",
          page.startswith("# 鸣潮 Tappo 宝箱 · 社区爆率\n\n[![鸣潮 Tappo 宝箱 · 社区爆率](badge.svg)](badge.svg)\n")
          and f"**认出内容 {final['total']:,} 箱（另有 {final['unidentified']} 箱没认出内容，不计入），来自 4 位贡献者**" in page
          and "| 颜色 | 箱数 | 占比 | 95% 区间 | 平均多少箱出一个 |" in page and "**带 UID 记号的贡献者**" in page
          and page.count("****") == 1 and "12****889" in page and "12889" not in page
          and "[wuwa-tappo-autochest](https://github.com/example/tool)" in page and "自愿提交" in page
          and "数字真假无法验证" in page and f"`![]({base}/badge.svg)`" in page
          and f"本页是快照，取于 {totals.get('fetched_at')}（北京时间）" in page and page.endswith("。\n"))
    time.sleep(0.02)
    code2, text2 = run_tool("--repo", "https://github.com/example/tool")
    check("S3 数字没变：再跑一遍不写任何文件（三个文件一个字节都没动）", code2 == 0 and "不用更新" in text2 and marks() == first)
    code3, text3 = run_tool("--no-members")
    plain = marks()
    plain_totals = json.loads(plain["totals.json"][1].decode("utf-8"))
    plain_page = plain["README.md"][1].decode("utf-8")
    parts4 = [("退出码", code3 == 0), ("重写了", "已写入" in text3), ("说了 0 位", "带 UID 记号的 0 位" in text3),
              ("数字里没有 members", "members" not in plain_totals["merged"]), ("说明页里没有名单", "带 UID 记号" not in plain_page),
              ("没有打星的记号", "****" not in plain_page),
              ("图片没变（重写了一遍，内容相同）", plain["badge.svg"][1] == first["badge.svg"][1]),
              ("其余数字和带名单时一样", plain_totals["merged"] == {k: v for k, v in final.items() if k != "members"})]
    check("S4 --no-members：说明页和数字里都不带名单（因为和上一次不同，三个文件重写）"
          + "".join(f"；没做到：{name}" for name, cond in parts4 if not cond), all(c for _, c in parts4))
    code4, text4 = run_tool()
    with_list = marks()
    check("S5 加回名单（和上一次不同）→ 重写；之后同样的参数再跑 → 不写",
          code4 == 0 and "已写入" in text4 and "****" in with_list["README.md"][1].decode("utf-8")
          and run_tool()[1].count("不用更新") == 1 and marks() == with_list and len(with_list) == 3
          and not list(snap.glob("*.tmp")))
    other = _tmp / "elsewhere" / "deep"
    code5, text5 = run_tool("--repo", "https://github.com/example/tool", folder=other)
    check("S6 目录不存在就建出来", code5 == 0 and sorted(p.name for p in other.iterdir()) == names)
    fresh = _tmp / "fresh"

    class NoBadge(BaseHTTPRequestHandler):
        """一台「老版本」的服务器：数字照给，图片没有（404）"""

        def do_GET(self):
            hit = self.path.rstrip("/") == "/tappo-odds"
            self.send_response(200 if hit else 404)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True, "merged": MERGED_ABG}).encode("utf-8") if hit else b"nope")

        def log_message(self, *args):
            pass

    old = ThreadingHTTPServer(("127.0.0.1", 0), NoBadge)
    threading.Thread(target=old.serve_forever, daemon=True).start()
    try:
        r = subprocess.run([sys.executable, str(TOOL), str(fresh), "--to",
                            f"http://127.0.0.1:{old.server_address[1]}/tappo-odds"], capture_output=True, timeout=120, env=env)
        old_text = (r.stdout + r.stderr).decode("utf-8", errors="replace")
    finally:
        old.shutdown()
        old.server_close()
    bad_addr, bad_repo, dead = (run_tool("--to", "http://example.com/x"), run_tool("--repo", "javascript:alert(1)"),
                                run_tool("--to", "http://127.0.0.1:1/x"))
    parts7 = [("老服务器：非 0 退出", r.returncode != 0), ("说了没有生成快照", "没有生成快照" in old_text),
              ("说了取图片失败", "取图片失败" in old_text), ("带着 404", "404" in old_text), ("一个文件都没写", not fresh.exists()),
              ("地址不合格", bad_addr[0] != 0 and "地址不对" in bad_addr[1]),
              ("链接不合格", bad_repo[0] != 0 and "--repo 的链接不对" in bad_repo[1]),
              ("连不上", dead[0] != 0 and "连不上服务器" in dead[1]),
              ("没有残留的 .tmp", not list(_tmp.rglob("*.tmp"))), ("已有的快照一个字节没动", marks() == with_list)]
    check("S7 老版本的服务器（没有图片）：说明取图片失败、以非 0 退出，一个文件都不写；"
          "地址不合格 / 链接不合格 / 连不上：也是说得清、非 0 退出，已有的快照不动"
          + "".join(f"；没做到：{name}" for name, cond in parts7 if not cond), all(c for _, c in parts7))
    saved_flag = sys.dont_write_bytecode
    sys.dont_write_bytecode = True                       # 别在 tools/ 下留 __pycache__
    try:
        spec = importlib.util.spec_from_file_location("community_snapshot", TOOL)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved_flag
    empty_page = "\n".join(mod.readme(odds.sum_exports({}), "https://x.example/t", None, "2026-12-08 09:25"))
    check("S8 快照时刻按北京时间算；空数据时说明页写「还没有人提交」而不是空表；没有名单时不说名单那一句",
          mod.stamp(datetime(2026, 12, 7, 16, 30, tzinfo=timezone.utc)) == "2026-12-08 00:30"
          and mod.stamp(datetime(2026, 12, 8, 9, 5, tzinfo=timezone(timedelta(hours=8)))) == "2026-12-08 09:05"
          and "还没有人提交数据，算不出比例。" in empty_page and "实时图片（服务器上十分钟更新一次" in empty_page
          and "带 UID 记号的贡献者" not in empty_page and "wuwa-tappo-autochest " in empty_page)

    def admin(key, cid=B_ID):
        return http_call(f"{base}?contributor={cid}", method="DELETE",
                         headers={} if key is None else {"x-admin-key": key})

    check("E9 管理删除：密钥不对 / 不带 → 403，什么都没删；编号不对 → 400；对了 → 删掉那一位，汇总跟着变",
          admin("wrong") == (403, {"ok": False, "reason": "需要管理密钥"}) and admin(None)[0] == 403
          and admin("test-key", "abc") == (400, {"ok": False, "reason": "contributor 不对"})
          and community.fetch_totals(base)["contributors"] == 4
          and admin("test-key") == (200, {"ok": True, "removed": 1})
          and community.fetch_totals(base)["contributors"] == 3
          and admin("test-key") == (200, {"ok": True, "removed": 0}))

# ============================ 收尾 ============================
for close in reversed(probes):
    try:
        close()
    except Exception as e:
        print("清理时出错：", repr(e))
time.sleep(0.3)
shutil.rmtree(_tmp, ignore_errors=True)
after_files = listing()
check("Z  整个测试没有在项目目录里新增或改动任何文件（配置、记录、物品表都只写临时目录），临时目录已清理"
      + "".join(f"；变了：{n}" for n in sorted({a[0] for a in after_files} ^ {b[0] for b in before_files})),
      after_files == before_files and not _tmp.exists())

failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} 通过" + (f"，失败: {failed}" if failed else ""))
sys.exit(1 if failed else 0)
