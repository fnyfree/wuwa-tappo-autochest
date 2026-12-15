# -*- coding: utf-8 -*-
"""鸣潮 Tappo 桌宠 · 自动开宝箱 —— 统一命令行入口（Windows）

    python tappo.py install             安装：检查环境 → 写兼容性标志 → 注册开机自启任务 → 启动守护
    python tappo.py uninstall           卸载：删任务、停守护、移除兼容性标志（Tappo 本体和数据不动）
    python tappo.py start|stop|restart  启停守护（不会动 Tappo）
    python tappo.py status              只读体检，有问题会直接给出对应的处理命令
    python tappo.py log [-n 行数] [-f]  看日志（-f 持续跟踪，Ctrl+C 退出）
    python tappo.py stats [天数]         每天开了多少箱、周期踩得准不准
    python tappo.py report               生成开箱战报网页（每天开了什么）并用浏览器打开；物品图片各取一次存进本地
                                         （只有取图这一步联网，加 --no-download 可以不要；
                                          代理很慢的话加 --direct 直连）
    python tappo.py export [--stdout]    去敏导出爆率统计（只有汇总数字，可以公开）
    python tappo.py submit [--uid UID]   把去敏导出提交到社区服务器（整个工具里只有这个和 community 联网）；
                                         可选带 UID 记号（首两位 + 末三位），不带也完全可以
    python tappo.py community            看大家合在一起的总概率（只下载）
    python tappo.py config [set|unset]  查看 / 修改 config.json
    python tappo.py update              Tappo 官方更新卡住时一键完成（需要点一次 UAC）
    python tappo.py run [--once]        前台运行守护，看实时输出（调试用）

不想敲命令：用同目录的那些 .bat（双击即可），它们调用的就是这里的命令。
"""
import argparse
import ctypes
import getpass
import json
import os
import re
import subprocess
import sys
import time
import winreg
from collections import defaultdict
from datetime import datetime
from pathlib import Path

if os.name != "nt":
    sys.exit("tappo.py 只支持 Windows（它操作的是 Windows 版的 WuwaTappo）。")

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

__version__ = "1.5.0"
TASK_NAME = "WuwaTappoAutoChest"
# RUNASINVOKER 兼容性标志：WuwaTappo.exe 的清单要求管理员权限，提权启动会丢掉调试端口、守护也管不了它。
# 这个标志让它按普通权限启动。这是本工具对系统的两处改动之一（另一处是开机自启任务）
LAYERS_KEY = r"Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers"
COMPAT_FLAG = "RUNASINVOKER"
LOG_FILE = HERE / "tappo_autochest.log"
LOG_BACKUP_FILE = HERE / "tappo_autochest.1.log"     # 守护轮转出的旧卷（单代备份），stats/status 连着它一起读
STATE_FILE = HERE / "tappo_watch_state.json"
NO_WINDOW = subprocess.CREATE_NO_WINDOW


# ---------------------------------------------------------------------------
# 输出
# ---------------------------------------------------------------------------
def info(msg=""):
    print(msg)


def ok(msg):
    print(f"[OK] {msg}")


def warn(msg):
    print(f"[!!] {msg}")


def step(msg):
    print(f"\n==> {msg}")


def fail(msg, code=1):
    print(f"[X]  {msg}")
    sys.exit(code)


def fmt_time(ts):
    return f"{datetime.fromtimestamp(ts):%H:%M}" if ts else "无记录"


# ---------------------------------------------------------------------------
# 系统现状：一次 PowerShell 调用取齐（只读）
# ---------------------------------------------------------------------------
SNAPSHOT_PS = r"""
. '__SCRIPTS__\common.ps1'
$exe = $null; $exeError = $null
try { $exe = Resolve-TappoExe } catch { $exeError = $_.Exception.Message }
$version = $null; $flag = $null
if ($exe) {
    $version = (Get-Item $exe).VersionInfo.ProductVersion
    $flag = (Get-ItemProperty ('HKCU:\' + '__LAYERS__') -ErrorAction SilentlyContinue).$exe
}
$task = $null
$t = Get-ScheduledTask -TaskName '__NAME__' -ErrorAction SilentlyContinue
if ($t) {
    $i = $t | Get-ScheduledTaskInfo
    $task = @{ state = [string]$t.State; execute = [string]$t.Actions[0].Execute
               arguments = [string]$t.Actions[0].Arguments; working_dir = [string]$t.Actions[0].WorkingDirectory
               last_run = $i.LastRunTime.ToString('yyyy-MM-dd HH:mm:ss'); last_result = $i.LastTaskResult }
}
$rows = foreach ($p in (Get-CimInstance Win32_Process | Where-Object {
        $_.Name -eq 'WuwaTappo.exe' -or ($_.Name -match '^python(w)?\.exe$' -and $_.CommandLine -like '*tappo_autochest*') })) {
    @{ pid = [int]$p.ProcessId; name = $p.Name; started = $p.CreationDate.ToString('yyyy-MM-dd HH:mm:ss')
       path = [string]$p.ExecutablePath; cmdline = [string]$p.CommandLine }
}
@{ exe = $exe; exe_error = $exeError; version = $version; flag = $flag; task = $task
   procs = (ConvertTo-Json -InputObject @($rows) -Compress) } | ConvertTo-Json -Compress
"""


def ps_json(code):
    """跑一段 PowerShell 并把它输出的 JSON 解析成 Python 对象（PowerShell 侧统一用 UTF-8 输出）"""
    r = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
         "[Console]::OutputEncoding = [Text.Encoding]::UTF8; " + code],
        capture_output=True, timeout=90, creationflags=NO_WINDOW)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.decode("utf-8", errors="replace").strip() or f"PowerShell 退出码 {r.returncode}")
    return json.loads(r.stdout.decode("utf-8-sig")) if r.stdout.strip() else None


def run_ps(script, *args):
    """跑 scripts/ 里的一个脚本，它的输出直接显示在当前控制台；返回退出码"""
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
           "-File", str(HERE / "scripts" / script), *args]
    return subprocess.call(cmd)


def quote_ps(text):
    """放进 PowerShell 单引号字符串"""
    return str(text).replace("'", "''")


def snapshot():
    """Tappo 安装位置/版本、兼容性标志、开机自启任务、相关进程。全程只读"""
    code = (SNAPSHOT_PS.replace("__SCRIPTS__", quote_ps(HERE / "scripts"))
                        .replace("__NAME__", quote_ps(TASK_NAME))
                        .replace("__LAYERS__", quote_ps(LAYERS_KEY)))
    snap = ps_json(code)
    snap["procs"] = json.loads(snap.get("procs") or "[]")
    if isinstance(snap["procs"], dict):        # 只有一个进程时 ConvertTo-Json 不包数组
        snap["procs"] = [snap["procs"]]
    return snap


def tappo_processes(snap):
    return [p for p in snap["procs"] if p["name"].lower() == "wuwatappo.exe"]


def daemon_processes(snap):
    """本目录启动的守护；顺便把别的目录的也找出来（同名脚本、不同路径）"""
    mine = str(HERE / "tappo_autochest.py").replace("/", "\\").lower()
    own, others = [], []
    for p in snap["procs"]:
        if p["name"].lower().startswith("python") and "tappo_autochest" in p["cmdline"].lower():
            (own if mine in p["cmdline"].replace("/", "\\").lower() else others).append(p)
    return own, others


def is_elevated(pid):
    """这个进程是不是以管理员权限在跑：True / False，判断不了返回 None。只读"""
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        adv = ctypes.WinDLL("advapi32", use_last_error=True)
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        adv.OpenProcessToken.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p)]
        adv.GetTokenInformation.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                                            ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
        h = k32.OpenProcess(0x1000, 0, pid)             # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            # 自己的普通权限进程读得到句柄；读不到说明它的权限比我们高（或属于别的用户）
            return True if ctypes.get_last_error() == 5 else None
        try:
            tok = ctypes.c_void_p()
            if not adv.OpenProcessToken(h, 0x0008, ctypes.byref(tok)):       # TOKEN_QUERY
                return True if ctypes.get_last_error() == 5 else None
            try:
                token_elevation, returned = ctypes.c_uint32(), ctypes.c_uint32()
                if not adv.GetTokenInformation(tok, 20, ctypes.byref(token_elevation), 4, ctypes.byref(returned)):
                    return None
                return bool(token_elevation.value)
            finally:
                k32.CloseHandle(tok)
        finally:
            k32.CloseHandle(h)
    except Exception:
        return None


def probe_pet():
    """连一次宠物页面读状态（和守护做的是同一种只读读取）。成功返回状态 dict，失败返回 None"""
    try:
        import tappo_autochest as daemon
        from cdp import CDP
        with CDP(timeout=5) as cdp:
            state = cdp.eval(daemon.STATE_JS)
        return state if isinstance(state, dict) else None
    except Exception:
        return None


def chest_schedule():
    """按守护存盘的开箱时刻估算两侧宝箱什么时候开始盯（开箱后冷却 30 分钟，提前 15 秒开始查）"""
    try:
        saved = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    import tappo_autochest as daemon
    return {side: t + daemon.CHEST_COOLDOWN_SEC - daemon.WATCH_LEAD_SEC
            for side, t in saved.items() if isinstance(t, (int, float)) and t > 0}


def iter_log_lines():
    """按时间序（旧备份 → 当前日志）逐行产出守护日志：流式读，不整卷进内存；
    守护按体积轮转主日志（tappo_autochest.1.log），只读主卷会把轮转前的历史丢掉。
    哪一卷读不了（正被轮转/占用）就跳过那一卷"""
    for vol in (LOG_BACKUP_FILE, LOG_FILE):
        try:
            with open(vol, encoding="utf-8", errors="replace") as f:
                yield from f
        except OSError:
            continue


def tail_lines(path, n, chunk=65536, offset_out=None):
    """二进制安全地从文件末尾取最后 n 行 → 解码后的行列表（不含换行）。
    "rb" 打开、块不够就倍增：n 再大也不受单块 64 KiB 限制；UTF-8 多字节字符
    永远不会从中间被切断；从中间起读时开头那半行丢掉。n <= 0 返回空。
    文件不存在 / 读不了（正被轮转占用）→ 安静返回空，别让 status/log 崩掉。
    offset_out 是 dict：读时的文件末尾偏移会记进 offset_out["eof"]，
    log -f 拿它把【同一个句柄视角】的续读定位到尾部打印结束的地方——打印期间
    追加的行一条不漏"""
    if n <= 0:
        return []
    lines = []                    # 从后往前收
    head = b""
    try:
        with open(path, "rb") as f:
            pos = f.seek(0, os.SEEK_END)
            if offset_out is not None:
                offset_out["eof"] = pos      # 尾部读到的末尾：续读从这里接着来
            while pos > 0 and len(lines) <= n:
                step = min(chunk, pos)
                pos -= step
                f.seek(pos)
                head = f.read(step) + head
                parts = head.split(b"\n")
                head = parts[0]   # 最前面那段可能又是半行，并进更早的块再切
                for line in reversed(parts[1:]):
                    lines.append(line)
                    if len(lines) > n:
                        break
                chunk *= 2        # 上一轮没凑够 n 行：块大小翻倍再往前读
            if pos == 0 and len(lines) <= n:
                lines.append(head)  # 走到文件头了：head 就是完整的第一行
    except OSError:
        return []                 # 没有日志文件 / 正被轮转：当没有最近日志
    lines.reverse()
    if lines and lines[-1] == b"":
        lines.pop()               # 末尾换行切出的一个空尾巴（与 splitlines 口径一致，不弹掉真空行）
    out = []
    for l in lines[-n:]:
        if l.endswith(b"\r"):        # CRLF 日志：行尾的 \r 一并剥掉，别混进内容
            l = l[:-1]
        out.append(l.decode("utf-8", errors="replace"))
    return out


# ---------------------------------------------------------------------------
# 兼容性标志（本工具唯一自己写注册表的地方；HKCU，不需要管理员）
# ---------------------------------------------------------------------------
def set_compat_flag(exe):
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, LAYERS_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, exe, 0, winreg.REG_SZ, COMPAT_FLAG)


def remove_compat_flag(exe):
    """去掉 RUNASINVOKER；值里如果还带着用户自己的其他兼容性设置，那些保留"""
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, LAYERS_KEY, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as key:
        try:
            current, _ = winreg.QueryValueEx(key, exe)
        except FileNotFoundError:
            return False
        rest = [t for t in (current or "").split() if t.upper() != COMPAT_FLAG]
        if rest:
            winreg.SetValueEx(key, exe, 0, winreg.REG_SZ, " ".join(rest))
        else:
            winreg.DeleteValue(key, exe)
    return True


def flag_is_set(value):
    return bool(value) and COMPAT_FLAG in value.upper().split()


def find_pythonw():
    """计划任务要用的 pythonw.exe：就用现在跑着本命令的这份 Python 的同目录那个"""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        return str(exe)
    candidate = exe.with_name("pythonw.exe")
    return str(candidate) if candidate.is_file() else ""


# ---------------------------------------------------------------------------
# 命令
# ---------------------------------------------------------------------------
def cmd_install(args):
    step("1/4  检查环境")
    if sys.version_info < (3, 8):
        fail(f"需要 Python 3.8 或更新版本，当前是 {sys.version.split()[0]}。")
    snap = snapshot()
    if not snap.get("exe"):
        fail("没有找到 WuwaTappo.exe。请先从官方渠道安装鸣潮 Tappo 桌宠，再运行本命令。")
    ok(f"WuwaTappo {snap.get('version') or ''}：{snap['exe']}")
    pyw = find_pythonw()
    if not pyw:
        fail("当前这份 Python 旁边没有 pythonw.exe（可能是嵌入版或精简版）。换一份官方安装的 Python 再试。")
    ok(f"守护将使用：{pyw}")

    step("2/4  兼容性标志（让 Tappo 以普通权限启动，调试端口才会生效）")
    current = snap.get("flag")
    if current and not flag_is_set(current):
        fail(f"Tappo 已经带着别的兼容性设置（{current.strip()}），不自动覆盖。\n"
             "     请在 WuwaTappo.exe 的「属性 → 兼容性」里清掉后再运行本命令。")
    if flag_is_set(current):
        ok("已经设置过，不用动")
    else:
        try:
            set_compat_flag(snap["exe"])
        except OSError as e:
            fail(f"写入注册表失败：{e}")
        ok(f"已写入 HKCU\\{LAYERS_KEY}")

    step("3/4  注册开机自启任务并启动守护")
    code = run_ps("daemon.ps1", "-Action", "register", "-TaskName", TASK_NAME, "-PythonW", pyw)
    if code != 0:
        fail("注册开机自启失败，原因见上面的输出。")

    step("4/4  体检确认")
    time.sleep(4)          # 守护起来后要几秒才连上 Tappo
    return cmd_status(args, quiet_steps=True)


def cmd_uninstall(args):
    step("1/2  删除开机自启任务、停止守护")
    if run_ps("daemon.ps1", "-Action", "remove", "-TaskName", TASK_NAME) != 0:
        fail("删除任务失败，原因见上面的输出。")
    step("2/2  移除兼容性标志（Tappo 恢复官方的启动方式）")
    exe = snapshot().get("exe")
    if exe:
        try:
            if remove_compat_flag(exe):
                ok("已移除")
            else:
                info("本来就没有，跳过")
        except OSError as e:
            warn(f"移除失败：{e}")
    info("\n已卸载。Tappo 本体、它的数据、本目录里的日志和 config.json 都没有动；"
         "想彻底清除，把整个文件夹删掉即可。")
    return 0


def cmd_daemon(action):
    return run_ps("daemon.ps1", "-Action", action, "-TaskName", TASK_NAME)


def cmd_status(args, quiet_steps=False):
    import tappo_autochest as daemon
    problems = []
    try:
        snap = snapshot()
    except (RuntimeError, OSError, ValueError) as e:
        fail(f"读取系统状态失败：{e}")
    if not quiet_steps:
        info(f"tappo.py {__version__}  ·  {HERE}")

    info("\n== WuwaTappo ==")
    exe = snap.get("exe")
    if exe:
        info(f"  安装位置   {exe}（版本 {snap.get('version') or '未知'}）")
    else:
        info(f"  安装位置   未找到（{snap.get('exe_error') or '未安装'}）")
        problems.append("先安装官方的鸣潮 Tappo 桌宠")
    flag = snap.get("flag")
    info(f"  兼容性标志 {'已设置（' + flag.strip() + '）' if flag_is_set(flag) else '未设置'}")
    if exe and not flag_is_set(flag):
        problems.append("兼容性标志没设置：以普通权限启动 Tappo 会弹 UAC，守护连不上它 → python tappo.py install")

    tappo = tappo_processes(snap)
    state = None
    if not tappo:
        info("  运行状态   未运行（守护运行着的话会自动把它带起来）")
    else:
        for p in tappo:
            elevated = is_elevated(p["pid"])
            info(f"  运行状态   PID {p['pid']}，启动于 {p['started']}，"
                 + {"True": "管理员权限", "False": "普通权限"}.get(str(elevated), "权限未知"))
        if any(is_elevated(p["pid"]) for p in tappo):
            problems.append("Tappo 是管理员权限在跑，守护既连不上也关不掉它 → python tappo.py update")
        else:
            state = probe_pet()
            if state is None:
                info("  调试端口   不通（Tappo 不是由守护带调试端口启动的？）")
                problems.append("Tappo 在运行但调试端口连不上 → 退出 Tappo（托盘右键退出），"
                                "等守护自动拉起；或 python tappo.py restart")
            else:
                balance = state.get("balance")
                info(f"  调试端口   正常，宠物页面已找到")
                info(f"  登录状态   {'已登录' if state.get('loggedIn') else '未登录'}"
                     + (f"，字元 {balance}（+{state.get('local') or 0} 待入账）"
                        if state.get("loggedIn") and balance is not None else ""))
                if not state.get("loggedIn"):
                    problems.append("Tappo 没登录：在桌宠上登录一次即可，守护会自动恢复")

    info("\n== 自动开箱 ==")
    own, others = daemon_processes(snap)
    if own:
        info("  守护进程   运行中：" + "、".join(f"PID {p['pid']}（{p['started']} 启动）" for p in own))
        if len(own) > 1:
            problems.append("同时跑着多个守护（旧版本遗留？）→ python tappo.py restart")
    else:
        info("  守护进程   未运行" + (f"；另一个目录的守护在跑（PID {others[0]['pid']}），它同样管着这个 Tappo"
                                   if others else ""))
        problems.append("守护没在运行 → python tappo.py start")
    task = snap.get("task")
    mine = str(HERE / "tappo_autochest.py").replace("/", "\\").lower()
    if not task:
        info("  开机自启   未注册")
        problems.append("没注册开机自启，重启电脑后不会自己运行 → python tappo.py install")
    elif mine not in task["arguments"].replace("/", "\\").lower():
        info(f"  开机自启   计划任务指向别的目录：{task['arguments']}")
        problems.append("项目文件夹移动/改名过，开机自启还指着旧路径 → python tappo.py install")
    else:
        info(f"  开机自启   计划任务 {TASK_NAME}：{task['state']}，指向本目录")
    changes, cfg_err = daemon.read_config()
    farm_on = changes.get("FARM_ENABLE", daemon.FARM_ENABLE) if changes else daemon.FARM_ENABLE
    top_up = changes.get("FARM_TOP_UP_TO", daemon.FARM_TOP_UP_TO) if changes else daemon.FARM_TOP_UP_TO
    info(f"  攒字元     {'开启' if farm_on else '关闭'}，目标余额 {top_up}（{'config.json' if changes else '内置默认值'}）")
    if cfg_err:
        problems.append(f"config.json 有误，守护会拒绝启动：{cfg_err}")
    schedule = chest_schedule()
    if schedule:
        now = time.time()
        info("  宝箱节奏   " + " | ".join(
            f"{'左' if side == 'left' else '右'}箱 {fmt_time(t)} 起盯" if t > now
            else f"{'左' if side == 'left' else '右'}箱 已到盯箱时间" for side, t in schedule.items()))
    tail = tail_lines(LOG_FILE, 3)
    if tail:
        info("  最近日志   " + "\n             ".join(tail))

    info("\n== 结论 ==")
    if problems:
        for p in problems:
            warn(p)
        if not quiet_steps:
            info("按上面每条「→」后面的命令处理即可。")
        return 1
    ok("一切正常，什么都不用做。")
    return 0


def cmd_log(args):
    if args.n < 1:
        fail("-n 要是正整数（行数）。")
    if not LOG_FILE.exists():
        info("还没有日志文件（守护启动后才会生成）。")
        return 0
    tail_info = {}
    for line in tail_lines(LOG_FILE, args.n, offset_out=tail_info):
        info(line)
    if not args.follow:
        return 0
    info(f"----- 以上是最后 {args.n} 行，以下为实时输出（Ctrl+C 退出）-----")
    try:
        with open(LOG_FILE, encoding="utf-8", errors="replace") as f:
            # 从尾部打印【读到的那个末尾】继续，而不是重新跳到当前 EOF：
            # 打印尾部期间守护新追加的行正好落在两者之间，重新跳尾会整段漏掉
            start_at = tail_info.get("eof", 0)
            if f.seek(0, os.SEEK_END) < start_at:
                start_at = 0            # 两次打开之间日志轮转了（新卷比旧偏移小）：从新卷开头读，
                                         # 不然按旧偏移定位会把新卷整段漏掉
            f.seek(start_at)
            while True:
                line = f.readline()
                if line:
                    print(line, end="", flush=True)
                else:
                    time.sleep(0.5)
    except KeyboardInterrupt:
        info("\n已退出。")
    return 0


OPEN_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\] 开箱成功\[(left|right)\]")
SHORT_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2}) .*?\] 宝箱\[(?:left|right)\]已就绪但字元不足")
COOLDOWN = 1800     # 与守护的 CHEST_COOLDOWN_SEC 一致


def cmd_stats(args):
    if args.days < 1:
        fail("天数要是正整数。")
    opens, shorts = defaultdict(list), defaultdict(int)     # 每天：[(时刻, 侧)] / 字元不足次数
    for line in iter_log_lines():                           # 流式读多卷：轮转出的旧卷也在内
        m = OPEN_RE.match(line)
        if m:
            ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
            opens[ts.strftime("%Y-%m-%d")].append((ts, m.group(2)))
            continue
        m = SHORT_RE.match(line)
        if m:
            shorts[m.group(1)] += 1
    days = sorted(opens)[-args.days:]
    if not days:
        info("日志里还没有开箱记录。")
        return 0
    info("day          open   L   R  short   cycleL   cycleR   lost(min)")
    for d in days:
        rows = opens[d]
        lost, cyc = 0.0, {}
        for side in ("left", "right"):
            tss = [t for t, s in rows if s == side]
            gaps = [(b - a).total_seconds() for a, b in zip(tss, tss[1:])]
            good = [g for g in gaps if g < 3600]           # 停机造成的长空档不算吞吐损耗
            cyc[side] = sum(good) / len(good) if good else 0.0
            lost += sum(max(0.0, g - COOLDOWN) for g in good)
        left = sum(1 for _, s in rows if s == "left")
        info(f"{d:<12}{len(rows):>5}{left:>4}{len(rows) - left:>4}{shorts[d]:>7}"
             f"{cyc['left'] / 60:>9.2f}{cyc['right'] / 60:>9.2f}{lost / 60:>11.1f}")
    info("\nopen=当天开箱数  L/R=左右各多少  short=「已就绪但字元不足」次数  "
         "cycle=该侧平均开箱间隔（分钟，理想 30.0）  lost=超出 30 分钟冷却的等待合计")
    return 0


def cmd_config(args):
    import tappo_autochest as daemon
    path = daemon.CONFIG_FILE
    if args.action in ("set", "unset"):
        try:
            raw = json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
        except (OSError, ValueError) as e:
            fail(f"现有的 config.json 读不了，请先修好它：{e}")
        if not isinstance(raw, dict):
            fail("现有的 config.json 内容应是一个 JSON 对象（{...}）。")
        if args.action == "unset":
            raw.pop(args.key, None)
        else:
            raw[args.key] = args.value
        err = daemon.validate_config(raw)[1]
        if err:
            fail(f"没有写入：{err}")
        try:
            path.write_text(json.dumps(raw, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        except OSError as e:
            fail(f"写入失败：{e}")
        ok(f"已写入 {path}")
        warn("守护启动时才读配置，改完要重启才生效：python tappo.py restart\n")
    changes, err = daemon.read_config()
    info(f"配置文件：{path}" + ("" if path.exists() else "（不存在，全部使用默认值）"))
    if err:
        warn(f"配置有误，守护遇到它会拒绝启动：{err}")
    for key, (const, desc, typ, span) in daemon.CONFIG_KEYS.items():
        rng = "true / false" if typ is bool else f"{span[0]}~{span[1]} 的整数"
        current = changes.get(const, getattr(daemon, const)) if changes else getattr(daemon, const)
        info(f"  {key:<20} = {json.dumps(current):<8}"
             f"[{'config.json' if changes and const in changes else '默认'}]  {desc}；可取 {rng}")
    info("\n修改：python tappo.py config set farm_enable false    取消某项（回到默认）：python tappo.py config unset farm_enable")
    return 1 if err else 0


def _cache_images(images, registry, direct=False):
    """python tappo.py report 的第一步：把战报要用的物品图片各取一次，存进本目录的 tappo_images/。
    整个工具里会联网的只有这里和 submit / community。取之前先把话说明白；取不到也不影响战报"""
    urls, skipped = images.sources(registry)
    if skipped:
        warn(f"物品表里有 {sum(skipped.values())} 个图片地址不是官方图片服务器上的位图，没有取。")
    if not urls:
        return
    missing = sum(1 for u in urls if images.cached_path(u) is None)
    info(f"物品图片缓存：战报要用 {len(urls)} 张图，本目录的 tappo_images/ 里已经有 {len(urls) - missing} 张。")
    if not missing:
        info("     都齐了，这次不用联网。")
        return
    info(f"     缺的 {missing} 张要从官方图片服务器（{'、'.join(images.hosts(urls))}）各取一次，之后只读本地："
         "只取图片本身，不带 cookie 和账号信息，一张一张地取。不想要这一步：加 --no-download。")
    info("     第一次要把用到的图都取一遍，可能要等几分钟（之后只补新开出的）。"
         + ("这次不经系统代理，直接连。" if direct else "按系统的代理设置走；代理很慢的话可以加 --direct 直连。"))
    try:
        result = images.sync(registry, direct=direct,
                             progress=lambda done, total: info(f"     取图片 {done}/{total}")
                             if done == total or done % 10 == 0 else None)
    except OSError as e:
        warn(f"图片缓存没建起来（{e}）：战报照常生成，图片用网上的地址。")
        return
    if result["failed"]:
        warn(f"     有 {result['failed']} 张没取到（{'；'.join(f'{n} 张：{why}' for why, n in result['errors'].items())}）："
             "战报里这些图照旧用网上的地址，下次运行会再试。")
    if result["rest"]:
        info(f"     还有 {result['rest']} 张这次没轮到：再运行一次接着取。")


def cmd_report(args):
    """生成开箱战报（一个离线网页），默认顺手用浏览器打开。物品图片先存进本地缓存（只有这一步联网，见 images.py）"""
    import images
    import report
    import rewards
    registry = rewards.load_registry()
    if not args.no_download:
        _cache_images(images, registry, args.direct)
        # 取图可能花了几分钟：期间守护可能又开箱更新了物品表，重新读一份再生成，
        # 别拿下载前的旧表把新战报盖回去
        registry = rewards.load_registry()
    path, data = report.generate(registry=registry)
    ok(f"战报已生成：{path}")
    if data["has_data"]:
        total, today = data["total"], data["today"]
        info(f"     近 {len(data['per_day'])} 天开箱 {total['chests']} 箱"
             + (f'，新增收集物 {total["new"]}' if total["new"] else "")
             + f'；今天 {today["total"]} 箱')
        if not total["recorded"]:
            info("     守护还没记下过开箱内容（记录功能要守护重启一次才生效）：python tappo.py restart")
    else:
        info("     还没有开箱记录：守护开过箱之后才有内容")
    if not args.no_open:
        try:
            report.open_report(path)
        except OSError as e:
            warn(f"没能自动打开浏览器（直接双击上面这个文件即可）：{e}")
    return 0


def _build_export(uid_hint=None):
    """按现在的开箱记录生成去敏导出 → (导出内容, 小计)。第一次导出时生成贡献者编号并记进物品表。
    uid_hint（可选）：合格的 UID 记号才会出现在导出里"""
    import odds
    import rewards
    try:
        contributor = odds.ensure_contributor()
    except OSError as e:
        fail(f"物品表写不进去，没法保存贡献者编号：{e}")
    t = odds.tally(rewards.load_history(), rewards.load_registry())
    return odds.export_from_tally(t, contributor, __version__, uid_hint=uid_hint), t


def cmd_export(args):
    """去敏导出：把爆率统计的汇总数字写成一个可以公开的文件"""
    import odds
    export, t = _build_export()
    text = json.dumps(export, ensure_ascii=False, indent=1)
    if args.stdout:
        info(text)
        return 0
    tmp = odds.EXPORT_FILE.with_name(odds.EXPORT_FILE.name + ".tmp")      # 和别的数据文件一样：先写临时文件再替换
    try:
        tmp.write_text(text + "\n", encoding="utf-8")
        os.replace(tmp, odds.EXPORT_FILE)
    except OSError as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        fail(f"写入失败：{e}")
    ok(f"已导出：{odds.EXPORT_FILE}")
    for line in odds.text_lines(t) + odds.month_lines(t):
        info(line)
    info("\n文件里只有这些汇总数字和一个随机的贡献者编号：没有账号、时间戳、物品名、路径。")
    return 0


NO_SERVER = ("还没有配置社区服务器的地址。这个功能要有一台接收数据的服务器：代码在 server/tappo-odds，"
             "部署步骤见它的 README。部署好之后把地址填进本目录的 community.json"
             "（写一行 {\"url\": \"https://…/tappo-odds\"}），或者用 --to 地址 指定。")


def _community_url(args):
    """submit / community 共用：确定服务器地址；没有或不对就说明怎么处理并退出"""
    import community
    url, why = community.resolve_url(args.to)
    if url is None:
        fail(f"社区服务器的地址不对：{why}" if why else NO_SERVER)
    return url


def _ask_uid():
    """问一句要不要带 UID 记号：输入完整的游戏 UID（屏幕上不回显）→ 记号；直接回车 → None。
    输入的东西只交给 odds.uid_hint_of 取首两位和末三位：完整的 UID 不留、不显示"""
    import odds
    info("UID 记号是可选的：带上后，你游戏 UID 的首两位和末三位会出现在公开的贡献者名单里，"
         "完整的 UID 不保存、不发送。不想带就直接回车。")
    try:
        typed = getpass.getpass("游戏 UID（不回显；直接回车 = 不带）：")
    except (EOFError, OSError):
        typed = ""
    hint = odds.uid_hint_of(typed)
    if typed.strip() and hint is None:
        warn(f"这个 UID 不合要求（至少 {odds.UID_MIN_DIGITS} 位数字）：这次不带记号。")
    return hint


def _uid_hint(args):
    """这次提交带不带 UID 记号 → 记号或 None。--uid 给了就用它（不合格直接报错）；
    -y（不询问）又没给 --uid 的不带；其余情况、而且终端能交互时问一句"""
    import odds
    if args.uid:
        hint = odds.uid_hint_of(args.uid)
        if hint is None:
            fail(f"--uid 后面要是至少 {odds.UID_MIN_DIGITS} 位的数字（只取首两位和末三位）。")
        return hint
    if args.yes or args.dry_run or not sys.stdin.isatty():
        return None
    return _ask_uid()


def cmd_submit(args):
    """把去敏导出发到社区服务器：先定下要不要带 UID 记号，再把要发的东西原样摆出来，问一句才发"""
    import community
    import odds
    url = _community_url(args)
    hint = _uid_hint(args)
    export, _ = _build_export(hint)
    info(f"要把这份去敏数据提交到社区服务器：\n\n  地址  {url}\n")
    info(json.dumps(export, ensure_ascii=False, indent=1))
    info("\n以上就是要发送的全部内容：只有汇总后的整数、一个随机的贡献者编号"
         + (f"，和你选择带上的 UID 记号（{odds.mask_hint(export['uid_hint'])}，会出现在公开的贡献者名单里）"
            if export.get("uid_hint") else "")
         + "——没有账号、昵称、物品名、时间戳、路径。"
         "\n但服务器看得到你当前的 IP 地址和提交时间（任何联网都有这一条）。")
    info("同一个贡献者编号只算最新的一份：再提交会覆盖你上一次的。")
    if not export["recorded"]:
        warn("还没有认出内容的开箱：这份全是 0，提交了也不会改变总概率。")
    if args.dry_run:
        info("\n--dry-run：只显示，没有发送任何东西。"
             + ("" if export.get("uid_hint") else " 想看看带 UID 记号的样子：加 --uid 游戏 UID。"))
        return 0
    if not args.yes:
        try:
            answer = input("\n继续？[Y/n] ").strip().lower()
        except EOFError:
            answer = "n"
        if answer not in ("", "y", "yes"):
            info("已取消，没有发送任何东西。")
            return 0
    try:
        merged, stored = community.submit(export, url, agent=f"wuwa-tappo-autochest/{__version__}")
    except community.CommunityError as e:
        fail(str(e))
    ok("已提交。" if stored else "服务器上已经有你更新的一份，这一份没有覆盖它。")
    info(f"现在一共有 {merged['contributors']} 位贡献者、{merged['total']:,} 箱认出内容的开箱：\n")
    for line in community.text_lines(merged):
        info(line)
    return 0


def cmd_community(args):
    """只下载大家合在一起的总概率并打印（不发自己的数据）"""
    import community
    url = _community_url(args)
    try:
        merged = community.fetch_totals(url, agent=f"wuwa-tappo-autochest/{__version__}")
    except community.CommunityError as e:
        fail(str(e))
    info(f"大家的总概率：{merged['contributors']} 位贡献者，{merged['total']:,} 箱认出内容的开箱。\n")
    for line in community.text_lines(merged):
        info(line)
    info(f"\n把自己的数据也算进去：python tappo.py submit（或双击「提交爆率数据.bat」）。")
    info(f"可以贴进 README / 帖子的图片：{community.image_url(url)}")
    if args.save_image:
        try:
            image = community.fetch_image(url, agent=f"wuwa-tappo-autochest/{__version__}")
        except community.CommunityError as e:
            fail(str(e))
        try:
            with Path(args.save_image).open("w", encoding="utf-8", newline="\n") as f:
                f.write(image)           # Path.write_text(newline=) 要 3.10：3.8/3.9 用 open
        except OSError as e:
            fail(f"图片写不进去：{e}")
        ok(f"图片已存到 {args.save_image}")
    return 0


def parse_config_value(text):
    low = text.strip().lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    try:
        return json.loads(text)
    except ValueError:
        fail(f"值只能是 true/false 或整数，收到：{text}", 2)


def cmd_update(args):
    if not args.yes:
        info("Tappo 官方更新卡住时用这个：会关闭 WuwaTappo 和守护约一分钟，用管理员权限把已经")
        info("下载好的更新包装完，再把两者重启。过程中会弹一次 UAC，请点「是」。")
        try:
            answer = input("继续？[Y/n] ").strip().lower()
        except (EOFError, KeyboardInterrupt):        # 管道 EOF / Ctrl+C：按取消处理，返回非零
            info("\n已取消。")
            return 1
        if answer not in ("", "y", "yes"):
            info("已取消。")
            return 1
    return run_ps("apply_update.ps1", "-TaskName", TASK_NAME)


def cmd_run(args):
    cmd = [sys.executable, str(HERE / "tappo_autochest.py")] + (["--once"] if args.once else [])
    return subprocess.call(cmd)


EXAMPLES = """\
常见用法：
  python tappo.py install                 第一次用：装好开机自启并立刻启动
  python tappo.py status                  不确定是否正常时先看这个
  python tappo.py config set farm_enable false   只自动开箱、不自动攒字元
  python tappo.py log -n 50               看最近 50 行日志
  python tappo.py submit --dry-run        看看「提交爆率数据」会发出什么（不发）
"""


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):      # 输出被重定向到 GBK 管道时别因为个别字符崩掉
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(
        prog="tappo.py", description="鸣潮 Tappo 桌宠自动开宝箱", epilog=EXAMPLES,
        formatter_class=lambda prog: argparse.RawDescriptionHelpFormatter(prog, max_help_position=18, width=110))
    ap.add_argument("--version", action="version", version=f"tappo.py {__version__}")
    sub = ap.add_subparsers(dest="command", metavar="命令", required=True)
    sub.add_parser("install", help="安装：兼容性标志 + 开机自启任务 + 启动守护").set_defaults(func=cmd_install)
    sub.add_parser("uninstall", help="卸载：删除任务、停止守护、移除兼容性标志").set_defaults(func=cmd_uninstall)
    for name, text in (("start", "启动守护"), ("stop", "停止守护（不动 Tappo）"), ("restart", "重启守护")):
        sub.add_parser(name, help=text).set_defaults(func=lambda a, _n=name: cmd_daemon(_n))
    sub.add_parser("status", help="只读体检，有问题会给出处理命令").set_defaults(func=cmd_status)
    p = sub.add_parser("log", help="查看守护日志")
    p.add_argument("-n", type=int, default=40, metavar="行数", help="先显示最后多少行（默认 40）")
    p.add_argument("-f", "--follow", action="store_true", help="显示完再持续跟踪新输出")
    p.set_defaults(func=cmd_log)
    p = sub.add_parser("stats", help="统计每天的开箱情况")
    p.add_argument("days", type=int, nargs="?", default=7, metavar="天数", help="最近多少天（默认 7）")
    p.set_defaults(func=cmd_stats)
    p = sub.add_parser("report", help="生成开箱战报网页（每天开了什么），并用浏览器打开；物品图片各取一次存进本地缓存")
    p.add_argument("--no-open", action="store_true", help="只生成，不打开浏览器")
    p.add_argument("--no-download", action="store_true", help="不联网：物品图片只用本地已经存下的（没有的用网上的地址）")
    p.add_argument("--direct", action="store_true", help="取物品图片时不经系统代理，直接连官方图片服务器（默认按系统的代理设置走）")
    p.set_defaults(func=cmd_report)
    p = sub.add_parser("export", help="去敏导出爆率统计（只有汇总数字，可以公开）")
    p.add_argument("--stdout", action="store_true", help="只打印 JSON，不写文件")
    p.set_defaults(func=cmd_export)
    p = sub.add_parser("submit", help="把去敏导出提交到社区服务器（会联网；先显示要发什么，问一句才发）")
    p.add_argument("--dry-run", action="store_true", help="只显示要发送的内容，不发")
    p.add_argument("-y", "--yes", action="store_true", help="不再询问，直接提交（这样不会带 UID 记号，除非给了 --uid）")
    p.add_argument("--uid", metavar="UID", help="带上 UID 记号：只取游戏 UID 的首两位和末三位。不推荐写在命令行里（会留在历史记录里），"
                                                "交互运行时不加这个参数会问一句")
    p.add_argument("--to", metavar="地址", help="提交到哪个地址（默认是社区服务器，见 README）")
    p.set_defaults(func=cmd_submit)
    p = sub.add_parser("community", help="看大家合在一起的总概率（会联网，只下载）")
    p.add_argument("--to", metavar="地址", help="从哪个地址取（默认是社区服务器）")
    p.add_argument("--save-image", metavar="文件", help="把服务器出的图片（SVG）另存一份到本地")
    p.set_defaults(func=cmd_community)
    p = sub.add_parser("config", help="查看 / 修改 config.json")
    p.add_argument("action", nargs="?", choices=["set", "unset"], help="set 需要再跟「键 值」，unset 跟「键」")
    p.add_argument("key", nargs="?", help="配置项名称，见 python tappo.py config")
    p.add_argument("value", nargs="?", help="新值（true/false 或整数）")
    p.set_defaults(func=cmd_config)
    p = sub.add_parser("update", help="Tappo 官方更新卡住时一键完成（会弹一次 UAC）")
    p.add_argument("-y", "--yes", action="store_true", help="不再询问，直接开始")
    p.set_defaults(func=cmd_update)
    p = sub.add_parser("run", help="前台运行守护（调试用）")
    p.add_argument("--once", action="store_true", help="只检查一轮，最多开一个宝箱")
    p.set_defaults(func=cmd_run)
    args = ap.parse_args(argv)
    if args.command == "config":
        import tappo_autochest as daemon
        if args.key and args.key not in daemon.CONFIG_KEYS:
            ap.error(f"没有 {args.key} 这个配置项，可用项见 python tappo.py config")
        if args.action == "set" and args.value is None:
            ap.error("config set 需要键和值：python tappo.py config set farm_enable false")
        if args.action == "unset" and not args.key:
            ap.error("config unset 需要键：python tappo.py config unset farm_enable")
        if args.action == "set":
            args.value = parse_config_value(args.value)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
