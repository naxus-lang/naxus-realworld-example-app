# Naxus RealWorld Example App

M27 で [Angular・NestJS 版](https://github.com/motora-dev/angular-nestjs-realworld-example-app) の全機能を Naxus Web、Naxus Native、PostgreSQL に移植します。M27.3 ではブラウザから Native サーバーへタグ・記事一覧を問い合わせ、記事の作成・更新・削除とお気に入りの登録・解除を往復します。試験用アカウントで新規登録・ログイン・セッション更新・利用者照会・ログアウトを試せます。一覧と既存利用者は固定データです。ブラウザが Cookie を保持します。記事の変更は保存しません。PostgreSQL のスキーマと接続は M27.4 で扱います。

## 移植の基準

[宣言一覧](docs/inventory.md) は移植元のローカルブランチ ci/skip-database-migrate のコミット 2a8ad33 を固定して生成します。未コミットの変更は含めません。試験ファイル177件は移植範囲を調べる手掛かりです。合格数は振る舞いごとに別途記録します。

Python 3.11 以上（tomllib）、Git、JS の Json.decodeStrict・Json.encodeFields・Json.encodeEnvelope・Json.encodePatch・HttpClient.write と Native HTTP の Json.decodeInput・Json.decodePatch・Json.isObjectOrArray・名前付きパス・CookieOptions・Http.empty・Http.redirect・@Head に対応した自己ホスト版 Naxus 開発 SDK、Node.js を PATH に設定し、このリポジトリ直下で実行します。

    python3 tools/inventory.py "$HOME/Projects/angular-nestjs-realworld-example-app" --check
    python3 tools/check_codes.py
    python3 tools/check_workspace.py

最初のコマンドは固定版の宣言と一覧を照合します。--check を外すと一覧を再生成します。抽出処理は固定版の宣言形式に合わせているため、版を変えるときはルートの書き方や件数も再確認します。次のコマンドは一時 Workspace に試験用 client と server を作り、packages/error-code の17件の文字列を JS と Native の debug・release で検証します。HTTP ステータス別の型制約と翻訳は未検証です。

## ローカルで画面を起動する

    python3 -B tools/tags_server.py

表示された `http://127.0.0.1:…` をブラウザで開きます。「試験用ログイン」から「ログインする」を選ぶと local_writer として記事の操作を試せます。新しい利用者は「試験用ログイン」から「新規登録に進む」を選びます。タグの「再取得」で新しい要求を送り、「取消」で進行中の要求を取り消します。「閉じる」でタグ画面を破棄し、「開く」で取得し直します。終了は端末で Ctrl+C を押します。

[起動スクリプト](tools/tags_server.py) は一時 Workspace で client と server をビルドし、空きポートを使います。JS と HTML を配信し、同じオリジンの [GET /api/tags](apps/server/tags/tags-controller.nx)、[GET /api/articles](apps/server/articles/articles-controller.nx)、[認証の照会・画面遷移・更新・ログアウト](apps/server/auth/auth-controller.nx)、[POST /api/articles](apps/server/create-article/create-article-controller.nx)、[PUT・DELETE /api/articles/:slug](apps/server/edit-article/edit-article-controller.nx)、[POST・DELETE /api/articles/:slug/favorite](apps/server/favorite-article/favorite-article-controller.nx) を Native サーバーへ中継します。中継はローカル開発用です。API だけを確認する場合は下記の server ビルド後に `.naxus/out/server/debug/server` を起動し、別の端末で `curl -i http://127.0.0.1:19273/api/tags` を実行します。

    python3 -B tools/check_tags.py

[HTTP 結合試験](tools/check_tags.py) は Chrome と、隣接する naxus/compiler の試験用ブラウザ操作を使います。配置が異なる場合は `--compiler` で compiler ディレクトリ、`--chrome` で実行ファイルを指定します。Chrome は一時プロファイルで起動します。debug と release のそれぞれで、通常・空・Unicode の入力から作った Native 応答を同じ画面で順に読み取ります。異常応答や遅延は試験用の中継で発生させます。

## Workspace と依存境界

[naxus.workspace.toml](naxus.workspace.toml) で4メンバーを登録します。apps/client は JS、apps/server は Native です。両方が packages/error-code と packages/contracts を依存先に宣言します。共有側の公開対象は [ErrorCode](packages/error-code/src/error-code.nx) と、[共有契約](packages/contracts/src/)の TagsDto、記事関連8型、認証関連9型、エラー関連3型です。共有パッケージ同士の依存はありません。画面状態は client、PostgreSQL の行型は server 内に置きます。

    naxus --package client check
    naxus --package client build
    naxus --package client build --release
    naxus --package server check
    naxus --package server build
    naxus --package server build --release

[Workspace 試験](tools/check_workspace.py) は実際の入口を検査し、4構成をビルドします。M27.2 の [検証用入口](tools/fixtures/workspace.nx) は一時コピーで実行し、`VALIDATION_ERROR`、リスト長 `2`、2番目の値 `日本語` を照合します。続いて片側に17件の出力を追加し、他方の全成果物の SHA-256 と実行結果が変わらないことを両方向で確認します。共有エラーコードの変更と復元は両側の全4構成に反映されることを確認します。

| 不正な変更 | 使用した開発 SDK の check | [アプリ側の検査](tools/boundaries.py) |
|---|---|---|
| 未宣言のパッケージ参照、相対パスでの越境 | NX2612 | 拒否 |
| 公開パスに対する別の型名 | unresolved | 拒否 |
| 共有側からアプリへの循環依存 | workspace cycle | 拒否 |
| 循環を作らない逆依存、アプリ間の通常・開発依存宣言 | 通過 | 拒否 |
| 共有側に追加した内部クラスの直接 import | 通過 | 拒否 |

アプリ側ではメンバーと依存宣言を照合し、全 .nx のパッケージ間 import を公開パスと型名の組で検査します。現時点の単一名の import 構文に限定しています。公式 SDK は [許可一覧](tools/boundaries.py) にある client 用の5型と server 用の11型に分け、共有側には許可しません。共有パスの越境や型名の誤りなど108件と公式パスの誤用32件を合わせた140件のうち12件は SDK 単体の check を通過するため、変更時は Workspace 試験も実行します。

### 共有 DTO の所有権

    python3 tools/probe_tags.py

[Native のデータ源](apps/server/tags/tag-source.nx) で TagsDto を組み立てるときは、リストをフィールド内で初期化します。

~~~nx
let result = new TagsDto { tags: new List<string> {} };
result.tags.add("日本語");
~~~

M27.2 の通常のアプリ本体では所有するリストを返す関数の直接指定も可能です。例えば `new TagsDto { tags: this.read(true) }` と書きます。名前付きリストや借用したリストを指定すると検査で拒否されます。`List<TagsDto>` への格納には独立した複製が必要なため、まだ対応していません。従来の開発 SDK では宣言時に `unsupported field type TagsDto.tags` と診断されます。

[DTO 試験](tools/probe_tags.py) は一時 Workspace で共有フィールド名を変え、両入口の check と debug・release ビルドが失敗すること、元に戻すと再び実行できることを検証します。空配列、Unicode、順序と重複、別々に返した値の独立性、名前付きリストの拒否も対象です。

### GET /api/tags の契約

固定版の NestJS で Prisma と認証をモックにし、実際の api 接頭辞を付けてループバックで3件を照合しました。HTTP 200 の JSON オブジェクトで `tags` は必須の文字列配列です。記事なしでは `{"tags":[]}`、重複のある入力では `{"tags":["tag1","tag2","tag3"]}` でした。サーバーは Set と引数なしの sort() を使い、重複を取り除いて UTF-16 のコード単位で整列します。空文字や正規化形式の違いを保持し、𠮷 が U+E000 より先になることも確認しました。DTO 自体は整列や重複除去を行いません。

[タグ画面](apps/client/tags/tags-component.nx) は HTTP 200 と application/json を確認し、完了処理の中で `Json.decode<TagsDto>` に元の本文を渡します。直後に `Json.peekDecodeError()` を読み、成功したときだけ表示用のリストをまとめて交換します。重複や空文字をそのまま扱うため、表示行の識別には配列の位置を使います。

- 空配列は成功です。表示を空にします。欠落、null、型違い、不正な要素、破損 JSON、未知キー、重複キーは失敗です。追加キーの拒否はこの厳密な読み取り経路での選択です。固定版の OpenAPI は追加キーを明示的に禁止していません。
- HTTP 500・422、Content-Type の不一致、通信断、15秒の期限切れ、取消では最後に成功した表示が残ります。HTTP エラーはステータスを表示します。エラー本文の型への変換は記事一覧で検証します。
- 再取得前に旧要求を取り消します。画面の破棄でも未完了の要求が取り消されます。遅れて返った旧応答は表示に反映しません。

### GET /api/articles の契約

「記事一覧」を開くと [JS の画面](apps/client/articles/articles-component.nx) が同じオリジンの [Native コントローラー](apps/server/articles/articles-controller.nx) に問い合わせます。「検索」で条件を適用し、「検索取消」で未完了の要求を取り消します。「条件をクリア」で5項目をすべて未指定に戻します。入力中の条件と表示中の条件を区別します。「タグに戻る」で記事画面を破棄します。

- [固定入力](apps/server/articles/article-source.nx) は移植元の PostgreSQL 試験データに合わせた匿名利用者向けの5件です。作成日時の降順に用意しています。日時が同じときの順序は未定義です。タグ一覧と記事一覧の試験データは別です。
- tag、author、favorited は完全一致で、指定した条件をすべて満たす記事を選びます。favorited は指定ユーザーのお気に入りで絞る条件です。応答の favorited と following は閲覧者によって変わります。未指定と空文字では絞り込まず、空白はそのまま使います。
- キーと値を個別に符号化します。受信時には生の & と最初の = で区切り、+ を空白にしてからパーセント復号を1回行います。未知キーを無視し、既知キーの重複は同値でも422です。不正なパーセント表記と UTF-8 は400、既知の文字列項目の NUL は422です。
- offset は既定0・最小0、limit は既定20・最小1です。入力後に空にした値は0です。前後の空白、符号、先頭ゼロ、正確な整数になる小数・指数、符号なしの 0x・0o・0b 表記をクエリで受け取ります。両項目の上限は 4,294,967,295 です。固定版で SQL の値が変わった境界を採用しました。1.00000000000000001 や 1e-400 の丸め、2^32 以上の桁落ちは再現せず422を返します。
- HTTP 200 の application/json は [MultipleArticlesDto](packages/contracts/src/multiple-articles-dto.nx) として検査します。articlesCount はページ適用前の総数です。総数が正でも空ページは成功です。[ArticleDto](packages/contracts/src/article-dto.nx) と [AuthorDto](packages/contracts/src/author-dto.nx) は全キー必須で、description・bio・image だけが null を許可します。空文字・空配列・重複タグを維持します。数値は符号付き64ビットの範囲で正確に読み、件数の負値と重複 slug を拒否します。
- HTTP 422 は [ValidationDto](packages/contracts/src/validation-dto.nx) で読み、同じ項目の複数の code を順番どおりに表示します。400・500 などの [ErrorDto](packages/contracts/src/error-dto.nx) は任意の params 内で文字列と数値を区別します。形式不明でも HTTP コードを残します。サーバーから受け取った本文全体は表示しません。
- 応答の検査が完了してから一覧、総数、適用条件を一緒に更新します。異常時・取消時は直前の成功結果を維持します。再検索と画面破棄で旧要求を取り消します。

    python3 -B tools/check_articles.py

[記事一覧試験](tools/check_articles.py) は固定版 2a8ad33 を一時 PostgreSQL で実行した[69件の記録](tools/fixtures/article-cases.jsonl)と[基準の応答](tools/fixtures/articles.json)を使います。Native で照合する66件は一致50件、精度・範囲と不正入力の扱いを変えた16件です。古い記事を16件追加する試験は一時コピー内で行います。認証済みの応答と400・500の3件はブラウザへの応答を再生します。認証処理は含みません。--native-only は Chrome の試験を省きます。

### POST /api/articles の契約

ログイン後に「記事を書く」を選び、タイトル、概要、本文を入力して「記事を送信」を押します。複数のタグを使うときは「タグを追加」で順に登録します。入力欄に残した最後のタグも送信します。成功すると最後に受信した記事が画面の下に表示されます。一覧への反映や保存は行いません。

- [作成画面](apps/client/create-article/create-article-component.nx)は共有の [CreateArticleDto](packages/contracts/src/create-article-dto.nx) を [CreateArticleRequest](packages/contracts/src/create-article-request.nx) の article に入れ、入力時の値を送信開始時に確定します。タイトル・概要・本文はすべて空でない文字列です。タグは順序と重複を保持し、指定なし・null なら空配列です。
- XSRF-TOKEN の準備には GET /api/auth/check-session を使います。記事への書き込みは access-token が必要です。未ログインの401でログインを開始したり、ログイン後に以前の操作を再送したりしません。
- 同一オリジンの POST に x-xsrf-token と application/json を指定します。201で [SingleArticleDto](packages/contracts/src/single-article-dto.nx) を厳密に読み取り、正常なときだけ前の成功表示を差し替えます。リダイレクトには追従しません。「送信取消」や画面破棄で通信を中止します。サーバーが受理済みの場合があるので、切断・取消・15秒の期限切れ後に自動再送しません。
- [Native](apps/server/create-article/create-article-controller.nx) は未知の入力キーを無視し、既知の重複・破損 JSON・空本文を400、未認証を401、CSRF 不備を403、100 KiB 超過を413、不適切なメディア型を415、項目不備を422にします。固定版ではこれらの一部が500、ネストした422で errors が空になる例があります。Naxus では項目名を返します。日時と slug は照合用の固定値です。

    python3 -B tools/check_create_article.py

[記事作成試験](tools/check_create_article.py)は一時 Workspace と Chrome を使います。固定版 2a8ad33 と一時 PostgreSQL で取得した[応答](tools/fixtures/article-create.json)から識別子・日時を置換し、正常3件とエラー12件を照合します。Native の入力検査、Cookie 属性と重複、実際の JSON 送信、異常応答、送信準備中・ヘッダー待ち・本文受信中の取消、画面破棄、タイムアウト、再操作を debug・release で検証します。--native-only ではブラウザを省略できます。

### PUT・DELETE /api/articles/:slug の契約

一覧の「更新・削除」から[編集画面](apps/client/edit-article/edit-article-component.nx)を開きます。試験用の識別子は `created-fixture` と `日本語 +/a%2F?#` です。どちらもタイトルが Transport、概要が「概要」、本文が「変更」の記事を返します。`first` は別の利用者の記事で403、未知の識別子は404です。POST の内容や前回の更新・削除は次の要求に引き継ぎません。

| 操作 | 要求と成功応答 |
|---|---|
| 記事を更新 | [UpdateArticleRequest](packages/contracts/src/update-article-request.nx) に編集した項目だけを入れ、JSON で PUT します。未編集なら `{"article":{}}` です。200で [SingleArticleDto](packages/contracts/src/single-article-dto.nx) と送信時の slug を検査して表示します。 |
| 記事を削除 | DELETE には本文も Content-Type も付けません。Native は204で本文・Content-Type・Content-Length を省きます。画面は同じ slug の更新結果だけを消します。 |

- 「維持」はキーの省略、「概要を消去」は null、「空文字に」は長さ0の文字列です。タイトルは空文字と null、本文は null を422にします。タイトルを変えても slug は変わりません。タグ・版番号などの未知キーは更新対象に含めません。既知キーの重複と壊れた JSON は400です。試験用 DELETE に本文を付けた場合も400を返します。
- 空の識別子、単独のドットと二連ドット、NUL は送信前に拒否します。パスは1要素として符号化し、Native は分割後に1回だけ復号します。識別子と更新内容は Cookie 初期化の前に確定します。POST と同じ試験用 Cookie と XSRF ヘッダーを使います。
- 取消・通信切断・タイムアウト時は処理結果が未確認であることを表示し、自動再送しません。画面を閉じると保留中の要求を取り消します。実データの再取得による結果の確定は永続化後に扱います。

    python3 -B tools/check_edit_article.py

[更新と削除の試験](tools/check_edit_article.py)は[固定版の応答](tools/fixtures/article-edit.json)、Native の生の204応答、Chrome の送信内容・表示・取消を確認します。204ではヘッダー待ち、本文を受信する PUT と DELETE のエラーでは本文の途中でも通信を止めます。

### POST・DELETE /api/articles/:slug/favorite の契約

タグ一覧か記事一覧で「お気に入り」を選び、[登録・解除の画面](apps/client/favorite-article/favorite-article-component.nx)を開きます。[一覧と同じ5記事](apps/server/articles/article-source.nx)と、編集と共通の2つの識別子 `created-fixture` と `日本語 +/a%2F?#` が対象です。他の利用者の記事にも登録できます。送信中に入力した slug は次の操作に使います。

| 操作 | 送信する本文 | 成功時の favorited | first の件数 | last の件数 |
|---|---|---|---|---|
| 登録（POST） | `{}` を application/json で送信 | true | 1 | 3 |
| 解除（DELETE） | 本文と Content-Type を省略 | false | 0 | 2 |

いずれも200と [SingleArticleDto](packages/contracts/src/single-article-dto.nx) を返します。記事削除の204は受け付けません。JS は送信した slug、操作に対応する真偽値、非負の64ビット整数の件数（登録時は1以上）を検査し、確認できた応答だけを表示します。件数は応答から取得します。Native は他の利用者の登録分を基準に毎回計算するため、同じ操作を繰り返しても二重に加算・減算しません。一覧には保存しません。

- [Native の要求検査](apps/server/article-write.nx)では、本文の省略、空本文、JSON オブジェクト・配列を受け付けます。中の項目は使いません。破損 JSON、最上位の null・数値・文字列・真偽値は400、未認証は401、XSRF 不備は403、未知の slug は404、100 KiB 超過は413、空でない本文のメディア型不備は415です。固定版では XSRF 不備・サイズ超過は500、未指定の型や text/plain では本文を無視して200になりました。
- 取消・切断・タイムアウトでは前回の確認結果と入力を残し、自動再送しません。Cookie の準備中に取り消すと書き込みは送信されません。送信後に取り消したときは「処理結果は未確認」と表示します。固定版と一時 PostgreSQL では、応答を受け取る前に通信を止めても、すでに確定した登録・解除は残りました。
- 固定版 2a8ad33 では Cookie を送っても、登録直後の詳細 GET は件数が増えた状態で favorited が false でした。認証を任意とする経路での利用者の識別は M27.5 で再確認します。

    python3 -B tools/check_favorite_article.py

[お気に入りの結合試験](tools/check_favorite_article.py)は[固定版の応答例](tools/fixtures/article-favorite.json)と Native を照合し、Chrome で送信内容、不正な記事・エラー応答、リダイレクト拒否、取消、遅延応答、再操作を debug・release で確認します。Native だけを実行する場合は --native-only を付けます。

### 既存利用者の試験用ログインとログアウト

**ループバック専用です。** [認証 API](apps/server/auth/auth-controller.nx) は公開の固定値を使います。Google への通信、本人確認、JWT、セッションの永続化・失効、CSRF 防御は含みません。外部に公開しないでください。

| 操作 | HTTP と [画面](apps/client/auth/session-component.nx) の動作 |
|---|---|
| 初回表示 | GET /api/auth/check-session は匿名なら authenticated が false のみです。認証済みなら true と user の username・email・bio・image の文字列4項目を要求します。照会で access-token を発行しません。 |
| 試験用ログイン | ブラウザのリンクで GET /api/auth/login/google に進み、302でローカルの同意画面を開きます。承認すると GET /api/auth/callback が認証用 Cookie を発行し、302で / に戻ります。 |
| キャンセル | 認可を拒否すると /login?error=access_denied に戻ります。理由は1つのクエリ値として符号化し、画面には定型文を表示します。戻り先で再度セッションを照会します。 |
| ログアウト | POST /api/auth/logout に JSON の {} と x-xsrf-token を送ります。200かつ success が true なら応答を確認済みにします。直後の照会で未ログインに戻ったことを確認します。 |

[Cookie の設定](apps/server/auth/session-cookies.nx) は発行・削除で共用します。ローカルでは Domain を省略します。固定版の明示更新時だけ Domain が抜ける挙動は互換対象から除きます。すべて SameSite=Lax で、JS が読めるのは XSRF-TOKEN だけです。

| Cookie | Path | 有効期間 | ログアウト時 |
|---|---|---|---|
| csrf-session-id | / | 31536000秒 | 保持 |
| XSRF-TOKEN | / | セッション | 維持 |
| access-token | / | 900秒 | 削除 |
| refresh-token | /api/auth | 1209600秒 | 削除 |
| pending-registration | / | 3600秒 | 削除 |

- HTTP API はリダイレクトに追従しません。ログアウトが失敗・取消・切断・時間切れになった場合も POST を再送せず、現在の表示を消して1回だけ照会します。画面を破棄した場合は次の表示時に照会します。照会自体が失敗した場合は未確認で止まり、「状態を再確認」で再試行できます。
- Cookie の削除は本文より先にブラウザへ届くことがあります。通信を取り消した結果と、再照会で確認したログイン状態を分けて表示します。
- JSON の破損は400、XSRF 不備は403、100 KiB 超過は413、空でない本文のメディア型不備は415です。固定版では XSRF 不備が500になる場合があります。

    python3 -B tools/check_auth.py

[結合試験](tools/check_auth.py) は [固定版から採取した応答](tools/fixtures/auth.json) と Native の生のステータス、Location、個々の Set-Cookie を照合します。仮の Domain と Secure を付けた一時ビルドでも同じ試験を行います。Chrome では認可拒否、記事送信時の401と201、Path 別の削除、破損した応答、二重取消、古い応答、破棄・再表示を検証します。--native-only ではブラウザを省略できます。

### 新規利用者の登録保留・登録・再照会

「試験用ログイン」から「新規登録に進む」を選ぶと、コールバックで pending-registration を発行し、302 で /register に移動します。入力を中断するときは「ホームに戻る」、保留中の登録を開き直すときは「登録を再開」を使います。試験用のユーザー名だけを入力してください。

| 段階 | [画面](apps/client/auth/register-component.nx) と [Native API](apps/server/auth/registration-controller.nx) の契約 |
|---|---|
| GET /api/auth/pending-registration | 保留中は200と email を持つ JSON です。保留がないときや無効な Cookie では、本文0バイトかつ Content-Type なしの200です。この経路だけが空の200を受け入れます。null・破損した JSON・余分な項目はエラーです。 |
| POST /api/auth/register | [RegisterRequest](packages/contracts/src/register-request.nx) から username だけを含むオブジェクトを送信します。半角英数字と下線を3文字以上使用します。201で id・username・email が揃い、名前とメールアドレスが一致したときだけホームに戻ります。 |
| GET /api/auth/check-session | 登録時に保留 Cookie を削除し、access-token と refresh-token を発行します。ホームの再照会で authenticated と user を検査し、登録した名前を表示します。 |

入力不備は422で、順序と重複を保った項目別エラーを表示します。保留 Cookie の欠落は400、不正な値は401、利用者名・メールの重複は409です。XSRF 不備は403、100 KiB 超は413、不適切なメディア型は415です。未知のキーは無視し、username の重複は400です。固定版では重複の後の値を採用し、XSRF 不備とサイズ超過は500、メディア型不備は422になりました。

- 登録の失敗・通信取消・時間切れ・応答の破損後は POST を再送しません。セッションを照会し、匿名と確認できた場合だけ保留情報を取得し直します。再照会に失敗した場合は未確認のまま停止します。入力をそのまま再利用できるのは保留中の場合です。
- 固定版の一時 PostgreSQL では、応答ヘッダーの受信前に取り消してもすでに登録が確定している場合があります。保留情報が見えても未登録とは断定できません。Cookie 適用後の本文受信中に取り消すと、再照会でログイン中になる場合があります。
- ローカル版は公開の試験値だけを使います。ユーザー名を試験用 Cookie に含めるため、接頭辞を除く上限は2038バイトです。重複は固定の利用者名と現在の試験用セッションで再現します。ID とメールは試験値です。ログアウト後の再ログインや別ブラウザでの重複照合には永続化が必要です。

[登録の結合試験](tools/check_registration.py) は[固定版の応答](tools/fixtures/registration.json)の識別子を置換して照合します。仮の Domain・Secure を設定した Native 試験も含みます。

    python3 -B tools/check_registration.py

### セッションの明示更新と利用者照会

試験用ログインまたは新規登録の後で、[ホームの認証欄](apps/client/auth/session.html)から操作します。ここでのセッションはループバック専用の模擬セッションです。Cookie の値はブラウザに任せ、画面やログに出しません。

| 画面操作 | [Native の応答](apps/server/auth/auth-controller.nx) | access-token の扱い |
|---|---|---|
| 状態を再確認 | GET /api/auth/check-session は有効な access または refresh があれば認証済みです。 | 再発行しません。 |
| 利用者を照会 | GET /api/auth/me は200で [id と username](packages/contracts/src/current-user-dto.nx) を返します。どちらの Cookie も使えなければ401で UNAUTHORIZED を返します。 | [ガード](apps/server/auth/session-cookies.nx)は有効な access を優先します。欠落・無効の場合だけ有効な refresh から再発行し、401でも削除しません。 |
| セッションを更新 | POST /api/auth/refresh に JSON の {} と x-xsrf-token を送ります。access の有無にかかわらず refresh を確認し、成功時は200で [success が true](packages/contracts/src/refresh-dto.nx) を返します。 | 成功のたびに発行します。refresh の欠落なら401で削除せず、無効なら401で access・refresh・登録保留の3件を削除します。どちらも errorCode は空文字です。 |

- 発行する認証用 Cookie は access-token のみです。ログイン時と同じ Path、Domain、Secure、HttpOnly、SameSite、900秒の Max-Age を使います。更新のたびに refresh-token の期限を延ばすことはありません。Cookie の値が同じでも Set-Cookie の行で再発行を判定します。
- [画面](apps/client/auth/session-component.nx)は通信中に前の名前を消し、応答と現在の状態を分けて表示します。利用者照会では空でない2文字列を要求し、直後の再照会と名前が一致するかを確かめます。名前の表示元は再照会だけです。
- 更新・利用者照会の成功、失敗、取消の後は check-session を1回だけ呼びます。画面を破棄したときは再表示時に行います。再照会の失敗や取消で停止し、「状態を再確認」から再開できます。記事操作の401でも自動で更新や再送を行いません。
- ヘッダー到着前の取消と、Cookie が適用された後の本文受信中の取消では、再照会で送られる Cookie が異なります。refresh だけでも認証済みになるため、ログイン表示だけでは access の再発行を判定できません。
- 明示更新の本文は省略、空、JSON オブジェクト、配列を受け付けます。入力不備は400、XSRF 不備は403、100 KiB 超過は413、空でない本文のメディア型不備は415です。固定版では XSRF 不備とサイズ超過は500、型の省略と text/plain は本文が無視されて200でした。実際の JWT 検証、期限経過や失効の管理は M27.5 で扱います。

    python3 -B tools/check_refresh.py

[結合試験](tools/check_refresh.py)では[固定版の応答](tools/fixtures/refresh.json)と Native を照合します。Chrome では専用プロファイルの Cookie を削除・無効化し、再発行の有無、保護された記事送信、破損応答、リダイレクト拒否、取消、時間切れ、画面の破棄と再表示を調べます。--native-only で Native だけを実行できます。

## 工程と対応範囲

| 工程 | 移植元で確認する対象 | Naxus 側の方針・進捗 |
|---|---|---|
| M27.0 | 接続と復旧の前提 | Naxus 本体の記事デモで実証済み。復旧シナリオを再利用します。 |
| M27.1 | 画面12経路とフォールバック、API 27操作、7モデル、試験と配信 | 宣言一覧を作成済み。個々の動作は各工程で照合します。 |
| M27.2 | packages/error-code、共有 DTO | 個別ビルド、共有エラーコード、配列を持つ TagsDto、依存境界を開発 SDK で検証済みです。 |
| M27.3 | NestJS の入力検証、OpenAPI、応答と例外 | タグ・記事一覧の GET 往復、クエリ、入れ子、整数精度、エラー形式、取消を検証しました。記事作成の POST、XSRF ヘッダー、Cookie、追従拒否を追加しました。記事の部分更新 PUT と本文を返さない DELETE の往復を追加しました。お気に入り登録・解除で200の単一記事を確認しました。既存利用者の試験用ログインと302、Cookie の発行・削除、ログアウトと取消後の再照会を確認しました。新規利用者の保留・登録・再照会も確認しました。明示的なセッション更新と利用者照会のガードによる再発行、取消後の再照会を確認しました。 |
| M27.4 | packages/database の Prisma スキーマと移行 | PostgreSQL の専用 DB で制約、索引、関連、削除、タグ配列、競合を検証します。 |
| M27.5 | Google OAuth、登録保留、JWT、セッション更新と失効 | Cookie、CSRF、ログアウト、期限切れ、所有者以外の操作を試験します。 |
| M27.6 | apps/server の機能別コントローラーと CQRS | 一覧・フィード・タグ、記事とコメント、お気に入り、プロフィール、フォロー、設定、認証、サイトマップを認証状態別に照合します。 |
| M27.7–8 | apps/client の NGXS、フォームと各画面 | Store、履歴、遷移制御、通知、通信中表示、ページング、絞り込み、編集、IME、再試行を検証します。 |
| M27.9 | app.routes.server.ts | ルート単位で SSR と CSR を分け、初期 HTML、Hydration、二重取得と利用者ごとの分離を検証します。 |
| M27.10 | 英日 URL、翻訳、Markdown、SEO、同意と解析 | メタ情報、OG 画像、robots.txt、sitemap.xml、プライバシーポリシー、同意前後の通信を照合します。 |
| M27.11 | 単体・統合・E2E | 正常、拒否、DB 停止、応答喪失、競合、再接続後の表示・API・DB を照合します。 |
| M27.12 | 同じデータと操作での両版の性能 | ビルド、転送量、初期表示、操作、SSR、API、CPU、メモリを測ります。M26 回帰検査は別に行います。 |
| M27.13 | 5ワークフローと Terraform | CI、プレビュー、移行、GCP、監視、切り戻しを対象とし、外部での検証状況を分けて記録します。 |

## 実装前に確認する差異

- 移植元 README の /auth-login と /auth-register に対して、ルート宣言は /login と /register です。お気に入りはプロフィール内のタブで、専用の /profile/:username/favorites はルート宣言にありません。直接アクセスの実測を残します。
- API 27操作はコントローラーの宣言数です。/api/docs、/api/docs.json、/robots.txt、/sitemap.xml と SEO が参照する /og の配信元・応答は別に確認します。
- M27.0 デモの POST /articles/update は版番号を使います。移植元の PUT /api/articles/:slug と Article には同じ版番号がありません。更新競合と応答喪失時の再送方針は、契約を変える前に決定します。
