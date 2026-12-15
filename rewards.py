# -*- coding: utf-8 -*-
"""开箱奖励：读出"这一箱开了什么"、查出物品的中文名、把每一次开箱记到本地文件。

数据从哪来（全是只读：不改页面，也不替页面去调接口）：
  1. 开箱接口的响应。守护点宝箱按钮的那一下，页面自己会请求 api/frontend/chests/open。
     点击前先打开调试连接的 Network 域，点击后把这一条请求的响应正文取回来——里面有
     asset_name / asset_type / asset_id / rarity_type，是"开了什么"的权威来源
  2. 奖励弹窗。.chest-reward-popup 里有物品图片（img.prize-image 的 src）、稀有度和类型
     （写在 class 上），以及"新角色！/ 重复收集物"标签。弹窗只停留约 2.5 秒，
     所以点击之后要每 0.4 秒看一眼
  3. 物品名称词典。页面的 localStorage 里存着资源服务器地址，那上面有一份公开的静态词典
     （dict_host.json → zh.json）。让页面自己 fetch 一份回来（页面启动时本来就读它），
     不带任何账号信息。名称的拼法和页面自己的 resolve*DisplayName 一致

Tappo 更新后这些名字/结构可能会变。任何一步拿不到，都只是把这一箱记成"未识别"，
不影响开箱本身。

写出的文件都在本目录：
  tappo_history.jsonl   每次开箱一行：{"ts": 时刻, "side": "left|right", "item": 物品键或 null, "new": true/false/null}
  tappo_items.json      见过的物品：名称、类型、稀有度、图片地址（物品键 → 信息），以及图片路径 → 物品键的对照
  tappo_bag.json        最近一次的背包快照：每件收集物的类型、稀有度、持有件数。只在本机的战报里用，不进导出
"""
import base64
import contextlib
import hashlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
HISTORY_FILE = HERE / "tappo_history.jsonl"
ITEMS_FILE = HERE / "tappo_items.json"
BAG_FILE = HERE / "tappo_bag.json"

OPEN_API_MARK = "/chests/open"       # 开箱接口地址里的一段
BAG_API_MARK = "/bags/list"          # 背包列表接口地址里的一段（页面每次开箱后会自己刷新一次背包）
RARITIES = ("common", "uncommon", "rare", "epic")
# 接口/弹窗里的类型写法 → 三种基本类型
TYPE_ALIASES = {
    "character_skin": "character_skin", "character_skin_atlas": "character_skin",
    "accessory": "accessory", "accessory_atlas": "accessory",
    "emote": "emote", "emote_atlas": "emote",
}
TYPE_LABELS = {"character_skin": "角色", "accessory": "配件", "emote": "表情"}
RARITY_LABELS = {"common": "普通", "uncommon": "精良", "rare": "稀有", "epic": "史诗"}
NAME_JOIN = "・"                     # 页面用「・」连接角色名和系列/表情名

POPUP_JS = r"""
(() => {
  const el = document.querySelector('.chest-reward-popup');
  if (!el) return null;
  const img = el.querySelector('img.prize-image');
  const label = el.querySelector('.chest-reward-popup__label');
  const prefix = 'chest-reward-popup--';
  const marks = String(el.className || '').split(/\s+/)
    .filter(c => c.startsWith(prefix)).map(c => c.slice(prefix.length));
  const rarities = ['common', 'uncommon', 'rare', 'epic'];
  return {
    src: img ? (img.getAttribute('src') || '') : '',
    rarity: marks.find(c => rarities.indexOf(c) >= 0) || null,
    type: marks.find(c => rarities.indexOf(c) < 0) || null,
    label: label ? label.textContent.trim() : '',
    isNew: label ? label.classList.contains('chest-reward-popup__label--new-type') : null,
  };
})()
"""

DICT_JS = r"""
(async () => {
  const getJson = async (u) => {
    const r = await fetch(u, {cache: 'no-store'});
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return r.json();
  };
  try {
    let host = '';
    try { host = String(localStorage.getItem('appearance_dict_assets_host_v1') || '').trim().replace(/\/+$/, ''); } catch (e) {}
    if (!host) return {ok: false, error: '页面里没有资源服务器地址'};
    const bust = (u) => u + (u.includes('?') ? '&' : '?') + 'v=' + Date.now();
    const index = await getJson(bust(host + '/app/json-host/dict_host.json'));
    const url = index && index.url && index.url.zh;
    if (!url) return {ok: false, error: '词典索引里没有中文'};
    const dict = await getJson(url);
    const pick = (o) => (o && typeof o === 'object' && !Array.isArray(o)) ? o : {};
    return {ok: true, url: url, character: pick(dict.character), series: pick(dict.series),
            accessory: pick(dict.accessory), emote: pick(dict.emote)};
  } catch (e) { return {ok: false, error: String((e && e.message) || e)}; }
})()
"""


# ---------------------------------------------------------------------------
# 把接口响应、弹窗两边的信息整理成统一的形式
# ---------------------------------------------------------------------------
def _norm_type(value):
    return TYPE_ALIASES.get((value or "").strip().lower())


def _norm_rarity(value):
    r = (value or "").strip().lower()
    return r or None


def _text(value):
    """字段不是字符串就当空的：规范化函数只收字符串，别让一个数字把整份响应带崩"""
    return value if isinstance(value, str) else ""


def _norm_name(value):
    """接口里的 asset_name：去掉扩展名、统一小写，当作物品键的一部分"""
    return re.sub(r"\.png$", "", (value or "").strip(), flags=re.I).lower()


def normalize_api(api):
    """开箱接口的响应（data 部分）→ {key, type, name, rarity}；缺关键字段返回 None"""
    if not isinstance(api, dict):
        return None
    typ = _norm_type(api.get("asset_type"))
    name = _norm_name(api.get("asset_name"))
    if not typ or not name:
        return None
    out = {"key": f"{typ}:{name}", "type": typ, "name": name, "rarity": _norm_rarity(api.get("rarity_type"))}
    if isinstance(api.get("asset_id"), int) and not isinstance(api["asset_id"], bool):
        out["id"] = api["asset_id"]
    return out


def image_path(url):
    """图片地址 → 去掉协议、域名、查询串的路径（同一个物品这个路径不变）"""
    try:
        path = (urllib.parse.urlsplit(url or "").path or "").strip("/")
    except ValueError:
        return ""
    return path.lower()


def resolve_key(key, alias):
    """记录里的物品键 → 正式键。只在弹窗里见过的物品记成 img:<图片路径>，
    后来查到它是谁时，物品表的 alias（图片路径 → 物品键）里有对照"""
    if isinstance(key, str) and key.startswith("img:"):
        return alias.get(key[4:]) or key
    return key if isinstance(key, str) and key else None


def item_info(key, items):
    """物品键 → 它的已知信息（登记表里的那一份；类型缺了就从物品键里推）"""
    item = dict((items or {}).get(key) or {})
    if not item.get("type") and ":" in key and not key.startswith("img:"):
        item["type"] = key.split(":", 1)[0]
    return item


def normalize_popup(popup):
    """弹窗快照 → {path, src, type, rarity, new, key}；什么都没有返回 None"""
    if not isinstance(popup, dict):
        return None
    path = image_path(popup.get("src"))
    typ = _norm_type(popup.get("type"))
    rarity = _norm_rarity(popup.get("rarity"))
    label = popup.get("label").strip() if isinstance(popup.get("label"), str) else ""
    if not path and not typ and not rarity and not label:
        return None
    return {"path": path, "src": popup.get("src") or "", "type": typ, "rarity": rarity,
            "new": bool(popup.get("isNew")) if label else None,
            "key": f"img:{path}" if path else None}


def read_popup(cdp):
    """读一眼奖励弹窗（没有弹窗返回 None）。读失败也返回 None：奖励是顺手记的，不能连累开箱"""
    try:
        snap = cdp.eval(POPUP_JS)
    except Exception:
        return None
    return snap if isinstance(snap, dict) else None


class OpenCapture:
    """围绕一次点击收集页面自己发出的两条请求的响应。用法：start() → （点击）→ 每读一次页面 poll() 一次
    → stop()。Network 域只在开箱的这一小段里开着：宠物页面很忙（Tauri 的 IPC 每秒好几次），
    常开着事件太多。任何一步出错都只是收集不到，不往外抛。

    data  开箱接口的响应（这一箱开了什么）
    bag   页面开箱后自己刷新背包的那条响应（整个背包里每件收集物的持有件数）"""

    def __init__(self, cdp):
        self.cdp = cdp
        self.ids = {}           # requestId → [状态, 种类]；状态 sent / done / failed / read，种类 open / bag
        self.data = None        # 第一条成功响应里的奖励字段
        self.bag = None         # 最近一次拿到的背包列表
        self.enabled = False

    def _call(self, method, deadline=None, **params):
        """deadline（单调绝对截止时间）给了就遵守：每次取响应正文都按当下剩余预算
        限住，一批请求共摊同一个截止时间，而不是每个请求各自领一份新预算把窗口拖爆。
        预算用完返回 None（收集不到，不影响开箱）"""
        try:
            if deadline is None:
                return self.cdp.call(method, **params)
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            return self.cdp.call(method, timeout=left, **params)
        except Exception:
            return None

    def start(self):
        if self._call("Network.enable", maxTotalBufferSize=4_000_000, maxResourceBufferSize=1_000_000) is None:
            self.enabled = False
            return False
        self.enabled = True
        self.discard()
        return True

    def discard(self):
        try:
            self.cdp.take_events()
        except Exception:
            pass

    def poll(self, deadline=None):
        """把调试连接里攒下的事件取出来看一眼：开箱接口、背包列表的响应落地了就取回正文
        （开箱的存进 self.data，背包的存进 self.bag）。返回奖励字段或 None。
        deadline 给了时：先用剩余预算的一小段把 socket 里迟到的事件读进来
        （take_events 自己不读 socket，不 drain 的话迟到的背包响应永远到不了事件
        缓冲），取正文的全过程共摊这一个截止时间"""
        if not self.enabled:
            return None
        if deadline is not None:
            left = deadline - time.monotonic()
            if left > 0:
                try:
                    self.cdp.drain(timeout=min(0.2, left))
                except Exception:
                    pass
        try:
            events = self.cdp.take_events()
        except Exception:
            return None
        for ev in events:
            if not isinstance(ev, dict):
                continue
            method, p = ev.get("method"), ev.get("params") or {}
            rid = p.get("requestId")
            if method == "Network.requestWillBeSent":
                url = (p.get("request") or {}).get("url") or ""
                kind = "open" if OPEN_API_MARK in url else "bag" if BAG_API_MARK in url else None
                if kind and rid not in self.ids:
                    self.ids[rid] = ["sent", kind]
            elif method in ("Network.loadingFinished", "Network.loadingFailed"):
                if self.ids.get(rid, [""])[0] == "sent":
                    self.ids[rid][0] = "done" if method == "Network.loadingFinished" else "failed"
        for rid, state in list(self.ids.items()):
            if state[0] != "done":
                continue
            state[0] = "read"
            body = self._call("Network.getResponseBody", requestId=rid, deadline=deadline) or {}
            text = body.get("body") or ""
            if body.get("base64Encoded"):
                text = base64.b64decode(text).decode("utf-8", errors="replace")
            if state[1] == "open":
                data = parse_open_response(text)
                if data and self.data is None:
                    self.data = data
            else:
                items = parse_bag_response(text)
                if items is not None:
                    self.bag = items          # 页面一次开箱后会请求两次背包：留最后拿到的那个
        return self.data

    def stop(self):
        if self.enabled:
            self._call("Network.disable")
            self.enabled = False
        self.discard()


def parse_open_response(text):
    """开箱接口的响应正文 → 奖励字段（dict）；不是开箱成功的响应返回 None。
    只留和奖励有关的几个字段，其余一律丢掉"""
    try:
        obj = json.loads(text)
    except (TypeError, ValueError):
        return None
    data = obj.get("data") if isinstance(obj, dict) else None
    if not isinstance(data, dict):
        return None
    if obj.get("code") not in (0, "0", None, 200, "200", "success"):
        return None
    out = {}
    for src, dst in (("asset_name", "asset_name"), ("asset_type", "asset_type"),
                     ("asset_id", "asset_id"), ("rarity_type", "rarity_type"),
                     ("click_consume", "click_consume")):
        v = data.get(src)
        if isinstance(v, (str, int, float)) and not isinstance(v, bool):
            out[dst] = v
    return out if normalize_api(out) else None


def parse_bag_response(text):
    """背包列表接口的响应正文 → [{key, type, rarity, quantity}]（只留这四项，只留持有数大于 0 的）；
    不是这个接口的响应、或接口报错（code 不是成功码——错误响应常带空列表，
    拿它当背包会把有效快照覆盖成空的）都返回 None"""
    try:
        obj = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(obj, dict) or obj.get("code") not in (0, "0", None, 200, "200", "success"):
        return None
    data = obj.get("data") if isinstance(obj, dict) else None
    if not isinstance(data, list):
        return None
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        # 字段不是字符串（接口变了，或者根本不是这个接口）就当这一项不认识：规范化只会收字符串
        typ, name = _norm_type(_text(item.get("asset_type"))), _norm_name(_text(item.get("asset_name")))
        quantity = item.get("quantity")
        if not typ or not name or type(quantity) is not int or quantity <= 0:
            continue
        rarity = _norm_rarity(_text(item.get("rarity")))   # 接口里的写法不统一（common / Uncommon / Rare），统一成小写
        out.append({"key": f"{typ}:{name}", "type": typ, "rarity": rarity, "quantity": quantity})
    return out


# ---------------------------------------------------------------------------
# 物品名称词典
# ---------------------------------------------------------------------------
def _sanitize(value):
    """和页面一样清洗词典里的值：占位符 {Cus:Ipt,...PC=xx...} 换成 xx，其余占位符删掉"""
    v = value.strip()
    if v.lower() in ("null", "undefined"):
        return ""
    v = re.sub(r"\{Cus:Ipt,[^}]*?PC=([^ }]+)[^}]*\}", r"\1", v)
    return re.sub(r"\{Cus:Ipt,[^}]+\}", "", v).strip()


class Names:
    """物品名称词典。ensure() 没加载成功时一小时之内不再试，免得离线时每次开箱都白等"""

    RETRY_SEC = 3600

    def __init__(self):
        self.sections = None
        self.failed_at = 0.0
        self.last_error = ""

    def ready(self):
        return self.sections is not None

    def ensure(self, cdp, now=None):
        """需要取名时调用：词典还没加载就加载一次。返回 self（没加载成功时 ready() 为假）"""
        if self.sections is not None:
            return self
        now = time.time() if now is None else now
        if self.failed_at and now - self.failed_at < self.RETRY_SEC:
            return self
        self.failed_at = now
        try:
            res = cdp.eval(DICT_JS, await_promise=True)
        except Exception as e:
            self.last_error = str(e)[:200]
            return self
        if not isinstance(res, dict) or not res.get("ok"):
            self.last_error = str(res.get("error") if isinstance(res, dict) else "页面没有返回词典")[:200]
            return self
        self.sections = {}
        for name in ("character", "series", "accessory", "emote"):
            section = res.get(name)
            self.sections[name] = ({k: _sanitize(v) for k, v in section.items()
                                    if isinstance(k, str) and isinstance(v, str)}
                                   if isinstance(section, dict) else {})
        self.last_error = ""
        return self

    def lookup(self, section, name):
        """词典里查一个键：原样查不到，就换一种扩展名写法再查（同页面的 dictLookupByAssetName）"""
        table = (self.sections or {}).get(section) or {}
        n = (name or "").strip()
        if not n:
            return ""
        if table.get(n):
            return table[n]
        stem = re.sub(r"\.png$", "", n, flags=re.I)
        if stem != n:
            return table.get(stem, "")          # 传进来的是带 .png 的：试去掉扩展名
        return table.get(n + ".png", "")        # 传进来的是不带 .png 的：试加上

    def _role_name(self, role_id):
        return self.lookup("character", role_id)

    def display_name(self, asset_type, asset_name):
        """物品的类型和 asset_name → 页面上显示的中文名；查不到返回空串"""
        typ = _norm_type(asset_type)
        n = (asset_name or "").strip()
        if not typ or not n or not self.sections:
            return ""
        stem = re.sub(r"\.png$", "", n, flags=re.I)
        direct = self.lookup(typ if typ != "character_skin" else "character", n)
        if direct:
            return direct
        if typ == "character_skin":
            m = re.match(r"^role_(\d+)_(\d+)$", stem, re.I)
            if m:
                return NAME_JOIN.join(p for p in (self._role_name(m.group(1)),
                                                  self.lookup("series", m.group(2))) if p)
        elif typ == "accessory":
            m = re.match(r"^accessory_(\d+)$", stem, re.I)
            if m:
                return self.lookup("accessory", m.group(1))
        else:
            m = re.match(r"^emote_(\d+)_([a-z0-9]+)$", stem, re.I)
            if m:
                return NAME_JOIN.join(p for p in (self._role_name(m.group(1)),
                                                  self.lookup("emote", m.group(2))) if p)
        return ""


_names = Names()


def names():
    return _names


# ---------------------------------------------------------------------------
# 本地文件：物品登记表、开箱历史
# ---------------------------------------------------------------------------
# 登记表读改写的进程内串行化（守护开箱线程和用户顺手跑的 CLI 会并发碰同一份表）。
# 注意：这是 RLock（同线程可重入），但 Windows 的 msvcrt 文件锁按句持有、不可重入——
# 不要在同一次 registry_lock 里再嵌一次 registry_lock（会等满 CROSS_LOCK_WAIT_SEC 后报错）
_REGISTRY_LOCK = threading.RLock()
# 跨进程锁的等待上限：拿不到锁说明另一边正写着，等这么久还拿不到就报错，绝不带旧快照硬写
CROSS_LOCK_WAIT_SEC = 10.0


def _lock_path_for(path):
    """目标登记表路径 → %TEMP% 下的锁文件路径。哈希前先 normcase(realpath()) 规范化：
    Windows 上守护（计划任务）和用户终端看到的路径常差在盘符大小写、斜杠方向或
    8.3 短名上，不规范化就会一人一把锁，跨进程互斥形同虚设。
    锁文件只落在系统临时目录（绝不落在仓库目录，离线测试会校验目录清单）"""
    target = Path(path) if path else ITEMS_FILE
    key = os.path.normcase(os.path.realpath(str(target)))
    return Path(tempfile.gettempdir()) / (
        "tappo-registry-" + hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()[:20] + ".lock")


def _lock_wait_loop(lock_fn):
    """在期限里反复试拿跨进程锁（lock_fn 是一次非阻塞尝试）；到期拿不到抛出最后的异常"""
    deadline = time.monotonic() + CROSS_LOCK_WAIT_SEC
    while True:
        try:
            lock_fn()
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.2)


@contextlib.contextmanager
def registry_lock(path=None):
    """登记表读改写的串行化：进程内 RLock + 跨进程文件锁。
    锁文件放在系统临时目录（tempfile.gettempdir()）下、按目标路径哈希命名——绝不放在
    仓库目录里（离线测试会校验目录清单）。跨进程锁拿不到时抛 OSError，调用方按失败处理。
    进程无论怎么死，内核都会放开文件锁，不存在残留死锁"""
    target = Path(path) if path else ITEMS_FILE
    with _REGISTRY_LOCK:
        f = open(_lock_path_for(target), "a+b")
        try:
            unlock = None                                 # 拿到锁之后才定义解锁：没拿到就不解锁
            if os.name == "nt":
                import msvcrt

                def try_lock():
                    os.lseek(f.fileno(), 0, os.SEEK_SET)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)

                _lock_wait_loop(try_lock)

                def unlock():
                    os.lseek(f.fileno(), 0, os.SEEK_SET)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                try:
                    import fcntl
                except ImportError:
                    pass                                  # 没有可用的锁原语：只靠进程内锁
                else:
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX)

                    def unlock():
                        fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            yield
        finally:
            if unlock is not None:
                try:
                    unlock()
                except OSError:
                    pass
            f.close()


def empty_registry():
    return {"v": 1, "items": {}, "alias": {}}


def load_registry(path=None, strict=False):
    """读物品登记表。strict=False（只读展示路径）：文件不存在或是坏文件都返回一份空的。
    strict=True（写路径用）：只有 FileNotFoundError 算空表——其它 OSError（Windows 上
    文件被杀软/CLI 瞬占的 PermissionError）或 JSON 损坏/结构不对一律抛错，
    绝不拿一份空表回去把旧物品、贡献者编号整个覆写掉"""
    path = Path(path) if path else ITEMS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return empty_registry()
    except (OSError, ValueError):
        if strict:
            raise
        return empty_registry()
    if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
        if strict:
            raise ValueError(f"物品登记表结构不对（items 不是对象）: {path}")
        return empty_registry()
    if strict:
        # 内层也要过得去：alias 本身不是对象（含 null）、items 里混着 null/非对象条目、
        # alias 的值不是字符串时，写路径宁可报错也不把这种表读回去再覆写（读改写会
        # 当场炸或悄悄丢条目）。alias 的类型检查放在最前面：null.items() 会直接
        # AttributeError，把后面本该给出的结构错误说明全吞掉
        if "alias" in data and not isinstance(data["alias"], dict):
            raise ValueError(f"物品登记表结构不对（alias 不是对象）: {path}")
        for key, item in data["items"].items():
            if not isinstance(item, dict):
                raise ValueError(f"物品登记表结构不对（items 里 {key!r} 不是对象）: {path}")
        for key, value in data.get("alias", {}).items():
            if not isinstance(value, str):
                raise ValueError(f"物品登记表结构不对（alias 里 {key!r} 不是字符串）: {path}")
    data.setdefault("alias", {})
    if not isinstance(data["alias"], dict):
        if strict:
            raise ValueError(f"物品登记表结构不对（alias 不是对象）: {path}")
        data["alias"] = {}
    return data


def _atomic_write_text(path, text):
    """原子写入：同目录下的唯一临时文件（文件名带 pid 和随机后缀）写好再 os.replace。
    守护和 CLI 并发写同一目标时不会共抢同一个 .tmp（互相 os.replace 到一半被对方搅了）；
    出错时尽力把临时文件删掉，不在目录里留残骸"""
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except OSError:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def save_registry(registry, path=None):
    """先写唯一临时文件再替换，写到一半断电也不会留下半个文件"""
    path = Path(path) if path else ITEMS_FILE
    _atomic_write_text(path, json.dumps(registry, ensure_ascii=False, indent=1))


def save_bag(items, ts, path=None):
    """写一份背包快照：{"v": 1, "ts": 时刻, "items": {物品键: {type, rarity, quantity}}}。
    先写唯一临时文件再替换。它记的是这台电脑上整个背包，只给本机的战报用，永远不进导出"""
    path = Path(path) if path else BAG_FILE
    data = {"v": 1, "ts": round(float(ts), 3),
            "items": {it["key"]: {"type": it["type"], "rarity": it["rarity"], "quantity": it["quantity"]}
                      for it in items}}
    _atomic_write_text(path, json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def load_bag(path=None):
    """读背包快照 → {"ts": 时刻, "items": {物品键: {type, rarity, quantity}}}。
    文件不存在、是坏文件、被改得不像话：都返回 None（战报只是少了这一栏）"""
    try:
        path = Path(path) if path else BAG_FILE
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        items = data.get("items") if isinstance(data, dict) else None
        ts = data.get("ts") if isinstance(data, dict) else None
        if not isinstance(items, dict) or isinstance(ts, bool) or not isinstance(ts, (int, float)):
            return None
        clean = {}
        for key, item in items.items():
            if not isinstance(item, dict):
                continue
            typ, quantity = _norm_type(_text(item.get("type"))), item.get("quantity")
            rarity = _norm_rarity(_text(item.get("rarity")))
            if not typ or type(quantity) is not int or quantity <= 0:
                continue
            clean[key] = {"type": typ, "rarity": rarity if rarity in RARITIES else None, "quantity": quantity}
        return {"ts": ts, "items": clean}
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return None


def append_record(record, path=None):
    """往历史文件追加一行。落盘后再返回（fsync）：守护随时可能被结束或断电。
    文件末尾上一行若没有完整换行（断电留下的残行），先补一个换行把新记录隔开，
    别让新的一行粘在残行后面、变成一条谁也读不出的坏行"""
    path = Path(path) if path else HISTORY_FILE
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        try:
            if path.stat().st_size > 0:
                with open(path, "rb") as probe:
                    probe.seek(-1, os.SEEK_END)
                    if probe.read(1) != b"\n":
                        f.write("\n")
        except OSError:
            pass                                   # 探测失败就照常追加，别因小失大
        f.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        f.flush()
        os.fsync(f.fileno())


def load_history(path=None):
    """读出全部开箱记录（坏行、不认识的行跳过——残缺/损坏的末行被隔离在这一行里，
    不拖垮整份历史），按时间先后排序"""
    path = Path(path) if path else HISTORY_FILE
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if (isinstance(rec, dict) and isinstance(rec.get("ts"), (int, float))
                        and rec.get("side") in ("left", "right")):
                    out.append(rec)
    except FileNotFoundError:
        return []
    except OSError:
        pass                                       # 读到一半被占用：先把已读到的还给调用方
    out.sort(key=lambda r: r["ts"])
    return out


def describe(key, registry=None, new=None):
    """物品键 → 给日志和命令行看的一句话，例如「阿布（配件・稀有・重复收集）」"""
    label = "未识别"
    tags = []
    if key:
        item = ((registry or {}).get("items") or {}).get(key) or {}
        label = item.get("name") or key
        if item.get("type") in TYPE_LABELS:
            tags.append(TYPE_LABELS[item["type"]])
        if item.get("rarity") in RARITY_LABELS:
            tags.append(RARITY_LABELS[item["rarity"]])
    if new is True:
        tags.append("新增")
    elif new is False:
        tags.append("重复收集")
    return label + (f"（{'・'.join(tags)}）" if tags else "")


def record_opening(cdp, side, api=None, popup=None, ts=None,
                   history_path=None, registry_path=None, dictionary=None):
    """开箱成功后调用：把这一箱开了什么记进历史文件，并补全物品登记表。
    返回 (给日志看的一句话, 出错说明或 None, 这一条记录或 None)。
    登记表的读改写在 registry_lock（进程内 + 跨进程）下进行，且用 strict 读：
    读不了/读坏了就报错，原文件一个字都不动，绝不拿空表覆写掉旧物品和贡献者编号。
    历史 JSONL 的追加独立于登记表：表存不上，这一箱也照样记进历史。
    这个函数在开箱流程里只做"顺手一记"，所以除了磁盘写入，内部出错也不往外抛"""
    ts = time.time() if ts is None else ts
    record = {"ts": round(float(ts), 3), "side": side, "item": None, "new": None}
    try:
        a = normalize_api(api)
        p = normalize_popup(popup)
        path = p.get("path") if p else None
        new = p["new"] if p else None
        registry = empty_registry()
        reg_err = None
        key = a["key"] if a else (p.get("key") if p else None)   # 登记表读不了时的兜底键
        try:
            with registry_lock(registry_path):
                registry = load_registry(registry_path, strict=True)
                items, alias = registry["items"], registry["alias"]
                dirty = False            # 登记表有没有实际变化：稳定期开出的都是已知重复物品，
                                         # 什么都不变就不重写那 100+ KB 的文件
                alias_conflict = False     # 图片别名指着【另一件正式物品】：这张弹窗疑似串箱的旧弹窗，
                                          # 它的任何字段（图片/类型/稀有度）都不许再碰这一箱的记录
                if a:
                    key = a["key"]
                    if path:
                        old = alias.get(path)
                        if old and old != key and old.startswith("img:") and old in items:
                            # 之前只在弹窗里见过它（记成了 img:…）：把那条临时记录并进正式条目。
                            # 接口先落（权威来源）：type 和 rarity 都以接口为准，临时条目
                            # 只补接口没有的字段（图片），不被旧类型/稀有度压过
                            entry = items.setdefault(key, {})
                            if a.get("type"):
                                entry["type"] = a["type"]
                                dirty = True
                            if a.get("rarity"):
                                entry["rarity"] = a["rarity"]
                                dirty = True
                            for field in ("image", "type", "rarity"):
                                if items[old].get(field) and not entry.get(field):
                                    entry[field] = items[old][field]
                                    dirty = True
                            entry["first"] = min(entry.get("first", ts), items[old].get("first", ts))
                            del items[old]
                            dirty = True
                        elif old and old != key and old in items:
                            alias_conflict = True
                        if not alias_conflict and alias.get(path) != key:
                            # 正常补上 / 归并临时条目。已指向另一件正式物品的别名不重绑
                            alias[path] = key
                            dirty = True
                elif path and path in alias:
                    key = alias[path]                # 接口没抓到，但这张图片之前见过
                else:
                    key = p.get("key") if p else None
                if alias_conflict:
                    new = None        # 冲突的旧弹窗连「新增/重复」标签都不可信：不写进历史
                if key:
                    is_new_item = key not in items
                    item = items.setdefault(key, {})
                    if is_new_item:
                        dirty = True
                    # 接口字段优先（权威来源）：类型和稀有度都先落接口的，弹窗只补剩下的
                    # 空缺——串箱的旧弹窗带错的类型/稀有度时，盖不过接口的说法
                    if a:
                        for field in ("type", "rarity"):
                            if a.get(field) and not item.get(field):
                                item[field] = a[field]
                                dirty = True
                    # 别名冲突时彻底丢弃弹窗信息：图片/类型/稀有度一个都不抄（旧弹窗的
                    # 图片会把新物品永久挂错图）
                    if p and not alias_conflict:
                        for src, dst in (("src", "image"), ("type", "type"), ("rarity", "rarity")):
                            if p.get(src) and not item.get(dst):
                                item[dst] = p[src]
                                dirty = True
                    if a and a.get("id") and "id" not in item:
                        item["id"] = a["id"]
                        dirty = True
                    if "first" not in item:
                        item["first"] = record["ts"]
                        dirty = True
                    if path and not alias_conflict and path not in alias:
                        alias[path] = key
                        dirty = True
                    if a and not item.get("name"):
                        dictionary = dictionary if dictionary is not None else names()
                        name = dictionary.ensure(cdp).display_name(a["type"], a["name"]) if dictionary else ""
                        if name:
                            item["name"] = name
                            dirty = True
                    if dirty:
                        save_registry(registry, registry_path)
        except Exception as e:
            # 登记表这一节的任何意外（含内层结构没料到的形状）都只影响表：
            # 原文件不动、错误说明带回去，历史照常追加
            reg_err = f"读写物品登记表失败（原文件未动，历史照常记录）: {e!r}"
        record["item"], record["new"] = key, new
        append_record(record, history_path)
        return describe(key, registry, new), reg_err, record
    except Exception as e:
        return "未记录", f"写开箱记录失败：{e!r}", None
