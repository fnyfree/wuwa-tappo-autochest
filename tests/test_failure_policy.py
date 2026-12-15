# -*- coding: utf-8 -*-
"""离线回归测试：守护对各类"点击失败"的处理，以及配置、单实例锁、拉起失败的处理。
不连真实应用——用脚本化的 FakeCDP 重放场景（掉登录、重新登录、网络超时、连接异常、入账停滞）。
用法：python tests/test_failure_policy.py"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):   # 默认 GBK 控制台/管道打不出「・」(U+30FB) 会崩，统一按 UTF-8 容错输出
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import cdp as cdp_mod
import odds
import tappo_autochest as t

# 测试期间日志/基线文件写到临时目录，绝不碰真实的 tappo_autochest.log / watch_state.json
_tmp = Path(tempfile.mkdtemp(prefix="tappo_test_"))
t.LOG_FILE = _tmp / "test.log"
t.WATCH_STATE_FILE = _tmp / "watch.json"
time.sleep = lambda s: None          # 加速：开箱核对循环里的等待
t.FARM_ENABLE = False                # 这些用例不涉及攒字元
_REAL_LAUNCH = t.launch_app          # T14 会把它换成假的，T17 要用回真的
import report
import rewards
rewards.HISTORY_FILE = _tmp / "history.jsonl"     # 开箱记录、物品表、战报网页同样只写临时目录
rewards.ITEMS_FILE = _tmp / "items.json"
rewards.BAG_FILE = _tmp / "bag.json"
report.REPORT_FILE = _tmp / "report.html"


class FakeCDP:
    """按表达式内容分派：读状态 / 查按钮 / 点击。页面行为由 on_click(side) 脚本决定"""

    def __init__(self):
        self.state = dict(loggedIn=True, balance=2000, total=10000, local=0,
                          leftReadyAt=1, rightReadyAt=1)
        self.buttons = []
        self.on_click = lambda side: None
        self.clicks = []

    def drain(self, timeout=0.0):
        """桩：真 CDP 的 drain 把 socket 里迟到的消息读进事件缓冲；这里没有 socket，空操作"""
        return None

    def eval(self, expr, await_promise=False):
        if "btn.click()" in expr:
            side = "left" if "--left" in expr else "right"
            if not any(b["side"] == side and not b.get("disabled") for b in self.buttons):
                return "no-button"
            self.clicks.append(side)
            self.on_click(side)
            return "clicked"
        if "loggedIn" in expr:
            return dict(self.state)
        if "reward-anchor--' + side" in expr:
            return [dict(b) for b in self.buttons]
        return None


class FakeCDPError(FakeCDP):
    def eval(self, expr, await_promise=False):
        if "btn.click()" in expr:
            raise RuntimeError("websockets raise WebSocketConnectionClosedException")
        return super().eval(expr, await_promise)


def btn(side):
    return {"side": side, "disabled": False, "busy": False, "cls": "reward-btn"}


def fresh(side="left", balance=2000):
    cdp = FakeCDP()
    cdp.state["balance"] = balance
    cdp.buttons = [btn(side)]
    t.cycle._logged_out_streak = 0
    t.cycle._was_logged_out = False
    return cdp


def run(cdp, bo=None, farmer=None):
    return t.cycle(cdp, backoff=bo, farmer=farmer, watch=True, loop_t0=time.time())


def ok_open(cdp):
    """点击即开成：扣 1000、按钮消失"""
    def _click(side):
        cdp.state["balance"] -= 1000
        cdp.state[side + "ReadyAt"] = time.time() * 1000
        cdp.buttons.clear()
    cdp.on_click = _click


results = []


def check(name, cond):
    results.append((name, bool(cond)))
    print(("PASS  " if cond else "FAIL  ") + name)


# ---- T1 复现 2026-11-23 20:29：点箱那一下令牌过期 → 掉登录，不得退避 ----
cdp = fresh(); bo = t.Backoff()
cdp.on_click = lambda side: cdp.state.__setitem__("loggedIn", False)
check("T1 掉登录导致的失败不产生退避", run(cdp, bo) is False and not bo.until)

# ---- T2 掉登录 → 用户重新登录 → 同一轮立刻开箱，残留退避被清空 ----
cdp = fresh(); bo = t.Backoff()
bo.record_failure("left"); bo.record_failure("left")       # 掉登录前残留的退避
t.cycle._was_logged_out = True                              # 之前判定过掉登录
ok_open(cdp)
opened = run(cdp, bo)
check("T2 重新登录后立刻开箱、清空退避",
      opened is True and cdp.clicks == ["left"] and not bo.until and not t.cycle._was_logged_out)

# ---- T3 完整重放：点箱→掉登录→(用户扫码重登)→开箱 ----
cdp = fresh(); bo = t.Backoff(); farmer = t.Farmer()
cdp.on_click = lambda side: cdp.state.__setitem__("loggedIn", False)
run(cdp, bo, farmer)                                        # 20:29:45 那一下
for _ in range(3):                                          # 连续 3 轮读不到登录态
    run(cdp, bo, farmer)
was_out = t.cycle._was_logged_out
cdp.state["loggedIn"] = True                                # 用户重新登录
ok_open(cdp)
opened = run(cdp, bo, farmer)
check("T3 完整场景：重登后第一轮就开出（旧代码要等退避到期）",
      was_out and opened is True and len(cdp.clicks) == 2)

# ---- T4 用户很快重登（不满 3 轮）同样立刻恢复 ----
cdp = fresh(); bo = t.Backoff()
cdp.on_click = lambda side: cdp.state.__setitem__("loggedIn", False)
run(cdp, bo)
cdp.state["loggedIn"] = True
ok_open(cdp)
check("T4 快速重登也立刻恢复", run(cdp, bo) is True and len(cdp.clicks) == 2)

# ---- T5 网络超时（点了没反应）：阶梯退避 60→180→600 ----
cdp = fresh(); bo = t.Backoff()
waits = []
for _ in range(3):
    run(cdp, bo)
    waits.append(bo.until["left"] - time.time())
    bo.until["left"] = 0                                   # 模拟退避到期
check("T5 网络超时按阶梯退避 60/180/600 秒（原来一律 600）",
      [round(w) for w in waits] == [60, 180, 600] and len(cdp.clicks) == 9)

# ---- T6 退避期间不重复点击 ----
cdp = fresh(); bo = t.Backoff()
bo.record_failure("left")
run(cdp, bo)
check("T6 退避期间不点击", cdp.clicks == [])

# ---- T7 开箱成功后回到第一级；30 分钟没再失败也回到第一级 ----
bo = t.Backoff()
bo.record_failure("left"); bo.record_failure("left")
bo.record_success("left")
w = bo.record_failure("left")
bo.record_failure("left"); bo.record_failure("left")
bo.last_fail["left"] = time.time() - t.BACKOFF_RESET_SEC - 1
w2 = bo.record_failure("left")
check("T7 退避级别会在成功后/久未失败后复位", w == 60 and w2 == 60)

# ---- T8 调试连接异常：不退避 ----
cdp = FakeCDPError(); cdp.buttons = [btn("left")]
t.cycle._logged_out_streak = 0
bo = t.Backoff()
run(cdp, bo)
check("T8 连接异常不产生退避", not bo.until)

# ---- T9 入账停滞检测：停掉后能靠 observe 恢复（旧代码永远恢复不了）----
f = t.Farmer()
st = {"total": 1000, "local": 0, "balance": 1000}
for _ in range(10):
    f.supervise(st, 45)                                    # 攒 450 次总数不动 → 停
stopped = bool(f.disabled_reason) and f.want_farm(st) is False
f.observe({"total": 1000})
still = bool(f.disabled_reason)
f.observe({"total": 1200})
check("T9 停滞后服务端总数一恢复增长就重新启用", stopped and still and not f.disabled_reason)

# ---- T10 重新登录会重置入账监督 ----
f = t.Farmer()
for _ in range(10):
    f.supervise({"total": 1000}, 45)
f.reset_supervision()
check("T10 重登后解除停滞并作废旧基线",
      not f.disabled_reason and f.last_total is None and f.farmed_since_move == 0)

# ---- T11 正常开箱仍然正常（回归）----
cdp = fresh(side="right"); bo = t.Backoff()
ok_open(cdp)
check("T11 正常开箱不受影响", run(cdp, bo) is True and not bo.until)

# ---- T12 端口上挂着安装器页面时不能当成宠物页面（2026-12-01 v1.0.6 更新：误报 40 分钟掉登录）----
UPD = {"type": "page", "url": "http://tauri.localhost/index.html#/update", "webSocketDebuggerUrl": "ws://upd", "id": "upd"}
INS = {"type": "page", "url": "http://tauri.localhost/index.html#/installer", "webSocketDebuggerUrl": "ws://ins", "id": "ins"}
PET = {"type": "page", "url": "http://tauri.localhost/#/", "webSocketDebuggerUrl": "ws://pet", "id": "pet"}
cdp_mod.get_targets = lambda: [UPD, INS, PET]
with_pet = cdp_mod.find_pet_ws()
cdp_mod.get_targets = lambda: [INS]
only_installer = cdp_mod.find_pet_ws()
check("T12 有宠物页取宠物页；端口上只有安装器页时不算连上（旧代码会连到安装器页）",
      with_pet == ("ws://pet", "pet") and only_installer == (None, None))

# ---- T13 读安装器日志：装不上时给出真实原因和出路，装完了不多嘴 ----
t.INSTALLER_LOG = _tmp / "installer.log"
t.INSTALLER_LOG.write_text(
    "SystemTime { intervals: 1 } installer shell process started\n"
    "SystemTime { intervals: 2 } status phase=preparing percent=5 message=正在准备安装\n"
    "SystemTime { intervals: 3 } target executable is not replaceable: 拒绝访问\n"
    "SystemTime { intervals: 4 } status phase=failed percent=0 message=INSTALL_FILE_REPLACE_FAILED\n",
    encoding="utf-8")
st, hint = t.installer_status(), t.installer_hint()
t.INSTALLER_LOG.write_text("SystemTime { intervals: 9 } status phase=completed percent=100 message=安装完成\n",
                           encoding="utf-8")
check("T13 安装器失败时提示用「更新Tappo.bat」，已装完时不提示",
      st == ("failed", "INSTALL_FILE_REPLACE_FAILED") and "更新Tappo.bat" in hint
      and t.installer_status() == ("completed", "安装完成") and t.installer_hint() == "")

# ---- T14 更新期让路：有安装器在干活不抢启动；只剩卡死的旧安装器时先清理再拉起 ----
def _no_cdp():
    raise RuntimeError("找不到宠物页面目标")


calls = []
t.CDP = _no_cdp
t.app_running = lambda: False
t.launch_app = lambda: calls.append("launch")
t.close_stale_installer = lambda: calls.append("close")
t.installer_running = lambda: True
yielding = t.connect_with_retry()
t.installer_running = lambda: False
after = t.connect_with_retry()
check("T14 安装器在跑时让路、不拉起应用；安装器已停摆则先关掉它再拉起",
      yielding is None and after is None and calls == ["close", "launch"])

# ---- T15 config.json：没有文件=默认值；合法项生效；任何不合法/不认识的项整体拒绝、一项不改 ----
cfg = _tmp / "config.json"
t.CONFIG_FILE = cfg
t.FARM_ENABLE, t.FARM_TOP_UP_TO = True, 2000
check("T15a 没有 config.json：什么都不改", t.read_config() == ({}, None))
cfg.write_text('{"farm_enable": false, "farm_top_up_to": 3000}', encoding="utf-8")
check("T15b 合法配置被识别", t.read_config() == ({"FARM_ENABLE": False, "FARM_TOP_UP_TO": 3000}, None))
err = t.load_config()
applied = t.FARM_ENABLE is False and t.FARM_TOP_UP_TO == 3000
t.FARM_ENABLE, t.FARM_TOP_UP_TO = True, 2000
check("T15c load_config 把合法配置应用到常量上", err is None and applied)
rejected = True
for text in ('{"farm_enabel": false}',                 # 键名打错
             '{"farm_max_per_day": true}',             # 布尔写给了整数项
             '{"farm_enable": 0}',                     # 整数写给了布尔项
             '{"farm_chunk_sec": 10}',                 # 低于下限（供给会跟不上）
             '{"farm_top_up_to": 3000, "typo": 1}',    # 混进不认识的项：整个拒绝
             '[1, 2]', '{"farm_enable": false,'):
    cfg.write_text(text, encoding="utf-8")
    changes, err = t.read_config()
    rejected = rejected and changes is None and bool(err)
    if text.startswith('{"farm_top_up_to"'):
        unchanged = t.FARM_TOP_UP_TO == 2000
check("T15d 不合法/不认识的配置整体拒绝，并说明原因（想关攒字元却写错键名时绝不能带着默认值继续跑）",
      rejected and unchanged)
cfg.write_bytes(b'\xef\xbb\xbf{"farm_enable": false}')
check("T15e 记事本存出来的 UTF-8 带 BOM 也能读", t.read_config() == ({"FARM_ENABLE": False}, None))
cfg.write_text('{"follow_pet_exit": false}', encoding="utf-8")
valid_follow = t.read_config() == ({"FOLLOW_EXIT": False}, None)
cfg.write_text('{"follow_pet_exit": "no"}', encoding="utf-8")
check("T15f follow_pet_exit 只接受 true / false（字符串 'no' 被拒），校验不改常量",
      valid_follow and bool(t.read_config()[1]) and t.FOLLOW_EXIT is True)
t.FARM_ENABLE = False

# ---- T16 单实例锁：命名互斥体，进程怎么死内核都会回收 ----
t.MUTEX_NAME = f"Local\\TappoAutoChestTest-{os.getpid()}-{int(time.time())}"   # 测试专用名字
t.acquire_single_instance(0)
second = t.acquire_single_instance(0)
t.release_single_instance()
check("T16a 拿到锁后同进程再要一次要不到；放掉之后又能拿到",
      second is False and t.acquire_single_instance(0) is True)
t.release_single_instance()
holder = subprocess.Popen(
    [sys.executable, "-c",
     "import ctypes, sys, time\n"
     "k = ctypes.WinDLL('kernel32')\n"
     "k.CreateMutexW.restype = ctypes.c_void_p\n"
     f"h = k.CreateMutexW(None, 0, {t.MUTEX_NAME!r})\n"
     "print('held', flush=True)\n"
     "time.sleep(30)\n"],
    stdout=subprocess.PIPE)
holder.stdout.readline()                                   # 等另一个进程把锁拿住
busy = t.acquire_single_instance(0)
holder.kill()
holder.wait()
check("T16b 另一个进程占着锁时要不到；持锁进程被杀后锁自动释放（没有残留锁这回事）",
      busy is False and t.acquire_single_instance(0) is True)
t.release_single_instance()

# ---- T17 拉起脚本失败时（没装 Tappo / 兼容性标志没设置）把原因写进日志 ----
logged = []
_real_log, _real_run = t.log, t.subprocess.run
t.log = logged.append


class _FailedRun:
    returncode = 2
    stdout = (b"[FAILED] The RUNASINVOKER compatibility flag is not set for WuwaTappo.exe.\r\n"
              b"         Fix: run  python tappo.py install\r\n")
    stderr = b""


t.subprocess.run = lambda *a, **k: _FailedRun()
try:
    _REAL_LAUNCH()
finally:
    t.subprocess.run, t.log = _real_run, _real_log
text = "\n".join(logged)
check("T17 启动脚本报错时，退出码和它给出的原因都进日志（以前只留一句「进程存在: False」）",
      "退出码 2" in text and "RUNASINVOKER" in text and "tappo.py install" in text)
check("T18 拉起脚本在 scripts/ 下，且是纯 ASCII（PowerShell 5.1 按 GBK 解析无 BOM 的 .ps1）",
      t.LAUNCHER.is_file() and all(b < 128 for b in t.LAUNCHER.read_bytes()))

# ---- T19 开箱成功日志里的可再开时间：按本地冷却算（页面里的 *_treasure_chest 不随开箱刷新）----
cdp = fresh(); ok_open(cdp)
opened, detail, reason = t.open_one(cdp, "left")
expect = f"约 {datetime.fromtimestamp(time.time() + t.CHEST_COOLDOWN_SEC):%H:%M} 后可再开"
check("T19 开箱成功日志：可再开时间 = 现在 + 30 分钟，不再引用页面的旧字段",
      opened and reason == "ok" and expect in detail and "下次就绪" not in detail
      and "字元 2000→1000" in detail)

# ---- T20 关掉 Tappo 后跟随退出：这个判断必须排在"拉起"之前 ----
# （旧代码把它排在拉起之后，从来没生效过：桌宠关掉 30 秒就被拉回来）
calls = []
t.app_running = lambda: False
t.installer_running = lambda: False
t.launch_app = lambda: calls.append("launch")
t.close_stale_installer = lambda: None
t.FOLLOW_EXIT = True
t.should_follow_exit.ever_connected = False                # 开机自启：还没连上过，该拉起
first = t.connect_with_retry()
t.should_follow_exit.ever_connected = True                 # 连上过，而且不是我们自己刚关的
t.connect_with_retry._our_action_ts = time.time() - 1000
closed = t.connect_with_retry()
t.FOLLOW_EXIT = False                                      # 配置里关掉这个行为：照旧拉起
t.connect_with_retry()
t.FOLLOW_EXIT = True
t.connect_with_retry._our_action_ts = time.time()          # 是我们自己刚关/刚拉起的：照旧拉起
t.connect_with_retry()
check("T20 用户关掉 Tappo 后不拉起（交给 main 跟随退出）；没连上过、自己刚关的、或配置关闭时才拉起",
      first is None and closed is None and calls == ["launch", "launch", "launch"])

# ---- T21 跟随退出要连续 3 轮确认应用不在（约 90 秒）；应用还在时不计数 ----
t.connect_with_retry._our_action_ts = time.time() - 1000
t.should_follow_exit.streak = 0
t.app_running = lambda: False
gone = [t.should_follow_exit() for _ in range(3)]
t.should_follow_exit.streak = 0
t.app_running = lambda: True
still = [t.should_follow_exit() for _ in range(5)]
check("T21 连续 3 轮应用都不在才判定跟随退出；应用还在时一轮都不计", gone == [False, False, True] and not any(still))

# ---- T22 开箱成功后记一条开箱记录。什么都没收集到时记成"未识别"，开箱本身不受影响 ----
cdp = fresh(); ok_open(cdp)
opened, detail, reason = t.open_one(cdp, "left")
rec = rewards.load_history()[-1]
check("T22 开箱成功 → 追加一条开箱记录（没收集到奖励就是空内容），日志里写明「奖励：未识别」",
      opened and reason == "ok" and "奖励：未识别" in detail and rec["side"] == "left" and rec["item"] is None
      and abs(rec["ts"] - t.open_one.last_open["left"]) < 1)


class FakeCDPReward(FakeCDP):
    """会弹奖励弹窗、并且带着 Network 域的假连接：走一遍开箱记录的完整链路。
    弹窗只在点击之后出现（点击前页面干净）：点击前 read_popup 拿到 None、stale 弹窗为空，
    点击后才回真正的弹窗；popup_reads 只数弹窗出现之后的读取"""

    def __init__(self, popup, body):
        super().__init__()
        self.popup, self.body, self.calls, self.pending, self.popup_reads = popup, body, [], [], 0
        self.popup_live = False                             # 点击后弹窗才出现

    def eval(self, expr, await_promise=False):
        if "chest-reward-popup" in expr:
            if self.popup_live:
                self.popup_reads += 1
                return self.popup
            return None
        res = super().eval(expr, await_promise)
        if "btn.click()" in expr and res == "clicked":       # 点击之后页面自己发出开箱请求、弹窗弹出
            self.popup_live = True
            self.pending = [
                {"method": "Network.requestWillBeSent", "params": {"requestId": "c1", "request": {
                    "url": "https://api.example/api/frontend/chests/open"}}},
                {"method": "Network.loadingFinished", "params": {"requestId": "c1"}}]
        return res

    def call(self, method, **params):
        self.calls.append(method)
        if method == "Network.getResponseBody":
            return {"body": self.body, "base64Encoded": False}
        return {}

    def take_events(self):
        out, self.pending = self.pending, []
        return out


def fresh_reward(popup, body, side="left"):
    """带奖励的假连接 + 一侧就绪的宝箱"""
    cdp = FakeCDPReward(popup, body)
    cdp.buttons = [btn(side)]
    ok_open(cdp)
    return cdp


BODY = json.dumps({"code": 0, "message": "Success", "request_id": "req-1", "data": {
    "asset_id": 602, "asset_name": "role_1502_1001.png", "asset_type": "character_skin", "click_consume": 1000,
    "left_next_time": 1796619171879, "rarity_type": "common", "right_next_time": 1796617966392}})
POPUP = {"src": "https://cdn.example/character_atlas/abc.png?v=1", "rarity": "common", "type": "character_skin",
         "label": "重复收集物", "isNew": False}
rewards.names().sections = {"character": {"1502": "漂泊者（女）"}, "series": {"1001": "经典"},
                            "accessory": {}, "emote": {}}       # 预置词典：测试里不去读页面
cdp = fresh_reward(POPUP, BODY)
opened, detail, reason = t.open_one(cdp, "left")
rec = rewards.load_history()[-1]
entry = rewards.load_registry()["items"].get("character_skin:role_1502_1001") or {}
check("T23 接口响应和弹窗都拿到：记录里有物品和「重复」，登记表里有中文名/图片/类型/稀有度，日志写出中文名",
      opened and reason == "ok" and rec["item"] == "character_skin:role_1502_1001" and rec["new"] is False
      and entry.get("name") == "漂泊者（女）・经典" and entry.get("image") == POPUP["src"]
      and entry.get("rarity") == "common" and entry.get("id") == 602
      and "奖励：漂泊者（女）・经典（角色・普通・重复收集）" in detail)
check("T23b Network 域在点击前打开、开箱结束后关闭；接口响应里和奖励无关的字段不落盘",
      cdp.calls[0] == "Network.enable" and cdp.calls[-1] == "Network.disable"
      and "request_id" not in json.dumps(entry) and "next_time" not in json.dumps(entry))
check("T23c 弹窗只读一次就够；确认开箱记录（第 5 看）时两样都已到手，立刻返回不多等", cdp.popup_reads == 1)

cdp = fresh_reward(None, BODY)
opened, detail, reason = t.open_one(cdp, "left")
rec = rewards.load_history()[-1]
check("T24 只拿到接口响应（错过了弹窗）：物品照样认得出，只是不知道是新增还是重复",
      opened and rec["item"] == "character_skin:role_1502_1001" and rec["new"] is None
      and "漂泊者（女）・经典（角色・普通）" in detail)
POPUP2 = {"src": "https://cdn.example/accessory_atlas/q.png?v=2", "rarity": "epic", "type": "accessory",
          "label": "新配件！", "isNew": True}
cdp = fresh_reward(POPUP2, '{"code":10002,"message":"token expired","data":null}', side="right")
opened, detail, reason = t.open_one(cdp, "right")
rec = rewards.load_history()[-1]
check("T24b 只拿到弹窗（接口响应是失败的/没抓到）：按图片记下物品和「新增」",
      opened and rec["item"] == "img:accessory_atlas/q.png" and rec["new"] is True
      and "（配件・史诗・新增）" in detail)


class FakeCDPPopupRaises(FakeCDPReward):
    def eval(self, expr, await_promise=False):
        if "chest-reward-popup" in expr:
            raise RuntimeError("websockets raise WebSocketConnectionClosedException")
        return super().eval(expr, await_promise)


cdp = FakeCDPPopupRaises(POPUP, BODY)
cdp.buttons = [btn("left")]; ok_open(cdp)
opened, detail, reason = t.open_one(cdp, "left")
check("T25 读弹窗时调试连接抖了一下：当作没看到弹窗，开箱照常完成", opened and reason == "ok"
      and rewards.load_history()[-1]["item"] == "character_skin:role_1502_1001")

saved_mod, sys.modules["rewards"] = sys.modules.get("rewards"), None       # 让 import rewards 直接失败
try:
    cdp = fresh_reward(POPUP, BODY)
    opened, detail, reason = t.open_one(cdp, "left")
finally:
    sys.modules["rewards"] = saved_mod
check("T26 奖励模块坏了（导入失败）：开箱照常成功，只是记不下奖励，并在日志里说明原因",
      opened and reason == "ok" and "奖励：未记录" in detail and "rewards.py" in detail)

n = len(rewards.load_history())
saved_hist = rewards.HISTORY_FILE
rewards.HISTORY_FILE = _tmp / "nope" / "history.jsonl"                      # 记录文件写不了
try:
    cdp = fresh(); ok_open(cdp)
    opened, detail, reason = t.open_one(cdp, "left")
finally:
    rewards.HISTORY_FILE = saved_hist
log_text = t.LOG_FILE.read_text(encoding="utf-8")
check("T27 记录文件写不了：开箱照常成功，日志里写明「写开箱记录失败」", opened and reason == "ok"
      and "写开箱记录失败" in log_text and len(rewards.load_history()) == n)

report.REPORT_FILE.write_text("old", encoding="utf-8")
cdp = fresh(); ok_open(cdp)
t.open_one(cdp, "left")
check("T28 战报网页已经生成过：之后每次开箱都自动更新它",
      "<h1>" in report.REPORT_FILE.read_text(encoding="utf-8"))
report.REPORT_FILE.unlink()
cdp = fresh(); ok_open(cdp)
t.open_one(cdp, "left")
check("T28b 没生成过战报网页：不会凭空多出这个文件", not report.REPORT_FILE.exists())
saved_report = report.REPORT_FILE
report.REPORT_FILE = _tmp / "report_is_a_dir"                               # 战报的位置被一个同名文件夹占着：写不进去
report.REPORT_FILE.mkdir()
try:
    cdp = fresh(); ok_open(cdp)
    opened, detail, reason = t.open_one(cdp, "left")
finally:
    report.REPORT_FILE.rmdir()
    report.REPORT_FILE = saved_report
check("T28c 战报网页刷新失败：只记一行日志，开箱和记录都不受影响",
      opened and reason == "ok" and "刷新战报网页失败" in t.LOG_FILE.read_text(encoding="utf-8"))

# ---- T29 开箱后页面会自己刷新一次背包：守护顺手把那条响应存成背包快照（战报的「收集与合成」用）。
#      快照要排在刷新战报之前存；存不上、收不到，都绝不影响开箱 ----
BAG_BODY = json.dumps({"code": 0, "message": "Success", "request_id": "r-2", "data": [
    {"asset_name": "role_1502_1001.png", "asset_type": "character_skin", "quantity": 2, "rarity": "common",
     "asset_id": 602, "is_collect": 0, "role_id": "1502"},
    {"asset_name": "accessory_1000.png", "asset_type": "accessory", "quantity": 1, "rarity": "Rare"}]})
BAG_ITEMS = {"character_skin:role_1502_1001": {"type": "character_skin", "rarity": "common", "quantity": 2},
             "accessory:accessory_1000": {"type": "accessory", "rarity": "rare", "quantity": 1}}


class FakeCDPBag(FakeCDPReward):
    """点击后页面先发出开箱请求（下一轮 poll 就到）；背包请求要到点击后的第 bag_on_poll 轮 poll 才出现。
    polls：点击之后 take_events 被叫了几轮（不算 Network 域关闭前清事件的那一次）"""

    def __init__(self, bag_on_poll, bag_readable=True):
        super().__init__(POPUP, BODY)
        self.bag_on_poll, self.bag_readable = bag_on_poll, bag_readable
        self.since_click, self.bag_fetches = None, 0

    @property
    def polls(self):
        return self.since_click - 1 if self.since_click else 0

    def eval(self, expr, await_promise=False):
        res = super().eval(expr, await_promise)
        if res == "clicked":
            self.since_click = 0
        return res

    def take_events(self):
        out, self.pending = self.pending, []
        if self.since_click is not None:
            self.since_click += 1
            if self.since_click == self.bag_on_poll:
                out += [{"method": "Network.requestWillBeSent", "params": {"requestId": "b1", "request": {
                    "url": "https://api.example/api/frontend/bags/list", "method": "POST"}}},
                    {"method": "Network.loadingFinished", "params": {"requestId": "b1"}}]
        return out

    def call(self, method, **params):
        rid = params.get("requestId")
        self.calls.append((method, rid))
        if method == "Network.getResponseBody":
            if rid == "b1":
                self.bag_fetches += 1
                if not self.bag_readable:
                    raise RuntimeError("No resource with given identifier found")   # 被浏览器丢弃了
                return {"body": BAG_BODY, "base64Encoded": False}
            return {"body": self.body, "base64Encoded": False}
        return {}


def run_bag(bag_on_poll, **kw):
    cdp = FakeCDPBag(bag_on_poll, **kw)
    cdp.buttons = [btn("left")]
    ok_open(cdp)
    return cdp, t.open_one(cdp, "left")


report.REPORT_FILE.write_text("old", encoding="utf-8")           # 用户生成过战报
if rewards.BAG_FILE.exists():
    rewards.BAG_FILE.unlink()
cdp, (opened, detail, reason) = run_bag(3)                        # 背包响应在"确认开箱"之前就到了
snap = rewards.load_bag()
check("T29 页面开箱后自己刷新背包：守护把那条响应存成背包快照（只留类型 / 稀有度 / 件数），开箱照常，Network 域照样关掉",
      opened and reason == "ok" and snap and snap["items"] == BAG_ITEMS
      and abs(snap["ts"] - t.open_one.last_open["left"]) < 5 and cdp.bag_fetches == 1
      and cdp.calls[0] == ("Network.enable", None) and cdp.calls[-1] == ("Network.disable", None)
      and rewards.load_history()[-1]["item"] == "character_skin:role_1502_1001")
check("T29b 先存快照、后刷新战报：战报的「收集与合成」里就是这一次的背包",
      "已收集 <b>2</b> 种，共 <b>3</b> 件" in report.REPORT_FILE.read_text(encoding="utf-8"))
cdp, (opened, detail, reason) = run_bag(7)                        # 背包响应比"确认开箱"晚两轮才到
check("T29c 背包响应来得比确认开箱晚：再多等一小会儿也把它收下来；开箱结果不变。"
      "poll 计数含确认那一拍状态查询后的立即 poll（旧代码该拍被跳过）",
      opened and reason == "ok" and rewards.load_bag()["items"] == BAG_ITEMS
      and cdp.bag_fetches == 1 and cdp.polls == 8 and cdp.calls[-1] == ("Network.disable", None))
rewards.BAG_FILE.unlink()
cdp, (opened, detail, reason) = run_bag(99)                       # 背包响应一直不来
check("T29d 背包响应一直不来：确认开箱（第 5 轮）之后最多再等约 2 秒就收工（+1 轮给可能的第二份背包），"
      "开箱照常、不写快照、战报照常刷新",
      opened and reason == "ok" and not rewards.BAG_FILE.exists()
      and cdp.polls == 6 + int(t.BAG_WAIT_SEC / t.OPEN_POLL_SEC) + 1
      and cdp.calls[-1] == ("Network.disable", None) and "<h1>" in report.REPORT_FILE.read_text(encoding="utf-8"))
cdp, (opened, detail, reason) = run_bag(3, bag_readable=False)    # 背包那条响应取不回来
check("T29e 背包响应取不回来：当作没拿到，不写快照，开箱和记录照常",
      opened and reason == "ok" and not rewards.BAG_FILE.exists()
      and rewards.load_history()[-1]["item"] == "character_skin:role_1502_1001")
saved_bag = rewards.BAG_FILE
rewards.BAG_FILE = _tmp / "nope" / "bag.json"                     # 快照写不了
try:
    cdp, (opened, detail, reason) = run_bag(3)
finally:
    rewards.BAG_FILE = saved_bag
check("T29f 快照写不了：只记一行日志，开箱、记录、战报刷新都不受影响",
      opened and reason == "ok" and "背包快照没存上" in t.LOG_FILE.read_text(encoding="utf-8")
      and "收集与合成" in report.REPORT_FILE.read_text(encoding="utf-8"))
report.REPORT_FILE.unlink()


class FakeCDPCounting(FakeCDP):
    """没有弹窗、没有接口响应，只数点击之后 poll 了几轮（不算关闭 Network 域时清事件的那一次）"""

    def __init__(self):
        super().__init__()
        self.since_click = None

    @property
    def polls(self):
        return self.since_click - 1 if self.since_click else 0

    def eval(self, expr, await_promise=False):
        res = super().eval(expr, await_promise)
        if res == "clicked":
            self.since_click = 0
        return res

    def call(self, method, **params):
        return {}

    def take_events(self):
        if self.since_click is not None:
            self.since_click += 1
        return []


class Clock:
    """假时钟：sleep 真的把时间往前拨，这样"记下的开箱时刻"和"等了多久"才有意义可查。
    monotonic 跟着一起走：open_one 的 12 秒预算用的是单调时钟"""

    def __init__(self):
        self.now = 1_800_000_000.0

    def time(self):
        return self.now

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


clock = Clock()
saved_time, t.time = t.time, clock
try:
    cdp = FakeCDPCounting()
    cdp.buttons = [btn("left")]
    ok_open(cdp)
    t0 = clock.now
    t.open_one(cdp, "left")
    waited = clock.now - t0
finally:
    t.time = saved_time
check("T29g 弹窗和接口响应都没抓到：第一次确认开箱（第 5 轮，状态查询后立即 poll 一次）之后再等最多 3 秒（7 轮）"
      "就走，不会把 12 秒等满；记下的开箱时刻就是第一次确认的那一刻（下一箱的排程靠它）",
      cdp.polls == t.STATE_EVERY_TICKS + 1 + int(t.POPUP_GRACE_SEC / t.OPEN_POLL_SEC) + int(t.BAG_WAIT_SEC / t.OPEN_POLL_SEC)
      and abs(t.open_one.last_open["left"] - (t0 + t.STATE_EVERY_TICKS * t.OPEN_POLL_SEC)) < 1e-4      # 时间戳大了，浮点误差也大
      and abs(waited - (cdp.polls - 1) * t.OPEN_POLL_SEC) < 1e-4)      # 立即 poll 的那一拍不额外睡 0.4 秒


# ---- 第 1 批修复：open_one 三态 / 双箱防护 / 看门狗 / 拉起冷却 / 连接分流 ----
class FakeCDPStateCtl(FakeCDP):
    """状态读取可以按开关坏掉：state_none → 返回 None（读取超时/失败）；
    state_missing → 返回缺 loggedIn 字段的字典（字段缺失，"未知"而不是掉线）"""

    def __init__(self):
        super().__init__()
        self.state_none = False
        self.state_missing = False

    def eval(self, expr, await_promise=False):
        if "loggedIn" in expr:
            if self.state_none:
                return None
            if self.state_missing:
                return {"balance": 1234, "leftReadyAt": 5, "rightReadyAt": 5}
            return dict(self.state)
        return super().eval(expr, await_promise)


class FakeCDPReads(FakeCDP):
    """数状态读取次数；第 fail_after 次之后的状态读取全部返回 None"""

    def __init__(self, fail_after):
        super().__init__()
        self.state_reads = 0
        self.fail_after = fail_after

    def eval(self, expr, await_promise=False):
        if "loggedIn" in expr:
            self.state_reads += 1
            if self.state_reads > self.fail_after:
                return None
        return super().eval(expr, await_promise)


# ---- T30 点击前必须有有效登录基线：读不到/字段缺失/显式掉登录都不点击 ----
cdp = FakeCDPStateCtl()
cdp.state_none = True
cdp.buttons = [btn("left")]
opened, detail, reason = t.open_one(cdp, "left")
check("T30 点击前读取状态失败（before=None）→ 返回 error、绝不点击（旧代码拿空基线照样点，"
      "页面里的旧 ReadyAt 会被当成\"开过了\"，写假历史静默近半小时）",
      opened is False and reason == "error" and cdp.clicks == [])
cdp = FakeCDPStateCtl()
cdp.state["loggedIn"] = False
cdp.buttons = [btn("left")]
opened, detail, reason = t.open_one(cdp, "left")
check("T30b 点击前显式掉登录（loggedIn=False）→ 返回 logout、不点击、不退避",
      opened is False and reason == "logout" and cdp.clicks == [])
cdp = FakeCDPStateCtl()
cdp.state_missing = True
cdp.buttons = [btn("left")]
opened, detail, reason = t.open_one(cdp, "left")
check("T30c 点击前登录字段缺失（读到了但不知登录态）→ 当未知处理：error、不点击、不误判掉线",
      opened is False and reason == "error" and cdp.clicks == [])

# ---- T31 点击后全是"未知"：绝不写假历史，也绝不报假成功 ----
n_hist = len(rewards.load_history())
cdp = FakeCDPStateCtl()
cdp.buttons = [btn("left")]
cdp.on_click = lambda side: setattr(cdp, "state_none", True)      # 点击后连接开始超时
opened, detail, reason = t.open_one(cdp, "left")
check("T31 点击后始终读不到状态（未知）→ 返回 error（不是 noop、不进退避），没有写任何假历史，"
      "也不再盲目补点第 2、3 次（末次状态未知时不重试）",
      opened is False and reason == "error" and len(rewards.load_history()) == n_hist
      and cdp.clicks == ["left"])

cdp = fresh()
cdp.buttons = [btn("left")]
def _logout_shape(side):              # 真实 STATE_JS 掉登录时的完整结构：loggedIn=False，
    cdp.state.update(loggedIn=False, balance=None,   # balance 和两侧 ReadyAt 全部 null
                     leftReadyAt=None, rightReadyAt=None)
cdp.on_click = _logout_shape
opened, detail, reason = t.open_one(cdp, "left")
check("T30e 点击后掉登录（真实 STATE_JS 结构：loggedIn=False 且 balance/两侧 ReadyAt 全为 null）→ "
      "立即返回 logout，不被「可比性」检查挡成未知白等 12 秒、误报 error 或恢复后连点三次误报 noop",
      opened is False and reason == "logout" and cdp.clicks == ["left"])

cdp = FakeCDPStateCtl()
cdp.state["balance"] = None           # 余额和两侧 ReadyAt 都无效：没有可比较基线
cdp.state["leftReadyAt"] = None
cdp.state["rightReadyAt"] = None
cdp.buttons = [btn("left")]
opened, detail, reason = t.open_one(cdp, "left")
check("T30d 登录在但无可比较基线（余额与该侧 ReadyAt 都无效）→ error、不点击："
      "点了也无处核对成功与否，等于闭眼扣款",
      opened is False and reason == "error" and cdp.clicks == []
      and "可比较基线" in detail)

# ---- T31b 先正常后超时：末次状态未知 → error，不误报 noop、不盲重试 ----
cdp = FakeCDPReads(fail_after=2)      # 直接调 open_one：before(1)、第5tick(2) 正常，第10tick(3) 起超时
cdp.buttons = [btn("left")]
opened, detail, reason = t.open_one(cdp, "left")
cdp2 = FakeCDPReads(fail_after=3)     # 再走一遍 cycle 全链路（初读多占一次读数）
cdp2.buttons = [btn("left")]
bo = t.Backoff()
cycle_opened = run(cdp2, bo)
check("T31b 先正常后超时（末次状态未知）→ 直接断言 reason == 'error'（而不是 noop）：开没开成说不准，"
      "不进退避（退避表全空）、不盲目标注「点击未生效」、不点第二三次，重连后从页面状态重新判断",
      opened is False and reason == "error" and cdp.clicks == ["left"]
      and cycle_opened is False and cdp2.clicks == ["left"] and not bo.until and not bo.level)

# ---- T31c 点击后一次状态都没读（预算被前面的睡眠/调用耗尽）→ error、只点一次 ----
clock2 = Clock()
saved_time2, t.time = t.time, clock2
saved_poll = t.OPEN_POLL_SEC
t.OPEN_POLL_SEC = 4.0                 # 每 tick 睡 4 秒假时间：3 个 tick 就把 12 秒预算睡完，
                                      # 第 5 tick 的 read_state 一次都轮不到
try:
    cdp = FakeCDPReads(fail_after=99)         # 状态读取本身永远正常（拿来数次数）
    cdp.buttons = [btn("left")]
    opened, detail, reason = t.open_one(cdp, "left")
    reads, clicks = cdp.state_reads, list(cdp.clicks)
finally:
    t.time = saved_time2
    t.OPEN_POLL_SEC = saved_poll
check("T31c 慢点击/慢弹窗把预算耗尽、点击后一次 read_state 都没做（末次仍未知）→ 返回 error、"
      "只点一次：不盲目补点第 2、3 次，更不误报 noop 进退避（last_unknown 默认按未知起算）",
      opened is False and reason == "error" and clicks == ["left"] and reads == 1)

# ---- T32 首次确认成功后锁定基线：宽限期里的读取失败不再翻盘 ----
def ok_open_sides(cdp):
    """双箱版 ok_open：点击哪侧就扣哪侧、只清那一侧的按钮"""
    def _click(side):
        cdp.state["balance"] -= 1000
        cdp.state[side + "ReadyAt"] = time.time() * 1000
        cdp.buttons = [b for b in cdp.buttons if b["side"] != side]
    cdp.on_click = _click


cdp = FakeCDPReads(fail_after=2)          # 读 1（before）、读 2（第 5 tick 确认）成功，之后全坏
cdp.buttons = [btn("left")]
ok_open_sides(cdp)
opened, detail, reason = t.open_one(cdp, "left")
check("T32 确认开箱后基线已锁定：宽限期里读取再坏也不翻盘（不再重读状态，"
      "更不会把已确认的 after 覆写成 None 后 AttributeError / 误报 logout）",
      opened is True and reason == "ok" and cdp.state_reads == 2 and "字元 2000→1000" in detail)

# ---- T33/T34 双箱循环：首侧失败立即停；首箱后状态异常不再点第二箱 ----
cdp = fresh(); bo = t.Backoff()
cdp.buttons = [btn("left"), btn("right")]
cdp.on_click = lambda side: cdp.state.__setitem__("loggedIn", False)
opened = run(cdp, bo)
check("T33 双箱同时就绪、第一侧点完掉登录：立即停止，不再对第二侧点击（不退避）",
      opened is False and cdp.clicks == ["left"] and not bo.until)
cdp = FakeCDPError()
t.cycle._logged_out_streak = 0
cdp.buttons = [btn("left"), btn("right")]
bo = t.Backoff()
opened = run(cdp, bo)
check("T33b 双箱第一侧连接异常（error）：同样立即停止，不点第二侧",
      opened is False and cdp.clicks == [] and not bo.until)
cdp = FakeCDPReads(fail_after=3)          # cycle 初读(1)、before(2)、第5tick 确认(3)成功；cycle 首箱后的重读(4)起全坏
cdp.buttons = [btn("left"), btn("right")]
ok_open_sides(cdp)
bo = t.Backoff()
opened = run(cdp, bo)
check("T34 首箱成功后重读状态失败（None）：本轮不再试另一侧，已开的那箱照常入账",
      opened is True and cdp.clicks == ["left"])


class FakeCDPBalNone(FakeCDP):
    """首箱之后重读状态：登录还在，但 balance 键的值是 None"""

    def __init__(self):
        super().__init__()
        self.state_reads = 0

    def eval(self, expr, await_promise=False):
        if "loggedIn" in expr:
            self.state_reads += 1
            if self.state_reads >= 3:
                st = dict(self.state)
                st["balance"] = None
                return st
        return super().eval(expr, await_promise)


cdp = FakeCDPBalNone()
cdp.buttons = [btn("left"), btn("right")]
ok_open_sides(cdp)
bo = t.Backoff()
opened = run(cdp, bo)
check("T34b 首箱后 balance 读成 None：保留旧值继续，不再 TypeError 打断主循环；另一侧照常开",
      opened is True and cdp.clicks == ["left", "right"] and not bo.until)

# ---- T35 重新登录清掉 600 秒告警节流 ----
t.cycle._logged_out_at = time.time()
cdp = fresh(); ok_open(cdp)
run(cdp, None)
check("T35 登录成功即清 _logged_out_at：下一次独立掉线立刻能告警（不被上一次的 600 秒节流压掉）",
      t.cycle._logged_out_at == 0.0)

# ---- T36 看门狗：单调时钟 + 休眠唤醒宽限 ----
check("T36 看门狗决策：正常→ok；心跳停滞超限→kill；单次睡眠远超 60 秒（系统休眠唤醒）→grant 宽限，"
      "且休眠判定优先于卡死判定（墙钟大跳不再误杀守护）；心跳基线用的是单调时钟",
      t._watchdog_decide(61, 10) == "ok"
      and t._watchdog_decide(30, t.MAX_LOOP_SEC + 1) == "kill"
      and t._watchdog_decide(300, t.MAX_LOOP_SEC * 5) == "grant"
      and abs(t._watchdog_thread.heartbeat - time.monotonic()) < 3600)


# ---- T37 单实例锁：建锁失败绝不放行 ----
class _FailK32:
    CreateMutexW = staticmethod(lambda *a: 0)
    CloseHandle = staticmethod(lambda h: None)


t.release_single_instance()
saved_k32 = t._kernel32
t._kernel32 = lambda: _FailK32()
try:
    got = t.acquire_single_instance(0)
finally:
    t._kernel32 = saved_k32
check("T37 CreateMutexW 返回空句柄 → 返回 False 报错退出，绝不放行（旧代码直接当拿到锁，"
      "等于没有单实例保护：两个守护对同一个宝箱各点一次）",
      got is False and t._single_lock is None)

# ---- T38 拉起失败后的冷却 ----
runs = []


class _LaunchOK:
    returncode = 0
    stdout = b""
    stderr = b""


saved_run, saved_app = t.subprocess.run, t.app_running
t.subprocess.run = lambda *a, **k: (runs.append(a), _LaunchOK())[1]
t.app_running = lambda: False
try:
    t._LAUNCH_STATE["last_fail"] = time.time()          # 刚失败过：冷却期内
    _REAL_LAUNCH()                                      # 直接调真函数（T14 起模块名已被换成桩）
    throttled = len(runs)
    t._LAUNCH_STATE["last_fail"] = 0.0                  # 冷却已过
    _REAL_LAUNCH()
finally:
    t.subprocess.run, t.app_running = saved_run, saved_app
    t._LAUNCH_STATE["last_fail"] = 0.0
check("T38 拉起失败后的 120 秒冷却：冷却期内不再拉起 PowerShell（旧代码每 45 秒高频拉一次），到期后恢复",
      throttled == 0 and len(runs) == 1)

# ---- T39 连接失败分流：只数连续端口不可达；目标未就绪/握手失败绝不杀应用 ----
launches, kills = [], []


class _PortDown:
    """端口不可达：cdp.http_base 探测不到任何监听时抛的就是这一类"""

    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1
        raise cdp_mod.PortUnavailable("调试端口不通（9223，IPv4/IPv6 均未监听），应用是否带调试端口启动？")


class _TargetPending:
    """端口在、宠物页还没挂上"""

    def __call__(self):
        raise RuntimeError("找不到宠物页面目标，应用是否在运行？调试端口是否开启？")


class _HandshakeFail:
    """端口在、目标在、但 WebSocket 建连/升级失败"""

    def __call__(self):
        raise ConnectionError("WebSocket 握手被拒绝: HTTP/1.1 503")


class _PortThenPending:
    """第一次连接报端口不可达（应用没起），拉起后的重试报目标待定（页面还没挂上）"""

    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if self.calls == 1:
            raise cdp_mod.PortUnavailable("调试端口不通（9223，IPv4/IPv6 均未监听），应用是否带调试端口启动？")
        raise RuntimeError("找不到宠物页面目标，应用是否在运行？调试端口是否开启？")


class _PortThenHandshake:
    """第一次连接报端口不可达，拉起后的重试报握手失败（端口方向活着）"""

    def __init__(self):
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if self.calls == 1:
            raise cdp_mod.PortUnavailable("调试端口不通（9223，IPv4/IPv6 均未监听），应用是否带调试端口启动？")
        raise ConnectionError("WebSocket 握手被拒绝: HTTP/1.1 503")


def _reset_conn_state():
    t.connect_with_retry._fail_streak = 0
    t.connect_with_retry._last_takeover = 0.0


saved = (t.CDP, t.app_running, t.installer_running, t.launch_app, t.close_stale_installer,
         t.subprocess.run)
t.app_running = lambda: True
t.installer_running = lambda: False
t.launch_app = lambda: launches.append(1)
t.close_stale_installer = lambda: None
t.subprocess.run = lambda cmd, **k: (kills.append(cmd), subprocess.CompletedProcess(cmd, 0))[1]
try:
    # 目标页尚未就绪：5 轮都不杀应用、不累计失联
    _reset_conn_state()
    t.CDP = _TargetPending()
    outs = [t.connect_with_retry() for _ in range(5)]
    target_ok = all(o is None for o in outs) and not kills and t.connect_with_retry._fail_streak == 0
    # 握手失败（端口还活着）：5 轮都不杀应用、不累计失联
    _reset_conn_state()
    t.CDP = _HandshakeFail()
    outs = [t.connect_with_retry() for _ in range(5)]
    hs_ok = all(o is None for o in outs) and not kills and t.connect_with_retry._fail_streak == 0
    # 端口可达但 /json/version 异常（HTTP 503 一类）：有 HTTP 应答就不算端口失联，
    # 同样不累计、不杀应用
    _reset_conn_state()
    t.CDP = lambda: (_ for _ in ()).throw(
        RuntimeError("调试端口可达但 /json/version 异常（HTTP 503），是否有别的程序占用 9223？"))
    outs = [t.connect_with_retry() for _ in range(5)]
    http503_ok = all(o is None for o in outs) and not kills and t.connect_with_retry._fail_streak == 0
    # 端口断两次 → 目标待定一轮 → 再断一次：不是连续三次，绝不接管
    _reset_conn_state()
    port = _PortDown()
    t.CDP = port
    t.connect_with_retry()
    t.connect_with_retry()
    t.CDP = _TargetPending()
    t.connect_with_retry()
    t.CDP = port
    t.connect_with_retry()
    mixed_ok = not kills and 1 <= t.connect_with_retry._fail_streak < t.PORT_FAIL_TAKEOVER_AFTER
    # 连续 3 轮端口不可达：第 3 轮才接管（taskkill）
    _reset_conn_state()
    kills.clear()
    port = _PortDown()
    t.CDP = port
    w1, w2 = t.connect_with_retry(), t.connect_with_retry()
    waited_kills = len(kills)
    t.connect_with_retry()
    port_ok = (w1 is None and w2 is None and waited_kills == 0
               and any("taskkill" in k[0] for k in kills))
    # 启动应用后目标待定：拉起前攒下的端口失联轮数必须清零（否则应用刚起来就可能
    # 因为旧计数凑满 3 轮被接管强杀）。序列必须是「先端口不可达→拉起→重试时目标待定」，
    # 这样只有 _launch_and_connect 里对目标待定的清零才能把计数归零
    _reset_conn_state()
    launches.clear()
    t.app_running = lambda: False
    t.CDP = _PortThenPending()
    t.connect_with_retry._fail_streak = 2     # 预置两轮旧失联计数（这一轮端口不可达后为 3）
    launched_pending = t.connect_with_retry()
    launch_pending_ok = (launched_pending is None and launches
                         and t.connect_with_retry._fail_streak == 0)
    launches.clear()                  # 这一次拉起是本场景的预期动作，别算进收尾断言
    # 拉起后的重试是【握手失败】（不是端口不可达、也不只目标待定）：同样清零旧计数
    _reset_conn_state()
    t.CDP = _PortThenHandshake()
    t.connect_with_retry._fail_streak = 2
    launched_hs = t.connect_with_retry()
    hs_reset_ok = launched_hs is None and t.connect_with_retry._fail_streak == 0
    launches.clear()                  # 这次的拉起同样是场景预期动作
    # 接管（taskkill 杀掉重拉）之后重试握手失败：也必须清零旧计数——
    # 否则接管后应用刚起来就被残留计数再触发一轮接管。
    # 一次调用走完整链路：端口不可达凑满计数 → taskkill（应用随之消失）→ 重拉 →
    # 重试报握手失败 → 清零。删掉接管重连里的清零代码本场景必失败
    _reset_conn_state()
    kills.clear()
    takeover_state = {"app_up": True}
    t.app_running = lambda: takeover_state["app_up"]
    real_kill_mock = t.subprocess.run

    def _kill_means_gone(cmd, **k):
        kills.append(cmd)
        if cmd and "taskkill" in str(cmd[0]):
            takeover_state["app_up"] = False      # 杀掉了：应用从此不在
        return subprocess.CompletedProcess(cmd, 0)

    t.subprocess.run = _kill_means_gone
    t.CDP = _PortThenHandshake()      # 第 1 次调用：端口不可达；重拉后的重试（第 2 次）：握手失败
    t.connect_with_retry._fail_streak = t.PORT_FAIL_TAKEOVER_AFTER - 1   # 差一轮就触发接管
    result = t.connect_with_retry()                                       # 凑满 → 接管 → 重拉 → 握手失败
    t.subprocess.run = real_kill_mock
    takeover_hs_reset = (result is None
                         and any("taskkill" in k[0] for k in kills)   # 真的走到 taskkill
                         and launches                                   # 真的重拉了
                         and t.connect_with_retry._fail_streak == 0)  # 重连后清零
    kills.clear()
    launches.clear()
    # 连接成功：失联计数清零
    t.app_running = lambda: True
    t.CDP = lambda: "connected"
    ok_reset = t.connect_with_retry() == "connected" and t.connect_with_retry._fail_streak == 0
finally:
    (t.CDP, t.app_running, t.installer_running, t.launch_app, t.close_stale_installer,
     t.subprocess.run) = saved
    _reset_conn_state()
check("T39 失联计数只数【连续端口不可达】：目标未就绪/握手失败/端口可达但 HTTP 异常 5 轮都不杀应用不累计；"
      "端口断两次→目标待定→再断一次也不触发接管；真连续 3 轮端口不可达才接管杀应用重拉；"
      "启动应用后目标待定/握手失败（一切非端口不可达）即清零旧计数；重连成功即清零",
      target_ok and hs_ok and http503_ok and mixed_ok and port_ok and launch_pending_ok
      and hs_reset_ok and takeover_hs_reset and ok_reset and not launches)



# ---- T40~T42 登记表防清库 / 历史独立 / 唯一临时文件 / 跨进程锁 ----
def raises_exc(exc, fn, *a, **kw):
    try:
        fn(*a, **kw)
    except exc:
        return True
    except Exception:
        return False
    return False


safe_dir = _tmp / "regsafe"
safe_dir.mkdir()
regp = safe_dir / "items.json"
regp.write_text(json.dumps({"v": 1, "items": {"accessory:accessory_1000": {"type": "accessory"}},
                            "alias": {}, "contributor": "0123456789abcdef"}), encoding="utf-8")
bad_json = safe_dir / "bad.json"
bad_json.write_text("{not json", encoding="utf-8")
as_dir = safe_dir / "adir"
as_dir.mkdir()
check("T40 load_registry(strict=True)：读不了（Windows 上把目录当文件读 → PermissionError）或 JSON 损坏都抛错，"
      "绝不返回空表（写路径拿着空表覆写 = 清空整份物品表和贡献者编号）；只读展示路径照旧宽容地拿空表",
      raises_exc(OSError, rewards.load_registry, as_dir, True)
      and raises_exc(ValueError, rewards.load_registry, bad_json, True)
      and rewards.load_registry(as_dir) == rewards.empty_registry()
      and rewards.load_registry(bad_json) == rewards.empty_registry())

n_hist = len(rewards.load_history())
text, err, rec = rewards.record_opening(None, "left", popup=POPUP, ts=1700000001,
                                        history_path=rewards.HISTORY_FILE, registry_path=as_dir)
check("T40b 登记表读不了（杀软/CLI 瞬时占用）：这一箱照样记进历史（按弹窗图片记键），"
      "错误说明提到登记表、原文件一个字没动",
      rec is not None and rec["item"] == "img:character_atlas/abc.png"
      and bool(err) and "登记表" in err and len(rewards.load_history()) == n_hist + 1
      and "accessory:accessory_1000" in rewards.load_registry(regp)["items"])

text, err, rec = rewards.record_opening(None, "left",
                                        api={"asset_name": "accessory_1000", "asset_type": "accessory"},
                                        ts=1700000002, history_path=rewards.HISTORY_FILE,
                                        registry_path=safe_dir / "nope" / "items.json")
check("T40c 登记表存不上（目录不存在）：照样只影响表，历史照样追加（表保存失败不跳过历史）",
      rec is not None and rec["item"] == "accessory:accessory_1000"
      and bool(err) and "登记表" in err and len(rewards.load_history()) == n_hist + 2)

hist2 = safe_dir / "h2.jsonl"
hist2.write_bytes(b'{"ts": 1700000000.0, "side": "left", "item": null}')      # 残行：没有结尾换行
rewards.append_record({"ts": 1700000003.0, "side": "right", "item": None}, hist2)
hist3 = safe_dir / "h3.jsonl"
hist3.write_bytes(b'{"ts": 1700000004.0, "side": "left", "item": null}\n{"ts": 1700000005.0, "si')  # 真正截断的末行
rewards.append_record({"ts": 1700000006.0, "side": "right", "item": None}, hist3)
recs3 = rewards.load_history(hist3)
recs = rewards.load_history(hist2)
check("T41 历史末行残缺（断电留下半行、没有换行；含真正截断的 JSON 半行）：追加前先补换行隔开，"
      "好记录都读得回、坏行被隔离跳过",
      len(recs) == 2 and recs[0]["ts"] == 1700000000.0 and recs[1]["ts"] == 1700000003.0
      and hist2.read_bytes().endswith(b"\n")
      and [r["ts"] for r in recs3] == [1700000004.0, 1700000006.0])

for _ in range(3):
    rewards.save_registry({"v": 1, "items": {}, "alias": {}}, regp)
conc = safe_dir / "conc.json"
code = ("import sys\n"
        f"sys.path.insert(0, {str(Path(t.__file__).resolve().parent)!r})\n"
        "import odds\n"
        f"cid = odds.ensure_contributor({str(conc)!r})\n"
        "for _ in range(4):\n"
        f"    cid = odds.ensure_contributor({str(conc)!r})\n"
        "print(cid)\n")
env = dict(os.environ, PYTHONIOENCODING="utf-8")
procs = [subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, env=env)
         for _ in range(2)]
outs = [p.communicate()[0].decode().strip() for p in procs]
saved_cid = json.loads(conc.read_text(encoding="utf-8")).get("contributor")
check("T42 原子写不留 .tmp 残骸（唯一临时文件名，用后即换名/清理）；两个进程并发读改写同一份登记表，"
      "拿到的是同一个贡献者编号（%TEMP% 下的跨进程锁 + strict 读改写），文件仍是合法 JSON",
      list(safe_dir.glob("*.tmp")) == [] and outs[0] == outs[1]
      and saved_cid == outs[0] and len(outs[0]) == 16)

# ---- T43 _ready_at_advanced 的边界 ----
check("T43 _ready_at_advanced：旧值缺失/为 0/布尔 True 都不算有效；相等、倒退不算前进；"
      "双时间戳均有效且前进才算",
      t._ready_at_advanced({"leftReadyAt": None}, {"leftReadyAt": 99}, "left") is False
      and t._ready_at_advanced({"leftReadyAt": 0}, {"leftReadyAt": 99}, "left") is False
      and t._ready_at_advanced({"leftReadyAt": True}, {"leftReadyAt": 99}, "left") is False
      and t._ready_at_advanced({"leftReadyAt": 99}, {"leftReadyAt": None}, "left") is False
      and t._ready_at_advanced({"leftReadyAt": 99}, {"leftReadyAt": 99}, "left") is False
      and t._ready_at_advanced({"leftReadyAt": 99}, {"leftReadyAt": 98}, "left") is False
      and t._ready_at_advanced({"leftReadyAt": 99}, {"leftReadyAt": 99.5}, "left") is True)

# ---- T44 建锁失败与「已有实例」可区分 ----
class _FailK32:
    CreateMutexW = staticmethod(lambda *a: 0)
    CloseHandle = staticmethod(lambda h: None)


t.release_single_instance()
t._single_lock_failed = False
saved_k32 = t._kernel32
t._kernel32 = lambda: _FailK32()
try:
    got = t.acquire_single_instance(0)
    failed_flag = t._single_lock_failed
finally:
    t._kernel32 = saved_k32
    t._single_lock_failed = False
t.MUTEX_NAME = f"Local\\TappoAutoChestTest-{os.getpid()}-{int(time.time())}"
t._single_lock_failed = False
assert t.acquire_single_instance(0) is True            # 自己先拿住锁
busy = t.acquire_single_instance(0) is False and t._single_lock_failed is False
t.release_single_instance()
check("T44 建锁失败（空句柄）→ 返回 False 且 _single_lock_failed 置位（main 据此以退出码 3 报错退出）；"
      "「已有实例占用」同样返回 False 但不置位——两种「没跑起来」分得清",
      got is False and failed_flag and busy and t._single_lock_failed is False)

# ---- T45 跨进程锁：路径规范化（大小写/斜杠等价）+ 真实锁竞争 ----
lower = rewards._lock_path_for(Path("C:/Users/daw/AppData/Local/Temp/whatever.JSON"))
upper = rewards._lock_path_for(Path("c:\\users\\daw\\appdata\\local\\temp\\WHATEVER.json"))
check("T45 锁路径按 normcase(realpath) 规范化：盘符/目录大小写不同的同一目标映射到同一把锁"
      "（否则守护和 CLI 各拿各的锁，跨进程互斥形同虚设）",
      lower == upper and lower.name.startswith("tappo-registry-") and lower.suffix == ".lock"
      and lower.parent == Path(rewards.tempfile.gettempdir()))

held = safe_dir / "held.json"
code_hold = ("import sys, time\n"
             f"sys.path.insert(0, {str(Path(t.__file__).resolve().parent)!r})\n"
             "import rewards\n"
             "with rewards.registry_lock(" + repr(str(held)) + "):\n"
             "    print('held', flush=True)\n"
             "    time.sleep(2.0)\n")
holder = subprocess.Popen([sys.executable, "-c", code_hold], stdout=subprocess.PIPE, env=env)
holder.stdout.readline()                                   # 等另一个进程把锁拿住
t0 = time.time()
code_read = ("import sys\n"
             f"sys.path.insert(0, {str(Path(t.__file__).resolve().parent)!r})\n"
             "import odds, json\n"
             "print(odds.ensure_contributor(" + repr(str(held)) + "))\n")
waited = subprocess.run([sys.executable, "-c", code_read], capture_output=True, env=env, timeout=30)
took = time.time() - t0
holder.wait()
check("T45b 真实锁竞争：另一进程持有锁时，第二个进程的读改写会等锁释放再进（等了约 2 秒），"
      "而不是各写各的",
      waited.returncode == 0 and took >= 1.0
      and odds.CONTRIBUTOR_RE.fullmatch(waited.stdout.decode().strip()) is not None)

# ---- T46 物品表内层结构损坏：strict 拒绝 + 历史照常追加 ----
badinner = safe_dir / "badinner.json"
badinner.write_text(json.dumps({"v": 1, "items": {"accessory:x": None}, "alias": {}}), encoding="utf-8")
check("T46 items 内层有条目为 null：strict 读取抛 ValueError（不当空表覆写），lenient 照旧宽容",
      raises_exc(ValueError, rewards.load_registry, badinner, True)
      and rewards.load_registry(badinner)["items"] == {"accessory:x": None})
badalias = safe_dir / "badalias.json"
badalias.write_text('{"v":1,"items":{},"alias":null}', encoding="utf-8")
check("T46c alias 为 null：strict 同样抛 ValueError（给出结构错误说明，而不是 AttributeError），"
      "lenient 补一个空对照表",
      raises_exc(ValueError, rewards.load_registry, badalias, True)
      and rewards.load_registry(badalias)["alias"] == {})
n_hist = len(rewards.load_history())
text, err, rec = rewards.record_opening(None, "left", api={"asset_name": "accessory_1000",
                                                            "asset_type": "accessory"},
                                        ts=1700000007, history_path=rewards.HISTORY_FILE,
                                        registry_path=badinner)
check("T46b 登记表内层损坏时 record_opening：不崩、原文件未动、这一箱照样记进历史",
      rec is not None and bool(err) and "登记表" in err
      and len(rewards.load_history()) == n_hist + 1
      and json.loads(badinner.read_text(encoding="utf-8"))["items"] == {"accessory:x": None})

# ---- T47 日志按体积容错轮转：备份名 .1.log；占锁失败跳过轮转照常追加 ----
rot_dir = _tmp / "rotate"
rot_dir.mkdir()
main_log = rot_dir / "vol.log"                     # 备份名按派生规则应是 vol.1.log
backup_log = rot_dir / "vol.1.log"
saved_log, saved_limit = t.LOG_FILE, t.LOG_ROTATE_BYTES
t.LOG_FILE, t.LOG_ROTATE_BYTES = main_log, 100   # 备份名从 LOG_FILE 派生：vol.log → vol.1.log
try:
    main_log.write_text("x" * 200, encoding="utf-8")            # 已超上限
    t.log("新的一行")
    rotated = backup_log.read_text(encoding="utf-8") == "x" * 200 \
        and main_log.read_text(encoding="utf-8").endswith("新的一行\n") \
        and len(main_log.read_text(encoding="utf-8").splitlines()) == 1
    _real_replace = t.os.replace
    def _locked_replace(a, b):
        raise PermissionError(32, "另一个程序正在使用此文件")   # log -f / 编辑器占着备份
    t.os.replace = _locked_replace
    main_log.write_text("y" * 500, encoding="utf-8")            # 又超上限，但轮转会失败
    t.log("占锁也要记上")
    t.os.replace = _real_replace
    locked_ok = ("占锁也要记上" in main_log.read_text(encoding="utf-8")
                 and backup_log.read_text(encoding="utf-8") == "x" * 200)  # 备份没被动过
finally:
    t.LOG_FILE, t.LOG_ROTATE_BYTES = saved_log, saved_limit
check("T47 日志超 5MB 轮转成 tappo_autochest.1.log（.log 结尾，不打挂离线测试的目录校验），"
      "当前日志从头记；备份被占锁（log -f / 编辑器）时跳过这次轮转、追加照常、不丢日志不中断",
      rotated and locked_ok)

# ---- T48 Farmer：日限截断 + 同日持久化 + 跨天清停滞（日期/随机全部可控，断言精确） ----
class FakeCDPFarm(FakeCDP):
    """记下每批 increment 的 n"""

    def __init__(self):
        super().__init__()
        self.batches = []

    def eval(self, expr, await_promise=False):
        if "incrementLocalClickCount" in expr:
            self.batches.append(int(re.search(r"for \(let i = 0; i < (\d+)", expr).group(1)))
            return 0
        return super().eval(expr, await_promise)


saved_cap = t.FARM_MAX_PER_DAY
today = datetime.now().strftime("%Y-%m-%d")
t.FARM_MAX_PER_DAY = 10
import random as _random
saved_randint, saved_uniform = _random.randint, _random.uniform
_random.randint = lambda a, b: 6              # 每批想攒 6 次：只剩 2 次额度时必须截成 2
_random.uniform = lambda a, b: 0.7
try:
    f = t.Farmer()
    f.farmed_today = 8                       # 只剩 2 次额度
    fc = FakeCDPFarm()
    added = f.chunk(fc, seconds=30)          # 秒数给足：全靠日限截停
    capped = (added == 2 and f.farmed_today == 10 and fc.batches == [2]
              and f.chunk(FakeCDPFarm(), seconds=0.5) == 0)   # 攒满后再调用：一次也不攒
    f2 = t.Farmer()
    f2.day = today
    f2.farmed_today = 123
    f2.save_state()
    f3 = t.Farmer()                          # 同日重启：计数读回来（日限不因重启翻倍）
    reloaded = f3.day == today and f3.farmed_today == 123
    # 末批跨午夜：唯一一小批记在旧日，末次 sleep 里翻日 → 返回 0（昨天的量不进今天停滞账）
    clock7 = Clock()
    saved_time7, t.time = t.time, clock7
    try:
        f7 = t.Farmer()
        f7.day = "2000-01-01"
        f7.farmed_today = 8                      # 旧日只剩 2 次额度：唯一一批攒 2 攒满旧日
        fc7 = FakeCDPFarm()
        flips7 = {"calls": 0}

        def roll_flip_last_sleep():
            flips7["calls"] += 1
            if flips7["calls"] == 3:             # 批后 sleep 的那次 roll：翻日
                f7.day = today
                f7.farmed_today = 0
                f7.farmed_since_move = 0
                return None
            return None
        f7._roll_day = roll_flip_last_sleep
        clock7.now = 1000.0
        added7 = f7.chunk(fc7, seconds=0.5)      # 一批（2 次）攒满旧日；sleep 后翻日即到时收工
    finally:
        t.time = saved_time7
    last_batch_midnight = (f7.day == today and fc7.batches == [2] and added7 == 0
                           and f7.farmed_today == 0)

    # chunk 在每小批【sleep 之前】就落盘：save 和 sleep 交错出现且都以 save 打头
    #（移除 chunk 内的 save_state 后，盘中读到的永远是 0，本断言必失败）
    f6 = t.Farmer()
    f6.day = today
    f6.farmed_today = 0
    events6 = []
    real_save6 = f6.save_state
    f6.save_state = lambda: (events6.append(("save", f6.farmed_today)), real_save6())[1]
    real_sleep6 = time.sleep
    time.sleep = lambda sec: (events6.append(("sleep", round(sec, 2))), None)[1]
    try:
        fc6 = FakeCDPFarm()
        added6 = f6.chunk(fc6, seconds=0.4)
    finally:
        time.sleep = real_sleep6
    early_persist = (added6 == 10
                     and all(kind == "save" for kind, _ in events6[::2])   # 偶数位全是 save
                     and all(kind == "sleep" for kind, _ in events6[1::2]) # 奇数位全是 sleep
                     and events6[0] == ("save", 6))                        # 第 1 小批后立即落盘 6
    bad_state = rot_dir / "watch2.json"
    saved_watch = t.WATCH_STATE_FILE
    t.WATCH_STATE_FILE = bad_state
    bad_state.write_text(json.dumps({"left": 111.0, "farm": {"day": "2000-01-01", "count": 777}}),
                         encoding="utf-8")
    f4 = t.Farmer()
    other_day = f4.farmed_today == 0         # 别的日子的计数不要
    t.WATCH_STATE_FILE = saved_watch
    f4b = t.Farmer()
    f4b.day = "2000-01-01"
    f4b.farmed_since_move = 999
    f4b._roll_day()                          # 跨天：停滞累计一并清零
    rolled = f4b.day == today and f4b.farmed_since_move == 0
    # 跨午夜换日：chunk 【内部】的换日检查起作用——第 1 小批还记在旧日（2000-01-01），
    # 第 2 小批前把"今天"翻页，新一天的量从 0 起记、不受旧日剩余额度影响；
    # 返回值也只算今天攒的（昨天的量不加进今天的停滞账）
    f5 = t.Farmer()
    f5.day = "2000-01-01"
    f5.farmed_today = 9                      # 旧日只剩 1 次额度：第 1 小批被截成 2 攒满旧日
    fc5 = FakeCDPFarm()
    flipped = {"done": False, "calls": 0}

    def roll_or_flip():
        flipped["calls"] += 1
        if flipped["calls"] == 2:             # 第 2 小批前（第 1 小批的 sleep 里）翻日
            flipped["done"] = True
            f5.day = today
            f5.farmed_today = 0
            f5.farmed_since_move = 0
            return None
        return None                           # 第 1 次仍按旧日；后续次数日期已对、真 roll 也是空转
    f5._roll_day = roll_or_flip
    added5 = f5.chunk(fc5, seconds=30)       # 秒数给足：旧日攒满（1 次）、翻日后新一天再攒满（6+4）
    midnight = (flipped["done"] and f5.day == today and f5.farmed_today == 10
                and fc5.batches == [1, 6, 4] and added5 == 10)   # 返回值只算今天攒的（6+4）
finally:
    t.FARM_MAX_PER_DAY = saved_cap
    _random.randint, _random.uniform = saved_randint, saved_uniform
check("T48 Farmer：每一批都按剩余日限截断（只剩 2 次额度时那批正好攒 2、攒满后再调用一次不攒）；"
      "每小批检查换日（旧日的剩余额度不带到新一天）；当日计数在 sleep 前落盘、同日重启读回"
      "（日限不翻倍）、别的日子不要；跨天连 farmed_since_move 一起清（昨天的账不判今天的停滞）",
      capped and reloaded and other_day and rolled and midnight and last_batch_midnight
      and early_persist and t.Farmer.STATE_KEY == "farm")

# ---- T50 双箱一批只刷一次战报（cycle 批末合并；open_one 单调默认仍刷） ----
import report
report.REPORT_FILE = _tmp / "batch_report.html"
report.REPORT_FILE.write_text("old", encoding="utf-8")
saved_refresh = report.refresh_if_exists
refresh_calls = []
report.refresh_if_exists = lambda *a, **k: (refresh_calls.append(1), saved_refresh(*a, **k))[1]
try:
    cdp = FakeCDPReads(fail_after=99)
    cdp.buttons = [btn("left"), btn("right")]
    ok_open_sides(cdp)
    bo = t.Backoff()
    opened = run(cdp, bo)
    batch_calls = len(refresh_calls)
    refresh_calls.clear()
    cdp3 = fresh()
    ok_open(cdp3)
    t.open_one(cdp3, "left")                 # 直调 open_one：默认仍逐箱刷新（兼容单测/单轮）
    direct_calls = len(refresh_calls)
finally:
    report.refresh_if_exists = saved_refresh
    report.REPORT_FILE.unlink()
check("T50 cycle 双箱一批：战报只在批末合并刷新一次（不是每箱一次）；直调 open_one 默认仍刷新",
      opened is True and cdp.clicks == ["left", "right"] and batch_calls == 1 and direct_calls == 1)

# ---- T51 旧弹窗串箱：点击前就挂着的同内容弹窗不采信，内容变了才采信 ----
class FakeCDPStalePopup(FakeCDPReward):
    """点击前页面上就挂着弹窗（上一箱的）：点击后读到的还是它（同一个内容）"""

    def __init__(self, popup, body):
        super().__init__(popup, body)
        self.popup_live = True               # 一开始就挂着


class FakeCDPSwapPopup(FakeCDPReward):
    """点击前挂着旧弹窗 A，点击后弹出新的 B（内容不同）"""

    def __init__(self, old_popup, new_popup, body):
        super().__init__(new_popup, body)
        self.old_popup, self.swapped = old_popup, False
        self.popup_live = True

    def eval(self, expr, await_promise=False):
        res = super().eval(expr, await_promise)
        if "chest-reward-popup" in expr:
            return self.old_popup if not self.swapped else self.popup
        if "btn.click()" in expr and res == "clicked":
            self.swapped = True
        return res

cdp = FakeCDPStalePopup(POPUP, BODY)
cdp.buttons = [btn("left")]
ok_open(cdp)
seen_ts = {(r["ts"], r["side"]) for r in rewards.load_history()}   # T29g 的假时钟记录 ts 特别大，
opened, detail, reason = t.open_one(cdp, "left")                   # 排序后会压住 [-1]：按增量取新记录
rec = next(r for r in rewards.load_history() if (r["ts"], r["side"]) not in seen_ts)
check("T51 旧弹窗串箱：点击前就挂着的弹窗（和点击后读到的内容一模一样）不采信——"
      "这一箱按接口响应记账（new 为未知，不拿旧弹窗的「重复/新增」标签冒充）",
      opened is True and reason == "ok" and rec["item"] == "character_skin:role_1502_1001"
      and rec["new"] is None)
NEW_POPUP = {"src": "https://cdn.example/character_atlas/zz.png?v=1", "rarity": "rare",
             "type": "character_skin", "label": "新角色！", "isNew": True}
cdp = FakeCDPSwapPopup(POPUP, NEW_POPUP, BODY)
cdp.buttons = [btn("left")]
ok_open(cdp)
seen_ts = {(r["ts"], r["side"]) for r in rewards.load_history()}
opened, detail, reason = t.open_one(cdp, "left")
rec = next(r for r in rewards.load_history() if (r["ts"], r["side"]) not in seen_ts)
check("T51b 点击后弹出了【内容不同】的新弹窗：正常采信（记下它的「新增」标签，详情里标「新增」）",
      opened is True and reason == "ok" and rec["new"] is True and "新增" in detail)

failed = [n for n, c in results if not c]
print(f"\n{len(results) - len(failed)}/{len(results)} 通过" + (f"，失败: {failed}" if failed else ""))
import shutil
shutil.rmtree(_tmp, ignore_errors=True)          # 跑完把自己的临时目录删掉，别在 %TEMP% 里越留越多
sys.exit(1 if failed else 0)
