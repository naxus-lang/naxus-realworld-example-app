# 記事の更新競合と再送

[10操作の契約](migrations.md#冪等性記録の契約)のうち、記事の作成・編集・削除を扱います。固定版 2a8ad33 への追加点は、編集開始時の版、条件付きの変更、操作キーと初回結果の保存です。送受信の具体的な形式は今回のアプリで選んだものです。

再送時に後続の更新を表示する手順は[統合と障害復旧](recovery.md)を参照してください。

## HTTP と画面

|経路|必要な要求ヘッダー|成功|
|---|---|---|
|GET /api/articles|なし|200 と一覧。版は詳細取得時に渡します。|
|GET /api/articles/:slug|なし|200 と [VersionedArticleDto](../packages/contracts/src/versioned-article-dto.nx) の version、article|
|POST /api/articles|Idempotency-Key|201 と version が1の作成結果|
|GET /api/articles/:slug/edit|認証必須|所有者にだけ版付き記事を返します。[画面の本人確認と再照会](web.md)も参照してください。|
|PUT /api/articles/:slug|Idempotency-Key、Article-Version|200 と版を1増やした更新結果。空の部分更新でも版を進めます。|
|DELETE /api/articles/:slug|Idempotency-Key、Article-Version|204、本文なし|

変更要求は[ブラウザと DB で照合したセッション](auth.md)と XSRF の照合が必要です。POST・PUT は application/json を指定します。本文の大きさ、メディア型、認証・CSRF、既知の項目と重複、ヘッダーを検査してから DB に進みます。キーは英数字とピリオド、下線、ハイフンの1～128文字、期待版は先頭ゼロのない十進整数で1～2147483647です。必須ヘッダーの欠落・重複・形式不正は400です。

1. [作成画面](../apps/client/create-article/create-article-component.nx)は入力を固定し、ログイン確認後、記事の採番前に乱数 UUID を作ります。[編集画面](../apps/client/edit-article/edit-article-component.nx)では対象と期待版も固定します。二重クリックは送信準備中から抑止します。
2. [再送用の記録](../apps/client/articles/attempts.nx)は /api/auth/me が返す User.publicId、キー、メソッド、slug、期待版、送信用本文です。送信前に同じタブの sessionStorage に書けなければ送信しません。利用者ごとに、作成と編集・削除で各1件です。成功時・確定した入力エラー時・明示破棄時に消します。保留分は24時間後の読み取りで失効します。別端末への引き継ぎやタブ終了後の復元は保証しません。
3. 取消、再読み込み、応答喪失、401・403・503 では自動再送しません。「同じ操作を再送」で本人照会を行い、保存済みの publicId と一致した場合だけ、記録済みの対象・版・入力・キーを使います。前回の結果が未確認のまま記録を破棄した場合、新しいキーで投稿すると重複する可能性があります。
4. 版競合では下書きを保持して更新・削除を止めます。「最新版を取得」で新しい版と内容を確認してから変更してください。次は新規操作となります。送信済みの記録と、画面上で編集中の下書きは別です。未送信の下書きは画面を離れると失われます。

本人照会と送信の間に Cookie が入れ替わる場合に備えて、画面は初回と再送の URL に expectedActor を付けます。サーバーはセッションから求めた主体との不一致や重複を拒否します。API で省略してもセッションと権限の検査は必須です。利用者名を変更しても同じ本人なら再送できます。別人が元の名前を取得しても再送は許可されません。従来の共通の保存先にある記録は publicId が一致したときだけ参照します。本人を特定できない形式は引き継ぎません。

## PostgreSQL での順序

[読み書きの入口](../apps/server/articles/article-store.nx)から [PgAsync](../apps/server/articles/article-query.nx) へ渡します。読み取りは realworld_reader、書き込みは realworld_writer の libpq サービスです。[試験用設定](../tools/article_db.py)の接続先は一時クラスタ内に限定します。access の sid と sub を期限内の RefreshToken.id と User.publicId に照合し、関連する User.id を求めます。記事の GET は任意認証です。利用できる access がない場合は匿名として読み取ります。

変更には PostgreSQL の既定の READ COMMITTED を使います。[固定 SQL](../apps/server/articles/article-sql.nx) の各文で主体・操作・キー・対象・期待版・入力 JSON の6個をバインドします。アプリは分岐ごとに SQL の雛形を選びます。PgData は全3文を先に登録し、最後の1列だけを受け取ります。

1. RefreshToken を FOR SHARE、User を FOR KEY SHARE で保護し、主体・操作・キーの組を INSERT します。競合時は先行取引を待ち、7日を過ぎた行だけを置き換えます。更新条件を満たさない行もロックされます。予約した行は resultKind に現在の取引 ID を入れて識別します。先行が取り消されれば後続が予約できます。
2. 次の文のスナップショットから予約行を参照し、この取引の予約だけを変更元にします。作成では DB が slug を決めます。更新・削除では slug、所有者、期待版を同じ WHERE 句に入れます。RETURNING の結果から、対象、結果種別、HTTP 状態、応答形式の版1と許可した応答だけを記録します。配列の NULL 要素や多次元など、結果列を読み出せない場合は確定前に取引を取り消します。
3. 条件不成立時は未使用の予約を消し、対象なし404、他の所有者403、版違い409を区別します。既存キーは業務変更を行わず、初回の照合値と期限を検査します。操作・対象・期待版・既知項目の有無と値を JSON 配列に正規化した UTF-8 の SHA-256 を使います。未知項目とオブジェクトのキー順は無視し、省略、null、空文字、配列の順序と重複は区別します。作成のタグは省略でも null でも記事上は空配列になります。省略は decodeInput で処理します。明示的な null は [作成処理](../apps/server/create-article/create-article-controller.nx)で decodePatch と inputState を使って確認し、入力全体を再検査します。照合には元の本文を使います。
4. 作成・編集の再送では現在も対象があり、同じ所有者である場合に限り保存した結果を返します。後続の更新で版が進んでも初回の結果を維持します。削除の再送は削除済みでも、同じ主体・操作・キー・対象・期待版を確認して204を返します。確認できた成功応答だけを確定後に送信します。

|状態|応答|扱い|
|---|---|---|
|期待版の不一致|409 ARTICLE_VERSION_CONFLICT|最新の内容と下書きを比較します。|
|キーに対応する対象や入力の相違|409 IDEMPOTENCY_CONFLICT|保存した結果を開示しません。|
|作成から24時間以上、7日未満|409 RESULT_EXPIRED|再実行せず、残っている本文を消します。|
|取引の確定を確認できない場合|503 RESULT_UNKNOWN|新規キーを発行せず、元の操作で確認します。|

結果の期限とキーの期限は、予約時の同じ UTC 時刻を基準にします。再送は期限を延長しません。7日以降は以前のキーを新規と扱い、重複防止を保証しません。[期限処理](../tools/prune/main.nx) は1回につき期限切れのキーを最大500件削除し、期限切れの結果本文を最大500件消去します。処理中の行は SKIP LOCKED で次回に回します。時刻による参照拒否は清掃の進捗に依存しません。ローカル起動時は毎分実行します。運用環境の定期実行や滞留監視は未設定です。

## 試験

[前提と起動](../README.md#専用-db-で検証する)に従い、開発 SDK の bin を PATH の先頭に置きます。アプリ直下で次を実行します。

~~~sh
python3 -B tools/check_article_replay.py
~~~

Debug・Release、各1・4ワーカーで API と DB を照合します。4ワーカーでは Chrome の画面・送信・DB の組も確認します。--native-only では画面を省き、--screenshots と未作成のディレクトリを指定すると Release の画面を保存します。競合の順序は [DB のロック](../tools/article_locks.py)で制御し、[確定前後の通信断](../tools/article_outages.py)は専用 Unix ソケットで発生させます。
