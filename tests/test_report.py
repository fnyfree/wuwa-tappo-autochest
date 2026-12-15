# -*- coding: utf-8 -*-
"""开箱记录与战报的离线测试：奖励字段的整理、物品名称词典、本地记录文件、网页内容与转义。
不连真实应用；记录文件、物品表、战报网页、日志样本全部指向临时目录，
所以真实的 tappo_history.jsonl / tappo_items.json / tappo_report.html 一个字都不会被碰到。
用法：python tests/test_report.py"""
import base64
import json
import re
import sys
import tempfile
import time
from datetime import date, datetime
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):   # 默认 GBK 控制台/管道打不出「・」(U+30FB) 会崩，统一按 UTF-8 容错输出
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import report
import rewards
import tappo as cli

ROOT = Path(__file__).resolve().parent.parent
_tmp = Path(tempfile.mkdtemp(prefix="tappo_report_test_"))
HIST, REG = _tmp / "history.jsonl", _tmp / "items.json"


def listing():
    """项目目录里的文件（名字、大小、修改时间）。守护一直在写的运行数据不算：日志、开箱记录、物品表、战报、状态文件"""
    return sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in ROOT.iterdir()
                  if not (p.name.startswith("tappo_") and p.suffix in (".log", ".json", ".jsonl", ".html")))


before_files = listing()
results = []


def check(name, cond):
    results.append((name, bool(cond)))
    print(("PASS  " if cond else "FAIL  ") + name)


POPUP = {"src": "https://cdn.example/accessory_atlas/abc.png?v=1", "rarity": "rare", "type": "accessory",
         "label": "重复收集物", "isNew": False}
API = {"asset_name": "accessory_1000.png", "asset_type": "accessory", "rarity_type": "Rare", "asset_id": 9,
       "click_consume": 1000}
BODY = json.dumps({"code": 0, "message": "Success", "request_id": "req-1", "data": {
    "asset_id": 602, "asset_name": "role_1502_1001.png", "asset_type": "character_skin",
    "click_consume": 1000, "left_next_time": 1796619171879, "rarity_type": "common",
    "right_next_time": 1796617966392}})


def fake_dict():
    d = rewards.Names()
    d.sections = {"character": {"1102": "散华", "role_1507_1007.png": "城市午茶"},
                  "series": {"1001": "经典"}, "accessory": {"1000": "阿布", "accessory_1003": "噼啪啪"},
                  "emote": {"angry": "生气", "happy": "开心", "emote_angry.png": "阿布 · 生气"}}
    return d


# ============================ R. 奖励字段的整理 ============================
p = rewards.parse_open_response(BODY)
check("R1 开箱接口响应：只留奖励相关的五个字段，request_id、下次就绪时间等一律丢掉",
      p == {"asset_name": "role_1502_1001.png", "asset_type": "character_skin", "asset_id": 602,
            "rarity_type": "common", "click_consume": 1000})
check("R1b 失败的响应（code 非 0 / data 为空 / 不是 JSON）都返回 None",
      rewards.parse_open_response('{"code":10002,"message":"x","data":null}') is None
      and rewards.parse_open_response('{"code":0,"data":{"asset_name":"a.png"}}') is None
      and rewards.parse_open_response("nope") is None and rewards.parse_open_response(None) is None)
a = rewards.normalize_api(rewards.parse_open_response(BODY))
check("R2 接口字段规范化：类型别名归一、名字去掉 .png 并小写、键 = 类型:名字",
      a == {"key": "character_skin:role_1502_1001", "type": "character_skin", "name": "role_1502_1001",
            "rarity": "common", "id": 602}
      and rewards.normalize_api({"asset_name": "AccessoRy_7.PNG", "asset_type": "accessory_atlas"})["key"]
      == "accessory:accessory_7"
      and rewards.normalize_api({"asset_name": "", "asset_type": "accessory"}) is None
      and rewards.normalize_api("x") is None)
pu = rewards.normalize_popup(POPUP)
check("R3 弹窗快照规范化：图片地址拆出路径、类型/稀有度小写、有标签时 new 取标签的含义",
      pu == {"path": "accessory_atlas/abc.png", "src": POPUP["src"], "type": "accessory", "rarity": "rare",
             "new": False, "key": "img:accessory_atlas/abc.png"}
      and rewards.normalize_popup({"src": "", "label": "新角色！", "isNew": True})["new"] is True
      and rewards.normalize_popup({"src": "https://x/a.png"})["new"] is None
      and rewards.normalize_popup({}) is None and rewards.normalize_popup(None) is None)
check("R4 图片路径：去掉协议、域名、查询串，统一小写；非法地址不抛异常",
      rewards.image_path("https://CDN.example/Emote_Atlas/E1.PNG?v=3#x") == "emote_atlas/e1.png"
      and rewards.image_path("") == "" and rewards.image_path("http://[bad") == "")

# ============================ R. 名称词典 ============================
n = fake_dict()
ok = (n.display_name("accessory", "accessory_1000.png") == "阿布"
      and n.display_name("accessory_atlas", "accessory_1003") == "噼啪啪"
      and n.display_name("character_skin", "role_1102_1001.png") == "散华・经典"
      and n.display_name("character_skin", "role_1507_1007.png") == "城市午茶"
      and n.display_name("emote", "emote_1102_angry.png") == "散华・生气"
      and n.display_name("emote_atlas", "emote_angry.png") == "阿布 · 生气"
      and n.display_name("accessory", "accessory_99999") == ""
      and n.display_name("hat", "x") == "" and n.display_name("accessory", "") == ""
      and rewards.Names().display_name("accessory", "accessory_1000") == "")
check("R5 名称拼法与页面一致：直接命中 / 角色=角色名・系列名 / 配件按编号 / 表情=角色名・表情名；查不到给空串", ok)
check("R5b 词典取值的三种写法（原样 / 带 .png / 不带 .png）和占位符清洗",
      n.lookup("accessory", "1000") == "阿布" and n.lookup("emote", "angry") == "生气"
      and n.lookup("emote", "emote_angry") == "阿布 · 生气" and n.lookup("series", "9999") == ""
      and rewards._sanitize("{Cus:Ipt,12,34,PC=金} 挂件") == "金 挂件"
      and rewards._sanitize("{Cus:Ipt,x}帽子") == "帽子" and rewards._sanitize(" null ") == ""
      and rewards._sanitize("  ok  ") == "ok")


class Evaluator:
    """假连接：只回答读词典那一条求值"""

    def __init__(self, results):
        self.results, self.calls = list(results), 0

    def eval(self, expr, await_promise=False):
        self.calls += 1
        assert "dict_host.json" in expr and await_promise
        return self.results.pop(0)


cdp = Evaluator([None, {"ok": False, "error": "HTTP 404"},
                 {"ok": True, "character": {"1102": "散华", 5: "bad"}, "series": None,
                  "accessory": {"1000": 7}, "emote": "x", "web": {"a": "b"}}])
n = rewards.Names()
t0 = time.time()
n.ensure(cdp, now=t0)
first = cdp.calls == 1 and not n.ready()
n.ensure(cdp, now=t0 + 10)
same = cdp.calls == 1                                   # 一小时之内不再试
n.ensure(cdp, now=t0 + rewards.Names.RETRY_SEC + 1)
retry = cdp.calls == 2 and not n.ready() and "404" in n.last_error
n.ensure(cdp, now=t0 + 2 * rewards.Names.RETRY_SEC + 2)
done = (cdp.calls == 3 and n.ready() and n.last_error == ""
        and n.sections == {"character": {"1102": "散华"}, "series": {}, "accessory": {}, "emote": {}})
check("R6 读词典：失败后一小时内不重试、到点再试；成功后只留四个分节的字符串项", first and same and retry and done)


class EvalRaises:
    def eval(self, expr, await_promise=False):
        raise RuntimeError("connection closed")


n = rewards.Names()
n.ensure(EvalRaises())
check("R6b 读词典时连接出错：不抛异常，记下原因", not n.ready() and "connection closed" in n.last_error)

# ============================ R. 本地记录 ============================
d = fake_dict()
text, err, rec = rewards.record_opening(None, "left", api=API, popup=POPUP, ts=1700000000,
                                        history_path=HIST, registry_path=REG, dictionary=d)
check("R7 接口+弹窗都拿到：记一条开箱，物品登记表补齐名称/图片/类型/稀有度/编号，图片路径入对照表",
      err is None and rec == {"ts": 1700000000.0, "side": "left", "item": "accessory:accessory_1000", "new": False}
      and text == "阿布（配件・稀有・重复收集）")
reg = rewards.load_registry(REG)
check("R7b 登记表和对照表的内容；历史文件是一行紧凑 JSON",
      reg["items"]["accessory:accessory_1000"] == {"first": 1700000000.0, "image": POPUP["src"], "type": "accessory",
                                                  "rarity": "rare", "id": 9, "name": "阿布"}
      and reg["alias"] == {"accessory_atlas/abc.png": "accessory:accessory_1000"}
      and HIST.read_text(encoding="utf-8")
      == '{"ts":1700000000.0,"side":"left","item":"accessory:accessory_1000","new":false}\n')

EMOTE_POPUP = {"src": "https://cdn.example/emote_atlas/e1.png?v=3", "rarity": "common", "type": "emote",
               "label": "重复收集物", "isNew": False}
text, err, rec = rewards.record_opening(None, "right", popup=EMOTE_POPUP, ts=1700000100,
                                        history_path=HIST, registry_path=REG, dictionary=d)
step1 = (err is None and rec["item"] == "img:emote_atlas/e1.png"
         and text == "img:emote_atlas/e1.png（表情・普通・重复收集）")
text, err, rec = rewards.record_opening(
    None, "right", api={"asset_name": "emote_1102_happy", "asset_type": "emote", "rarity_type": "common"},
    popup=dict(EMOTE_POPUP, label="新表情！", isNew=True), ts=1700000200,
    history_path=HIST, registry_path=REG, dictionary=d)
reg = rewards.load_registry(REG)
entry = reg["items"].get("emote:emote_1102_happy")
check("R8 只看到弹窗时先按图片记成临时条目；之后拿到接口字段就把临时条目并进正式条目",
      step1 and rec["item"] == "emote:emote_1102_happy" and rec["new"] is True
      and "img:emote_atlas/e1.png" not in reg["items"]
      and reg["alias"] == {"accessory_atlas/abc.png": "accessory:accessory_1000", "emote_atlas/e1.png": "emote:emote_1102_happy"}
      and entry == {"first": 1700000100.0, "image": EMOTE_POPUP["src"], "type": "emote", "rarity": "common",
                    "name": "散华・开心"})
text, err, rec = rewards.record_opening(None, "right", popup=EMOTE_POPUP, ts=1700000300,
                                        history_path=HIST, registry_path=REG, dictionary=d)
check("R8b 之后只有弹窗、没有接口字段：靠对照表认出是同一件物品", rec["item"] == "emote:emote_1102_happy")

# ---- R8c 接口字段优先：弹窗的稀有度和接口冲突时，以接口为准 ----
regc = _tmp / "conflict.json"
regc.write_text(json.dumps({"v": 1, "items": {}, "alias": {}}), encoding="utf-8")
CONFLICT_POPUP = {"src": "https://cdn.example/accessory_atlas/z.png?v=9", "rarity": "epic",
                  "type": "emote", "label": "新配件！", "isNew": True}
rewards.record_opening(None, "left",
                       api={"asset_name": "accessory_77", "asset_type": "accessory", "rarity_type": "common"},
                       popup=CONFLICT_POPUP, ts=1700000700, history_path=HIST, registry_path=regc)
entry_c = rewards.load_registry(regc)["items"]["accessory:accessory_77"]
check("R8c 接口字段优先：新物品同时有接口和弹窗时，先落接口的稀有度和【类型】，弹窗只补空缺"
      "（串箱的旧弹窗带错稀有度/类型时盖不过接口——旧断言没查 type，实得 emote 也过得了）",
      entry_c["rarity"] == "common" and entry_c["type"] == "accessory"
      and entry_c["image"] == CONFLICT_POPUP["src"])

# ---- R8d 别名冲突不重绑：图片已指向另一件【正式】物品时，接口说它是别的也不改绑 ----
regd = _tmp / "aliaswar.json"
regd.write_text(json.dumps({"v": 1, "alias": {"accessory_atlas/z.png": "accessory:known_old"},
                            "items": {"accessory:known_old": {"type": "accessory", "rarity": "rare",
                                                              "first": 1.0}}}), encoding="utf-8")
rewards.record_opening(None, "left",
                       api={"asset_name": "accessory_88", "asset_type": "accessory", "rarity_type": "common"},
                       popup=CONFLICT_POPUP, ts=1700000800, history_path=HIST, registry_path=regd)
regd_data = rewards.load_registry(regd)
entry_88 = regd_data["items"]["accessory:accessory_88"]
check("R8d 图片别名已指向另一件正式物品：冲突不重绑（多半是串了箱的旧弹窗），"
      "这一箱按接口的键记账，且旧弹窗的任何字段都被彻底隔离——图片没挂错、类型按接口的、"
      "弹窗的 epic 稀有度也没抄进来",
      regd_data["alias"]["accessory_atlas/z.png"] == "accessory:known_old"
      and "accessory:accessory_88" in regd_data["items"]
      and "accessory:known_old" in regd_data["items"]
      and entry_88.get("image") is None and entry_88["type"] == "accessory"
      and entry_88.get("rarity") == "common")

# ---- R8e 物品表无变化不重写（dirty 标志） ----
REGE = _tmp / "fresh_items.json"
saved_save = rewards.save_registry
writes = []
rewards.save_registry = lambda reg, path=None: (writes.append(path), saved_save(reg, path))[1]
try:
    text, err, rec = rewards.record_opening(None, "left", api=API, popup=POPUP, ts=1700000900,
                                            history_path=HIST, registry_path=REGE, dictionary=d)
    first_writes = len(writes)
    text, err, rec = rewards.record_opening(None, "left", api=API, popup=POPUP, ts=1700000950,
                                            history_path=HIST, registry_path=REGE, dictionary=d)
    second_writes = len(writes) - first_writes
finally:
    rewards.save_registry = saved_save
check("R8e 物品表有新增/补全才重写：新物品的第一次落盘写一次；同一样东西再开一箱"
      "（名称/图片/稀有度都齐了）不再碰 tappo_items.json（稳定期 95% 的开箱都是这种）",
      first_writes == 1 and second_writes == 0 and err is None)
text, err, rec = rewards.record_opening(None, "left", ts=1700000400, history_path=HIST, registry_path=REG)
check("R9 接口和弹窗都没拿到：照样记下这一箱（内容为空），不出错",
      err is None and rec == {"ts": 1700000400.0, "side": "left", "item": None, "new": None} and text == "未识别")
text, err, rec = rewards.record_opening(None, "left", api=API, popup=POPUP, ts=1700000500,
                                        history_path=_tmp / "nope" / "h.jsonl", registry_path=REG, dictionary=d)
check("R10 历史文件写不了：返回出错说明，不抛异常", err and "写开箱记录失败" in err and rec is None)
text, err, rec = rewards.record_opening(None, "left", api=API, popup=POPUP, ts=1700000600,
                                        history_path=HIST, registry_path=_tmp / "nope" / "i.json", dictionary=d)
check("R10b 物品表存不上：只返回出错说明（提到登记表）；历史追加独立于登记表保存，这一箱照样记下",
      bool(err) and "登记表" in err and rec is not None and rec["item"] == "accessory:accessory_1000")

lines = rewards.load_history(HIST)
check("R11 读回历史：按时间先后；坏行、不认识的行跳过",
      [r["ts"] for r in lines] == [1700000000.0, 1700000100.0, 1700000200.0, 1700000300.0,
                                   1700000400.0, 1700000600.0, 1700000700.0, 1700000800.0,
                                   1700000900.0, 1700000950.0]
      and lines[0]["item"] == "accessory:accessory_1000")
BAD = _tmp / "bad.jsonl"
BAD.write_text('not json\n\n{"ts":3,"side":"up"}\n{"ts":1,"side":"left"}\n{"ts":2,"side":"right","item":"x"}\n',
               encoding="utf-8")
check("R11b 历史文件里有垃圾行也能读出能认的", [r["ts"] for r in rewards.load_history(BAD)] == [1, 2]
      and rewards.load_history(_tmp / "missing.jsonl") == [])
junk = _tmp / "junk.json"
junk.write_text("garbage", encoding="utf-8")
noalias = _tmp / "noalias.json"
noalias.write_text('{"v":1,"items":{}}', encoding="utf-8")
check("R12 物品表是坏文件 → 当空的用；缺对照表 → 补一个空的",
      rewards.load_registry(junk) == rewards.empty_registry()
      and rewards.load_registry(_tmp / "missing.json") == rewards.empty_registry()
      and rewards.load_registry(noalias)["alias"] == {})
rewards.save_registry(reg, junk)
check("R12b 登记表存盘后能原样读回，不留临时文件",
      rewards.load_registry(junk) == reg and not junk.with_name("junk.json.tmp").exists())


# ============================ R. 开箱接口响应的收集 ============================
class Net:
    """带 Network 域的假连接：事件排在 take_events() 里吐，响应正文按脚本给"""

    def __init__(self, events, body=None):
        self.ev, self.body, self.calls = list(events), body, []

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == "Network.getResponseBody":
            return {"body": self.body, "base64Encoded": False}
        return {}

    def take_events(self):
        out, self.ev = self.ev, []
        return out


ev = [{"method": "Network.requestWillBeSent", "params": {"requestId": "n1", "request": {"url": "http://tauri.localhost/x"}}},
      {"method": "Network.dataReceived", "params": {"requestId": "n1"}},
      {"method": "Network.requestWillBeSent", "params": {"requestId": "c1", "request": {
          "url": "https://api.example/api/frontend/chests/open", "method": "POST"}}},
      {"method": "Network.responseReceived", "params": {"requestId": "c1"}},
      "junk-not-a-dict",
      {"method": "Network.loadingFinished", "params": {"requestId": "c1"}}]
net = Net([], BODY)
cap = rewards.OpenCapture(net)
started = cap.start()
net.ev = ev                     # 事件是点击之后才来的（start 会清掉之前积压的）
got = cap.poll()
again = cap.poll()
cap.stop()
check("R13 收集开箱接口的响应：start 开 Network 域 → 事件里认出 chests/open → 落地后取回正文并解析；重复 poll 不重复取",
      started and net.calls[0][0] == "Network.enable" and got and got["asset_name"] == "role_1502_1001.png"
      and again == got
      and [m for m, _ in net.calls] == ["Network.enable", "Network.getResponseBody", "Network.disable"])
net = Net([], BODY)
cap = rewards.OpenCapture(net)
cap.start()
net.ev = ev
cap.stop()                      # 取完之前就停了：事件被清掉，之后 poll 什么都拿不到
check("R13b stop 之后再 poll 不会再取响应", cap.poll() is None and net.calls[-1][0] == "Network.disable")
net = Net([], BODY)
cap = rewards.OpenCapture(net)
cap.start()
net.ev = [{"method": "Network.requestWillBeSent", "params": {"requestId": "c2", "request": {"url": "https://x/api/frontend/chests/open"}}},
          {"method": "Network.loadingFailed", "params": {"requestId": "c2", "errorText": "net::ERR"}}]
check("R13c 请求失败了（没加载完）不去取正文", cap.poll() is None
      and all(m != "Network.getResponseBody" for m, _ in net.calls))
net = Net([], BODY)
net.call = lambda method, **p: ({"body": base64.b64encode(BODY.encode()).decode(), "base64Encoded": True}
                                if method == "Network.getResponseBody" else {})
cap = rewards.OpenCapture(net)
cap.start()
net.ev = [{"method": "Network.requestWillBeSent", "params": {"requestId": "c3", "request": {"url": "https://x/chests/open"}}},
          {"method": "Network.loadingFinished", "params": {"requestId": "c3"}}]
check("R13d base64 编码的正文也能解回来", (cap.poll() or {}).get("asset_id") == 602)


class NoNet:
    """没有 call / take_events 的连接（比如离线测试里的假连接）"""

    def eval(self, expr, await_promise=False):
        return None


cap = rewards.OpenCapture(NoNet())
cap.poll()
check("R14 连接不支持 Network 域：start 返回 False、poll 返回 None、stop 不出错，全程不抛异常",
      cap.start() is False and cap.poll() is None and cap.stop() is None and cap.enabled is False)
check("R15 read_popup：连接出错或返回不是字典时给 None",
      rewards.read_popup(NoNet()) is None and rewards.read_popup(EvalRaises()) is None)


# ============================ G. 背包快照（开箱后页面自己刷新背包的那条响应） ============================
BAG = json.dumps({"code": 0, "message": "Success", "request_id": "r-1", "data": [
    {"asset_code": "1004", "asset_id": 1094, "asset_name": "role_1606_1004.png", "asset_type": "character_skin",
     "is_collect": 0, "quantity": 2, "star_level": 1, "region_code": "", "series_name": "1004",
     "rarity": "common", "role_id": "1606"},
    {"asset_name": "accessory_1000.png", "asset_type": "accessory_atlas", "quantity": 1, "rarity": "Rare", "asset_id": 9},
    {"asset_name": "emote_1102_happy.png", "asset_type": "emote", "quantity": 3, "rarity": "Uncommon"},
    {"asset_name": "emote_none.png", "asset_type": "emote", "quantity": 0, "rarity": "common"},      # 没有的：件数是 0
    {"asset_name": "hat_1.png", "asset_type": "hat", "quantity": 2, "rarity": "common"},             # 类型不认识
    {"asset_name": "emote_b.png", "asset_type": "emote", "quantity": True},                          # 布尔不是件数
    {"asset_name": "emote_c.png", "asset_type": "emote", "quantity": -1},
    {"asset_name": "emote_d.png", "asset_type": "emote", "quantity": "2"},
    {"asset_name": 5, "asset_type": "emote", "quantity": 2},                                       # 名字不是字符串
    {"asset_name": "emote_e.png", "asset_type": "emote", "quantity": 2, "rarity": 7},                # 稀有度不是字符串
    "junk", None]})
bag_items = rewards.parse_bag_response(BAG)
check("G  解析背包列表：每件只留 键/类型/稀有度/件数，类型别名归一、稀有度统一小写；"
      "件数不大于 0 的、不是整数的、类型不认识的、不是字典的都丢掉；字段不是字符串也不崩",
      bag_items == [{"key": "character_skin:role_1606_1004", "type": "character_skin", "rarity": "common", "quantity": 2},
                    {"key": "accessory:accessory_1000", "type": "accessory", "rarity": "rare", "quantity": 1},
                    {"key": "emote:emote_1102_happy", "type": "emote", "rarity": "uncommon", "quantity": 3},
                    {"key": "emote:emote_e", "type": "emote", "rarity": None, "quantity": 2}])
check("G1b 不是这个接口的响应（data 是字典）/ data 不是列表 / 不是 JSON → None；空背包 → []",
      rewards.parse_bag_response(BODY) is None and rewards.parse_bag_response('{"data": {"a": 1}}') is None
      and rewards.parse_bag_response('{"code":10002,"message":"x","data":null}') is None
      and rewards.parse_bag_response("nope") is None and rewards.parse_bag_response(None) is None
      and rewards.parse_bag_response('{"data": []}') == [])


class NetBodies(Net):
    """每个请求各给各的正文"""

    def __init__(self, bodies):
        super().__init__([], None)
        self.bodies = bodies

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == "Network.getResponseBody":
            if params.get("requestId") not in self.bodies:
                raise RuntimeError("No resource with given identifier found")
            return {"body": self.bodies[params["requestId"]], "base64Encoded": False}
        return {}


net = NetBodies({"o1": BODY, "b1": BAG, "b2": BAG.replace('"quantity": 2', '"quantity": 4', 1)})
cap = rewards.OpenCapture(net)
cap.start()
net.ev = [
    {"method": "Network.requestWillBeSent", "params": {"requestId": "b0", "request": {
        "url": "https://x/api/frontend/bags/list", "method": "POST"}}},
    {"method": "Network.loadingFailed", "params": {"requestId": "b0"}},                         # 这一条加载失败：不取
    {"method": "Network.requestWillBeSent", "params": {"requestId": "o1", "request": {
        "url": "https://x/api/frontend/chests/open", "method": "POST"}}},
    {"method": "Network.loadingFinished", "params": {"requestId": "o1"}},
    {"method": "Network.requestWillBeSent", "params": {"requestId": "b1", "request": {
        "url": "https://x/api/frontend/bags/list", "method": "POST"}}},
    {"method": "Network.loadingFinished", "params": {"requestId": "b1"}},
    {"method": "Network.requestWillBeSent", "params": {"requestId": "n1", "request": {"url": "https://x/other/list"}}},
    {"method": "Network.loadingFinished", "params": {"requestId": "n1"}},                        # 不相关的请求：不碰
    {"method": "Network.requestWillBeSent", "params": {"requestId": "b2", "request": {
        "url": "https://x/api/frontend/bags/list", "method": "POST"}}},
    {"method": "Network.loadingFinished", "params": {"requestId": "b2"}}]
got = cap.poll()
check("G2 开箱时顺手收背包：同一条连接上 chests/open 的响应进 data、bags/list 的响应进 bag（页面会请求两次，留最后拿到的）；"
      "加载失败的不取、不相关的请求不碰、取过的不再取",
      got and got["asset_id"] == 602 and cap.bag and cap.bag[0]["quantity"] == 4 and len(cap.bag) == 4
      and [p["requestId"] for m, p in net.calls if m == "Network.getResponseBody"] == ["o1", "b1", "b2"]
      and cap.poll() is got and len([c for c in net.calls if c[0] == "Network.getResponseBody"]) == 3)
cap.stop()
net = NetBodies({"b1": BAG})
net.call = lambda method, **p: ({"body": base64.b64encode(BAG.encode("utf-8")).decode(), "base64Encoded": True}
                                if method == "Network.getResponseBody" else {})
cap = rewards.OpenCapture(net)
cap.start()
net.ev = [{"method": "Network.requestWillBeSent", "params": {"requestId": "b1", "request": {"url": "https://x/bags/list"}}},
          {"method": "Network.loadingFinished", "params": {"requestId": "b1"}}]
check("G2b base64 编码的背包正文也能解回来；没开 Network 域时 poll 不做事",
      cap.poll() is None and cap.bag == bag_items and rewards.OpenCapture(NoNet()).bag is None)

BAG_ERR = json.dumps({"code": 10002, "message": "token expired", "data": []})
check("G2c 背包接口报错（code 不是成功码，data 常是空列表）→ 当作没拿到："
      "绝不让错误响应的空列表把有效背包快照覆盖掉（成功码白名单与开箱接口一致）",
      rewards.parse_bag_response(BAG_ERR) is None
      and rewards.parse_bag_response(json.dumps({"code": 0, "data": []})) == []
      and rewards.parse_bag_response(json.dumps({"code": "success", "data": []})) == [])

BAGF = _tmp / "bag.json"
rewards.save_bag(bag_items, 1700000000.5, BAGF)
raw = BAGF.read_text(encoding="utf-8")
check("G3 存背包快照：{v, ts, items: {物品键: {type, rarity, quantity}}}，紧凑的一行 JSON，先写临时文件再替换",
      json.loads(raw) == {"v": 1, "ts": 1700000000.5, "items": {it["key"]: {k: it[k] for k in ("type", "rarity", "quantity")}
                                                               for it in bag_items}}
      and "\n" not in raw and not BAGF.with_name("bag.json.tmp").exists())
BAG_BAD = _tmp / "bag_bad.json"
BAG_BAD.write_text("{nope", encoding="utf-8")
broken = rewards.load_bag(BAG_BAD) is None
BAG_BAD.write_text('{"v":1,"items":{"emote:a":{"type":"emote","rarity":"common","quantity":1}}}', encoding="utf-8")
no_ts = rewards.load_bag(BAG_BAD) is None                 # 没有时刻
BAG_BAD.write_text(json.dumps({"v": 1, "ts": "yesterday", "items": {}}), encoding="utf-8")
check("G4 读背包快照：读回和存的一样；文件不存在 / 坏文件 / 没有 ts / ts 不是数字 → None",
      rewards.load_bag(BAGF) == {"ts": 1700000000.5, "items": json.loads(raw)["items"]}
      and rewards.load_bag(_tmp / "missing.json") is None and rewards.load_bag(_tmp / "nope" / "b.json") is None
      and broken and no_ts and rewards.load_bag(BAG_BAD) is None)
BAG_BAD.write_text(json.dumps({"v": 1, "ts": "yesterday", "items": {}}), encoding="utf-8")
BAG_BAD.write_text(json.dumps({"v": 1, "ts": 5, "items": {
    "emote:a": {"type": "emote_atlas", "rarity": "Rare", "quantity": 2},
    "emote:b": {"type": "emote", "rarity": "legendary", "quantity": 1},      # 不认识的稀有度 → 没认出
    "hat:c": {"type": "hat", "rarity": "common", "quantity": 1},             # 不认识的类型 → 丢
    "emote:d": {"type": "emote", "rarity": "common", "quantity": 0},         # 没有的 → 丢
    "emote:e": {"type": "emote", "rarity": "common", "quantity": "2"},
    "emote:f": {"type": "emote", "rarity": True, "quantity": 3},             # 稀有度不是字符串：当没认出，不崩
    "emote:g": {"type": 5, "rarity": "common", "quantity": 3},
    "emote:h": "junk"}}), encoding="utf-8")
check("G4b 读的时候顺手规范化：类型别名归一、稀有度统一小写；不认识的稀有度记成没认出，"
      "不认识的类型 / 件数不对 / 不是字典的丢掉",
      rewards.load_bag(BAG_BAD) == {"ts": 5, "items": {
          "emote:a": {"type": "emote", "rarity": "rare", "quantity": 2},
          "emote:b": {"type": "emote", "rarity": None, "quantity": 1},
          "emote:f": {"type": "emote", "rarity": None, "quantity": 3}}})
BAG_BAD.write_text('{"ts": 5, "items": []}', encoding="utf-8")
BAG_BAD2 = _tmp / "bag_deep.json"
BAG_BAD2.write_text('{"ts": 5, "items": ' + "[" * 2000 + "]" * 2000 + '}', encoding="utf-8")
check("G4c items 不是字典、嵌套得太深：都返回 None，不抛异常",
      rewards.load_bag(BAG_BAD) is None and rewards.load_bag(BAG_BAD2) is None)


# ============================ P. 汇总 ============================
NOW = datetime(2026, 12, 7, 12, 0)


def ts(day, hour=12, month=12):
    return datetime(2026, month, day, hour, 0).timestamp()


hist = [
    {"ts": ts(5, 1), "side": "left", "item": "accessory:accessory_1000", "new": True},
    {"ts": ts(5, 2), "side": "right", "item": "accessory:accessory_1000", "new": False},
    {"ts": ts(5, 3), "side": "left", "item": None, "new": None},
    {"ts": ts(6, 1), "side": "left", "item": "img:emote_atlas/e1.png", "new": False},
    {"ts": ts(7, 1), "side": "right", "item": "emote:emote_1102_happy", "new": False},
    {"ts": ts(7, 2), "side": "right", "item": "emote:emote_1102_happy", "new": False},
    {"ts": ts(1, 1, 11), "side": "left", "item": "accessory:accessory_1000", "new": False},      # 窗口之外
]
registry = {"v": 1, "items": {
    "accessory:accessory_1000": {"name": "阿布", "type": "accessory", "rarity": "rare", "image": "https://x/a.png"},
    "emote:emote_1102_happy": {"name": "散华・开心", "type": "emote", "rarity": "common"}},
    "alias": {"emote_atlas/e1.png": "emote:emote_1102_happy"}}
counts = {date(2026, 12, 5): {"left": 40, "right": 44}, date(2026, 12, 4): {"left": 47, "right": 48}}
data = report.build(hist, registry, counts, now=NOW, days=30)
cells = {c["date"]: c for c in data["per_day"]}
c5, c6, c4, c7, c1 = (cells[date(2026, 12, d)] for d in (5, 6, 4, 7, 1))
check("P1 汇总：窗口是含今天的 30 天",
      len(data["per_day"]) == 30 and data["per_day"][0]["date"] == date(2026, 11, 8) and data["today"] is c7)
check("P1b 某一天：数量取日志和记录里较大的那个；这一天开出过的物品合并计数、新增单列",
      (c5["total"], c5["left"], c5["right"], len(c5["records"])) == (84, 40, 44, 3)
      and [(i["item"]["key"], i["count"], i["new"]) for i in c5["items"]] == [("accessory:accessory_1000", 2, 1)]
      and c5["rarity"] == {"rare": 2} and c5["new"] == 1)
check("P1c 记录比日志多（日志被清过）时以记录为准；只有日志的日子算作未记录内容；窗口外的记录不算",
      c7["total"] == 2 and c1["total"] == 0 and (c4["total"], len(c4["records"])) == (95, 0)
      and c4["left"] == 47 and c4["right"] == 48)
check("P1d 只在弹窗里见过的物品（img:键）经对照表归到正式条目",
      [(i["item"]["key"], i["count"]) for i in c6["items"]] == [("emote:emote_1102_happy", 1)])
tot = data["total"]
check("P1e 合计：箱数、左右、有记录的箱数、认出内容的箱数、新增数、各稀有度箱数",
      (tot["chests"], tot["left"], tot["right"], tot["recorded"], tot["identified"], tot["new"], tot["rarity"])
      == (182, 88, 94, 6, 5, 1, {"rare": 2, "common": 3})
      and tot["first_record"] == ts(5, 1))
check("P1f 品种清单：新增的排前面；名称取登记表里的，没有就显示物品键",
      [g["item"]["key"] for g in data["items"]] == ["accessory:accessory_1000", "emote:emote_1102_happy"]
      and [g["item"]["label"] for g in data["items"]] == ["阿布", "散华・开心"]
      and data["items"][0]["count"] == 2 and data["distinct"] == 2 and len(data["timeline"]) == 6
      and data["timeline"][0]["ts"] == ts(7, 2))
bare = report.build([{"ts": ts(7, 1), "side": "left", "item": "emote:emote_x", "new": None}], {}, {}, now=NOW)
check("P1g 登记表里没有这个物品：类型从物品键里推出来，不报错",
      bare["items"][0]["item"]["info"] == {"type": "emote"} and bare["items"][0]["item"]["label"] == "emote:emote_x")

# ============================ P. 网页 ============================
evil_hist = [{"ts": ts(7, 1), "side": "left", "item": 'hat:<b>&"x', "new": True}]
evil_reg = {"v": 1, "items": {'hat:<b>&"x': {"name": '<script>alert("x")</script>', "type": "hat",
                                              "rarity": "rare", "image": 'https://x/a.png?"onerror="alert(1)'}},
            "alias": {}}
page = report.render(report.build(evil_hist, evil_reg, {}, now=NOW))
check("P2 网页里的动态内容全部转义：名称转成实体、原始的物品键不出现在页面里；"
      "图片地址还过官方白名单——不是官方图片服务器上的位图地址整个 <img> 都不输出"
      "（比只转义更严：注入串根本进不了 src 属性）",
      "<script>alert" not in page and "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in page
      and 'hat:<b>&"x' not in page and "a.png?" not in page and "onerror=" not in page
      and "<title>Tappo 开箱战报 2026-12-07</title>" in page and "<!DOCTYPE html>" in page)
page = report.render(report.build([], {}, {}, now=NOW))
check("P2b 一点数据都没有：出一张说明情况的页面，不报错", "还没有开箱记录" in page and "<table" not in page)
page = report.render(data)
balanced = True
for tag in ("div", "table", "tr", "td", "main", "svg", "ol", "li", "span", "details", "summary"):
    if len(re.findall(r"<%s[\s>]" % tag, page)) != page.count("</%s>" % tag):
        balanced = False
        break
check("P2c 正常页面：汇总卡的数字、今天的行、每日 30 行、时间线都对得上，标签全部配对",
      balanced and '<div class="num">182</div>' in page and "左 88・右 94" in page
      and page.count("<tr") == 31 + 11           # 每日 30 行 + 表头，再加爆率统计那三张表里的 11 行
      and 'tr class="today"' in page and "12-05" in page and page.count('<ol class="timeline">') == 1
      and page.count('<li><span class="t">') == 6 and "记录功能自 2026-12-05 01:00 起生效" in page
      and "当时还没有记录功能" in page and "开出 3 次" in page and '<span class="badge new">新</span>' in page)
many = [{"ts": ts(7, 0) + 60 * i, "side": "left", "item": f"emote:emote_{i:03d}", "new": i < 15}
        for i in range(15)]
page = report.render(report.build(many, {}, {}, now=NOW))
check("P2d 一天里品种太多：先列 12 种，其余折叠进「还有 N 种」",
      page.count('<span class="chip') >= 12 and "还有 3 种" in page and page.count("<details>") == 1
      and '<span class="chip new"' in page)
chart = report._chart(data["per_day"])
check("P2e 柱状图：窗口里每个日子都有柱（没开箱的日子画一条底线），悬停说明写明构成；汇总卡片写明上限 96",
      len(set(re.findall(r"<title>(\d\d-\d\d)：", chart))) == 30 and chart.count("<rect") >= 30
      and "12-04：95 箱（未记录内容 95）" in chart
      and "12-05：84 箱（稀有 2，没认出 1，未记录内容 81）" in chart
      and "上限 96 箱" in page)

# ============================ P. 爆率统计 ============================
import odds

od = data["odds"]
check("P2f 爆率统计用的是全部记录，不受 30 天窗口限制：窗口外那一箱（11-01 的稀有配件）也算进去",
      od["total"] == 6 and od["rarity"] == {"rare": 3, "common": 3} and od["unidentified"] == 1
      and data["total"]["identified"] == 5 and sorted(od["month"]) == ["2026-11", "2026-12"]
      and od["side"] == {"left": {"rare": 2, "common": 1}, "right": {"rare": 1, "common": 2}})
page = report.render(data)
sec = page[page.index("<h2>爆率统计</h2>"):page.index("<h2>收集与合成</h2>")]
check("P2g 网页里的「爆率统计」：排在每日开箱之后；写明箱数和样本还少的提醒；四种颜色各一行（箱数/占比/区间/平均多少箱出一个）",
      page.index("<h2>每日开箱</h2>") < page.index("<h2>爆率统计</h2>") < page.index("<h2>每天开了什么</h2>")
      and "基于 6 箱认出内容的开箱（另有 1 箱没认出内容，不计入）。样本还少（不到 200 箱），数字波动会很大" in sec
      and sec.count('<span class="dot"') == 4 and sec.count("<table>") == 3
      and "金（史诗）" in sec and "绿（普通）" in sec and "50.00%" in sec and "约 2.0 箱" in sec
      and "0.00% ~ 39.03%" in sec
      and '<div class="oddsbar">' in sec and "按类型" in sec and "左箱 / 右箱" in sec
      and "python tappo.py export" in sec)
check("P2h 一箱都没认出内容时这一节只给一句说明；样本够了（200 箱以上）就不再提醒样本少",
      "要等记录功能记下第一箱认出内容的开箱" in report._odds_section(odds.tally([], {}))
      and "样本还少" not in report._odds_section(odds.tally(
          [{"ts": ts(7, 1), "side": "left", "item": "accessory:accessory_1000"}] * 200, registry)))

# ============================ P. 日志计数 ============================
LOG = _tmp / "daemon.log"
LOG.write_text(
    "[2026-12-05 01:00:00] 开箱成功[left] 字元 1→0\n"
    "[2026-12-05 01:30:00] 开箱成功[right] 字元 1→0\n"
    "垃圾 开箱成功[left]\n"
    "[2026-12-05 02:00:00] 静默巡检\n"
    "[2026-12-04 23:00:00] 开箱成功[left] 字元 1→0\n"
    "[2026-12-01 23:00:00] 开箱成功[left] 字元 1→0\n", encoding="utf-8")
want = [date(2026, 12, 5), date(2026, 12, 4), date(2026, 12, 3)]
got = report.log_counts(want, LOG)
check("P3 从日志里数每天的开箱：只认「开箱成功[侧]」行、只数窗口内的日子",
      got == {date(2026, 12, 5): {"left": 1, "right": 1}, date(2026, 12, 4): {"left": 1, "right": 0}}
      and report.log_counts(want, _tmp / "none.log") == {})
TAIL = _tmp / "tail.log"
line = "[2026-12-05 00:00:00] 开箱成功[left] 字元 1→0\n"
TAIL.write_text(line * 6, encoding="utf-8")       # 文本模式：Windows 上写成 CRLF（守护的真实日志也是）
size = len((line + "\r").encode("utf-8"))          # 磁盘上一行的实际长度（含 \r\n）
saved = report.LOG_READ_LIMIT
try:
    report.LOG_READ_LIMIT = 3 * size + 5          # 只读末尾 3 行多一点：落点在第 3 行中间
    got = report.log_counts([date(2026, 12, 5)], TAIL)
    report.LOG_READ_LIMIT = 3 * size               # 正好落在行首
    got2 = report.log_counts([date(2026, 12, 5)], TAIL)
finally:
    report.LOG_READ_LIMIT = saved
check("P3b 日志太大时只读末尾：落点在行中间时半行丢掉；正好落在行首时那一整行不丢（旧代码会误丢）",
      got[date(2026, 12, 5)]["left"] == 3 and got2[date(2026, 12, 5)]["left"] == 3)

# ---- P3c 轮转后多卷一起读：旧备份 + 当前日志，历史箱数一条不丢 ----
VOL = _tmp / "vol.log"
VOL.write_text(
    "[2026-11-20 01:00:00] 开箱成功[left] 字元 1→0\n"
    "[2026-11-20 01:30:00] 开箱成功[right] 字元 1→0\n", encoding="utf-8")
VOL1 = _tmp / "vol.1.log"
VOL1.write_text("[2026-11-10 01:00:00] 开箱成功[left] 字元 1→0\n", encoding="utf-8")
want_v = [date(2026, 11, 20), date(2026, 11, 10)]
got_v = report.log_counts(want_v, VOL)
check("P3c 守护轮转出的旧卷（<名>.1.log）和当前日志按时间序一起读：两卷的日子都数得到",
      got_v == {date(2026, 11, 20): {"left": 1, "right": 1}, date(2026, 11, 10): {"left": 1, "right": 0}}
      and report.log_volumes(VOL) == [VOL1, VOL] and report.log_volumes(_tmp / "none.log") == [])

# ---- P4d 原子写用唯一临时文件：写完不留任何 .tmp，两次生成的临时路径必不同 ----
gen2 = _tmp / "gen2.html"
_tmp_names = []
_saved_replace = rewards.os.replace
rewards.os.replace = lambda a, b: (_tmp_names.append(Path(a).name), _saved_replace(a, b))[1]
try:
    report.generate(gen2, now=NOW, history=hist, registry=registry, log_file=_tmp / "none.log")
    report.generate(gen2, now=NOW, history=hist, registry=registry, log_file=_tmp / "none.log")
finally:
    rewards.os.replace = _saved_replace
check("P4d generate 原子写：写完不留任何 .tmp 残骸；两次生成各用各的临时文件"
      "（pid+随机后缀，路径必不同——并发/中断都不留半个文件）",
      gen2.is_file() and not list(_tmp.glob("gen2.html*.tmp")) and not list(_tmp.glob("*.tmp"))
      and len(_tmp_names) == 2 and len(set(_tmp_names)) == 2
      and all(n.startswith("gen2.html.") and n.endswith(".tmp") for n in _tmp_names))

# ---- P5 tappo.tail_lines：二进制安全倒读 ----
TL = _tmp / "tl.log"
# 多字节汉字跨块边界 + 行数超过一块（chunk 默认 64KiB，这里传小块验证倍增）
rows = [f"[2026-12-0{1 + i % 9} 00:00:0{i % 10}] 第{i}行・汉字内容-padding-padding-padding\n" for i in range(50)]
TL.write_text("".join(rows), encoding="utf-8")
all_lines = [r.rstrip("\n") for r in rows]
last7 = cli.tail_lines(TL, 7, chunk=128)
first1 = cli.tail_lines(TL, 1, chunk=128)
check("P5 tail_lines：从文件末尾倒读最后 n 行，内容一字不差（UTF-8 多字节不因块边界截断，"
      "块不够会倍增大 n 不受单块限制），n=1 只回最后一行；n<=0 与【文件不存在】都安全返回空"
      "（无日志时 status 不崩）",
      last7 == all_lines[-7:] and first1 == [all_lines[-1]]
      and cli.tail_lines(TL, 0) == [] and cli.tail_lines(TL, -3) == []
      and cli.tail_lines(_tmp / "missing.log", 3) == [])

# ---- P5c tail_lines 的 eof 偏移：log -f 从尾部打印结束的地方继续，不漏打印期间追加的行 ----
info_off = {}
cli.tail_lines(TL, 3, offset_out=info_off)
followed = []
with open(TL, encoding="utf-8", errors="replace") as f:
    f.seek(info_off.get("eof", 0))          # cmd_log -f 的续读就是这么接的
    TL.write_text("".join(rows) + "[2026-12-09 00:00:09] 打印期间追加的一行\n", encoding="utf-8")
    for _ in range(3):
        line = f.readline()
        if line:
            followed.append(line.rstrip("\r\n"))
        else:
            break
check("P5c offset_out 记下尾部读取时的 EOF：log -f 用同一视角续读，"
      "打印尾部期间追加的行一条不漏", followed == ["[2026-12-09 00:00:09] 打印期间追加的一行"])
TL2 = _tmp / "tl2.log"
TL2.write_bytes(("第一行完整保留\r\n" + "第二行・内容\r\n" + "最后一行\r\n").encode("utf-8"))
check("P5b tail_lines 倒读会走到文件头：第一行完整保留（不是从中间截断的半行）；"
      "CRLF 日志的 \\r 一并当行尾、不混进内容",
      cli.tail_lines(TL2, 10, chunk=5) == ["第一行完整保留", "第二行・内容", "最后一行"]
      and cli.tail_lines(TL2, 2, chunk=5) == ["第二行・内容", "最后一行"])

# ============================ P. 生成文件 ============================
out = _tmp / "sub" / "r.html"
check("P4 战报文件不存在时 refresh_if_exists 不凭空创建", report.refresh_if_exists(out) is False and not out.exists())
out.parent.mkdir()
out.write_text("old", encoding="utf-8")
check("P4b 文件已存在时刷新它", report.refresh_if_exists(out) is True and "<h1>" in out.read_text(encoding="utf-8"))
path, data2 = report.generate(_tmp / "g.html", now=NOW, history=hist, registry=registry, log_file=_tmp / "none.log",
                              bag_file=_tmp / "none.json")      # 快照文件也指向临时目录：真实的 tappo_bag.json 存不存在都不影响
check("P4c generate：写到指定位置，先写临时文件再替换，不留 .tmp",
      path == _tmp / "g.html" and path.exists() and data2["total"]["chests"] == 6
      and not (_tmp / "g.html.tmp").exists() and data2["bag"] is None)        # 没有快照文件：这一栏空着

# ============================ B. 收集与合成（背包快照） ============================
BAG_TS = ts(7, 9)
bag = {"ts": BAG_TS, "items": {
    "character_skin:role_1606_1004": {"type": "character_skin", "rarity": "common", "quantity": 2},
    "character_skin:role_1607_1005": {"type": "character_skin", "rarity": "rare", "quantity": 1},
    "accessory:accessory_1000": {"type": "accessory", "rarity": "rare", "quantity": 1},
    "accessory:accessory_1001": {"type": "accessory", "rarity": "common", "quantity": 13},
    "emote:emote_1102_happy": {"type": "emote", "rarity": "uncommon", "quantity": 5},
    "emote:emote_1102_angry": {"type": "emote", "rarity": "common", "quantity": 1},
    "emote:emote_x": {"type": "emote", "rarity": "common", "quantity": 11},
    "emote:emote_y": {"type": "emote", "rarity": None, "quantity": 2}}}          # 稀有度没认出
s = report.bag_summary(bag)
zero = {"kinds": 0, "copies": 0, "spare": 0}
check("B  背包小计：种数 / 件数 / 多出来的件数（每件留 1 件）；按类型、按稀有度各一份；"
      "可当材料的按（类型, 稀有度）归堆，稀有度没认出的不算材料",
      s["total"] == {"kinds": 8, "copies": 36, "spare": 28}
      and s["by_type"]["character_skin"] == {"kinds": 2, "copies": 3, "spare": 1, "rarity": {"common": 1, "rare": 1}}
      and s["by_type"]["accessory"] == {"kinds": 2, "copies": 14, "spare": 12, "rarity": {"rare": 1, "common": 1}}
      and s["by_type"]["emote"] == {"kinds": 4, "copies": 19, "spare": 15, "rarity": {"uncommon": 1, "common": 2, None: 1}}
      and s["by_rarity"]["common"] == {"kinds": 4, "copies": 27, "spare": 23}
      and s["by_rarity"]["rare"] == {"kinds": 2, "copies": 2, "spare": 0}
      and s["by_rarity"]["uncommon"] == {"kinds": 1, "copies": 5, "spare": 4} and s["by_rarity"]["epic"] == zero
      and s["unknown"] == {"kinds": 1, "copies": 2, "spare": 1}
      and s["groups"] == {("character_skin", "common"): 1, ("accessory", "common"): 12,
                          ("emote", "uncommon"): 4, ("emote", "common"): 10}
      and report.bag_summary(None)["total"] == zero and report.bag_summary({"items": {}})["groups"] == {}
      and report.bag_summary({"items": {"hat:x": {"type": "hat", "rarity": "common", "quantity": 9}}})["total"]
      == {"kinds": 1, "copies": 9, "spare": 8})
check("B1b 合成次数的说法：够 N 次就说 N 次，离下一次还差几件也带上；不够一次就说还差几件",
      [report._craft_text(n, need) for n, need in
       ((20, 10), (23, 10), (4, 5), (0, 5), (12, 10), (12, 5), (10, 10), (1, 10))]
      == ["2 次", "2 次（再攒 7 件多 1 次）", "还差 1 件", "还差 5 件", "1 次（再攒 8 件多 1 次）", "2 次（再攒 3 件多 1 次）",
          "1 次", "还差 9 件"])
ROW = '<tr><td class="n">{}</td><td class="n">{}</td><td class="n">{}</td><td class="n">{}</td><td class="n">{}</td>' \
      '<td class="n">{}</td><td class="n">{}</td><td class="n">{}</td><td class="n">{}</td></tr>'
sec = report._bag_section(bag)
check("B2 网页里的「收集与合成」：快照时刻、已收集多少种多少件、多出来多少件、最多能升阶 / 平阶几次；"
      "收集进度表按类型 + 合计，再按 金 / 紫 / 蓝 / 绿 / 未识别 拆种数",
      "背包快照：12-07 09:00 取自页面自己刷新的背包列表" in sec
      and "已收集 <b>8</b> 种，共 <b>36</b> 件" in sec and "多出来的 <b>28</b> 件" in sec
      and "升阶 <b>2</b> 次、平阶 <b>4</b> 次" in sec and sec.count("<table>") == 2
      and ROW.format("角色", 2, 3, 1, "", 1, "", 1, "") in sec and ROW.format("配件", 2, 14, 12, "", 1, "", 1, "") in sec
      and ROW.format("表情", 4, 19, 15, "", "", 1, 2, 1) in sec and ROW.format("合计", 8, 36, 28, "", 2, 1, 4, 1) in sec
      and "已收集（种）" in sec and "多出来（件）" in sec and "tappo_bag.json" not in sec)
CRAFT = ('<tr><td class="n">{}</td><td class="n"><span class="dot" style="background:var(--{})"></span>{}</td>'
         '<td class="n">{}</td><td class="n">{}</td><td class="n">{}</td></tr>')
check("B3 合成表：按（类型, 稀有度）列出可用材料，升阶（每 10 件）、平阶（每 5 件）各能合成几次，最后合计；"
      "写明规则、两者用的是同一批材料、最高一档不能升阶",
      CRAFT.format("角色", "common", "绿（普通）", 1, "还差 9 件", "还差 4 件") in sec
      and CRAFT.format("配件", "common", "绿（普通）", 12, "1 次（再攒 8 件多 1 次）", "2 次（再攒 3 件多 1 次）") in sec
      and CRAFT.format("表情", "uncommon", "蓝（精良）", 4, "还差 6 件", "还差 1 件") in sec
      and CRAFT.format("表情", "common", "绿（普通）", 10, "1 次", "2 次") in sec
      and '<tr><td class="n">合计</td><td></td><td class="n">28</td><td class="n">2 次</td><td class="n">4 次</td></tr>' in sec
      and sec.count('<td class="n"><span class="dot"') == 4 and "可用材料" in sec
      and "每 10 件随机合成 1 件高一档的（升阶），每 5 件随机合成 1 件同档的（平阶）" in sec
      and "次数不能相加" in sec and "稀有度最高的一档不能升阶" in sec)
one = {"ts": BAG_TS, "items": {"emote:emote_1102_angry": bag["items"]["emote:emote_1102_angry"]}}
check("B3b 每种只有一件、没有多出来的：说明暂时合成不了，次数都是 0；快照时刻离谱就写「时刻未知」",
      "还没有多出来的收集物，暂时合成不了。" in report._bag_section(one)
      and "升阶 <b>0</b> 次、平阶 <b>0</b> 次" in report._bag_section(one)
      and "时刻未知" in report._bag_section(dict(bag, ts=10 ** 40))
      and "时刻未知" in report._bag_section(dict(bag, ts=None)))
check("B4 没有快照（还没开过箱 / 文件读不了）：这一栏只给一句说明和让它出现的办法，没有表格",
      report._bag_section(None).startswith('<div class="panel empty">还没有背包快照。')
      and "python tappo.py restart" in report._bag_section(None)
      and report._bag_section({"ts": 1, "items": {}}) == report._bag_section(None)
      and "<tr" not in report._bag_section(None) and "<table" not in report._bag_section(None))
page_bag = report.render(dict(data, bag=bag))
check("B5 整页：「收集与合成」排在「爆率统计」之后、「每天开了什么」之前；比没有快照时多 11 行"
      "（收集进度 3 个类型 + 合计 + 表头，合成 4 行 + 合计 + 表头），标签照样全部配对",
      page_bag.index("<h2>爆率统计</h2>") < page_bag.index("<h2>收集与合成</h2>") < page_bag.index("<h2>每天开了什么</h2>")
      and page_bag.count("<tr") == 31 + 11 + 11
      and all(len(re.findall(r"<%s[\s>]" % tag, page_bag)) == page_bag.count("</%s>" % tag)
              for tag in ("div", "table", "tr", "td", "th", "span", "main", "b")))
path, data3 = report.generate(_tmp / "b.html", now=NOW, history=hist, registry=registry,
                              log_file=_tmp / "none.log", bag_file=BAGF)
check("B6 generate 读指定的快照文件：这一栏有内容（G 里存的那份：4 种 8 件）；文件不存在就是空的",
      data3["bag"] == rewards.load_bag(BAGF) and "已收集 <b>4</b> 种，共 <b>8</b> 件" in path.read_text(encoding="utf-8")
      and report.generate(_tmp / "b2.html", now=NOW, history=hist, registry=registry,
                          log_file=_tmp / "none.log", bag_file=_tmp / "missing.json")[1]["bag"] is None)

after_files = listing()
check("P5 整个测试没有在项目目录里新增或改动任何文件（记录、物品表、战报都只写临时目录）",
      after_files == before_files)

failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} 通过" + (f"，失败: {failed}" if failed else ""))
import shutil
shutil.rmtree(_tmp, ignore_errors=True)
sys.exit(1 if failed else 0)
