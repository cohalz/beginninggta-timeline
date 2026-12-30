#!/usr/bin/env python3
"""
data-local/ フォルダ（git 管理外。scripts/fetch_data.py がスプレッドシートから取得する）の
CSV 群を読み込み、バリデーション・gzip+Base64圧縮を行って
public/index.html と public/sw.js（キャッシュバージョン自動更新）を生成します。

使い方:
  python3 scripts/fetch_data.py   # 先にデータを取得する
  python3 scripts/build.py
"""
import argparse
import base64
import csv
import glob
import gzip
import hashlib
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 実データの置き場（git 管理外）。data/ には列の定義（ヘッダーだけの CSV）しか置かない
DATA_DIR = os.path.join(ROOT, 'data-local')
EXTRA_DIR = os.path.join(ROOT, 'data', 'events_extra')
TEMPLATE_PATH = os.path.join(ROOT, 'src', 'template.html')
PUBLIC_DIR = os.path.join(ROOT, 'public')
REQUIRED_CSVS = ['members.csv', 'landmarks.csv', 'day_dates.csv', 'highlights.csv', 'events.csv']

# canonical は、共有リンク（?day=…&m=… のついた URL）を、検索エンジンがトップと同じページとして扱うための指定。
# 特定の人で絞り込んだ画面が、別のページとして検索に載らないようにする
PWA_HEAD_SNIPPET = """  <meta name="theme-color" content="#0b1120" />
  <meta name="mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-status-bar-style" content="black-translucent" />
  <meta name="apple-mobile-web-app-title" content="ビギニングラセフ" />
  <link rel="manifest" href="./manifest.json" />
  <link rel="icon" type="image/png" sizes="192x192" href="./icon-192.png" />
  <link rel="apple-touch-icon" href="./icon-192.png" />
  <link rel="canonical" href="https://beginninggta.cohalz.workers.dev/" />
  <meta property="og:title" content="ビギニングラセフ タイムラインマップ" />
  <meta property="og:description" content="非公式のファンメイドアプリです。全11日間の出来事を、地図とタイムラインで振り返れます。" />
  <meta property="og:type" content="website" />
  <meta property="og:url" content="https://beginninggta.cohalz.workers.dev/" />
  <meta property="og:image" content="https://beginninggta.cohalz.workers.dev/og-image.png" />
  <meta property="og:image:width" content="1200" />
  <meta property="og:image:height" content="630" />
  <meta name="twitter:card" content="summary_large_image" />
  <meta name="twitter:title" content="ビギニングラセフ タイムラインマップ" />
  <meta name="twitter:description" content="非公式のファンメイドアプリです。全11日間の出来事を、地図とタイムラインで振り返れます。" />
  <meta name="twitter:image" content="https://beginninggta.cohalz.workers.dev/og-image.png" />
"""


def read_csv_rows(path):
    with open(path, 'r', encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def is_excluded(row):
    """members.csv の excluded 列に印があるか（取得スクリプトは TRUE にそろえて書き出す）。"""
    return str(row.get('excluded') or '').strip().upper() == 'TRUE'


def safe_url(val):
    """リンクとして出してよい URL（http か https）だけを通す。"""
    s = str(val or '').strip()
    return s if re.match(r'^https?://\S+$', s) else ''


def parse_time_to_min(val):
    s = str(val or '').strip()
    if not s:
        return None
    if re.fullmatch(r'\d+', s):
        return int(s)
    m = re.match(r'^(\d{1,2}):(\d{2})(?::\d{2})?$', s)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    return None


def parse_length_to_min(val):
    """動画の長さ「5:41:23」を分にする（秒の端数は切り上げる）。読めなければ None。"""
    m = re.match(r'^(\d{1,2}):(\d{2}):(\d{2})$', str(val or '').strip())
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2)) + (1 if int(m.group(3)) else 0)


def build_streams(path, days_map):
    """
    動画ごとの [配信の開始, 終了]（分）を作る。配信していない時間に、帯や地図へ人を出さないために使う。
    - 出来事で使っている動画だけを持つ（除外した人の動画の ID などを配らない）
    - シートの開始時刻は「0:30」とも「24:30」とも書かれるので、出来事の時刻に近い方として読む
    - 出来事が配信の時刻の外にあれば、出来事まで広げる（時刻のずれへの備え）
    戻り値は (動画 ID → [開始, 終了], 出来事で使っている動画の数)。
    """
    # 動画ごとに、出来事の時刻と、そこから逆算した配信の開始時刻を集める
    seen = {}
    for events in days_map.values():
        for e in events:
            tmin, vid, sec = e[0], e[6], e[7]
            if vid:
                seen.setdefault(vid, []).append((tmin, tmin - sec / 60))
    streams = {}
    if not os.path.exists(path):
        return streams, len(seen)
    for r in read_csv_rows(path):
        vid = (r.get('video_id') or '').strip()
        start = parse_time_to_min(r.get('start'))
        length = parse_length_to_min(r.get('length'))
        if vid not in seen or start is None or length is None:
            continue
        times = sorted(t for t, _ in seen[vid])
        estimates = sorted(est for _, est in seen[vid])
        estimate = estimates[len(estimates) // 2]
        start = min((start, start + 24 * 60), key=lambda s: abs(s - estimate))
        streams[vid] = [min(start, times[0]), max(start + length, times[-1])]
    return streams, len(seen)


def main(argv=None):
    parser = argparse.ArgumentParser(description='data-local/ の CSV から public/index.html を生成します。')
    parser.add_argument('--data-dir', default=DATA_DIR, help='実データの CSV があるフォルダ（既定: data-local）')
    parser.add_argument('--public-dir', default=PUBLIC_DIR, help='index.html と sw.js の出力先（既定: public）')
    args = parser.parse_args(argv)
    data_dir = args.data_dir
    public_index = os.path.join(args.public_dir, 'index.html')
    public_sw = os.path.join(args.public_dir, 'sw.js')

    # 実データがなければ、空のサイトを作らずに止める
    missing = [n for n in REQUIRED_CSVS if not os.path.exists(os.path.join(data_dir, n))]
    if missing:
        sys.exit(
            f'[ERROR] {data_dir} に {", ".join(missing)} がありません。\n'
            '        先に `python3 scripts/fetch_data.py` でスプレッドシートのデータを取得してください。'
        )

    # 1. Load masters
    m_rows = read_csv_rows(os.path.join(data_dir, 'members.csv'))
    members = []
    excluded_idx = set()
    mem_id_to_idx = {}
    mem_name_to_idx = {}
    for idx, r in enumerate(m_rows):
        mid = r['id'].strip()
        mname = r['name'].strip()
        members.append([
            mid,
            mname,
            r.get('player', '').strip(),
            r.get('role', '').strip(),
            r.get('color', '#94a3b8').strip(),
            r.get('channel_name', '').strip(),
            r.get('org', '').strip(),
            r.get('platform', '').strip(),
            # ここから下は、本人の視点の出来事を載せない人のための項目（印・理由・ガイドラインの URL）
            1 if is_excluded(r) else 0,
            (r.get('exclusion_reason') or '').strip(),
            safe_url(r.get('guideline_url')),
        ])
        if is_excluded(r):
            excluded_idx.add(idx)
        mem_id_to_idx[mid] = idx
        mem_name_to_idx[mname] = idx
        mem_name_to_idx[re.sub(r'\s+', '', mname)] = idx

    l_rows = read_csv_rows(os.path.join(data_dir, 'landmarks.csv'))
    landmarks = []
    lm_id_to_idx = {}
    lm_name_to_idx = {}
    for idx, r in enumerate(l_rows):
        lid = r['id'].strip()
        lname = r['name'].strip()
        landmarks.append([
            lid,
            lname,
            r.get('postal', '-').strip(),
            int(float(r['x'])),
            int(float(r['y'])),
            r.get('category', 'other').strip(),
            r.get('note', '').strip(),
        ])
        lm_id_to_idx[lid] = idx
        lm_name_to_idx[lname] = idx
        lm_name_to_idx[re.sub(r'\s+', '', lname)] = idx

    dt_rows = read_csv_rows(os.path.join(data_dir, 'day_dates.csv'))
    day_dates = {str(int(r['day'])): r['date'].strip() for r in dt_rows if str(r.get('day', '')).strip()}

    h_rows = read_csv_rows(os.path.join(data_dir, 'highlights.csv'))
    highlights = []
    for r in h_rows:
        if not str(r.get('day', '')).strip():
            continue
        highlights.append([
            int(r['day']),
            r['time'].strip(),
            r['label'].strip(),
            r['landmark_id'].strip(),
            int(r.get('tier') or 2),
        ])

    # 2. Load events.csv + any CSV dropped into data/events_extra/
    event_files = [os.path.join(data_dir, 'events.csv')]
    if os.path.isdir(EXTRA_DIR):
        event_files.extend(sorted(glob.glob(os.path.join(EXTRA_DIR, '*.csv'))))

    days_map = {str(int(d)): [] for d in sorted(day_dates.keys(), key=int)}
    excluded_events = 0
    seen_exact = set()
    warnings = []
    extra_added = 0

    for f_idx, fpath in enumerate(event_files):
        is_extra = f_idx > 0
        for row_num, r in enumerate(read_csv_rows(fpath), start=2):
            day_raw = str(r.get('day', '')).strip()
            if not day_raw:
                continue
            day_key = str(int(day_raw))
            tmin = parse_time_to_min(r.get('time'))
            if tmin is None:
                warnings.append(f'{os.path.basename(fpath)}:{row_num}: invalid time {r.get("time")!r}')
                continue

            mid_raw = (r.get('member_id') or '').strip()
            mname_raw = (r.get('member_name') or '').strip()
            midx = mem_id_to_idx.get(mid_raw)
            if midx is None and mname_raw:
                midx = mem_name_to_idx.get(mname_raw) or mem_name_to_idx.get(re.sub(r'\s+', '', mname_raw))
            if midx is None:
                # ログは公開されることがあるので、シートに書かれた名前や ID は出さず、行の位置だけを示す
                warnings.append(f'{os.path.basename(fpath)}:{row_num}: unknown member (members にない人の行)')
                continue
            if midx in excluded_idx:
                # 除外の印がある人の視点の出来事は載せない（取得の段階でも外しているが、念のため）
                excluded_events += 1
                continue

            lid_raw = (r.get('landmark_id') or r.get('landmark') or '').strip()
            lidx = lm_id_to_idx.get(lid_raw)
            if lidx is None:
                lidx = lm_name_to_idx.get(lid_raw) or lm_name_to_idx.get(re.sub(r'\s+', '', lid_raw))
            if lidx is None:
                lidx = lm_id_to_idx.get('highway', 0)
                warnings.append(f'{os.path.basename(fpath)}:{row_num}: unknown landmark {lid_raw!r} -> fallback highway')

            title = (r.get('title') or '').strip()
            desc = (r.get('desc') or '').strip()
            with_m = (r.get('with_members') or '').strip()
            vid = (r.get('yt_vid') or '').strip()
            sec_raw = str(r.get('yt_sec') or '0').strip()
            sec = int(float(sec_raw)) if sec_raw else 0

            dedup_key = (day_key, tmin, midx, lidx, title)
            if is_extra:
                # Skip near-duplicate within +-2 min on same member & landmark
                if dedup_key in seen_exact:
                    continue
                extra_added += 1
            seen_exact.add(dedup_key)

            days_map.setdefault(day_key, []).append([tmin, midx, lidx, title, desc, with_m, vid, sec])

    # Sort each day's events chronologically
    total_events = 0
    for dk in days_map:
        days_map[dk].sort(key=lambda e: (e[0], e[1], e[7]))
        total_events += len(days_map[dk])

    # データが空のまま公開しない（ヘッダーだけの CSV を読んだ場合など）
    empty = [name for name, n in (('events', total_events), ('members', len(members)), ('landmarks', len(landmarks))) if n == 0]
    if empty:
        sys.exit(f'[ERROR] {", ".join(empty)} が0件です。{data_dir} の CSV を確かめてください。ビルドを中止しました。')

    if warnings:
        print(f'[WARN] {len(warnings)} row warnings (showing first 10):')
        for w in warnings[:10]:
            print('  -', w)

    # 配信の時刻（動画ごとの開始と終了）。CSV がなければ空で、アプリが出来事の時刻から見積もる
    streams, video_count = build_streams(os.path.join(data_dir, 'streams.csv'), days_map)

    # 3. Compress JSON -> gzip + base64
    payload = {
        'm': members,
        'l': landmarks,
        'h': highlights,
        'dt': day_dates,
        'd': days_map,
        's': streams,
    }
    raw_json = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    b64_data = base64.b64encode(gzip.compress(raw_json, compresslevel=9)).decode('ascii')
    build_hash = hashlib.sha256(b64_data.encode('ascii')).hexdigest()[:8]

    # 4. Inject into src/template.html -> public/index.html
    with open(TEMPLATE_PATH, 'r', encoding='utf-8') as f:
        tpl = f.read()

    assert '__EMBEDDED_DATA_B64__' in tpl, 'Placeholder __EMBEDDED_DATA_B64__ missing in src/template.html'
    hydrated = tpl.replace('__EMBEDDED_DATA_B64__', b64_data, 1)
    pwa_html = hydrated.replace('  <style id="tailwind-built">', PWA_HEAD_SNIPPET + '  <style id="tailwind-built">', 1)

    with open(public_index, 'w', encoding='utf-8') as f:
        f.write(pwa_html)

    # 5. Auto-bump public/sw.js cache version using build hash
    if os.path.exists(public_sw):
        with open(public_sw, 'r', encoding='utf-8') as f:
            sw_txt = f.read()
        sw_new = re.sub(r"CACHE_NAME\s*=\s*'[^']+'", f"CACHE_NAME = 'br-timeline-{build_hash}'", sw_txt)
        with open(public_sw, 'w', encoding='utf-8') as f:
            f.write(sw_new)

    print(f'[OK] Built public/index.html ({len(pwa_html):,} chars)')
    print(f'     Events: {total_events:,} (extra merged: {extra_added}), Members: {len(members)}, Landmarks: {len(landmarks)}, Highlights: {len(highlights)}')
    print(f'     Stream times: {len(streams)} of {video_count} videos')
    print(f'     SW cache version: br-timeline-{build_hash}')
    if excluded_idx:
        # ログは公開されることがあるので、除外した人の名前は出さず、人数だけを出す
        print(f'     Excluded members: {len(excluded_idx)}, their own events skipped here: {excluded_events}')


if __name__ == '__main__':
    main()
