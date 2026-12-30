#!/usr/bin/env python3
"""
Google スプレッドシートからマスターデータを取得し、検証してから
data-local/（git 管理外）に CSV として書き出します。

使い方:
  python3 scripts/fetch_data.py
  python3 scripts/fetch_data.py --out-dir /tmp/sheet-check   # data-local/ を書き換えずに確かめる

必要な設定（環境変数。ローカルではリポジトリ直下の .env に書ける）:
  SHEET_ID  スプレッドシートの ID

Google の認証は、標準の探し方（Application Default Credentials）に任せます。鍵は使いません。
  GitHub Actions  google-github-actions/auth が OIDC で用意する認証情報
  ローカル        docs/development.md の「6. ローカルで認証する」で作る認証情報
                  （~/.config/gcloud-beginninggta/ に置かれ、あれば自動で使う）
別の場所の認証情報を使うときだけ、GOOGLE_APPLICATION_CREDENTIALS にそのパスを書きます。

書き出す CSV の列は data/*.csv（ヘッダーだけ）で決め、
シートのどのタブ・どの列から作るかは data/sheets.json に書きます。
"""
import argparse
import csv
import json
import os
import re
import sys
import unicodedata
import warnings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEMA_DIR = os.path.join(ROOT, 'data')          # 列の定義（ヘッダーだけの CSV）とタブの対応
LOCAL_DATA_DIR = os.path.join(ROOT, 'data-local')  # 取得した実データの置き場（git 管理外）
SHEETS_CONFIG_PATH = os.path.join(SCHEMA_DIR, 'sheets.json')
ENV_PATH = os.path.join(ROOT, '.env')
# ローカル用の認証情報の置き場（docs/development.md の「6. ローカルで認証する」で作る）。
# ふだんの gcloud のログイン（~/.config/gcloud/）とは分けてある
LOCAL_CREDENTIALS_PATH = os.path.join('~', '.config', 'gcloud-beginninggta', 'application_default_credentials.json')

TABLES = ['members', 'landmarks', 'day_dates', 'highlights', 'events', 'streams']
DAY_COLUMN = 'day'
EXCLUDED_MARK = 'TRUE'  # members の excluded 列を、この値にそろえて書き出す
SHEETS_API_BASE = 'https://sheets.googleapis.com'
SCOPES = ['https://www.googleapis.com/auth/spreadsheets.readonly']
REQUEST_TIMEOUT_SEC = 120


class FetchError(Exception):
    """取得・検証で見つかった問題。messages に1件ずつ入れる。"""

    def __init__(self, messages):
        if isinstance(messages, str):
            messages = [messages]
        self.messages = list(messages)
        super().__init__('\n'.join(self.messages))


# ---------------------------------------------------------------------------
# 設定の読み込み
# ---------------------------------------------------------------------------

def load_env_file(path, environ=None):
    """KEY=VALUE 形式の .env を読み、まだ設定されていない環境変数だけを埋める。"""
    environ = os.environ if environ is None else environ
    if not os.path.exists(path):
        return
    with open(path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            key, value = line.split('=', 1)
            key = key.strip()
            if key.startswith('export '):
                key = key[len('export '):].strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in '"\'':
                value = value[1:-1]
            if key and key not in environ:
                environ[key] = value


def load_schema(schema_dir=SCHEMA_DIR):
    """data/<表>.csv の1行目を、その表の列の定義として読む。"""
    schema = {}
    for table in TABLES:
        path = os.path.join(schema_dir, f'{table}.csv')
        with open(path, 'r', encoding='utf-8-sig', newline='') as f:
            header = next(csv.reader(f), None)
        if not header:
            raise FetchError(f'{path} に列の定義（ヘッダー行）がありません。')
        schema[table] = [h.strip() for h in header]
    return schema


def load_sheets_config(path=SHEETS_CONFIG_PATH):
    """
    表ごとに、スプレッドシートのどのタブ・どの列から作るかの対応を読む。
      tab      タブ名。「Day*」のように * を入れると、日ごとに分かれたタブをまとめて読む
      columns  列名がシートと違うものだけ書く（data/<表>.csv の列名 → シートの列名）
      optional シートになくてもよい列（空欄として扱う）
      unique   true なら、同じ内容の行を1つにまとめる
    タブ名だけを文字列で書いてもよい。
    """
    with open(path, 'r', encoding='utf-8') as f:
        raw = json.load(f)
    config = {}
    missing = []
    for table in TABLES:
        entry = raw.get(table)
        if isinstance(entry, str):
            entry = {'tab': entry}
        if not isinstance(entry, dict) or not str(entry.get('tab', '')).strip():
            missing.append(table)
            continue
        config[table] = {
            'tab': str(entry['tab']),
            'columns': dict(entry.get('columns') or {}),
            'optional': list(entry.get('optional') or []),
            'unique': bool(entry.get('unique')),
        }
    if missing:
        raise FetchError(f'{path} に {", ".join(missing)} のタブ名がありません。')
    return config


# ---------------------------------------------------------------------------
# タブ名の照合
# ---------------------------------------------------------------------------

def normalize_title(title):
    """全角・半角、大文字・小文字、空白の違いを無視して比べるための形にする。"""
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', str(title))).casefold()


def resolve_tabs(spec, tab_titles):
    """
    タブの指定に合うタブを返す。戻り値は [(タブ名, 日の番号 or None), ...]。
    指定に「*」があれば日ごとのタブとして扱い、「*」に当たる数字を日の番号にする。
    """
    if '*' in spec:
        if spec.count('*') != 1:
            raise FetchError(f'タブの指定 {spec!r} に「*」が2つ以上あります。「*」は1つだけ使えます。')
        head, tail = normalize_title(spec).split('*')
        pattern = re.compile(re.escape(head) + r'(\d+)' + re.escape(tail))
        matched = []
        for title in tab_titles:
            m = pattern.fullmatch(normalize_title(title))
            if m:
                matched.append((title, int(m.group(1))))
        matched.sort(key=lambda x: x[1])
        days = [d for _, d in matched]
        dup = sorted({d for d in days if days.count(d) > 1})
        if dup:
            names = [t for t, d in matched if d in dup]
            raise FetchError(f'同じ日の番号に当たるタブが複数あります: {", ".join(names)}')
        return matched
    target = normalize_title(spec)
    return [(title, None) for title in tab_titles if normalize_title(title) == target][:1]


# ---------------------------------------------------------------------------
# 値を整える・形を確かめる
# ---------------------------------------------------------------------------
# スプレッドシートから届くのは「画面に表示されている文字列」なので、セルの表示形式によって
# 「18:04:00」「1,015」のような形になる。ビルドが読める形にそろえ、そろわないものは止める。

def clean_time(value):
    """「18:04:00」→「18:04」。秒は使わないので落とす。"""
    m = re.fullmatch(r'(\d{1,2}):(\d{2})(?::\d{2})?', value.strip())
    return f'{m.group(1)}:{m.group(2)}' if m else value.strip()


def clean_integer(value):
    """「1,015」→「1015」。桁区切りを外す。"""
    return value.strip().replace(',', '')


def clean_video_id(value):
    """YouTube の URL なら動画 ID だけを取り出す。ID がそのまま入っていればそのまま返す。"""
    m = re.search(r'(?:[?&]v=|youtu\.be/|/live/|/embed/|/shorts/)([\w-]{11})', value)
    return m.group(1) if m else value.strip()


def clean_blank_mark(value):
    """「-」「なし」と書かれた欄は、空欄として扱う。"""
    return '' if value.strip() in ('-', 'ー', '－', 'なし') else value


def clean_flag(value):
    """チェックボックスや「○」などの印を、TRUE か空欄にそろえる。"""
    v = unicodedata.normalize('NFKC', value).strip().casefold()
    if v in ('true', '1', 'yes', 'y', '○', '〇', '◯', '✓', '✔', '除外', '対象'):
        return EXCLUDED_MARK
    if v in ('', 'false', '0', 'no', 'n', '-', '×'):
        return ''
    return value.strip()  # 読めない印はそのまま返し、形の確認で止める


# (表, 列) → 整える関数
CLEANERS = {
    ('members', 'excluded'): clean_flag,
    ('events', 'day'): clean_integer,
    ('events', 'time'): clean_time,
    ('events', 'yt_sec'): clean_integer,
    ('events', 'yt_vid'): clean_video_id,
    ('events', 'with_members'): clean_blank_mark,
    ('highlights', 'day'): clean_integer,
    ('highlights', 'time'): clean_time,
    ('day_dates', 'day'): clean_integer,
    ('landmarks', 'x'): clean_integer,
    ('landmarks', 'y'): clean_integer,
    ('streams', 'video_id'): clean_video_id,
    ('streams', 'start'): clean_time,
}

# (表, 列) → (整えたあとの形, 空欄を許すか, 人に伝える説明)。
# ここにない列は形を確かめない。満たさないとビルドが落ちるか、行が黙って消える列だけを挙げている
FORMATS = {
    ('members', 'id'): (r'\S+', False, 'メンバー ID'),
    ('members', 'excluded'): (EXCLUDED_MARK, True, '除外の印（チェックか TRUE。除外しないなら空欄）'),
    ('members', 'guideline_url'): (r'https?://\S+', True, 'http か https で始まる URL'),
    ('landmarks', 'id'): (r'\S+', False, '拠点 ID'),
    ('landmarks', 'x'): (r'-?\d+(\.\d+)?', False, '数値'),
    ('landmarks', 'y'): (r'-?\d+(\.\d+)?', False, '数値'),
    ('day_dates', 'day'): (r'\d+', False, '日の番号'),
    ('day_dates', 'date'): (r'\d{4}-\d{2}-\d{2}', False, '日付（例 2026-06-17）'),
    ('highlights', 'day'): (r'\d+', False, '日の番号'),
    ('highlights', 'time'): (r'\d{1,2}:\d{2}', False, '時刻（例 18:04）'),
    ('highlights', 'tier'): (r'\d+', True, '重要度の数字'),
    ('events', 'day'): (r'\d+', False, '日の番号'),
    ('events', 'time'): (r'\d{1,2}:\d{2}', False, '時刻（例 18:04）'),
    ('events', 'yt_sec'): (r'\d+', True, '秒数の整数'),
    ('events', 'yt_vid'): (r'[\w-]{11}', True, 'YouTube の動画 ID か URL'),
}

MAX_ERRORS_PER_TABLE = 10


# ---------------------------------------------------------------------------
# タブの中身 → 表の行
# ---------------------------------------------------------------------------

def rows_from_tab(values, columns, tab_title, tab_day=None, table=None, aliases=None, optional=()):
    """
    タブのセルの値（1行目がヘッダー）を、columns の順に並べた行にする。
    aliases は「columns の列名 → シートの列名」の対応（名前が違う列だけ）。
    table を渡すと、その表の決まりで値を整え、形を確かめる。
    見つけた問題は例外にせず、(行のリスト, 問題のリスト) で返す。
    """
    aliases = aliases or {}
    errors = []
    if not values:
        return [], errors

    header = [str(h).strip() for h in values[0]]
    col_index = {}
    for i, name in enumerate(header):
        if name and name not in col_index:
            col_index[name] = i

    def source(column):
        return aliases.get(column, column)

    def missing_ok(column):
        # 日ごとのタブでは、day 列がなくてもタブ名から補える
        return column in optional or (column == DAY_COLUMN and tab_day is not None)

    missing = [source(c) for c in columns if source(c) not in col_index and not missing_ok(c)]
    if missing:
        errors.append(
            f'タブ「{tab_title}」に列 {", ".join(missing)} がありません。'
            f'1行目にある列: {", ".join(h for h in header if h) or "（なし）"}'
        )
        return [], errors

    # チェックボックスの列は、表の下の空の行にも「オフ（FALSE）」の値が入る。
    # オフのチェックボックスしかない行は、空行として扱う
    flag_cells = {
        col_index[source(c)] for c in columns
        if CLEANERS.get((table, c)) is clean_flag and source(c) in col_index
    }

    rows = []
    for row_num, raw in enumerate(values[1:], start=2):
        cells = ['' if v is None else str(v) for v in raw]
        if not any(c.strip() and not (i in flag_cells and clean_flag(c) == '') for i, c in enumerate(cells)):
            continue  # 空行は飛ばす
        row = []
        for c in columns:
            i = col_index.get(source(c))
            value = cells[i] if i is not None and i < len(cells) else ''
            cleaner = CLEANERS.get((table, c))
            row.append(cleaner(value) if cleaner else value)

        if tab_day is not None and DAY_COLUMN in columns:
            day_pos = columns.index(DAY_COLUMN)
            day_raw = row[day_pos].strip()
            if not day_raw:
                row[day_pos] = str(tab_day)
            elif not re.fullmatch(r'\d+', day_raw) or int(day_raw) != tab_day:
                errors.append(
                    f'タブ「{tab_title}」の {row_num} 行目: day 列が {day_raw!r} で、'
                    f'タブの日（{tab_day}）と合いません。'
                )

        for pos, c in enumerate(columns):
            rule = FORMATS.get((table, c))
            if not rule:
                continue
            pattern, allow_empty, label = rule
            value = row[pos].strip()
            if (not value and allow_empty) or re.fullmatch(pattern, value):
                continue
            shown = f'{value!r}' if value else '空欄'
            errors.append(
                f'タブ「{tab_title}」の {row_num} 行目: 列 {source(c)} が {shown} です。'
                f'{label}を入れてください。'
            )
        rows.append(row)
    return rows, errors


def apply_exclusions(tables, schema):
    """
    members で除外の印が付いた人の「本人の視点の出来事」を、events から外す。
    ほかの人の出来事に共演者として出てくる分は残す（本人の視点の記録がない人と同じ扱い）。
    戻り値は (経過メモ, 問題)。
    経過メモと問題は、公開されることがあるログに出る。除外した人の名前や ID は書かず、人数・行数・位置だけを書く。
    """
    m_cols, e_cols = schema['members'], schema['events']
    if 'excluded' not in m_cols or 'member_id' not in e_cols:
        return [], []
    notes, errors = [], []
    id_pos, flag_pos = m_cols.index('id'), m_cols.index('excluded')
    reason_pos = m_cols.index('exclusion_reason') if 'exclusion_reason' in m_cols else None
    excluded = set()
    for order, row in enumerate(tables['members'], start=1):
        if row[flag_pos] != EXCLUDED_MARK:
            continue
        excluded.add(row[id_pos])
        # アプリで「なぜ載っていないか」を説明できるよう、理由を必ず書いてもらう
        if reason_pos is not None and not row[reason_pos].strip():
            errors.append(
                f'members の {order} 人目（空行を除いて上から数えた順）は除外の印がありますが、'
                f'exclusion_reason が空欄です。理由を書いてください。'
            )
    if not excluded:
        return notes, errors
    member_pos = e_cols.index('member_id')
    kept = [row for row in tables['events'] if row[member_pos] not in excluded]
    dropped = len(tables['events']) - len(kept)
    tables['events'] = kept
    notes.append(f'除外: {len(excluded):,} 名の本人の視点の出来事 {dropped:,} 行を外しました')

    # 配信の時刻も、本人の視点の記録なので外す（除外した人の動画の ID を配らない）
    s_cols = schema.get('streams') or []
    if 'streams' in tables and 'member_id' in s_cols:
        s_member_pos = s_cols.index('member_id')
        kept_streams = [row for row in tables['streams'] if row[s_member_pos] not in excluded]
        dropped_streams = len(tables['streams']) - len(kept_streams)
        tables['streams'] = kept_streams
        if dropped_streams:
            notes.append(f'除外: 配信の時刻（streams）から、除外した人の {dropped_streams:,} 行を外しました')
    return notes, errors


# streams の行を使う条件（列 → 整えたあとの形）
STREAM_USABLE = {
    'video_id': r'[\w-]{11}',
    'start': r'\d{1,2}:\d{2}',
    'length': r'\d{1,2}:\d{2}:\d{2}',
}


def keep_usable_streams(tables, schema):
    """
    streams（配信ごとの開始時刻と長さ）は、動画の ID・開始時刻・長さがそろう行だけを残す。
    YouTube 以外の配信など、欄が埋まらない行があるので、そろわない行は止めずに外す。
    外した動画は、アプリが出来事の時刻から配信の範囲を見積もる。戻り値は経過メモ。
    """
    columns = schema.get('streams') or []
    if 'streams' not in tables or not set(STREAM_USABLE) <= set(columns):
        return []
    pos = {c: columns.index(c) for c in STREAM_USABLE}
    kept = [
        row for row in tables['streams']
        if all(re.fullmatch(pattern, row[pos[c]].strip()) for c, pattern in STREAM_USABLE.items())
    ]
    dropped = len(tables['streams']) - len(kept)
    tables['streams'] = kept
    return [f'streams: 動画の ID・開始時刻・長さがそろわない {dropped:,} 行を外しました'] if dropped else []


def check_table(table, columns, rows):
    """表をまたいで見ないと分からない問題（ID の重複、同じ日に日付が2つ）を返す。"""
    errors = []
    if table in ('members', 'landmarks') and 'id' in columns:
        pos = columns.index('id')
        seen = set()
        dup = []
        for row in rows:
            if row[pos] in seen and row[pos] not in dup:
                dup.append(row[pos])
            seen.add(row[pos])
        if dup:
            errors.append(f'{table} の ID が重複しています: {", ".join(dup)}')
    if table == 'day_dates' and {'day', 'date'} <= set(columns):
        day_pos, date_pos = columns.index('day'), columns.index('date')
        dates = {}
        for row in rows:
            dates.setdefault(row[day_pos], []).append(row[date_pos])
        for day, values in dates.items():
            if len(set(values)) > 1:
                errors.append(f'Day {day} の日付が1つに決まりません: {", ".join(sorted(set(values)))}')
    return errors


def build_tables(schema, config, tab_titles, get_values):
    """
    全部の表を組み立てる。get_values(タブ名のリスト) は {タブ名: セルの値} を返す関数。
    戻り値は ({表: 行のリスト}, 経過メモのリスト)。問題があればまとめて FetchError にする。
    """
    errors = []
    notes = []
    plan = {}
    for table in TABLES:
        spec = config[table]['tab']
        try:
            tabs = resolve_tabs(spec, tab_titles)
        except FetchError as e:
            errors.extend(e.messages)
            continue
        if not tabs:
            errors.append(
                f'{table} に当たるタブ「{spec}」が見つかりません。'
                f'スプレッドシートにあるタブ: {", ".join(tab_titles) or "（なし）"}。'
                f'タブ名が違うときは data/sheets.json を直してください。'
            )
            continue
        plan[table] = tabs
    if errors:
        raise FetchError(errors)

    # 同じタブを複数の表が使うことがある（Day のタブから events と day_dates を作る）
    wanted = list(dict.fromkeys(title for tabs in plan.values() for title, _ in tabs))
    values_by_tab = get_values(wanted)

    tables = {}
    for table in TABLES:
        columns = schema[table]
        entry = config[table]
        rows = []
        table_errors = []
        for title, tab_day in plan[table]:
            tab_rows, tab_errors = rows_from_tab(
                values_by_tab.get(title) or [], columns, title, tab_day,
                table=table, aliases=entry['columns'], optional=entry['optional'],
            )
            table_errors.extend(tab_errors)
            rows.extend(tab_rows)
        if entry['unique']:
            rows = [list(r) for r in dict.fromkeys(tuple(r) for r in rows)]
        if not table_errors:
            table_errors.extend(check_table(table, columns, rows))
        # 列の不足などを報告済みの表では、「0行」の報告を重ねない
        if not table_errors and not rows:
            table_errors.append(f'{table} のデータが1行もありません（タブ: {", ".join(t for t, _ in plan[table])}）。')
        if len(table_errors) > MAX_ERRORS_PER_TABLE:
            rest = len(table_errors) - MAX_ERRORS_PER_TABLE
            table_errors = table_errors[:MAX_ERRORS_PER_TABLE] + [f'{table}: ほかに {rest:,} 件の問題があります。']
        errors.extend(table_errors)

        tab_names = [t for t, _ in plan[table]]
        source = tab_names[0] if len(tab_names) == 1 else f'{tab_names[0]}〜{tab_names[-1]}（{len(tab_names)} タブ）'
        notes.append(f'{table} ← タブ「{source}」 {len(rows):,} 行')
        tables[table] = rows
    if errors:
        raise FetchError(errors)

    exclusion_notes, exclusion_errors = apply_exclusions(tables, schema)
    if exclusion_errors:
        raise FetchError(exclusion_errors)
    notes.extend(exclusion_notes)
    notes.extend(keep_usable_streams(tables, schema))
    return tables, notes


# ---------------------------------------------------------------------------
# 書き出し
# ---------------------------------------------------------------------------

def count_csv_rows(path):
    """いまある CSV のデータ行数。ファイルがなければ None。"""
    if not os.path.exists(path):
        return None
    with open(path, 'r', encoding='utf-8-sig', newline='') as f:
        return max(sum(1 for _ in csv.reader(f)) - 1, 0)


def write_tables(tables, schema, out_dir=LOCAL_DATA_DIR):
    """表を CSV に書き出し、(表, 前回の行数, 今回の行数) のリストを返す。"""
    os.makedirs(out_dir, exist_ok=True)
    summary = []
    for table in TABLES:
        path = os.path.join(out_dir, f'{table}.csv')
        before = count_csv_rows(path)
        tmp_path = path + '.tmp'
        with open(tmp_path, 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(schema[table])
            w.writerows(tables[table])
        os.replace(tmp_path, path)
        summary.append((table, before, len(tables[table])))
    return summary


# ---------------------------------------------------------------------------
# Google Sheets API
# ---------------------------------------------------------------------------

def quote_tab(title):
    """
    タブ名を範囲の指定にする。「Day1」のようにセル番地（DAY 列の1行目）とも読める
    名前があるので、必ず引用符で囲んでタブ名として扱わせる。
    """
    return "'" + str(title).replace("'", "''") + "'"


class SheetsClient:
    """Sheets API v4 を読むだけの最小限のクライアント。get_json(url, params) を差し替えられる。"""

    def __init__(self, get_json, spreadsheet_id, api_base=SHEETS_API_BASE):
        self._get_json = get_json
        self._base = f'{api_base.rstrip("/")}/v4/spreadsheets/{spreadsheet_id}'

    def list_tabs(self):
        data = self._get_json(self._base, [('fields', 'sheets.properties(title,sheetType)')])
        titles = []
        for sheet in data.get('sheets', []):
            props = sheet.get('properties', {})
            if props.get('sheetType', 'GRID') == 'GRID':
                titles.append(props.get('title', ''))
        return titles

    def get_values(self, titles):
        if not titles:
            return {}
        params = [('ranges', quote_tab(t)) for t in titles]
        params += [('majorDimension', 'ROWS'), ('valueRenderOption', 'FORMATTED_VALUE')]
        data = self._get_json(f'{self._base}/values:batchGet', params)
        value_ranges = data.get('valueRanges', [])
        if len(value_ranges) != len(titles):
            raise FetchError(
                f'Sheets API の応答のタブ数（{len(value_ranges)}）が、頼んだ数（{len(titles)}）と合いません。'
            )
        # 応答は頼んだ順に並ぶ。空のタブは values が省かれる
        return {t: vr.get('values', []) for t, vr in zip(titles, value_ranges)}


def auth_failed(error):
    """認証の失敗を、確かめる場所の案内つきの FetchError にする。"""
    return FetchError(
        f'Google の認証に失敗しました: {error} '
        '→ GitHub Actions では、Workload Identity のプロバイダーの条件（リポジトリとブランチ）と、'
        'サービスアカウントへの roles/iam.workloadIdentityUser の付与を確かめてください。'
        'ローカルでは、docs/development.md の「6. ローカルで認証する」のログインをやり直してください。'
    )


def load_credentials(environ=None):
    """
    Google の認証情報を、標準の探し方（Application Default Credentials）で用意する。
    GitHub Actions の OIDC でも、ローカルの gcloud でのなりすましでも、同じ入口になる。
    google-auth はここで初めて読み込む。
    """
    environ = os.environ if environ is None else environ

    # 認証情報のファイルを明示している場合は、先に存在を確かめる
    cred_path = environ.get('GOOGLE_APPLICATION_CREDENTIALS', '').strip()
    if cred_path:
        cred_path = os.path.expanduser(cred_path)
        if not os.path.exists(cred_path):
            raise FetchError(
                f'GOOGLE_APPLICATION_CREDENTIALS のファイルが見つかりません: {cred_path} '
                '→ docs/development.md の「6. ローカルで認証する」で作れます。'
            )
    else:
        # 指定がなければ、ローカル用の置き場にあるものを使う
        local_path = os.path.expanduser(LOCAL_CREDENTIALS_PATH)
        if os.path.exists(local_path):
            cred_path = local_path
    if cred_path:
        environ['GOOGLE_APPLICATION_CREDENTIALS'] = cred_path

    try:
        import google.auth
        from google.auth import exceptions as auth_exceptions
    except ImportError:
        raise FetchError(
            'google-auth が入っていません。`pip install -r requirements.txt` を実行するか、'
            '`uv run --with-requirements requirements.txt scripts/fetch_data.py` で実行してください。'
        )

    try:
        with warnings.catch_warnings():
            # 個人のログインが見つかったときの警告は、下で自分の言葉で伝える
            warnings.simplefilter('ignore', UserWarning)
            credentials, _ = google.auth.default(scopes=SCOPES)
    except auth_exceptions.DefaultCredentialsError as e:
        raise FetchError(
            f'Google の認証情報が見つかりません: {e} '
            '→ ローカルでは docs/development.md の「6. ローカルで認証する」を、'
            'GitHub Actions では google-github-actions/auth のステップを確かめてください。'
        )
    except auth_exceptions.GoogleAuthError as e:
        # OIDC の認証情報では、ここで GitHub のトークンを Google のトークンに交換する
        raise auth_failed(e)

    # ふだんの gcloud のログイン（個人のアカウント）を拾った場合は、通信する前に止める。
    # 意図しないアカウントでスプレッドシートを読みに行かないようにするため
    if not getattr(credentials, 'service_account_email', None):
        raise FetchError(
            '見つかった認証情報が、サービスアカウントのものではありません'
            '（gcloud のふだんのログインが使われています）。'
            '→ docs/development.md の「6. ローカルで認証する」のログインを済ませてください。'
        )
    return credentials


def make_get_json(credentials):
    """認証つきで GET し、JSON を返す関数を作る。失敗は原因の見当つきで FetchError にする。"""
    import requests
    from google.auth import exceptions as auth_exceptions
    from google.auth.transport.requests import AuthorizedSession

    session = AuthorizedSession(credentials)
    account = getattr(credentials, 'service_account_email', None) or 'サービスアカウント'

    def get_json(url, params):
        try:
            res = session.get(url, params=params, timeout=REQUEST_TIMEOUT_SEC)
        except auth_exceptions.GoogleAuthError as e:
            # アクセストークンを取れなかった（条件に合わない、権限がない、期限切れなど）
            raise auth_failed(e)
        except requests.RequestException as e:
            # 通信そのものの失敗（名前解決・タイムアウトなど）
            raise FetchError(f'Google への接続に失敗しました: {type(e).__name__}: {e}')
        if res.status_code == 200:
            return res.json()
        try:
            detail = res.json().get('error', {}).get('message', '')
        except ValueError:
            detail = res.text[:200]
        hint = ''
        if res.status_code == 403 and 'insufficient authentication scopes' in detail:
            hint = ' → サービスアカウントとしての認証になっているか確かめてください（docs/development.md の「6. ローカルで認証する」）。'
        elif res.status_code == 403 and 'has not been used' in detail:
            hint = ' → サービスアカウントを作った Google Cloud プロジェクトで、Google Sheets API を有効にしてください。'
        elif res.status_code == 403:
            hint = f' → スプレッドシートの共有に {account} を「閲覧者」で追加してください。'
        elif res.status_code == 404:
            hint = ' → SHEET_ID が正しいか確かめてください。'
        raise FetchError(f'Sheets API がエラーを返しました（HTTP {res.status_code}）: {detail}{hint}')

    return get_json


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def fetch(client, schema_dir=SCHEMA_DIR, config_path=SHEETS_CONFIG_PATH, out_dir=LOCAL_DATA_DIR, log=print):
    """取得 → 検証 → 書き出し。client は list_tabs() と get_values() を持つもの。"""
    schema = load_schema(schema_dir)
    config = load_sheets_config(config_path)
    tab_titles = client.list_tabs()
    tables, notes = build_tables(schema, config, tab_titles, client.get_values)
    summary = write_tables(tables, schema, out_dir)

    for note in notes:
        log(note)
    # リポジトリの中なら相対パスで、外なら絶対パスで示す
    shown = os.path.relpath(out_dir, ROOT) if os.path.abspath(out_dir).startswith(ROOT + os.sep) else out_dir
    log(f'[OK] スプレッドシートのデータを {shown}/ に書き出しました。')
    for table, before, after in summary:
        if before is None:
            diff = '（初回）'
        elif before == after:
            diff = '（前回と同じ行数）'
        else:
            diff = f'（前回 {before:,} 行 → {after - before:+,}）'
        log(f'     {table}: {after:,} 行 {diff}')
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description='スプレッドシートのデータを取得・検証して CSV に書き出します。')
    parser.add_argument('--out-dir', default=LOCAL_DATA_DIR, help='CSV の書き出し先（既定: data-local）')
    args = parser.parse_args(argv)

    load_env_file(ENV_PATH)
    try:
        spreadsheet_id = os.environ.get('SHEET_ID', '').strip()
        if not spreadsheet_id:
            raise FetchError('SHEET_ID が設定されていません。ローカルでは .env に、GitHub では Secrets に登録してください。')
        client = SheetsClient(make_get_json(load_credentials()), spreadsheet_id)
        fetch(client, out_dir=args.out_dir)
    except FetchError as e:
        print(f'[ERROR] スプレッドシートのデータを取得できませんでした（{len(e.messages)} 件）:', file=sys.stderr)
        for msg in e.messages:
            print(f'  - {msg}', file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
