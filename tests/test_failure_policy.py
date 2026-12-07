# -*- coding: utf-8 -*-
"""离线回归测试：守护对各类"点击失败"的处理，以及配置、单实例锁、拉起失败的处理。
不连真实应用——用脚本化的 FakeCDP 重放场景（掉登录、重新登录、网络超时、连接异常、入账停滞）。
用法：python tests/test_failure_policy.py"""
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import cdp as cdp_mod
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
    """会弹奖励弹窗、并且带着 Network 域的假连接：走一遍开箱记录的完整链路"""

    def __init__(self, popup, body):
        super().__init__()
        self.popup, self.body, self.calls, self.pending, self.popup_reads = popup, body, [], [], 0

    def eval(self, expr, await_promise=False):
        if "chest-reward-popup" in expr:
            self.popup_reads += 1
            return self.popup
        res = super().eval(expr, await_promise)
        if "btn.click()" in expr and res == "clicked":       # 点击之后页面自己发出开箱请求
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
check("T29c 背包响应来得比确认开箱晚：再多等一小会儿也把它收下来；开箱结果不变",
      opened and reason == "ok" and rewards.load_bag()["items"] == BAG_ITEMS
      and cdp.bag_fetches == 1 and cdp.polls == 7 and cdp.calls[-1] == ("Network.disable", None))
rewards.BAG_FILE.unlink()
cdp, (opened, detail, reason) = run_bag(99)                       # 背包响应一直不来
check("T29d 背包响应一直不来：确认开箱（第 5 轮）之后最多再等 2 秒（5 轮）就收工，开箱照常、不写快照、战报照常刷新",
      opened and reason == "ok" and not rewards.BAG_FILE.exists()
      and cdp.polls == 5 + int(t.BAG_WAIT_SEC / t.OPEN_POLL_SEC)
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
    """假时钟：sleep 真的把时间往前拨，这样"记下的开箱时刻"和"等了多久"才有意义可查"""

    def __init__(self):
        self.now = 1_800_000_000.0

    def time(self):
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
check("T29g 弹窗和接口响应都没抓到：第一次确认开箱（第 5 轮）之后再等最多 3 秒（7 轮）就走，不会把 12 秒等满；"
      "记下的开箱时刻就是第一次确认的那一刻（下一箱的排程靠它）",
      cdp.polls == t.STATE_EVERY_TICKS + int(t.POPUP_GRACE_SEC / t.OPEN_POLL_SEC) + int(t.BAG_WAIT_SEC / t.OPEN_POLL_SEC)
      and abs(t.open_one.last_open["left"] - (t0 + t.STATE_EVERY_TICKS * t.OPEN_POLL_SEC)) < 1e-4      # 时间戳大了，浮点误差也大
      and abs(waited - cdp.polls * t.OPEN_POLL_SEC) < 1e-4)

failed = [n for n, c in results if not c]
print(f"\n{len(results) - len(failed)}/{len(results)} 通过" + (f"，失败: {failed}" if failed else ""))
import shutil
shutil.rmtree(_tmp, ignore_errors=True)          # 跑完把自己的临时目录删掉，别在 %TEMP% 里越留越多
sys.exit(1 if failed else 0)
