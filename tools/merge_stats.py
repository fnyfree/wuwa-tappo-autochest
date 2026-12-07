# -*- coding: utf-8 -*-
"""把大家导出的去敏统计文件合起来，算总概率。

    python tools/merge_stats.py <目录或文件>...               打印汇总
    python tools/merge_stats.py 提交/ --out 合并结果.json     另存合并后的数字
    python tools/merge_stats.py 提交/ --md 总概率.md          另存成可以贴进文档的表格

输入是 python tappo.py export 生成的 tappo_export.json。它们来自别人，是**不可信输入**：
odds.check_export 只认有限几个键里的非负整数，多一个键、数字对不上总数，整份拒收，并说明是哪里不对。
（可有可无的只有 uid_hint：提交的人自愿带的「UID 记号」，只进名单、不参与计算。）
同一个贡献者的多份导出只算最新的一份，不会重复累计。只读输入文件，别的什么都不碰。

数字真假没法验证：谁都可以手写一份导出。所以每一份算没算进去、为什么没算，都逐个打印出来，
发布汇总时把这些行一并附上，别人才能核对。"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import odds

USAGE = "用法：python tools/merge_stats.py <目录或文件>... [--out 文件] [--md 文件]"


def main(argv):
    for stream in (sys.stdout, sys.stderr):      # 输出被重定向到 GBK 管道时别因为个别字符崩掉
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    inputs, out_path, md_path = [], None, None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--out", "--md"):
            if i + 1 >= len(argv):
                sys.exit(f"{a} 后面要跟一个文件名")
            if a == "--out":
                out_path = Path(argv[i + 1])
            else:
                md_path = Path(argv[i + 1])
            i += 2
            continue
        if a.startswith("--"):
            sys.exit(f"不认识的参数：{a}")
        inputs.append(Path(a))
        i += 1
    files = []
    for p in inputs:
        if p.is_dir():
            files += sorted(p.rglob("*.json"))
        elif p.is_file():
            files.append(p)
        else:
            print(f"找不到，跳过：{p}")
    if not files:
        sys.exit(f"没有输入。{USAGE}")

    kept, rejected = [], 0
    for f in files:
        try:
            export, why = odds.check_export(json.loads(f.read_text(encoding="utf-8-sig")))
        except (OSError, ValueError, RecursionError):        # RecursionError：嵌套深得离谱的 JSON
            export, why = None, "读不了，或不是合法的 JSON"
        if export is None:
            rejected += 1
            print(f"拒收  {f.name}：{why}")
        else:
            kept.append((f, export))
    latest = odds.pick_latest([e for _, e in kept])
    merged = odds.sum_exports(latest)
    merged["members"] = odds.members(latest)         # 带 UID 记号的贡献者名单（和服务器回的汇总一个结构）
    print(f"文件 {len(files)} 份：合格 {len(kept)} 份，拒收 {rejected} 份，"
          f"来自 {merged['contributors']} 位贡献者（同一个人的多份只算最新的一份）")
    for f, e in sorted(kept, key=lambda k: (k[1]["contributor"], k[0].name)):
        stale = latest[e["contributor"]] is not e
        print(f"  {e['contributor'][:8]}  {e['generated']}  {e['recorded']:>8,} 箱  {f.name}"
              + (f"  UID 记号 {odds.mask_hint(e['uid_hint'])}" if e.get("uid_hint") else "")
              + ("   ← 这个人有更全的一份，这份不计" if stale else ""))
    for line in odds.text_lines(merged) + odds.month_lines(merged) + odds.member_lines(merged):
        print(line)
    if out_path:
        out_path.write_text(json.dumps(merged, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        print(f"\n合并后的数字已写到 {out_path}")
    if md_path:
        head = ["# WuwaTappo 开箱总概率", "",
                f"来自 {merged['contributors']} 位贡献者的 {merged['total']:,} 箱"
                + (f"（另有 {merged['unidentified']:,} 箱没认出内容，不计入）" if merged["unidentified"] else "")
                + "。区间是 95% 置信区间。", ""]
        md_path.write_text("\n".join(head + odds.markdown(merged)) + "\n", encoding="utf-8")
        print(f"表格已写到 {md_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
