"""scripts/fetch_data.py のテスト。Google には接続しない（標準ライブラリだけで動く）。"""
import csv
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'scripts'))

import fetch_data  # noqa: E402
from fetch_data import FetchError  # noqa: E402

EVENT_COLUMNS = ['day', 'time', 'member_id', 'member_name', 'landmark_id', 'title', 'desc', 'with_members', 'yt_vid', 'yt_sec']
# 実際のスプレッドシートの Day タブの列
SHEET_DAY_COLUMNS = ['day', 'date', 'time_jst', 'member_id', 'character_name', 'landmark_id', 'location_name',
                     'title', 'description', 'with_members', 'video_timestamp', 'video_seconds', 'jump_url']


def has_google_auth():
    """google-auth が入っているか。入っていない環境では、認証情報を作るテストを飛ばす。"""
    try:
        return importlib.util.find_spec('google.auth') is not None
    except ModuleNotFoundError:
        return False


def sample_tabs():
    """
    スプレッドシートの代わりに使う、タブ名 → セルの値。
    列名・タブの分け方・値の書き方（秒つきの時刻、桁区切り、「-」）を実際のシートに合わせてある。
    """
    return {
        'members': [
            ['member_id', 'character_name', 'player_name', 'role', 'color_hex', 'channel_name', 'affiliation', 'platform', 'first_appearance'],
            ['alice', 'アリス', 'Alice', '警察官', '#3B82F6', 'alice ch', '', 'Youtube', '2026-06-17'],
            ['bob', 'ボブ', 'Bob', '救急隊', '#FB7185', 'bob ch', '', 'Twitch', '2026-06-17'],
        ],
        'landmarks': [
            ['landmark_id', 'name', 'postal_code', 'map_x', 'map_y', 'category', 'note'],
            ['airport', '空港', '10024', '250', '860', 'spawn', ''],
            ['highway', '高速道路・市内各所', '-', '500', '500', 'other', ''],
        ],
        'highlights': [['day', 'time_jst', 'label', 'landmark_id'], ['1', '18:21', '空港に集合', 'airport']],
        # Day2 を先に置き、日の順に並べ直されることを確かめる
        'Day2': [
            SHEET_DAY_COLUMNS,
            ['2', '2026-06-18', '24:05:00', 'bob', 'ボブ', 'highway', '高速道路・市内各所', '移動', '市内を移動', 'アリス',
             '06:02:05', '21,725', 'https://www.youtube.com/watch?v=bbbbbbbbbb2&t=21725s'],
        ],
        'Day1': [
            SHEET_DAY_COLUMNS,
            ['1', '2026-06-17', '16:49', 'alice', 'アリス', 'airport', '空港', '配信開始', '空港に到着', '-',
             '00:00:30', '30', 'https://www.youtube.com/watch?v=aaaaaaaaaa1&t=30s'],
            [],
            ['1', '2026-06-17', '17:00', 'bob', 'ボブ', 'airport', '空港', '合流'],  # 末尾の空セルは API が省く
        ],
        # 配信ごとの開始時刻と長さ。使わない列（date、title など）もある
        'streams': [
            ['day', 'date', 'member_id', 'character_name', 'video_id', 'video_url', 'stream_start_jst', 'video_length', 'title', 'status'],
            ['1', '2026-06-17', 'alice', 'アリス', 'aaaaaaaaaa1', 'https://www.youtube.com/watch?v=aaaaaaaaaa1', '16:48:30', '5:41:23', '配信1', '完了'],
            ['2', '2026-06-18', 'bob', 'ボブ', 'bbbbbbbbbb2', 'https://www.youtube.com/watch?v=bbbbbbbbbb2', '18:03', '6:10:00', '配信2', '完了'],
            # YouTube 以外の配信は、動画の欄が埋まっていない
            ['1', '2026-06-17', 'bob', 'ボブ', '', '', '', '', '', '対象外'],
        ],
        # 取得に使わない作業用のタブ
        'gap_targets': [['gap_id', 'status'], ['G0001', '未着手']],
    }


def simple_tabs():
    """列名が data/*.csv と同じで、表ごとに1タブのスプレッドシート。"""
    return {
        'members': [['id', 'name', 'player', 'role', 'color', 'channel_name', 'org', 'platform',
                     'excluded', 'exclusion_reason', 'guideline_url'],
                    ['alice', 'アリス', 'Alice', '警察官', '#3B82F6', 'alice ch', '', 'Youtube']],
        'landmarks': [['id', 'name', 'postal', 'x', 'y', 'category', 'note'], ['airport', '空港', '10024', '250', '860', 'spawn', '']],
        'day_dates': [['day', 'date'], ['1', '2026-06-17']],
        'highlights': [['day', 'time', 'label', 'landmark_id', 'tier'], ['1', '18:21', '空港に集合', 'airport', '3']],
        'events': [EVENT_COLUMNS, ['1', '16:49', 'alice', 'アリス', 'airport', '配信開始', '', '', 'aaaaaaaaaa1', '30']],
        'streams': [['member_id', 'video_id', 'start', 'length'], ['alice', 'aaaaaaaaaa1', '16:48', '5:41:23']],
    }


SIMPLE_CONFIG = {t: t for t in ['members', 'landmarks', 'day_dates', 'highlights', 'events', 'streams']}


class FakeClient:
    def __init__(self, tabs):
        self.tabs = tabs
        self.requested = None

    def list_tabs(self):
        return list(self.tabs)

    def get_values(self, titles):
        self.requested = list(titles)
        return {t: self.tabs[t] for t in titles}


def read_csv(path):
    with open(path, 'r', encoding='utf-8-sig', newline='') as f:
        return list(csv.reader(f))


class ResolveTabsTest(unittest.TestCase):
    def test_日ごとのタブを番号順に拾う(self):
        titles = ['members', 'Day10', 'Day 2', 'day1', 'Ｄａｙ３', 'Days', 'Day', 'Day1メモ']
        self.assertEqual(
            fetch_data.resolve_tabs('Day*', titles),
            [('day1', 1), ('Day 2', 2), ('Ｄａｙ３', 3), ('Day10', 10)],
        )

    def test_前後に文字がある型も使える(self):
        self.assertEqual(fetch_data.resolve_tabs('*日目', ['1日目', '2日目', '日目']), [('1日目', 1), ('2日目', 2)])

    def test_名前で1つのタブを拾う(self):
        self.assertEqual(fetch_data.resolve_tabs('members', ['Day1', 'Members ']), [('Members ', None)])
        self.assertEqual(fetch_data.resolve_tabs('members', ['Day1']), [])

    def test_同じ日のタブが2つあればエラー(self):
        with self.assertRaises(FetchError) as cm:
            fetch_data.resolve_tabs('Day*', ['Day1', 'Day 1', 'Day2'])
        self.assertIn('Day1', str(cm.exception))
        self.assertIn('Day 1', str(cm.exception))


class CleanersTest(unittest.TestCase):
    def test_時刻は秒を落とす(self):
        self.assertEqual(fetch_data.clean_time('18:04:00'), '18:04')
        self.assertEqual(fetch_data.clean_time('24:09:00'), '24:09')
        self.assertEqual(fetch_data.clean_time(' 16:49 '), '16:49')
        self.assertEqual(fetch_data.clean_time('夕方'), '夕方')  # 直せないものはそのまま返し、形の確認で止める

    def test_数字は桁区切りを外す(self):
        self.assertEqual(fetch_data.clean_integer('21,725'), '21725')
        self.assertEqual(fetch_data.clean_integer('30'), '30')

    def test_URLから動画IDを取り出す(self):
        for url in ['https://www.youtube.com/watch?v=abcDEF_-123&t=30s',
                    'https://youtu.be/abcDEF_-123?t=30',
                    'https://www.youtube.com/live/abcDEF_-123?t=30s',
                    'abcDEF_-123']:
            with self.subTest(url=url):
                self.assertEqual(fetch_data.clean_video_id(url), 'abcDEF_-123')
        self.assertEqual(fetch_data.clean_video_id(''), '')

    def test_除外の印は_TRUEか空欄にそろえる(self):
        for mark in ['TRUE', 'true', '1', '○', '〇', '✓', '除外']:
            with self.subTest(mark=mark):
                self.assertEqual(fetch_data.clean_flag(mark), 'TRUE')
        for mark in ['', 'FALSE', 'false', '0', '-']:
            with self.subTest(mark=mark):
                self.assertEqual(fetch_data.clean_flag(mark), '')
        self.assertEqual(fetch_data.clean_flag('たぶん'), 'たぶん')  # 読めない印はそのまま返し、形の確認で止める

    def test_なしを表す印は空欄にする(self):
        self.assertEqual(fetch_data.clean_blank_mark('-'), '')
        self.assertEqual(fetch_data.clean_blank_mark('なし'), '')
        self.assertEqual(fetch_data.clean_blank_mark('アリス, ボブ'), 'アリス, ボブ')


class RowsFromTabTest(unittest.TestCase):
    def test_列の順をそろえ_短い行を埋め_空行を飛ばす(self):
        values = [
            ['date', 'メモ', 'day'],
            ['2026-06-17', '初日', '1'],
            ['', '', ''],
            ['2026-06-18'],
        ]
        rows, errors = fetch_data.rows_from_tab(values, ['day', 'date'], 'day_dates')
        self.assertEqual(rows, [['1', '2026-06-17'], ['', '2026-06-18']])
        self.assertEqual(errors, [])

    def test_シートの列名が違っても_対応を渡せば読める(self):
        values = [['member_id', 'character_name'], ['alice', 'アリス']]
        rows, errors = fetch_data.rows_from_tab(values, ['id', 'name'], 'members',
                                                aliases={'id': 'member_id', 'name': 'character_name'})
        self.assertEqual(rows, [['alice', 'アリス']])
        self.assertEqual(errors, [])

    def test_列が足りなければ_シートの列名で報告する(self):
        values = [['day', 'time_jst'], ['1', '18:00']]
        rows, errors = fetch_data.rows_from_tab(values, ['day', 'time', 'label'], 'highlights', aliases={'time': 'time_jst'})
        self.assertEqual(rows, [])
        self.assertEqual(len(errors), 1)
        self.assertIn('highlights', errors[0])
        self.assertIn('label', errors[0])

    def test_なくてもよい列は空欄で埋める(self):
        values = [['day', 'time_jst', 'label', 'landmark_id'], ['1', '18:21', '集合', 'airport']]
        rows, errors = fetch_data.rows_from_tab(values, ['day', 'time', 'label', 'landmark_id', 'tier'], 'highlights',
                                                table='highlights', aliases={'time': 'time_jst'}, optional=['tier'])
        self.assertEqual(rows, [['1', '18:21', '集合', 'airport', '']])
        self.assertEqual(errors, [])

    def test_日ごとのタブはday列をタブ名から補う(self):
        values = [['time', 'title'], ['16:49', '開始']]
        rows, errors = fetch_data.rows_from_tab(values, ['day', 'time', 'title'], 'Day3', tab_day=3)
        self.assertEqual(rows, [['3', '16:49', '開始']])
        self.assertEqual(errors, [])

    def test_day列が空なら補い_タブと違えば行番号つきで報告する(self):
        values = [['day', 'time'], ['', '16:49'], ['3', '17:00'], ['4', '18:00']]
        rows, errors = fetch_data.rows_from_tab(values, ['day', 'time'], 'Day3', tab_day=3)
        self.assertEqual([r[0] for r in rows], ['3', '3', '4'])
        self.assertEqual(len(errors), 1)
        self.assertIn('4 行目', errors[0])
        self.assertIn('Day3', errors[0])

    def test_数値のセルも文字列にする(self):
        rows, _ = fetch_data.rows_from_tab([['day', 'date'], [1, '2026-06-17']], ['day', 'date'], 'day_dates')
        self.assertEqual(rows, [['1', '2026-06-17']])

    def test_形が合わない値は_タブと行とシートの列名を添えて報告する(self):
        values = [['day', 'time_jst', 'label', 'landmark_id'],
                  ['1', '18:21', '集合', 'airport'],
                  ['1', '夕方', '解散', 'airport'],
                  ['1', '', '空欄', 'airport']]
        rows, errors = fetch_data.rows_from_tab(values, ['day', 'time', 'label', 'landmark_id'], 'highlights',
                                                table='highlights', aliases={'time': 'time_jst'})
        self.assertEqual(len(rows), 3)
        self.assertEqual(len(errors), 2)
        self.assertIn('タブ「highlights」の 3 行目', errors[0])
        self.assertIn('time_jst', errors[0])
        self.assertIn("'夕方'", errors[0])
        self.assertIn('4 行目', errors[1])
        self.assertIn('空欄', errors[1])


class FetchTest(unittest.TestCase):
    """既定では、リポジトリの data/sheets.json（実際のシート用の対応）をそのまま使う。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out_dir = os.path.join(self.tmp.name, 'data-local')
        self.config_path = fetch_data.SHEETS_CONFIG_PATH
        self.logs = []

    def write_config(self, config):
        self.config_path = os.path.join(self.tmp.name, 'sheets.json')
        with open(self.config_path, 'w', encoding='utf-8') as f:
            json.dump(config, f)

    def run_fetch(self, tabs):
        client = FakeClient(tabs)
        summary = fetch_data.fetch(client, config_path=self.config_path, out_dir=self.out_dir, log=self.logs.append)
        return client, summary

    def test_実際のシートの形から_ビルド用のCSVを作る(self):
        client, summary = self.run_fetch(sample_tabs())

        events = read_csv(os.path.join(self.out_dir, 'events.csv'))
        self.assertEqual(events[0], EVENT_COLUMNS)
        self.assertEqual(events[1:], [
            # 「-」は空欄に、URL は動画 ID になる
            ['1', '16:49', 'alice', 'アリス', 'airport', '配信開始', '空港に到着', '', 'aaaaaaaaaa1', '30'],
            ['1', '17:00', 'bob', 'ボブ', 'airport', '合流', '', '', '', ''],
            # 秒つきの時刻と桁区切りは、ビルドが読める形になる
            ['2', '24:05', 'bob', 'ボブ', 'highway', '移動', '市内を移動', 'アリス', 'bbbbbbbbbb2', '21725'],
        ])
        # 除外の列がシートになければ、空欄になる（誰も除外しない）
        self.assertEqual(read_csv(os.path.join(self.out_dir, 'members.csv'))[1],
                         ['alice', 'アリス', 'Alice', '警察官', '#3B82F6', 'alice ch', '', 'Youtube', '', '', ''])
        self.assertEqual(read_csv(os.path.join(self.out_dir, 'landmarks.csv'))[1],
                         ['airport', '空港', '10024', '250', '860', 'spawn', ''])
        # 日付の表は、Day のタブの day と date から作る
        self.assertEqual(read_csv(os.path.join(self.out_dir, 'day_dates.csv'))[1:],
                         [['1', '2026-06-17'], ['2', '2026-06-18']])
        # tier の列がなければ空欄になる
        self.assertEqual(read_csv(os.path.join(self.out_dir, 'highlights.csv'))[1:], [['1', '18:21', '空港に集合', 'airport', '']])
        # 配信の時刻は、開始と長さがそろう行だけを残す。秒つきの開始時刻は分までにする
        self.assertEqual(read_csv(os.path.join(self.out_dir, 'streams.csv')), [
            ['member_id', 'video_id', 'start', 'length'],
            ['alice', 'aaaaaaaaaa1', '16:48', '5:41:23'],
            ['bob', 'bbbbbbbbbb2', '18:03', '6:10:00'],
        ])
        # そろわない行は、止めずに外し、外した数を知らせる
        self.assertTrue(any('streams' in line and '1 行を外しました' in line for line in self.logs))
        self.assertEqual(dict((t, after) for t, _, after in summary),
                         {'members': 2, 'landmarks': 2, 'day_dates': 2, 'highlights': 1, 'events': 3, 'streams': 2})
        # 必要なタブだけを、重ねずに頼む
        self.assertEqual(sorted(client.requested), ['Day1', 'Day2', 'highlights', 'landmarks', 'members', 'streams'])

    def test_2回目は前回の行数と比べて報告する(self):
        self.run_fetch(sample_tabs())
        tabs = sample_tabs()
        tabs['Day2'].append(['2', '2026-06-18', '18:00', 'alice', 'アリス', 'airport', '空港', '追加', '', '', '00:00:05', '5',
                             'https://www.youtube.com/watch?v=ccccccccccc&t=5s'])
        _, summary = self.run_fetch(tabs)
        self.assertIn(('events', 3, 4), summary)
        self.assertTrue(any('+1' in line for line in self.logs))

    def test_リポジトリの列定義と同じ列で書き出す(self):
        self.run_fetch(sample_tabs())
        for table in fetch_data.TABLES:
            with self.subTest(table=table):
                header = read_csv(os.path.join(self.out_dir, f'{table}.csv'))[0]
                schema = read_csv(os.path.join(ROOT, 'data', f'{table}.csv'))[0]
                self.assertEqual(header, schema)

    def test_タブが見つからなければ_あるタブを並べて知らせる(self):
        tabs = sample_tabs()
        del tabs['highlights']
        with self.assertRaises(FetchError) as cm:
            self.run_fetch(tabs)
        message = str(cm.exception)
        self.assertIn('highlights', message)
        self.assertIn('Day1', message)
        self.assertIn('data/sheets.json', message)

    def test_日ごとのタブが1つもなければエラー(self):
        tabs = {k: v for k, v in sample_tabs().items() if not k.startswith('Day')}
        with self.assertRaises(FetchError) as cm:
            self.run_fetch(tabs)
        self.assertIn('Day*', str(cm.exception))

    def test_データが0行の表があればエラー(self):
        tabs = sample_tabs()
        tabs['members'] = tabs['members'][:1]
        with self.assertRaises(FetchError) as cm:
            self.run_fetch(tabs)
        self.assertIn('members', str(cm.exception))

    def test_問題はまとめて報告する(self):
        tabs = sample_tabs()
        tabs['members'] = [['id', 'name'], ['alice', 'アリス']]
        tabs['landmarks'] = []
        with self.assertRaises(FetchError) as cm:
            self.run_fetch(tabs)
        self.assertEqual(len(cm.exception.messages), 2)

    def test_同じ表の問題が多いときは_先頭の10件と残りの件数にまとめる(self):
        tabs = sample_tabs()
        for i in range(15):
            tabs['Day1'].append(['1', '2026-06-17', f'時刻{i}', 'alice', 'アリス', 'airport', '空港', 'x'])
        with self.assertRaises(FetchError) as cm:
            self.run_fetch(tabs)
        events_errors = [m for m in cm.exception.messages if 'Day1' in m or 'events' in m]
        self.assertEqual(len(events_errors), 11)
        self.assertIn('ほかに 5 件', events_errors[-1])

    def test_同じ日に日付が2つあればエラー(self):
        tabs = sample_tabs()
        tabs['Day1'].append(['1', '2026-06-19', '18:00', 'alice', 'アリス', 'airport', '空港', '日付違い'])
        with self.assertRaises(FetchError) as cm:
            self.run_fetch(tabs)
        message = str(cm.exception)
        self.assertIn('Day 1 の日付', message)
        self.assertIn('2026-06-19', message)

    def test_IDが重複していればエラー(self):
        tabs = sample_tabs()
        tabs['members'].append(list(tabs['members'][1]))
        with self.assertRaises(FetchError) as cm:
            self.run_fetch(tabs)
        self.assertIn('members の ID が重複', str(cm.exception))
        self.assertIn('alice', str(cm.exception))

    def tabs_with_exclusion(self, flag='TRUE', reason='ガイドラインで AI の利用が禁止されているため',
                            url='https://example.com/guideline'):
        """ボブに除外の印を付けたシート。アリスの出来事には、共演者としてボブが出てくる。"""
        tabs = sample_tabs()
        tabs['members'][0] = tabs['members'][0] + ['excluded', 'exclusion_reason', 'guideline_url']
        tabs['members'][2] = tabs['members'][2] + [flag, reason, url]
        tabs['Day1'][1][9] = 'ボブ'
        return tabs

    def test_除外の印がある人は_本人の視点の出来事だけを外す(self):
        self.run_fetch(self.tabs_with_exclusion())
        events = read_csv(os.path.join(self.out_dir, 'events.csv'))[1:]
        # ボブの視点の2件（Day1 17:00、Day2 24:05）は外れ、アリスの視点の1件が残る
        self.assertEqual([(e[0], e[1], e[2]) for e in events], [('1', '16:49', 'alice')])
        # ほかの人の出来事に共演者として出てくる分は残す
        self.assertEqual(events[0][7], 'ボブ')
        # メンバーの表には残し、印・理由・ガイドラインの URL を持たせる
        bob = read_csv(os.path.join(self.out_dir, 'members.csv'))[2]
        self.assertEqual(bob[0], 'bob')
        self.assertEqual(bob[-3:], ['TRUE', 'ガイドラインで AI の利用が禁止されているため', 'https://example.com/guideline'])
        # ログは公開されることがあるので、除外した人の名前や ID は出さず、人数と行数だけを出す
        self.assertTrue(any('除外' in line and '1 名' in line and '2 行' in line for line in self.logs))
        notes = [line for line in self.logs if not line.startswith('[OK]')]  # 書き出し先のパスの行は除く
        self.assertFalse(any('ボブ' in line or 'bob' in line for line in notes))
        # 配信の時刻も、本人の視点の記録なので外す（動画の ID を配らない）
        streams = read_csv(os.path.join(self.out_dir, 'streams.csv'))[1:]
        self.assertEqual([(s[0], s[1]) for s in streams], [('alice', 'aaaaaaaaaa1')])

    def test_配信の時刻は_形がそろわない行を外し_URLからIDを取り出す(self):
        tabs = sample_tabs()
        tabs['streams'] = [
            tabs['streams'][0],
            # video_id の欄に URL が入っていても読める
            ['1', '', 'alice', '', 'https://www.youtube.com/watch?v=aaaaaaaaaa1', '', '0:05', '10:02:03', '', '完了'],
            # 長さに秒がない、開始が時刻でない、ID が YouTube の形でない行は使えない
            ['1', '', 'alice', '', 'ccccccccccc', '', '18:00', '5:41', '', '完了'],
            ['1', '', 'alice', '', 'ddddddddddd', '', '夜', '5:41:23', '', '完了'],
            ['1', '', 'bob', '', '1234567890', '', '18:00', '5:41:23', '', '対象外'],
        ]
        self.run_fetch(tabs)
        self.assertEqual(read_csv(os.path.join(self.out_dir, 'streams.csv'))[1:],
                         [['alice', 'aaaaaaaaaa1', '0:05', '10:02:03']])
        self.assertTrue(any('streams' in line and '3 行を外しました' in line for line in self.logs))

    def test_チェックボックスの値でも除外できる(self):
        # Google スプレッドシートのチェックボックスは TRUE / FALSE で届く
        tabs = self.tabs_with_exclusion()
        tabs['members'][1] = tabs['members'][1] + ['FALSE', '', '']
        self.run_fetch(tabs)
        members = read_csv(os.path.join(self.out_dir, 'members.csv'))
        self.assertEqual([m[-3] for m in members[1:]], ['', 'TRUE'])

    def test_オフのチェックボックスしかない行は_空行として飛ばす(self):
        # 列全体をチェックボックスにすると、メンバーのいない下の行にも FALSE が入る
        tabs = self.tabs_with_exclusion()
        tabs['members'][1] = tabs['members'][1] + ['FALSE', '', '']
        width = len(tabs['members'][0])
        tabs['members'].append([''] * (width - 3) + ['FALSE'])
        tabs['members'].append([''] * (width - 3) + ['FALSE', '', ''])
        self.run_fetch(tabs)
        members = read_csv(os.path.join(self.out_dir, 'members.csv'))
        self.assertEqual([m[0] for m in members[1:]], ['alice', 'bob'])

    def test_メンバーのいない行に除外の印があればエラー(self):
        tabs = self.tabs_with_exclusion()
        width = len(tabs['members'][0])
        tabs['members'].append([''] * (width - 3) + ['TRUE'])
        with self.assertRaises(FetchError) as cm:
            self.run_fetch(tabs)
        self.assertIn('member_id', str(cm.exception))

    def test_除外の印があるのに理由が空欄ならエラー(self):
        with self.assertRaises(FetchError) as cm:
            self.run_fetch(self.tabs_with_exclusion(reason=''))
        self.assertIn('exclusion_reason', str(cm.exception))
        # だれの行かは、名前や ID ではなく、members の何人目かで示す
        # （ログが公開されても、除外しようとしている人が分からないように）
        self.assertIn('members の 2 人目', str(cm.exception))
        self.assertNotIn('bob', str(cm.exception))
        self.assertNotIn('ボブ', str(cm.exception))

    def test_除外の印やURLが読めない形ならエラー(self):
        with self.assertRaises(FetchError) as cm:
            self.run_fetch(self.tabs_with_exclusion(flag='たぶん'))
        self.assertIn('excluded', str(cm.exception))
        with self.assertRaises(FetchError) as cm:
            self.run_fetch(self.tabs_with_exclusion(url='javascript:alert(1)'))
        self.assertIn('guideline_url', str(cm.exception))

    def test_検証で止まったときは前回のファイルを書き換えない(self):
        self.run_fetch(sample_tabs())
        before = read_csv(os.path.join(self.out_dir, 'events.csv'))
        tabs = sample_tabs()
        tabs['Day1'] = [['time_jst'], ['16:49']]
        with self.assertRaises(FetchError):
            self.run_fetch(tabs)
        self.assertEqual(read_csv(os.path.join(self.out_dir, 'events.csv')), before)

    def test_列名が同じで1表1タブのシートは_タブ名だけの設定で読める(self):
        self.write_config(SIMPLE_CONFIG)
        _, summary = self.run_fetch(simple_tabs())
        self.assertEqual([after for _, _, after in summary], [1, 1, 1, 1, 1, 1])
        self.assertEqual(read_csv(os.path.join(self.out_dir, 'highlights.csv'))[1], ['1', '18:21', '空港に集合', 'airport', '3'])


class SheetsClientTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.responses = []

    def get_json(self, url, params):
        self.calls.append((url, params))
        return self.responses.pop(0)

    def test_タブの一覧を取り_グラフだけのシートは除く(self):
        self.responses = [{'sheets': [
            {'properties': {'title': 'Day1', 'sheetType': 'GRID'}},
            {'properties': {'title': 'グラフ', 'sheetType': 'OBJECT'}},
            {'properties': {'title': 'members'}},
        ]}]
        client = fetch_data.SheetsClient(self.get_json, 'SHEET123')
        self.assertEqual(client.list_tabs(), ['Day1', 'members'])
        self.assertEqual(self.calls[0][0], 'https://sheets.googleapis.com/v4/spreadsheets/SHEET123')

    def test_タブ名は必ず引用符で囲んで頼む(self):
        # 「Day1」は囲まないと DAY 列の1行目のセルとして解釈される
        self.responses = [{'valueRanges': [{'values': [['a']]}, {'range': "'It''s'!A1:Z"}]}]
        client = fetch_data.SheetsClient(self.get_json, 'SHEET123')
        values = client.get_values(['Day1', "It's"])
        url, params = self.calls[0]
        self.assertEqual(url, 'https://sheets.googleapis.com/v4/spreadsheets/SHEET123/values:batchGet')
        self.assertEqual([v for k, v in params if k == 'ranges'], ["'Day1'", "'It''s'"])
        self.assertIn(('valueRenderOption', 'FORMATTED_VALUE'), params)
        # 空のタブは values が省かれて返る
        self.assertEqual(values, {'Day1': [['a']], "It's": []})

    def test_応答のタブ数が合わなければエラー(self):
        self.responses = [{'valueRanges': [{'values': [['a']]}]}]
        client = fetch_data.SheetsClient(self.get_json, 'SHEET123')
        with self.assertRaises(FetchError):
            client.get_values(['Day1', 'Day2'])


class LoadEnvFileTest(unittest.TestCase):
    def test_envファイルを読み_設定済みの値は上書きしない(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, '.env')
            with open(path, 'w', encoding='utf-8') as f:
                f.write('# コメント\n\nSHEET_ID=abc123\nexport QUOTED="with space"\nKEEP=from-file\n壊れた行\n')
            environ = {'KEEP': 'from-env'}
            fetch_data.load_env_file(path, environ)
            self.assertEqual(environ, {'KEEP': 'from-env', 'SHEET_ID': 'abc123', 'QUOTED': 'with space'})

    def test_ファイルがなくても何もしない(self):
        environ = {}
        fetch_data.load_env_file('/nonexistent/.env', environ)
        self.assertEqual(environ, {})


class LoadCredentialsTest(unittest.TestCase):
    def test_指定した認証情報のファイルがなければ_パスを添えて知らせる(self):
        environ = {'GOOGLE_APPLICATION_CREDENTIALS': '~/no-such-dir/creds.json'}
        with self.assertRaises(FetchError) as cm:
            fetch_data.load_credentials(environ)
        self.assertIn(os.path.expanduser('~/no-such-dir/creds.json'), str(cm.exception))

    @unittest.skipUnless(has_google_auth(), 'google-auth が入っていない環境では飛ばす')
    def test_GitHub_ActionsのOIDCが作る形式の認証情報を_読み取り専用の範囲で受け取る(self):
        # google-github-actions/auth が作業フォルダに書き出すファイルと同じ形（鍵は含まれない）
        sa_email = 'sheet-reader@example-project.iam.gserviceaccount.com'
        config = {
            'type': 'external_account',
            'audience': '//iam.googleapis.com/projects/123/locations/global/workloadIdentityPools/github/providers/beginninggta-timeline',
            'subject_token_type': 'urn:ietf:params:oauth:token-type:jwt',
            'token_url': 'https://sts.googleapis.com/v1/token',
            'service_account_impersonation_url':
                f'https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{sa_email}:generateAccessToken',
            'credential_source': {
                'url': 'https://example.invalid/oidc-token',
                'headers': {'Authorization': 'Bearer dummy'},
                'format': {'type': 'json', 'subject_token_field_name': 'value'},
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'gha-creds-test.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(config, f)
            # プロジェクト ID の問い合わせ（通信が要る）だけ止め、ファイルの読み込みは本物を通す
            with mock.patch.dict(os.environ, {'GOOGLE_APPLICATION_CREDENTIALS': path}), \
                    mock.patch('google.auth.external_account.Credentials.get_project_id', return_value=None):
                credentials = fetch_data.load_credentials()
        self.assertEqual(credentials.service_account_email, sa_email)
        self.assertEqual(list(credentials.scopes), fetch_data.SCOPES)

    @unittest.skipUnless(has_google_auth(), 'google-auth が入っていない環境では飛ばす')
    def test_gcloudのなりすましが作る形式の認証情報を_読み取り専用の範囲で受け取る(self):
        # gcloud auth application-default login --impersonate-service-account が書き出すファイルと同じ形
        sa_email = 'sheet-reader@example-project.iam.gserviceaccount.com'
        config = {
            'type': 'impersonated_service_account',
            'delegates': [],
            'service_account_impersonation_url':
                f'https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{sa_email}:generateAccessToken',
            'source_credentials': {
                'type': 'authorized_user',
                'client_id': 'dummy.apps.googleusercontent.com',
                'client_secret': 'dummy',
                'refresh_token': 'dummy',
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'application_default_credentials.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(config, f)
            with mock.patch.dict(os.environ, {'GOOGLE_APPLICATION_CREDENTIALS': path}):
                credentials = fetch_data.load_credentials()
        self.assertEqual(credentials.service_account_email, sa_email)
        # なりすましの認証情報では、要求する範囲は _target_scopes に入る
        self.assertEqual(list(credentials._target_scopes), fetch_data.SCOPES)

    @unittest.skipUnless(has_google_auth(), 'google-auth が入っていない環境では飛ばす')
    def test_個人のログインの認証情報は_通信する前に止める(self):
        # gcloud auth application-default login だけをした状態のファイルと同じ形
        config = {'type': 'authorized_user', 'client_id': 'dummy.apps.googleusercontent.com',
                  'client_secret': 'dummy', 'refresh_token': 'dummy'}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'application_default_credentials.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(config, f)
            with mock.patch.dict(os.environ, {'GOOGLE_APPLICATION_CREDENTIALS': path}):
                with self.assertRaises(FetchError) as cm:
                    fetch_data.load_credentials()
        self.assertIn('サービスアカウントのものではありません', str(cm.exception))
        self.assertIn('6. ローカルで認証する', str(cm.exception))

    @unittest.skipUnless(has_google_auth(), 'google-auth が入っていない環境では飛ばす')
    def test_指定がなければ_ローカル用の置き場の認証情報を使う(self):
        sa_email = 'sheet-reader@example-project.iam.gserviceaccount.com'
        config = {
            'type': 'impersonated_service_account',
            'delegates': [],
            'service_account_impersonation_url':
                f'https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{sa_email}:generateAccessToken',
            'source_credentials': {'type': 'authorized_user', 'client_id': 'dummy.apps.googleusercontent.com',
                                   'client_secret': 'dummy', 'refresh_token': 'dummy'},
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'application_default_credentials.json')
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(config, f)
            with mock.patch.dict(os.environ), mock.patch.object(fetch_data, 'LOCAL_CREDENTIALS_PATH', path):
                os.environ.pop('GOOGLE_APPLICATION_CREDENTIALS', None)
                credentials = fetch_data.load_credentials()
        self.assertEqual(credentials.service_account_email, sa_email)

    @unittest.skipUnless(has_google_auth(), 'google-auth が入っていない環境では飛ばす')
    def test_トークンの交換に失敗したら_確かめる場所を添えて知らせる(self):
        from google.auth import exceptions as auth_exceptions
        error = auth_exceptions.RefreshError('The given credential is rejected by the attribute condition.')
        with mock.patch('google.auth.default', side_effect=error):
            with self.assertRaises(FetchError) as cm:
                fetch_data.load_credentials({})
        message = str(cm.exception)
        self.assertIn('rejected by the attribute condition', message)
        self.assertIn('roles/iam.workloadIdentityUser', message)


class RepositoryDataTest(unittest.TestCase):
    """リポジトリに実データを入れない、という取り決めを守れているかを見る。"""

    def test_dataのCSVはヘッダーだけ(self):
        for table in fetch_data.TABLES:
            with self.subTest(table=table):
                rows = read_csv(os.path.join(ROOT, 'data', f'{table}.csv'))
                self.assertEqual(len(rows), 1, f'data/{table}.csv に実データが入っています。ヘッダー行だけにしてください。')

    def test_タブの対応に全部の表がある(self):
        config = fetch_data.load_sheets_config()
        self.assertEqual(sorted(config), sorted(fetch_data.TABLES))


if __name__ == '__main__':
    unittest.main()
