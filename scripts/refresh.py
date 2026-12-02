#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TVBox 订阅源自动测活 + 生成订阅文件
- 读 config/sources.json 里的候选站（可选远端清单，自动套镜像前缀）
- 逐个测：列表(ac=list) / 详情(ac=detail&ids=) / 搜索(wd=)
- 排序后取前 N 个存活站，输出两份订阅：
    tvbox.json         -> TVBox / FongMi 等标准格式
    tvbox-desktop.json -> TVBox Desktop 专有的 tvbox-desktop/1 格式
- 同时写 report.md 记录本次测活明细
用法：python scripts/refresh.py [--top 8] [--timeout 12] [--keyword 流浪地球]
"""

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from pathlib import Path

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
ROOT = Path(__file__).resolve().parent.parent
CFG = ROOT / "config" / "sources.json"
CST = timezone(timedelta(hours=8))


def log(msg):
    print(msg, flush=True)


def get_json(url, timeout):
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept": "application/json, text/plain, */*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
    text = body.decode("utf-8", "replace").strip()
    return json.loads(text)


def build(api, **params):
    q = urllib.parse.urlencode(params)
    return f"{api}{'&' if '?' in api else '?'}{q}"


def probe(site, keyword, timeout):
    """返回单个站的测活结果"""
    api = site["api"]
    res = {"key": site.get("key", ""), "name": site.get("name", ""), "api": api,
           "alive": False, "total": 0, "detail": False, "search": False,
           "ms": -1, "note": ""}
    t0 = time.time()
    try:
        data = get_json(build(api, ac="list", pg=1), timeout)
        res["ms"] = int((time.time() - t0) * 1000)
        lst = data.get("list") or []
        if data.get("code") == 1 and lst:
            res["alive"] = True
            res["total"] = int(data.get("total") or 0)
        else:
            res["note"] = f"code={data.get('code')} n={len(lst)}"
            return res
    except Exception as e:
        res["note"] = f"list-fail: {type(e).__name__}: {e}"
        return res

    # 详情：拿第一条的播放地址
    try:
        vid = lst[0].get("vod_id")
        d = get_json(build(api, ac="detail", ids=vid), timeout)
        dl = d.get("list") or []
        if d.get("code") == 1 and dl and (dl[0].get("vod_play_url") or "").strip():
            res["detail"] = True
    except Exception as e:
        res["note"] += f"detail-fail:{type(e).__name__};"
    # 搜索：403 限流很常见，不淘汰只加分
    try:
        s = get_json(build(api, ac="list", pg=1, wd=keyword), timeout)
        if s.get("code") == 1 and (s.get("list") or []):
            res["search"] = True
        else:
            res["note"] += "search-empty;"
    except Exception as e:
        res["note"] += f"search-fail:{type(e).__name__};"
    return res


def load_candidates(mirror):
    cfg = json.loads(CFG.read_text("utf-8"))
    pool = list(cfg.get("sites", []))
    for remote in cfg.get("remoteLists", []):
        url = remote["url"]
        if not url.startswith("http"):
            continue
        if url.startswith("https://raw.githubusercontent.com") and mirror:
            url = mirror + url
        try:
            data = get_json(url, 20)
            for s in data.get("sites", []):
                if s.get("api"):
                    pool.append({"key": s.get("key") or "", "name": s.get("name") or "", "api": s["api"]})
            log(f"[INFO] 远端清单 {remote.get('name', url)} 取到 {len(data.get('sites', []))} 个")
        except Exception as e:
            log(f"[WARN] 远端清单失败 {remote.get('name', url)}: {e}")
    # 按 host+path 去重
    seen, dedup = set(), []
    for s in pool:
        key = urllib.parse.urlsplit(s["api"]).netloc + urllib.parse.urlsplit(s["api"]).path
        if key in seen:
            continue
        seen.add(key)
        dedup.append(s)
    return cfg, dedup


def rank(r):
    return (not r["alive"], not r["detail"], not r["search"], -r["total"], r["ms"] if r["ms"] >= 0 else 1 << 30)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=8)
    ap.add_argument("--timeout", type=int, default=12)
    ap.add_argument("--keyword", default="")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()

    cfg, candidates = load_candidates(cfg_mirror)
    keyword = args.keyword or cfg.get("searchKeyword") or "流浪地球"
    log(f"[INFO] 候选 {len(candidates)} 个，超时 {args.timeout}s，关键词「{keyword}」")

    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        results = list(ex.map(lambda s: probe(s, keyword, args.timeout), candidates))

    for r in sorted(results, key=rank):
        flag = "OK " if r["alive"] else "ERR"
        log(f"[{flag}] {r['name']:<12} {r['key']:<10} total={r['total']:<8} "
            f"detail={r['detail']} search={r['search']} {r['ms']}ms {r['note']}")

    alive = [r for r in sorted(results, key=rank) if r["alive"]]
    keep = alive[:args.top]
    log(f"[INFO] 存活 {len(alive)} / 候选 {len(results)}，入选 {len(keep)}")
    if not keep:
        log("[ERR ] 全军覆没，保留上次结果，不写文件")
        return 1

    now = datetime.now(CST)
    stamp = now.strftime("%Y-%m-%d %H:%M (CST)")
    note = (f"{stamp} 自动测活生成。判定：列表返回合法 JSON 且有数据、详情能解析出播放地址；"
            f"搜索只加分不淘汰（大量站对脚本请求 403 限流）。")

    # 标准格式（TVBox / FongMi / 影视仓）
    std = {
        "name": "自动测活源",
        "note": note,
        "sites": [{"key": r["key"], "name": r["name"], "type": 3,
                   "api": r["api"], "searchable": 1 if r["search"] else 0, "ext": ""}
                  for r in keep],
        "lives": [{"name": "公开直播源·IPv4（txt）", "type": 0,
                   "url": "https://live.zbds.top/tv/iptv4.txt"}],
        "parses": [],
    }
    (ROOT / "tvbox.json").write_text(json.dumps(std, ensure_ascii=False, indent=2), "utf-8")

    # TVBox Desktop 专有格式
    sections = []
    for i, r in enumerate(keep[:5]):
        sections.append({"title": f"推荐 · {r['name']}", "site": r["key"]})
    desk = {
        "format": "tvbox-desktop/1",
        "name": "自动测活源（周更）",
        "note": note,
        "sites": [{"key": r["key"], "name": r["name"], "type": "cms",
                   "api": r["api"], "searchable": 1 if r["search"] else 0} for r in keep],
        "lives": [{"name": "公开直播源·IPv4（txt）", "type": 0,
                   "url": "https://live.zbds.top/tv/iptv4.txt"}],
        "tvboxDesktop": {"home": {"sections": sections}},
    }
    (ROOT / "tvbox-desktop.json").write_text(json.dumps(desk, ensure_ascii=False, indent=2), "utf-8")

    # 报告
    lines = [f"# TVBox 源测活报告 {stamp}", "",
             f"候选 {len(results)} ｜ 存活 {len(alive)} ｜ 入选 {len(keep)} ｜ 关键词 {keyword}", "",
             "| 站点 | key | 状态 | 总数 | 详情 | 搜索 | 延迟 | 备注 |",
             "|---|---|---|---|---|---|---|---|"]
    for r in sorted(results, key=rank):
        st = "可用" if r["alive"] and r["detail"] else ("列表可用" if r["alive"] else "失效")
        lines.append(f"| {r['name']} | {r['key']} | {st} | {r['total']} | {r['detail']} | "
                     f"{r['search']} | {r['ms']}ms | {r['note'].rstrip(';')} |")
    (ROOT / "report.md").write_text("\n".join(lines) + "\n", "utf-8")
    log("[OK ] 已生成 tvbox.json / tvbox-desktop.json / report.md")
    return 0


if __name__ == "__main__":
    cfg_mirror = "https://ghproxy.net/"
    if CFG.exists():
        try:
            cfg_mirror = json.loads(CFG.read_text("utf-8")).get("mirrorPrefix") or cfg_mirror
        except Exception:
            pass
    sys.exit(main())
