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
import urllib.parse
import urllib.request

CDP_PORT = 9223
# 2026-11-22 踩坑：Chromium 的 DevTools 端口只绑 "localhost" 解析到的第一个地址，
# 本机某晚起解析成 IPv6 → 只监听 [::1]:9223，127.0.0.1 直接拒绝。
# 探测两个协议族，谁通用谁。
CANDIDATE_BASES = [f"http://127.0.0.1:{CDP_PORT}", f"http://localhost:{CDP_PORT}",
                   f"http://[::1]:{CDP_PORT}"]
_base = None


def http_base():
    global _base
    if _base:
        return _base
    for b in CANDIDATE_BASES:
        try:
            with urllib.request.urlopen(b + "/json/version", timeout=3) as r:
                if r.status == 200:
                    _base = b
                    return b
        except Exception:
            continue
    raise RuntimeError(f"调试端口不通（{CDP_PORT}，IPv4/IPv6 均未监听），应用是否带调试端口启动？")


def drop_base_cache():
    """应用重启后端口可能换协议族，失败时清缓存让下次重新探测"""
    global _base
    _base = None


# 事件缓冲的上限。宠物页面很忙（Tauri 的 IPC 每秒好几次），开着 Network 域时事件也多；
# 调用方只在开箱前后那一小段里需要它们，取走即清空
EVENT_BUFFER = 4000


def get_targets():
    try:
        with urllib.request.urlopen(http_base() + "/json/list", timeout=5) as r:
            return json.load(r)
    except Exception:
        drop_base_cache()
        raise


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
    """返回宠物主页面（tauri.localhost/#/ 根路由）的 WebSocket 调试地址；
    端口上只有安装器页面时返回 (None, None)"""
    pages = [t for t in get_targets()
             if t.get("type") == "page" and not is_installer_page(t.get("url"))]
    for t in pages:
        if is_pet_page(t.get("url")):
            return t["webSocketDebuggerUrl"], t["id"]
    # 兜底：没认出根路由（URL 形式变了）时取最后一个非安装器页面——总比守护因为
    # "找不到页面"去反复杀应用重拉要好
    return (pages[-1]["webSocketDebuggerUrl"], pages[-1]["id"]) if pages else (None, None)


# ---------------------------------------------------------------------------
# 最小 WebSocket 客户端（RFC 6455 的够用子集）
# ---------------------------------------------------------------------------
_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_OP_CONT, _OP_TEXT, _OP_BINARY, _OP_CLOSE, _OP_PING, _OP_PONG = 0, 1, 2, 8, 9, 10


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


def decode_frame(buf):
    """从 buf（已收到、尚未消费的字节）解出第一个完整的帧，返回
    (fin, opcode, payload, 已消费字节数)；数据还不完整就返回 None，半帧留在 buf 里等下次。
    服务端发来的帧不带掩码"""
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
    if len(buf) < pos + length:
        return None
    return bool(b0 & 0x80), b0 & 0x0F, bytes(buf[pos:pos + length]), pos + length


class _WebSocket:
    """本机 ws:// 的最小客户端：握手、收发文本消息、分片重组、自动回应 ping。
    没有后台线程：只在 recv() 被调用时才读 socket、回应 ping（和 websocket-client 一样；
    Chromium 的 DevTools 服务端本身不发 ping，守护每 15~30 秒必有一次读取）。
    每一步都带超时，任何情况下不会无限阻塞；连接一旦不可用就关掉 socket 并抛 ConnectionClosed"""

    def __init__(self, url, timeout):
        u = urllib.parse.urlsplit(url)
        if u.scheme != "ws" or not u.hostname:
            raise ValueError(f"不是 ws:// 地址: {url}")
        self._buf = bytearray()          # 已收到、尚未解析的字节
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
        self._close_sock()
        raise ConnectionClosed(why)

    def _read_head(self):
        """读到 HTTP 响应头结束（空行）为止；多读进来的字节留在缓冲里给帧解析用"""
        while True:
            i = self._buf.find(b"\r\n\r\n")
            if i >= 0:
                head = bytes(self._buf[:i])
                del self._buf[:i + 4]
                return head
            self._fill()

    def _recv_frame(self):
        while True:
            try:
                frame = decode_frame(self._buf)
            except ConnectionClosed:      # 解析不了的帧：字节流已经错位，这条连接不能再用了
                self._close_sock()
                raise
            if frame is not None:
                del self._buf[:frame[3]]
                return frame[:3]
            self._fill()

    def send(self, text):
        self._sock.sendall(encode_frame(_OP_TEXT, text.encode("utf-8")))

    def settimeout(self, seconds):
        """之后每次 recv 最多等多久；等不到抛 socket.timeout"""
        self._sock.settimeout(seconds)

    def _send_control(self, opcode, payload=b""):
        try:
            self._sock.sendall(encode_frame(opcode, payload))
        except OSError:
            pass    # 回应失败不要紧：随后读的时候会抛出真正的断开原因

    def recv(self):
        """收一条完整消息并返回 str。自动回应 ping；对端关闭抛 ConnectionClosed（抛之前已经关掉 socket）"""
        first, parts = None, []
        while True:
            fin, opcode, payload = self._recv_frame()
            if opcode == _OP_CLOSE:
                self._send_control(_OP_CLOSE, payload[:2])     # 回一个 close，完成 Closing 握手
                self._fail("对端发送了关闭帧")
            if opcode == _OP_PING:
                self._send_control(_OP_PONG, payload)
                continue
            if opcode == _OP_PONG:
                continue
            if opcode in (_OP_TEXT, _OP_BINARY):
                if first is not None:
                    self._fail("上一条分片消息还没结束，又收到了新的数据帧")
                first = opcode
            elif opcode != _OP_CONT or first is None:
                self._fail(f"收到处理不了的帧（opcode={opcode}）")
            parts.append(payload)
            if fin:
                data = b"".join(parts)
                return data.decode("utf-8") if first == _OP_TEXT else data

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

    def call(self, method, **params):
        """发一条 CDP 命令并等它的回应；期间收到的事件进缓冲，别的连接的回应跳过"""
        self._id += 1
        mid = self._id
        self._ws.send(json.dumps({"id": mid, "method": method, "params": params}))
        deadline = time.time() + self.timeout
        while True:
            left = deadline - time.time()
            if left <= 0:
                raise TimeoutError(f"{method} 超时")
            self._ws.settimeout(max(0.5, left))
            try:
                msg = json.loads(self._ws.recv())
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
