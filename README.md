# Naxus RealWorld Example App

[Report an issue / 不具合・改善の報告](https://github.com/naxus-lang/naxus-docs/issues) · 公開できる最小例と対象リポジトリを記載してください。

M27 で [Angular・NestJS 版](https://github.com/motora-dev/angular-nestjs-realworld-example-app) の全機能を Naxus Web、Naxus Native、PostgreSQL に移植します。M27.5 では[認証とセッション](docs/auth.md)を PostgreSQL に接続し、[記事の作成・編集・削除と再送](docs/articles.md)で本人と権限を再確認します。ローカル起動では隔離した署名発行者と一時 DB を使います。Google への実接続と外部配備は未検証です。M27.6 では[サーバーの全27操作](docs/server.md)を接続しました。M27.7 の[Web 共通部](docs/web.md)では直接 URL、履歴、本人確認、通信中表示、通知と共通エラーを扱います。M27.8 で[各画面とフォーム](docs/web.md#入力と操作)を接続しました。M27.9 の[ルート単位の初期 HTML と接続](docs/initial.md)には Node.js 26 と同じ Naxus Web ビルドを使います。M27.10 の[英日表示、記事と解析](docs/content.md)は /ja と /en で確認できます。M27.11 の[統合と障害復旧](docs/recovery.md)では DB の停止・復帰、本人交代と再送後の最新版を確認します。

## M32 の画面登録とビルド

[4メンバーの組み立て](https://github.com/naxus-lang/naxus-docs/issues/126)に対応する開発 SDK を PATH に設定し、リポジトリ直下から実行します。API と Web は個別にビルドできます。

    naxus --package server build
    naxus --package server build --release
    naxus --package client check
    naxus --package client build
    naxus --package client build --release
    naxus --package client debug

`apps/client/main.nx` の `@WebApplication` が登録した画面から、Native 実行ファイルとブラウザ用 JS が同時に生成されます。HTML の描画先は `<app-root>` です。パス引数の型は `apps/client/app-routes.nx` の各ページに指定し、画面では `ActivatedRoute` を注入して参照します。`apps/server` は別にビルドします。

出力先は `.naxus/out/<パッケージ>/<debug または release>/` です。API の実行ファイルは `server` です。Web は `client`、`main.mjs` と Debug のマップを生成し、SDK が次のファイルを `.naxus-web/` にまとめて切り替えます。

| ファイル | 用途 |
|---|---|
| `native`、`index.html` | Web の実行ファイルと、モジュールを読み込む入口 HTML |
| `public/main.mjs`、`public/favicon.ico` | 配信用の JS と[移植元のアイコン](https://github.com/motora-dev/angular-nestjs-realworld-example-app/blob/2a8ad33/apps/client/public/favicon.ico) |
| `i18n/en.json`、`web-v1`、`dto`、`.version`、Debug の `main.mjs.map` | SDK 内部の辞書、検査済みの経路と型、版の照合情報、デバッグ資料 |

公開ファイルのルートは `.naxus-web/public/` のみです。親ディレクトリ全体は公開しません。[組み立て試験](tools/check_web_build.py)は Python 3.11 以上と Node.js 26 を使い、作業用コピーで各プロファイルの初回生成、再ビルド、画面変更時の API の保持と共有契約の変更を確認します。

    python3 -B tools/check_web_build.py

### Web と API の分離起動

[分離起動に対応する開発 SDK](https://github.com/naxus-lang/naxus-docs/issues/127) を使います。ビルド後、[アプリ用の接続設定](docs/migrations.md)がある端末で API を起動します。既定ポートは 19273 です。

```sh
.naxus/out/server/release/server --port 19273
```

別の端末で Web を起動します。Google 認証を使う場合は、起動前に[認証設定](docs/auth.md)に従い、Web 側で NAXUS_WEB_AUTH_PATH と NAXUS_WEB_AUTH_ENDPOINT を設定します。Debug の場合は両方の `release` を `debug` に替えます。

```sh
.naxus/out/client/release/.naxus-web/native --port 8081 --api-port 19273
```

`http://127.0.0.1:8081/article/first` には画面の入口 HTML が返ります。同じオリジンの `/api/tags` はポート 19273 の API に届きます。API を停止しても Web の画面と公開資産は配信され、API を再起動すると同じ接続先を使えます。Web を止めても API への直接要求は続けられます。

[分離起動試験](tools/check_delivery.py) は一時 PostgreSQL と上記の 4 メンバーを使い、両構成の新規・増分ビルド後に 13 画面、公開資産、直通との応答比較、切断・時間切れ・復帰を確認します。隣に本体の `naxus/` がある配置で、開発 SDK、Node.js 26、PostgreSQL のコマンドを PATH に設定して実行します。

```sh
python3 -B tools/check_delivery.py
```

ビルド済みの Web と API を使う場合は、`python3 -B tools/check_delivery.py --chrome "$CHROME" release` で専用プロファイルの Chrome を起動できます。`CHROME` には実行ファイルのパスを指定します。プライバシーポリシーの直接表示、記事一覧への遷移、遅延モジュールの読み込み、同一オリジンの API と CSP を確認します。

入口 HTML の入力・セッション復帰用スクリプトには、起動時に計算した内容のハッシュを CSP に指定します。下記の M27 の起動・統合試験には旧形式のルートと生成 JS に依存する手順があります。認証復帰と SSR の接続確認は [#66](https://github.com/naxus-lang/naxus-docs/issues/66)、言語別の配信と全描画方式を含む組み立ては [#53](https://github.com/naxus-lang/naxus-docs/issues/53) の移行対象です。

### 初期描画で取得できるデータ

[Native 用の公開パス](apps/client/initial/public-reads.nx)は、タグ、記事一覧、記事詳細、コメント一覧、プロフィールを登録します。記事一覧のクエリは `tag`、`author`、`favorited`、`offset`、`limit` に限定します。`/api/articles/feed` は記事詳細のパターンに一致しても除外します。起動時にはローカル用の `loopback(port)` と配備用の `https(host, port)` のいずれかを選びます。`@naxus/public-get` の `PublicApi` と `PublicPath` はこの登録ファイルだけで参照できます。

隣に同じ版の `naxus` を置き、公開 GET に対応した開発 SDK と PostgreSQL を PATH に設定して `RW_TEST_PGPORT=54128 python3 -B tools/check_public_get.py` を実行します。空きポートを指定してください。試験では SDK の Native コントローラーからこのアプリの登録表を使い、別プロセスで起動した実際の API と照合します。ブラウザ用の同一オリジン転送と、画面ごとの動的な HTML 生成は別の検証です。

### 型付きの初期 HTML を検査する

動的な初期 HTML に対応した開発 SDK を PATH に置き、`python3 -B tools/check_initial_views.py` を実行します。試験専用のコピーで公開 7 経路に `RenderMode.Server` を指定し、`check --ssr-source` の生成物に[表示用の値](tools/fixtures/initial-values.nx)を渡します。両構成の本文、世代、エスケープを照合し、残り 6 経路が生成対象に含まれないことを確認します。

隣に同じ版の `naxus` を置き、`--chrome "$CHROME"` を追加すると、JavaScript を無効にした Chrome で本文の表示も確認できます。記事は整形結果が空の間だけ原文を表示します。通常起動時のルート設定は変更しません。Web 配信への接続と、実際の公開 GET からの初期表示は [#69](https://github.com/naxus-lang/naxus-docs/issues/69) で引き続き検証します。

## 移植の基準

[宣言一覧](docs/inventory.md) は移植元の比較基準（Angular・NestJS 版 2a8ad33）から生成します。未コミットの変更は含めません。試験ファイル177件は移植範囲を調べる手掛かりです。合格数は振る舞いごとに別途記録します。

Python 3.11 以上（tomllib）、Git、JS の Json.decodeStrict・Json.encodeFields・Json.encodeEnvelope・Json.encodePatch・HttpClient.writeHeaders・HttpClient.randomUuid・SessionStorage と Native HTTP の Json.decodeInput・Json.decodePatch・Json.isObjectOrArray・名前付きパス・CookieOptions・Http.empty・Http.redirect・@Head に対応し、PgAsync.runInPool を含む自己ホスト版 Naxus 開発 SDK、Node.js 26 を PATH に設定し、このリポジトリ直下で実行します。

    python3 tools/inventory.py "$HOME/Projects/angular-nestjs-realworld-example-app" --check
    python3 tools/check_codes.py
    python3 tools/check_workspace.py

最初のコマンドは移植元の比較基準（Angular・NestJS 版 2a8ad33）の宣言と一覧を照合します。--check を外すと一覧を再生成します。抽出処理はこのコミットの宣言形式に合わせているため、版を変えるときはルートの書き方や件数も再確認します。次のコマンドは一時 Workspace に試験用 client と server を作り、packages/error-code の17件の文字列を JS と Native の debug・release で検証します。英日の訳文は[翻訳試験](tools/check_translations.py)で確認します。HTTP ステータス別の型制約は未検証です。

## ローカルで画面を起動する

Python の仮想環境を有効にしてから、[隔離試験用の依存](tools/requirements.txt)を導入します。仮想環境は Workspace の外に置きます。

    python3 -m pip install -r tools/requirements.txt
    python3 -B tools/tags_server.py

[専用 DB の前提](#専用-db-で検証する)を整え、表示されたループバックの URL をブラウザで開きます。日本語の画面は URL の末尾に /ja を付けます。英語は /en です。OG 画像を生成する場合は macOS の AppKit と swiftc が必要です。「ログイン・新規登録」から「ログイン」を押し、ローカル認可の「ログインする」を選ぶと local_writer として投稿できます。「別の利用者」は local_peer です。「新規登録に進む」では入力した利用者名で新しいアカウントを登録できます。作成した記事のタイトルから「編集画面へ」を押します。slug を直接指定するときは「更新・削除」で「最新版を取得」を押します。別タブでも同じ版を取得し、一方を更新した後でもう一方を更新すると、409 後に下書きを残したまま最新版を取得できます。終了は端末で Ctrl+C を押します。試験用 DB は終了時に破棄します。

[起動スクリプト](tools/tags_server.py) は一時 Workspace と専用 PostgreSQL を用意し、[移行 CLI](docs/migrations.md) で3版を適用してから開発用のデータを作ります。ブラウザからの API 要求は同じオリジンの中継を通して Native サーバーに送ります。HTTP サーバー自体は移行を実行しません。起動中は1分ごとに期限処理を1回実行します。

    python3 -B tools/check_translations.py --upstream "$HOME/Projects/angular-nestjs-realworld-example-app"
    python3 -B tools/check_http_segments.py
    python3 -B tools/check_content.py
    python3 -B tools/check_routes.py
    python3 -B tools/check_shell.py
    python3 -B tools/check_screens.py
    python3 -B tools/check_tags.py
    python3 -B tools/check_recovery.py

[パス要素の試験](tools/check_http_segments.py)は、単独のドットや符号化できない入力でリクエストが発生しないこと、記事・プロフィール・コメントのパスと `expectedActor` の復元を確認します。隣接する `naxus/compiler` の試験ツールと Chrome を使い、DB は不要です。

[HTTP の試験](tools/check_http_policy.py)では、ローカルの応答で記事とタグの初期 GET を再利用し、セッションだけをブラウザから照会することを確認します。ローカル集計については、同意した画面と SDK の独立した試験画面で、送信内容と Cookie、Authorization、Referer の有無を比較します。開発 SDK の `bin` を PATH に追加し、`python3 -B tools/check_http_policy.py --compiler ../naxus/compiler` で両構成を実行します。

[初期表示の試験](tools/check_routes.py)では、ブラウザが JS を読み込む前後の DOM、操作、利用者ごとの GET 回数、初期値が壊れたときの復旧を確認します。

[各画面の試験](tools/check_screens.py)ではフィード、記事、コメント、フォロー、設定、お気に入りを操作します。追加7操作の確定後に応答を止め、再照会、明示再送、DB の件数を検査します。再送できる操作と有効期間は[画面の手順](docs/web.md#追加7操作の再送)を参照してください。

[共通画面の試験](tools/check_shell.py) は履歴、購読の寿命、別タブへの切替、失効、書き込み後の離脱と再照会を検査します。[タグの HTTP 結合試験](tools/check_tags.py) は Chrome と、隣接する naxus/compiler の試験用ブラウザ操作を使います。配置が異なる場合は `--compiler` で compiler ディレクトリ、`--chrome` で実行ファイルを指定します。Chrome は一時プロファイルで起動します。debug と release のそれぞれで、通常・空・Unicode の入力から作った Native 応答を同じ画面で順に読み取ります。異常応答や遅延は試験用の中継で発生させます。

## Workspace と依存境界

[naxus.workspace.toml](naxus.workspace.toml) で4メンバーを登録します。apps/client は画面用の JS も生成する Native の Web アプリ、apps/server は独立した Native の API アプリです。両方が packages/error-code と packages/contracts を依存先に宣言します。共有側の公開対象は [ErrorCode](packages/error-code/src/error-code.nx) と、[共有契約](packages/contracts/src/)の TagsDto、記事関連9型、認証関連9型、エラー関連3型です。共有パッケージ同士の依存はありません。画面状態は client、PostgreSQL の行型は server 内に置きます。

    naxus --package client check
    naxus --package client build
    naxus --package client build --release
    naxus --package server check
    naxus --package server build
    naxus --package server build --release
    naxus --package contracts check
    naxus --package contracts build
    naxus --package error-code check
    naxus --package error-code build

[contracts](packages/contracts/src/main.nx) と [error-code](packages/error-code/src/main.nx) は `@Module` で公開する共有モジュールです。それぞれの子モジュールが既存の公開パスを宣言します。`build` で公開定義を生成します。共有モジュールには単独の起動処理がなく、`run` は拒否されます。動作は両アプリから検証します。

[Workspace 試験](tools/check_workspace.py) は4メンバーの入口をそれぞれ検査し、Debug と Release をビルドします。M27.2 の [検証用入口](tools/fixtures/workspace.nx) は一時コピーで実行し、`VALIDATION_ERROR`、リスト長 `2`、2番目の値 `日本語` を照合します。続いて片側に17件の出力を追加し、他方の全成果物の SHA-256 と実行結果が変わらないことを両方向で確認します。共有エラーコードの変更と復元は両側の全4構成に反映されることを確認します。

| 不正な変更 | 使用した開発 SDK の check | [アプリ側の検査](tools/boundaries.py) |
|---|---|---|
| 未宣言のパッケージ参照、相対パスでの越境 | NX2612 | 拒否 |
| 公開パスに対する別の型名 | unknown export | 拒否 |
| 共有側からアプリへの循環依存 | workspace cycle | 拒否 |
| 循環を作らない逆依存、アプリ間の通常・開発依存宣言 | 通過 | 拒否 |
| 別アプリの import（通常のソースと開発用の単体試験） | cannot import application | 拒否 |
| 共有側に追加した内部クラスの直接 import | unknown export | 拒否 |

アプリ側ではメンバーと依存宣言を照合し、全 .nx のパッケージ間 import を公開パスと型名の組で検査します。生成した公開定義のパスと名前も全23件を照合します。複数名をまとめた import も、指定された名前を1件ずつ照合します。公式 SDK は [許可一覧](tools/boundaries.py) にある client 用の11型と server 用の17型に分け、共有側は公開宣言のファイルだけが `@naxus/app` の `Module` を参照できます。Workspace 試験では共有パスの越境や型名の誤りなど112件と、公式パスの誤用56件を検査します。複数の型を公開するパスでも、型ごとに許可しない組み合わせを確かめます。

Native の本人確認で使う追加の SDK 参照は、[サーバーの認証処理](apps/server/auth/)の5ファイルに限り、ファイルごとにパスと名前を照合します。ほかのサーバー処理や client から同じ参照を追加した場合、複数名の一部だけが許可外の場合、不正な区切りがある場合は拒否します。従来の HTTP コントローラーを使う検証用コピーでも、認証処理の要求用関数は変換しません。

### 共有 DTO の所有権

    python3 tools/probe_tags.py

[共有 DTO の試験](tools/probe_tags.py)と同じく、TagsDto を組み立てるときはリストをフィールド内で初期化できます。

~~~nx
let result = new TagsDto { tags: new List<string> {} };
result.tags.add("日本語");
~~~

M27.2 の通常のアプリ本体では所有するリストを返す関数の直接指定も可能です。例えば `new TagsDto { tags: this.read(true) }` と書きます。名前付きリストや借用したリストを指定すると検査で拒否されます。`List<TagsDto>` への格納には独立した複製が必要なため、まだ対応していません。従来の開発 SDK では宣言時に `unsupported field type TagsDto.tags` と診断されます。

[DTO 試験](tools/probe_tags.py) は一時 Workspace で共有フィールド名を変え、両入口の check と debug・release ビルドが失敗すること、元に戻すと再び実行できることを検証します。空配列、Unicode、順序と重複、別々に返した値の独立性、名前付きリストの拒否も対象です。

### GET /api/tags の契約

移植元（2a8ad33）の NestJS で Prisma と認証をモックにし、実際の api 接頭辞を付けてループバックで3件を照合しました。HTTP 200 の JSON オブジェクトで `tags` は必須の文字列配列です。記事なしでは `{"tags":[]}`、重複のある入力では `{"tags":["tag1","tag2","tag3"]}` でした。サーバーは Set と引数なしの sort() を使い、重複を取り除いて UTF-16 のコード単位で整列します。空文字や正規化形式の違いを保持し、𠮷 が U+E000 より先になることも確認しました。DTO 自体は整列や重複除去を行いません。

[Native のデータ源](apps/server/tags/tag-source.nx)は PostgreSQL の記事からタグを抽出し、重複を除いて同じ順序で JSON に集約します。記事の作成・削除は次回の取得に反映されます。DB での読み取りに失敗した場合や配列が多次元または null 要素を含む場合は503を返します。

[タグ画面](apps/client/tags/tags-component.nx) は HTTP 200 と application/json を確認し、完了処理の中で `Json.decode<TagsDto>` に元の本文を渡します。直後に `Json.peekDecodeError()` を読み、成功したときだけ表示用のリストをまとめて交換します。重複や空文字をそのまま扱うため、表示行の識別には配列の位置を使います。

- 空配列は成功です。表示を空にします。欠落、null、型違い、不正な要素、破損 JSON、未知キー、重複キーは失敗です。追加キーの拒否はこの厳密な読み取り経路での選択です。移植元（2a8ad33）の OpenAPI は追加キーを明示的に禁止していません。
- HTTP 500・422、Content-Type の不一致、通信断、15秒の期限切れ、取消では最後に成功した表示が残ります。HTTP エラーはステータスを表示します。エラー本文の型への変換は記事一覧で検証します。
- 再取得前に旧要求を取り消します。画面の破棄でも未完了の要求が取り消されます。遅れて返った旧応答は表示に反映しません。

### GET /api/articles の契約

[検索条件と履歴](docs/web.md#条件と履歴)は直接 URL、戻る・進む、タグ、プロフィールのタブに対応します。「記事一覧」を開くと [JS の画面](apps/client/articles/articles-component.nx) が同じオリジンの [Native コントローラー](apps/server/articles/articles-controller.nx) に問い合わせます。「検索」で条件を適用し、「検索取消」で未完了の要求を取り消します。「条件をクリア」で5項目をすべて未指定に戻します。入力中の条件と表示中の条件を区別します。別のパスへ移動すると記事画面を破棄します。

- [記事一覧](apps/server/articles/article-sql.nx) は PostgreSQL から取得します。作成日時の降順で、同時刻なら id の降順です。お気に入り件数と閲覧者の登録状態は同じ DB から取得します。
- tag、author、favorited は完全一致で、指定した条件をすべて満たす記事を選びます。favorited は指定ユーザーのお気に入りで絞る条件です。応答の favorited と following は閲覧者によって変わります。未指定と空文字では絞り込まず、空白はそのまま使います。
- キーと値を個別に符号化します。受信時には生の & と最初の = で区切り、+ を空白にしてからパーセント復号を1回行います。未知キーを無視し、既知キーの重複は同値でも422です。不正なパーセント表記と UTF-8 は400、既知の文字列項目の NUL は422です。
- offset は既定0・最小0、limit は既定20・最小1です。画面で空にした値は未指定です。API では空の値を指定すると0です。前後の空白、符号、先頭ゼロ、正確な整数になる小数・指数、符号なしの 0x・0o・0b 表記をクエリで受け取ります。両項目は `int` で扱い、上限は 2,147,483,647 です。移植元（2a8ad33）で許容した値でも、上限超過や 1.00000000000000001、1e-400 のような丸めが必要な値には422を返します。
- HTTP 200 の application/json は [MultipleArticlesDto](packages/contracts/src/multiple-articles-dto.nx) として検査します。articlesCount はページ適用前の総数です。総数が正でも空ページは成功です。[ArticleDto](packages/contracts/src/article-dto.nx) と [AuthorDto](packages/contracts/src/author-dto.nx) は全キー必須で、description・bio・image だけが null を許可します。空文字・空配列・重複タグを維持します。件数は `int` の範囲で読み取り、負値と重複 slug を拒否します。
- HTTP 422 は [ValidationDto](packages/contracts/src/validation-dto.nx) で読み、同じ項目の複数の code を順番どおりに表示します。400・500 などの [ErrorDto](packages/contracts/src/error-dto.nx) は任意の params 内で文字列と数値を区別します。形式不明でも HTTP コードを残します。サーバーから受け取った本文全体は表示しません。
- 応答の検査が完了してから一覧、総数、適用条件を一緒に更新します。異常時・取消時は直前の成功結果を維持します。再検索と画面破棄で旧要求を取り消します。

    python3 -B tools/check_article_replay.py

[現行の記事試験](tools/check_article_replay.py) は最新版のアプリをビルドし、DB・API・Chrome を照合します。以降の M27.3 の通信試験のうち [copy_transport_fixture](tools/check_workspace.py) を通るものは、旧契約と固定入力を維持するため、一時コピー内で記事一覧・作成・編集のコントローラー、画面クラス、HTML の9ファイルと、その版に対応する認証・起動・ルート・画面と旧お気に入りコントローラーを Git の 4c8d0dc から取得します。旧契約の検査にはこのコミットが必要です。

    python3 -B tools/check_articles.py

[記事一覧試験](tools/check_articles.py) は移植元の比較基準（Angular・NestJS 版 2a8ad33） を一時 PostgreSQL で実行した[69件の記録](tools/fixtures/article-cases.jsonl)と[基準の応答](tools/fixtures/articles.json)を使います。Native で照合する66件は一致48件、精度・範囲と不正入力の扱いを変えた18件です。古い記事を16件追加する試験は一時コピー内で行います。認証済みの応答と400・500の3件はブラウザへの応答を再生します。認証処理は含みません。--native-only は Chrome の試験を省きます。

### POST /api/articles の契約

ログイン後に「記事を書く」を選び、タイトル、概要、本文を入力して「記事を送信」を押します。複数のタグを使うときは「タグを追加」で順に登録します。入力欄に残した最後のタグも送信します。成功すると最後に受信した記事が画面の下に表示されます。一覧を再取得すると保存した記事を確認できます。

- [作成画面](apps/client/create-article/create-article-component.nx)は共有の [CreateArticleDto](packages/contracts/src/create-article-dto.nx) を [CreateArticleRequest](packages/contracts/src/create-article-request.nx) の article に入れ、入力時の値を送信開始時に確定します。タイトル・概要・本文はすべて空でない文字列です。作成画面ではタグの前後の空白と重複を除きます。API は順序と重複を保持し、指定なし・null なら空配列です。
- 送信準備では GET /api/auth/me から不変 ID を取得し、XSRF-TOKEN を確認します。記事への書き込みは access-token が必要です。未ログインの401でログインを開始したり、ログイン後に以前の操作を再送したりしません。
- 同一オリジンの POST に Idempotency-Key、x-xsrf-token と application/json を指定します。201で [VersionedArticleDto](packages/contracts/src/versioned-article-dto.nx) を厳密に読み取り、正常なときだけ前の成功表示を差し替えます。リダイレクトには追従しません。「送信取消」や画面破棄で通信を中止します。サーバーが受理済みの場合があるので、切断・取消・15秒の期限切れ後に自動再送しません。
- [Native](apps/server/create-article/create-article-controller.nx) は未知の入力キーを無視し、既知の重複・破損 JSON・空本文を400、未認証を401、CSRF 不備を403、100 KiB 超過を413、不適切なメディア型を415、項目不備を422にします。移植元（2a8ad33）ではこれらの一部が500、ネストした422で errors が空になる例があります。Naxus では項目名を返します。キーは必須です。日時と slug は DB が決め、初版は1です。

    python3 -B tools/check_create_article.py

[記事作成試験](tools/check_create_article.py)は一時 Workspace と Chrome を使います。移植元の比較基準（Angular・NestJS 版 2a8ad33） と一時 PostgreSQL で取得した[応答](tools/fixtures/article-create.json)から識別子・日時を置換し、正常3件とエラー12件を照合します。Native の入力検査、Cookie 属性と重複、実際の JSON 送信、異常応答、送信準備中・ヘッダー待ち・本文受信中の取消、画面破棄、タイムアウト、再操作を debug・release で検証します。--native-only ではブラウザを省略できます。

### PUT・DELETE /api/articles/:slug の契約

ヘッダーの「更新・削除」から[編集画面](apps/client/edit-article/edit-article-component.nx)を開き、slug を指定して GET /api/articles/:slug/edit で編集開始時の版を取得します。PUT・DELETE の両方で Article-Version と Idempotency-Key が必要です。他の所有者なら403、存在しなければ404、版が異なれば409です。

| 操作 | 要求と成功応答 |
|---|---|
| 記事を更新 | [UpdateArticleRequest](packages/contracts/src/update-article-request.nx) に編集した項目だけを入れ、JSON で PUT します。未編集なら `{"article":{}}` です。200で [VersionedArticleDto](packages/contracts/src/versioned-article-dto.nx) と送信時の slug を検査して表示します。 |
| 記事を削除 | DELETE には本文も Content-Type も付けません。Native は204で本文・Content-Type・Content-Length を省きます。画面は同じ slug の更新結果だけを消します。 |

- 「維持」はキーの省略、「概要を消去」は null、「空文字に」は長さ0の文字列です。タイトルは空文字と null、本文は null を422にします。タイトルを変えても slug は変わりません。タグ・版番号などの未知キーは更新対象に含めません。既知キーの重複と壊れた JSON は400です。DELETE に本文を付けた場合も400を返します。
- 空の識別子、単独のドットと二連ドット、NUL は送信前に拒否します。パスは1要素として符号化し、Native は分割後に1回だけ復号します。識別子と更新内容は Cookie 初期化の前に確定します。POST と同じ認証用 Cookie と XSRF ヘッダーを使います。
- 版の競合時は下書きを保持します。「最新版を取得」で内容と版を確認してから、新しい操作として更新または削除します。取消や通信断の後に「同じ操作を再送」を選ぶと、保存済みのキー・期待版・対象・本文を再利用します。自動再送はしません。

    python3 -B tools/check_edit_article.py

[更新と削除の試験](tools/check_edit_article.py)は[移植元（2a8ad33）の応答](tools/fixtures/article-edit.json)、Native の生の204応答、Chrome の送信内容・表示・取消を確認します。204ではヘッダー待ち、本文を受信する PUT と DELETE のエラーでは本文の途中でも通信を止めます。

### 認証とセッション

    python3 -B tools/check_identity.py

[認証試験](tools/check_identity.py)では、隔離した署名発行者と専用 PostgreSQL を使い、Native API で本人確認からセッション発行までを行います。ログイン状態は PostgreSQL で管理し、ブラウザには利用者情報を含まないセッション ID を渡します。アプリの JWT 署名鍵は不要です。登録保留から登録・再ログイン、明示更新と本人照会、ログアウト、失効、同時実行、通信断を調べます。Google 用設定の試験では外向き HTTPS をローカルへ差し替えます。[契約と検証範囲](docs/auth.md)を参照してください。

### 旧通信試験

    python3 -B tools/check_favorite_article.py
    python3 -B tools/check_auth.py
    python3 -B tools/check_registration.py
    python3 -B tools/check_refresh.py

Naxus 版の旧通信試験で使う M27.3 の 4c8d0dc を一時コピーに復元し、[固定値・Cookie・取消の旧契約](docs/transport.md)を検査します。現行版の認証やお気に入り更新の実証には含めません。固定応答のお気に入り更新は現行の起動経路から外しました。

## 工程と対応範囲

| 工程 | 移植元で確認する対象 | Naxus 側の方針・進捗 |
|---|---|---|
| M27.0 | 接続と復旧の前提 | Naxus 本体の記事デモで実証済み。復旧シナリオを再利用します。 |
| M27.1 | 画面12経路とフォールバック、API 27操作、7モデル、試験と配信 | 宣言一覧を作成済み。個々の動作は各工程で照合します。 |
| M27.2 | packages/error-code、共有 DTO | 個別ビルド、共有エラーコード、配列を持つ TagsDto、依存境界を開発 SDK で検証済みです。 |
| M27.3 | NestJS の入力検証、OpenAPI、応答と例外 | タグ・記事一覧の GET 往復、クエリ、入れ子、整数精度、エラー形式、取消を検証しました。記事作成の POST、XSRF ヘッダー、Cookie、追従拒否を追加しました。記事の部分更新 PUT と本文を返さない DELETE の往復を追加しました。お気に入り登録・解除で200の単一記事を確認しました。既存利用者の試験用ログインと302、Cookie の発行・削除、ログアウトと取消後の再照会を確認しました。新規利用者の保留・登録・再照会も確認しました。明示的なセッション更新と利用者照会のガードによる再発行、取消後の再照会を確認しました。 |
| M27.4 | packages/database の Prisma スキーマと移行 | M27.4.7 で移植元（2a8ad33）の7表の初版と追加移行を検証しました。M27.4.8 で記事の排他と再送を API・画面・DB で検証しました。 |
| M27.5 | Google OAuth、登録保留、DB セッションの更新と失効 | 隔離発行者と実 DB で本人確認、Cookie、CSRF、更新競合、失効、権限と再送を検証しました。実 Google との通信は未検証です。 |
| M27.6 | apps/server の機能別コントローラーと CQRS | 一覧・フィード・タグ、記事とコメント、お気に入り、プロフィール、フォロー、設定、認証、サイトマップを5つの認証状態で照合しました。[入力・再送と移植元（2a8ad33）との差](docs/server.md)を参照してください。 |
| M27.7 | Web 共通部 | [外枠と各ルート](docs/web.md)、ログイン状態、遷移制御、通信中の件数、通知、共通エラー、取消と購読解除を Chrome で検証しました。 |
| M27.8 | フォームと各画面 | [Chrome と一時 DB](tools/check_screens.py)で絞り込み・履歴、記事、コメント、フォロー、お気に入り、設定、IME、入力保持と再送を検証しました。 |
| M27.9 | app.routes.server.ts | [初期 HTML と Hydration](docs/initial.md)、CSR、二重取得、復旧と利用者ごとの分離を Chrome と一時 DB で検証しました。 |
| M27.10 | 英日 URL、翻訳、Markdown、SEO、同意と解析 | [英日の配信、OG 画像とメタ情報、サイトマップ、同意の変更](docs/content.md)をローカルで検証しました。 |
| M27.11 | 単体・統合・E2E | [統合と障害復旧](docs/recovery.md)で、権限、DB 停止、応答喪失、競合、再接続後の画面・API・DB と再送記録を照合します。 |
| M27.12 | 同じデータと操作での両版の性能 | [ローカル比較の条件と結果](docs/performance.md)に、英日ビルド、転送量、初期表示、操作、SSR、API、CPU、メモリと機能差を記録しました。M26 の回帰判定は別です。 |
| M27.13 | 5ワークフローと Terraform | CI、プレビュー、移行、GCP、監視、切り戻しを対象とし、外部での検証状況を分けて記録します。 |

## 実装前に確認する差異

- 移植元 README の /auth-login と /auth-register に対して、ルート宣言は /login と /register です。お気に入りはプロフィール内のタブで、専用の /profile/:username/favorites はルート宣言にありません。移植版では /profile/:username?tab=favorites を使います。
- API 27操作はコントローラーの宣言数です。/robots.txt、/sitemap.xml、/og と /_analytics は開発中継が担当します。/api/docs、/api/docs.json は別途扱います。
- M27.0 デモの POST /articles/update は版番号を使います。移植元の PUT /api/articles/:slug と Article には同じ版番号がありません。追加移行で版を導入しました。更新競合は409、応答喪失時は[同じ操作キーで再送](docs/migrations.md)します。

## PostgreSQL の初版と追加移行

[スキーマ宣言](migrations/schema.nx)を ORM と Migration で共有します。[移行手順と冪等性記録](docs/migrations.md)に、3版の内容、移植元（2a8ad33）との違い、キーの対象と保存期間を記載しています。[記事の3操作](docs/articles.md)でこの記録を使います。[コメント、設定、お気に入り、フォローの7操作](docs/server.md)でも同じ記録を使います。

### 専用 DB で検証する

macOS arm64 の開発 SDK、PostgreSQL 19 と libpq、同じ版の naxus/compiler、固定コミットを含む移植元リポジトリを使います。PostgreSQL のツールを PATH に設定し、SDK の bin を PATH の先頭に置いて、このリポジトリ直下で実行します。各試験が一時ディレクトリを作り、DB を使う試験は専用 Unix ソケットの一時クラスタを起動して終了時に停止します。

~~~sh
sdk=/path/to/sdk
source_repo="$HOME/Projects/angular-nestjs-realworld-example-app"
python3 -B tools/schema/check_versions.py "$sdk" "$source_repo" ../naxus/compiler
python3 -B tools/schema/check.py "$sdk" "$source_repo"
python3 -B tools/schema/check_queries.py "$sdk" "$source_repo" ../naxus/compiler
python3 -B tools/schema/check_migration.py "$sdk" "$source_repo" ../naxus/compiler
python3 -B tools/schema/check_migration_cli.py "$sdk" "$source_repo" ../naxus/compiler
~~~

- [版別の結合試験](tools/schema/check_versions.py)で空 DB と既存データのある DB を照合し、[制約違反](tools/schema/constraints.sql)、最終文の障害、復旧、再実行、期限ごとのデータの扱いと[移行後の型付き問い合わせ](tools/schema/versioned.nx)を検証します。
- [初版の型検査](tools/schema/check.py)は移植元（2a8ad33）の Prisma・SQL を Git から読み、[初版の入口](tools/schema/initial.nx)で作った型と関連を照合します。[初版の問い合わせ試験](tools/schema/check_queries.py)はタグの順序・重複、Favorite の複合キー、フォロー両方向、コメント数の異なる親のページを調べます。
- [双方向の差分試験](tools/schema/check_migration.py)は初版の SQL を Debug・Release で再生成し、移植元との一致、tags の NULL 可否と採番所有関係のドリフトを調べます。[初版の CLI 試験](tools/schema/check_migration_cli.py)は初版だけのプロジェクトで84文を再生成し、取込、初版記録、配備と再差分を検証します。
