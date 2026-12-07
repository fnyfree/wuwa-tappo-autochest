# -*- coding: utf-8 -*-
"""前端 bundle 兼容性/反检测扫描——每次 Tappo 官方更新后跑一遍（只读，不改任何东西）：
拉取页面引用的全部 JS，① 搜 isTrusted/webdriver 等反检测关键字；
② 核对守护依赖的选择器和 store 字段、战报依赖的弹窗/接口字段/词典位置是否还在，最后给出结论。
前提：Tappo 在运行且调试端口通（守护在跑就行）。
用法：python tools/scan_bundle.py [保存目录]   （给了目录就把 JS 存档到该目录）"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from cdp import CDP

# 守护（tappo_autochest.py）在前端里依赖的东西
DEPS = ['reward-anchor--left', 'reward-anchor--right', 'reward-btn', 'total_click_count',
        'total_click_consume', 'left_treasure_chest', 'right_treasure_chest', 'incrementLocalClickCount']
# 开箱战报（rewards.py）依赖的东西：奖励弹窗的结构、开箱接口地址和返回的字段名、
# 资源服务器地址在 localStorage 里的键、公开词典的索引文件名
REPORT_DEPS = ['chest-reward-popup', 'prize-image', 'chest-reward-popup__label',
               'chest-reward-popup__label--new-type', 'api/frontend/chests/open',
               'appearance_dict_assets_host_v1', 'dict_host.json', 'asset_name', 'asset_type', 'rarity_type']

JS = r"""
(async () => {
  const srcs = [...new Set([
    ...[...document.querySelectorAll('script[src]')].map(s => s.src),
    ...performance.getEntriesByType('resource').map(e => e.name).filter(n => n.endsWith('.js')),
  ])];
  const deps = __DEPS__;
  const out = [];
  for (const src of srcs) {
    try {
      const txt = await (await fetch(src)).text();
      const count = (kw) => txt.split(kw).length - 1;
      const contexts = (kw, n, max = 4) => {
        const res = []; let i = -1;
        while (res.length < max && (i = txt.indexOf(kw, i + 1)) >= 0) res.push(txt.slice(i, i + n));
        return res;
      };
      out.push({
        src: src.split('/').pop(), size: txt.length, text: txt,
        antiDetect: Object.fromEntries(['isTrusted', 'webdriver', 'remote-debugging', 'devtools',
                                        'callPhantom', '_selenium', 'headless']
                                       .filter(k => count(k)).map(k => [k, count(k)])),
        deps: Object.fromEntries(deps.map(k => [k, count(k)])),
        incrementCtx: contexts('incrementLocalClickCount', 240),
      });
    } catch (e) { out.push({ src, error: String(e) }); }
  }
  return out;
})()
""".replace("__DEPS__", json.dumps(DEPS + REPORT_DEPS))

dump_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else None
if dump_dir:
    dump_dir.mkdir(parents=True, exist_ok=True)

cdp = CDP()
print("page:", cdp.eval("location.href"))
found, anti, errors = {}, {}, []
for r in cdp.eval(JS, await_promise=True) or []:
    text = r.pop("text", None)
    print(json.dumps(r, ensure_ascii=False))
    if text and dump_dir:
        (dump_dir / r["src"]).write_text(text, encoding="utf-8")
        print("  saved ->", dump_dir / r["src"])
    if r.get("error"):
        errors.append(r["src"])
    for k, n in (r.get("deps") or {}).items():
        found[k] = found.get(k, 0) + n
    for k, n in (r.get("antiDetect") or {}).items():
        anti[k] = anti.get(k, 0) + n

cdp.close()
print("\n==== 结论 ====")
if errors:
    print(f"!! 有 {len(errors)} 个 JS 没拉下来，结论不完整：{errors}")
missing = [k for k in DEPS if not found.get(k)]
print("守护依赖的选择器/字段：" + (f"{len(DEPS)}/{len(DEPS)} 都在" if not missing
                                else f"缺 {missing} —— 守护需要适配这个版本"))
missing = [k for k in REPORT_DEPS if not found.get(k)]
print("战报依赖的弹窗/接口字段/词典位置：" + (f"{len(REPORT_DEPS)}/{len(REPORT_DEPS)} 都在" if not missing
                                       else f"缺 {missing} —— 战报会记成「未识别」，需要适配这个版本（开箱不受影响）"))
print("反检测关键字出现次数：" + (json.dumps(anti, ensure_ascii=False) if anti else "0（没有新增检查）"))
