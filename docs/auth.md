# M27.5 認証とセッション

[起動手順](../README.md#ローカルで画面を起動する)はローカルの署名発行者、専用の PostgreSQL、ループバックのブラウザを使います。Google へ接続しません。ログインの選択肢は試験用発行者にだけあります。Native は固定 Cookie や利用者名で認証しません。

## Native API での Google 本人確認（M32.5.1）

[認可開始と交換](../apps/server/auth/google-login.nx)、[本人確認](../apps/server/auth/identity-tokens.nx)、[一時状態](../apps/server/auth/login-flows.nx)を Native API で実行できます。既存のアカウントは `/`、未登録は `/register` に分岐します。メールの一致だけでアカウントを結び付けません。この経路で行うのは分岐までです。登録保留情報の引き渡しとセッション発行は M32.5.2 の範囲です。従来の画面試験とセッションを伴う起動には、引き続き下記の中継を使います。

- Native の直接経路には開発 SDK と `realworld_auth` 接続を使います。API プロセスに `REALWORLD_ORIGIN`（HTTPS、ポート省略可、末尾スラッシュ・パスなし）、`REALWORLD_GOOGLE_CLIENT_ID`、`REALWORLD_GOOGLE_CLIENT_SECRET` を設定します。戻り先はその origin に `/api/auth/callback` を加えた固定 URL です。`REALWORLD_BRIDGE` を設定する従来の起動では Native の認可開始を無効にします。
- `GET /api/auth/login/google` は固定の [Google エンドポイント](../apps/server/auth/google-endpoints.nx) へ 302 を返します。認可コードと state を含む URL、Cookie、フォーム、ID トークンをログに残さず、外側で HTTPS、`Cache-Control: no-store`、`Referrer-Policy: no-referrer` を維持します。
- プロセス内のワーカーで最大2,048件を共有します。開始ブラウザに結び付けた state を5分以内に1回だけ消費し、排他を解放してから交換します。取消や交換失敗も再利用できません。満杯の間は新しい開始に 503 を返します。再起動や別個体への到着時は再ログインします。複数個体では開始からコールバックまで同一個体に振り分けるとやり直しを減らせます。
- 鍵は確認ごとに HTTPS で取得し、該当する `kid` が一つだけの場合に RS256 を検証します。Google の2つの issuer 表記を同じ provider に対応付け、署名と claim の検査後に provider と `sub` を照合します。
- 実 Google への接続は試験対象外です。`python3 tools/check_native_oidc.py` と `python3 tools/check_native_oidc.py --profile release` は一時ワークスペースの接続先をローカル発行者に入れ替え、開発 SDK、テスト専用 CA、使い捨て鍵、専用 PostgreSQL で確認します。入口に Python の中継を挟みません。期限試験は一時コピーで5分の定数を照合して短縮します。

## 従来の中継での責務と起動

- [認可コード処理](../apps/server/identity/oidc.py)、[署名・Cookie・CSRF](../apps/server/identity/credentials.py)、[同一オリジンの API 中継](../apps/server/identity/gateway.py)を Python 側に置きました。現行の Native のリダイレクトはローカルパスに限定されています。Google への遷移と鍵の取り扱いには既存の HTTPS、PyJWT、cryptography を使います。依存は [requirements.txt](../tools/requirements.txt) に固定しています。
- Google 用の入口は [identity.service.google_api](../apps/server/identity/service.py) です。apps/server をモジュールの探索先に置き、HTTPS の origin（パスなし）、client_id、client_secret、RSA 秘密鍵オブジェクト（2048ビット以上）、独立の csrf_key（乱数32バイト以上）、start_native を渡します。認可の戻り先は origin に /api/auth/callback を付けた値です。受信した Host は使いません。
- start_native は引数の起動ごとの乱数を REALWORLD_BRIDGE に設定した子を起動し、専用ポートを返し、退出時に停止するコンテキストマネージャーです。子には必要な DB サービス設定だけを追加します。google_api が返すポートへ同一オリジンの /api を中継します。外側で TLS を終端し、内部リスナーを非公開とする構成を想定しています。URL クエリ、Cookie、認可コード、鍵、環境変数、認証ヘッダーを記録しないでください。配備環境の鍵供給・TLS・監視は未構築です。
- 中継は外部の Cookie や任意ヘッダーをそのまま転送せず、検証結果と必要な項目だけを組み立てます。[Native 側の検査](../apps/server/auth/bridge.nx)は既存の C FFI と macOS の timingsafe_bcmp を使います。DB と認可の判断は [Native](../apps/server/auth/auth-controller.nx) が担います。確定後の発行指示を中継が実際の Cookie に変換します。中継・子・同一 OS アカウントは信頼境界の内側です。
- [認証専用接続](../apps/server/auth/session-query.nx)は realworld_auth を PgAsync.runInPool の1で開きます。記事用の realworld_writer・realworld_reader は0です。[専用 DB のロールと権限](../tools/article_db.py)で記事用の接続にはトークン列の読み取りを許可しません。試験時の移行は起動前に行います。HTTP の要求でスキーマを変更しません。

## 本人と登録

1. GET /api/auth/login/google で state、ブラウザの一時 Cookie、nonce、PKCE S256 の検証値を生成します。対応は5分間・一度限りです。GET /api/auth/callback で重複パラメーターや別ブラウザを拒否します。トークン交換・公開鍵取得は固定した HTTPS 接続先に限定し、転送を追いません。[OAuth 2.0 のセキュリティ勧告](https://www.rfc-editor.org/rfc/rfc9700.html)を参照してください。
2. Google の公開鍵、kid、RS256 署名、発行者、単一の対象クライアント、azp があればその一致、発行時刻、有効期限、nonce、確認済みメール、sub を検査します。[Google の OpenID Connect](https://developers.google.com/identity/openid-connect/openid-connect) に従い、識別には google と sub の組を使います。検証した sub とメールは可視 ASCII に限定しています。メールや利用者名が一致するだけでアカウントを結合しません。
3. [SessionStore](../apps/server/auth/session-store.nx) は Account.userId から User.id と User.publicId を引き、ブラウザに対応する以前のセッションを失効させます。既存ならセッションを作って / へ、未登録なら登録保留を発行して /register へ戻します。拒否時は /login?error=access_denied です。
4. GET /api/auth/pending-registration は保留中の email、または空の200です。[POST /api/auth/register](../apps/server/auth/registration-controller.nx) は本人確認済みの保留情報と username を使い、UUID の publicId を持つ User、Account、RefreshToken を同じ取引で作成します。入力不備422、保留なし400、無効401、重複409、成功201です。保留と access は [JWT の用途分離](https://www.rfc-editor.org/rfc/rfc8725.html#section-3.12)に沿って typ・aud・必須項目を検査し、ブラウザに結び付けます。保留は発行済み照合値も検査します。
5. 応答喪失後はセッションと必要に応じて保留を再照会します。取引の確定前と確定後の切断は、どちらも503になり得ます。保留が見えても登録結果は断定できません。再ログインで確認し、登録を自動再送しません。

## セッションと再発行

| 操作 | 認証の判断と結果 |
|---|---|
| GET /api/auth/check-session | 有効な access または refresh があれば authenticated と user の username・email・bio・image、匿名なら authenticated が false のみです。access は発行しません。 |
| GET /api/auth/me | access を優先し、使えなければ有効な refresh から access を発行します。id は publicId で、username は現在の名前です。どちらも使えなければ401です。 |
| POST /api/auth/refresh | refresh が必須です。欠落時は401で維持し、無効時は401で認証用3種を削除します。成功時に再発行するのは access だけです。 |
| POST /api/auth/logout | 対応するセッション行を削除して認証用3種を消します。独立したセッションは維持します。コピー済み access も以後の照会・変更で拒否されます。 |
| 記事一覧と詳細 | access と有効な DB 行があれば閲覧者の状態を反映し、それ以外は匿名です。refresh は Path のため記事 API へ届きません。 |
| 記事の変更 | 画面は送信前に /me で本人を照会し、[再送契約](articles.md)の publicId を比較します。API は取引内で本人と所有権を再検査します。 |

access の sub は User.publicId、sid は RefreshToken.id です。両方と関連先・有効期限を DB で照合します。refresh は64バイトの乱数を16進表記し、ブラウザ識別用乱数と結んだ SHA-256 だけを既存の token 列に保存します。更新は同じ行を共有ロックし、複数の更新で refresh の寿命を延ばしません。失効が先行していれば更新を拒否します。[期限処理](../tools/prune/main.nx)は期限切れセッションを1回に最大500件削除します。清掃を待たずに期限を検査します。

認証の再発行は[業務10操作のキーと初回結果](migrations.md#冪等性記録の契約)に含めません。取消や通信断で応答ヘッダーまで届いたかにより Cookie の適用が変わります。[画面](../apps/client/auth/session-component.nx)は更新・本人照会・ログアウト後に状態を1回照会します。照会自体に失敗した場合は手動確認まで停止します。業務変更を自動再送しません。

## Cookie と CSRF

全 Cookie は Domain を省略し SameSite=Lax とします。Google 用は発行・削除とも Secure です。ローカル試験の HTTP だけ Secure を外します。削除時は同じ Path で Max-Age=0 と過去の Expires を指定します。

| Cookie | Path | 寿命 | HttpOnly |
|---|---|---|---|
| access-token | / | 900秒 | 有 |
| refresh-token | /api/auth | 14日 | 有 |
| pending-registration | / | 1時間 | 有 |
| login-state | /api/auth | 5分 | 有 |
| csrf-session-id | / | 365日 | 有 |
| XSRF-TOKEN | / | ブラウザセッション | 無 |

認証状態の切り替えで CSRF 用の組を作り直します。変更要求ではブラウザ識別用乱数から HMAC で求めた値、XSRF-TOKEN、x-xsrf-token の一致を検査します。Origin がある場合は設定値に限定します。[OWASP の CSRF 対策](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html)を参照してください。

## 固定版との差と検査

固定コミット 2a8ad3312b7cbcbdbfe6b12dc9aa68273d98a95d の apps/server/src/modules/auth 以下のコントローラー、ガード、コマンド、サービス、リポジトリ、クライアントの認証状態と CSRF 処理、関連試験を基準としました。明示更新だけ Domain が異なる動作は採用しません。DB に refresh の原文を残す形式は引き継ぎません。以前のセッションや JWT を持ち込む移行は対象外です。

固定版では shared/decorators/current-user.decorator.ts が request.user を返し、GoogleAuthGuard がその値を設定します。記事一覧と詳細の GET は任意の CurrentUser を受け取りますがガードを実行せず、全体のガードは ThrottlerGuard です。両 presenter は利用者不明なら favorited を false にし、件数は独立に集計します。これは[旧試験の観測](transport.md)と整合します。今回の [記事 SQL](../apps/server/articles/article-sql.nx) は同じ DB の閲覧者と登録行を照合します。件数1で登録者は true、他者・匿名・失効後は false になることを確認しました。

- [check_identity.py](../tools/check_identity.py) はローカルの署名発行者と専用 PostgreSQL で拒否、期限、同時更新、登録競合、再起動、失効と確定前後の切断を調べます。[Google 用の検査](../tools/google_contract.py)は外向きの HTTPS 通信を試験用発行者に置換します。Google の実アカウント、TLS、同意画面、実鍵の更新は未検証です。
- [認証画面](../tools/identity_browser.py)と[記事試験](../tools/check_article_replay.py)で Chrome、API、DB を照合します。いずれも Debug・Release の1・4ワーカーで API を確認し、4ワーカーで Chrome を使います。--native-only は画面を省きます。
- state と保留の照合値は各2048件までの単一プロセス内にあります。再起動後の認可途中や登録保留はログインからやり直します。確定済みセッションは同じ鍵と DB で再開できます。複数の中継間での共有、鍵のローテーション、負荷制限、運用監視、実環境への配備、macOS arm64 以外での検証は残っています。
