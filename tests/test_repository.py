"""
リポジトリを公開するための決まりのテスト。
- デプロイの設定: 外部の操作では動かず、ログに Google Cloud の識別子が出ない書き方になっている
- ライセンス: コードのライセンスと、その範囲が書かれている
- README: 開発者でない人にも、何のアプリかが分かる短い紹介にする。手順は docs/development.md に置く
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts):
    with open(os.path.join(ROOT, *parts), 'r', encoding='utf-8') as f:
        return f.read()


def local_links(markdown):
    """Markdown の中の、リポジトリの中を指すリンクと画像の行き先（ページの中の位置を指すものは除く）。"""
    targets = re.findall(r'\]\(([^)\s]+)\)', markdown)
    return [t for t in targets if not t.startswith(('http://', 'https://', '#'))]


class DeployWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.yml = read('.github', 'workflows', 'deploy.yml')

    def test_動くのは_mainへのpushと手動実行だけ(self):
        # 公開したリポジトリで、外部の人の PR をきっかけに動くと、鍵を使う処理を悪用されるおそれがある
        on_block = self.yml[self.yml.index('\non:\n'): self.yml.index('\njobs:\n')]
        self.assertEqual(re.findall(r'^  (\w+):', on_block, flags=re.M), ['push', 'workflow_dispatch'])
        self.assertIn('    branches:\n      - main\n', on_block)
        self.assertNotIn('pull_request', self.yml)

    def test_権限は_読み取りとOIDCのトークンだけ(self):
        block = self.yml[self.yml.index('    permissions:\n'): self.yml.index('    steps:\n')]
        self.assertEqual(re.findall(r'^      ([\w-]+): (\w+)', block, flags=re.M),
                         [('contents', 'read'), ('id-token', 'write')])

    def test_外から渡す値は_すべてSecretsから受け取る(self):
        # Variables の値は、公開されるログにそのまま出る。識別子も Secrets に置いて、ログでは伏せ字にする
        self.assertNotIn('vars.', self.yml)
        for name in ['GCP_WORKLOAD_IDENTITY_PROVIDER', 'GCP_SERVICE_ACCOUNT', 'SHEET_ID',
                     'CLOUDFLARE_API_TOKEN', 'CLOUDFLARE_ACCOUNT_ID']:
            with self.subTest(name=name):
                self.assertIn('${{ secrets.' + name + ' }}', self.yml)

    def test_認証のアクションに_プロジェクトのIDを環境変数へ出させない(self):
        # 既定では、プロジェクトの ID が後のステップの環境変数になり、ログに出る
        self.assertIn('          export_environment_variables: false\n', self.yml)
        # 認証情報のファイルの場所は、取得のステップに直接渡す
        self.assertIn('        id: auth\n', self.yml)
        self.assertIn('          GOOGLE_APPLICATION_CREDENTIALS: ${{ steps.auth.outputs.credentials_file_path }}\n', self.yml)


class LicenseTest(unittest.TestCase):
    def test_MIT_Licenseのファイルがある(self):
        text = read('LICENSE')
        self.assertTrue(text.startswith('MIT License\n'))
        self.assertRegex(text, r'\nCopyright \(c\) \d{4} cohalz\n')
        self.assertIn('Permission is hereby granted, free of charge', text)
        self.assertIn('THE SOFTWARE IS PROVIDED "AS IS"', text)

    def test_READMEに_ライセンスと_その範囲を書く(self):
        readme = read('README.md')
        section = readme[readme.index('\n## ライセンス\n'):]
        self.assertIn('[MIT License](LICENSE)', section)
        # データはリポジトリになく、ライセンスの対象でもないことを書く
        self.assertIn('このリポジトリに含まれず', section)
        # 埋め込んでいるライブラリと、そのライセンスも書く
        self.assertIn('Tailwind CSS', section)


class ReadmeTest(unittest.TestCase):
    """README は、開発者でない人にも、何のアプリで、どこで使えるかが分かる短い紹介にする。"""

    def setUp(self):
        self.readme = read('README.md')

    def section(self, heading):
        start = self.readme.index(f'\n## {heading}\n')
        end = self.readme.find('\n## ', start + 1)
        return self.readme[start: end if end != -1 else len(self.readme)]

    def test_最初の段落で_何のアプリかと_非公式であることが分かる(self):
        first = self.readme.split('\n\n')[1]
        self.assertIn('ビギニングラセフ', first)
        self.assertIn('地図とタイムライン', first)
        self.assertIn('非公式', first)

    def test_本番のリンクが_最初の見出しより前にある(self):
        head = self.readme[:self.readme.index('\n## ')]
        self.assertIn('https://beginninggta.cohalz.workers.dev/', head)

    def test_できることを_アプリの言葉で並べる(self):
        features = self.section('できること')
        # ボタンや画面に出ている言葉を使う（読んだ人が、アプリの中で見つけられるように）
        for word in ['動画で見る', 'ハイライト', '絞り込', 'リンク']:
            with self.subTest(word=word):
                self.assertIn(word, features)

    def test_アプリについての注意を書く(self):
        about = self.section('このアプリについて')
        for word in ['非公式', 'Gemini', 'YouTube', 'ガイドライン', '誤りを報告']:
            with self.subTest(word=word):
                self.assertIn(word, about)

    def test_ガイドラインの対応は_アプリの免責事項と同じ文で書く(self):
        # 言い換えると、アプリの説明と食い違う。免責事項の文を、そのまま使う
        about = self.section('このアプリについて')
        template = read('src', 'template.html')
        for sentence in [
            '参加配信者様が公開されているガイドラインを確認し、それに沿って掲載しています。',
            'ガイドラインで AI の利用が認められていない方については、ご本人視点の記録を掲載していません。',
            'ガイドラインを確認できていない方もいらっしゃいます。',
        ]:
            with self.subTest(sentence=sentence):
                self.assertIn(sentence, about)
                self.assertIn(sentence, template)

    def test_リポジトリにデータがないことを書く(self):
        self.assertIn('データは、入っていません', self.section('このリポジトリについて'))

    def test_手順は_READMEに置かず_別のファイルへ案内する(self):
        self.assertIn('[docs/development.md](docs/development.md)', self.readme)
        for heading in ['初回だけ行う設定', 'ローカルで確認する', 'デプロイする', 'フォルダ構成']:
            with self.subTest(heading=heading):
                self.assertNotIn(f'## {heading}', self.readme)
        # ひと目で読める量に保つ
        self.assertLessEqual(len(self.readme.splitlines()), 50)

    def test_画像とリンクは_リポジトリにあるファイルを指す(self):
        links = local_links(self.readme)
        self.assertIn('public/og-image.png', links)
        for path in links:
            with self.subTest(path=path):
                self.assertTrue(os.path.exists(os.path.join(ROOT, path)), f'{path} がありません')


class DevelopmentDocTest(unittest.TestCase):
    """docs/development.md は、仕組みと、自分で動かす人のための手順。"""

    def setUp(self):
        self.doc = read('docs', 'development.md')

    def test_手順の節がそろっている(self):
        for heading in ['## 初回だけ行う設定', '## ローカルで確認する', '## デプロイする',
                        '## 取得で止まる場合', '## フォルダ構成']:
            with self.subTest(heading=heading):
                self.assertIn(f'\n{heading}\n', self.doc)

    def test_GitHubに登録する値は_すべてSecretsと書く(self):
        section = self.doc[self.doc.index('\n### 5. '): self.doc.index('\n### 6. ')]
        self.assertNotIn('Variables', section)
        for name in ['GCP_WORKLOAD_IDENTITY_PROVIDER', 'GCP_SERVICE_ACCOUNT', 'SHEET_ID',
                     'CLOUDFLARE_API_TOKEN', 'CLOUDFLARE_ACCOUNT_ID']:
            with self.subTest(name=name):
                self.assertIn(f'| `{name}` |', section)

    def test_リンクは_あるファイルを指す(self):
        for path in local_links(self.doc):
            with self.subTest(path=path):
                self.assertTrue(os.path.exists(os.path.join(ROOT, 'docs', path)), f'{path} がありません')

    def test_スクリプトの案内は_このファイルの節を指す(self):
        # 取得のエラーや .env.example は、「どのファイルの、どの節を見ればよいか」を添えて案内する
        for parts in [('scripts', 'fetch_data.py'), ('.env.example',)]:
            text = read(*parts)
            with self.subTest(file='/'.join(parts)):
                self.assertNotIn('README の「', text)
                sections = re.findall(r'docs/development\.md の「([^」]+)」', text)
                self.assertTrue(sections)
                for name in sections:
                    self.assertIn(f'\n### {name}\n', self.doc)


if __name__ == '__main__':
    unittest.main()
