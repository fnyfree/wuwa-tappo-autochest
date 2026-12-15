# -*- coding: utf-8 -*-
"""物品图片的本地缓存：把战报里用到的官方物品图片各取一次，存进本目录的 tappo_images/。

为什么要有它：战报里的图片地址指向官方资源服务器，每打开一次战报，浏览器都会去那里重新取一遍。
存一份在本机之后，看战报完全不联网，官方服务器上也少了一批请求。

谁会下载：只有 python tappo.py report（用户自己运行的命令）。它先说清楚要取几张、从哪个服务器，
再一张一张地取——不并发，两张之间歇一下，已经存下的不再取。
走不走代理：默认按系统的代理设置（和浏览器一样，不擅自绕过使用者自己配的代理）；
python tappo.py report --direct 才不经代理直连官方图片服务器（代理很慢的时候用）。
守护每次开箱后刷新战报时只读已经存下的文件，从不下载（report.refresh_if_exists → report.generate）。

取图时的规矩：
  - 只认物品表里记下的、官方图片服务器上的 https 地址（本机地址可以是 http，测试用）
  - 发出去的只有图片的路径（域名 + 路径，不带查询串）：不带 cookie、Referer、任何账号信息；不跟随重定向
  - 只收位图（PNG / JPEG / GIF / WebP，按文件头认）：缓存里的文件会被浏览器从本地打开，网页和 SVG 一律不存
只用标准库。"""
import hashlib
import http.client
import os
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import community
import rewards

HERE = Path(__file__).resolve().parent
IMAGE_DIR = HERE / "tappo_images"                    # 缓存目录：和战报放在一起，浏览器直接读本地文件
OFFICIAL_HOST_SUFFIXES = ("kurogames-global.com", "kurogames.com")    # 只从官方的图片服务器取
UA = "wuwa-tappo-autochest"
TIMEOUT_SEC = 30                                     # 走系统代理时有的网络一张要十几秒
PAUSE_SEC = 0.25                                     # 两张之间歇一会儿：不并发、不连发
MAX_PER_RUN = 300                                    # 一条命令最多取这么多张
MAX_IMAGE = 4 * 1024 * 1024                          # 一张物品图标几十 KB，超过这个大小的一定不是它
EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp")
MAGIC = (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a", b"RIFF")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class ImageError(Exception):
    """取图失败。message 可以直接给用户看：里面不带服务器发来的内容"""


def check_source(url):
    """物品表里记下的一个图片地址 → (地址或 None, 原因或 None)。只认官方图片服务器上的 https 图片地址；
    查询串可以有（页面给的 ?v=时间戳），取图时会去掉"""
    try:
        parts = urlsplit(url if isinstance(url, str) else "")
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return None, "地址的格式不对"
    local = parts.scheme == "http" and host in LOCAL_HOSTS
    if parts.scheme != "https" and not local:
        return None, "不是 https 地址"
    if not host or parts.username is not None or parts.password is not None or port == 0:
        return None, "地址里要有主机名，不能带用户名密码"
    if not local and not any(host == s or host.endswith("." + s) for s in OFFICIAL_HOST_SUFFIXES):
        return None, "不是官方的图片服务器"
    if not any(parts.path.lower().endswith(ext) for ext in EXTS):
        return None, "不是位图的地址"
    if parts.fragment or "\\" in url or any(ch.isspace() for ch in url):
        return None, "地址的写法不对"
    return url, None


def cache_name(url):
    """图片地址 → 缓存里的文件名：路径的哈希 + 原来的扩展名。域名和查询串不参与
    （同一个物品换了 ?v= 时间戳、或者换了台服务器，还是同一个文件）。地址不合格 → None"""
    src, _ = check_source(url)
    if src is None:
        return None
    path = urlsplit(src).path
    ext = next(e for e in EXTS if path.lower().endswith(e))
    return hashlib.sha256(path.lower().encode("utf-8")).hexdigest()[:32] + (".jpg" if ext == ".jpeg" else ext)


def sources(registry):
    """物品表里所有见过的物品图片地址 → (去掉重复的地址列表, {不合格的原因: 个数})"""
    urls, skipped = set(), {}
    for info in ((registry or {}).get("items") or {}).values():
        src = info.get("image") if isinstance(info, dict) else None
        if not src:
            continue
        ok, why = check_source(src)
        if ok:
            urls.add(ok)
        else:
            skipped[why] = skipped.get(why, 0) + 1
    return sorted(urls), skipped


def hosts(urls):
    """这些图片地址涉及的服务器（去重、排好序），给用户看的"""
    return sorted({(urlsplit(u).hostname or "").lower() for u in urls})


def cached_path(url, image_dir=None):
    """这张图在缓存里 → 它的路径；不在 → None"""
    name = cache_name(url)
    path = Path(image_dir or IMAGE_DIR) / name if name else None
    return path if path is not None and path.is_file() and path.stat().st_size else None


def check_image(raw):
    """服务器给的字节 → 原样返回；空的、太大的、不是 PNG / JPEG / GIF / WebP（按文件头认）→ 抛 ImageError。
    网页和 SVG 一律不收：SVG 里可以带脚本"""
    if not raw:
        raise ImageError("服务器给的是空文件")
    if len(raw) > MAX_IMAGE:
        raise ImageError("图片大得离谱，不像一张物品图标")
    if not any(raw.startswith(magic) for magic in MAGIC) or (raw[:4] == b"RIFF" and raw[8:12] != b"WEBP"):
        raise ImageError("不是图片（PNG / JPEG / GIF / WebP 以外的不收）")
    return raw


def fetch(url, opener=None, agent=UA, direct=False):
    """取一张图 → 图片的字节（先验文件头）。出错抛 ImageError。
    请求里只有域名 + 路径：查询串、cookie、Referer 都没有；连接器不跟随重定向（community.build_opener）。
    direct=True 不走系统代理（本机地址本来就不走）"""
    src, why = check_source(url)
    if src is None:
        raise ImageError(f"图片地址不合格（{why}）")
    parts = urlsplit(src)
    target = parts._replace(query="", fragment="").geturl()
    req = urllib.request.Request(target, method="GET",
                                 headers={"Accept": "image/png,image/jpeg,image/gif,image/webp", "User-Agent": agent})
    local = direct or (parts.hostname or "").lower() in LOCAL_HOSTS
    try:
        with (opener or community.build_opener(local)).open(req, timeout=TIMEOUT_SEC) as resp:
            raw = resp.read(MAX_IMAGE + 1)
    except urllib.error.HTTPError as e:
        raise ImageError(f"图片服务器没有给出图片（HTTP {e.code}）") from None
    except (OSError, http.client.HTTPException) as e:
        raise ImageError(f"连不上图片服务器（{str(getattr(e, 'reason', e))[:120]}）") from None
    return check_image(raw)


def sync(registry, image_dir=None, opener=None, agent=UA, pause=PAUSE_SEC, limit=MAX_PER_RUN, progress=None,
         direct=False):
    """把战报要用的图片补齐到缓存里。已有的不再取；不并发；两张之间歇 pause 秒；一次最多取 limit 张。
    direct=True：不经系统代理直连（默认按系统的代理设置）。
    progress(已处理, 总数) 用来给用户看进度。返回：
      total       战报要用的图片数
      cached      一开始就在缓存里的
      downloaded  这次取到的
      failed      没取到的个数，errors 是 {原因: 个数}
      rest        因为超过 limit 这次没轮到的
      skipped     物品表里不合格的地址 {原因: 个数}"""
    image_dir = Path(image_dir or IMAGE_DIR)
    urls, skipped = sources(registry)
    todo = [u for u in urls if cached_path(u, image_dir) is None]
    out = {"total": len(urls), "cached": len(urls) - len(todo), "downloaded": 0, "failed": 0, "errors": {},
           "rest": 0, "skipped": skipped}
    todo, out["rest"] = todo[:limit], max(0, len(todo) - limit)
    if not todo:
        return out
    image_dir.mkdir(parents=True, exist_ok=True)
    for i, url in enumerate(todo):
        if i and pause:
            time.sleep(pause)
        try:
            raw = fetch(url, opener, agent, direct)
            final = image_dir / cache_name(url)
            tmp = final.with_name(f"{final.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
            try:
                tmp.write_bytes(raw)                 # 唯一临时文件（pid+随机）：并发跑也不共抢一个 .tmp；
                os.replace(tmp, final)               # 取到一半断电不会留下半个文件
            except OSError:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
            out["downloaded"] += 1
        except (ImageError, OSError) as e:
            out["failed"] += 1
            why = str(e)[:160]
            out["errors"][why] = out["errors"].get(why, 0) + 1
        if progress:
            progress(i + 1, len(todo))
    return out
