"""
絞り込んだときの「場所と時間の帯」と、地図上の位置のテスト。
配信していない時間（配信を終えたあと、配信を切って再開するまでの間）に、
前にいた場所へ人を残さないことを確かめる。

区間と位置を作る関数をテンプレートから取り出し、node で実際に動かす。
"""
import json
import re
import shutil
import subprocess
import unittest

from test_template import read_template

NODE = shutil.which('node')

# テンプレートから取り出して動かす関数（依存する順）
FUNCTIONS = [
    'easeInOutCubic', 'curveCtrlPoint', 'quadBezierPoint',
    'streamEndMin', 'computeMemberTimelineSegments', 'getActiveMemberPositions',
]


def js_function(html, name):
    """テンプレートのスクリプトから、名前で指定した関数の定義を取り出す。"""
    start = html.index(f'function {name}(')
    return html[start: html.index('\n      }\n', start) + len('\n      }')]


def ev(time_min, landmark, video, member='a'):
    return {
        'memberId': member,
        'timeMin': time_min,
        'landmarkId': landmark,
        'locationName': f'{landmark}（説明）',
        'title': '',
        'videoId': video,
    }


@unittest.skipUnless(NODE, 'node がないので、帯の区間と地図の位置の計算は確かめない')
class StreamWindowTestCase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        html = read_template()
        tail = re.search(r'const STREAM_TAIL_MIN = \d+;', html)
        assert tail, 'STREAM_TAIL_MIN の定義が見つかりません'
        cls.tail_min = int(re.search(r'\d+', tail.group(0)).group(0))
        cls.script = '\n'.join([
            "const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));",
            'const state = { maxTimeMin: input.maxTimeMin, currentTimeMin: input.now };',
            'const DATA = { streamByVideoId: input.streams, landmarkById: input.landmarks };',
            "const HIGHWAY_LM_ID = 'highway';",
            'function isHighwayLandmark(lid) { return lid === HIGHWAY_LM_ID; }',
            tail.group(0),
            *(js_function(html, name) for name in FUNCTIONS),
            'const positions = getActiveMemberPositions(input.events);',
            'console.log(JSON.stringify({',
            "  segments: computeMemberTimelineSegments('a', input.events),",
            '  onMap: positions.activeList.map((p) => ({ memberId: p.memberId, landmarkId: p.landmarkId, isMoving: p.isMoving })),',
            '}));',
        ])

    def run_js(self, events, streams=None, now=0, max_time_min=27 * 60):
        landmarks = {
            name: {'id': name, 'name': name, 'x': 100 * i, 'y': 50 * i}
            for i, name in enumerate(sorted({e['landmarkId'] for e in events}), start=1)
        }
        result = subprocess.run(
            [NODE, '-e', self.script],
            input=json.dumps({
                'events': events, 'streams': streams or {}, 'landmarks': landmarks,
                'now': now, 'maxTimeMin': max_time_min,
            }),
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def segments(self, events, streams=None, **kwargs):
        return self.run_js(events, streams, **kwargs)['segments']

    def on_map(self, events, streams, now):
        return [(p['memberId'], p['landmarkId'], p['isMoving']) for p in self.run_js(events, streams, now=now)['onMap']]


class MemberBandSegmentsTest(StreamWindowTestCase):
    """絞り込んだときの「場所と時間の帯」の区間。"""

    def test_配信の終了時刻まで_最後の場所にいるとみなす(self):
        # 最後の出来事は 20:30。配信は 21:40 まで続いた
        segs = self.segments([ev(1200, 'police', 'v1'), ev(1230, 'police', 'v1')], {'v1': [1195, 1300]})
        self.assertEqual([(s['type'], s['landmarkId'], s['startMin'], s['endMin']) for s in segs],
                         [('stay', 'police', 1200, 1300)])

    def test_配信の時刻がない動画は_最後の出来事のあと短く描いて終える(self):
        # その日の最後（27:00）まで帯を伸ばさない
        segs = self.segments([ev(1200, 'police', 'v1'), ev(1230, 'police', 'v1')])
        self.assertEqual([(s['type'], s['landmarkId'], s['startMin'], s['endMin']) for s in segs],
                         [('stay', 'police', 1200, 1230 + self.tail_min)])
        # 最後にいた場所は見えるように残すが、長くは描かない
        self.assertGreater(self.tail_min, 0)
        self.assertLessEqual(self.tail_min, 10)

    def test_配信を切って再開するまでの間は_帯を描かない(self):
        # 1本目: 20:00 警察署 → 20:30 病院（20:50 に終了）。2本目: 23:30 と 24:00 にカフェ（25:00 に終了）
        segs = self.segments(
            [ev(1200, 'police', 'v1'), ev(1230, 'hospital', 'v1'), ev(1410, 'cafe', 'v2'), ev(1440, 'cafe', 'v2')],
            {'v1': [1195, 1250], 'v2': [1400, 1500]},
        )
        for s in segs:
            with self.subTest(seg=(s['type'], s['landmarkId'], s['startMin'], s['endMin'])):
                in_first = 1200 <= s['startMin'] and s['endMin'] <= 1250
                in_second = 1410 <= s['startMin'] and s['endMin'] <= 1500
                self.assertTrue(in_first or in_second, '配信していない時間に帯がある')
        # 1本目の最後の場所（病院）は、配信の終わりで切る
        self.assertEqual([(s['startMin'], s['endMin']) for s in segs if s['landmarkId'] == 'hospital'], [(1230, 1250)])
        # 2本目は、最初の出来事から始まる（前の配信の場所からの移動を描かない）
        self.assertEqual([(s['type'], s['startMin'], s['endMin']) for s in segs if s['startMin'] >= 1410],
                         [('stay', 1410, 1500)])
        # 1本目の中の移動は、これまでどおり描く
        self.assertIn(('moving', 1212, 1230), [(s['type'], s['startMin'], s['endMin']) for s in segs])

    def test_配信の終了が次の配信に重なるときは_次の配信の最初の出来事で切る(self):
        # 時刻のずれで、1本目の終了（23:40）が2本目の最初の出来事（23:30）より後になっている
        segs = self.segments(
            [ev(1200, 'police', 'v1'), ev(1410, 'cafe', 'v2')],
            {'v1': [1195, 1420], 'v2': [1400, 1500]},
        )
        self.assertEqual([(s['landmarkId'], s['startMin'], s['endMin']) for s in segs],
                         [('police', 1200, 1410), ('cafe', 1410, 1500)])

    def test_配信の終了が最後の出来事より前でも_出来事より前には戻さない(self):
        segs = self.segments([ev(1200, 'police', 'v1'), ev(1230, 'police', 'v1')], {'v1': [1195, 1220]})
        self.assertEqual([(s['startMin'], s['endMin']) for s in segs], [(1200, 1230)])

    def test_同じ配信の中で間が空いても_前の場所にいるとみなす(self):
        # 同じ動画の中で90分空く（配信は続いている）
        segs = self.segments([ev(1200, 'police', 'v1'), ev(1290, 'police', 'v1')])
        self.assertEqual([(s['startMin'], s['endMin']) for s in segs], [(1200, 1290 + self.tail_min)])

    def test_その日の表示範囲の終わりを超えて描かない(self):
        segs = self.segments([ev(1200, 'police', 'v1'), ev(1230, 'police', 'v1')], {'v1': [1195, 1300]}, max_time_min=1260)
        self.assertEqual([(s['startMin'], s['endMin']) for s in segs], [(1200, 1260)])

    def test_ほかの人の出来事は混ぜない(self):
        segs = self.segments([
            ev(1200, 'police', 'v1'), ev(1210, 'cafe', 'v9', member='b'), ev(1230, 'police', 'v1'),
        ])
        self.assertEqual([(s['landmarkId'], s['startMin'], s['endMin']) for s in segs],
                         [('police', 1200, 1230 + self.tail_min)])


class MemberMapPositionTest(StreamWindowTestCase):
    """地図上の位置。帯と同じ区切りで、配信していない時間には出さない。"""

    def test_配信の終了を過ぎたら_地図に出さない(self):
        events = [ev(1200, 'police', 'v1'), ev(1230, 'police', 'v1')]
        streams = {'v1': [1195, 1300]}
        self.assertEqual(self.on_map(events, streams, now=1300), [('a', 'police', False)])
        self.assertEqual(self.on_map(events, streams, now=1301), [])

    def test_配信を切って再開するまでの間は_地図に出さない(self):
        events = [ev(1200, 'police', 'v1'), ev(1230, 'hospital', 'v1'), ev(1410, 'cafe', 'v2')]
        streams = {'v1': [1195, 1250], 'v2': [1400, 1500]}
        # 同じ配信の中の移動は、これまでどおり出す
        self.assertEqual(self.on_map(events, streams, now=1225), [('a', 'police', True)])
        self.assertEqual(self.on_map(events, streams, now=1250), [('a', 'hospital', False)])
        self.assertEqual(self.on_map(events, streams, now=1260), [])
        # 次の配信の最初の出来事の直前でも、前の場所からの移動中としては出さない
        self.assertEqual(self.on_map(events, streams, now=1400), [])
        self.assertEqual(self.on_map(events, streams, now=1410), [('a', 'cafe', False)])

    def test_配信の時刻がない動画は_最後の出来事のあと短く出して消す(self):
        events = [ev(1200, 'police', 'v1'), ev(1230, 'police', 'v1')]
        self.assertEqual(self.on_map(events, {}, now=1230 + self.tail_min), [('a', 'police', False)])
        self.assertEqual(self.on_map(events, {}, now=1230 + self.tail_min + 1), [])

    def test_同じ配信の中で間が空いても_前の場所に出す(self):
        events = [ev(1200, 'police', 'v1'), ev(1290, 'police', 'v1')]
        self.assertEqual(self.on_map(events, {}, now=1260), [('a', 'police', False)])

    def test_配信が始まる前は_地図に出さない(self):
        events = [ev(1200, 'police', 'v1')]
        self.assertEqual(self.on_map(events, {'v1': [1190, 1300]}, now=1195), [])


if __name__ == '__main__':
    unittest.main()
