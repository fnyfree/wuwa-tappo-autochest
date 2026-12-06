# -*- coding: utf-8 -*-
"""跑全部测试。用法：python tests/run_all.py

  test_cdp.py              CDP 客户端：帧编解码、握手、超时/分片/ping/close（机器上装了第三方库
                           websockets 的话，会多跑一项拿它当服务端的对照测试）
  test_failure_policy.py   守护的失败处理、配置校验、单实例锁（离线，不连真实应用）
  test_scripts.py          脚本与命令行的沙箱测试：会真的注册再删除一个临时任务、写再删一个临时
                           注册表键，约 1 分钟；不碰真实的开机自启任务和兼容性标志
"""
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
failed = []
for name in ("test_cdp.py", "test_failure_policy.py", "test_scripts.py"):
    print(f"\n{'=' * 24} {name} {'=' * 24}")
    t0 = time.time()
    rc = subprocess.call([sys.executable, "-u", str(HERE / name)])
    print(f"----- {name}: {'通过' if rc == 0 else '失败'}（{time.time() - t0:.0f} 秒）")
    if rc:
        failed.append(name)

print(f"\n===== {3 - len(failed)}/3 个测试文件通过" + (f"，失败: {failed}" if failed else " ====="))
sys.exit(1 if failed else 0)
