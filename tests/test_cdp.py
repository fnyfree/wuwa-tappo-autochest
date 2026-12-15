# -*- coding: utf-8 -*-
"""cdp.py 的离线测试：帧编解码向量、握手、call 的超时/事件跳过/分片/ping/close 行为。

不连真实应用。最后有一项"对照测试"：机器上如果装了第三方库 websockets，就拿它当服务端
（它对客户端帧的掩码、UTF-8、分片、Closing 握手都有严格校验），和 cdp.py 互为对端跑一遍；
没装就跳过。加 --live 才会连真实的 Tappo 页面做只读探测。
用法：python tests/test_cdp.py [--live]"""
import base64
import hashlib
import json
import socket
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):   # 默认 GBK 控制台/管道打不出「・」(U+30FB) 会崩，统一按 UTF-8 容错输出
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import cdp as c

results = []


def check(name, cond):
    results.append((name, bool(cond)))
    print(("PASS  " if cond else "FAIL  ") + name)


def raises(exc, fn, *a, **kw):
    """fn 应当抛出 exc（或其子类），返回异常对象；没抛或类型不对返回 None"""
    try:
        fn(*a, **kw)
    except exc as e:
        return e
    except Exception:
        return None
    return None


# ---- 测试自带的两件小工具：都独立于 cdp.py 的实现，免得自己验自己 ----
def peer_decode(frame):
    """站在服务端角度解客户端发来的一个帧（客户端帧必须掩码）。返回
    (fin, opcode, masked, 长度字段字节数, payload)"""
    assert frame[0] & 0x80 and not frame[0] & 0x70, frame[:2].hex()
    assert frame[1] & 0x80, "客户端帧必须带掩码"
    n, pos, len_bytes = frame[1] & 0x7F, 2, 1
    if n == 126:
        n, pos, len_bytes = int.from_bytes(frame[2:4], "big"), 4, 3
    elif n == 127:
        n, pos, len_bytes = int.from_bytes(frame[2:10], "big"), 10, 9
    mask = frame[pos:pos + 4]
    payload = frame[pos + 4:pos + 4 + n]
    assert len(payload) == n, "长度字段与实际负载不符"
    # 用整数异或解掩码（cdp.py 里是逐字节写法）
    key = int.from_bytes((mask * (n // 4 + 1))[:n], "big")
    plain = (int.from_bytes(payload, "big") ^ key).to_bytes(n, "big")
    return bool(frame[0] & 0x80), frame[0] & 0x0F, True, len_bytes, plain


def sframe(opcode, payload=b"", fin=True):
    """服务端 → 客户端的帧（不掩码）"""
    n = len(payload)
    head = bytes([(0x80 if fin else 0) | opcode])
    if n < 126:
        head += bytes([n])
    elif n < 65536:
        head += bytes([126]) + n.to_bytes(2, "big")
    else:
        head += bytes([127]) + n.to_bytes(8, "big")
    return head + payload


def stext(text, fragments=1):
    """一条文本消息（给 str 就原样发，给 dict/list 先转 JSON）；
    fragments>1 时拆成多个分片帧（首帧 TEXT，其余 CONTINUATION）"""
    data = (text if isinstance(text, str) else json.dumps(text)).encode("utf-8")
    step = max(1, -(-len(data) // fragments))
    pieces = [data[i:i + step] for i in range(0, len(data), step)] or [b""]
    out = b""
    for i, piece in enumerate(pieces):
        first, last = i == 0, i == len(pieces) - 1
        out += sframe(c._OP_TEXT if first else c._OP_CONT, piece, fin=last)
    return out


def chunked(data, sizes):
    """把一段线路字节按 sizes 循环切块，模拟 recv 时好时坏的到达粒度"""
    out, i, k = [], 0, 0
    while i < len(data):
        n = sizes[k % len(sizes)]
        out.append(data[i:i + n])
        i, k = i + n, k + 1
    return out


def resp(mid, result):
    return stext(json.dumps({"id": mid, "result": result}))


GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
URL = "ws://127.0.0.1:9223/devtools/page/ABC"
H_OK, H_SPLIT, H_COALESCE, H_REJECT, H_BAD = "ok", "split", "coalesce", "reject", "bad"


class FakeSocket:
    """假 socket：看到客户端的握手请求后现算响应头，之后按脚本吐帧；脚本里的 "timeout"
    表示等了一阵没数据。不经过任何真实网络"""

    def __init__(self, items, head_mode=H_OK):
        self.items = list(items)     # 每项是 bytes（一次 recv 的返回）或 "timeout"
        self.head_mode = head_mode
        self.sent = []               # 客户端每次 sendall 的内容
        self.timeouts = []
        self.closed = False
        self._head = None

    def settimeout(self, t):
        self.timeouts.append(t)

    def sendall(self, data):
        self.sent.append(bytes(data))

    def close(self):
        self.closed = True

    def recv(self, n):
        if self._head is None:
            self._head = self._make_head()
        if self._head:
            piece = self._head.pop(0)
        elif self.items:
            piece = self.items.pop(0)
            if piece == "timeout":
                raise socket.timeout()
        else:
            raise socket.timeout()            # 没东西可给 = 一直等不到数据
        assert len(piece) <= n
        return piece

    def _make_head(self):
        key = next(line.split(b":", 1)[1].strip() for line in self.sent[0].split(b"\r\n")
                   if line.lower().startswith(b"sec-websocket-key:")).decode()
        if self.head_mode == H_REJECT:        # Chromium 拒绝带 Origin 的握手时回的就是 403
            return [b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n"]
        accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest())
        if self.head_mode == H_BAD:
            accept = base64.b64encode(hashlib.sha1(b"not-the-right-key").digest())
        head = (b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n")
        if self.head_mode == H_SPLIT:          # 响应头被拆成三段到达
            return [head[:9], head[9:11], head[11:]]
        if self.head_mode == H_COALESCE:       # 响应头和第一帧数据粘在一个 TCP 段里
            return [head + self.items.pop(0)]
        return [head]


@contextmanager
def fake_wire(items, head_mode=H_OK, url=URL, timeout=1.0):
    """把 cdp 的建连换成 FakeSocket，产出 (CDP 实例, 假 socket)"""
    sock = FakeSocket(items, head_mode)
    orig, c.socket.create_connection = c.socket.create_connection, (lambda addr, timeout=None: sock)
    try:
        yield c.CDP(url, timeout=timeout), sock
    finally:
        c.socket.create_connection = orig


def handshake_case(mode, url=URL):
    """走一遍握手但不要 CDP 对象：返回 (抛出的异常或 None, 假 socket)"""
    try:
        with fake_wire([], mode, url) as (_, sock):
            return None, sock
    except Exception as e:                    # noqa: 测试就是来看这里抛了什么
        return e, None


# ============================ A. 帧解码（服务端 → 客户端） ============================
check("A1 RFC 6455 §5.7 示例：单帧文本 Hello",
      c.decode_frame(bytes.fromhex("8105") + b"Hello") == (True, 1, b"Hello", 7))
p = b"x" * 256
raw = b"\x81\x7e" + len(p).to_bytes(2, "big") + p
check("A2 16 位长度", c.decode_frame(raw) == (True, 1, p, len(raw)))
p = b"y" * 70000
raw = b"\x81\x7f" + len(p).to_bytes(8, "big") + p
check("A3 64 位长度", c.decode_frame(raw) == (True, 1, p, len(raw)))
check("A4 数据不完整时返回 None（空 / 半截头 / 头齐了负载不全）",
      c.decode_frame(b"") is None and c.decode_frame(b"\x81") is None
      and c.decode_frame(b"\x81\x7e\x01") is None and c.decode_frame(b"\x81\x7f" + b"\x00" * 7) is None
      and c.decode_frame(b"\x81\x05Hel") is None and c.decode_frame(raw[:-1]) is None)
fin, op, payload, used = c.decode_frame(sframe(1, b"abc") + sframe(9, b"p"))
check("A5 只解第一个帧，并报告消费了多少字节", (fin, op, payload, used) == (True, 1, b"abc", 5))
check("A6 RSV 位被置位（未协商的扩展）→ 拒绝",
      isinstance(raises(c.ConnectionClosed, c.decode_frame, b"\xc1\x05Hello"), c.ConnectionClosed))
check("A7 服务端发来掩码帧（违反协议）→ 拒绝",
      isinstance(raises(c.ConnectionClosed, c.decode_frame, b"\x81\x80\x01\x02\x03\x04"), c.ConnectionClosed))
check("A8 控制帧（ping）声明超过 125 字节负载、或被分片 → 读头时立刻拒绝（RFC 6455 §5.5）",
      isinstance(raises(c.ConnectionClosed, c.decode_frame, b"\x89\x7e\x01\x00" + b"p" * 256), c.ConnectionClosed)
      and isinstance(raises(c.ConnectionClosed, c.decode_frame, b"\x09\x01p"), c.ConnectionClosed))
check("A9 数据帧声明的负载长度超过上限 → 只凭 10 字节帧头就立刻拒绝，绝不先吃进内存再检查",
      isinstance(raises(c.ConnectionClosed, c.decode_frame,
                        b"\x81\x7f" + (10 ** 9).to_bytes(8, "big"), ), c.ConnectionClosed)
      and isinstance(raises(c.ConnectionClosed, c.decode_frame, b"\x81\x7f" + (101).to_bytes(8, "big"),
                             max_payload=100), c.ConnectionClosed))

# ============================ B. 帧编码（客户端 → 服务端） ============================
ok = True
for n in (0, 1, 2, 3, 4, 5, 125, 126, 127, 128, 65535, 65536, 65537, 100000):
    payload = ("字" * n).encode("utf-8")      # 每个汉字 3 字节：长度字段的两种进位都要走到
    fin, op, masked, len_bytes, plain = peer_decode(c.encode_frame(c._OP_TEXT, payload))
    want = 1 if len(payload) < 126 else (3 if len(payload) < 65536 else 9)
    ok = ok and fin and op == 1 and masked and plain == payload and len_bytes == want
check("B1 编码：FIN/文本/掩码齐全，负载能还原，长度字段用最短编码", ok)
check("B2 每一帧的掩码密钥都不同（协议要求不可预测）", len({c.encode_frame(1, b"x")[2:6] for _ in range(50)}) > 40)

# ============================ C. 握手与 call ============================
H_HUGE = "huge"


class FakeSocketHuge(FakeSocket):
    """握手响应头远超上限且【永远等不到 \\r\\n\\r\\n 终止符】"""

    def _make_head(self):
        return [b"HTTP/1.1 101 Switching Protocols\r\nX-Pad: " + b"x" * 40000, b"x" * 40000]


class FakeSocketHugeTerminated(FakeSocket):
    """握手响应头远超上限、但带着完整的 \\r\\n\\r\\n 终止符"""

    def _make_head(self):
        whole = b"HTTP/1.1 101 Switching Protocols\r\nX-Pad: " + b"x" * 70000 + b"\r\n\r\n"
        return [whole[:50000], whole[50000:]]


URL6 = "ws://[::1]:9223/devtools/page/ABC?x=1"
with fake_wire([resp(1, {"v": 1})], url=URL6) as (d, sock):
    d.call("X")
    lines = sock.sent[0].decode("ascii").split("\r\n")
    headers = {line.split(":")[0].lower(): line.split(":", 1)[1].strip() for line in lines[1:] if line}
    check("C1 握手请求：请求行带查询串、IPv6 的 Host、升级头齐全、不带 Origin",
          lines[0] == "GET /devtools/page/ABC?x=1 HTTP/1.1"
          and headers["host"] == "[::1]:9223" and headers["upgrade"] == "websocket"
          and headers["connection"] == "Upgrade" and headers["sec-websocket-version"] == "13"
          and len(base64.b64decode(headers["sec-websocket-key"])) == 16
          and "origin" not in headers and sock.sent[0].endswith(b"\r\n\r\n"))
with fake_wire([resp(1, {"v": 2})], H_SPLIT) as (d, sock):
    check("C2 响应头被拆成几段到达也能完成握手", d.call("X") == {"v": 2})
with fake_wire([resp(1, {"v": 3})], H_COALESCE) as (d, sock):
    check("C3 响应头和帧数据粘在一起时，多出来的字节留给帧解析", d.call("X") == {"v": 3})
check("C4 不是 ws:// 地址直接报 ValueError",
      isinstance(raises(ValueError, c._WebSocket, "http://127.0.0.1:9223/x", 1.0), ValueError))
err, sock = handshake_case(H_REJECT)
check("C5 握手被拒（403）→ ConnectionClosed 并带上状态码", isinstance(err, c.ConnectionClosed) and "403" in str(err))
err, sock = handshake_case(H_BAD)
check("C6 Sec-WebSocket-Accept 对不上 → ConnectionClosed", isinstance(err, c.ConnectionClosed))

with fake_wire([resp(1, {"result": {"type": "number", "value": 2}})]) as (d, sock):
    got = d.eval("1+1")
    _, op, _, _, payload = peer_decode(sock.sent[1])
    sent = json.loads(payload.decode("utf-8"))
    check("C7 call 往返：发出的命令是掩码文本帧、JSON 内容正确；结果取回",
          got == 2 and op == 1 and sent == {"id": 1, "method": "Runtime.evaluate", "params": {
              "expression": "1+1", "returnByValue": True, "awaitPromise": False}})
with fake_wire([stext({"method": "Page.loadEventFired", "params": {}}), resp(99, {"stale": True}),
                stext({"id": 2, "method": "Runtime.consoleAPICalled", "params": {}}), resp(1, {"v": 8})]) as (d, sock):
    check("C8 等回应期间收到的事件、别的编号的回应都被跳过", d.call("X") == {"v": 8})
with fake_wire([stext({"method": "Network.requestWillBeSent", "params": {"requestId": "a"}}), resp(7, {"other": 1}),
                stext({"method": "Network.loadingFinished", "params": {"requestId": "a"}}), resp(1, {"v": 81})]) as (d, sock):
    got = d.call("X")
    events = d.take_events()
    check("C8b 等回应期间收到的事件（没有 id 的消息）留在缓冲里，take_events 取走并清空；别的编号的回应不进缓冲",
          got == {"v": 81} and [e["method"] for e in events] == ["Network.requestWillBeSent", "Network.loadingFinished"]
          and d.take_events() == [] and d.events.maxlen == c.EVENT_BUFFER)
with fake_wire([stext(json.dumps({"id": 1, "result": {"big": "分" * 5000}}), fragments=7)]) as (d, sock):
    check("C9 分成 7 个分片的回应能拼回完整 JSON", d.call("X") == {"big": "分" * 5000})
with fake_wire([sframe(9, b"ping-payload"), resp(1, {"v": 9})]) as (d, sock):
    ok = d.call("X") == {"v": 9}
    pong = peer_decode(sock.sent[2])          # sent[0] 握手请求、[1] 命令、[2] 才是自动回的 pong
    check("C10 收到 ping 自动回 pong（原负载），不影响等回应", ok and pong[1] == 10 and pong[4] == b"ping-payload")
with fake_wire([sframe(10, b"unsolicited-pong"), resp(1, {"v": 10})]) as (d, sock):
    check("C11 没来由的 pong 被忽略", d.call("X") == {"v": 10})

with fake_wire(["timeout", resp(1, {"late": 1}), resp(2, {"v": 12})]) as (d, sock):
    e = raises(TimeoutError, d.call, "X")
    again = d.call("X")
    check("C12 超时抛 TimeoutError，连接不作废：迟到的旧回应被跳过，下一次照常",
          isinstance(e, TimeoutError) and "X 超时" in str(e) and again == {"v": 12})
whole = resp(1, {"v": 1})
with fake_wire([whole[:3], "timeout", whole[3:], resp(2, {"v": 13})]) as (d, sock):
    e = raises(c.ConnectionClosed, d.call, "X")
    check("C13 读到半个帧时超时：连接按坏掉处理立即断开（半截帧的后续到不到、到多少全说不准，"
          "留着只会让字节流错位），不再当作可恢复的超时",
          isinstance(e, c.ConnectionClosed) and sock.closed)
with fake_wire([sframe(9, b"keepalive"), "timeout", resp(2, {"v": 13}), resp(3, {"v": 14})]) as (d, sock):
    e = raises(TimeoutError, d.call, "X")            # 帧边界上没等到数据：干净的超时
    again = d.call("X")
    check("C13b 帧边界上的超时才是干净的：连接不作废，晚到的数据照常解出",
          isinstance(e, TimeoutError) and again == {"v": 13})

big = json.dumps({"id": 1, "result": {"src": "const 字元 = 'x';\n" * 12000}}, ensure_ascii=False)
pieces = chunked(big.encode("utf-8"), (40000,))            # 一条约 24 万字节的消息拆成 6 个分片
frames = []
for i, piece in enumerate(pieces):
    frames.append(sframe(c._OP_TEXT if i == 0 else c._OP_CONT, piece, fin=i == len(pieces) - 1))
    if i == 1:
        frames.append(sframe(9, b"ping-1"))                # 分片之间再夹一个 ping、一个 pong
    if i == 3:
        frames.append(sframe(10, b"unsolicited"))
sizes = (1, 2, 3, 5, 8, 13, 21, 34, 55, 89, 144, 233, 377, 610, 987, 1597, 2584, 4181)
with fake_wire(chunked(b"".join(frames), sizes)) as (d, sock):
    check("C14 约 25 万字节、7 个分片的消息（中间夹 ping/pong）按 1~4181 字节乱切块到达，内容一字不差",
          len(pieces) == 7 and d.call("X") == json.loads(big)["result"] and len(sock.sent) == 3)
with fake_wire([sframe(8, (1001).to_bytes(2, "big") + b"bye")]) as (d, sock):
    e = raises(c.ConnectionClosed, d.call, "X")
    check("C15 对端发关闭帧 → 回一个 close 完成 Closing 握手、关掉 socket、抛 ConnectionClosed",
          isinstance(e, c.ConnectionClosed) and sock.closed and peer_decode(sock.sent[2])[1] == 8)   # [1] 是命令，[2] 是回的 close
with fake_wire([b""]) as (d, sock):
    e = raises(c.ConnectionClosed, d.call, "X")
    check("C16 对端直接断开 TCP（应用被关掉）→ ConnectionClosed，socket 已关", isinstance(e, c.ConnectionClosed) and sock.closed)
with fake_wire([bytes.fromhex("c105") + b"Hello"]) as (d, sock):     # RSV 位置位的"帧"
    e = raises(c.ConnectionClosed, d.call, "X")
    check("C17 流里出现解析不了的帧 → ConnectionClosed，这条连接被关掉不再复用", isinstance(e, c.ConnectionClosed) and sock.closed)
with fake_wire([stext(json.dumps({"id": 1, "error": {"code": -32601, "message": "'Foo' wasn't found"}}))]) as (d, sock):
    e = raises(RuntimeError, d.call, "Foo")
    check("C18 CDP 返回 error → RuntimeError，带上原始错误", isinstance(e, RuntimeError) and "wasn't found" in str(e))
def eval_resp(mid, value):
    return resp(mid, {"result": {"type": "string", "value": value}})


with fake_wire([eval_resp(1, "http://tauri.localhost/#/")]) as (d, sock):
    a = d.eval("location.href")
with fake_wire([resp(1, {"exceptionDetails": {"text": "Uncaught", "exception": {
    "description": "ReferenceError: foo is not defined\n    at <anonymous>:1:1"}}})]) as (d, sock):
    e = raises(RuntimeError, d.eval, "foo()")
with fake_wire([resp(1, {"result": {"type": "undefined"}}), resp(2, {})]) as (d, sock):
    u1, u2 = d.eval("void 0"), d.eval("nothing")
check("C19 eval：取值；JS 抛异常 → RuntimeError 带上描述；undefined/无结果 → None",
      a == "http://tauri.localhost/#/" and isinstance(e, RuntimeError)
      and "JS错误" in str(e) and "ReferenceError" in str(e) and u1 is None and u2 is None)
params = {"expression": "const s = '字元'; s.repeat(3)", "objectGroup": {"nested": [1, "二", None, True]},
          "awaitPromise": True, "returnByValue": False}
with fake_wire([resp(1, {}), resp(2, {}), resp(3, {})]) as (d, sock):
    for _ in range(3):
        d.call("Runtime.evaluate", **params)
    sent = [json.loads(peer_decode(f)[4].decode("utf-8")) for f in sock.sent[1:]]
check("C20 连发三条：编号递增，参数（嵌套结构/中文/布尔）原样送达",
      [s["id"] for s in sent] == [1, 2, 3] and all(s["params"] == params for s in sent))
with fake_wire([sframe(8, b"")]) as (d, sock):
    d.close()
    check("C21 close()：发出 close 帧、读走对端的 close、关掉 socket",
          sock.closed and peer_decode(sock.sent[1])[1] == 8)
PAGES = [
    {"type": "page", "url": "http://tauri.localhost/index.html#/about", "webSocketDebuggerUrl": "ws://0", "id": "0"},
    {"type": "page", "url": "http://tauri.localhost/index.html#/oss-notice", "webSocketDebuggerUrl": "ws://1", "id": "1"},
    {"type": "page", "url": "http://tauri.localhost/index.html#/toast", "webSocketDebuggerUrl": "ws://2", "id": "2"},
    {"type": "page", "url": "http://tauri.localhost/index.html#/update", "webSocketDebuggerUrl": "ws://3", "id": "3"},
    {"type": "page", "url": "http://tauri.localhost/index.html#/login", "webSocketDebuggerUrl": "ws://4", "id": "4"},
    {"type": "page", "url": "http://tauri.localhost/index.html#/panel", "webSocketDebuggerUrl": "ws://5", "id": "5"},
    {"type": "page", "url": "http://tauri.localhost/#/", "webSocketDebuggerUrl": "ws://6", "id": "6"},
]
get_targets, c.get_targets = c.get_targets, (lambda: list(PAGES))
check("C22 实机的页面列表（7 个窗口，宠物页排最后）→ 选中宠物页，而不是「最后一个」",
      c.find_pet_ws() == ("ws://6", "6"))
c.get_targets = lambda: PAGES[:2]                                  # 宠物页不在：绝不兜底连别的窗口
fell_back = c.find_pet_ws()
c.get_targets = lambda: PAGES[:2] + [{"type": "page", "url": "http://tauri.localhost/index.html#/installer",
                                      "webSocketDebuggerUrl": "ws://ins", "id": "ins"}]
check("C23 没有宠物页就返回 (None, None)（目标未就绪，交给上层等下一轮重选）；"
      "安装器页/子路由窗口永远不当宠物页（旧代码会兜底连到最后一个非安装器页，常驻在错页面上）",
      fell_back == (None, None) and c.find_pet_ws() == (None, None))
c.get_targets = lambda: [PAGES[-1], {"type": "page", "url": "x#/installer", "webSocketDebuggerUrl": "ws://ins", "id": "ins"}]
check("C24 宠物页不在最后也能选中", c.find_pet_ws() == ("ws://6", "6"))
c.get_targets = get_targets
check("C25 is_pet_page：只认 tauri.localhost 的根路由",
      c.is_pet_page("http://tauri.localhost/#/") and c.is_pet_page("http://tauri.localhost/")
      and c.is_pet_page("http://tauri.localhost/index.html#/")
      and not c.is_pet_page("http://tauri.localhost/index.html#/about")
      and not c.is_pet_page("https://tauri.localhost/#/") and not c.is_pet_page("http://example.com/#/")
      and not c.is_pet_page("") and not c.is_pet_page(None))

# ---- C26~C31 本地探测绕过代理 / 分片状态持久化 / 发送防护 / 大小上限 / 预算 ----
import urllib.error


def loopback_probe(with_proxy_env):
    """起一个真实回环 HTTP 服务：/ok 回 200，/redir 回 302 指向别处。
    返回 (直连是否成功, 302 是否被拒绝跟随)。with_proxy_env=True 时把 http_proxy 指到
    一个必然拒绝连接的地址：绕过系统代理的 opener 必须照样直连成功"""
    import http.server
    import os
    import socketserver

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/redir":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:1/evil")
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    srv = socketserver.TCPServer(("127.0.0.1", 0), H)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    saved = {k: v for k, v in os.environ.items() if k.lower() == "http_proxy"}
    try:
        if with_proxy_env:
            os.environ["http_proxy"] = "http://127.0.0.1:1"
        elif "http_proxy" in os.environ:
            del os.environ["http_proxy"]
        try:
            with c._LOCAL_OPENER.open(f"http://127.0.0.1:{port}/json/version", timeout=3) as r:
                direct_ok = r.status == 200 and r.read() == b"ok"
        except Exception:
            direct_ok = False
        refused = raises(urllib.error.HTTPError, c._LOCAL_OPENER.open,
                         f"http://127.0.0.1:{port}/redir", timeout=3)
        return direct_ok, refused is not None and refused.code == 302
    finally:
        for k in list(os.environ):
            if k.lower() == "http_proxy":
                os.environ.pop(k, None)
        os.environ.update(saved)
        srv.shutdown()
        srv.server_close()


plain_direct, plain_refused = loopback_probe(False)
proxied_direct, _ = loopback_probe(True)
check("C26 访问本地 CDP 的 opener 绕过系统代理：http_proxy 指向死地址也照样直连回环成功",
      plain_direct and proxied_direct
      and all(b.startswith(("http://127.0.0.1:", "http://localhost:", "http://[::1]:"))
              for b in c.CANDIDATE_BASES))
check("C27 回环 opener 拒绝跟随重定向（302 → HTTPError，绝不跟着 Location 走）", plain_refused)

# 分片消息收了一半超时：分片状态留在实例上，下次 recv() 接着拼（旧实现的局部变量会丢，
# 续帧被当成协议错误废掉整条连接）
msg = json.dumps({"id": 2, "result": {"how": "fragmented-with-timeout"}})
half = len(msg) // 2
frame1 = sframe(c._OP_TEXT, msg.encode()[:half], fin=False)
frame2 = sframe(c._OP_CONT, msg.encode()[half:], fin=True)
with fake_wire([frame1, "timeout", frame2]) as (d, sock):
    e = raises(TimeoutError, d.call, "X")      # 第一次调用（id=1）：等续帧等到超时
    again = d.call("X")                        # 第二次调用（id=2）：续帧到齐，拼回完整回应
check("C28 分片消息中途超时：连接不作废，后续帧到齐后照常拼回完整 JSON（分片状态持久在实例上）",
      isinstance(e, TimeoutError) and again == {"how": "fragmented-with-timeout"})


class FakeSocketSendFail(FakeSocket):
    """握手之后 sendall 一律失败：send() 必须关掉 socket 并抛 ConnectionClosed"""

    def sendall(self, data):
        self.sent.append(bytes(data))
        if len(self.sent) > 1:                 # 第一次是握手请求，从第二次（命令帧）起失败
            raise OSError("connection aborted")


orig_cc, c.socket.create_connection = c.socket.create_connection, (
    lambda addr, timeout=None: FakeSocketSendFail([], H_OK))
try:
    d = c.CDP(URL, timeout=1.0)
    e = raises(c.ConnectionClosed, d.call, "X")
    closed = d._ws._sock.closed
finally:
    c.socket.create_connection = orig_cc
check("C29 send() 失败（OSError/超时）→ 关闭 socket 并抛 ConnectionClosed，不再默默留一条废连接",
      isinstance(e, c.ConnectionClosed) and closed)

def custom_handshake(sock_cls):
    """用指定的 FakeSocket 子类走一遍握手：返回 (抛出的异常或 None, 假 socket)"""
    sock = sock_cls([])
    orig, c.socket.create_connection = c.socket.create_connection, (lambda addr, timeout=None: sock)
    try:
        c.CDP(URL, timeout=1.0)
        return None, sock
    except Exception as e:                    # noqa: 测试就是来看这里抛了什么
        return e, sock
    finally:
        c.socket.create_connection = orig


err, sock = custom_handshake(FakeSocketHuge)
check("C30 握手响应头超过上限且等不到终止符 → 握手阶段即抛 ConnectionClosed（文案点名响应头上限），"
      "socket 关闭，不陪着吃内存",
      isinstance(err, c.ConnectionClosed) and "握手响应头" in str(err) and sock.closed)
err, sock = custom_handshake(FakeSocketHugeTerminated)
check("C30b 握手响应头超过上限、即使最后带完整 \\r\\n\\r\\n 终止符也照样拒绝（不带终符的超长头同样拒绝）",
      isinstance(err, c.ConnectionClosed) and "握手响应头" in str(err) and sock.closed)

saved_cap, c.MAX_MESSAGE_BYTES = c.MAX_MESSAGE_BYTES, 8
try:
    with fake_wire([resp(1, {"v": 1})]) as (d, sock):
        e = raises(c.ConnectionClosed, d.call, "X")
finally:
    c.MAX_MESSAGE_BYTES = saved_cap
check("C31 单条消息超过大小上限 → ConnectionClosed（上限机制本身生效，不管上限设多少）",
      isinstance(e, c.ConnectionClosed) and sock.closed)

# ping 洪水不突破调用预算 + 截止时间从 send 之前起算：假单调时钟每次对表走 0.05 秒，
# 并让命令帧的发送本身慢 0.3 秒（发送也吃预算）。绝对截止时间的实现只会在慢发送后
# 剩约 0.1 秒预算（一两个 pong 就该超时）；若实现把预算挪到 send 之后重算、或每圈
# 重置预算，慢发送就不再占额度，能消费的 ping 会多出好几倍——此测试必失败
pings = [sframe(9, b"p" + str(i).encode()) for i in range(200)]
real_monotonic = time.monotonic
fake_clock = {"now": real_monotonic()}


def step_monotonic():
    fake_clock["now"] += 0.05
    return fake_clock["now"]


c.time.monotonic = step_monotonic
try:
    with fake_wire(pings) as (d, sock):
        real_sendall = sock.sendall

        def slow_command_send(data):
            if len(sock.sent) == 1:              # 第二条 sendall = 命令帧（第一条是握手）
                fake_clock["now"] += 0.3         # 发送慢 0.3 秒（假时钟），必须计入预算
            real_sendall(data)

        sock.sendall = slow_command_send
        e = raises(TimeoutError, d.call, "X", timeout=0.5)
        pongs = [peer_decode(f) for f in sock.sent[2:]]
        call_timeouts = sock.timeouts[1:]        # [0] 是建连时的默认超时，不算
finally:
    c.time.monotonic = real_monotonic
check("C32 ping 洪水 + 慢发送：截止时间从 send 之前起算（发送吃预算）、每圈对表不重置——"
      "命令帧确已发出，但慢发送后预算所剩无几（最多回出一个 pong，耗尽时连 pong 都不再发）"
      "就 TimeoutError；若把截止时间挪到 send 之后重算、或每圈重置预算，能消费的 ping "
      "会多出好几倍（不止一个 pong），该测试必失败",
      isinstance(e, TimeoutError) and len(sock.sent) >= 2 and len(pongs) <= 1
      and all(p[1] == 10 for p in pongs)
      and (not pongs or pongs[-1][4] == b"p" + str(len(pongs) - 1).encode())
      and call_timeouts and all(t <= 0.5 for t in call_timeouts))


# ---- C33 端口可达性精确分流：有 HTTP 应答（哪怕 503）不算端口失联 ----
class _FakeOpener:
    """按脚本抛异常 / 回状态码的假 opener（只给 http_base/get_targets 用）"""

    def __init__(self, exc=None, status=None):
        self.exc, self.status = exc, status

    def open(self, url, timeout=None):
        if self.exc is not None:
            raise self.exc

        class _Resp:
            status = 0

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        r = _Resp()
        r.status = self.status
        return r


class _FakeRoutingOpener:
    """缓存的 127.0.0.1 一族连接被拒（协议族失联），localhost/[::1] 一族正常应答：
    清缓存重探必须真的换到活的族上拿到目标列表，只清缓存不重探/只探首候选都拿不到"""

    def __init__(self):
        self.asked = []

    def open(self, url, timeout=None):
        self.asked.append(url)
        if url.startswith("http://127.0.0.1:"):
            raise urllib.error.URLError(ConnectionRefusedError(10061, "连接被拒绝"))
        body = (b'[{"type":"page","url":"http://tauri.localhost/#/",'
                b'"webSocketDebuggerUrl":"ws://p","id":"p"}]' if "/json/list" in url else b"{}")

        class _R:
            status = 200

            def read(self):
                return body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return _R()


class _FakeSlowBodyOpener:
    """连接正常、HTTP 200，但正文一读就超时：拿到了应答就不算端口不可达"""

    def open(self, url, timeout=None):
        class _R:
            status = 200

            def read(self):
                raise socket.timeout("正文读取超时")

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        return _R()


saved_opener, saved_base = c._LOCAL_OPENER, c._base
try:
    c._LOCAL_OPENER = _FakeOpener(exc=urllib.error.HTTPError(
        "http://127.0.0.1:9223/json/version", 503, "Service Unavailable", None, None))
    c.drop_base_cache()
    e503 = raises(RuntimeError, c.http_base)
    refused = urllib.error.URLError(ConnectionRefusedError(10061, "连接被拒绝"))
    c._LOCAL_OPENER = _FakeOpener(exc=refused)
    c.drop_base_cache()
    eref = raises(c.PortUnavailable, c.http_base)
    # 缓存的协议族刚才还在、现在连不上：清缓存重探后必须【真的换到活的族】拿到目标列表
    # （删掉清缓存、或清了缓存只探 127.0.0.1 首候选，都只会得到连接失败——该断言必失败）
    routing = _FakeRoutingOpener()
    c._LOCAL_OPENER, c._base = routing, "http://127.0.0.1:9223"
    targets = c.get_targets()
    reprobe_ok = (bool(targets) and targets[0]["id"] == "p"
                  and c._base != "http://127.0.0.1:9223"
                  and any(u.startswith("http://localhost:") for u in routing.asked))
    # 每个候选都连接被拒 → 才是 PortUnavailable
    c._LOCAL_OPENER, c._base = _FakeOpener(exc=refused), "http://127.0.0.1:9223"
    etgt = raises(c.PortUnavailable, c.get_targets)
    # HTTP 200 之后正文读取超时：端口明明应答了，不算 PortUnavailable
    c._LOCAL_OPENER, c._base = _FakeSlowBodyOpener(), None
    c.drop_base_cache()
    eslow = raises(Exception, c.get_targets)
    slow_ok = isinstance(eslow, socket.timeout) and not isinstance(eslow, c.PortUnavailable)

    # 缓存地址的 /json/version 是 200、/json/list 却等不到响应头（超时）：
    # 重探要先试【别的】候选——备用地址能用就换过去拿到列表（重选同址必失败）
    class _FakeListHeaderTimeoutOpener:
        """/json/version 一律 200；/json/list 只有 localhost 应答（working=True 时），
        其余一律响应头超时"""

        def __init__(self, working_backup):
            self.working_backup = working_backup
            self.asked = []

        def open(self, url, timeout=None):
            self.asked.append(url)

            class _R:
                status = 200

                def read(self):
                    return b"{}"

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

            if "/json/version" in url:
                return _R()
            if self.working_backup and url.startswith("http://localhost:"):
                class _L:
                    status = 200

                    def read(self):
                        return b'[{"type":"page","url":"http://tauri.localhost/#/","webSocketDebuggerUrl":"ws://p","id":"p"}]'

                    def __enter__(self):
                        return self

                    def __exit__(self, *a):
                        return False

                return _L()
            raise socket.timeout("/json/list 响应头超时")

    slowhdr = _FakeListHeaderTimeoutOpener(working_backup=True)
    c._LOCAL_OPENER, c._base = slowhdr, "http://127.0.0.1:9223"
    targets2 = c.get_targets()
    hdr_backup_ok = (bool(targets2) and targets2[0]["id"] == "p"
                     and c._base == "http://localhost:9223")      # 真换到了备用地址
    # 备用也等不到响应头：version 200 是「端口活着」的证据 → 原样抛超时，不报 PortUnavailable
    slowhdr2 = _FakeListHeaderTimeoutOpener(working_backup=False)
    c._LOCAL_OPENER, c._base = slowhdr2, "http://127.0.0.1:9223"
    ehdr = raises(Exception, c.get_targets)
    hdr_evidence_ok = isinstance(ehdr, socket.timeout) and not isinstance(ehdr, c.PortUnavailable)

    # 间歇失联：首探 /json/version 200、/json/list 超时，随后重探【全部拒绝】——
    # 早先的 200 仍是「端口活过」的证据，必须把原超时交出去，绝不报 PortUnavailable
    #（否则三轮就凑满失联计数误触接管强杀）
    class _FakeFlakyOpener:
        """version 在第 1 次调用返回 200，之后一律连接拒绝；/json/list 一律响应头超时"""

        def __init__(self):
            self.version_calls = 0

        def open(self, url, timeout=None):
            if "/json/version" in url:
                self.version_calls += 1
                if self.version_calls > 1:
                    raise urllib.error.URLError(ConnectionRefusedError(10061, "突然没了"))
                class _R:
                    status = 200
                    def read(self):
                        return b"{}"
                    def __enter__(self):
                        return self
                    def __exit__(self, *a):
                        return False
                return _R()
            raise socket.timeout("/json/list 响应头超时")

    c._LOCAL_OPENER, c._base = _FakeFlakyOpener(), None
    c.drop_base_cache()
    eflaky = raises(Exception, c.get_targets)
    flaky_ok = isinstance(eflaky, socket.timeout) and not isinstance(eflaky, c.PortUnavailable)
finally:
    c._LOCAL_OPENER, c._base = saved_opener, saved_base
    c.drop_base_cache()
check("C33 端口可达性精确分流：HTTP 503（有 HTTP 应答）→ RuntimeError 不算端口失联（不累计、不杀应用）；"
      "所有候选连接层被拒 → PortUnavailable；缓存协议族失联 → 清缓存后【真正重探】其余候选并换到活的族"
      "拿到目标列表（只清缓存不重探/只探首候选必失败）；HTTP 200 后正文读取超时 → 原样超时异常，"
      "不算 PortUnavailable（不会三轮正文超时就误触发接管）；缓存地址 version 200 而 /json/list 响应头"
      "超时 → 重探跳过它先试备用（备用可用即切换，删掉 avoid 必失败）；备用也不行时按 version 200 的证据"
      "抛真实超时、绝不报 PortUnavailable",
      isinstance(e503, RuntimeError) and not isinstance(e503, c.PortUnavailable)
      and "503" in str(e503)
      and isinstance(eref, c.PortUnavailable) and reprobe_ok
      and isinstance(etgt, c.PortUnavailable) and slow_ok
      and hdr_backup_ok and hdr_evidence_ok and flaky_ok)


# ---- C34 drain：不发命令、带短预算把 socket 里迟到的事件【一次排空多帧】读进缓冲 ----
_evs = [stext({"method": "Network.requestWillBeSent", "params": {"requestId": f"late{i}"}}) for i in range(3)]
with fake_wire([resp(1, {"v": 1}), *_evs, "timeout", resp(2, {"v": 2})]) as (d, sock):
    got1 = d.call("X")                                     # resp1 已消费；3 个事件帧还躺在 socket 里
    multi = d.drain(timeout=0.05) is None and len(d.take_events()) == 3   # 一次 drain 排空多帧
    got2 = d.call("X")                                     # 队列里的 resp2 照常可用（drain 没吃它）
    quiet = d.drain(timeout=0.01) is None and d.take_events() == []       # 没有新消息：安静返回
check("C34 drain 在预算内循环读帧：一次调用排空已到达的多帧事件（4~6 帧的背包突发不再把 "
      "loadingFinished 留在内核缓冲）；响应类消息自然丢弃、后续调用不受影响；没有新消息时安静返回",
      multi and quiet and got1 == {"v": 1} and got2 == {"v": 2})


# ============================ D. 与第三方实现互为对端（装了才跑） ============================
def reference_test():
    try:
        import asyncio
        from websockets.asyncio.server import serve
    except ImportError:
        print("SKIP  D  对照测试：没装第三方库 websockets（跳过不影响结论）")
        return
    st = {"ready": threading.Event(), "errors": [], "closed_ok": 0, "conns": []}
    loop = asyncio.new_event_loop()

    async def handler(ws):
        st["conns"].append(ws)
        try:
            async for message in ws:
                cmd = json.loads(message)
                if cmd["method"] == "Slow":
                    await asyncio.sleep(1.2)                 # 让客户端先超时
                    await ws.send(json.dumps({"id": cmd["id"], "result": {}}))
                elif cmd["method"] == "LongWait":
                    await asyncio.sleep(4.5)                 # 期间服务端的 keepalive ping 每秒一次
                    await ws.send(json.dumps({"id": cmd["id"], "result": {}}))
                elif cmd["method"] == "Fragmented":
                    await ws.send(['{"id": ', str(cmd["id"]), ', "result": {"how": "fragmented"}}'])
                elif cmd["method"] == "CloseMe":
                    # 服务端发起关闭，handler 自己继续读（客户端回的 close 帧得有人收，握手才算走完）；
                    # 先让出 0.3 秒是 websockets 的要求：关闭任务启动时 handler 不能正卡在 recv 上
                    asyncio.get_running_loop().create_task(ws.close(code=1001, reason="bye"))
                    await asyncio.sleep(0.3)
                else:
                    await ws.send(json.dumps({"id": cmd["id"], "result": cmd["params"]}))
        except Exception as e:                               # 对端违反协议会走到这里
            st["errors"].append(repr(e))
        else:
            st["closed_ok"] += 1                             # 走完了完整的 Closing 握手

    async def broker():
        st["stop"] = asyncio.Event()
        # 每 1 秒 ping 一次、2 秒收不到 pong 就断开：客户端不回 ping 就活不过 D3
        async with serve(handler, "127.0.0.1", 0, ping_interval=1, ping_timeout=2, max_size=None) as server:
            st["port"] = server.sockets[0].getsockname()[1]
            st["ready"].set()
            await st["stop"].wait()

    def serve_until_stopped():
        try:
            loop.run_until_complete(broker())
        except Exception as e:                                # 服务端自己挂了要说出来，别让测试干等
            st["errors"].append("broker: " + repr(e))

    # 服务端跑在后台线程的事件循环里；收尾必须等它真的退出，否则解释器退出时
    # 可能卡在它持有的锁上（表现为测试进程不结束）
    thread = threading.Thread(target=serve_until_stopped, daemon=True)
    thread.start()
    try:
        assert st["ready"].wait(10), "对照服务端没起来"
        url = f"ws://127.0.0.1:{st['port']}/devtools/page/TEST"

        def run(coro):
            return asyncio.run_coroutine_threadsafe(coro, loop).result(10)

        d = c.CDP(url, timeout=5)
        ok = True
        for n in (0, 1, 125, 126, 127, 65535, 65536, 70000):
            ok = ok and d.call("Echo", data="字" * n) == {"data": "字" * n}
        check("D1 对照服务端 websockets：0~21 万字节的消息往返，帧格式通过它的严格校验", ok)
        check("D2 服务端分 3 片发来的消息能拼回", d.call("Fragmented") == {"how": "fragmented"})
        d.timeout = 8
        t0 = time.time()
        got = d.call("LongWait")                             # 等回应的 4.5 秒里客户端一直在读 socket
        took = time.time() - t0
        check("D3 等回应期间正确回应服务端的 keepalive ping（不回的话 3 秒就被断开）",
              got == {} and 4.4 < took < 7.5)
        d.timeout = 5
        run(st["conns"][-1].ping(b"explicit-ping"))
        run(st["conns"][-1].pong(b"unsolicited-pong"))
        check("D3b 服务端主动发来的 ping/pong 之后，下一次调用照常", d.call("AfterPingPong") == {})
        d.timeout = 0.5
        e = raises(TimeoutError, d.call, "Slow")
        d.timeout = 5
        check("D4 真实套接字上的超时：抛 TimeoutError，之后迟到的回应被跳过",
              isinstance(e, TimeoutError) and d.call("AfterSlow", tag="ok") == {"tag": "ok"})
        e = raises(c.ConnectionClosed, d.call, "CloseMe")   # 客户端在 call 里等回应时服务端发起关闭
        deadline = time.time() + 5
        while time.time() < deadline and st["closed_ok"] < 1:
            time.sleep(0.05)
        check("D5 服务端主动关闭 → 客户端抛 ConnectionClosed，并回了 close 让 Closing 握手收尾",
              isinstance(e, c.ConnectionClosed) and st["closed_ok"] == 1)
        d2 = c.CDP(url, timeout=5)
        d2.call("Hi")
        t0 = time.time()
        d2.close()
        took = time.time() - t0
        deadline = time.time() + 5
        while time.time() < deadline and st["closed_ok"] < 2:
            time.sleep(0.05)
        check("D6 客户端 close()：完成 Closing 握手（对端回了 close 才算完）、服务端全程无协议错误",
              st["closed_ok"] == 2 and not st["errors"] and took < 1.5)
    finally:
        if "stop" in st:
            loop.call_soon_threadsafe(st["stop"].set)
        thread.join(10)
        if not thread.is_alive():
            loop.close()


reference_test()


# ============================ E. 只读连一次真实页面（--live） ============================
def live_probe():
    import statistics
    ws_url, tid = c.find_pet_ws()
    print(f"\n--- live：宠物页 {tid} ---")
    d = c.CDP()
    try:
        print("location.href :", d.eval("location.href"))
        print("document.title:", d.eval("document.title"))
        print("Vue 已挂载    :", d.eval("!!(document.querySelector('#app') || {}).__vue_app__"))
        n = 200
        costs = []
        for _ in range(n):
            t0 = time.perf_counter()
            d.eval("1+1")
            costs.append((time.perf_counter() - t0) * 1000)
        print(f"{n} 次 eval：中位 {statistics.median(costs):.2f} ms / P95 {sorted(costs)[int(n * 0.95)]:.2f} ms / 最大 {max(costs):.2f} ms")
        try:
            import websocket as wsclient          # 第三方实现，装了才做交叉比对
        except ImportError:
            print("（没装 websocket-client，跳过交叉比对）")
            return
        ws = wsclient.create_connection(ws_url, timeout=15, suppress_origin=True, supress_origin=True)

        def by_reference(expr):
            ws.send(json.dumps({"id": 7, "method": "Runtime.evaluate",
                                "params": {"expression": expr, "returnByValue": True}}))
            while True:
                msg = json.loads(ws.recv())
                if msg.get("id") == 7:
                    return msg["result"].get("result", {}).get("value")
        js = ("(() => ({title: document.title, href: location.href, nodes: document.querySelectorAll('*').length,"
              " ua: navigator.userAgent, wide: '字元'.repeat(3000)}))()")
        mine, theirs = d.eval(js), by_reference(js)
        ws.close()
        check("L1 同一段只读 JS：与 websocket-client 的求值结果逐字段一致", mine == theirs)
    finally:
        d.close()


if "--live" in sys.argv:
    live_probe()

failed = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(failed)}/{len(results)} 通过" + (f"，失败: {failed}" if failed else ""))
sys.exit(1 if failed else 0)
