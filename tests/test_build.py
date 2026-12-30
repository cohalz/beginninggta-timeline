"""scripts/build.py のテスト。出力は一時フォルダに書き、public/ には触れない。"""
import base64
import gzip
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'scripts'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import fetch_data  # noqa: E402
from test_fetch_data import FakeClient, sample_tabs  # noqa: E402

BUILD = os.path.join(ROOT, 'scripts', 'build.py')


def run_build(data_dir, public_dir):
    return subprocess.run(
        [sys.executable, BUILD, '--data-dir', data_dir, '--public-dir', public_dir],
        capture_output=True, text=True,
    )


def embedded_payload(index_html_path):
    """index.html に埋め込まれたデータを取り出して JSON に戻す。"""
    with open(index_html_path, 'r', encoding='utf-8') as f:
        html = f.read()
    m = re.search(r'<script id="embedded-data" type="application/gzip-base64">([^<]+)</script>', html)
    assert m, '埋め込みデータが見つかりません'
    return json.loads(gzip.decompress(base64.b64decode(m.group(1))).decode('utf-8'))


class BuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = os.path.join(self.tmp.name, 'data-local')
        self.public_dir = os.path.join(self.tmp.name, 'public')
        os.makedirs(self.public_dir)
        shutil.copy(os.path.join(ROOT, 'public', 'sw.js'), self.public_dir)

    def test_取得したデータからindex_htmlを作る(self):
        fetch_data.fetch(FakeClient(sample_tabs()), out_dir=self.data_dir, log=lambda *_: None)
        result = run_build(self.data_dir, self.public_dir)
        self.assertEqual(result.returncode, 0, result.stderr)

        payload = embedded_payload(os.path.join(self.public_dir, 'index.html'))
        self.assertEqual([m[0] for m in payload['m']], ['alice', 'bob'])
        self.assertEqual([l[0] for l in payload['l']], ['airport', 'highway'])
        self.assertEqual(payload['dt'], {'1': '2026-06-17', '2': '2026-06-18'})
        self.assertEqual(len(payload['h']), 1)
        # Day ごとのタブから集めたイベントが、日ごとに入っている
        self.assertEqual([len(payload['d'][d]) for d in ('1', '2')], [2, 1])
        self.assertEqual(payload['d']['1'][0][:4], [16 * 60 + 49, 0, 0, '配信開始'])
        # 配信の時刻は、動画ごとに [開始, 終了] を分で持つ（終了 = 開始 + 動画の長さ。秒の端数は切り上げる）
        self.assertEqual(payload['s'], {
            'aaaaaaaaaa1': [16 * 60 + 48, 16 * 60 + 48 + 342],  # 16:48 から 5:41:23
            'bbbbbbbbbb2': [18 * 60 + 3, 18 * 60 + 3 + 370],    # 18:03 から 6:10:00
        })

        with open(os.path.join(self.public_dir, 'sw.js'), 'r', encoding='utf-8') as f:
            self.assertRegex(f.read(), r"CACHE_NAME = 'br-timeline-[0-9a-f]{8}'")

        # 配るページにも、検索結果に本文の抜粋を出さない指定が入っている
        with open(os.path.join(self.public_dir, 'index.html'), 'r', encoding='utf-8') as f:
            page = f.read()
        self.assertIn('<meta name="robots" content="nosnippet" />', page)
        # 共有リンク（引数つきの URL）を、検索エンジンがトップと同じページとして扱えるようにする。
        # 特定の人で絞り込んだ画面が、別のページとして検索に載らないようにするため
        head = page[:page.index('</head>')]
        self.assertIn('<link rel="canonical" href="https://beginninggta.cohalz.workers.dev/" />', head)
        # X などのカードが指す URL と同じにする
        self.assertIn('<meta property="og:url" content="https://beginninggta.cohalz.workers.dev/" />', head)
        # 埋め込んでいる Tailwind CSS のライセンス表記が、配るページにも残っている
        self.assertIn('/*! tailwindcss | MIT License | https://tailwindcss.com */', head)

    def test_除外した人は_理由とリンクつきでメンバーに残し_本人の視点の出来事は入れない(self):
        tabs = sample_tabs()
        tabs['members'][0] = tabs['members'][0] + ['excluded', 'exclusion_reason', 'guideline_url']
        tabs['members'][2] = tabs['members'][2] + ['TRUE', 'ガイドラインで AI の利用が禁止されているため', 'https://example.com/guideline']
        fetch_data.fetch(FakeClient(tabs), out_dir=self.data_dir, log=lambda *_: None)
        # 取得をすり抜けた行があっても、ビルドで入れないことを確かめる
        with open(os.path.join(self.data_dir, 'events.csv'), 'a', encoding='utf-8', newline='') as f:
            f.write('1,18:30,bob,ボブ,airport,すり抜けた行,,,ddddddddddd,10\r\n')
        with open(os.path.join(self.data_dir, 'streams.csv'), 'a', encoding='utf-8', newline='') as f:
            f.write('bob,ddddddddddd,18:20,1:00:00\r\n')
        result = run_build(self.data_dir, self.public_dir)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Excluded members: 1', result.stdout)
        # ログは公開されることがあるので、除外した人の名前や ID を出さない
        self.assertNotIn('ボブ', result.stdout)
        self.assertNotIn('bob', result.stdout)

        payload = embedded_payload(os.path.join(self.public_dir, 'index.html'))
        alice, bob = payload['m']
        self.assertEqual(alice[8:], [0, '', ''])
        self.assertEqual(bob[8:], [1, 'ガイドラインで AI の利用が禁止されているため', 'https://example.com/guideline'])
        member_indexes = {e[1] for day in payload['d'].values() for e in day}
        self.assertEqual(member_indexes, {0})  # アリス（0番）の視点の出来事だけ
        # 除外した人の動画の ID は、配信の時刻としても配らない
        self.assertEqual(sorted(payload['s']), ['aaaaaaaaaa1'])

    def test_メンバーにない人の出来事は_名前を出さずに_行の位置で警告する(self):
        fetch_data.fetch(FakeClient(sample_tabs()), out_dir=self.data_dir, log=lambda *_: None)
        with open(os.path.join(self.data_dir, 'events.csv'), 'a', encoding='utf-8', newline='') as f:
            f.write('1,18:30,nobody,だれか,airport,メンバーにない人の行,,,ddddddddddd,10\r\n')
        result = run_build(self.data_dir, self.public_dir)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('events.csv:5: unknown member', result.stdout)
        # ログは公開されることがあるので、シートに書かれた名前や ID を出さない
        self.assertNotIn('nobody', result.stdout)
        self.assertNotIn('だれか', result.stdout)

    def test_配信の時刻は_出来事で使う動画だけを_出来事の時刻に合わせて持つ(self):
        fetch_data.fetch(FakeClient(sample_tabs()), out_dir=self.data_dir, log=lambda *_: None)
        with open(os.path.join(self.data_dir, 'streams.csv'), 'w', encoding='utf-8-sig', newline='') as f:
            f.write('member_id,video_id,start,length\r\n'
                    # 深夜0時台の開始は、出来事の時刻（24:05）に合わせて、翌日の時刻（24:02）として読む
                    'bob,bbbbbbbbbb2,0:02,0:10:00\r\n'
                    # 出来事（16:49）が配信の時刻の外にあれば、出来事まで広げる
                    'alice,aaaaaaaaaa1,17:00,0:30:00\r\n'
                    # 出来事で使っていない動画は持たない
                    'alice,zzzzzzzzzzz,18:00,1:00:00\r\n'
                    # 読めない行は飛ばす
                    'alice,aaaaaaaaaa1,夜,1:00:00\r\n')
        result = run_build(self.data_dir, self.public_dir)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Stream times: 2 of 2 videos', result.stdout)
        self.assertEqual(embedded_payload(os.path.join(self.public_dir, 'index.html'))['s'], {
            'aaaaaaaaaa1': [16 * 60 + 49, 17 * 60 + 30],
            'bbbbbbbbbb2': [24 * 60 + 2, 24 * 60 + 12],
        })

    def test_配信の時刻のCSVがなくても_ビルドできる(self):
        # 配信の時刻がない動画は、アプリが出来事の時刻から配信の範囲を見積もる
        fetch_data.fetch(FakeClient(sample_tabs()), out_dir=self.data_dir, log=lambda *_: None)
        os.remove(os.path.join(self.data_dir, 'streams.csv'))
        result = run_build(self.data_dir, self.public_dir)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Stream times: 0 of 2 videos', result.stdout)
        self.assertEqual(embedded_payload(os.path.join(self.public_dir, 'index.html'))['s'], {})

    def test_リンクにできない形のURLは_アプリに渡さない(self):
        fetch_data.fetch(FakeClient(sample_tabs()), out_dir=self.data_dir, log=lambda *_: None)
        path = os.path.join(self.data_dir, 'members.csv')
        with open(path, 'r', encoding='utf-8-sig', newline='') as f:
            text = f.read()
        # 手元の CSV を直接書き換えた場合を想定する
        text = text.replace('bob ch,,Twitch,,,', 'bob ch,,Twitch,TRUE,理由,javascript:alert(1)')
        self.assertIn('javascript:alert(1)', text)
        with open(path, 'w', encoding='utf-8-sig', newline='') as f:
            f.write(text)
        result = run_build(self.data_dir, self.public_dir)
        self.assertEqual(result.returncode, 0, result.stderr)
        bob = embedded_payload(os.path.join(self.public_dir, 'index.html'))['m'][1]
        self.assertEqual(bob[8:], [1, '理由', ''])

    def test_実データがなければ取得を促して止まる(self):
        result = run_build(self.data_dir, self.public_dir)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('scripts/fetch_data.py', result.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.public_dir, 'index.html')))

    def test_ヘッダーだけのCSVでは空のサイトを作らずに止まる(self):
        # リポジトリの data/（ヘッダーだけ）をそのまま読ませる
        result = run_build(os.path.join(ROOT, 'data'), self.public_dir)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('0件', result.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.public_dir, 'index.html')))


if __name__ == '__main__':
    unittest.main()
