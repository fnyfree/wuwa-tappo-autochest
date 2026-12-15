# -*- coding: utf-8 -*-
"""
鸣潮 Tappo 桌宠 —— 自动开宝箱守护脚本

原理：
  WuwaTappo 是 Tauri(WebView2) 应用，宠物界面是 Vue 页面。
  通过 Chrome DevTools 协议（调试端口 9223，由 start_tappo.ps1 启动时注入）
  直接读取页面状态、在宝箱就绪时调用页面内按钮的点击事件完成开箱。

  - 宝箱就绪判定：.reward-anchor--left/--right 下渲染出 button.reward-btn
    （未就绪时渲染的是倒计时进度圈，不是按钮）
  - 字元余额：userInfo.total_click_count - total_click_consume（与界面显示一致）
  - 开箱动作：button.click() 触发页面自身的 Vue 处理链（登录校验→后端API→扣字元→奖励弹窗）
  - 开箱后服务器把下次就绪时间推后约 30 分钟
  - 每开一箱，顺手记下开了什么（页面自己发出的开箱请求的响应 + 奖励弹窗），写进
    tappo_history.jsonl；python tappo.py report 把它汇成一张战报网页（见 rewards.py / report.py）

轮询节奏（按开箱时刻排程，其余时间不动宝箱）：
  - 某侧开箱后 → 静默，只做基础巡检（连接/登录态/攒字元，每 30 秒）
  - 距该侧下次就绪还剩 15 秒（29 分 45 秒）起 → 每 15 秒查一次按钮
  - 点击后核对开箱记录（余额扣减/就绪时间戳变化），没有记录就再点，最多 3 次
  - 开箱时刻会存盘（tappo_watch_state.json），守护重启后不用重新摸节奏

用法（一般不直接运行这个文件，用 tappo.py 统一入口）：
  python tappo.py install            安装开机自启（之后不用管，登录即自动运行）
  python tappo.py run                前台运行守护看输出（Ctrl+C 退出）
  python tappo.py run --once         检查一轮，最多开一个宝箱（测试用；需先停掉后台守护）
  可调项写在同目录的 config.json 里（没有这个文件就用内置默认值），见 tappo.py config。

关掉 Tappo：守护跟着退出，不复活宠物（可用 config.json 的 follow_pet_exit 关掉这个行为）；
python tappo.py start / restart 恢复，会一并把 Tappo 带起来。

同一时间只允许一个守护实例（--once 也算）：两个实例会对着同一个宝箱各点一次、攒字元翻倍。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

# 保证从任意工作目录（如计划任务）启动时都能找到同目录的 cdp.py
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cdp import CDP, PortUnavailable, find_pet_ws, get_targets, is_installer_page

HERE = Path(__file__).resolve().parent
LOG_FILE = HERE / "tappo_autochest.log"
# 更新安装器自己的运行日志（装不上时真实原因在这里，安装器窗口上的提示不可信）
INSTALLER_LOG = Path(os.environ.get("TEMP") or r"C:\Windows\Temp") / "WuwaTappoInstaller" / "installer-shell-debug.log"
# 带调试端口拉起 Tappo 的脚本（它自己找安装目录、检查兼容性标志）
LAUNCHER = HERE / "scripts" / "start_tappo.ps1"
WATCH_POLL_SEC = 15    # 盯箱窗口内（29:45 起）每 15 秒查一次按钮
INFRA_POLL_SEC = 30    # 静默期基础巡检间隔（连接/登录态/攒字元，不查宝箱按钮）
CHEST_COOLDOWN_SEC = 30 * 60  # 开箱后该侧冷却 30 分钟
WATCH_LEAD_SEC = 15    # 冷却还剩 15 秒（29 分 45 秒）起恢复盯箱
QUIET_LOG_SEC = 300    # 静默期状态日志的节流间隔
MAX_LOOP_SEC = 900     # 主循环心跳超过 15 分钟不动 = 假死（2026-11-20 实际发生过一次 6 小时）
CLICK_COST = 1000      # 开一个宝箱消耗的字元（服务端返回 click_consume，此值用于预检）
RESTART_COOLDOWN = 120  # 拉起应用失败后的冷却秒数
# 拉起状态（不用函数属性：测试里会把 launch_app 这个名字整个换掉）
_LAUNCH_STATE = {"last_fail": 0.0}
# 点击未生效（点了但没开成）后的退避阶梯（秒）。不一律退避 10 分钟，因为历史上
# "点击未生效"只有两类原因：网络超时（应用日志 chests/open timeout of 10000ms，几十秒自愈）
# 和令牌过期掉登录——前者退避 10 分钟等于白等（2026-11-21 07:34 白丢 10 分钟），
# 后者根本不该退避（2026-11-16、11-23 用户重新登录后眼睁睁等退避到期）。掉登录不进退避，
# 网络类失败按阶梯 60→180→600 秒
FAIL_BACKOFF_STEPS = (60, 180, 600)
BACKOFF_RESET_SEC = 1800  # 某侧 30 分钟内没再失败，退避回到第一级
# 点击之后多久看一次页面、最多看多久。看得勤是因为奖励弹窗只停留约 2.5 秒（开箱记录要靠它）；
# 开箱记录本身还是每 2 秒核对一次，和以前一样
OPEN_POLL_SEC = 0.4
OPEN_WAIT_SEC = 12
STATE_EVERY_TICKS = 5
POPUP_GRACE_SEC = 3.0      # 已经确认开箱成功后，再等弹窗/开箱接口响应多久
BAG_WAIT_SEC = 2.0         # 同上：再等页面自己刷新背包的响应多久（只给战报里的背包快照用）
# pythonw 是无控制台进程，它调起的 tasklist/powershell 等控制台程序会各闪一个黑窗；
# 重连循环里每 30 秒一弹，用户桌面会被闪屏——所有子进程一律加 CREATE_NO_WINDOW
NO_WINDOW = subprocess.CREATE_NO_WINDOW

# ---- 自动攒字元（刷次数）。标 [config] 的五项可以在 config.json 里改，见下面的 CONFIG_KEYS ----
FARM_ENABLE = True     # [config] 余额不足时自动攒字元（想只保留自动开箱就把它设成 false）
FARM_TOP_UP_TO = 2000  # [config] 有效余额低于此值开始攒，攒到此值停止（足够左右两箱同时开）
FARM_MAX_PER_DAY = 100000  # [config] 单日最多攒的次数（保险丝；全天双箱满负荷需求约9.6万，取10万防中途断粮）
FARM_STALL_LIMIT_CLICKS = 400  # 攒了多少次而服务端总数没涨，判定真停滞并停止
FARM_CHUNK_SEC = 15    # [config] 静默期每轮攒多少秒（攒完歇到下次巡检）。供给必须高于消耗：
                       # 左右箱错开约15分钟轮流开，等于每15分钟要补回1000，需≥1.2字元/秒；
                       # 旧值10秒（攒10歇30）只有约1.0/秒，宝箱常因余额<1000晚开1~2.5分钟
FARM_WATCH_CHUNK_SEC = 8  # [config] 盯箱期每轮攒多少秒：得保证「每15秒查一次按钮」，不能挤占查箱节奏

FOLLOW_EXIT = True       # [config] 关掉 Tappo 后守护跟着退出、不复活宠物（2026-11-22 用户要求）
CONFIG_FILE = HERE / "config.json"
# config.json 里可以覆盖的项：键名 → (模块常量名, 说明, 允许的 JSON 类型, 取值范围)。
# 没有这个文件时全是上面的默认值
CONFIG_KEYS = {
    "follow_pet_exit": ("FOLLOW_EXIT", "关掉桌宠后守护是否跟着退出（false = 守护会把桌宠重新拉起来）", bool, None),
    "farm_enable": ("FARM_ENABLE", "余额不足时是否自动攒字元", bool, None),
    "farm_top_up_to": ("FARM_TOP_UP_TO", "有效余额低于此值开始攒，攒到此值停止", int, (1000, 10000000)),
    "farm_max_per_day": ("FARM_MAX_PER_DAY", "单日最多攒的次数", int, (0, 1000000)),
    "farm_chunk_sec": ("FARM_CHUNK_SEC", "静默期每轮攒多少秒（不要低于 15）", int, (15, 60)),
    "farm_watch_chunk_sec": ("FARM_WATCH_CHUNK_SEC", "盯箱期每轮最多攒多少秒", int, (0, 13)),
}


def validate_config(raw):
    """校验一份配置内容，不改任何常量。返回 ({模块常量名: 值}, 错误说明)：全部合法时是 (…, None)，
    否则是 (None, 原因)。校验从严：想关掉攒字元却把键名写错时，带着默认值继续跑是最坏的结果，
    所以一项都不许含糊"""
    if not isinstance(raw, dict):
        return None, "内容应是一个 JSON 对象（{...}）"
    unknown = sorted(set(raw) - set(CONFIG_KEYS))
    if unknown:
        return None, "不认识的项: " + ", ".join(unknown) + "（可用项: " + ", ".join(CONFIG_KEYS) + "）"
    changes = {}
    for key, value in raw.items():
        const, _, typ, span = CONFIG_KEYS[key]
        valid = (type(value) is typ) if typ is bool else (type(value) is int and span[0] <= value <= span[1])
        if not valid:
            want = "true / false" if typ is bool else f"{span[0]}~{span[1]} 的整数"
            return None, f"项 {key} 的值不合法（应为 {want}）: {json.dumps(value)}"
        changes[const] = value
    return changes, None


def read_config():
    """读取并校验 config.json，不改任何常量。返回 ({模块常量名: 值}, 错误说明)：
    没有配置文件时是 ({}, None)；有任何问题时是 (None, 原因)"""
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))     # 记事本存的 UTF-8 带 BOM
    except FileNotFoundError:
        return {}, None
    except (OSError, ValueError) as e:
        return None, f"读取失败: {e}"
    return validate_config(raw)


def load_config():
    """把 config.json 应用到模块常量上。返回 None 表示没问题，否则是错误说明（此时一项都不改）"""
    changes, err = read_config()
    if err or not changes:
        return err
    for const, value in changes.items():
        globals()[const] = value
    names = {const: key for key, (const, _, _, _) in CONFIG_KEYS.items()}
    log("已载入 config.json: " + ", ".join(f"{names[c]}={json.dumps(v)}" for c, v in changes.items()))
    return None


LOG_ROTATE_BYTES = 5 * 1024 * 1024       # 主日志超过 5 MB 就轮转（战报/统计会连着备份一起读，不丢历史）


def _log_backup_file():
    """轮转的备份名（<主日志名>.1.log）：后缀必须是 .log 结尾（.log.1 会打挂离线测试的
    目录校验）。跟着 LOG_FILE 动态派生——测试里改了 LOG_FILE，轮转目标也跟着走"""
    return LOG_FILE.with_name(f"{LOG_FILE.stem}.1{LOG_FILE.suffix}")


def _rotate_log_if_needed():
    """主日志超过上限就轮转成备份（单代备份，替换旧的）。独立容错：被 log -f /
    编辑器占着锁（Windows 上 os.replace 会 PermissionError）就跳过这次轮转，
    照常往当前日志追加——轮转失败绝不中断守护、不丢日志"""
    try:
        if LOG_FILE.stat().st_size < LOG_ROTATE_BYTES:
            return
        os.replace(LOG_FILE, _log_backup_file())
    except OSError:
        pass


def log(msg):
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    try:
        print(line, flush=True)        # pythonw 下 stdout 是 None，print 自己就是空操作
    except (OSError, ValueError):
        pass                           # 控制台编码兜不住某个字符时别打断守护：文件日志照常写
    _rotate_log_if_needed()            # 写之前先试轮转：失败也只是这轮不转，追加照常
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# 会话内的命名互斥体当单实例锁：进程怎么死（被杀、崩溃）内核都会自动回收，不存在残留锁文件
MUTEX_NAME = r"Local\WuwaTappoAutoChest"
_single_lock = None       # (kernel32 句柄对象, 互斥体句柄)；没拿到锁时为 None
_single_lock_failed = False   # 「锁没建起来」≠「锁被别的实例占着」：main 用它区分退出码


def _kernel32():
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p     # 句柄是指针宽度，不声明会被截成 32 位
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    return k32


def acquire_single_instance(wait_sec=15.0):
    """本进程拿到单实例锁返回 True；已有别的实例在运行返回 False。
    同一时间只允许一个守护（--once 也算）：两个实例会对着同一个宝箱各点一次、攒字元也翻倍。
    最多等 wait_sec 秒——看门狗刚拉起的替代进程，要等旧进程把锁放掉。
    建锁失败（空/0 句柄）绝不放行：锁不住就双开，宁可报错退出"""
    import ctypes
    global _single_lock, _single_lock_failed
    try:
        k32 = _kernel32()
    except Exception as e:
        log(f"!! 加载 kernel32 失败，建立不了单实例锁：{e!r}——为避免双开各点一次宝箱，本实例退出")
        _single_lock_failed = True
        return False
    deadline = time.time() + wait_sec
    while True:
        ctypes.set_last_error(0)        # 防御：清掉可能残留的 last error，别把上一次调用的 183 误判成本次
        handle = k32.CreateMutexW(None, 0, MUTEX_NAME)
        if not handle:
            err = ctypes.get_last_error()
            log(f"!! 创建单实例互斥体失败（last error {err}）——为避免双开各点一次宝箱，本实例退出")
            _single_lock_failed = True
            return False
        if ctypes.get_last_error() != 183:          # ERROR_ALREADY_EXISTS：名字没被占，锁归我们
            _single_lock = (k32, handle)
            return True
        k32.CloseHandle(handle)                     # 名字已被占：这把句柄不归我们，关掉重试
        if time.time() >= deadline:
            return False
        time.sleep(0.5)


def release_single_instance():
    global _single_lock
    if _single_lock:
        k32, handle = _single_lock
        _single_lock = None
        k32.CloseHandle(handle)


def _watchdog_decide(slept, heartbeat_age):
    """看门狗一次巡检的决策（纯函数，便于离线测试）。
    slept = 这次 sleep 实际跨过的单调时长；heartbeat_age = 距主循环上次心跳的单调时长。
    返回 'ok'（一切正常）/ 'grant'（睡眠远超预期——系统休眠后唤醒，不是卡死：
    重置心跳给主循环一轮宽限）/ 'kill'（真卡死，该拉起替代进程）"""
    if slept > 120:                     # 预期睡 60 秒、实际跨了 120 秒以上：是休眠/唤醒
        return "grant"
    if heartbeat_age > MAX_LOOP_SEC:
        return "kill"
    return "ok"


def _watchdog_thread():
    """看门狗：主循环心跳停滞过久（卡在无超时的调用里）时，
    转储线程栈到 tappo_hang_dump.log 供定位，然后拉起替代进程并退出，
    保证守护永不僵尸（2026-11-20 曾假死 6 小时：进程在、日志全无）。
    心跳与耗时全部用单调时钟：休眠超过 15 分钟唤醒后墙钟会跳一大截，那不是假死，
    别误杀守护（grant 一轮宽限）。"""
    import faulthandler
    import threading
    while True:
        slept_from = time.monotonic()
        time.sleep(60)
        action = _watchdog_decide(time.monotonic() - slept_from,
                                  time.monotonic() - _watchdog_thread.heartbeat)
        if action == "grant":
            _watchdog_thread.heartbeat = time.monotonic()
            log("看门狗：一次睡眠远超 60 秒（多半是系统休眠后唤醒），心跳已重置，"
                "给主循环一轮宽限")
            continue
        if action == "ok":
            continue
        stall = time.monotonic() - _watchdog_thread.heartbeat
        dump = HERE / "tappo_hang_dump.log"
        try:
            with open(dump, "a", encoding="utf-8") as f:
                f.write(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}] 主循环心跳停滞 {stall:.0f}s，"
                        f"转储线程栈后自动重启\n")
                faulthandler.dump_traceback(file=f)
        except OSError:
            pass
        release_single_instance()      # 先放锁再拉替代进程，否则它会把锁当成"已有实例"直接退出
        try:
            subprocess.Popen(
                [sys.executable, str(HERE / "tappo_autochest.py"), "--takeover"],
                cwd=str(HERE), close_fds=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
            )
        except Exception as e:
            log(f"!! 看门狗拉起替代进程失败: {e}")
            os._exit(3)                 # 没有替代进程：按失败码退出，计划任务会照 RestartOnFailure 重启
        log(f"!! 看门狗触发：主循环停滞 {stall:.0f}s，已拉起替代进程并退出")
        os._exit(0)                     # 替代进程已在：正常退出，免得计划任务再重启出一个，变成两个守护


_watchdog_thread.heartbeat = time.monotonic()


def app_running():
    # 必须按字节比较：tasklist 在中文系统输出 GBK，若本进程带 PYTHONUTF8=1
    # （比如由 Git Bash 链启动），text=True 会把 GBK 解码崩掉 → stdout=None →
    # 误判"未在运行"（2026-11-20 排查：这正是守护反复"未在运行"拉不起应用的根因）
    try:
        out = subprocess.run(
            ["tasklist", "/FI", "IMAGENAME eq WuwaTappo.exe"],
            capture_output=True, timeout=10, creationflags=NO_WINDOW,
        ).stdout
        return b"wuwatappo.exe" in out.lower()
    except Exception:
        return False


def installer_running():
    """Tappo 更新安装器是否【正在活跃】运行。
    只认 10 分钟内启动的安装器进程——卡死/残留在后台的旧安装器（曾出现提权后
    卡住不退的 14x14 幽灵窗口）不算，避免守护被一个死进程永远卡住让路。"""
    # 用 CIM 查：Win32_Process 的 CreationDate 对提权进程也读得到（实测：提权实例的
    # 路径/命令行是空的，创建时间照常读出），提权安装器同样要让路
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "@(Get-CimInstance Win32_Process -Filter 'Name LIKE \"Wuwa Tappo%installer%\"' | "
             "Where-Object { ((Get-Date) - $_.CreationDate).TotalMinutes -lt 10 }).Count"],
            capture_output=True, timeout=15, creationflags=NO_WINDOW,
        ).stdout
        # 只关心数字结果，编码无关解码（同 app_running 的 PYTHONUTF8 坑）
        return out.decode("utf-8", errors="ignore").strip() not in ("", "0")
    except Exception:
        return False


def installer_status():
    """安装器日志里最后一条状态行 → (phase, message)，如
    ("failed", "INSTALL_FILE_REPLACE_FAILED")；读不到返回 None"""
    try:
        with open(INSTALLER_LOG, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - 4096))     # 只读末尾 4KB（负偏移在 Windows 上会报错）
            tail = f.read().decode("utf-8", errors="ignore")
    except OSError:
        return None
    last = None
    for line in tail.splitlines():
        m = re.search(r"status phase=(\S+) percent=\d+ message=(.*)$", line)
        if m:
            last = (m.group(1), m.group(2).strip())
    return last


def installer_hint():
    """接在"让路"日志后面的原因说明。安装器没提权时写不了 Program Files，等下去不会
    完成，必须把出路告诉用户（2026-12-01 v1.0.6：安装器窗口把"拒绝访问"显示成
    "文件可能被占用"，用户以为是守护碍事，卸载了开机自启也没用）"""
    st = installer_status()
    if not st or st[0] != "failed":
        return ""
    if st[1] == "INSTALL_FILE_REPLACE_FAILED":
        return ("【安装器没有管理员权限，写不了 Program Files，点\"重试安装\"也没用——"
                "双击「更新Tappo.bat」一键完成（需要点一次 UAC）】")
    return f"【安装器报错 {st[1]}——可双击「更新Tappo.bat」用管理员权限重装】"


def close_stale_installer():
    """拉起 Tappo 前调用（前提：installer_running() 已为假，即没有正在干活的安装器）：
    调试端口还被卡死的旧安装器占着就把它关掉，否则新实例抢不到端口。能占端口的只会是
    Tappo 自己拉起的普通权限安装器（继承了调试端口环境变量；手动提权运行的不带），关得掉"""
    try:
        squatting = any(is_installer_page(t.get("url")) for t in get_targets())
    except Exception:
        return
    if not squatting:
        return
    subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "Get-Process | Where-Object { $_.ProcessName -like 'Wuwa Tappo*installer*' } | "
         "ForEach-Object { Stop-Process -Id $_.Id -Force -ErrorAction SilentlyContinue }"],
        capture_output=True, timeout=15, creationflags=NO_WINDOW,
    )
    log("已关闭卡住的更新安装器（它没提权装不上，还占着调试端口），"
        "回到当前版本继续自动开箱；想完成更新：双击「更新Tappo.bat」")


def launch_app():
    """拉起应用。上次拉起失败后 RESTART_COOLDOWN（120 秒）内不再试：
    主循环里连不上就 30 秒一轮地重试，缺 RUNASINVOKER 标志这类持续失败会变成
    每 45 秒拉起一次 PowerShell 刷日志，高频弹进程毫无意义"""
    now = time.time()
    if now - _LAUNCH_STATE["last_fail"] < RESTART_COOLDOWN:
        _throttled_log("_launch_cooldown",
                       "上一次拉起 Tappo 失败了，冷却中（120 秒内不再反复拉起）", every=120)
        return
    log("Tappo 未在运行，通过 start_tappo.ps1 带调试端口启动…")
    # 标记"这是我们自己的动作"：跟随退出逻辑不能把守护自己的拉起当成用户关宠物
    connect_with_retry._our_action_ts = time.time()
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(LAUNCHER)],
            timeout=60, capture_output=True, creationflags=NO_WINDOW,
        )
        if r.returncode != 0:
            # 脚本会在没装 Tappo、或兼容性标志没设置时拒绝启动（后者会弹 UAC 且带不上调试端口）。
            # 它的输出是纯 ASCII 英文，原样转出来就能看懂原因
            why = (r.stdout + r.stderr).decode("ascii", errors="replace").strip()
            log(f"启动脚本失败（退出码 {r.returncode}）：{why or '没有任何输出'}")
        time.sleep(12)
        if app_running():
            _LAUNCH_STATE["last_fail"] = 0.0    # 拉起成功：清掉失败冷却
        else:
            _LAUNCH_STATE["last_fail"] = time.time()
        log(f"启动命令已执行，进程存在: {app_running()}")
    except Exception as e:
        log(f"启动失败: {e}")
        _LAUNCH_STATE["last_fail"] = time.time()


STATE_JS = r"""
(() => {
  const pinia = document.querySelector('#app').__vue_app__
    ? document.querySelector('#app').__vue_app__._context.config.globalProperties.$pinia
    : null;
  if (!pinia) return null;
  const s = pinia.state.value.GlobalState;
  const u = s && s.userInfo;
  return {
    loggedIn: !!u,
    balance: u ? (u.total_click_count - u.total_click_consume) : null,
    total: u ? u.total_click_count : null,
    local: s ? s.localClickCount : 0,
    leftReadyAt: u ? u.left_treasure_chest : null,
    rightReadyAt: u ? u.right_treasure_chest : null,
    display: (document.querySelector('.pet-info .text') || {}).textContent || null,
  };
})()
"""

BUTTONS_JS = r"""
(() => {
  const out = [];
  for (const side of ['left', 'right']) {
    const btn = document.querySelector('.reward-anchor--' + side + ' button.reward-btn');
    if (btn) out.push({
      side,
      disabled: btn.disabled,
      busy: btn.getAttribute('aria-busy') === 'true',
      cls: btn.className,
    });
  }
  return out;
})()
"""


def read_state(cdp):
    try:
        st = cdp.eval(STATE_JS)
        return st if isinstance(st, dict) else None
    except Exception as e:
        log(f"读取状态失败: {e}")
        return None


def _rewards():
    """开箱记录（rewards.py）。它是"顺手一记"的功能：模块本身有问题也不该拖累开箱，所以用到时才导入"""
    try:
        import rewards
        return rewards
    except Exception:
        return None


def _read_popup(cdp):
    """读一眼奖励弹窗；读不到、模块有问题都返回 None"""
    mod = _rewards()
    try:
        return mod.read_popup(cdp) if mod else None
    except Exception:
        return None


def _record_opening(cdp, side, api, popup, ts, bag=None, refresh=True):
    """开箱成功后：把这一箱开了什么写进本地记录，顺手存一份背包快照（页面刷新背包的响应已经到手的话），
    再刷新战报网页（如果用户生成过；refresh=False 时这一步留给调用方批末合并做）。
    到这里开箱已经完成，所以后面出任何错都只记一行日志。返回 (给日志看的一句话, 出错说明或 None)"""
    mod = _rewards()
    if mod is None:
        return "未记录（rewards.py 加载失败，见下）", "开箱记录模块 rewards.py 加载失败，这一箱没有记下内容"
    text, err, _ = mod.record_opening(cdp, side, api=api, popup=popup, ts=ts)
    if bag is not None:
        try:
            mod.save_bag(bag, time.time())       # 先存快照再刷新战报，战报里才是最新的背包
        except Exception as e:
            log(f"背包快照没存上（不影响开箱）：{e!r}")
    if err is None and refresh:
        try:
            import report
            report.refresh_if_exists()
        except Exception as e:
            log(f"刷新战报网页失败（不影响开箱）：{e!r}")
    return text, err


def _valid_number(value):
    """是不是一个可比较的数字（布尔不算）：余额基线用"""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_valid_ts(value):
    """页面时间戳字段是不是一个有效数字（布尔不算）：ReadyAt 是毫秒时间戳"""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _comparable_reading(before, after, side):
    """点击后的读数和点击前基线是否「同字段可比」：余额、该侧 ReadyAt，至少一对在
    两边都有效。只有拿到了可比读数才算「解除未知」——只有 loggedIn 而比较字段全缺的
    读数无从核对开没开成，仍然算末次未知"""
    bal = _valid_number(before.get("balance")) and _valid_number(after.get("balance"))
    ts = _is_valid_ts(before.get(f"{side}ReadyAt")) and _is_valid_ts(after.get(f"{side}ReadyAt"))
    return bal or ts


def _ready_at_advanced(before, after, side):
    """该侧 ReadyAt「双时间戳均有效且前进」才采信为开箱成功。
    只看"变了/非空"不行：点击前读取超时时 before 变成空表，页面里躺着的旧非空
    ReadyAt 会被当成"动了"，照样误报成功、写假历史、静默近半小时（2026-11-30 实发生过）"""
    key = f"{side}ReadyAt"
    old, new = before.get(key), after.get(key)
    return _is_valid_ts(old) and _is_valid_ts(new) and new > old


def _apply_call_budget(cdp, left):
    """把之后的 CDP 调用超时压到剩余预算内（开箱 12 秒窗口），返回还能不能等。
    不设保底秒数：一轮里的每次调用都只花当下剩余的预算，多次调用累计也不会
    把 12 秒窗口拖成十几秒。假连接（测试桩）没有 timeout 属性，不限制"""
    if left <= 0:
        return False
    timeout = getattr(cdp, "timeout", None)
    if isinstance(timeout, (int, float)):
        cdp.timeout = min(timeout, left)
    return True


def open_one(cdp, side, refresh_report=True):
    """点击宝箱按钮并核对开箱记录（余额扣减/就绪时间戳变化）。
    refresh_report=False 时开箱成功后不逐箱刷新战报（守护的双箱循环批末合并刷一次）。
    没有记录就再点一次，最多 3 次。返回 (是否成功, 详情, 原因)，原因有四种：
      ok      开成了
      logout  登录态【显式】没了（loggedIn 读出来是 False：令牌过期，或页面正在重载）
              ——不是点击的错，不能退避
      error   调试连接本身出异常/读不到有效状态（超时、返回 None、字段缺失的"未知"）
              ——同上，重连后要立刻能开；绝不把未知当掉线，也绝不写假历史报假成功
      noop    页面正常、登录正常，点了却没开（网络超时等）——只有这种才进退避阶梯

    点击前必须先读到有效的登录基线（before）：读不到就不点（error），显式掉登录也不点
    （logout）。第一次确认扣款/成功就锁定那份 after 快照，宽限期内不再重读状态——免得
    随后的读取超时把已确认的成果翻成 error/logout。整轮等待用单调时钟预算控制，
    单次 CDP 调用的超时不会突破 12 秒开箱窗口。

    等待的这十几秒里顺手收集"这一箱开了什么"（页面自己发出的开箱请求的响应 + 奖励弹窗），
    开成之后记进本地文件；页面开箱后自己刷新背包的响应也顺手收下来，存成战报里「收集与合成」
    用的背包快照。收集不到不影响开箱，只是这一箱记成"未识别" """
    before = read_state(cdp)
    if before is None or not isinstance(before.get("loggedIn"), bool):
        # 基线都没有就点击 = 闭眼扣款：点了没开成也认不出，只能靠假历史硬凑
        return False, (f"点击前读取状态失败或登录字段缺失[{side}]（调试连接问题，不退避，稍后自动重试）"), "error"
    if before.get("loggedIn") is False:
        return False, (f"点击前已确认掉登录[{side}]——不点击、不退避；在桌宠上重新登录后守护立刻恢复"), "logout"
    if not (_valid_number(before.get("balance")) or _is_valid_ts(before.get(f"{side}ReadyAt"))):
        # 只有 loggedIn 没有可比较的基线（余额和该侧 ReadyAt 都无效）也是闭眼扣款：
        # 点了之后无论余额还是时间戳都无从核对，成功与否全靠猜
        return False, (f"点击前读不到可比较基线（余额与该侧就绪时间都无效）[{side}]"
                       f"（调试连接问题，不退避，稍后自动重试）"), "error"
    capture = None
    orig_timeout = getattr(cdp, "timeout", None)
    try:
        mod = _rewards()
        if mod:
            try:
                capture = mod.OpenCapture(cdp)
                capture.start()        # 要在点击之前打开 Network 域，才看得到页面自己发出的开箱请求
            except Exception:
                capture = None
        # 点击前先看一眼弹窗：已经有一个弹窗挂在页面上时，点击后读到和它一模一样的
        # 内容多半是上一箱的旧弹窗（双箱相隔几秒、弹窗停留 2.5 秒，会串箱）——不采信，
        # 这一箱的内容以接口响应为准（弹窗只在接口没有时兜底）
        stale_popup = _read_popup(cdp)
        for attempt in range(1, 4):
            note = ""                # 每次尝试重开一份：别把上一轮的 no-button 说明带到这一轮
            last_unknown = True      # 点击后还没拿到任何可比读数前默认"未知"：慢点击把预算耗在
                                     # 弹窗/接口上、一次 read_state 都没做时，绝不当成"点了没反应"
            budget_deadline = time.monotonic() + OPEN_WAIT_SEC

            def budget_left():
                """剩余预算现算现用：同一 tick 里的多次调用共享同一个不断减少的余额，
                谁也不能拿上一次算好的旧余量再花一遍"""
                return budget_deadline - time.monotonic()

            if not _apply_call_budget(cdp, budget_left()):
                return False, (f"点击前预算已耗尽[{side}]（调试连接问题，不退避）"), "error"
            try:
                clicked = cdp.eval(f"""
                  (() => {{
                    const btn = document.querySelector('.reward-anchor--{side} button.reward-btn');
                    if (!btn || btn.disabled) return 'no-button';
                    btn.click();
                    return 'clicked';
                  }})()
                """)
            except Exception as e:
                return False, f"点击异常[{side}]（调试连接问题，不退避，稍后自动重试）: {e}", "error"
            if clicked != "clicked":
                # 按钮没了多半是上一次点击正在处理，交给下面的核对等待
                note = f"按钮不存在或不可点({clicked})"

            # 等最多 12 秒看有没有开箱记录（每 2 秒核对一次）。这期间每 0.4 秒读一次页面，
            # 顺便看奖励弹窗（只停留约 2.5 秒）和开箱接口的响应
            found_tick = found_at = None
            after = api = popup = None
            for tick in range(1, int(OPEN_WAIT_SEC / OPEN_POLL_SEC) + 1):
                time.sleep(min(OPEN_POLL_SEC, max(0.0, budget_left())))   # 睡眠也不越过截止时间
                if popup is None or not popup.get("label"):
                    if _apply_call_budget(cdp, budget_left()):
                        snap = _read_popup(cdp)
                        if snap and (snap.get("label") or popup is None) \
                                and (stale_popup is None or snap != stale_popup):
                            popup = snap            # 优先留带"新增/重复"标签的那一眼；和点击前
                                                    # 一模一样的弹窗是旧弹窗，不采信
                if capture is not None:
                    try:
                        if _apply_call_budget(cdp, budget_left()):
                            api = capture.poll(deadline=budget_deadline) or api
                    except Exception:
                        pass
                # 已确认开箱成功后不再重读状态（after 已锁定），只有还没确认时才核对
                if tick % STATE_EVERY_TICKS == 0 and after is None:
                    if not _apply_call_budget(cdp, budget_left()):
                        note = "本轮预算用尽"
                        break
                    snap = read_state(cdp)
                    if snap is None or not isinstance(snap.get("loggedIn"), bool):
                        # 未知：不误判掉线，留在预算内下一轮重读
                        note = "读取状态超时/字段缺失（未知，不判掉线）"
                        last_unknown = True
                        continue
                    if snap.get("loggedIn") is False:
                        # 显式掉登录的判断必须排在可比性检查之前：真实 STATE_JS 掉登录时
                        # balance 和两侧 ReadyAt 全是 null，先判可比性会把这里变成死代码，
                        # 白等 12 秒报 error，重连后还要连点三次误报 noop
                        return False, (f"点击后登录态失效[{side}]（令牌过期掉登录，或页面正在重载）——"
                                       f"不退避；在桌宠上重新登录后守护立刻恢复"), "logout"
                    if not _comparable_reading(before, snap, side):
                        # 读数有效但比较字段缺失（只有 loggedIn）：无从核对，仍算未知
                        note = "读数缺少可比字段（余额/就绪时间缺失，仍算未知）"
                        last_unknown = True
                        continue
                    last_unknown = False
                    consume_moved = (_valid_number(snap.get("balance")) and _valid_number(before.get("balance"))
                                     and snap["balance"] < before["balance"])
                    ts_moved = _ready_at_advanced(before, snap, side)
                    # 只记第一次确认的时刻：每次核对都会再看到"余额动了"，要是回回都刷新，
                    # 下面的"最多再等 3 秒"就永远等不到头，会把 12 秒等满，记下的开箱时刻也晚好几秒
                    if (consume_moved or ts_moved) and found_tick is None:
                        found_tick, found_at = tick, time.time()
                        after = snap     # 锁定确认态基线：之后宽限期里再超时/异常也不翻盘
                    # 状态查询之后立即 poll（含刚确认开箱的那一拍——那正是最该捞响应的时候）：
                    # 开箱/背包的响应常常正好在这时候落地，take_events 自己不读 socket，
                    # 得靠 poll 里带短预算的 drain 捞进来。放在分支末尾、不再判 after：
                    # 条件写反会让确认那一拍恰好跳过 poll
                    if capture is not None:
                        try:
                            if _apply_call_budget(cdp, budget_left()):
                                api = capture.poll(deadline=budget_deadline) or api
                        except Exception:
                            pass
                # 确认开成之后：弹窗和接口响应都到手了就走；还差一样就再等一小会儿（最多 3 秒）
                if found_tick is not None and ((popup is not None and api is not None)
                                              or tick - found_tick >= int(POPUP_GRACE_SEC / OPEN_POLL_SEC)):
                    break
                if time.monotonic() >= budget_deadline and found_tick is None:
                    break                # 单调时钟预算用尽：绝不让等待突破 12 秒窗口
            if orig_timeout is not None:
                try:
                    cdp.timeout = orig_timeout     # 预算期钳小的超时别带进后面的背包等待
                except Exception:
                    pass
            if found_tick is not None:
                # 开箱已经完成。页面会紧接着自己刷新一次背包：再多等最多 2 秒把那条响应收下来，
                # 战报的「收集与合成」靠它。等多久都不影响开箱，也不改变下一箱的时间
                bag = None
                if capture is not None:
                    try:
                        bag_deadline = time.monotonic() + BAG_WAIT_SEC   # 背包等待自己的绝对截止时间
                        got_first = False
                        # 多给一轮：页面开一箱常刷两次背包（第二份才是最新的），第一份到手后
                        # 还要再等一个间隔收第二份——poll 会把后到的覆盖成 self.bag；一个间隔
                        # 没有更新就收工。轮数有界，绝不无限自旋
                        for _ in range(int(BAG_WAIT_SEC / OPEN_POLL_SEC) + 1):
                            if capture.bag is not None:
                                if got_first:
                                    break    # 一个间隔过去没有更新：收工
                                got_first = True
                            left = bag_deadline - time.monotonic()
                            if left <= 0:
                                break
                            time.sleep(min(OPEN_POLL_SEC, left))
                            api = capture.poll(deadline=bag_deadline) or api   # 等背包期间迟到的
                                                                              # 开箱 API 也收进来
                        bag = capture.bag
                    except Exception:
                        bag = None
                text, err = _record_opening(cdp, side, api, popup, found_at, bag=bag,
                                            refresh=refresh_report)
                if err:
                    log(err)
                # "下次可开"按本地冷却估算。页面里的 *_treasure_chest 字段不能用：
                # 实测它不随每次开箱刷新，会停在旧值上
                ready = found_at + CHEST_COOLDOWN_SEC
                detail = (f"开箱成功[{side}] 字元 {before.get('balance')}→{after.get('balance')}，"
                          f"约 {datetime.fromtimestamp(ready):%H:%M} 后可再开；奖励：{text}；"
                          f"静默到 {datetime.fromtimestamp(ready - WATCH_LEAD_SEC):%H:%M:%S} "
                          f"再以15秒节奏盯下一箱")
                # 记录本次开箱时刻，作为下次盯箱窗口的排程基线
                open_one.last_open[side] = found_at
                save_watch_state()
                return True, detail, "ok"
            note = note or f"第{attempt}次点击后12秒内未见开箱记录"
            if last_unknown:
                # 最后一次状态观察是"未知"（先正常后超时也算）：这箱开没开成说不准，
                # 盲目再点一次可能双开一箱，报 noop 进退避更是在装没事——直接按连接问题
                # 返回 error，重连后从页面状态重新判断
                return False, (f"{note}[{side}]（末次状态未知，不盲重点击、不退避，重连后立即重试）"), "error"
            if attempt < 3:
                log(f"宝箱[{side}] {note}，没有记录就再点一次…")
    finally:
        if capture is not None:
            try:
                # 收尾（Network.disable 等）也受极短超时约束：预算已耗尽的一轮绝不再
                # 陪默认的 15 秒，最多 2 秒收不回来就作罢（下一轮重连自然会关掉）
                _apply_call_budget(cdp, 2.0)
                capture.stop()             # Network 域只在开箱的这一小段里开着
            except Exception:
                pass
        if orig_timeout is not None:
            try:
                cdp.timeout = orig_timeout
            except Exception:
                pass
    # 走到这里 = 三次尝试期间状态读数都正常、只是没开成：真正的"点击未生效"，进退避
    return False, (f"连续3次点击均未记录开箱[{side}]（点击前 balance={before.get('balance')}），"
                   f"多半是网络超时，稍后自动重试"), "noop"


open_one.last_open = {"left": 0.0, "right": 0.0}

WATCH_STATE_FILE = HERE / "tappo_watch_state.json"


def save_watch_state():
    """开箱时刻存盘：守护/电脑重启后无需重新摸 30 分钟节奏。
    读改写：文件里还有别的键（Farmer 的当日计数）时一并保留"""
    try:
        try:
            data = json.loads(WATCH_STATE_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        data.update(open_one.last_open)
        WATCH_STATE_FILE.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass


def load_watch_state():
    try:
        data = json.loads(WATCH_STATE_FILE.read_text(encoding="utf-8"))
        for k, v in data.items():
            if k in open_one.last_open and isinstance(v, (int, float)) and v > 0:
                open_one.last_open[k] = v
        got = {s: (f"{datetime.fromtimestamp(t):%H:%M}" if t else "无基线")
               for s, t in open_one.last_open.items()}
        log(f"已载入开箱时刻基线: {got}")
    except FileNotFoundError:
        pass
    except Exception as e:
        log(f"开箱基线文件读取失败（忽略，重新摸节奏）: {e}")


def chest_watch_needed():
    """是否该查宝箱按钮：任一侧还没有开箱基线（刚启动），或任一侧已进入
    29 分 45 秒盯箱窗口。其余时间完全不动宝箱。"""
    now = time.time()
    for t in open_one.last_open.values():
        if not t or now >= t + CHEST_COOLDOWN_SEC - WATCH_LEAD_SEC:
            return True
    return False


def next_sleep():
    """主循环睡眠秒数：盯箱窗口内 15 秒一查；静默期睡到最近的盯箱起点，
    但最多 INFRA_POLL_SEC 醒一次做基础巡检（连接存活/掉登录/攒字元）。"""
    now = time.time()
    due_at = [t + CHEST_COOLDOWN_SEC - WATCH_LEAD_SEC
              for t in open_one.last_open.values() if t]
    if not due_at or now >= min(due_at):
        return WATCH_POLL_SEC
    return max(1.0, min(INFRA_POLL_SEC, min(due_at) - now))


INCR_JS_TMPL = r"""
(() => {
  const pinia = document.querySelector('#app').__vue_app__._context.config.globalProperties.$pinia;
  const store = pinia._s.get('GlobalState');
  for (let i = 0; i < %d; i++) store.incrementLocalClickCount();
  return pinia.state.value.GlobalState.localClickCount;
})()
"""


class Farmer:
    """自动攒字元：调页面 store 的 incrementLocalClickCount，随周期上报入账。
    带拟人速率、单日上限、以及“攒了但总数不涨”的停滞检测（看服务端入账总数，
    而不是本地待入账计数——持续攒时本地计数几乎永远非零，不能作为停滞信号）。"""

    def __init__(self):
        self.day = datetime.now().strftime("%Y-%m-%d")
        self.farmed_today = 0
        self.last_total = None       # 上次观察到的服务端入账总数
        self.farmed_since_move = 0   # 总数上次增长以来累计攒了多少
        self.disabled_reason = None
        self.load_state()            # 同日重启：把今天的计数读回来（日限不因重启翻倍）

    STATE_KEY = "farm"          # watch state 文件里的键：当日计数存这里

    def _roll_day(self):
        today = datetime.now().strftime("%Y-%m-%d")
        if today != self.day:
            self.day = today
            self.farmed_today = 0
            self.farmed_since_move = 0      # 跨天也清停滞累计：服务端半夜入账是常态，别拿昨天的账判今天的停滞
            self.disabled_reason = None
            log("新的一天，自动攒字元计数已重置")
            self.save_state()

    def save_state(self):
        """当日攒了多少次存进 watch state 文件（读改写、保留其它键）：守护同日重启
        不把日限计数归零——归零了等于日限翻倍"""
        try:
            try:
                data = json.loads(WATCH_STATE_FILE.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            if not isinstance(data, dict):
                data = {}
            data[self.STATE_KEY] = {"day": self.day, "count": self.farmed_today}
            WATCH_STATE_FILE.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            pass

    def load_state(self):
        """启动时把同日的计数读回来（别的日子的不要）"""
        try:
            data = json.loads(WATCH_STATE_FILE.read_text(encoding="utf-8"))
            farm = data.get(self.STATE_KEY) if isinstance(data, dict) else None
            if isinstance(farm, dict) and farm.get("day") == self.day \
                    and isinstance(farm.get("count"), int) and farm["count"] > 0:
                self.farmed_today = farm["count"]
                log(f"已载入今日攒字元计数: {self.farmed_today}（日限 {FARM_MAX_PER_DAY}）")
        except (OSError, ValueError, AttributeError):
            pass

    def effective_balance(self, state):
        local = state.get("local") or 0
        return (state.get("balance") or 0) + local

    def chunk(self, cdp, seconds):
        """在一次轮询周期内以拟人速率攒一小批，返回本次增加的次数。
        节奏：每 0.7~1.4 秒攒 2~6 次，平均约 3.8 次/秒，相当于手速点击。
        每一批都按剩余日限截断（攒够日限立刻收手），末次的歇息也钳在本轮剩余时间里；
        返回值只算【返回时刻所在日子】攒的量：末批 eval 或末次 sleep 里跨了午夜，
        昨天攒的量不会加回今天 farmed_since_move 停滞账"""
        import random
        added_today = {}               # 按天分账：跨午夜的小批各记各的日子
        end = time.time() + seconds
        while True:
            self._roll_day()           # 每小批开始前看一眼换日
            if time.time() >= end:
                break
            n = min(random.randint(2, 6), max(0, FARM_MAX_PER_DAY - self.farmed_today))
            if n <= 0:
                break                  # 今天的日限攒满了
            try:
                cdp.eval(INCR_JS_TMPL % n)
            except Exception as e:
                log(f"攒次数调用失败: {e}")
                break
            self.farmed_today += n
            added_today[self.day] = added_today.get(self.day, 0) + n   # 记进【这一批所在的日子】
            self.save_state()          # sleep 之前就落盘：sleep 中断/守护重启不丢这一轮的计数
            time.sleep(min(random.uniform(0.7, 1.4), max(0.0, end - time.time())))
            self._roll_day()           # sleep 里跨了午夜：日期当场翻页，下一批从新一天起算
        self._roll_day()               # 返回监督前再核一次：末次休眠跨午夜时不拿旧日期对账
        return added_today.get(self.day, 0)

    def supervise(self, state, added):
        """入账监督：服务端总数在涨=正常；攒了很多总数却不动=真停滞，停止并告警。
        总数恢复增长时自动解除停滞。"""
        total = state.get("total")
        if total is None:
            return
        if self.last_total is None or total > self.last_total:
            if self.disabled_reason and self.last_total is not None:
                log(f"入账已恢复（总数 {self.last_total}→{total}），自动攒字元重新启用")
                self.disabled_reason = None
            self.last_total = total
            self.farmed_since_move = 0
            return
        # 总数没涨
        self.farmed_since_move += added
        if (not self.disabled_reason
                and self.farmed_since_move >= FARM_STALL_LIMIT_CLICKS):
            self.disabled_reason = (f"攒了 {self.farmed_since_move} 次但服务端总数始终没涨"
                                    f"（总数停在 {total}），已停止自动攒——"
                                    f"可能活动结束/被服务端拒绝，请检查")
            log("!! " + self.disabled_reason)

    def observe(self, state):
        """每轮巡检都调（不管当前是否在攒）：只看服务端入账总数，一旦恢复增长就
        解除停滞。以前的"恢复"分支写在 supervise 里，而 supervise 只在攒字元时才被调用——
        被停掉后就不再攒，等于永远恢复不了，只能等跨天或重启"""
        total = state.get("total")
        if total is None or self.last_total is None:
            return
        if total > self.last_total:
            self.last_total = total
            self.farmed_since_move = 0
            if self.disabled_reason:
                log(f"入账已恢复（服务端总数涨到 {total}），自动攒字元重新启用")
                self.disabled_reason = None

    def reset_supervision(self):
        """掉登录→重新登录后调用：账号状态整体刷新，旧的入账监督基线作废；
        若之前被判定停滞也一并解除，给一次重新开始的机会"""
        self.last_total = None
        self.farmed_since_move = 0
        if self.disabled_reason:
            self.disabled_reason = None
            log("重新登录后重置入账监督，自动攒字元重新启用")

    def want_farm(self, state):
        self._roll_day()
        if self.disabled_reason:
            return False
        if not FARM_ENABLE:
            return False
        if self.farmed_today >= FARM_MAX_PER_DAY:
            return False
        return self.effective_balance(state) < FARM_TOP_UP_TO


def farm_budget(watch, loop_t0):
    """本轮还允许攒多少秒。静默期用完整的 FARM_CHUNK_SEC；盯箱期必须保证
    「每 15 秒查一次按钮」，所以只攒到本轮 15 秒周期快用完为止（且不超过 FARM_WATCH_CHUNK_SEC）。"""
    if not watch:
        return FARM_CHUNK_SEC
    used = time.time() - (loop_t0 or time.time())
    return max(0.0, min(FARM_WATCH_CHUNK_SEC, WATCH_POLL_SEC - used - 1.0))


def farm_phase(cdp, farmer, state, seconds=None):
    """攒字元阶段：趁宝箱冷却期提前补满，本周期内攒 seconds 秒"""
    if seconds is None:      # 调用时才取默认值：config.json 可能改过 FARM_CHUNK_SEC
        seconds = FARM_CHUNK_SEC
    if seconds <= 0:
        return state
    eff = farmer.effective_balance(state)
    need = FARM_TOP_UP_TO - eff
    log(f"提前补字元（当前 {eff} → 目标 {FARM_TOP_UP_TO}，差 {need}，今日已攒 {farmer.farmed_today}）")
    added = farmer.chunk(cdp, seconds=seconds)
    if added:
        st = read_state(cdp) or state
        farmer.supervise(st, added)
        return st
    return state


class Backoff:
    """按宝箱侧记录"点击未生效"的退避。阶梯式 60→180→600 秒；某侧开箱成功、
    或 30 分钟内没再失败，就回到第一级。掉登录/连接异常不进这里（见 open_one）。"""

    def __init__(self):
        self.until = {}      # side -> 退避到期时刻
        self.level = {}      # side -> 已连续失败次数
        self.last_fail = {}  # side -> 上次失败时刻

    def blocked(self, side, now=None):
        return self.until.get(side, 0) > (now or time.time())

    def record_failure(self, side):
        """记一次失败，返回这次要退避多少秒"""
        now = time.time()
        if now - self.last_fail.get(side, 0) > BACKOFF_RESET_SEC:
            self.level[side] = 0
        self.last_fail[side] = now
        step = min(self.level.get(side, 0), len(FAIL_BACKOFF_STEPS) - 1)
        self.level[side] = step + 1
        self.until[side] = now + FAIL_BACKOFF_STEPS[step]
        return FAIL_BACKOFF_STEPS[step]

    def record_success(self, side):
        for d in (self.until, self.level, self.last_fail):
            d.pop(side, None)

    def clear(self):
        """重新登录时调用：之前的退避不作数"""
        for d in (self.until, self.level, self.last_fail):
            d.clear()


def cycle(cdp, once=False, backoff=None, farmer=None, watch=None, loop_t0=None, refresh_report=True):
    """一轮检查；返回是否开了箱。
    watch/loop_t0 由主循环传入（本轮是否盯箱、本轮起始时刻），用于控制本轮攒字元时长。
    refresh_report=True（默认）时：循环里每箱开完不逐箱刷新战报，批末开了箱才合并刷一次——
    双箱同开时少刷一遍 400KB 的网页，也不会漏掉第二箱（不做 mtime 节流）"""
    state = read_state(cdp)
    if not state or not state.get("loggedIn"):
        # 页面启动初期 userInfo 尚未加载，单次读不到≠掉登录：连续 3 轮（约45秒）
        # 都读不到才判定真掉登录，避免误报
        cycle._logged_out_streak = getattr(cycle, "_logged_out_streak", 0) + 1
        if cycle._logged_out_streak >= 3:
            cycle._was_logged_out = True
            now = time.time()
            if now - getattr(cycle, "_logged_out_at", 0) > 600:
                cycle._logged_out_at = now
                log("!! Tappo 已掉登录（连续3轮读不到登录态，多为令牌过期）——"
                    "请在桌宠上重新登录，登录后守护自动恢复")
        return False
    cycle._logged_out_streak = 0
    cycle._logged_out_at = 0.0       # 登录成功：清掉掉线告警的 600 秒节流基准，下一次独立掉线立刻能报
    if getattr(cycle, "_was_logged_out", False):
        # 掉登录后重新登录上了：清掉退避和入账监督的旧状态，立刻恢复自动开箱
        # （2026-11-16、11-23 踩坑：掉登录被算成"点击未生效"而退避 10 分钟，
        #   用户登录后只能干等退避到期）
        cycle._was_logged_out = False
        if backoff is not None:
            backoff.clear()
        if farmer is not None:
            farmer.reset_supervision()
        log("登录态已恢复，守护继续自动开箱（此前的退避已清空）")
    if farmer is not None:
        farmer.observe(state)

    balance = state.get("balance")
    if balance is None:
        # 兜底用界面显示值
        try:
            balance = int(str(state.get("display") or "0").strip() or 0)
        except ValueError:
            balance = 0

    if watch is None:
        watch = once or chest_watch_needed()
    btns = (cdp.eval(BUTTONS_JS) or []) if watch else []
    if not btns:
        if farmer and farmer.want_farm(state):
            state = farm_phase(cdp, farmer, state, seconds=farm_budget(watch, loop_t0))
            bal = farmer.effective_balance(state)
            if bal >= FARM_TOP_UP_TO:
                log(f"攒够了：有效字元 {bal}，等待下个宝箱")
        elif watch:
            # 盯箱窗口内还没见着按钮（就绪时间略有漂移/用户手点过）
            _throttled_log("_watch_wait",
                           f"盯箱中暂未见按钮 | 字元 {balance} (+{state.get('local') or 0} 待入账)",
                           every=60)
        else:
            # 静默期：不查宝箱，只留一条节流的状态日志
            parts = []
            for s, t in open_one.last_open.items():
                if t:
                    parts.append(f"{s}箱 {datetime.fromtimestamp(t + CHEST_COOLDOWN_SEC - WATCH_LEAD_SEC):%H:%M} 起盯")
                else:
                    parts.append(f"{s}箱 无基线")
            _throttled_log("_quiet_status",
                           f"静默巡检（其余时间不动）| 字元 {balance} (+{state.get('local') or 0} 待入账) | "
                           + " | ".join(parts), every=QUIET_LOG_SEC)
        return False

    opened = False
    now = time.time()
    for b in btns:
        side = b["side"]
        if backoff is not None and backoff.blocked(side, now):
            # 退避期间每 15 秒都会走到这里，提示节流成每分钟一条
            _throttled_log(f"_backoff_{side}",
                           f"宝箱[{side}]点击未生效，"
                           f"{datetime.fromtimestamp(backoff.until[side]):%H:%M:%S} 再试", every=60)
            continue
        if b.get("disabled") or b.get("busy"):
            log(f"宝箱[{side}]正在处理中(busy/disabled)，跳过")
            continue
        if balance is None:
            # 状态读取不全时键在、值是 None：拿它去比较会 TypeError 打断主循环
            log(f"宝箱[{side}]字元余额未知（本轮状态读取不全），先不点这一侧")
            continue
        if balance < CLICK_COST:
            log(f"宝箱[{side}]已就绪但字元不足（{balance} < {CLICK_COST}）")
            if farmer and farmer.want_farm(state):
                state = farm_phase(cdp, farmer, state, seconds=farm_budget(watch, loop_t0))
                balance = farmer.effective_balance(state)
                log(f"自动攒后有效字元 {balance}")
            if balance < CLICK_COST:
                log("仍不足，下一轮继续攒 —— 打字/点击桌宠也能攒字元")
                continue
        ok, detail, reason = open_one(cdp, side, refresh_report=False)
        log(detail)
        if ok:
            opened = True
            if backoff is not None:
                backoff.record_success(side)
            # 首箱结束后重读状态：读不到、或已经掉登录，本轮绝不再试另一侧
            fresh = read_state(cdp)
            if fresh is None or not fresh.get("loggedIn"):
                break
            state = fresh
            if state.get("balance") is not None:
                balance = state["balance"]
        elif reason == "noop":
            # 点了没开成（有记录的原因只有网络超时）：阶梯退避，第一次只等 60 秒
            wait = (backoff.record_failure(side) if backoff is not None
                    else FAIL_BACKOFF_STEPS[0])
            log(f"宝箱[{side}]{wait} 秒后重试")
        elif reason in ("logout", "error"):
            # 掉登录/连接异常：立即停止本轮，不再对另一侧点击
            break
        # logout / error：不退避——重新登录、重连之后下一轮就会再试
        if once:
            break
    if opened and refresh_report:
        try:                                  # 批末合并刷新一次战报（本轮两箱只刷一遍，一箱也不少）
            import report
            report.refresh_if_exists()
        except Exception as e:
            log(f"刷新战报网页失败（不影响开箱）：{e!r}")
    return opened


def _launch_and_connect():
    """应用不在时：更新期让路 / 跟随退出判断 / 清理卡死的安装器 / 拉起应用再连一次。
    连上返回 CDP（并清零失联计数），否则 None"""
    if installer_running():
        _throttled_log("_installer_wait",
                       "检测到 Tappo 更新安装器正在运行，守护让路等待更新完成…" + installer_hint())
        return None
    if (FOLLOW_EXIT and should_follow_exit.ever_connected
            and time.time() - connect_with_retry._our_action_ts >= 150):
        # 曾经连上过、应用不在了、又不是我们自己刚关的：是用户关掉了桌宠。不复活，
        # 交给 main 那边连续确认几轮后跟随退出。这个判断必须在拉起之前——
        # 之前的版本把它放在拉起之后，结果从来没生效过，桌宠关掉 30 秒就被拉回来
        return None
    close_stale_installer()
    launch_app()
    time.sleep(3)
    try:
        cdp = CDP()
        connect_with_retry._fail_streak = 0
        return cdp
    except Exception as e:
        if not isinstance(e, PortUnavailable):
            # 拉起之后连不上但不是「端口不可达」（目标待定、握手失败……都算）：端口
            # 方向是活的，旧计数（拉起前攒下的端口失联轮数）必须清零，留着会误触发接管强杀
            connect_with_retry._fail_streak = 0
        log(f"启动后仍连不上调试端口: {e}")
        return None


def connect_with_retry():
    """连接 CDP；应用没起就拉起；端口不在则提示。
    失联计数只数【连续的端口不可达】（cdp.PortUnavailable：回环上根本没有监听）——
    目标页未就绪、WebSocket 握手失败这类「端口还活着」的毛病一概不累计，还会把旧计数
    清零：端口断两次→目标待定→再断一次，或连着三次握手失败，都不许当成连续端口
    失联去强杀应用。连续端口不可达到 PORT_FAIL_TAKEOVER_AFTER 轮才考虑接管；
    连接成功即清零"""
    try:
        cdp = CDP()
    except PortUnavailable:
        connect_with_retry._fail_streak += 1       # 只有「端口不可达」这一类累计
    except Exception as e:
        connect_with_retry._fail_streak = 0        # 目标未就绪/握手失败：端口还在应答，不算失联
        if app_running() and _TARGET_PENDING_MARK in str(e):
            # 目标页尚未就绪：端口应答正常，只是宠物页还没挂上（应用启动初期）。
            # 等下一轮重新选择目标即可，绝不杀应用
            _throttled_log("_target_wait",
                           "应用在运行，调试端口上还没挂出宠物页面，等页面就绪…", every=120)
            return None
        if not app_running():
            return _launch_and_connect()
        _throttled_log("_handshake_wait",
                       "调试端口在应答但连接没建立（握手失败或页面正在切换），稍后重试…", every=120)
        return None
    else:
        connect_with_retry._fail_streak = 0
        return cdp
    # 走到这里 = 这一轮是端口不可达
    if not app_running():
        return _launch_and_connect()
    # 进程在但端口不通：可能是更新后被提权拉起的实例，或用户手动以管理员启动
    if installer_running():
        _throttled_log("_installer_wait",
                       "Tappo 正在更新中，等待安装完成…" + installer_hint())
        return None
    if connect_with_retry._fail_streak < PORT_FAIL_TAKEOVER_AFTER:
        # 偶发失联：应用可能正在重启页面，先等它自己恢复，不急着杀应用
        _throttled_log("_port_wait",
                       f"调试端口暂不通（连续第 {connect_with_retry._fail_streak} 轮），"
                       "先等应用自己恢复，连续失联才考虑接管", every=120)
        return None
    if time.time() - connect_with_retry._last_takeover < 600:
        return None
    connect_with_retry._last_takeover = time.time()
    connect_with_retry._our_action_ts = time.time()  # 接管=我们自己杀应用，不算用户关闭
    log("Tappo 在运行但调试端口连续不通（多半是更新后被安装器以管理员拉起的实例）。"
        "尝试接管…")
    try:
        subprocess.run(["taskkill", "/F", "/IM", "WuwaTappo.exe"],
                       capture_output=True, timeout=15, creationflags=NO_WINDOW)
        time.sleep(3)
        if app_running():
            _throttled_log("_elevated_hint",
                           "无法接管：当前 Tappo 实例是管理员权限（安装器拉起的），"
                           "普通权限杀不掉，「重启守护.bat」解决不了（它同样没有管理员权限）。"
                           "请双击「更新Tappo.bat」（它会用管理员权限关掉这个实例，需要点一次 UAC），"
                           "或右键托盘图标退出一次 Tappo——"
                           "之后守护会自动以正确方式拉起并接管（每10分钟重试）。")
            return None
        launch_app()
        time.sleep(3)
        try:
            cdp = CDP()
            connect_with_retry._fail_streak = 0
            return cdp
        except Exception as e:
            if not isinstance(e, PortUnavailable):
                # 同 _launch_and_connect：接管重拉后只要不是「端口不可达」，就不是端口失联，
                # 清零旧计数
                connect_with_retry._fail_streak = 0
            log(f"重启后仍连不上: {e}")
            return None
    except Exception as e:
        log(f"重启过程异常: {e}")
        return None


_TARGET_PENDING_MARK = "找不到宠物页面目标"     # CDP() 在端口正常、只是没有宠物页时的报错原文
PORT_FAIL_TAKEOVER_AFTER = 3                  # 连续这么多轮【端口不可达】才允许接管（杀应用重拉）
connect_with_retry._last_takeover = 0.0
connect_with_retry._our_action_ts = 0.0
connect_with_retry._fail_streak = 0


def should_follow_exit():
    """用户关掉 Tappo 后，守护跟着退出（FOLLOW_EXIT，默认开；2026-11-22 用户要求，别再复活宠物）。
    分不清是用户关的还是应用自己崩了，一视同仁：想恢复就 python tappo.py start。
    仅在【曾经连接成功过】之后生效——开机自启时应用还没起属正常，要拉起而不是退出；
    守护自己刚杀/刚拉起过应用（接管流程）150 秒内不算；更新安装器在跑时不算；
    连续 3 轮（约 90 秒）确认应用真的不在了才退。"""
    if not FOLLOW_EXIT or not should_follow_exit.ever_connected:
        return False
    now = time.time()
    if now - connect_with_retry._our_action_ts < 150:
        return False
    if installer_running():
        return False
    if app_running():
        should_follow_exit.streak = 0
        return False
    should_follow_exit.streak += 1
    return should_follow_exit.streak >= 3


should_follow_exit.streak = 0
should_follow_exit.ever_connected = False


def _throttled_log(key, msg, every=600):
    """同名提示最多每 every 秒打一条，避免刷屏"""
    now = time.time()
    last = _throttled_log._ts.get(key, 0)
    if now - last > every:
        _throttled_log._ts[key] = now
        log(msg)


_throttled_log._ts = {}


def _final_report_refresh():
    """退出前补刷一次战报：批末刷新之后万一又开了箱（或刷新失败过），退出前把网页
    追上最新（文件不存在就什么都不做）"""
    try:
        import report
        report.refresh_if_exists()
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true", help="只检查一轮（测试）")
    ap.add_argument("--takeover", action="store_true",
                    help="内部用：看门狗拉起的替代进程，会多等一会儿去接手单实例锁")
    args = ap.parse_args()

    log("=" * 60)
    log("Tappo 自动开宝箱守护启动" + ("（单轮测试模式）" if args.once else ""))
    # 平时只等一下下（刚被停掉的旧实例要一点时间才放锁）；看门狗的替代进程才需要久等
    if not acquire_single_instance(wait_sec=20.0 if args.takeover else 1.5):
        if _single_lock_failed:
            # 锁没建起来（建锁失败）：和"已有实例在跑"是两回事，按错误码退出，
            # 计划任务/人工都能从退出码分清这两种"没跑起来"
            log("!! 单实例锁建立失败，守护无法确认独占运行，按错误退出（退出码 3）")
            sys.exit(3)
        log("已有守护实例在运行，本实例直接退出（同一时间只允许一个实例操作桌宠）。"
            "想重启它：python tappo.py restart；跑单轮测试前先 python tappo.py stop")
        return
    err = load_config()
    if err:
        log(f"!! 配置文件 config.json 有误，守护不启动：{err}")
        log("改好后运行 python tappo.py restart；各项含义见 python tappo.py config")
        sys.exit(2)

    last_restart = 0.0
    backoff = Backoff()
    farmer = Farmer()
    load_watch_state()
    import threading
    threading.Thread(target=_watchdog_thread, daemon=True).start()
    while True:
        _watchdog_thread.heartbeat = time.monotonic()
        cdp = None
        try:
            cdp = connect_with_retry()
            if cdp is None:
                if args.once:
                    sys.exit(1)
                if should_follow_exit():
                    log("Tappo 已被关闭（非守护所为），守护跟随退出，不再复活宠物。"
                        "想恢复：双击「重启守护.bat」或运行 python tappo.py start（会一并把宠物带起来），"
                        "或重启电脑由计划任务自动拉起。")
                    _final_report_refresh()       # 退出前把战报追上最新
                    return
                time.sleep(30)
                continue
            should_follow_exit.ever_connected = True
            if args.once:
                ok = cycle(cdp, once=True, backoff=backoff, farmer=farmer)
                sys.exit(0 if ok else 2)
            while True:
                loop_t0 = time.time()
                _watchdog_thread.heartbeat = time.monotonic()
                watch = chest_watch_needed()
                cycle(cdp, backoff=backoff, farmer=farmer, watch=watch, loop_t0=loop_t0)
                # 检查连接是否还活着（应用被关掉时 ws 会断）
                try:
                    cdp.eval("1+1")
                except Exception:
                    log("与宠物页面的连接已断开（应用可能被关闭），稍后重连…")
                    break
                if watch:
                    # 盯箱期：查按钮+攒字元+睡眠合计固定 15 秒一轮，保证查箱节奏不被攒字元拖慢
                    time.sleep(max(1.0, WATCH_POLL_SEC - (time.time() - loop_t0)))
                else:
                    time.sleep(next_sleep())
        except KeyboardInterrupt:
            log("收到退出信号，bye")
            _final_report_refresh()               # 退出前把战报追上最新
            return
        except Exception:
            log("未捕获异常:\n" + traceback.format_exc())
        finally:
            # 退出/异常/--once/断线重连，全部路径都把 WebSocket 礼貌关掉，
            # 别在 Chromium 侧留僵尸 DevTools 会话
            if cdp is not None:
                try:
                    cdp.close()
                except Exception:
                    pass
        if args.once:
            sys.exit(1)
        now = time.time()
        if now - last_restart < RESTART_COOLDOWN:
            time.sleep(RESTART_COOLDOWN)
        last_restart = time.time()


if __name__ == "__main__":
    main()
