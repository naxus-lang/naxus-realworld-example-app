# M27.6　サーバーの契約

[固定版の27操作](inventory.md)のうち、[認証の8操作](auth.md)、[記事の読み書き](articles.md)と以下の操作を提供します。起動は [README](../README.md#ローカルで画面を起動する) を参照してください。画面からの操作と再照会は [Web の手順](web.md)に記載しています。

## 読み取り

|GET のパス|認証|200 の内容|
|---|---|---|
|/api/tags|不要|tags。記事のタグを重複なく UTF-16 順に返します。記事がない場合は空配列です。|
|/api/articles|任意|articles、articlesCount。tag、author、favorited とページ指定を受け取ります。|
|/api/articles/feed|必須|フォローしている利用者の記事です。offset、limit だけを受け取ります。|
|/api/articles/:slug|任意|version、article。記事がなければ404です。|
|/api/articles/:slug/edit|必須|所有者だけに version、article を返します。他者は403、記事なしは404です。|
|/api/articles/:slug/comments|任意|comments。記事がなくても空配列です。|
|/api/profiles/:username|任意|profile。ユーザー名、bio、image、following に限ります。存在しなければ404です。|
|/api/user|必須|本人の user。email、username、bio、image に限ります。|
|/api/sitemap|不要|articles の各要素は slug と更新日時 updatedAt だけです。|

記事とコメントは作成日時の降順、同時刻なら内部番号の降順です。時刻は UTC のミリ秒です。一覧とフィードはページ適用前の総数を返します。既定の offset は0、limit は20です。ページ外でも合計を保ちます。

公開 GET は有効な access がなくても利用できます。favoritesCount は全員の登録件数です。favorited と following は確認できた閲覧者の状態です。絞り込みの favorited には閲覧者と異なるユーザー名も指定できます。保護 GET は有効なセッションがないと401です。業務経路に refresh 用 Cookie は送りません。

## 変更と再照会

[認証と CSRF](auth.md)を確認し、[10操作の保存規約](migrations.md#冪等性記録の契約)を使います。すべての変更で Idempotency-Key が必須です。1～128文字の ASCII 英数字とピリオド、下線、ハイフンを使います。Article-Version が必要なのは記事の編集・削除です。画面は送信直前に /api/auth/me で確認した publicId を expectedActor に指定できます。アカウント切替の検出に使い、許可はブラウザとの対応・セッション行・対象の権限で決めます。

|操作|入力|成功|
|---|---|---|
|POST /api/articles/:slug/comments|comment.body は空でない文字列です。|200、comment。id は数値で、body、createdAt、updatedAt、author を含みます。|
|DELETE /api/articles/:slug/comments/:id|正の十進整数で先頭ゼロなし、上限2147483647です。本文は空です。|投稿者に限り204、本文なしです。|
|PUT /api/user|user の email、username、bio、image を部分指定します。|200、user。名前・メールが他者と重複すると409です。|
|POST・DELETE /api/articles/:slug/favorite|空本文、または JSON オブジェクト・配列です。内容は使いません。|200、version と操作直後の article です。|
|POST・DELETE /api/profiles/:username/follow|お気に入りと同じ形式です。自己フォローも固定版と同様に許可します。|200、操作直後の profile です。|

設定の username は3文字以上です。登録時の英数字と下線の制限は設定変更には適用しません。email は引用符を使わないローカル部と ASCII のドメイン名に対応します。[検査](../apps/server/settings/mailbox.nx)は固定版の IsEmail と完全には一致しません。email と username に null は指定できません。bio と image は省略で維持、null で消去、空文字はそのまま保存します。OAuth のため password は更新に使わず、照合値・保存結果にも含めません。変更対象の4項目がすべて省略された場合は更新日時を維持し、現在値を初回の結果として保存します。本文は100 KiB までです。JSON の構文不正や既知キーの重複は400、項目不正は422です。固定版とすべての診断の順序や文言の一致は保証しません。

- [SessionCookies](../apps/server/auth/session-cookies.nx) がブラウザに結び付いたアクセス用 ID の照合値を計算し、[Native](../apps/server/articles/article-sql.nx) がSessionAccess と RefreshToken の有効期限と親子関係を確認します。読み取りと同じく、User.id を DB から取得します。設定変更はユーザーの一意列を変更できるため、予約前に本人の行を FOR UPDATE で保護します。
- [書き込み](../apps/server/articles/article-store.nx)は6個のパラメーターを渡します。記事の既存の照合形式は維持します。追加7操作は操作、パスの対象、削除コメント番号、使用する項目を正規化し、[再送の照合](../apps/server/replay-sql.nx)に使います。ユーザー入力を SQL 文字列には連結しません。
- [コメント](../apps/server/comments/comment-sql.nx)と[設定](../apps/server/settings/settings-sql.nx)は RETURNING から初回の許可項目を組み立てます。[お気に入りとフォロー](../apps/server/relations.nx)は対象をロックし、複合キーに対する追加・解除後に同じ取引の別の文で結果を取得します。すでに希望の状態なら対象行数を変えません。記事の版も進めません。変更後の投影失敗は取引ごと取り消します。
- 再送では対象と現行の権限を再確認します。初回対象の識別にはコメントとユーザーの publicId、お気に入りの記事の内部番号を使います。同名の別人にはフォロー結果を再利用できません。削除成功の再送は対象が消えていても入力を照合して204を返します。
- 24時間未満の同一入力には保存した結果を返します。その後の操作で状態が変わっていても同じです。入力違いは409 IDEMPOTENCY_CONFLICT、24時間以上7日未満は409 RESULT_EXPIRED です。7日以降は再実行され得ます。認証の更新は別処理です。
- 取消、通信断、503 RESULT_UNKNOWN は未確認として、該当する GET と本人を照会します。結果から特定できない場合は未確認を維持し、本人が選んだ場合だけ同じ対象・版・入力・キーで再送します。再ログインや画面復元だけで書き込みを再実行しません。

## 固定コミットとの差と試験

2a8ad33 の公開 GET は閲覧者の情報を設定するガードを通らず、ログイン中でも個人の状態が false になります。固定版は有効期限内の access があれば refresh の失効後も保護操作を受け付けます。移植版は現在のセッションを確認します。固定版のコメント削除は番号と投稿者だけを検査します。移植版は URL の記事とコメントの対応も検査し、不一致なら404にします。M27.11 で[タグの取得](../apps/server/tags/tag-source.nx)を PostgreSQL に接続しました。記事の作成・削除は次の GET に反映されます。

~~~sh
python3 -B tools/check_api.py
python3 -B tools/check_identity.py
python3 -B tools/check_article_replay.py
~~~

[API 試験](../tools/check_api.py)は Debug・Release の各1・4ワーカーで、[27操作と5状態](../tools/api_matrix.py)、[入力、再送と同時実行](../tools/api_replay.py)、[確定後の応答喪失と再起動](../tools/api_outages.py)を確認します。--quick は Debug の1ワーカーだけです。試験専用のトリガーが変更された表名と操作だけを数えます。27操作の一覧では保留なしの登録と認可拒否を調べます。[コントローラー64件の比較](../tools/api_parity.py)では登録待ちのセッションからの登録、本人失効時の拒否、記事や設定の変更も検査します。Chrome を使う復旧手順は[統合と障害復旧](recovery.md)を参照してください。[旧通信試験](transport.md)は一時コピーで 4c8d0dc を使います。
