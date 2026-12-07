# -*- coding: utf-8 -*-
"""社区总概率：把去敏导出的爆率统计提交到服务器，再把大家合在一起的总概率取回来。

整个工具里只有这个模块会联网，而且只有 python tappo.py submit / community 会用到它：
守护、战报、export、tools/merge_stats.py 都不联网。发出去的就是 export 导出的那 11 个字段——
汇总后的整数和一个随机的贡献者编号；愿意的话再带一个可选的 uid_hint（UID 的首两位 + 末三位）。
服务器看得到你的 IP 地址和提交时间（任何联网都有这一条）。

服务器的地址：命令行 --to > 本目录 community.json 里的 "url" > DEFAULT_URL（社区服务器）。
服务器回的东西先过 odds.check_merged：结构不对就不显示；它发来的文字去掉控制字符后才打到终端上。
每次请求都带请求头 x-tappo-members: 1：新版服务器才会随汇总附上「带 UID 记号的贡献者名单」。
服务器还在 …/badge.svg 上出一张图片（汇总的 SVG），fetch_image() 取回来之前先过 check_image。
只用标准库。服务端的代码在 server/tappo-odds（腾讯云开发 CloudBase 的云函数），规则和 odds.py 一致。
"""
import http.client
import json
import re
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree

import odds

DEFAULT_URL = "https://exclusive-walrus-d6ew42fe4d659ab-1252942714.ap-shanghai.app.tcloudbase.com/tappo-odds"
                                                              # 社区服务器（2026-12-07 部署在腾讯云开发上，见 server/tappo-odds/README.md）
CONFIG_FILE = odds.EXPORT_FILE.with_name("community.json")   # 想用别的服务器：写 {"url": "https://…"}
TIMEOUT_SEC = 20
MAX_REPLY = 256 * 1024                                      # 服务器的回复最多读这么多字节
MAX_ERROR = 4096                                            # 出错时最多读这么多字节，从中找原因
UA = "wuwa-tappo-autochest"
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
MEMBERS_HEADER = {"x-tappo-members": "1"}         # 见文件开头：带了这个请求头才附上名单
# 服务器出的图片（badge.js 渲染的 SVG）会被存到本地、贴到公开的地方、被浏览器当图片渲染：
# 所以只认一张"素"的 SVG——固定的几种元素和属性，没有脚本、样式、外链、事件、注释
SVG_NS = "{http://www.w3.org/2000/svg}"
IMAGE_TAGS = ("svg", "g", "rect", "text")
IMAGE_NUMBER_ATTRS = ("width", "height", "viewBox", "x", "y", "rx")
IMAGE_ATTRS = IMAGE_NUMBER_ATTRS + ("role", "aria-label", "fill", "stroke", "font-family", "font-size",
                                    "font-weight", "text-anchor")
IMAGE_COLOR = re.compile(r"#[0-9a-fA-F]{3,8}|none")
IMAGE_NUMBER = re.compile(r"[-+0-9.,\s]+")


class CommunityError(Exception):
    """联网失败、服务器拒收、回复看不懂。message 可以直接给用户看：里面不带服务器发来的原始内容"""


def clean_text(text, limit=120):
    """服务器发来的一句话 → 可以放心打到终端上的版本：去掉控制字符（转义序列、方向控制符），限长"""
    text = "".join(ch for ch in str(text) if ch.isprintable())
    return text if len(text) <= limit else text[:limit] + "…"


def check_url(url):
    """服务器地址 → (地址或 None, 原因或 None)。必须是 https（只有本机地址可以是 http，测试用）；
    不能带用户名密码、查询串、#、空格"""
    try:
        parts = urlsplit(url if isinstance(url, str) else "")
        host, port = (parts.hostname or "").lower(), parts.port
    except ValueError:
        return None, "地址的格式不对"
    if parts.scheme != "https" and not (parts.scheme == "http" and host in LOCAL_HOSTS):
        return None, "地址必须是 https://（只有本机地址可以是 http）"
    if not host or parts.username is not None or parts.password is not None or port == 0:
        return None, "地址里要有主机名，不能带用户名密码"
    if parts.query or parts.fragment or "\\" in url or any(ch.isspace() for ch in url):
        return None, "地址里不能带查询串、#、空格"
    return url, None


def resolve_url(override=None, config_file=None):
    """实际使用的服务器地址 → (地址或 None, 原因或 None)。两个都是 None 表示还没有配置地址"""
    url = override.strip() if isinstance(override, str) else ""
    if not url:
        try:
            cfg = json.loads(Path(config_file or CONFIG_FILE).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, RecursionError):
            cfg = None
        url = cfg.get("url").strip() if isinstance(cfg, dict) and isinstance(cfg.get("url"), str) else ""
    if not url:
        url = DEFAULT_URL.strip()
    return (None, None) if not url else check_url(url)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None                      # 不跟随重定向：数据只发给填写的那个地址


def build_opener(local=False):
    """连接器：不跟随重定向。local=True（本机地址）不走系统代理——回环地址不需要代理，
    走了反而会被不认识 127.0.0.1 的代理挡下来"""
    handlers = [_NoRedirect()]
    if local:
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _http_error(e):
    """HTTPError（4xx、5xx、没跟随的 3xx）→ 给用户看的一句话。服务器在 4xx 里会带一句 reason"""
    try:
        raw = e.read(MAX_ERROR)
    except Exception:
        raw = b""
    try:
        obj = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        obj = None
    reason = obj.get("reason") if isinstance(obj, dict) else None
    reason = clean_text(reason) if isinstance(reason, str) and reason.strip() else ""
    if e.code == 404:
        return "服务器返回 404：这个地址上没有社区汇总服务（地址不对，或者还没部署）"
    if 300 <= e.code < 400:
        return f"服务器返回了重定向（HTTP {e.code}），没有跟随：检查一下地址"
    if e.code >= 500:
        return f"服务器出了毛病（HTTP {e.code}{'：' + reason if reason else ''}），过一会儿再试"
    return f"服务器拒收（HTTP {e.code}{'：' + reason if reason else ''}）"


def _send(url, payload=None, opener=None, agent=UA, accept="application/json"):
    """发一个请求（payload 为 None 是 GET，否则 POST 一段 JSON），返回回复的原始字节。
    出错抛 CommunityError，原因里只放能直接给用户看的话"""
    headers = {"Accept": accept, "User-Agent": agent, **MEMBERS_HEADER}
    body = None
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=body, headers=headers, method="GET" if body is None else "POST")
    local = (urlsplit(url).hostname or "").lower() in LOCAL_HOSTS
    try:
        with (opener or build_opener(local)).open(req, timeout=TIMEOUT_SEC) as resp:
            raw = resp.read(MAX_REPLY + 1)
    except urllib.error.HTTPError as e:
        raise CommunityError(_http_error(e)) from None
    except (OSError, http.client.HTTPException) as e:      # URLError、超时、连接被断开都算
        raise CommunityError(f"连不上服务器（{clean_text(getattr(e, 'reason', e), 160)}）") from None
    if len(raw) > MAX_REPLY:
        raise CommunityError("服务器的回复大得离谱，不看了")
    return raw


def _request(url, payload=None, opener=None, agent=UA):
    """发一个请求，返回回复里的 JSON 对象。出错抛 CommunityError，原因里只放能直接给用户看的话"""
    raw = _send(url, payload, opener, agent)
    try:
        reply = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise CommunityError("服务器的回复不是合法的 JSON") from None
    if not isinstance(reply, dict):
        raise CommunityError("服务器的回复不是一个 JSON 对象")
    return reply


def check_reply(reply):
    """服务器的回复 → (汇总或 None, 原因或 None)。只认 ok 和 merged 两个字段，merged 交给 odds.check_merged"""
    if not isinstance(reply, dict) or reply.get("ok") is not True:
        return None, "没有 ok 标记"
    merged, why = odds.check_merged(reply.get("merged"))
    return merged, f"汇总不合格：{why}" if merged is None else None


def image_url(url):
    """服务器地址 → 图片的地址（同一个路径下的 badge.svg）。图片十分钟更新一次，引用它的人再多也只重画这么勤"""
    return url.rstrip("/") + "/badge.svg"


def check_image(raw):
    """服务器发来的图片 → (SVG 文本或 None, 原因或 None)。要求见文件开头「IMAGE_TAGS」那一段；
    原因里只说哪一条不合格，不回显图片的内容"""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, "不是 UTF-8 文本"
    if not text.startswith("<svg") or "<!--" in text or "<?" in text or "<!" in text:
        return None, "不是一张素 SVG 图片"
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError:
        return None, "图片的内容不是合法的 XML"
    for el in root.iter():
        name = el.tag[len(SVG_NS):] if isinstance(el.tag, str) and el.tag.startswith(SVG_NS) else None
        if name not in IMAGE_TAGS:
            return None, "图片里有不认识的元素"
        for key, value in el.attrib.items():
            if key not in IMAGE_ATTRS:
                return None, "图片里有不认识的属性"
            if key in ("fill", "stroke") and not IMAGE_COLOR.fullmatch(value):
                return None, "图片里的颜色写得不对"
            if key in IMAGE_NUMBER_ATTRS and not IMAGE_NUMBER.fullmatch(value):
                return None, "图片里的数字写得不对"
    return text, None


def fetch_totals(url, opener=None, agent=UA):
    """GET：大家合在一起的总概率（结构和 tools/merge_stats.py 算出来的一样，另加 contributors、members）"""
    merged, why = check_reply(_request(url, opener=opener, agent=agent))
    if merged is None:
        raise CommunityError(f"服务器的回复看不懂（{why}）")
    return merged


def fetch_image(url, opener=None, agent=UA):
    """GET 服务器出的图片（badge.svg）→ 过了 check_image 的 SVG 文本。取不到、不合格都抛 CommunityError"""
    try:
        raw = _send(image_url(url), opener=opener, agent=agent, accept="image/svg+xml,image/*;q=0.8,*/*;q=0.5")
    except CommunityError as e:
        raise CommunityError(f"取图片失败：{e}") from None
    image, why = check_image(raw)
    if image is None:
        raise CommunityError(f"服务器发来的图片不对（{why}）")
    return image


def submit(export, url, opener=None, agent=UA):
    """POST 一份导出（就是 export 写出来的那个对象）→ (服务器上合在一起的汇总, 这份数据有没有被采用)。
    发之前先在本地过一遍校验：自己都通不过的东西不往外发。发出去的是校验后的那份（只有约定的键）"""
    clean, why = odds.check_export(export)
    if clean is None:
        raise CommunityError(f"要提交的数据没通过本地校验（{why}），没有发送。先运行 python tappo.py export 看看")
    reply = _request(url, clean, opener, agent)
    merged, why = check_reply(reply)
    if merged is None:
        raise CommunityError(f"服务器的回复看不懂（{why}）。数据可能已经到了服务器，"
                             "运行 python tappo.py community 可以再看一眼")
    return merged, reply.get("stored") is True


def text_lines(merged):
    """汇总 → 命令行里逐行的表格（数字全是本机按服务器给的整数算的，服务器发来的文字一概不显示）"""
    return odds.text_lines(merged) + odds.month_lines(merged) + odds.member_lines(merged)
