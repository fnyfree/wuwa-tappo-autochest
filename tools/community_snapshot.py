# -*- coding: utf-8 -*-
"""把社区总概率存成一份快照——图片、数字、一页说明——放进 Git 仓库里给人看
（仓库首页的 README，或者单独开的一个小仓库）。

    python tools/community_snapshot.py community/            从社区服务器取，存进 community/
    python tools/community_snapshot.py community/ --to 地址  用别的服务器
    python tools/community_snapshot.py community/ --no-members       说明页和数字里都不带贡献者名单
    python tools/community_snapshot.py community/ --repo https://github.com/…   说明页里链接到工具的仓库

会联网：向社区服务器发两个 GET（数字一次、图片一次），什么都不提交。
存下三个文件，数字没变就一个都不写（免得仓库里全是空提交）：
  badge.svg    大家合在一起的总概率画成的图片（服务器出的，取回来之前先过 community.check_image）
  totals.json  汇总的数字、带 UID 记号的贡献者名单、取回来的时刻
  README.md    说明页：图片 + 表格 + 名单 + 数字从哪来、该注意什么

数字里没有任何一个人的身份：只有汇总后的整数，和贡献者自己愿意带上的 UID 记号（首两位 + 末三位）。
只用标准库。配套的 GitHub Actions 工作流在 .github/workflows/community-snapshot.yml。"""
import argparse
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import community
import odds

FILES = ("badge.svg", "totals.json", "README.md")
BJT = timezone(timedelta(hours=8))
NO_SERVER = "还没有配置社区服务器的地址：用 --to 指定，或者看 server/tappo-odds/README.md"


def stamp(now=None):
    """北京时间，到分钟"""
    return (now or datetime.now(timezone.utc)).astimezone(BJT).strftime("%Y-%m-%d %H:%M")


def readme(merged, server, repo, when):
    """汇总 → README.md 的每一行"""
    lines = ["# 鸣潮 Tappo 宝箱 · 社区爆率", "",
             "[![鸣潮 Tappo 宝箱 · 社区爆率](badge.svg)](badge.svg)", ""]
    lines += odds.markdown(merged) if merged["total"] else ["还没有人提交数据，算不出比例。"]
    lines += ["", "## 这份页面是什么", ""]
    lines.append("- 数字来自玩家用 " + (f"[wuwa-tappo-autochest]({repo})" if repo else "wuwa-tappo-autochest")
                 + " **自愿提交**的去敏统计：每个人交上来的只有汇总后的整数（各颜色的箱数）和一个随机的编号，"
                   "没有账号、昵称、物品名、时间戳。")
    lines.append("- **数字真假无法验证**：谁都可以编一份提交。样本少的时候区间很宽，请连着区间一起看。")
    if merged.get("members"):
        lines.append("- 「带 UID 记号的贡献者」是提交的人自己选择带上的记号（游戏 UID 的首两位 + 末三位），同样无法验证；"
                     "记号不用来去重，两个人记号一样各算一位。")
    lines.append(f"- 实时图片（服务器上十分钟更新一次，可以直接贴进 README / 帖子）：`![]({server}/badge.svg)`")
    lines.append(f"- 本页是快照，取于 {when}（北京时间）；数字变了才会更新。")
    return lines


SVG_STAMP_RE = re.compile(r" · 更新于 \d{4}-\d{2}-\d{2} \d{2}:\d{2}")
README_STAMP_RE = re.compile(r"取于 \d{4}-\d{2}-\d{2} \d{2}:\d{2}")


def _strip_svg_stamp(text):
    """badge.svg 里服务端每画一次就带上的「更新于」时刻：比对前剥掉——不然数字没变
    也会因为时刻不同天天重写图片、天天空提交"""
    return SVG_STAMP_RE.sub("", text if isinstance(text, str) else "")


def _strip_readme_stamp(text):
    """README 里「取于」的时刻同理"""
    return README_STAMP_RE.sub("", text if isinstance(text, str) else "")


def snapshot(out_dir, merged, server, repo, image, when):
    """把三个文件写进 out_dir。三件产物都比过才什么都不写。返回有没有写。

    比对全部剥掉时间戳后做【全文比对】（数字变了/内容损坏/缺文件/--repo 变了都逃不
    过）：badge.svg 由服务器画出、带「更新于」时刻，README 带「取于」时刻——服务端
    缓存十分钟、快照每天跑，就算数字没变取回的图也是新时刻，不剥掉会天天空提交。
    数字没变时沿用磁盘上的 fetched_at 重写产物（时间戳不前移），提交历史安静"""
    out_dir = Path(out_dir)
    data = {"fetched_at": when, "server": server, "merged": merged}
    totals_same = False
    fetched_at = when
    try:
        old = json.loads((out_dir / "totals.json").read_text(encoding="utf-8"))
        totals_same = (isinstance(old, dict)
                       and {k: v for k, v in old.items() if k != "fetched_at"}
                       == {k: v for k, v in data.items() if k != "fetched_at"})
        if totals_same and isinstance(old.get("fetched_at"), str) and old["fetched_at"]:
            fetched_at = old["fetched_at"]            # 数字没变：沿用旧的取回时刻，不前移
    except (OSError, ValueError, RecursionError):
        totals_same = False
    # 取回的图必须和【同一份 merged】对得上：两次 GET 之间有人提交，会让 JSON 和图
    # 来自不同版本（0 箱的数字配 217 箱的图也写得进去）——对不上就拒收这张图
    if not _svg_matches_merged(image, merged):
        raise ValueError("取回的图片和汇总数字对不上（两次请求之间数据变了），这一轮不写快照")
    svg_same = _strip_svg_stamp(_read_if_exists(out_dir / "badge.svg")) == _strip_svg_stamp(image)
    readme_same = (_strip_readme_stamp(_read_if_exists(out_dir / "README.md"))
                   == _strip_readme_stamp("\n".join(readme(merged, server, repo, fetched_at)) + "\n"))
    if totals_same and svg_same and readme_same:
        return False
    # 写盘的内容全部出自同一个 merged + fetched_at（同源）：数字变了用新时刻，没变沿用旧时刻
    files = {"totals.json": json.dumps(dict(data, fetched_at=fetched_at), ensure_ascii=False, indent=1) + "\n",
             "badge.svg": image,
             "README.md": "\n".join(readme(merged, server, repo, fetched_at)) + "\n"}
    if totals_same:
        # 数字没变：totals.json 原样保留（含旧 fetched_at），只重写对不上的那件
        files.pop("totals.json")
        if svg_same:
            files.pop("badge.svg")
        if readme_same:
            files.pop("README.md")
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():                   # 和别的数据文件一样：先写临时文件再替换
        tmp = out_dir / (name + ".tmp")
        with tmp.open("w", encoding="utf-8", newline="\n") as f:  # write_text(newline=) 要 3.10：3.8/3.9 用 open
            f.write(text)
        os.replace(tmp, out_dir / name)
    return True


def _svg_matches_merged(svg, merged):
    """取回的 badge.svg 和这份汇总是不是同一版本：图上标着「N 位贡献者 · M 箱认出内容」
    （或「还没有人提交」），N/M 必须和 merged 一致（千分位逗号同服务端的 en-US 格式）。
    对不上说明图片和 JSON 取自不同时刻——这张图不能写进快照"""
    text = svg if isinstance(svg, str) else ""
    total = int(merged.get("total") or 0)
    contributors = int(merged.get("contributors") or 0)
    if contributors == 0 and total == 0:
        return "还没有人提交" in text
    head = (f"{contributors:,} 位贡献者" if contributors else "") \
        + (" · " if contributors else "") \
        + (f"{total:,} 箱认出内容" if total else "")
    return head in text


def _read_if_exists(path):
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def main(argv):
    for stream in (sys.stdout, sys.stderr):      # 输出被重定向到 GBK 管道时别因为个别字符崩掉
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(
        prog="community_snapshot.py", description="把社区总概率存成一份快照（图片 + 数字 + 说明页），放进 Git 仓库里给人看")
    ap.add_argument("out_dir", metavar="目录", help="快照存进哪个目录（不存在就建）")
    ap.add_argument("--to", metavar="地址", help="社区服务器的地址（默认是社区服务器，见 README）")
    ap.add_argument("--no-members", action="store_true", help="不带「带 UID 记号的贡献者」名单")
    ap.add_argument("--repo", metavar="链接", help="工具的仓库地址，写进说明页（可以不给）")
    args = ap.parse_args(argv)
    url, why = community.resolve_url(args.to)
    if url is None:
        sys.exit(f"社区服务器的地址不对：{why}" if why else NO_SERVER)
    repo = None
    if args.repo:
        repo, why = community.check_url(args.repo)
        if repo is None:
            sys.exit(f"--repo 的链接不对：{why}")
    try:
        merged = community.fetch_totals(url)
        image = community.fetch_image(url)
    except community.CommunityError as e:
        sys.exit(f"没有生成快照：{e}")
    if not isinstance(merged.get("members"), list):
        merged["members"] = []                    # 老版本的服务器不回名单
    if args.no_members:
        merged.pop("members")
    when = stamp()
    if snapshot(args.out_dir, merged, url.rstrip("/"), repo, image, when):
        print(f"已写入 {Path(args.out_dir)}：{'、'.join(FILES)}"
              f"（{merged['contributors']} 位贡献者，{merged['total']:,} 箱，带 UID 记号的 {len(merged.get('members') or [])} 位）")
    else:
        print(f"数字没变（{merged['contributors']} 位贡献者，{merged['total']:,} 箱），不用更新。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
