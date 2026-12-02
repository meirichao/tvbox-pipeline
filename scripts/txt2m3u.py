#!/usr/bin/env python3
"""把 iptv-api 的 result.txt 转成 m3u，同时输出状态文件。

result.txt 格式（TVBox 直播 txt）：
    分组名,#genre#
    频道名,http://...
"""
import argparse
import json
import os
import re
from datetime import datetime, timedelta, timezone

GENRE = '#genre#'
PROTOCOLS = ('http://', 'https://', 'rtmp://', 'rtsp://', 'rtp://', 'udp://', 'p3p://', 'rtp2http')
SKIP_GROUP = ('更新时间',)
SKIP_HOST = ('kwimgs.com', 'douyin.com')
TIME_LIKE = re.compile(r'^\d{4}-\d{1,2}-\d{1,2}')


def parse(src):
    groups, items, cur = [], [], None
    with open(src, encoding='utf-8-sig', errors='replace') as f:
        for raw in f:
            line = raw.strip().replace('\ufeff', '')
            if not line or line.startswith('#'):
                continue
            if line.endswith(GENRE):
                cur = line[: -len(GENRE)].strip().strip(',').strip()
                groups.append(cur)
                continue
            if ',' not in line:
                continue
            name, url = line.split(',', 1)
            name, url = name.strip(), url.strip()
            if not url.lower().startswith(PROTOCOLS):
                continue
            if any(h in url for h in SKIP_HOST):
                continue
            if url.lower().endswith('.mp4'):
                continue
            if any(k in (cur or '') for k in SKIP_GROUP) or TIME_LIKE.match(name):
                continue
            items.append((cur or '未分组', name, url))
    return groups, items


def safe(text):
    return re.sub(r'[",\r\n]', ' ', text).strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--src', required=True)
    ap.add_argument('--out-dir', default='live')
    a = ap.parse_args()

    groups, items = parse(a.src)
    os.makedirs(a.out_dir, exist_ok=True)

    lines = ['#EXTM3U']
    for group, name, url in items:
        lines.append(
            '#EXTINF:-1 tvg-name="%s" group-title="%s",%s' % (safe(name), safe(group), safe(name))
        )
        lines.append(url)
    with open(os.path.join(a.out_dir, 'result.m3u'), 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(lines) + '\n')

    txt_lines, last_group = [], None
    for group, name, url in items:
        if group != last_group:
            txt_lines.append('%s,#genre#' % group)
            last_group = group
        txt_lines.append('%s,%s' % (name, url))
    with open(os.path.join(a.out_dir, 'result.txt'), 'w', encoding='utf-8', newline='\n') as f:
        f.write('\n'.join(txt_lines) + '\n')

    tz = timezone(timedelta(hours=8))
    status = {
        'updated_at': datetime.now(tz).strftime('%Y-%m-%d %H:%M:%S'),
        'groups': len({g for g, _, _ in items}),
        'channels': len({n for _, n, _ in items}),
        'urls': len(items),
    }
    with open(os.path.join(a.out_dir, 'status.json'), 'w', encoding='utf-8') as f:
        json.dump(status, f, ensure_ascii=False, indent=2)
    print(json.dumps(status, ensure_ascii=False))


if __name__ == '__main__':
    main()
