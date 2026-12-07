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
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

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
    return sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in ROOT.iterdir())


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
    body = json.dumps(data).encode("utf-8") if data is not None else None
    req = urllib.request.Request(url, data=body, method=method or ("POST" if body is not None else "GET"),
                                 headers=dict({"Content-Type": "application/json"} if body is not None else {}, **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


before_files = listing()

# ============================ N. 服务端的本地测试 ============================
if NODE:
    r = subprocess.run([NODE, str(SERVER / "test" / "run.js")], capture_output=True, encoding="utf-8", timeout=120)
    lines = (r.stdout or "").strip().splitlines()
    check("N  服务端本地测试（node test/run.js）全部通过 —— " + (lines[-1] if lines else "(没有输出)"),
          r.returncode == 0 and "FAIL" not in r.stdout and "/17 通过" in r.stdout)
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


valid = [G, A1, A2, A0, B,
         make(C_ID, "2026-12-07", {"common": 96}),                                  # 一天的物理上限：正好
         make(C_ID, "2026-12-08", {"common": 96}, unidentified=96),                  # 两天：正好
         changed(make(C_ID, "2026-12-07", {"rare": 2, "common": 8}),
                 lambda o: o["new_vs_duplicate"].pop("duplicate")),                   # 只报新增、没报重复
         changed(make(C_ID, "2026-12-07", {"common": 3}),
                 lambda o: o["by_side"].update({"right": o["by_side"].pop("left")})),   # 只开过右箱
         changed(make(C_ID, "2026-12-07", {"common": 3}), lambda o: o.update(tool="别的工具 1.3")),
         changed(make(C_ID, "2026-12-07", {"common": 3}),
                 lambda o: o["by_month"].update({"unknown": o["by_month"].pop("2026-12")})),
         make(C_ID, "2026-12-07", {})]                                                # 全 0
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
KEYS = ["nickname", "legendary", "hat", "__proto__", "constructor", "2026-13", "common", "epic", "emote"]
for i in range(600):
    obj = copy.deepcopy(rng.choice([A1, B, G]))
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
    check("P2 对拍：合并后的汇总两边完全相同（每个人的最新一份、逐项相加）；这份汇总自己也过得了 check_merged",
          js is not None and js["merged"] == expected and expected["contributors"] == 4
          and odds.check_merged(js["merged"])[1] is None)
else:
    print("SKIP  P / P2  没装 Node.js：对拍跳过")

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
      and list(sent) == list(odds.EXPORT_KEYS) and sent == A1
      and req.data == json.dumps(sent, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
      and merged == MERGED_A1 and stored is True)
check("C4b 回复说没被采用（服务器上已有更新的一份）：stored=False；没有 stored 字段也当没被采用；汇总照样返回",
      community.submit(A1, URL, opener=FakeOpener(reply(stored=False))) == (MERGED_A1, False)
      and community.submit(A1, URL, opener=FakeOpener(reply())) == (MERGED_A1, False)
      and community.submit(A1, URL, opener=FakeOpener(reply(stored="yes"))) == (MERGED_A1, False))

op = FakeOpener(reply())
message = raises(community.submit, dict(A1, nickname="x"), URL, opener=op)
check("C5 自己都通不过校验的数据不往外发（一次连接都没有），并说明原因", "本地校验" in message and "没有发送" in message
      and op.calls == [])

op = FakeOpener(reply())
community.fetch_totals(URL, opener=op)
req = op.calls[0][0]
check("C6 查看大家的总概率：GET、不带正文、只带 Accept 和 User-Agent",
      req.get_method() == "GET" and req.data is None and req.get_header("Accept") == "application/json"
      and req.get_header("Content-type") is None and req.get_header("User-agent") == community.UA)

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
check("C9 表格只画数字；默认的连接器不跟随重定向（数据只发给填写的那个地址）；回环地址不走系统代理",
      "认出内容 40 箱（另有 4 箱没认出，不计入），来自 2 位贡献者" in "\n".join(community.text_lines(odds.merge_exports([A2, B])[0]))
      and "\n".join(community.text_lines(odds.merge_exports([])[0])).startswith("还没有认出内容的开箱")
      and all(any(isinstance(h, community._NoRedirect) for h in community.build_opener(local).handlers) for local in (False, True))
      and any(isinstance(h, urllib.request.ProxyHandler) for h in community.build_opener().handlers)    # 平时：按系统的代理设置
      and not any(proxies(community.build_opener(local=True))))                                # 回环地址：不走代理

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
    MERGED_AB, MERGED_ABG = odds.merge_exports([A2, B])[0], odds.merge_exports([A2, B, G])[0]
    check("E2 提交 → 服务器校验、入库、回汇总：客户端用真的 urllib 走通；汇总 == 本机用 merge_stats 那套算法算出来的",
          community.check_url(base) == (base, None)
          and community.fetch_totals(base) == odds.merge_exports([])[0]
          and community.submit(A1, base) == (odds.merge_exports([A1])[0], True)
          and community.submit(A2, base) == (odds.merge_exports([A2])[0], True)
          and community.submit(A0, base) == (odds.merge_exports([A2])[0], False)        # 更旧的一份：不计
          and community.submit(B, base) == (MERGED_AB, True)
          and community.fetch_totals(base) == MERGED_AB
          and community.submit(G, base)[0] == MERGED_ABG)
    check("E3 服务器把不合格的正文拒之门外（夹带内容、不是对象、超过物理上限），原因说得清，库里不添人；"
          "不合格的数据在客户端就被拦下",
          http_call(base, dict(A1, nickname="x")) == (400, {"ok": False, "reason": "顶层的键和约定不一致（多了或少了）"})
          and http_call(base, []) == (400, {"ok": False, "reason": "不是一个 JSON 对象"})
          and http_call(base, make(C_ID, "2026-12-07", {"common": 97}))
          == (400, {"ok": False, "reason": "箱数超过了上限（每天最多 96 箱，1 天最多 96 箱）"})
          and "本地校验" in (raises(community.submit, {"junk": 1}, base) or "")
          and http_call(base, "{" * 70000)[0] == 413
          and http_call(base + "/", data=None) == (200, {"ok": True, "merged": MERGED_ABG})
          and community.fetch_totals(base)["contributors"] == 3)

    # python tappo.py submit / community：记录、物品表、配置都指向临时目录（合成数据）
    saved = rewards.HISTORY_FILE, rewards.ITEMS_FILE, community.CONFIG_FILE, community.DEFAULT_URL
    rewards.HISTORY_FILE, rewards.ITEMS_FILE = _tmp / "history.jsonl", _tmp / "items.json"
    community.CONFIG_FILE, community.DEFAULT_URL = _tmp / "community.json", ""
    (_tmp / "items.json").write_text(json.dumps(REGISTRY, ensure_ascii=False), encoding="utf-8")
    (_tmp / "history.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")

    def run_cli(args, answer="y"):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch("builtins.input", return_value=answer):
            try:
                code = cli.main(list(args))
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else 1
        return code, out.getvalue()

    try:
        code, out = run_cli(["submit", "--to", base, "--dry-run"])
        _, _, rest = out.partition(f"地址  {base}\n")
        body = json.loads(rest.split("\n以上就是要发送的全部内容")[0].strip())
        parts = [("退出码", code == 0), ("说明", "要把这份去敏数据提交到社区服务器" in out),
                 ("11 个键", list(body) == list(odds.EXPORT_KEYS)), ("能通过校验", odds.check_export(body)[1] is None),
                 ("箱数 = 记录数", body["recorded"] == 60),          # 61 条里有一条没有时刻，读记录时会被跳过
                 ("版本", body["tool"] == f"wuwa-tappo-autochest {cli.__version__}"),
                 ("提到 IP", "IP 地址和提交时间" in out), ("声明没有发送", "没有发送任何东西" in out),
                 ("服务器没多出人", community.fetch_totals(base)["contributors"] == 3)]
        check("E4 python tappo.py submit --dry-run：列出地址和要发送的完整 JSON（只有约定的 11 个键、能通过校验、"
              "箱数 = 记录数），说明服务器看得到 IP，然后声明没有发送"
              + "".join(f"；没做到：{name}" for name, cond in parts if not cond), all(c for _, c in parts))
        code, out = run_cli(["submit", "--to", base], answer="n")
        after_n = community.fetch_totals(base)
        code2, out2 = run_cli(["submit", "--to", base], answer="")
        got = community.fetch_totals(base)
        check("E5 回 n：取消、什么都不发；直接回车：提交，打印「已提交」和大家的总概率（本机的那份也算进去了）",
              code == 0 and "已取消，没有发送任何东西" in out and after_n["contributors"] == 3
              and code2 == 0 and "已提交。" in out2 and f"现在一共有 {got['contributors']} 位贡献者" in out2
              and "认出内容" in out2 and got == odds.merge_exports([A2, B, G, body])[0]
              and body["contributor"] == odds.ensure_contributor(_tmp / "items.json"))
        code, out = run_cli(["community", "--to", base])
        check("E6 python tappo.py community：只下载，打印大家的总概率",
              code == 0 and f"大家的总概率：{got['contributors']} 位贡献者" in out and "python tappo.py submit" in out)
        (_tmp / "community.json").write_text(json.dumps({"url": base}), encoding="utf-8")
        code, out = run_cli(["submit", "--yes"])
        (_tmp / "community.json").unlink()
        check("E7 地址写在 community.json 里就不用 --to；--yes 不再询问；再提交一次不添人",
              code == 0 and "已提交。" in out and got["contributors"] == community.fetch_totals(base)["contributors"] == 4)
        code, out = run_cli(["submit", "--dry-run"])
        code2, out2 = run_cli(["community", "--to", "http://example.com/x"])
        code3, out3 = run_cli(["community", "--to", "http://127.0.0.1:1/x"])
        check("E8 没配置地址：说明怎么配置、退出码 1；地址不合格：明说哪里不对；连不上：说得清",
              code == 1 and "还没有配置社区服务器的地址" in out and "server/tappo-odds" in out
              and code2 == 1 and "地址不对" in out2 and code3 == 1 and "连不上服务器" in out3)
    finally:
        rewards.HISTORY_FILE, rewards.ITEMS_FILE, community.CONFIG_FILE, community.DEFAULT_URL = saved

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
