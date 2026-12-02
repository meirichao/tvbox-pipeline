#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TVBox 订阅源自动抓取 + 测活 + 生成订阅文件

三件事：
1) 抓：config/sources.json 里的固定候选 + remoteLists 清单 + repoLists（GitHub 仓库里的配置合集），
   只收「纯 HTTP 苹果CMS、且不带 ext/spider」的干净站点；
2) 测：列表 ac=list / 详情 ac=detail&ids= / 搜索 wd= 三道实测；
3) 发：输出 tvbox.json（TVBox/FongMi 标准格式）、tvbox-desktop.json（TVBox Desktop 格式）、report.md。

用法：python scripts/refresh.py [--top 12] [--timeout 10] [--keyword 流浪地球] [--max-candidates 200]
环境变量 GITHUB_TOKEN（可选）：拉 GitHub API 时带上，避免匿名限流。
"""

import argparse
import json
import os
import re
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
TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
# Actions 机器在境外，能直连 raw.githubusercontent.com，不必绕镜像（更快也更稳）
IN_ACTIONS = os.environ.get("GITHUB_ACTIONS") == "true"

# 首页「更新推荐」只用第一个站点（FongMi 把它当 home site），
# 所以让国内网络下更稳的站排前面；其余仍按测活质量排。
DEFAULT_PRIORITY = ("wujin", "ffzy", "guangsu", "jyzy", "bdzy")

# 固定池之外补几个站点，凑够 TOP 数量用；测活不通过会被自动丢弃
EXTRA_SITES = (
    {"key": "zuid", "name": "最大资源", "api": "https://api.zuidapi.com/api.php/provide/vod"},
    {"key": "zy360", "name": "360资源", "api": "https://360zy.com/api.php/provide/vod"},
)

# 下面两个清单的默认值；实际以 config/sources.json 里的 excludeKeys / adultWords 为准
# 本机网络实测连不上、留着只会让人以为源坏了；换网络后从 config 里删掉即可
EXCLUDE_KEYS = ("bfzy", "lzi", "subo", "dyttzy", "uku")

# 名字或分类命中这些词的站点属于成人内容，不进家庭订阅
ADULT_WORDS = ("无码", "有码", "麻豆", "蜜桃", "水果派", "91制片", "主播视讯",
               "成人", "自拍", "偷拍", "三级片", "情色", "写真", "里番", "福利视频",
               "国产专区", "中文字幕", "精东", "swag")


def norm_name(n):
    """同名不同域名的站只留一个（去掉资源/采集/直连这类后缀和表情前缀）"""
    n = (n or "").strip().replace("影视 • ", "").replace("[直连]", "")
    n = n.replace("资源", "").replace("采集", "")
    n = re.sub(r"^[^\w\u4e00-\u9fa5]+", "", n)
    return re.sub(r"[\W_]+", "", n).lower()


def is_adult(r, words=None):
    words = words or ADULT_WORDS
    text = (r.get("name") or "") + "|" + "|".join(r.get("categories") or [])
    return any(w in text for w in words)


def log(msg):
    print(msg, flush=True)


def fetch_bytes(url, timeout, headers=None):
    h = {"User-Agent": UA, "Accept": "application/json, text/plain, */*"}
    if headers:
        h.update(headers)
    # URL 里带中文/特殊字符时先转义，否则 urllib 会抛 UnicodeEncodeError
    url = urllib.parse.quote(url, safe=":/?&=%#[]@!$'()*+,;~")
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def get_json(url, timeout, headers=None):
    return json.loads(fetch_bytes(url, timeout, headers).decode("utf-8", "replace").strip())


def gh_headers():
    h = {"Accept": "application/vnd.github+json"}
    if TOKEN:
        h["Authorization"] = f"Bearer {TOKEN}"
    return h


def norm_key(api):
    p = urllib.parse.urlsplit(api)
    return (p.netloc + p.path).lower().rstrip("/")


def via_mirror(u, mirror):
    """raw.githubusercontent 在国内直连不通，本地跑要套镜像；Actions 里直连即可"""
    if not mirror or IN_ACTIONS:
        return u
    if "raw.githubusercontent.com" in u:
        return mirror + u
    return u


def clean_site(s):
    """只留下安全、可直接用的纯 HTTP 采集站（type 0/1/2/3 都收，爬虫类丢）"""
    if not isinstance(s, dict):
        return None
    api = (s.get("api") or "").strip()
    if not api.startswith("http"):
        return None
    if s.get("ext") or s.get("jar"):
        return None            # 带 ext / jar 的一律是爬虫配置，跑不了
    if api.startswith("csp_") or "spider" in api.lower():
        return None
    if s.get("type") not in (0, 1, 2, 3, "0", "1", "2", "3", "cms", None):
        return None
    name = (s.get("name") or "").strip()
    key = (s.get("key") or "").strip()
    if not name:
        return None
    return {"key": key, "name": name, "api": api}


def harvest_config(cfg_url, mirror, out, seen_cfg, depth=1, timeout=20):
    """抓一份配置（TVBox 标准 JSON），支持多仓 urls 展开一层"""
    if cfg_url in seen_cfg or depth < 0:
        return
    seen_cfg.add(cfg_url)
    try:
        data = get_json(cfg_url, timeout)
    except Exception as e:
        log(f"[WARN] 配置抓取失败 {cfg_url}: {type(e).__name__}")
        return
    if not isinstance(data, dict):
        return                     # 有的仓库里是 list / 数组，直接跳过
    for s in data.get("sites", []) or []:
        c = clean_site(s)
        if c:
            out.append(c)
    for u in data.get("urls", []) or []:
        u = (u.get("url") if isinstance(u, dict) else u) or ""
        if not u.startswith("http"):
            continue
        u = via_mirror(u, mirror)
        harvest_config(u, mirror, out, seen_cfg, depth - 1, timeout)


def harvest_repo(repo, mirror, out, seen_cfg, max_files=20, timeout=20):
    """列仓库根目录的 json 配置，逐个抓取"""
    api = f"https://api.github.com/repos/{repo}/contents"
    try:
        items = get_json(api, timeout, gh_headers())
    except Exception as e:
        log(f"[WARN] 仓库列表失败 {repo}: {type(e).__name__}")
        return 0
    if not isinstance(items, list):
        return 0
    files = [i for i in items if i.get("type") == "file"
             and (i.get("name") or "").lower().endswith(".json")
             and (i.get("size") or 0) < 2 * 1024 * 1024]
    files.sort(key=lambda i: i.get("size") or 0, reverse=True)  # 大文件通常内容更全
    cnt = 0
    for f in files[:max_files]:
        u = f.get("download_url") or ""
        if not u:
            continue
        u = via_mirror(u, mirror)
        # 仓库里的配置只取它自己那份（不展开 urls，否则会去请求一堆乱七八糟的外链，慢又容易失败）
        harvest_config(u, mirror, out, seen_cfg, 0, timeout)
        cnt += 1
    log(f"[INFO] 仓库 {repo} 抓了 {cnt} 份配置")
    return cnt


def build(api, **params):
    q = urllib.parse.urlencode(params)
    return f"{api}{'&' if '?' in api else '?'}{q}"


def probe(site, keyword, timeout):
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
        res["note"] = f"list-fail:{type(e).__name__}"
        return res

    try:
        vid = lst[0].get("vod_id")
        d = get_json(build(api, ac="detail", ids=vid), timeout)
        dl = d.get("list") or []
        if d.get("code") == 1 and dl and (dl[0].get("vod_play_url") or "").strip():
            res["detail"] = True
    except Exception:
        res["note"] += "detail-fail;"
    try:
        s = get_json(build(api, ac="list", pg=1, wd=keyword), timeout)
        if s.get("code") == 1 and (s.get("list") or []):
            res["search"] = True
        else:
            res["note"] += "search-empty;"
    except Exception:
        res["note"] += "search-fail;"
    return res


def usable_categories(r, timeout=8, max_classes=24, workers=8):
    """问站点：哪些分类真的有条目。苹果CMS 的「电影/连续剧」常是空父分类，
    真片子在「动作片/喜剧片…」这类子分类，所以按 t=<type_id> 实测 total>0。"""
    try:
        data = get_json(r["api"], timeout)
    except Exception:
        return []
    classes = [c for c in (data.get("class") or []) if c.get("type_id")][:max_classes]
    if not classes:
        return []

    def probe_one(c):
        tid = str(c.get("type_id"))
        name = (c.get("type_name") or tid).strip()
        try:
            d = get_json(f'{r["api"]}?ac=detail&t={urllib.parse.quote(tid)}&pg=1', timeout)
            total = int(d.get("total") or 0)
            if total <= 0 and d.get("list"):
                total = len(d["list"])
            return name, total
        except Exception:
            return name, 0

    with ThreadPoolExecutor(max_workers=workers) as ex:
        rows = list(ex.map(probe_one, classes))
    return [n for n, t in rows if t > 0][:12]


def rank(r):
    return (not r["alive"], not r["detail"], not r["search"], -r["total"],
            r["ms"] if r["ms"] >= 0 else 1 << 30)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=12)
    ap.add_argument("--timeout", type=int, default=12)
    ap.add_argument("--keyword", default="")
    ap.add_argument("--workers", type=int, default=24)
    ap.add_argument("--max-candidates", type=int, default=200)
    args = ap.parse_args()

    cfg = json.loads(CFG.read_text("utf-8"))
    mirror = cfg.get("mirrorPrefix") or "https://ghproxy.net/"
    keyword = args.keyword or cfg.get("searchKeyword") or "流浪地球"
    # 排除/成人词库都放在 config 里，改名单不用动代码
    excl = tuple(cfg.get("excludeKeys") or EXCLUDE_KEYS)
    adult_words = tuple(cfg.get("adultWords") or ADULT_WORDS)

    pool, seen_cfg, seen_key = [], set(), set()

    def push(items, src):
        added = 0
        for s in items:
            k = norm_key(s["api"])
            if k in seen_key:
                continue
            seen_key.add(k)
            s["src"] = src
            pool.append(s)
            added += 1
        return added

    log(f"[INFO] 固定候选 {len(cfg.get('sites', []))} 个")
    push([clean_site(s) for s in cfg.get("sites", []) if clean_site(s)], "固定池")
    push([clean_site(s) for s in EXTRA_SITES], "补充池")

    for rl in cfg.get("remoteLists", []):
        u = rl.get("url", "")
        if not u.startswith("http"):
            continue
        u = via_mirror(u, mirror)
        tmp = []
        harvest_config(u, mirror, tmp, seen_cfg)
        log(f"[INFO] 清单「{rl.get('name', u)}」取到 {len(tmp)} 个")
        push(tmp, rl.get("name", "远端清单"))

    for repo in cfg.get("repoLists", []):
        r = repo.get("repo") if isinstance(repo, dict) else repo
        if not r:
            continue
        tmp = []
        harvest_repo(r, mirror, tmp, seen_cfg, timeout=25)
        log(f"[INFO] 仓库「{r}」取到 {len(tmp)} 个")
        push(tmp, f"仓库 {r}")

    total_harvest = len(pool)
    if total_harvest > args.max_candidates:
        log(f"[WARN] 候选 {total_harvest} 个，截到 {args.max_candidates} 个先测")
        pool = pool[:args.max_candidates]

    log(f"[INFO] 待测候选 {len(pool)} 个，超时 {args.timeout}s，关键词「{keyword}」")
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        results = list(ex.map(lambda s: probe(s, keyword, args.timeout), pool))

    for r in sorted(results, key=rank):
        flag = "OK " if r["alive"] else "ERR"
        log(f"[{flag}] {r['name'][:14]:<14} {r['key'][:12]:<12} total={r['total']:<8} "
            f"detail={r['detail']} search={r['search']} {r['ms']}ms {r['note']}")

    alive = [r for r in sorted(results, key=rank) if r["alive"]]
    prio = tuple(cfg.get("priority") or DEFAULT_PRIORITY)

    def order(r):
        idx = prio.index(r["key"]) if r["key"] in prio else len(prio)
        return (idx, rank(r))

    alive.sort(key=order)
    dropped = [r["key"] for r in alive if r["key"] in excl]
    if dropped:
        log(f"[INFO] 按排除名单跳过 {len(dropped)} 个：{'、'.join(dropped)}")
    alive = [r for r in alive if r["key"] not in excl]

    keep, adult, dup = [], [], []
    seen_name = set()
    for r in alive:
        if len(keep) >= args.top:
            break
        r["categories"] = usable_categories(r, min(args.timeout, 8))
        if is_adult(r, adult_words):
            adult.append(r["name"])
            log(f"[INFO] 跳过成人向站点 {r['name']}")
            continue
        nn = norm_name(r["name"])
        if nn in seen_name:
            dup.append(r["name"])
            log(f"[INFO] 跳过重复站点 {r['name']}")
            continue
        seen_name.add(nn)
        keep.append(r)
        log(f"[INFO] 入选 {r['name']}：有内容的分类 {len(r['categories'])} 个 "
            f"{'、'.join(r['categories']) if r['categories'] else '（无，客户端会列全部分类）'}")
    log(f"[INFO] 存活 {len(alive)} / 待测 {len(results)}，入选 {len(keep)}")
    if not keep:
        log("[ERR ] 全军覆没，本轮不写文件（保留上次结果）")
        return 1

    now = datetime.now(CST)
    stamp = now.strftime("%Y-%m-%d %H:%M (CST)")
    note = (f"{stamp} 自动抓取+测活生成。判定：列表返回合法 JSON 且有数据、详情能解析出播放地址；"
            f"搜索只加分不淘汰。抓取源：固定池 {len(cfg.get('sites', []))} 个、"
            f"清单 {len(cfg.get('remoteLists', []))} 份、仓库 {len(cfg.get('repoLists', []))} 个，"
            f"去重后 {total_harvest} 个候选。"
            + (f"已按排除名单跳过 {len(dropped)} 个：{'、'.join(dropped)}。" if dropped else ""))

    std = {
        "name": "自动测活源",
        "note": note,
        "sites": [{"key": r["key"] or norm_key(r["api"]).split("/")[-2] or "cms",
                   "name": r["name"], "type": 1, "api": r["api"],
                   "searchable": 1 if r["search"] else 0, "ext": "",
                   "categories": r.get("categories") or []} for r in keep],
        "lives": [{"name": "公开直播源·IPv4（txt）", "type": 0,
                   "url": "https://live.zbds.top/tv/iptv4.txt"}],
        "parses": [],
    }
    (ROOT / "tvbox.json").write_text(json.dumps(std, ensure_ascii=False, indent=2), "utf-8")

    sections = [{"title": f"推荐 · {r['name']}", "site": std["sites"][i]["key"]}
                for i, r in enumerate(keep[:5])]
    desk = {
        "format": "tvbox-desktop/1",
        "name": "自动测活源（周更）",
        "note": note,
        "sites": [{"key": std["sites"][i]["key"], "name": r["name"], "type": "cms",
                   "api": r["api"], "searchable": 1 if r["search"] else 0}
                  for i, r in enumerate(keep)],
        "lives": [{"name": "公开直播源·IPv4（txt）", "type": 0,
                   "url": "https://live.zbds.top/tv/iptv4.txt"}],
        "tvboxDesktop": {"home": {"sections": sections}},
    }
    (ROOT / "tvbox-desktop.json").write_text(json.dumps(desk, ensure_ascii=False, indent=2), "utf-8")

    lines = [f"# TVBox 源测活报告 {stamp}", "",
             f"抓取候选 {total_harvest} ｜ 待测 {len(results)} ｜ 存活 {len(alive)} ｜ 入选 {len(keep)} ｜ 关键词 {keyword}", "",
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
    sys.exit(main())
