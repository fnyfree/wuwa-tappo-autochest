# -*- coding: utf-8 -*-
"""脚本与命令行的沙箱测试：真的注册任务、启动/停止守护、写注册表、再删个干净，但用的全是
临时名字——临时任务名、临时注册表键、临时项目目录。目录里的"守护"是真实源码原样执行
（status 要用它的常量和函数），只是作为脚本运行时只睡觉。
全程不碰真实的开机自启任务、兼容性标志和正在运行的守护（S10 会核对这一点）。
需要 Windows。用法：python tests/test_scripts.py"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import winreg
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TASK = f"WuwaTappoAutoChest-SelfTest-{os.getpid()}"          # 临时任务名
KEY = r"Software\WuwaTappoAutoChest-SelfTest"                # 临时注册表键
REAL_KEY = r"Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers"
NO_WINDOW = subprocess.CREATE_NO_WINDOW
results = []


def check(name, cond):
    results.append((name, bool(cond)))
    print(("PASS  " if cond else "FAIL  ") + name)


def load(name, path):
    """从文件位置导入一份 tappo.py（沙箱副本和真实的那份各一个，互不干扰）"""
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def real_state():
    """真实的开机自启任务和兼容性标志的现状（只读），用来核对沙箱测试没碰到它们"""
    snap = load("tappo_real_probe", ROOT / "tappo.py").snapshot()
    return (snap["task"] is None, (snap["task"] or {}).get("arguments"), (snap["task"] or {}).get("execute"),
            snap["flag"])


def ps(script, *args):
    """跑沙箱里的一个 PowerShell 脚本，返回 CompletedProcess"""
    return subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                           "-File", str(BOX / "scripts" / script), *args],
                          capture_output=True, timeout=180, creationflags=NO_WINDOW)


def text(r):
    return r.stdout.decode("ascii", errors="replace")


before = real_state()

# ---- 搭沙箱 ----
BOX = Path(tempfile.mkdtemp(prefix="tappo_sandbox_"))
(BOX / "scripts").mkdir()
for f in (ROOT / "scripts").glob("*.ps1"):
    shutil.copy(f, BOX / "scripts" / f.name)
for name in ("cdp.py", "tappo.py", "tappo.bat", "rewards.py", "report.py", "odds.py"):
    shutil.copy(ROOT / name, BOX / name)
src = (ROOT / "tappo_autochest.py").read_text(encoding="utf-8")
entry = 'if __name__ == "__main__":\n    main()'
assert entry in src, "守护的入口写法变了，沙箱里的替身要跟着改"
(BOX / "tappo_autochest.py").write_text(src.replace(
    entry, 'if __name__ == "__main__":\n    import time as _t; _t.sleep(600)   # sandbox stand-in: sleeps'),
    encoding="utf-8")

cli = load("tappo_sandbox", BOX / "tappo.py")
cli.TASK_NAME, cli.LAYERS_KEY = TASK, KEY
assert cli.TASK_NAME != "WuwaTappoAutoChest" and cli.LAYERS_KEY != REAL_KEY      # 保险丝：绝不用真名


def run_ps(script, *args):
    r = ps(script, *args)
    if r.returncode != 0:
        print("      powershell said:", text(r).strip())
    return r.returncode


cli.run_ps = run_ps


def cli_run(*args):
    """在沙箱模块上跑一条命令，返回 (退出码, 输出文本)"""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            code = cli.main(list(args))
        except SystemExit as e:                      # fail() 和 argparse 的报错都走这里
            code = e.code if isinstance(e.code, int) else 1
    return code, out.getvalue()


def own_daemons():
    return cli.daemon_processes(cli.snapshot())[0]


def wait_daemon():
    """等沙箱守护出现在进程表里（计划任务把它拉起来要一小会儿），最多 20 秒"""
    deadline = time.time() + 20
    while time.time() < deadline:
        own = own_daemons()
        if own:
            return own
        time.sleep(0.5)
    return []


def wait_gone(pids):
    deadline = time.time() + 15
    while time.time() < deadline and any(p["pid"] in pids for p in own_daemons()):
        time.sleep(0.5)
    return not any(p["pid"] in pids for p in own_daemons())


def sandbox_flag():
    exe = cli.snapshot()["exe"]
    if not exe:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY) as key:
            return winreg.QueryValueEx(key, exe)[0]
    except FileNotFoundError:
        return None


def sandbox_task_exists():
    return cli.snapshot()["task"] is not None


def sandbox_key_exists():
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY))
        return True
    except OSError:
        return False


def cleanup():
    """不管测试结果如何都执行：沙箱任务、沙箱守护、沙箱注册表键；返回是否已经清干净"""
    subprocess.run(["powershell", "-NoProfile", "-Command",
                    f"Stop-ScheduledTask -TaskName '{TASK}' -ErrorAction SilentlyContinue; "
                    f"Unregister-ScheduledTask -TaskName '{TASK}' -Confirm:$false -ErrorAction SilentlyContinue; "
                    "Get-CimInstance Win32_Process -Filter \"Name='python.exe' OR Name='pythonw.exe'\" | "
                    f"Where-Object {{ $_.CommandLine -like '*{BOX}*' }} | "
                    "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"],
                   capture_output=True, timeout=120, creationflags=NO_WINDOW)
    for sub in ("\\Layers", ""):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, KEY + sub)
        except OSError:
            pass
    time.sleep(1)
    clean = (not sandbox_task_exists() and not sandbox_key_exists() and not own_daemons())
    shutil.rmtree(BOX, ignore_errors=True)          # 留到最后：上面几项检查还要用沙箱里的脚本
    return clean


try:
    # ---- S1 系统现状（只读）----
    snap = cli.snapshot()
    check("S1 snapshot：一次 PowerShell 调用取齐 Tappo/标志/任务/进程，结构正确",
          isinstance(snap, dict) and {"exe", "exe_error", "version", "flag", "task", "procs"} <= set(snap)
          and isinstance(snap["procs"], list))
    has_tappo = bool(snap["exe"])

    # ---- S2 common.ps1 的两个查找函数 ----
    code = (f". '{(BOX / 'scripts' / 'common.ps1')}'\nFind-PythonW\n"
            "try { Resolve-TappoExe } catch { 'NOT INSTALLED' }")
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", code],
                       capture_output=True, timeout=120, creationflags=NO_WINDOW)
    lines = [l for l in text(r).splitlines() if l.strip()]
    check("S2  Find-PythonW 找到的 pythonw.exe 确实存在", r.returncode == 0 and lines and Path(lines[0]).is_file())
    check("S2b Resolve-TappoExe：装了就给出真实存在的 WuwaTappo.exe，没装就明说",
          (has_tappo and len(lines) > 1 and Path(lines[1]).is_file() and lines[1].lower().endswith("wuwatappo.exe"))
          or (not has_tappo and "NOT INSTALLED" in text(r)))

    # ---- S3 start_tappo.ps1：兼容性标志没设置时拒绝启动（这个分支永远不会真的拉起 Tappo）----
    r = ps("start_tappo.ps1", "-Exe", r"C:\TappoSelfTest\none\WuwaTappo.exe")
    out = text(r)
    check("S3  start_tappo.ps1：兼容性标志没设置 → 退出码 2，说明原因并给出修复命令，不弹 UAC",
          r.returncode == 2 and "RUNASINVOKER" in out and "tappo.py install" in out)
    running = any(p["name"].lower() == "wuwatappo.exe" for p in snap["procs"])
    if has_tappo and running and "RUNASINVOKER" in (before[3] or "").upper():     # 真实的兼容性标志
        r = ps("start_tappo.ps1")                   # Tappo 正在运行：脚本只会说"已在运行"就退出
        check("S3b start_tappo.ps1：Tappo 已在运行 → 不重复启动", r.returncode == 0 and "already running" in text(r))
    else:
        print("SKIP  S3b（这台机器上 Tappo 没装 / 没在运行 / 兼容性标志没设置：跳过，测试里不拉起 Tappo）")

    # ---- S4 还没安装时：status 指出缺什么 ----
    code, out = cli_run("status")
    check("S4  未安装时的 status：返回 1，指出任务、标志、守护缺失并给出命令",
          code == 1 and "未注册" in out and "兼容性标志 未设置" in out and "tappo.py install" in out)

    if has_tappo:
        # ---- S5 install ----
        code, out = cli_run("install")
        own = wait_daemon()
        snap = cli.snapshot()
        check("S5  install：开机自启任务指向沙箱目录、用 pythonw 启动、守护在跑、标志写进（沙箱）注册表键",
              bool(snap["task"]) and str(BOX / "tappo_autochest.py") in snap["task"]["arguments"]
              and snap["task"]["execute"].lower().endswith("pythonw.exe")
              and len(own) == 1 and sandbox_flag() == "RUNASINVOKER")
        check("S5b install 最后打印的体检里，守护/任务/标志三项都显示正常",
              "守护进程   运行中" in out and "指向本目录" in out and "兼容性标志 已设置" in out)

        # ---- S6 stop / start / restart ----
        old = own[0]["pid"]
        cli_run("stop")
        check("S6a stop：守护停了，开机自启任务保留", wait_gone([old]) and sandbox_task_exists())
        cli_run("start")
        own = wait_daemon()
        check("S6b start：守护经计划任务拉起", len(own) == 1)
        old = own[0]["pid"]
        cli_run("restart")
        own = wait_daemon()
        check("S6c restart：旧进程没了，换成新进程", len(own) == 1 and own[0]["pid"] != old)
        cli_run("start")
        check("S6d 守护已在运行时 start 是空操作，不会起出第二个", len(own_daemons()) == 1)

        # ---- S7 config ----
        saved_path = BOX / "config.json"
        code, _ = cli_run("config", "set", "farm_enable", "false")
        check("S7a config set 写入 config.json", code == 0 and json.loads(saved_path.read_text(encoding="utf-8")) == {"farm_enable": False})
        code, out = cli_run("config", "set", "farm_chunk_sec", "10")
        check("S7b 不合法的值被拒绝并说明范围，文件原样不动",
              code == 1 and "15~60" in out
              and json.loads(saved_path.read_text(encoding="utf-8")) == {"farm_enable": False})
        code, out = cli_run("config")
        check("S7c config 列出当前生效值及其来源", code == 0 and "farm_enable          = false" in out and "[config.json]" in out)
        code, _ = cli_run("config", "unset", "farm_enable")
        check("S7d config unset 去掉该项", code == 0 and json.loads(saved_path.read_text(encoding="utf-8")) == {})

        # ---- S8 uninstall ----
        old = (wait_daemon() or [{"pid": 0}])[0]["pid"]
        code, out = cli_run("uninstall")
        snap = cli.snapshot()
        check("S8  uninstall：任务删除、守护停止、（沙箱）标志移除",
              code == 0 and snap["task"] is None and wait_gone([old]) and sandbox_flag() is None)
        code, out = cli_run("status")
        check("S8b 卸载后的 status 回到「未安装」状态，并提示可以 install", code == 1 and "tappo.py install" in out)
    else:
        print("SKIP  S5~S8（这台机器没装 WuwaTappo，安装/卸载流程没法测；其余结论不受影响）")

    # ---- S9 bat 分发器 ----
    r = subprocess.run(["cmd", "/c", str(BOX / "tappo.bat"), "--version"], capture_output=True, timeout=60)
    check("S9  tappo.bat 找得到 Python，并把参数转交给 tappo.py", r.returncode == 0 and b"tappo.py" in r.stdout)

    # ---- S9b 战报：report 命令和双击用的 .bat ----
    page_file = BOX / "tappo_report.html"
    code, out = cli_run("report", "--no-open")
    page = page_file.read_text(encoding="utf-8") if page_file.exists() else ""
    launcher = (ROOT / "查看战报.bat").read_bytes()
    check("S9b report --no-open：在（沙箱）目录里生成战报网页并返回 0，没有记录时页面如实说明",
          code == 0 and "<h1>" in page and "还没有开箱记录" in out and "战报已生成" in out)
    check("S9c 查看战报.bat 是纯 ASCII，调用 tappo.bat report；没有残留的临时文件",
          launcher.isascii() and b'tappo.bat" report' in launcher and not (BOX / "tappo_report.html.tmp").exists())

    # ---- S9d 去敏导出：export 命令（沙箱里没有开箱记录 → 全 0）----
    KEYS = {"schema", "tool", "generated", "contributor", "recorded", "unidentified", "rarity",
            "by_type", "by_side", "new_vs_duplicate", "by_month"}
    code, out = cli_run("export", "--stdout")
    try:
        exported = json.loads(out)
    except ValueError:
        exported = None
    items_path = BOX / "tappo_items.json"
    items_file = json.loads(items_path.read_text(encoding="utf-8")) if items_path.exists() else {}
    check("S9d export --stdout：只打印 JSON——键就是约定的那 11 个、数字全是 0、工具版本是本版本；编号记进物品表；不写导出文件",
          code == 0 and isinstance(exported, dict) and set(exported) == KEYS
          and exported["recorded"] == 0 and exported["rarity"] == {}
          and exported["tool"] == f"wuwa-tappo-autochest {cli.__version__}"
          and len(exported["contributor"]) == 16 and exported["contributor"] == items_file.get("contributor")
          and not (BOX / "tappo_export.json").exists())
    code, out = cli_run("export")
    export_path = BOX / "tappo_export.json"
    written = json.loads(export_path.read_text(encoding="utf-8")) if export_path.exists() else None
    check("S9e export：写 tappo_export.json（编号和上一次相同）、不留 .tmp，终端上打出说明",
          code == 0 and isinstance(written, dict) and written == exported
          and "已导出" in out and "没有账号、时间戳、物品名、路径" in out
          and not (BOX / "tappo_export.json.tmp").exists())
finally:
    clean = cleanup()

# ---- S10 真实的任务和标志全程没被碰过；沙箱清干净了 ----
check("S10 真实的开机自启任务和兼容性标志测试前后完全一致（沙箱没有越界）", real_state() == before)
check("S11 沙箱清理干净：临时任务、临时注册表键、沙箱守护进程、临时目录都没了",
      clean and not BOX.exists())

failed = [n for n, c in results if not c]
print(f"\n{len(results) - len(failed)}/{len(results)} 通过" + (f"，失败: {failed}" if failed else ""))
sys.exit(1 if failed else 0)
