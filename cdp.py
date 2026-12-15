# -*- coding: utf-8 -*-
"""Wuwa Tappo CDP 客户端封装（调试端口 9223）。只用标准库，不依赖任何第三方包。

WebSocket 客户端是自己写的最小实现（_WebSocket）：守护由计划任务用 pythonw 在后台拉起，
第三方包装没装、装在哪个 Python 里，都是看不见的失败点。实际用到的只有本机 ws://、
文本消息收发，所以不引通用库。
"""
import base64
import collections
import hashlib
import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

CDP_PORT = 9223
# 2026-11-22 踩坑：Chromium 的 DevTools 端口只绑 "localhost" 解析到的第一个地址，
# 本机某晚起解析成 IPv6 → 只监听 [::1]:9223，127.0.0.1 直接拒绝。
# 探测两个协议族，谁通用谁。
CANDIDATE_BASES = [f"http://127.0.0.1:{CDP_PORT}", f"http://localhost:{CDP_PORT}",
                   f"http://[::1]:{CDP_PORT}"]
_base = None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """DevTools 的 /json 端点从不重定向：出现 3xx 只可能是系统代理（或别的中间人）在指路。
    拒绝跟随（redirect_request 返回 None → urllib 抛 HTTPError），宁可当这次探测失败"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# 本地回环专用 opener：绕过系统代理（Clash / v2rayN 等常把全局代理开到 [::1] 也拦），
# 且拒绝任何重定向。只用于 CANDIDATE_BASES 这些回环地址
_LOCAL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


class PortUnavailable(RuntimeError):
    """调试端口本身不可达（回环上没有任何监听）。专门一类：守护靠它区分
    「连续端口失联」（才考虑接管/重启应用）和「端口在、目标页没就绪 / 握手失败」
    （绝不因此强杀应用）"""


def _is_connection_error(exc):
    """连接层面的不可达（压根没得到任何 HTTP 应答）。得到了 HTTP 状态码——哪怕是
    4xx/5xx——都说明端口上有个活着的 HTTP 服务，不算「端口不可达」"""
    if isinstance(exc, urllib.error.HTTPError):
        return False
    if isinstance(exc, urllib.error.URLError):
        return not isinstance(getattr(exc, "reason", None), urllib.error.HTTPError)
    return isinstance(exc, OSError) and not isinstance(exc, urllib.error.URLError)


def _probe(avoid=()):
    """按顺序探测候选地址的 /json/version → (可用的地址或 None, 拿到过的 HTTP 状态或 None)。
    avoid 里的地址排到最后才考虑：它刚刚在 /json/list 上失败过，先试别的候选，
    别人都不行再用它（它的 /json/version 可能还是好的）。拿到过任何 HTTP 状态——
    哪怕 4xx/5xx——都说明端口上有个活着的 HTTP 服务，这是「端口活着」的证据"""
    got_status = None
    order = [b for b in CANDIDATE_BASES if b not in avoid] + [b for b in CANDIDATE_BASES if b in avoid]
    for b in order:
        try:
            with _LOCAL_OPENER.open(b + "/json/version", timeout=3) as r:
                if r.status == 200:
                    return b, 200
                got_status = r.status
        except urllib.error.HTTPError as e:
            got_status = e.code      # 端口活着、回了错误状态：不是不可达，是「答非所问」
        except Exception:
            continue
    return None, got_status


def http_base(avoid=(), evidence=None):
    """探测/返回调试端口的基地址。avoid 里的地址最后才考虑（见 _probe）；
    evidence 是一个 dict：探测中拿到过任何 HTTP 应答时会被标上 evidence["http"]=True，
    调用方（get_targets）靠它区分「端口活着但不正常」和「端口真的没了」"""
    global _base
    if _base and _base not in avoid:
        return _base                 # 缓存命中：这次没发探测，不构成新的应答证据
    base, got_status = _probe(avoid)
    if evidence is not None and got_status is not None:
        evidence["http"] = True
    if base:
        _base = base
        return base
    if got_status is not None:
        # 所有候选里至少有一个回了 HTTP：有别的东西占着这个端口（或 DevTools 病了），
        # 不能当端口失联去累计/杀应用，按普通连接失败处理
        raise RuntimeError(f"调试端口可达但 /json/version 异常（HTTP {got_status}），"
                           f"是否有别的程序占用 {CDP_PORT}？")
    raise PortUnavailable(f"调试端口不通（{CDP_PORT}，IPv4/IPv6 均未监听），应用是否带调试端口启动？")


def drop_base_cache():
    """应用重启后端口可能换协议族，失败时清缓存让下次重新探测"""
    global _base
    _base = None


# 事件缓冲的上限。宠物页面很忙（Tauri 的 IPC 每秒好几次），开着 Network 域时事件也多；
# 调用方只在开箱前后那一小段里需要它们，取走即清空
EVENT_BUFFER = 4000


def get_targets():
    avoid = set()                       # 在 /json/list 上失败过的地址：重探时先试别的
    evidence = {"http": False}          # 本次调用里拿到过任何 HTTP 应答（version 200 / 错误状态都算）：
                                        # 证据跨轮保留——首轮 version 200、重探全拒也不许报端口失联
    last_error = None
    # 最多「候选数 + 1」轮：缓存命中算一轮，之后每失败一个地址就换下一个候选，
    # 三个回环地址都会被试到（前两址 list 超时也继续试第三址）
    for _attempt in range(len(CANDIDATE_BASES) + 1):
        try:
            base = http_base(avoid, evidence)
        except PortUnavailable:
            if evidence["http"]:
                # 首探拿到过 HTTP 应答（200 或 503 一类）、重探全拒：早先的证据仍在——
                # 报真实失败，不算端口失联
                raise last_error
            raise
        except Exception as first_err:
            # http_base 探测失败（比如 /json/version 回了 503、或缓存的协议族超时）：清掉
            # 缓存把候选重新探一遍（应用重启后端口可能换了 IPv4/IPv6）。二次探测同样受
            # 证据保护：全拒时只要本次调用里拿到过任何 HTTP 应答（首轮 200 或 503 都算），
            # 报真实失败（还没有 last_error 就报首轮的原始异常）、绝不抛 PortUnavailable
            drop_base_cache()
            try:
                base = http_base(avoid, evidence)
            except PortUnavailable:
                if evidence["http"]:
                    raise last_error if last_error is not None else first_err
                raise
        try:
            resp = _LOCAL_OPENER.open(base + "/json/list", timeout=5)     # 连接阶段
        except urllib.error.HTTPError:
            drop_base_cache()
            raise                       # 端口活着但回了错误状态：不是端口不可达
        except Exception as e:
            drop_base_cache()
            avoid.add(base)             # 这个地址 /json/list 没成：下一轮把它排到最后、先试别的
            last_error = e
            # 这个地址刚刚还在应答吗？补一次 /json/version 当证据（缓存命中没探测过它）：
            # 还活着就绝不能在后面报成端口失联去累计/杀应用
            try:
                with _LOCAL_OPENER.open(base + "/json/version", timeout=3):
                    evidence["http"] = True
            except urllib.error.HTTPError:
                evidence["http"] = True
            except Exception:
                pass
            continue
        try:
            with resp:
                return json.load(resp)  # 读取阶段：拿到了 HTTP 200，正文超时/坏内容不算端口不可达
        except Exception:
            drop_base_cache()
            raise
    if evidence["http"]:
        # 有候选给过 HTTP 应答（比如 /json/version 是 200、只是 /json/list 超时）：
        # 端口明明活着，把真实失败原样交出去——绝不报成端口失联去累计/杀应用
        raise last_error
    raise PortUnavailable(f"调试端口失联（{CDP_PORT}，重探各候选后仍不可达: {last_error!r})")


INSTALLER_ROUTE = "#/installer"


def is_installer_page(url):
    """更新安装器自己的 WebView 页面（#/installer）。Tappo 拉起安装器时把调试端口环境
    变量一并传了下去，应用退出后 9223 端口上挂的就是安装器页面——它没有宠物页面的
    Pinia 登录态，绝不能当成宠物页面（2026-12-01 v1.0.6 更新：守护把它当宠物页，
    误报了 40 分钟"掉登录"，也没给安装器让路）"""
    return INSTALLER_ROUTE in (url or "")


def is_pet_page(url):
    """宠物主页面：tauri.localhost 的根路由（http://tauri.localhost/#/）。
    端口上还挂着 about / oss-notice / toast / update / login / panel 等子路由，
    那些是独立的功能窗口，没有宠物的 Pinia 状态"""
    u = urllib.parse.urlsplit(url or "")
    return (u.scheme == "http" and u.netloc == "tauri.localhost"
            and u.path in ("", "/", "/index.html") and u.fragment in ("", "/", "#"))


def find_pet_ws():
    """返回宠物主页面（tauri.localhost/#/ 根路由）的 WebSocket 调试地址。
    只认宠物页本身，绝不兜底连到别的窗口：登录页/面板这些子路由窗口没有宠物的
    Pinia 状态，常驻在上面等于守护瞎着眼（误报掉登录、读不到按钮）。宠物页还没
    挂上（应用启动初期/URL 形式变了）时返回 (None, None)——那是「目标未就绪」，
    守护等下一轮重新选择就是，不该去杀应用，更不该凑合连一个错页面"""
    for t in get_targets():
        if (t.get("type") == "page" and not is_installer_page(t.get("url"))
                and is_pet_page(t.get("url"))):
            return t["webSocketDebuggerUrl"], t["id"]
    return None, None


# ---------------------------------------------------------------------------
# 最小 WebSocket 客户端（RFC 6455 的够用子集）
# ---------------------------------------------------------------------------
_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_OP_CONT, _OP_TEXT, _OP_BINARY, _OP_CLOSE, _OP_PING, _OP_PONG = 0, 1, 2, 8, 9, 10
# 握手响应头 / 单条重组消息的安全上限：对端（或流里的脏数据）报出一个天文数字的长度时，
# 别陪着它把内存吃穿
MAX_HANDSHAKE_BYTES = 64 * 1024
MAX_MESSAGE_BYTES = 64 * 1024 * 1024


class ConnectionClosed(RuntimeError):
    """调试连接不可用：应用退出、页面重载、对端发了关闭帧，或收到解析不了的帧。
    调用方重新 CDP() 即可"""


def _mask(data, key):
    """掩码运算：负载逐字节与 4 字节密钥循环异或（加掩码和解掩码是同一个运算）"""
    return bytes(b ^ key[i & 3] for i, b in enumerate(data))


def encode_frame(opcode, payload):
    """客户端 → 服务端的一个帧：FIN=1、带随机掩码（协议强制客户端必须掩码）。
    长度字段用最短编码：小于 126 走 7 位，小于 65536 走 16 位，其余走 64 位"""
    n = len(payload)
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 65536:
        head += bytes([0x80 | 126]) + n.to_bytes(2, "big")
    else:
        head += bytes([0x80 | 127]) + n.to_bytes(8, "big")
    mask = os.urandom(4)
    return head + mask + _mask(payload, mask)


def decode_frame(buf, max_payload=None):
    """从 buf（已收到、尚未消费的字节）解出第一个完整的帧，返回
    (fin, opcode, payload, 已消费字节数)；数据还不完整就返回 None，半帧留在 buf 里等下次。
    服务端发来的帧不带掩码。
    长度上限在读头时就卡死：对端声明一个天文数字的负载（或控制帧超 125 字节/被分片）
    立刻判为坏连接，绝不做「先把整帧吃进内存再检查」——上限给 max_payload（默认
    MAX_MESSAGE_BYTES），分片续帧由调用方按剩余额度收紧"""
    if len(buf) < 2:
        return None
    b0, b1 = buf[0], buf[1]
    if b0 & 0x70:
        raise ConnectionClosed("对端的帧带了 RSV 位（未协商的扩展），解析不了")
    masked, length, pos = bool(b1 & 0x80), b1 & 0x7F, 2
    if length == 126:
        if len(buf) < 4:
            return None
        length, pos = int.from_bytes(buf[2:4], "big"), 4
    elif length == 127:
        if len(buf) < 10:
            return None
        length, pos = int.from_bytes(buf[2:10], "big"), 10
    if masked:
        raise ConnectionClosed("服务端不该发带掩码的帧")
    opcode = b0 & 0x0F
    if opcode >= 8:                       # 控制帧（close/ping/pong）：RFC 6455 §5.5
        if length > 125:
            raise ConnectionClosed("控制帧负载超过 125 字节（违反 RFC 6455）")
        if not b0 & 0x80:
            raise ConnectionClosed("控制帧不允许分片（违反 RFC 6455）")
    if max_payload is None:
        max_payload = MAX_MESSAGE_BYTES
    if length > max_payload:
        raise ConnectionClosed(f"帧声明的负载长度 {length} 超过 {max_payload} 的上限")
    if len(buf) < pos + length:
        return None
    return bool(b0 & 0x80), opcode, bytes(buf[pos:pos + length]), pos + length


class _WebSocket:
    """本机 ws:// 的最小客户端：握手、收发文本消息、分片重组、自动回应 ping。
    没有后台线程：只在 recv() 被调用时才读 socket、回应 ping（和 websocket-client 一样；
    Chromium 的 DevTools 服务端本身不发 ping，守护每 15~30 秒必有一次读取）。
    每一步都带超时，任何情况下不会无限阻塞；连接一旦不可用就关掉 socket 并抛 ConnectionClosed。

    分片重组状态（_frag_op / _frag_parts）是实例属性：一条消息分了几片、收齐一半时
    recv() 超时返回，之后再来 recv() 还能接着拼（局部变量的话状态就丢了，续帧会被当成
    协议错误白白废掉一条连接）。已消费的字节都在 _buf 里，帧边界上的超时不会让字节流错位"""

    def __init__(self, url, timeout):
        u = urllib.parse.urlsplit(url)
        if u.scheme != "ws" or not u.hostname:
            raise ValueError(f"不是 ws:// 地址: {url}")
        self.timeout = timeout           # 建连/发送用的默认超时；recv 可以按调用方预算收紧
        self._buf = bytearray()          # 已收到、尚未解析的字节
        self._frag_op = None             # 正在拼的分片消息的首帧 opcode（None = 没有拼到一半的消息）
        self._frag_parts = []            # 已收到的分片
        self._frag_len = 0               # 已累计的分片字节数（安全上限用）
        self._sock = socket.create_connection((u.hostname, u.port or 80), timeout=timeout)
        try:
            self._sock.settimeout(timeout)
            # 不带 Origin 头：Chromium 的 DevTools 端口默认拒绝带 Origin 的握手
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            target = (u.path or "/") + ("?" + u.query if u.query else "")
            request = (f"GET {target} HTTP/1.1\r\n"
                       f"Host: {u.netloc}\r\n"
                       f"Upgrade: websocket\r\n"
                       f"Connection: Upgrade\r\n"
                       f"Sec-WebSocket-Key: {key}\r\n"
                       f"Sec-WebSocket-Version: 13\r\n"
                       f"\r\n")
            self._sock.sendall(request.encode("ascii"))
            head = self._read_head()
            status = head.split(b"\r\n", 1)[0]
            if b" 101 " not in status:
                raise ConnectionClosed("WebSocket 握手被拒绝: " + status.decode("latin-1"))
            expect = base64.b64encode(hashlib.sha1((key + _GUID).encode("ascii")).digest())
            if expect not in head:
                raise ConnectionClosed("WebSocket 握手校验失败（Sec-WebSocket-Accept 不匹配）")
        except Exception:
            self._sock.close()
            raise

    def _fill(self):
        try:
            chunk = self._sock.recv(65536)
        except socket.timeout:
            raise                         # 只是这一轮没等到数据，连接还好着
        except OSError as e:              # 连接被复位之类：这条连接已经废了
            self._fail(f"读取失败: {e}")
        if not chunk:
            self._fail("连接已被对端关闭")
        self._buf += chunk

    def _close_sock(self):
        try:
            self._sock.close()
        except OSError:
            pass

    def _fail(self, why):
        """连接不可用了：先把 socket 关掉再抛，不留给垃圾回收去收（调用方手里可能还攥着这个对象）"""
        self._frag_op, self._frag_parts, self._frag_len = None, [], 0
        self._close_sock()
        raise ConnectionClosed(why)

    def _read_head(self):
        """读到 HTTP 响应头结束（空行）为止；多读进来的字节留在缓冲里给帧解析用。
        响应头大小有上限，带没带终止符都一样：超长（不管最后有没有空行）按坏连接
        处理，别陪它吃内存"""
        while True:
            i = self._buf.find(b"\r\n\r\n")
            if i >= 0:
                if i > MAX_HANDSHAKE_BYTES:
                    self._fail(f"WebSocket 握手响应头超过 {MAX_HANDSHAKE_BYTES} 字节")
                head = bytes(self._buf[:i])
                del self._buf[:i + 4]
                return head
            if len(self._buf) > MAX_HANDSHAKE_BYTES:
                self._fail(f"WebSocket 握手响应头超过 {MAX_HANDSHAKE_BYTES} 字节")
            self._fill()

    def _recv_frame(self, deadline=None):
        """从缓冲里解出一个完整帧；缓冲里数据不够就再读 socket。
        deadline（单调时钟）给了就遵守：等不到下一个字节时按剩余预算设 socket 超时。
        读半截帧时超时/出错：这条连接按坏掉处理立刻 _fail——半截帧的后续字节到不到、
        到多少全说不准，留着只会错位。只有帧边界上（缓冲里没有半截帧）的超时才是
        干净的「这轮没等到数据」，连接和分片状态都保留"""
        while True:
            try:
                frame = decode_frame(self._buf, max_payload=max(0, MAX_MESSAGE_BYTES - self._frag_len))
            except ConnectionClosed:      # 解析不了的帧 / 声明超限：这条连接不能再用了
                self._close_sock()
                raise
            if frame is not None:
                del self._buf[:frame[3]]
                return frame[:3]
            if deadline is not None:
                left = deadline - time.monotonic()
                if left <= 0:
                    self._half_frame_timeout()
                self._sock.settimeout(left)
            try:
                self._fill()
            except socket.timeout:
                self._half_frame_timeout()
                raise

    def _half_frame_timeout(self):
        """缓冲里躺着半截帧时等不到后续：连接废了，别把错位的字节流留给下一次"""
        if self._buf:
            self._fail("读到半个帧时超时/中断，字节流完整性已不可信")
        raise socket.timeout()

    def send(self, text, timeout=None):
        # 发送前显式设超时（不被上次 recv 残留的极小超时污染，也不超过调用方预算）：
        # 发送卡这么一下就误报失败太冤；发送失败（含超时）= 这条连接废了
        try:
            self._sock.settimeout(self.timeout if timeout is None else min(self.timeout, timeout))
            self._sock.sendall(encode_frame(_OP_TEXT, text.encode("utf-8")))
        except OSError as e:
            self._fail(f"发送失败: {e}")

    def settimeout(self, seconds):
        """之后每次 recv 最多等多久；等不到抛 socket.timeout。同步记到 self.timeout：
        之后无参的 recv()/send() 都按这个新值走，不会拿旧值覆盖回去"""
        self.timeout = seconds
        self._sock.settimeout(seconds)

    def _send_control(self, opcode, payload=b"", deadline=None):
        try:
            if deadline is not None:
                left = deadline - time.monotonic()
                if left <= 0:
                    return          # 预算耗尽：连 pong 都不再发，别让一次慢发送拖过截止时间
                self._sock.settimeout(left)
            self._sock.sendall(encode_frame(opcode, payload))
        except OSError:
            pass    # 回应失败不要紧：随后读的时候会抛出真正的断开原因

    def recv(self, timeout=None):
        """收一条完整消息并返回 str。自动回应 ping；对端关闭抛 ConnectionClosed（抛之前已经关掉 socket）。
        timeout 是这一次调用的总预算（单调时钟）：每圈都重新对表——期间来多少 ping/pong
        （或别的控制帧）都不给预算续命，用完抛 socket.timeout；拼到一半的分片消息保留
        状态，下次 recv() 接着拼"""
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        while True:
            if time.monotonic() >= deadline:
                raise socket.timeout()
            fin, opcode, payload = self._recv_frame(deadline)
            if opcode == _OP_CLOSE:
                self._send_control(_OP_CLOSE, payload[:2], deadline)   # 回 close 也吃同一个预算
                self._fail("对端发送了关闭帧")
            if opcode == _OP_PING:
                self._send_control(_OP_PONG, payload, deadline)        # 慢 pong 不给调用续命
                continue
            if opcode == _OP_PONG:
                continue
            if opcode in (_OP_TEXT, _OP_BINARY):
                if self._frag_op is not None:
                    self._fail("上一条分片消息还没结束，又收到了新的数据帧")
                self._frag_op = opcode
            elif opcode != _OP_CONT or self._frag_op is None:
                self._fail(f"收到处理不了的帧（opcode={opcode}）")
            self._frag_len += len(payload)
            if self._frag_len > MAX_MESSAGE_BYTES:
                self._fail(f"消息超过 {MAX_MESSAGE_BYTES} 字节的安全上限")
            self._frag_parts.append(payload)
            if fin:
                data = b"".join(self._frag_parts)
                op = self._frag_op
                self._frag_op, self._frag_parts, self._frag_len = None, [], 0
                return data.decode("utf-8") if op == _OP_TEXT else data

    def close(self):
        """礼貌收尾：发 close 帧，等对端回一个 close（最多 1 秒），然后关 socket。
        对端不回也没关系——守护平时都是直接丢掉连接重连，这里只是顺手做对"""
        try:
            self._sock.settimeout(1.0)
            self._sock.sendall(encode_frame(_OP_CLOSE, b""))
            self._recv_frame()
        except (OSError, RuntimeError):
            pass
        finally:
            self._close_sock()


class CDP:
    def __init__(self, ws_url=None, timeout=15):
        if not ws_url:
            ws_url, _ = find_pet_ws()
        if not ws_url:
            raise RuntimeError("找不到宠物页面目标，应用是否在运行？调试端口是否开启？")
        self.timeout = timeout
        self._id = 0
        self._ws = _WebSocket(ws_url, timeout)
        # 调用 call() 期间收到的事件（没有 id 的消息，比如 Network.*）。客户端没有后台线程，
        # 事件只会在等回应时被读出来，先留在这里，调用方用 take_events() 取
        self.events = collections.deque(maxlen=EVENT_BUFFER)

    def call(self, method, timeout=None, **params):
        """发一条 CDP 命令并等它的回应；期间收到的事件进缓冲，别的连接的回应跳过。
        timeout=None 用建连时的默认超时。计时从 send() 之前就开始（发送本身也吃预算）：
        整个调用按单调时钟绝对截止时间控制，期间不管来多少 ping/pong（都会被自动
        回应掉）都不续命，预算用完就抛 TimeoutError——开箱那 12 秒的窗口不能被默认
        15 秒的超时、一次慢发送或一串 ping 悄悄突破"""
        self._id += 1
        mid = self._id
        deadline = time.monotonic() + (self.timeout if timeout is None else timeout)
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError(f"{method} 超时")     # 预算用完就连命令都不发：别把 socket 切成非阻塞再硬发
        self._ws.send(json.dumps({"id": mid, "method": method, "params": params}), timeout=left)
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"{method} 超时")
            try:
                msg = json.loads(self._ws.recv(timeout=left))
            except socket.timeout:
                raise TimeoutError(f"{method} 超时") from None
            if not isinstance(msg, dict) or "id" not in msg:
                self.events.append(msg)
                continue
            if msg["id"] != mid:
                continue
            if "error" in msg:
                raise RuntimeError(f"{method}: {msg['error']}")
            return msg.get("result", {})

    def take_events(self):
        """取走缓冲里的全部事件（list），缓冲清空"""
        out = list(self.events)
        self.events.clear()
        return out

    def drain(self, timeout=0.05):
        """把 socket 里已经到达的消息【尽量】读进事件缓冲（不发命令、不等回应）。
        事件（Network.* 等）只在真正读 socket 时才会从内核缓冲进到 events 里：
        take_events 自己不读 socket，迟到的消息要靠这个带短预算的读捞进来。
        在截止时间内循环读帧（开 Network 域后一次背包请求就是 4~6+ 个事件帧，单帧读
        会把 loadingFinished 留在内核缓冲里）；第一帧愿意等满预算，之后的帧只用
        20ms 的短切片快速排空突发；读满 EVENT_BUFFER 帧、超时或断开就返回。
        timeout<=0 视为 1ms（纯排空已到达的帧）。超时/断开/坏消息都安静返回"""
        if timeout <= 0:
            timeout = 0.001
        deadline = time.monotonic() + timeout
        got = 0
        while got < EVENT_BUFFER:
            left = deadline - time.monotonic()
            if left <= 0:
                break                   # 预算用完：一帧没等到就直接收工
            slice_ = left if got == 0 else min(0.02, left)
            try:
                text = self._ws.recv(timeout=slice_)
            except (socket.timeout, ConnectionClosed, OSError):
                return
            got += 1
            try:
                msg = json.loads(text)
            except ValueError:
                continue
            if isinstance(msg, dict) and "id" not in msg:
                self.events.append(msg)

    def eval(self, expr, await_promise=False):
        r = self.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=await_promise)
        if r.get("exceptionDetails"):
            ed = r["exceptionDetails"]
            raise RuntimeError(f"JS错误: {ed.get('text')} {ed.get('exception', {}).get('description', '')[:500]}")
        return r.get("result", {}).get("value")

    def close(self):
        self._ws.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


if __name__ == "__main__":
    c = CDP()
    print("pet url:", c.eval("location.href"))
