# -*- coding: utf-8 -*-
"""跑全部测试。用法：python tests/run_all.py

  test_cdp.py              CDP 客户端：帧编解码、握手、超时/分片/ping/close（机器上装了第三方库
                           websockets 的话，会多跑一项拿它当服务端的对照测试）
  test_report.py           开箱奖励的整理、物品名称词典、本地记录文件、战报网页（离线）
  test_odds.py             爆率统计：置信区间、去敏导出的内容、多份导出的合并与拒收（离线）
  test_images.py           物品图片的本地缓存：哪些地址肯取、只收位图、补齐缓存的流程、战报怎么用本地文件。
                           只连本机回环地址上自己起的一台假服务器
  test_failure_policy.py   守护的失败处理、开箱记录、配置校验、单实例锁（离线，不连真实应用）
  test_server.py           「社区总概率」两端：服务端的本地测试、和 Python 对拍、客户端；只连本机回环地址。
                           装了 Node.js 才跑服务端那几项，没装会跳过
  test_scripts.py          脚本与命令行的沙箱测试：会真的注册再删除一个临时任务、写再删一个临时
                           注册表键，约 4 分钟；不碰真实的开机自启任务和兼容性标志
"""
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILES = ("test_cdp.py", "test_report.py", "test_odds.py", "test_images.py", "test_failure_policy.py", "test_server.py",
         "test_scripts.py")
failed = []
for name in FILES:
    print(f"\n{'=' * 24} {name} {'=' * 24}")
    t0 = time.time()
    # 子进程强制 UTF-8 输出：默认 GBK 管道里打印「・」(U+30FB) 之类的字符会把测试崩掉
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    rc = subprocess.call([sys.executable, "-u", str(HERE / name)], env=env)
    print(f"----- {name}: {'通过' if rc == 0 else '失败'}（{time.time() - t0:.0f} 秒）")
    if rc:
        failed.append(name)

print(f"\n===== {len(FILES) - len(failed)}/{len(FILES)} 个测试文件通过" + (f"，失败: {failed}" if failed else "") + " =====")
sys.exit(1 if failed else 0)
