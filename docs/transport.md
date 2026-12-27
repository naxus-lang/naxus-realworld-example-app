# M27.3 の固定応答と通信試験の記録

以下は 4c8d0dc を使う旧契約です。手順と表示は当時の一時 Workspace のものです。リンクは現行ツリーの対応箇所を指します。対象版のソースは git show 4c8d0dc:パス で参照できます。現行の起動方法は [README](../README.md)、署名と DB を使う試験は[認証とセッション](auth.md)と[現行のサーバー](server.md)を参照してください。

### POST・DELETE /api/articles/:slug/favorite の契約

タグ一覧か記事一覧で「お気に入り」を選び、[登録・解除の画面](../apps/client/favorite-article/favorite-article-component.nx)を開きます。[M27.3 の固定5記事](../apps/server/articles/article-source.nx)と、試験用の2つの識別子 `created-fixture` と `日本語 +/a%2F?#` が対象です。他の利用者の記事にも登録できます。送信中に入力した slug は次の操作に使います。

| 操作 | 送信する本文 | 成功時の favorited | first の件数 | last の件数 |
|---|---|---|---|---|
| 登録（POST） | `{}` を application/json で送信 | true | 1 | 3 |
| 解除（DELETE） | 本文と Content-Type を省略 | false | 0 | 2 |

いずれも200と [SingleArticleDto](../packages/contracts/src/single-article-dto.nx) を返します。記事削除の204は受け付けません。JS は送信した slug、操作に対応する真偽値、非負の64ビット整数の件数（登録時は1以上）を検査し、確認できた応答だけを表示します。件数は応答から取得します。Native は他の利用者の登録分を基準に毎回計算するため、同じ操作を繰り返しても二重に加算・減算しません。一覧には保存しません。

- 旧版の Native の要求検査では、本文の省略、空本文、JSON オブジェクト・配列を受け付けます。中の項目は使いません。破損 JSON、最上位の null・数値・文字列・真偽値は400、未認証は401、XSRF 不備は403、未知の slug は404、100 KiB 超過は413、空でない本文のメディア型不備は415です。固定版では XSRF 不備・サイズ超過は500、未指定の型や text/plain では本文を無視して200になりました。
- 取消・切断・タイムアウトでは前回の確認結果と入力を残し、自動再送しません。Cookie の準備中に取り消すと書き込みは送信されません。送信後に取り消したときは「処理結果は未確認」と表示します。固定版と一時 PostgreSQL では、応答を受け取る前に通信を止めても、すでに確定した登録・解除は残りました。
- 固定版 2a8ad33 では Cookie を送っても、登録直後の詳細 GET は件数が増えた状態で favorited が false でした。原因と現行の動作は[認証とセッション](auth.md)に記載しています。

    python3 -B tools/check_favorite_article.py

[お気に入りの結合試験](../tools/check_favorite_article.py)は[固定版の応答例](../tools/fixtures/article-favorite.json)と Native を照合し、Chrome で送信内容、不正な記事・エラー応答、リダイレクト拒否、取消、遅延応答、再操作を debug・release で確認します。Native だけを実行する場合は --native-only を付けます。

### 既存利用者の試験用ログインとログアウト

**ループバック専用です。** 旧版の認証 API は公開の固定値を使います。Google への通信、本人確認、JWT、セッションの永続化・失効、CSRF 防御は含みません。外部に公開しないでください。

| 操作 | HTTP と [画面](../apps/client/auth/session-component.nx) の動作 |
|---|---|
| 初回表示 | GET /api/auth/check-session は匿名なら authenticated が false のみです。認証済みなら true と user の username・email・bio・image の文字列4項目を要求します。照会で access-token を発行しません。 |
| 試験用ログイン | ブラウザのリンクで GET /api/auth/login/google に進み、302でローカルの同意画面を開きます。承認すると GET /api/auth/callback が認証用 Cookie を発行し、302で / に戻ります。 |
| キャンセル | 認可を拒否すると /login?error=access_denied に戻ります。理由は1つのクエリ値として符号化し、画面には定型文を表示します。戻り先で再度セッションを照会します。 |
| ログアウト | POST /api/auth/logout に JSON の {} と x-xsrf-token を送ります。200かつ success が true なら応答を確認済みにします。直後の照会で未ログインに戻ったことを確認します。 |

旧版の Cookie の設定 は発行・削除で共用します。ローカルでは Domain を省略します。固定版の明示更新時だけ Domain が抜ける挙動は互換対象から除きます。すべて SameSite=Lax で、JS が読めるのは XSRF-TOKEN だけです。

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

[結合試験](../tools/check_auth.py) は [固定版から採取した応答](../tools/fixtures/auth.json) と Native の生のステータス、Location、個々の Set-Cookie を照合します。仮の Domain と Secure を付けた一時ビルドでも同じ試験を行います。Chrome では認可拒否、記事送信時の401と201、Path 別の削除、破損した応答、二重取消、古い応答、破棄・再表示を検証します。--native-only ではブラウザを省略できます。

### 新規利用者の登録保留・登録・再照会

「試験用ログイン」から「新規登録に進む」を選ぶと、コールバックで pending-registration を発行し、302 で /register に移動します。入力を中断するときは「ホームに戻る」、保留中の登録を開き直すときは「登録を再開」を使います。試験用のユーザー名だけを入力してください。

| 段階 | [画面](../apps/client/auth/register-component.nx) と [Native API](../apps/server/auth/registration-controller.nx) の契約 |
|---|---|
| GET /api/auth/pending-registration | 保留中は200と email を持つ JSON です。保留がないときや無効な Cookie では、本文0バイトかつ Content-Type なしの200です。この経路だけが空の200を受け入れます。null・破損した JSON・余分な項目はエラーです。 |
| POST /api/auth/register | [RegisterRequest](../packages/contracts/src/register-request.nx) から username だけを含むオブジェクトを送信します。半角英数字と下線を3文字以上使用します。201で id・username・email が揃い、名前とメールアドレスが一致したときだけホームに戻ります。 |
| GET /api/auth/check-session | 登録時に保留 Cookie を削除し、access-token と refresh-token を発行します。ホームの再照会で authenticated と user を検査し、登録した名前を表示します。 |

入力不備は422で、順序と重複を保った項目別エラーを表示します。保留 Cookie の欠落は400、不正な値は401、利用者名・メールの重複は409です。XSRF 不備は403、100 KiB 超は413、不適切なメディア型は415です。未知のキーは無視し、username の重複は400です。固定版では重複の後の値を採用し、XSRF 不備とサイズ超過は500、メディア型不備は422になりました。

- 登録の失敗・通信取消・時間切れ・応答の破損後は POST を再送しません。セッションを照会し、匿名と確認できた場合だけ保留情報を取得し直します。再照会に失敗した場合は未確認のまま停止します。入力をそのまま再利用できるのは保留中の場合です。
- 固定版の一時 PostgreSQL では、応答ヘッダーの受信前に取り消してもすでに登録が確定している場合があります。保留情報が見えても未登録とは断定できません。Cookie 適用後の本文受信中に取り消すと、再照会でログイン中になる場合があります。
- ローカル版は公開の試験値だけを使います。ユーザー名を試験用 Cookie に含めるため、接頭辞を除く上限は2038バイトです。重複は固定の利用者名と現在の試験用セッションで再現します。ID とメールは試験値です。ログアウト後の再ログインや別ブラウザでの重複照合には永続化が必要です。

[登録の結合試験](../tools/check_registration.py) は[固定版の応答](../tools/fixtures/registration.json)の識別子を置換して照合します。仮の Domain・Secure を設定した Native 試験も含みます。

    python3 -B tools/check_registration.py

### セッションの明示更新と利用者照会

試験用ログインまたは新規登録の後で、[ホームの認証欄](../apps/client/auth/session.html)から操作します。ここでのセッションはループバック専用の模擬セッションです。Cookie の値はブラウザに任せ、画面やログに出しません。

| 画面操作 | [Native の応答](../apps/server/auth/auth-controller.nx) | access-token の扱い |
|---|---|---|
| 状態を再確認 | GET /api/auth/check-session は有効な access または refresh があれば認証済みです。 | 再発行しません。 |
| 利用者を照会 | GET /api/auth/me は200で [id と username](../packages/contracts/src/current-user-dto.nx) を返します。どちらの Cookie も使えなければ401で UNAUTHORIZED を返します。 | 旧版のガードは有効な access を優先します。欠落・無効の場合だけ有効な refresh から再発行し、401でも削除しません。 |
| セッションを更新 | POST /api/auth/refresh に JSON の {} と x-xsrf-token を送ります。access の有無にかかわらず refresh を確認し、成功時は200で [success が true](../packages/contracts/src/refresh-dto.nx) を返します。 | 成功のたびに発行します。refresh の欠落なら401で削除せず、無効なら401で access・refresh・登録保留の3件を削除します。どちらも errorCode は空文字です。 |

- 発行する認証用 Cookie は access-token のみです。ログイン時と同じ Path、Domain、Secure、HttpOnly、SameSite、900秒の Max-Age を使います。更新のたびに refresh-token の期限を延ばすことはありません。Cookie の値が同じでも Set-Cookie の行で再発行を判定します。
- [画面](../apps/client/auth/session-component.nx)は通信中に前の名前を消し、応答と現在の状態を分けて表示します。利用者照会では空でない2文字列を要求し、直後の再照会と名前が一致するかを確かめます。名前の表示元は再照会だけです。
- 更新・利用者照会の成功、失敗、取消の後は check-session を1回だけ呼びます。画面を破棄したときは再表示時に行います。再照会の失敗や取消で停止し、「状態を再確認」から再開できます。記事操作の401でも自動で更新や再送を行いません。
- ヘッダー到着前の取消と、Cookie が適用された後の本文受信中の取消では、再照会で送られる Cookie が異なります。refresh だけでも認証済みになるため、ログイン表示だけでは access の再発行を判定できません。
- 明示更新の本文は省略、空、JSON オブジェクト、配列を受け付けます。入力不備は400、XSRF 不備は403、100 KiB 超過は413、空でない本文のメディア型不備は415です。固定版では XSRF 不備とサイズ超過は500、型の省略と text/plain は本文が無視されて200でした。現行の JWT と失効の検査は M27.5 に分けています。

    python3 -B tools/check_refresh.py

[結合試験](../tools/check_refresh.py)では[固定版の応答](../tools/fixtures/refresh.json)と Native を照合します。Chrome では専用プロファイルの Cookie を削除・無効化し、再発行の有無、保護された記事送信、破損応答、リダイレクト拒否、取消、時間切れ、画面の破棄と再表示を調べます。--native-only で Native だけを実行できます。
