#!/usr/bin/env python3
"""
data-local/events.csv（scripts/fetch_data.py で取得したもの）から「同一配信内の20分以上の空白ギャップ」と
「他者ログの共演記載があるのに本人行が抜けている箇所」を突き合わせ、
優先度順に並べた gap_targets.csv を出力します。

使い方:
  python3 scripts/find_gaps.py [出力先CSVパス]
"""
import csv
import os
import re
import sys
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 実データの置き場（git 管理外）。data/ には列の定義（ヘッダーだけの CSV）しか置かない
DATA_DIR = os.path.join(ROOT, 'data-local')


def parse_time_to_min(val):
    s = str(val or '').strip()
    if re.fullmatch(r'\d+', s):
        return int(s)
    m = re.match(r'^(\d{1,2}):(\d{2})', s)
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def fmt_min(mins):
    mins = int(round(mins))
    return f'{mins // 60:02d}:{mins % 60:02d}'


def main():
    out_path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, 'gap_targets.csv')

    missing = [n for n in ('members.csv', 'events.csv') if not os.path.exists(os.path.join(DATA_DIR, n))]
    if missing:
        sys.exit(
            f'[ERROR] {DATA_DIR} に {", ".join(missing)} がありません。\n'
            '        先に `python3 scripts/fetch_data.py` でスプレッドシートのデータを取得してください。'
        )

    members = {}
    name_to_id = {}
    with open(os.path.join(DATA_DIR, 'members.csv'), 'r', encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            mid = r['id'].strip()
            nm = r['name'].strip()
            members[mid] = r
            name_to_id[nm] = mid
            name_to_id[re.sub(r'\s+', '', nm)] = mid

    events = []
    day_mem_evs = defaultdict(list)
    by_day_mem_vid = defaultdict(list)
    with open(os.path.join(DATA_DIR, 'events.csv'), 'r', encoding='utf-8-sig', newline='') as f:
        for r in csv.DictReader(f):
            day = int(r['day'])
            tmin = parse_time_to_min(r['time'])
            if tmin is None:
                continue
            mid = r['member_id'].strip()
            rec = {
                'day': day,
                'tmin': tmin,
                'mid': mid,
                'lid': r['landmark_id'].strip(),
                'title': r['title'].strip(),
                'with_members': r['with_members'].strip(),
                'vid': r['yt_vid'].strip(),
                'sec': int(float(r['yt_sec'] or 0)),
            }
            events.append(rec)
            day_mem_evs[(day, mid)].append(rec)
            if rec['vid']:
                by_day_mem_vid[(day, mid, rec['vid'])].append(rec)

    # Co-appearance hints from other members
    co_hints = defaultdict(list)  # (day, target_mid) -> [(tmin, src_name, lid, title)]
    for ev in events:
        if not ev['with_members']:
            continue
        src_name = members.get(ev['mid'], {}).get('name', ev['mid'])
        for raw_nm in re.split(r'[,、]', ev['with_members']):
            nm = raw_nm.strip()
            if not nm:
                continue
            t_mid = name_to_id.get(nm) or name_to_id.get(re.sub(r'\s+', '', nm))
            if not t_mid or t_mid == ev['mid']:
                continue
            co_hints[(ev['day'], t_mid)].append((ev['tmin'], src_name, ev['lid'], ev['title']))

    # Find same-VOD gaps >= 20 min and attach co-appearance hints inside the gap
    rows = []
    for (day, mid, vid), evs in by_day_mem_vid.items():
        evs.sort(key=lambda x: (x['tmin'], x['sec']))
        hints_pool = co_hints.get((day, mid), [])
        for a, b in zip(evs, evs[1:]):
            dt = b['tmin'] - a['tmin']
            if dt < 20:
                continue
            inside = [h for h in hints_pool if a['tmin'] < h[0] < b['tmin']]
            inside.sort(key=lambda x: x[0])
            # Deduplicate hints within 3 min from same source
            dedup_hints = []
            for h in inside:
                if not dedup_hints or abs(h[0] - dedup_hints[-1][0]) >= 3 or h[1] != dedup_hints[-1][1]:
                    dedup_hints.append(h)

            hint_count = len(dedup_hints)
            if dt >= 60:
                tier = 'P1_60m+'
                score = 1000 + dt + hint_count * 25
            elif hint_count >= 2:
                tier = 'P1_co2+'
                score = 800 + dt + hint_count * 25
            elif hint_count == 1:
                tier = 'P2_co1'
                score = 400 + dt
            elif dt >= 30:
                tier = 'P2_30m+'
                score = 300 + dt
            else:
                tier = 'P3_20m+'
                score = 100 + dt

            hint_str = ' | '.join(f'{fmt_min(h[0])} [{h[2]}] {h[1]}: {h[3]}' for h in dedup_hints[:6])
            mem = members.get(mid, {})
            rows.append({
                'priority_score': score,
                'priority_tier': tier,
                'day': day,
                'member_id': mid,
                'member_name': mem.get('name', mid),
                'player': mem.get('player', ''),
                'yt_vid': vid,
                'gap_start_time': fmt_min(a['tmin']),
                'gap_end_time': fmt_min(b['tmin']),
                'gap_min': dt,
                'prev_sec': a['sec'],
                'next_sec': b['sec'],
                'prev_lm': a['lid'],
                'prev_title': a['title'],
                'next_lm': b['lid'],
                'next_title': b['title'],
                'co_hint_count': hint_count,
                'co_hints': hint_str,
            })

    rows.sort(key=lambda r: (-r['priority_score'], r['day'], r['member_id'], r['prev_sec']))

    fieldnames = [
        'priority_score', 'priority_tier', 'day', 'member_id', 'member_name', 'player',
        'yt_vid', 'gap_start_time', 'gap_end_time', 'gap_min', 'prev_sec', 'next_sec',
        'prev_lm', 'prev_title', 'next_lm', 'next_title', 'co_hint_count', 'co_hints',
    ]
    with open(out_path, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)

    print(f'[OK] Wrote {len(rows):,} prioritized gap targets -> {out_path}')


if __name__ == '__main__':
    main()
