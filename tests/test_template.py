"""
src/template.html のテスト。
YouTube の埋め込みプレイヤーを使うサイトとして必要な記載と置き方が、
テンプレートを作り直したときに抜け落ちないようにする。
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

YOUTUBE_TERMS_URL = 'https://www.youtube.com/t/terms'
GOOGLE_PRIVACY_URL = 'https://www.google.com/policies/privacy'


def read_template():
    with open(os.path.join(ROOT, 'src', 'template.html'), 'r', encoding='utf-8') as f:
        return f.read()


def element(html, element_id):
    """id で指定した要素の開始タグから、同じ種類の閉じタグまでを返す（入れ子は数える）。"""
    m = re.search(r'<(\w+)\b[^>]*\bid="' + re.escape(element_id) + r'"[^>]*>', html)
    assert m, f'id="{element_id}" の要素が見つかりません'
    tag = m.group(1)
    depth = 0
    for t in re.finditer(r'<(/?)' + tag + r'\b[^>]*>', html[m.start():]):
        depth += -1 if t.group(1) else 1
        if depth == 0:
            return html[m.start(): m.start() + t.end()]
    raise AssertionError(f'id="{element_id}" の閉じタグが見つかりません')


def text_of(fragment):
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', '', fragment))


class SearchAndSourceTest(unittest.TestCase):
    """検索エンジン向けの指定と、動画の配信元の表示。"""

    def setUp(self):
        self.html = read_template()

    def test_検索結果に本文の抜粋を出さない指定が_head_にある(self):
        head = self.html[:self.html.index('</head>')]
        self.assertIn('<meta name="robots" content="nosnippet" />', head)
        # 検索に載せると決めたので、載せない指定は残さない
        self.assertNotIn('noindex', head)

    def test_タイトルだけで_非公式と分かる(self):
        # 抜粋を出さないと、検索結果に出るのはタイトルと URL だけになる
        head = self.html[:self.html.index('</head>')]
        self.assertIn('<title>ビギニングラセフ タイムラインマップ（非公式）</title>', head)

    def test_メンバーの札は_絞り込みを開いたときに作る(self):
        # 検索エンジンは開いていない部品の文字も読むので、開く前の画面に名前を置かない
        populate = self.html[self.html.index('function populateFilterModal() {'):]
        populate = populate[:populate.index('\n      }\n') + 1]
        self.assertNotIn('member-chips', populate)
        ensure = self.html[self.html.index('function ensureMemberChips() {'):]
        ensure = ensure[:ensure.index('\n      }\n') + 1]
        self.assertIn('DATA.members.forEach(', ensure)
        self.assertIn("const memWrap = el('member-chips');", ensure)
        # 2度目からは作り直さない
        self.assertIn("if (el('member-chips').childElementCount > 0) return;", ensure)
        # 開くボタンが、画面を出す前に札を作る
        opener = self.html[self.html.index("el('btn-open-filter').addEventListener('click', () => {"):]
        opener = opener[:opener.index('});')]
        self.assertLess(opener.index('ensureMemberChips();'), opener.index("openModal('filter-modal'"))
        # 札を作るのは、開くボタンからだけ（初期化では呼ばない）
        self.assertEqual(self.html.count('ensureMemberChips()'), 2)  # 定義と、開くボタン

    def test_プレイヤーの画面に_配信元のチャンネル名を出す場所がある(self):
        modal = element(self.html, 'yt-modal')
        source = element(modal, 'yt-modal-source')
        self.assertIn('配信元:', text_of(source))
        self.assertIn('id="yt-modal-channel"', source)
        # 狭い画面で折り返さないよう、1行に収める
        self.assertIn('truncate', source[:120])
        # 説明文（再生できない場合の案内と利用規約）より上に置く
        self.assertLess(modal.index('id="yt-modal-source"'), modal.index('id="yt-modal-note"'))

    def test_配信元は_動画を配信した人のチャンネル名から出す(self):
        self.assertIn("if (vid && mem.channel && !channelByVideoId[vid]) channelByVideoId[vid] = mem.channel;", self.html)
        fn = self.html[self.html.index('function openYoutubePlayer('):]
        fn = fn[:fn.index('function closeYoutubePlayer(')]
        # シートの文字をそのまま HTML として入れない
        self.assertIn("el('yt-modal-channel').textContent = channel;", fn)
        self.assertIn("sourceEl.classList.toggle('hidden', !channel);", fn)


class PublicRepositoryTest(unittest.TestCase):
    """コードを公開しても困らないように、テンプレートに残さないものと、添えるもの。"""

    def setUp(self):
        self.html = read_template()

    def test_検索欄の入力例に_人の名前を入れない(self):
        # 実在の配信者の名前は、コードに書かない。入力例は出来事の言葉だけにする
        modal = element(self.html, 'filter-modal')
        self.assertIn('id="search-input"', modal)
        self.assertIn('placeholder="例: 強盗, プリズン, 救急, 銀行..."', modal)

    def test_組み立て済みのCSSに_Tailwind_CSSのライセンス表記がある(self):
        # Tailwind CSS（MIT License）の出力を埋め込んでいるので、表記を先頭に残す
        self.assertIn('<style id="tailwind-built">/*! tailwindcss | MIT License | https://tailwindcss.com */', self.html)
        # ビルドは、この開始タグを目印にして head の指定を差し込む
        self.assertEqual(self.html.count('  <style id="tailwind-built">'), 1)


class DisclaimerWordingTest(unittest.TestCase):
    """免責事項の文が、実際にしていることと食い違わないこと。"""

    def setUp(self):
        self.modal = element(read_template(), 'disclaimer-modal')
        self.text = text_of(self.modal)

    def test_字幕を取り出して使ったと読める文がない(self):
        # 要約は Gemini の機能で動画の内容を確かめて作っており、字幕の文字は取り出していない
        self.assertNotIn('字幕テキスト', self.text)
        self.assertNotIn('自動字幕', self.text)
        self.assertIn('Gemini の機能で確かめて', self.text)
        self.assertIn('字幕や発言の全文を、取り出したり保存したりはしていません。', self.text)

    def test_AIの学習について_根拠になる設定を添えて書く(self):
        self.assertNotIn('一切行っていません', self.text)
        self.assertIn('AI モデルを学習させることも行っておらず', self.text)
        self.assertIn('入力した内容がモデルの学習に使われない設定で利用しています。', self.text)

    def test_YouTube側の再生回数の数え方を言い切らない(self):
        self.assertNotIn('再生回数', self.text)
        self.assertIn('自動再生オフで、再生ボタンを押すと再生が始まります', self.text)

    def test_ガイドラインに沿った掲載の方針を書く(self):
        section = text_of(element(self.modal, 'guideline-section'))
        self.assertIn('配信者様のガイドラインについて', section)
        self.assertIn('ガイドラインで AI の利用が認められていない方については、ご本人視点の記録を掲載していません。', section)
        self.assertIn('ほかの方の配信に登場する場面は、その配信者様の視点の記録として掲載しています。', section)
        # 全員ぶんを確かめたようには書かず、申し出の窓口を示す
        self.assertIn('ガイドラインを確認できていない方もいらっしゃいます。', section)
        self.assertIn('下記の窓口までご連絡ください。確認次第、速やかに掲載を取りやめます。', section)

    def test_ガイドラインを確かめた時点を書く(self):
        # ガイドラインは変わるので、いつの内容を確かめたかを示す
        section = text_of(element(self.modal, 'guideline-section'))
        self.assertRegex(section, r'ガイドラインは、\d{4}年\d{1,2}月時点の内容を確認しています。')

    def test_掲載の方針の節は_窓口の節より上に置く(self):
        # 「下記の窓口」が、修正・削除依頼の節を指すようにする
        guideline = self.modal.index('id="guideline-section"')
        privacy = self.modal.index('id="privacy-section"')
        contact = self.modal.index('id="contact-section"')
        self.assertLess(guideline, privacy)
        self.assertLess(guideline, contact)


class DisclaimerTest(unittest.TestCase):
    """免責事項に、YouTube API サービスの利用者に求められる記載があること。"""

    def setUp(self):
        self.modal = element(read_template(), 'disclaimer-modal')

    def test_YouTubeのAPIサービスを使っていると知らせ_利用規約へリンクしている(self):
        self.assertIn('YouTube API サービス', text_of(self.modal))
        self.assertIn(f'href="{YOUTUBE_TERMS_URL}"', self.modal)
        self.assertIn('YouTube 利用規約', text_of(self.modal))

    def test_プライバシーの節があり_Googleのプライバシーポリシーへリンクしている(self):
        privacy = element(self.modal, 'privacy-section')
        self.assertIn('プライバシーについて', text_of(privacy))
        self.assertIn(f'href="{GOOGLE_PRIVACY_URL}"', privacy)

    def test_プライバシーの節が_保存するものと外部サービスを説明している(self):
        text = text_of(element(self.modal, 'privacy-section'))
        for word in ['個人情報を収集していません', 'ブラウザに保存するもの', 'Cookie', 'Cloudflare',
                     'アクセス数などの統計情報のみ', 'Google フォーム']:
            with self.subTest(word=word):
                self.assertIn(word, text)

    def test_問い合わせ先は_問い合わせの節にまとめてある(self):
        contact = element(self.modal, 'contact-section')
        self.assertIn('プライバシーに関するお問い合わせ', text_of(contact))
        self.assertIn('docs.google.com/forms', contact)
        # プライバシーの節には、連絡先を重ねて書かない
        self.assertNotIn('ご連絡ください', text_of(element(self.modal, 'privacy-section')))

    def test_プライバシーの節に書いた保存項目が_実際に保存している項目と合っている(self):
        # 説明は「3つ」。保存に使う名前が増減したら、説明も直す
        html = read_template()
        literal = set(re.findall(r"localStorage\.(?:getItem|setItem)\(\s*'([^']+)'", html))
        named = set(re.findall(r"localStorage\.(?:getItem|setItem)\(\s*([A-Z_]+)\b", html))
        constants = {re.search(r"const\s+" + n + r"\s*=\s*'([^']+)'", html).group(1) for n in named}
        self.assertEqual(literal | constants, {'br_guide_seen_v1', 'br_pwa_dismissed_v1', 'br_visit_count_v1'})
        self.assertIn('の3つです', text_of(element(self.modal, 'privacy-section')))

    def test_解析や広告や外部への送信の仕組みが入っていない(self):
        # プライバシーの節で「入れていません」「送信しません」と書いている内容
        html = read_template()
        for needle in ['googletagmanager', 'google-analytics', 'adsbygoogle', 'googlesyndication',
                       'cloudflareinsights', 'sendBeacon', 'XMLHttpRequest', 'document.cookie']:
            with self.subTest(needle=needle):
                self.assertNotIn(needle, html)
        self.assertEqual(re.findall(r'\bfetch\(', html), [])


class PlayerTest(unittest.TestCase):
    """動画プレイヤーの置き方が、YouTube の埋め込みプレイヤーの決まりに合っていること。"""

    def setUp(self):
        self.html = read_template()
        self.modal = element(self.html, 'yt-modal')

    def test_プレイヤーの下に_利用規約へのリンクがある(self):
        after_player = self.modal.split('id="yt-video-wrap"', 1)[1]
        after_player = after_player.split('</iframe>', 1)[1]
        self.assertIn(f'href="{YOUTUBE_TERMS_URL}"', after_player)

    def test_プレイヤーの高さが200pxを下回らない(self):
        wrap = re.search(r'<div id="yt-video-wrap"[^>]*>', self.modal).group(0)
        self.assertRegex(wrap, r'min-height:\s*200px')

    def test_押すまでYouTubeに接続せず_自動再生もしない(self):
        iframe = re.search(r'<iframe id="yt-iframe"[^>]*>', self.modal).group(0)
        self.assertIn('src="about:blank"', iframe)
        embed_urls = re.findall(r'https://www\.youtube\.com/embed/[^"\'`<>\s]*', self.html)
        self.assertTrue(embed_urls)
        for url in embed_urls:
            self.assertNotIn('autoplay', url)

    def test_参照元をYouTubeに伝える設定になっている(self):
        iframe = re.search(r'<iframe id="yt-iframe"[^>]*>', self.modal).group(0)
        self.assertIn('referrerpolicy="strict-origin-when-cross-origin"', iframe)


class GuideTest(unittest.TestCase):
    def test_使い方の末尾に_免責事項への同意の一文がある(self):
        guide = element(read_template(), 'guide-modal')
        note = element(guide, 'guide-consent-note')
        self.assertIn('免責事項', text_of(note))
        self.assertIn('同意', text_of(note))


class ExcludedMemberTest(unittest.TestCase):
    """ご本人のガイドラインにより載せていない人の、理由とリンクの出し方。"""

    def setUp(self):
        self.html = read_template()

    def test_除外の印と理由とURLを_メンバーの情報として読む(self):
        for needle in ['excluded: Boolean(r[8])', "excludeReason: String(r[9] || '')", 'guidelineUrl:']:
            with self.subTest(needle=needle):
                self.assertIn(needle, self.html)
        # リンクにするのは http か https の URL だけ
        self.assertIn("/^https?:\\/\\//.test(String(r[10] || ''))", self.html)

    def test_理由の文は_シートの文を無害化して出し_ガイドラインへリンクする(self):
        fn = self.html[self.html.index('function noLogReasonHtml(m)'):]
        fn = fn[:fn.index('\n      }\n') + 1]
        self.assertIn('escapeHtml(reason)', fn)
        self.assertIn('href="${escapeHtml(m.guidelineUrl)}"', fn)
        self.assertIn('rel="noopener noreferrer"', fn)
        self.assertIn('本人視点の記録は掲載していません。ほかの人の記録には登場します。', fn)

    def test_記録がない方の札は_選択ではなく詳細を開く(self):
        # 記録のある方の札（data-mem-id）と分け、選択の処理が拾わないようにする
        chips = self.html[self.html.index('const cardsHtml = list.map('):]
        chips = chips[:chips.index("`)).join('');")]
        info_chip, normal_chip = chips.split('` : `')
        self.assertIn('m.eventCount === 0 ? `', info_chip)
        self.assertIn('data-mem-info-id="${escapeHtml(m.id)}"', info_chip)
        self.assertNotIn('data-mem-id=', info_chip)
        self.assertIn('aria-haspopup="dialog"', info_chip)
        self.assertIn('aria-controls="member-info-panel"', info_chip)
        self.assertIn('${noLogShortLabel(m)}', info_chip)
        self.assertIn('data-mem-id="${escapeHtml(m.id)}"', normal_chip)
        self.assertIn("b.addEventListener('click', () => openMemberInfo(b.dataset.memInfoId, b));", self.html)

    def test_札の注記は_主張を弱めた短い文にする(self):
        self.assertIn("m.excluded ? 'ガイドラインにより掲載なし' : '本人視点の記録なし'", self.html)
        self.assertNotIn('本人視点の記録は掲載なし', self.html)

    def test_絞り込みの欄の下に_理由を常に出さない(self):
        self.assertNotIn('member-exclusion-notes', self.html)

    def test_詳細パネルは_絞り込みの画面の中に置く(self):
        # 別のモーダルを重ねず、絞り込みのモーダルの中に重ねる（選びかけの条件を消さないため）
        modal = element(self.html, 'filter-modal')
        panel = element(self.html, 'member-info-panel')
        self.assertIn(panel, modal)
        self.assertIn('role="dialog"', panel[:200])
        for needle in ['id="member-info-title"', 'id="member-info-body"', 'id="btn-close-member-info"', 'aria-label="詳細を閉じる"']:
            with self.subTest(needle=needle):
                self.assertIn(needle, panel)
        # .hidden より強い指定（display: flex）を持つので、隠すための指定も要る
        self.assertIn('#member-info-panel.hidden { display: none; }', self.html)
        self.assertIn("el('member-info-body').innerHTML = noLogReasonHtml(m);", self.html)

    def test_詳細パネルは_Esc_と外のタップで_パネルだけを閉じる(self):
        # Esc は、絞り込みを閉じる前に、開いている詳細パネルを閉じる
        keydown = self.html[self.html.index("if (e.key === 'Escape') {"):]
        self.assertLess(keydown.index('if (isMemberInfoOpen()) { closeMemberInfo(); return; }'),
                        keydown.index("closeModal('filter-modal')"))
        self.assertIn("if (e.target === el('member-info-panel')) closeMemberInfo();", self.html)
        # 絞り込みを閉じるときは、詳細パネルも閉じておく（次に開いたときに残さない）
        self.assertIn("if (modalId === 'filter-modal') closeMemberInfo(false);", self.html)

    def test_記録がない理由を_固定の文で決め打ちしていない(self):
        # YouTube 以外での配信、という文は1か所（定数）だけにし、表示は理由ごとに出し分ける
        self.assertEqual(self.html.count('YouTube 以外（Twitch・OPENREC）での配信のため'), 1)
        self.assertGreaterEqual(self.html.count('noLogReasonHtml('), 4)  # 定義・段落・詳細カード・詳細パネル
        self.assertGreaterEqual(self.html.count('noLogGroupsHtml('), 3)  # 定義・タイムラインの帯・空の案内

    def test_使い方の人数と件数は_データから入れる(self):
        guide = element(self.html, 'guide-modal')
        for stat in ['days', 'members', 'logged', 'landmarks', 'events']:
            with self.subTest(stat=stat):
                self.assertIn(f'data-stat="{stat}"', guide)
        self.assertIn('updateGuideStats();', self.html)
        # 数字は、入れ替えられる場所（data-stat の付いた要素）の中だけに書く
        self.assertRegex(guide, r'参加<span data-stat="members">\d+</span>名（うち本人視点の記録<span data-stat="logged">\d+</span>名）')
        self.assertRegex(guide, r'記録がある<span data-stat="logged">\d+</span>名')


class NarrowScreenTest(unittest.TestCase):
    """幅の狭い画面で折り返さないよう、短い名前・短い文に切り替える作りになっていること。"""

    def setUp(self):
        self.html = read_template()

    def short_label(self, element_id):
        fragment = element(self.html, element_id)
        m = re.search(r'<span class="label-short">([^<]*)</span>', fragment)
        self.assertIsNotNone(m, f'{element_id} に短い名前がありません')
        long_m = re.search(r'<span class="label-long">([^<]*)</span>', fragment)
        self.assertIsNotNone(long_m, f'{element_id} に長い名前がありません')
        return long_m.group(1), m.group(1)

    def test_幅の狭い画面では短いほうだけを出す決まりがある(self):
        css = re.sub(r'\s+', ' ', self.html)
        self.assertRegex(css, r'\.label-short \{ display: none; \}')
        self.assertRegex(css, r'@media \(max-width: 519px\) \{ \.label-long \{ display: none; \} \.label-short \{ display: inline; \}')

    def test_折り返していた箇所に_短い名前がある(self):
        for element_id in ['ai-summary-note', 'btn-guide-open-disclaimer', 'btn-guide-copy-state-url']:
            with self.subTest(element_id=element_id):
                long_label, short_label = self.short_label(element_id)
                self.assertLess(len(short_label), len(long_label))

    def test_名前を短くしたボタンは_読み上げ用に長い名前を持つ(self):
        for element_id in ['btn-guide-open-disclaimer', 'btn-guide-copy-state-url']:
            with self.subTest(element_id=element_id):
                tag = re.search(r'<button id="' + element_id + r'"[^>]*>', self.html).group(0)
                self.assertRegex(tag, r'aria-label="[^"]+"')

    def test_地図のボタンの行は_3つの切り替えだけで_名前を短くしていない(self):
        bar = element(self.html, 'map-controls-bar')
        buttons = re.findall(r'<button id="([^"]+)"[^>]*>([^<]*)</button>', bar)
        self.assertEqual(buttons, [
            ('btn-toggle-trails', '移動ルートを表示'),
            ('btn-toggle-labels', '地名を表示'),
            ('btn-toggle-legend', '凡例を表示'),
        ])

    def test_拠点の表示数の切り替えは_なくしてある(self):
        for needle in ['btn-toggle-all-lm', 'showAllLandmarks']:
            with self.subTest(needle=needle):
                self.assertNotIn(needle, self.html)

    def test_凡例は_ボタンで表示と非表示を切り替えられる(self):
        viewport = element(self.html, 'map-viewport')
        legend = element(viewport, 'map-legend')
        self.assertIn('人の色（役職）', text_of(legend))
        self.assertIn('※', text_of(legend))
        # 最初は表示しておき、ボタンで隠す
        self.assertNotIn('hidden', re.search(r'<div id="map-legend"[^>]*>', legend).group(0).split('class="')[1].split('"')[0].split())
        self.assertIn("el('map-legend').classList.toggle('hidden', !state.showLegend);", self.html)
        self.assertRegex(self.html, r'showLegend: true,')

    def test_拡大縮小のボタンは_ボタンの行ではなく地図の中にある(self):
        bar = element(self.html, 'map-controls-bar')
        viewport = element(self.html, 'map-viewport')
        zoom = element(viewport, 'map-zoom-controls')
        self.assertNotIn('btn-zoom-', bar)
        for button_id in ['btn-zoom-out', 'btn-zoom-reset', 'btn-zoom-in']:
            with self.subTest(button_id=button_id):
                self.assertIn(f'id="{button_id}"', zoom)
        # 地図の左上に重ねる
        tag = re.search(r'<div id="map-zoom-controls"[^>]*>', zoom).group(0)
        for cls in ['absolute', 'top-2', 'left-2']:
            self.assertIn(cls, tag)

    def test_倍率を変えていない間は_拡大縮小を控えめに表示する(self):
        css = re.sub(r'\s+', ' ', self.html)
        self.assertRegex(css, r'#map-zoom-controls button \{ opacity: 0\.45;')
        self.assertRegex(css, r'#map-zoom-controls\[data-zoomed="true"\] button, #map-zoom-controls button:focus-visible \{ opacity: 1; \}')
        # マウスを重ねたときに濃くするのは、マウスがある環境だけ（スマホでは濃いまま残るため）
        self.assertRegex(css, r'@media \(hover: hover\) \{ #map-zoom-controls:hover button \{ opacity: 1; \} \}')
        # 倍率が変わったかどうかは、地図の表示を更新する処理が伝える
        self.assertIn("el('map-zoom-controls').dataset.zoomed = String(Math.abs(z - 1) >= 0.005);", self.html)

    def test_拡大縮小のボタンを押しても_地図のドラッグが始まらない(self):
        self.assertIn("e.target.closest('#map-overlap-picker, #map-roaming-wrap, #map-zoom-controls')", self.html)

    def test_プレイヤーの下の説明文は_1文を1行ずつにしてある(self):
        note = element(self.html, 'yt-modal-note')
        self.assertEqual(len(re.findall(r'<span class="block">', note)), 2)
        self.assertIn(YOUTUBE_TERMS_URL, note)


if __name__ == '__main__':
    unittest.main()
