# -*- coding: utf-8 -*-
"""物品图片本地缓存的离线测试：哪些地址肯取、缓存里的文件名、只收位图、取图时的请求长什么样、
把缓存补齐的流程、战报怎么用本地文件、python tappo.py report 的说明文字；守护那条路（刷新战报）从不下载。
只有一项对着本机回环地址上的假服务器发真请求，其余全程不联网；缓存目录、物品表、战报都写临时目录，
项目目录里真正的 tappo_images/ 一个字都不会被碰到。用法：python tests/test_images.py"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime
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
import images
import report
import rewards
import tappo as cli

_tmp = Path(tempfile.mkdtemp(prefix="tappo_images_test_"))
CACHE = _tmp / "tappo_images"
os.environ["NO_PROXY"] = "127.0.0.1,localhost"       # 要连的那一项只连回环地址：别让系统代理插一手
results = []


def check(name, cond):
    results.append((name, bool(cond)))
    print(("PASS  " if cond else "FAIL  ") + name)


def raises(exc, fn, *args, **kwargs):
    """fn 抛 exc 就返回那句话；不抛返回 None；抛别的异常如实返回（那是 bug）"""
    try:
        fn(*args, **kwargs)
    except exc as e:
        return str(e)
    except Exception as e:
        return f"<不是 {exc.__name__}：{e!r}>"
    return None


def listing():
    """项目目录里的文件（名字、大小、修改时间）。守护一直在写的运行数据不算：日志、开箱记录、物品表、战报、状态文件"""
    return sorted((p.name, p.stat().st_size, p.stat().st_mtime_ns) for p in ROOT.iterdir()
                  if not (p.name.startswith("tappo_") and p.suffix in (".log", ".json", ".jsonl", ".html")))


before_files = listing()

PNG = b"\x89PNG\r\n\x1a\n" + bytes(range(60))
JPEG = b"\xff\xd8\xff\xe0" + bytes(range(80))
GIF = b"GIF89a" + bytes(range(30))
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + bytes(range(40))
OFFICIAL = "https://mc-wuwatappo.kurogames-global.com/app/atlas/0aaaaaaa-1bbb-2ccc-3ddd-4eeeeeeeeeee.png?v=1700000000000"
U2 = "https://mc-wuwatappo.kurogames-global.com/app/atlas/0aaaaaaa-1bbb-2ccc-3ddd-4ffffffffffe.png?v=1700000000001"
U3 = "https://other.kurogames.com/x/y.webp"
BAD_URL = "https://evil.example/a.png"


def registry(*urls):
    return {"v": 1, "alias": {}, "items": {f"accessory:a{i}": {"type": "accessory", "rarity": "rare", "name": f"名字{i}", "image": u}
                                           for i, u in enumerate(urls)}}


# ============================ A. 哪些地址肯取 ============================
good = [OFFICIAL, "https://MC-WUWATAPPO.KUROGAMES-GLOBAL.COM/a/b.JPG", "https://kurogames.com/p/q.jpeg",
        "https://x.kurogames.com/p/q.webp", "http://127.0.0.1:8787/a/b.png", "http://localhost/a.png", "http://[::1]:9/a.gif"]
bad = ["http://mc-wuwatappo.kurogames-global.com/a.png", BAD_URL, "https://kurogames-global.com.evil.example/a.png",
       "https://evilkurogames.com/a.png", "https://x.kurogames.com.evil.example/a.png",
       "https://user:pw@mc-wuwatappo.kurogames-global.com/a.png", "https://mc-wuwatappo.kurogames-global.com/a.svg",
       "https://mc-wuwatappo.kurogames-global.com/a.png.html", "https://mc-wuwatappo.kurogames-global.com/a",
       "https://mc-wuwatappo.kurogames-global.com/a.png#x", "https://mc-wuwatappo.kurogames-global.com/a b.png",
       "https://mc-wuwatappo.kurogames-global.com/a\\b.png", "https:///a.png", "https://mc-wuwatappo.kurogames-global.com:0/a.png",
       "https://mc-wuwatappo.kurogames-global.com:abc/a.png", "", None, 5, "ftp://x.kurogames.com/a.png",
       "//mc-wuwatappo.kurogames-global.com/a.png", "http://example.com/a.png"]
check("A  地址检查：只认官方图片服务器（kurogames.com / kurogames-global.com 及其子域）上的 https 位图地址"
      "（png / jpg / jpeg / gif / webp）；别的服务器、仿冒的域名、http、带用户名密码、SVG、HTML、没有扩展名、带 #、空格、"
      "反斜杠、端口不对、不是字符串的都不行；只有本机地址可以是 http（测试用）",
      all(images.check_source(u) == (u, None) for u in good)
      and all(images.check_source(u)[0] is None and images.check_source(u)[1] for u in bad)
      and images.check_source(BAD_URL) == (None, "不是官方的图片服务器")
      and images.check_source("https://mc-wuwatappo.kurogames-global.com/a.svg") == (None, "不是位图的地址")
      and images.check_source("http://example.com/a.png") == (None, "不是 https 地址"))

# ============================ B. 缓存里的文件名 ============================
n1, n2 = images.cache_name(OFFICIAL), images.cache_name(U2)
check("B  缓存文件名 = 路径的哈希（32 位十六进制）+ 扩展名；域名、路径里字母的大小写、查询串都不参与"
      "（换了个 ?v= 还是同一个文件）；jpeg 统一成 jpg；地址不合格 → None",
      len(n1) == 36 and n1.endswith(".png") and all(c in "0123456789abcdef" for c in n1[:32]) and n1 != n2
      and n1 == images.cache_name("https://other.kurogames.com/app/ATLAS/0AAAAAAA-1BBB-2CCC-3DDD-4EEEEEEEEEEE.PNG?v=1")
      and images.cache_name("https://x.kurogames.com/a.jpeg").endswith(".jpg")
      and images.cache_name(U3).endswith(".webp") and all(images.cache_name(u) is None for u in bad))
urls, skipped = images.sources(registry(U2, OFFICIAL, U3, BAD_URL, "https://x.kurogames.com/a.svg"))
urls2, skipped2 = images.sources({"v": 1, "items": {"a": {}, "b": {"image": None}, "c": "x", "d": {"image": 5}}})
check("B2 物品表 → 要用的图片地址（去掉重复、排好序）和不合格的原因各几个；没有图片的物品、坏掉的条目都跳过；涉及的服务器列得出来",
      urls == sorted([OFFICIAL, U2, U3]) and skipped == {"不是官方的图片服务器": 1, "不是位图的地址": 1}
      and images.hosts(urls) == ["mc-wuwatappo.kurogames-global.com", "other.kurogames.com"]
      and urls2 == [] and skipped2 == {"不是 https 地址": 1} and images.sources(None) == ([], {})
      and images.sources({"items": None}) == ([], {}) and images.hosts([]) == [])
a = images.cached_path(OFFICIAL, CACHE) is None                 # 目录还不存在
CACHE.mkdir()
b = images.cached_path(OFFICIAL, CACHE) is None                 # 目录有了、文件没有
(CACHE / n1).write_bytes(b"")
c = images.cached_path(OFFICIAL, CACHE) is None                 # 空文件也算没有
(CACHE / n1).write_bytes(PNG)
check("B3 cached_path：缓存里有这个文件（而且不是空的）才算有；地址不合格的永远算没有",
      a and b and c and images.cached_path(OFFICIAL, CACHE) == CACHE / n1
      and images.cached_path("https://other.kurogames.com/app/atlas/0aaaaaaa-1bbb-2ccc-3ddd-4eeeeeeeeeee.png", CACHE) == CACHE / n1
      and images.cached_path(BAD_URL, CACHE) is None)

# ============================ C. 只收位图 ============================
with mock.patch.object(images, "MAX_IMAGE", 50):
    too_big = raises(images.ImageError, images.check_image, PNG[:51])
check("C  check_image：PNG / JPEG / GIF / WebP 原样放行；空的、太大的、网页、SVG、RIFF 但不是 WebP 的、BMP 的都拒收，说得清原因",
      [images.check_image(x) for x in (PNG, JPEG, GIF, WEBP)] == [PNG, JPEG, GIF, WEBP]
      and "大得离谱" in too_big and all("不是图片" in (raises(images.ImageError, images.check_image, x) or "")
                                   for x in (b"\x00", b"<!DOCTYPE html><html>x</html>", b'<svg xmlns="http://www.w3.org/2000/svg"/>',
                                             b"RIFF\x00\x00\x00\x00WAVE", b"BM\x00\x00", b"RIFF\x00\x00\x00\x00")))
check("C2 空文件单独说一句", "空文件" in raises(images.ImageError, images.check_image, b""))


# ============================ D. 取一张图 ============================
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


def http_error(code):
    return urllib.error.HTTPError(OFFICIAL, code, "err", {}, io.BytesIO(b"<html>secret</html>"))


op = FakeOpener(PNG)
got = images.fetch(OFFICIAL, opener=op, agent="wuwa-tappo-autochest/9.9.9")
req, timeout = op.calls[0]
check("D  fetch：GET「域名 + 路径」（查询串 ?v= 去掉）、只带 Accept 和 User-Agent（没有 cookie、Referer、正文）、带超时；"
      "返回验过文件头的字节",
      got == PNG and req.get_method() == "GET" and req.data is None
      and req.full_url == "https://mc-wuwatappo.kurogames-global.com/app/atlas/0aaaaaaa-1bbb-2ccc-3ddd-4eeeeeeeeeee.png"
      and req.get_header("Accept") == "image/png,image/jpeg,image/gif,image/webp"
      and req.get_header("User-agent") == "wuwa-tappo-autochest/9.9.9" and req.get_header("Cookie") is None
      and req.get_header("Referer") is None and timeout == images.TIMEOUT_SEC and len(op.calls) == 1)
messages = [raises(images.ImageError, images.fetch, url, opener=FakeOpener(outcome)) or "(没报错)"
            for url, outcome in [(BAD_URL, PNG), (OFFICIAL, b"<html/>"), (OFFICIAL, http_error(404)), (OFFICIAL, http_error(502)),
                                 (OFFICIAL, urllib.error.URLError(OSError("timed out"))), (OFFICIAL, ConnectionResetError()), (OFFICIAL, b"")]]
check("D2 地址不合格的不发（连接器一次都没用到）；服务器给的是网页 / 404 / 502 / 连不上 / 断开 / 空文件：各有一句说得清的话，"
      "不带服务器发来的内容",
      "不合格" in messages[0] and len(op.calls) == 1 and "不是图片" in messages[1] and "HTTP 404" in messages[2]
      and "HTTP 502" in messages[3] and "连不上" in messages[4] and "连不上" in messages[5] and "空文件" in messages[6]
      and "secret" not in " ".join(messages) and "<html" not in " ".join(messages))
with mock.patch.object(community, "build_opener", return_value=FakeOpener(PNG, PNG, PNG)) as build:
    images.fetch(OFFICIAL)
    images.fetch(OFFICIAL, direct=True)
    images.fetch("http://127.0.0.1:8787/a.png")
check("D3 不自己指定连接器时：默认按系统的代理设置走；--direct（direct=True）和本机地址才用不经代理的连接器",
      [c.args[0] for c in build.call_args_list] == [False, True, True])

# ============================ E. 把缓存补齐 ============================
shutil.rmtree(CACHE)
REG = registry(OFFICIAL, U2, U3, BAD_URL)
seen, pauses = [], []
CONTENT = {OFFICIAL: PNG, U2: JPEG}


def fake_fetch(url, opener=None, agent=images.UA, direct=False):
    seen.append(url)
    if url not in CONTENT:
        raise images.ImageError("图片服务器没有给出图片（HTTP 404）")
    return CONTENT[url]


def fake_sleep(sec):
    pauses.append(sec)


EMPTY = {"total": 0, "cached": 0, "downloaded": 0, "failed": 0, "errors": {}, "rest": 0, "skipped": {}}
with mock.patch.object(images, "fetch", fake_fetch), mock.patch.object(images.time, "sleep", fake_sleep):
    lines = []
    out = images.sync(REG, CACHE, progress=lambda done, total: lines.append((done, total)))
    first_seen, first_pauses = list(seen), list(pauses)         # 这时候只跑过第一回
    second = images.sync(REG, CACHE)
    limited = images.sync(registry(*[f"https://x.kurogames.com/{i}.png" for i in range(7)]), _tmp / "cap", limit=5)
    (_tmp / "blocker").write_text("x", encoding="utf-8")                 # 一个普通文件挡在前面：缓存目录建不出来
    blocked = raises(OSError, images.sync, REG, _tmp / "blocker" / "dir")
    nothing = images.sync(registry(), _tmp / "never" / "made")           # 没有要取的：连目录都不建
check("E  sync：缺的三张各取一次（顺序固定），取到的写进缓存目录（内容原样、没有 .tmp 残留），取不到的不写文件只记原因；"
      "返回的统计对得上；不合格的地址单独报个数；不存在的目录顺手建出来",
      first_seen == sorted([OFFICIAL, U2, U3]) and first_pauses == [images.PAUSE_SEC] * 2
      and out == {"total": 3, "cached": 0, "downloaded": 2, "failed": 1, "errors": {"图片服务器没有给出图片（HTTP 404）": 1},
                  "rest": 0, "skipped": {"不是官方的图片服务器": 1}}
      and sorted(p.name for p in CACHE.iterdir()) == sorted([n1, n2])
      and (CACHE / n1).read_bytes() == PNG and (CACHE / n2).read_bytes() == JPEG and not list(CACHE.glob("*.tmp"))
      and lines == [(1, 3), (2, 3), (3, 3)])
check("E2 再 sync 一次：已经有的 2 张不再取，只重试上次没取到的那 1 张；一次有上限（limit）时没轮到的报在 rest 里；"
      "两张之间歇 PAUSE_SEC（最后一张之后不歇）；缓存目录建不出来 → 抛 OSError（调用方据此提醒一句）",
      second == dict(EMPTY, total=3, cached=2, failed=1, errors={"图片服务器没有给出图片（HTTP 404）": 1},
                     skipped={"不是官方的图片服务器": 1})
      and limited == dict(EMPTY, total=7, failed=5, rest=2, errors={"图片服务器没有给出图片（HTTP 404）": 5})
      and seen.count(U3) == 2 and len(seen) == 3 + 1 + 5 and pauses == [images.PAUSE_SEC] * (2 + 4)
      and images.MAX_PER_RUN == 300 and images.PAUSE_SEC >= 0.2
      and blocked is not None and not (_tmp / "blocker" / "dir").exists()
      and nothing == EMPTY and not (_tmp / "never").exists())
shutil.rmtree(CACHE)

# ============================ F. 真的对着本机的一台假服务器 ============================


class Tiny(BaseHTTPRequestHandler):
    hits = []

    def do_GET(self):
        Tiny.hits.append(self.path)
        if self.path.startswith("/redir"):
            self.send_response(302)
            self.send_header("Location", "/target.png")
            self.end_headers()
        elif self.path.startswith("/page.png"):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<html>nope</html>")
        elif self.path.startswith("/a/x.png"):
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.end_headers()
            self.wfile.write(PNG)
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, *args):
        pass


tiny = ThreadingHTTPServer(("127.0.0.1", 0), Tiny)
threading.Thread(target=tiny.serve_forever, daemon=True).start()
LOCAL = f"http://127.0.0.1:{tiny.server_address[1]}"
try:
    got = images.fetch(LOCAL + "/a/x.png?v=9")
    redirect = raises(images.ImageError, images.fetch, LOCAL + "/redir.png") or ""
    page = raises(images.ImageError, images.fetch, LOCAL + "/page.png") or ""
    missing = raises(images.ImageError, images.fetch, LOCAL + "/none.png") or ""
    synced = images.sync(registry(LOCAL + "/a/x.png?v=1", LOCAL + "/none.png"), CACHE, pause=0)
finally:
    tiny.shutdown()
    tiny.server_close()
check("F  真的 urllib 对着本机的一台假服务器：取回一张 PNG；重定向不跟随（目标一次都没被请求）、网页不收、404 说得清；"
      "回环地址不走系统代理",
      got == PNG and "HTTP 302" in redirect and "不是图片" in page and "HTTP 404" in missing
      and Tiny.hits == ["/a/x.png", "/redir.png", "/page.png", "/none.png", "/a/x.png", "/none.png"]
      and synced == dict(EMPTY, total=2, downloaded=1, failed=1, errors={"图片服务器没有给出图片（HTTP 404）": 1}))
check("F2 回环地址不走系统代理；不跟随重定向（和 community 共用一个连接器）",
      not [h.proxies for h in community.build_opener(local=True).handlers if isinstance(h, urllib.request.ProxyHandler)]
      and any(isinstance(h, community._NoRedirect) for h in community.build_opener(local=True).handlers))


# ============================ G. 战报怎么用 ============================
NOW = datetime(2026, 12, 7, 12, 0)
TS = NOW.timestamp() - 3600
HIST = [{"ts": TS + i * 60, "side": "left" if i % 2 else "right", "item": f"accessory:a{i % 3}", "new": i % 2 == 0} for i in range(9)]
shutil.rmtree(CACHE, ignore_errors=True)
CACHE.mkdir()
(CACHE / n1).write_bytes(PNG)                                     # 只存了第一张
local = report.local_images(REG, CACHE, _tmp)
page_file = _tmp / "tappo_report.html"
path, data = report.generate(page_file, now=NOW, history=HIST, registry=REG, log_file=_tmp / "none.log",
                             bag_file=_tmp / "none.json", image_dir=CACHE)
page = page_file.read_text(encoding="utf-8")
LOCAL_SRC = f'src="tappo_images/{n1}"'
check("G  战报：缓存里有的图片用本地文件（相对战报的地址），没有的照旧用网上的地址；页脚说明了这件事；不留 .tmp；"
      "汇总数据里带着这张对照表",
      local == {OFFICIAL: f"tappo_images/{n1}"} and data["local_images"] == local and path == page_file
      and page.count("<img ") == 15 and page.count(LOCAL_SRC) == 5 and page.count(f'src="{U2}"') == 5
      and page.count(f'src="{U3}"') == 5 and f'src="{OFFICIAL}"' not in page and n2 not in page and "evil.example" not in page
      and "tappo_images/" in page.split("<footer>")[1] and not (_tmp / "tappo_report.html.tmp").exists())   # 每天 3 + 收集物 3 + 时间线 9
(CACHE / n2).write_bytes(JPEG)
four = {OFFICIAL: f"tappo_images/{n1}", U2: f"tappo_images/{n2}"}
g2 = [report.local_images(REG, CACHE, _tmp)]
(CACHE / n2).unlink()
g2.append(report.local_images(REG, CACHE, _tmp))
(CACHE / n1).unlink()
g2.append(report.local_images(REG, CACHE, _tmp))
(CACHE / n1).write_bytes(PNG)
g2.append(report.local_images(REG, CACHE, _tmp))
g2.append(report.local_images(registry(OFFICIAL), CACHE, _tmp / "sub" / "deeper"))
g2.append(report.local_images(registry(U2), CACHE, _tmp))
other_drive = report.local_images(registry(OFFICIAL), CACHE, Path("Z:/elsewhere/report.html") if not Path("Z:/").exists() else None)
check("G2 缓存里后来又有了 / 文件被删了：每次生成都重新看一遍缓存（不下载）；网页放在别的目录时相对地址跟着变；"
      "网页和缓存不在同一个盘上时不崩（改用 file:/// 的绝对地址）",
      g2 == [four, local, {}, local, {OFFICIAL: f"../../tappo_images/{n1}"}, {}]
      and isinstance(other_drive, dict) and list(other_drive) == [OFFICIAL]
      and other_drive[OFFICIAL] == CACHE.resolve().as_uri() + "/" + n1)
(CACHE / n1).write_bytes(PNG)


def boom(*_a, **_k):
    raise AssertionError("刷新战报时不该下载图片")


source = (ROOT / "report.py").read_text(encoding="utf-8")
check("G3 生成战报的代码里没有下载的调用：report.py 只用到 images 的 sources / cached_path / IMAGE_DIR（不碰 fetch、sync、urlopen）",
      "images.fetch" not in source and "images.sync" not in source and "urlopen" not in source
      and "images.sources(" in source and "images.cached_path(" in source and "images.IMAGE_DIR" in source
      and "import community" not in source and "import urllib" not in source)
(_tmp / "items.json").write_text(json.dumps(REG, ensure_ascii=False), encoding="utf-8")
(_tmp / "history.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in HIST), encoding="utf-8")
with mock.patch.object(images, "fetch", boom), mock.patch.object(images, "sync", boom), \
        mock.patch.object(images, "IMAGE_DIR", CACHE), \
        mock.patch.object(rewards, "ITEMS_FILE", _tmp / "items.json"), mock.patch.object(rewards, "HISTORY_FILE", _tmp / "history.jsonl"), \
        mock.patch.object(report, "LOG_FILE", _tmp / "none.log"):      # 数据文件都指向临时目录（默认的缓存目录也是）
    refreshed = report.refresh_if_exists(page_file, now=NOW)          # 守护每次开箱后走的就是这个（它只用默认值）
daemon_source = (ROOT / "tappo_autochest.py").read_text(encoding="utf-8")
check("G4 守护那条路（refresh_if_exists）只读已经存下的文件：把下载函数换成一调用就报错，刷新照样成功；"
      "守护自己的代码里没有图片、下载、urlopen 的字样",
      refreshed is True and LOCAL_SRC in page_file.read_text(encoding="utf-8")
      and not any(word in daemon_source for word in ("urlopen", "images.", "import images", "tappo_images", "kurogames")))

# ============================ H. python tappo.py report ============================
saved = rewards.HISTORY_FILE, rewards.ITEMS_FILE, report.REPORT_FILE, report.LOG_FILE, images.IMAGE_DIR
rewards.HISTORY_FILE, rewards.ITEMS_FILE = _tmp / "history.jsonl", _tmp / "items.json"
report.REPORT_FILE, report.LOG_FILE, images.IMAGE_DIR = _tmp / "tappo_report.html", _tmp / "none.log", CACHE
(_tmp / "items.json").write_text(json.dumps(REG, ensure_ascii=False), encoding="utf-8")
(_tmp / "history.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in HIST), encoding="utf-8")
shutil.rmtree(CACHE)
calls, direct_flags = [], []


def cli_fetch(url, opener=None, agent=images.UA, direct=False):
    calls.append(url)
    if url not in CONTENT:
        raise images.ImageError("连不上图片服务器（timed out）")
    return CONTENT[url]


def run_cli(args):
    out = io.StringIO()
    real_sync = images.sync
    with contextlib.redirect_stdout(out), mock.patch.object(images, "fetch", cli_fetch), \
            mock.patch.object(images, "sync", lambda *a, **kw: (direct_flags.append(kw.get("direct")), real_sync(*a, **kw))[1]):
        code = cli.main(list(args))
    return code, out.getvalue()


try:
    code, out = run_cli(["report", "--no-open"])
    page = (_tmp / "tappo_report.html").read_text(encoding="utf-8")
    parts = [("退出码", code == 0), ("先说明：一共几张、已经有几张", "战报要用 3 张图" in out and "已经有 0 张" in out),
             ("先说明：从哪个服务器取、取几张", "缺的 3 张要从官方图片服务器（mc-wuwatappo.kurogames-global.com、other.kurogames.com）各取一次" in out),
             ("先说明：不带什么、怎么不要这一步", "不带 cookie 和账号信息" in out and "一张一张地取" in out and "--no-download" in out),
             ("不合格的地址报了数", "有 1 个图片地址不是官方图片服务器上的位图" in out),
             ("按顺序取了 3 次", calls == sorted([OFFICIAL, U2, U3])), ("进度", "取图片 3/3" in out),
             ("没取到的说清楚", "有 1 张没取到（1 张：连不上图片服务器（timed out））：战报里这些图照旧用网上的地址" in out),
             ("战报照常生成", "战报已生成" in out and "<h1>" in page),
             ("战报里：有的用本地，没有的用网上的", LOCAL_SRC in page and f'src="tappo_images/{n2}"' in page and f'src="{U3}"' in page),
             ("缓存目录里是取到的那两张", sorted(p.name for p in CACHE.iterdir()) == sorted([n1, n2]))]
    check("H  python tappo.py report：取图之前先说明一共几张、已经有了几张、从哪个服务器取、不带什么、怎么不要这一步；"
          "取到 2 张、1 张没取到也说清楚；战报照常生成，图片有的用本地、没有的用网上的"
          + "".join(f"；没做到：{name}" for name, cond in parts if not cond), all(c for _, c in parts))
    calls.clear()
    code, out = run_cli(["report", "--no-open"])
    check("H2 再运行一次：已有的 2 张不再取，只重试上次没取到的那 1 张",
          code == 0 and calls == [U3] and "已经有 2 张" in out and "缺的 1 张要从官方图片服务器" in out)
    calls.clear()
    code, out = run_cli(["report", "--no-open", "--no-download"])
    check("H3 --no-download：完全不取（一次都不连），输出里不提取图这回事；战报照常生成",
          code == 0 and calls == [] and "物品图片缓存" not in out and "战报已生成" in out)
    (CACHE / images.cache_name(U3)).write_bytes(WEBP)
    code, out = run_cli(["report", "--no-open"])
    check("H4 图都齐了：说明「都齐了，这次不用联网」，一次都不取", code == 0 and calls == [] and "都齐了，这次不用联网" in out)
    calls.clear()
    (CACHE / n1).unlink()
    code, out = run_cli(["report", "--no-open", "--direct"])
    check("H5 --direct：取图时不经系统代理（sync 收到 direct=True），并说明这一句",
          code == 0 and direct_flags[-1] is True and calls == [OFFICIAL] and "这次不经系统代理，直接连" in out)
    calls.clear()
    (CACHE / n1).unlink()
    code, out = run_cli(["report", "--no-open"])
    check("H6 不加 --direct：默认按系统的代理设置走（sync 收到 False），提醒一句代理慢可以加 --direct",
          code == 0 and direct_flags[-1] is False and calls == [OFFICIAL]
          and "按系统的代理设置走" in out and "--direct 直连" in out
          and direct_flags == [False, False, True, False])        # H、H2 没加参数；H5 加了；H6 没加（H3、H4 不联网，不调 sync）
finally:
    rewards.HISTORY_FILE, rewards.ITEMS_FILE, report.REPORT_FILE, report.LOG_FILE, images.IMAGE_DIR = saved

# ============================ 收尾 ============================
after_files = listing()
check("Z  整个测试没有在项目目录里新增或改动任何文件（缓存、物品表、战报都只写临时目录），临时目录已清理"
      + "".join(f"；变了：{n}" for n in sorted({a[0] for a in after_files} ^ {b[0] for b in before_files})),
      after_files == before_files and shutil.rmtree(_tmp, ignore_errors=True) is None and not _tmp.exists())

failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} 通过" + (f"，失败: {failed}" if failed else ""))
sys.exit(1 if failed else 0)
