# 仕組みと、自分で動かす手順

アプリの紹介は [README](../README.md) にあります。ここには、同じ仕組みを自分で動かす人のための手順をまとめています。

出来事やメンバーなどの実データは Google スプレッドシートで管理し、このリポジトリには入れません。
リポジトリにあるのは列の定義（ヘッダーだけの CSV）で、デプロイのたびにスプレッドシートから取得してビルドします。

```mermaid
flowchart LR
  sheet[Google スプレッドシート] -->|scripts/fetch_data.py<br>取得して検証| local[data-local/<br>git 管理外]
  local -->|scripts/build.py| html[public/index.html<br>git 管理外]
  html -->|wrangler deploy| cf[Cloudflare Workers]
  classDef box fill:#1e293b,stroke:#94a3b8,color:#f8fafc
  class sheet,local,html,cf box
```

## 初回だけ行う設定

スプレッドシートは非公開のまま、読み取り専用のサービスアカウントで取得します。サービスアカウントの鍵は作りません。GitHub Actions は OIDC で、ローカルは自分の Google アカウントで、このサービスアカウントとして認証します。

手順 1・4・6 の gcloud コマンドは、同じターミナルで上から順に実行します。gcloud には、Google Cloud プロジェクトの持ち主のアカウントでログインしておきます（Cloud Shell でも実行できます）。最初に、プロジェクト ID とサービスアカウントのメールアドレスを変数に入れます。

```bash
export PROJECT_ID="プロジェクトID" SA_EMAIL="sheet-reader@プロジェクトID.iam.gserviceaccount.com"
```

### 1. Google Cloud でサービスアカウントを作る

必要な API を有効にします。

```bash
gcloud services enable sheets.googleapis.com iamcredentials.googleapis.com sts.googleapis.com --project "$PROJECT_ID"
```

サービスアカウントを作ります。ロールの付与は不要で、鍵も作りません。

```bash
gcloud iam service-accounts create sheet-reader --project "$PROJECT_ID" --display-name "beginninggta sheet reader"
```

### 2. スプレッドシートをサービスアカウントに共有する

スプレッドシートの「共有」に、サービスアカウントのメールアドレス（`$SA_EMAIL` の値）を**閲覧者**で追加します。

### 3. タブと列の対応を `data/sheets.json` で確かめる

`data/sheets.json` は、ビルドが読む表（`data/<表の名前>.csv` の列）を、スプレッドシートのどのタブ・どの列から作るかの対応です。いまのスプレッドシートに合わせてあるので、タブ名や列名を変えたときだけ直します。

```json
{
  "members":    { "tab": "members",    "columns": { "id": "member_id", "name": "character_name", "player": "player_name", "color": "color_hex", "org": "affiliation" }, "optional": ["excluded", "exclusion_reason", "guideline_url"] },
  "landmarks":  { "tab": "landmarks",  "columns": { "id": "landmark_id", "postal": "postal_code", "x": "map_x", "y": "map_y" } },
  "day_dates":  { "tab": "Day*", "unique": true },
  "highlights": { "tab": "highlights", "columns": { "time": "time_jst" }, "optional": ["tier"] },
  "events":     { "tab": "Day*",       "columns": { "time": "time_jst", "member_name": "character_name", "desc": "description", "yt_vid": "jump_url", "yt_sec": "video_seconds" } },
  "streams":    { "tab": "streams",    "columns": { "start": "stream_start_jst", "length": "video_length" } }
}
```

- `tab` はタブ名です。`Day*` は「Day1」「Day2」…のように日ごとに分かれたタブをまとめて指し、`*` の数字を日の番号として読みます。大文字と小文字・全角と半角・空白の違いは無視します。
- `columns` には、名前がシートと違う列だけを「CSV の列名: シートの列名」で書きます。シートの列の並び順は自由で、使わない列やタブがあっても構いません。
- `optional` は、シートになくてもよい列です。ない場合は空欄になります（`tier` が空欄のハイライトは、ビルドで 2 として扱われます）。
- `unique` を `true` にすると、同じ内容の行を1つにまとめます。日付の表（`day_dates`）は、Day のタブの `day` と `date` からこの方法で作ります。

スプレッドシートの値は、ビルドが読める形に次のとおり整えます。

| 列 | シートでの書き方 | 取得後 |
|---|---|---|
| 時刻（`time_jst`、`stream_start_jst`） | `18:04:00` | `18:04` |
| 秒数（`video_seconds`） | `21,725` | `21725` |
| 動画（`jump_url`） | `https://www.youtube.com/watch?v=動画ID&t=30s` | 動画 ID |
| 共演者（`with_members`） | `-`、`なし` | 空欄 |
| 除外の印（`excluded`） | チェックボックスのオン、`TRUE`、`○` | `TRUE` |

#### 本人の視点の出来事を載せないメンバーを決める

配信者のガイドラインに沿うために、ある方の視点の出来事をアプリに載せない場合は、`members` タブの次の3列に書きます。Day のタブの行は消さずに残します。

| 列 | 書くこと |
|---|---|
| `excluded` | 載せない方の行だけ、チェックボックスをオンにする（`TRUE` や `○` でもよい） |
| `exclusion_reason` | 載せない理由。「〜のため」で終わる形で書く。例: `ガイドラインで AI の利用が禁止されているため` |
| `guideline_url` | 理由の根拠になるガイドラインのページの URL（なければ空欄） |

- 取得のときに、印がある方の視点の出来事を `events` から外します。外した行数は、取得のログに出ます。
- ほかの方の出来事に共演者として出てくる分は残ります。アプリでは、YouTube 以外で配信していた方と同じく「本人視点の記録がないメンバー」として扱います。
- 絞り込みのメンバー欄では、札に「ガイドラインにより掲載なし」と出ます。札を押すと、「（理由）、本人視点の記録は掲載していません。」という文と、ガイドラインへのリンクが開きます。同じ文は、その方を選んだときのタイムラインにも出ます。
- 印があるのに理由が空欄のとき、URL が `http` で始まらないときは、取得がエラーで止まります。
- 3列ともシートになければ、だれも除外しません。

#### 配信していない時間に、人を出さない

`streams` タブの、配信ごとの開始時刻と動画の長さから、配信していた時間を決めます。絞り込んだときの「場所と時間の帯」と地図は、配信を終えたあとや、配信を切って再開するまでの間には、その人を出しません。

| 列 | 書くこと |
|---|---|
| `member_id` | 配信した人の ID |
| `video_id` | YouTube の動画 ID（URL でもよい） |
| `stream_start_jst` | 配信を始めた時刻。`18:03:20` や `18:03`。深夜は `0:30` でも `24:30` でもよい |
| `video_length` | 動画の長さ。`5:41:23`（時:分:秒） |

- 終了時刻は、開始時刻に動画の長さを足して出します。
- この3つの欄がそろわない行は、取得を止めずに外します。外した行数は、取得のログに出ます。
- 載っていない動画は、最初の出来事から、最後の出来事の5分あとまでを配信していた時間とみなします。
- 除外の印がある方の行は、取得のときに外します。ビルドも、出来事で使っている動画の時刻だけをアプリに入れます。

### 4. GitHub Actions から鍵なしで認証できるようにする

GitHub が発行する OIDC トークンを、Google Cloud が受け付けるようにします（Workload Identity Federation）。

受け口になるプールを作ります。

```bash
gcloud iam workload-identity-pools create github --project "$PROJECT_ID" --location global --display-name "GitHub Actions"
```

プロバイダーを作ります。`--attribute-condition` が、受け付ける相手を**このリポジトリの main ブランチだけ**に絞る条件です。この条件を外すと、ほかのリポジトリからも認証できてしまいます。

```bash
gcloud iam workload-identity-pools providers create-oidc beginninggta-timeline \
  --project "$PROJECT_ID" --location global --workload-identity-pool github \
  --issuer-uri "https://token.actions.githubusercontent.com" \
  --attribute-mapping "google.subject=assertion.sub,attribute.repository_id=assertion.repository_id,attribute.ref=assertion.ref" \
  --attribute-condition "assertion.repository_id == '1517883735' && assertion.ref == 'refs/heads/main'"
```

`1517883735` は、このリポジトリ（cohalz/beginninggta-timeline）の数値 ID です。名前ではなく ID で絞るので、同じ名前のリポジトリを別に作られても通りません。リポジトリを作り直したときは、`gh api repos/cohalz/beginninggta-timeline --jq .id` で調べ直します。

プールから来た相手が、サービスアカウントとして動けるようにします。

```bash
export POOL_NAME="$(gcloud iam workload-identity-pools describe github --project "$PROJECT_ID" --location global --format 'value(name)')"
```

```bash
gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" \
  --project "$PROJECT_ID" \
  --role roles/iam.workloadIdentityUser \
  --member "principalSet://iam.googleapis.com/${POOL_NAME}/attribute.repository_id/1517883735"
```

プロバイダーの名前を表示します。次の手順で GitHub に登録します。

```bash
gcloud iam workload-identity-pools providers describe beginninggta-timeline --project "$PROJECT_ID" --location global --workload-identity-pool github --format "value(name)"
```

設定の反映には最大5分かかります。

### 5. GitHub に Secrets を登録する

リポジトリの **Settings → Secrets and variables → Actions** の **Secrets** に、次の5つを登録します。Google Cloud の識別子も Secrets に置くのは、だれでも読める Actions のログで伏せ字にするためです。

| 名前 | 値 |
|---|---|
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | 手順4の最後に表示したプロバイダーの名前（`projects/数字/locations/global/workloadIdentityPools/github/providers/beginninggta-timeline`） |
| `GCP_SERVICE_ACCOUNT` | サービスアカウントのメールアドレス |
| `SHEET_ID` | スプレッドシートの ID（URL の `/d/` と `/edit` の間の文字列） |
| `CLOUDFLARE_API_TOKEN` | Cloudflare で発行した「Edit Cloudflare Workers」権限のトークン |
| `CLOUDFLARE_ACCOUNT_ID` | Cloudflare のアカウント ID |

### 6. ローカルで認証する

自分の Google アカウントが、サービスアカウントとして動けるようにします。

```bash
gcloud iam service-accounts add-iam-policy-binding "$SA_EMAIL" --project "$PROJECT_ID" --role roles/iam.serviceAccountTokenCreator --member "user:自分のGoogleアカウントのメールアドレス"
```

ブラウザでログインし、ローカル用の認証情報を作ります。`CLOUDSDK_CONFIG` で保存先を分けているのは、ふだん使っている gcloud の認証情報（`~/.config/gcloud/`）を上書きしないためです。

```bash
CLOUDSDK_CONFIG=~/.config/gcloud-beginninggta gcloud auth application-default login --impersonate-service-account "$SA_EMAIL"
```

`.env` を作り、`SHEET_ID` を書きます。認証情報は、上の保存先にあるものを取得スクリプトが自動で使うので、`.env` に書くのは `SHEET_ID` だけです。`.env` は git 管理外です。

```bash
cp .env.example .env
```

## ローカルで確認する

スプレッドシートのデータを `data-local/` に取得し、ビルドして、ブラウザで開きます。

```bash
uv run --with-requirements requirements.txt scripts/fetch_data.py
```

```bash
python3 scripts/build.py
```

```bash
python3 -m http.server 8000 --directory public
```

http://localhost:8000/ を開くと、取得したデータで動くアプリを確認できます。

- uv を使わない場合は、`python3 -m venv .venv` と `.venv/bin/pip install -r requirements.txt` のあと、`.venv/bin/python scripts/fetch_data.py` で取得します。
- 取得のたびに、表ごとの行数と前回からの増減を表示します。取得した CSV は `data-local/` で開いて確かめられます。
- `data-local/` を書き換えずに確かめたいときは、取得に `--out-dir 書き出し先のフォルダ` を付けます。そのフォルダを `python3 scripts/build.py --data-dir` に渡せば、ビルドまで試せます。
- ビルドすると `public/sw.js` のキャッシュ名が書き換わります。この差分はコミットしなくて構いません。

## デプロイする

GitHub Actions が、テスト → スプレッドシートの取得と検証 → ビルド → Cloudflare Workers へのデプロイを行います。動くのは次の2つの場合です。

- `main` ブランチに push したとき
- GitHub の **Actions → Build and Deploy to Cloudflare Workers → Run workflow** で手動実行したとき

スプレッドシートを直しただけでは反映されません。直したあとは手動実行してください。手動実行のブランチは `main` を選びます。ほかのブランチは Google Cloud の認証の条件に合わず、取得で止まります。

ローカルからデプロイする場合は、取得とビルドのあとに次を実行します。

```bash
npx wrangler deploy
```

## 取得で止まる場合

次のどれかに当たると、取得はエラーで終わり、デプロイもビルドも行いません。公開中のサイトは前のまま残ります。

- `data/sheets.json` に書いたタブが見つからない（エラーに、スプレッドシートにあるタブ名の一覧が出ます）
- タブの1行目に、必要な列が足りない
- データが1行もない表がある
- 日ごとのタブの `day` 列が、タブ名の日と違う行がある
- 時刻・秒数・動画の URL・日付・座標が、読める形になっていない行がある（エラーに、タブ名・行番号・列名が出ます）
- メンバーや拠点の ID が重複している、同じ日に日付が2つある
- スプレッドシートがサービスアカウントに共有されていない、`SHEET_ID` が違う、Google Sheets API が無効
- Google の認証に失敗した（プロバイダーの条件に合わない、サービスアカウントへの権限の付与がない、ローカルの認証情報の期限切れ）

シートの列名を変えたときは `data/sheets.json` を直します。アプリで使う項目を増やすときは、`data/<表の名前>.csv` の1行目と `scripts/build.py` も合わせて直します。

## フォルダ構成

- `data/` — 列の定義とタブの対応。**実データは置きません**
  - `events.csv` `members.csv` `landmarks.csv` `highlights.csv` `day_dates.csv` `streams.csv` — ヘッダー行だけの CSV
  - `sheets.json` — 表ごとの、スプレッドシートのタブと列の対応
  - `events_extra/` — ここに置いた CSV は、ビルド時に events へ合流します。置いた CSV は git に入るので、データをリポジトリに入れたくない場合はスプレッドシートに追記してください
- `data-local/` — スプレッドシートから取得した実データ（git 管理外）
- `src/template.html` — アプリ本体のテンプレート（UI を変えるときだけ編集）。埋め込んでいる Tailwind CSS の、CSS の先頭にあるライセンス表記は、消さずに残します
- `scripts/fetch_data.py` — スプレッドシートを取得・検証し、`data-local/` に CSV を書き出す
- `scripts/build.py` — `data-local/` の CSV を検証・圧縮し、`public/index.html` と `public/sw.js` のキャッシュ名を生成
- `scripts/find_gaps.py` — 空白ギャップと共演抜けを優先度順に `gap_targets.csv` へ出力
- `tests/` — `python3 -m unittest discover -s tests` で実行するテスト。Google には接続しません
- `public/` — Cloudflare Workers で配信する静的ファイル。`index.html` はビルドで作るため git 管理外
- `.github/workflows/deploy.yml` — GitHub Actions のビルドとデプロイの設定
- `docs/development.md` — このファイル。アプリの紹介は `README.md`

## 抜けイベント候補（gap_targets.csv）を再集計する場合

取得のあとに実行します。

```bash
python3 scripts/find_gaps.py
```
