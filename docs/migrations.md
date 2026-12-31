# RealWorld の PostgreSQL 移行

[Schema.define](../migrations/schema.nx) が目標の定義です。ORM の[行型と問い合わせの生成](../tools/schema/main.nx)と Migration CLI が同じ定義を使います。初版だけの照合には同じファイルの initial を使います。宣言は生成・差分確認用です。配備には[承認一覧](../migrations/approved)とそこに記載した版の SQL を使います。

|版|親版|内容|
|---|---|---|
|[initial](../migrations/versions/initial.sql)|なし|固定コミット 2a8ad33 の Prisma 初期 SQL に合わせて realworld に7表42列を作成します。主キー7、一意索引7、通常索引11、外部キー9、所有列付きの SERIAL 5本です。|
|[replay](../migrations/versions/replay.sql)|initial|Article に version を追加し、別表 IdempotencyRecord とその主キー、期限索引2本を作成します。Migration の履歴は naxus_migration にあります。|
|[sessions](../migrations/versions/sessions.sql)|replay|SessionAccess にアクセス用 ID の照合値、親セッション番号、期限を保存します。親の削除時に連動して削除します。|

日時はタイムゾーンなしの TIMESTAMP(3) です。書き込み側で UTC ミリ秒を使います。更新時刻は版の代用にしません。初版は移植元と同じく Article.tags の NULL を許します。既存の NULL、空配列、要素の順序と重複を保ちます。読み出し時に列の NULL を空配列とし、NULL 要素・多次元配列を拒否する処理は業務側が担当します。記事の version は既存行も、挿入時に省略した新規行も1になります。NULL は指定できません。更新時の版の照合・加算は DB の自動処理に含みません。

## 配備経路

[隔離試験](../README.md#専用-db-で検証する)は接続設定を自分で用意します。以下は開発 SDK の CLI をこのリポジトリ直下から使う場合の手順です。接続先はプロジェクト外の libpq サービスファイルで指定します。DB 名や資格情報を SQL や承認一覧に入れません。管理するスキーマは [namespace](../migrations/namespace) の realworld です。ファイル末尾に改行を入れません。

- naxus_observe は対象 DB に対して読み取り専用です。naxus_observer ロールを作り、対象スキーマの USAGE と新規表を含む SELECT を用意します。
- naxus_migrate は対象 DB の CREATE、対象スキーマと既存オブジェクトの所有権を持つ専用ロールを使います。ロール名は naxus_migrate_ で始めます。アプリ用のロールと分けます。
- naxus_shadow は空の使い捨て DB と専用ロールを使います。DB 名は naxus_shadow_ で始め、対象と同じ DB やロールを指定しません。管理者権限はどの接続にも与えません。

|開始状態|手順|
|---|---|
|空の配備先|未適用版を確認し、`naxus migrate deploy` で initial、replay、sessions の順に適用します。|
|履歴のない既存 DB|固定版と同じスキーマであることを確認して `naxus migrate baseline initial` で初版だけを記録します。差がある場合は停止します。次に `naxus migrate deploy` で replay、sessions を適用します。|
|既に履歴がある配備先|`naxus migrate status` で未適用・失敗・ドリフトを区別し、未適用の版だけを配備します。|

sessions の適用後は[専用 DB の権限設定](../tools/article_db.py)に合わせて SessionAccess の権限を設定します。記事用の接続は参照のみ、認証用の接続は参照・挿入・削除に加え、期限処理の行ロック用に expiresAt 列の更新権限が必要です。

業務の読み書きと手動 DDL を止め、適用後に status、diff で履歴、実体、宣言の一致を確認します。未適用版のある status は終了値1です。失敗時は先に履歴と実体を確認します。直前の版に戻っている場合だけ、例えば `naxus migrate resolve --rolled-back replay` で取消を記録して再試行します。適用済み SQL を編集しません。将来の変更は `naxus migrate dev --create-only 新版名` で案を作ります。版名は英数字と下線を使います。レビュー後に versions に SQL を置き、版名・親版・ファイル全体の SHA-256・transaction を approved に追記します。

## 冪等性記録の契約

以下の10操作はすべて Idempotency-Key を必要とします。表は [固定版の API 一覧](inventory.md) と成功応答を基にしています。M27.4.7 で保存先と制約を用意し、M27.4.8 で[記事の作成・編集・削除](articles.md)を実装しました。M27.6 で[残る7操作](server.md)にも適用しました。

|操作|初回成功時に保存する結果|
|---|---|
|記事作成・編集|201・200 と article。slug、title、description、body、tagList、createdAt、updatedAt、favorited、favoritesCount、author と追加した記事の版を対象にします。|
|記事削除・コメント削除|204 と結果種別を記録し、応答本文を持ちません。|
|コメント作成|200 と comment。id、createdAt、updatedAt、body、author を対象にします。|
|お気に入り登録・解除|200 と操作直後の article。記事作成・編集と同じ許可項目を使います。|
|フォロー登録・解除|200 と profile。username、bio、image、following を対象とし、author も同じ項目に限ります。|
|設定変更|200 と本人の user。email、username、bio、image に限ります。|

- 認証済みの不変 ID、操作名、要求キーの組を主キーにします。登録と解除は別の操作です。対象と、期待版・省略と NULL の区別を含む正規化済み入力の照合値を保存します。削除後も照合するため、業務表からの連鎖削除は設定しません。認証情報、Cookie、トークン、要求全体、任意の応答ヘッダーは保存しません。[認証操作と Cookie の再発行](auth.md)はこの10操作から除外します。
- 取引内でキーを先に確保できるよう、resultKind、httpStatus、responseVersion、responseBody は NULL を許します。確定する前に結果種別・状態・応答形式の版と許可した JSON を同じ取引で記録します。本文のない成功では responseBody は NULL です。responseVersion は応答形式の版で、記事の version と独立です。失敗時はキーと業務変更をともに取り消します。
- 三つの時刻は同じ UTC の作成時刻を基準に指定します。作成から24時間未満は、同じ入力で閲覧権限も確認できた場合に初回結果を返します。異なる入力は409です。24時間以降は本文を消し、作成から7日間はキーで再実行を拒否します。7日以降にキーを削除すると、それ以後の重複防止は保証できません。削除処理の実行時刻にかかわらず期限を判定します。DB の索引はそれぞれ resultExpiresAt、keyExpiresAt を対象にします。
- 1文のバインドは現行 SDK で最大10個です。[型付きの試験](../tools/schema/versioned.nx)では予約の8個、結果の設定と対象指定の7個に分けました。試験は固定値による保存と読み出しを確認します。実際の記事の取引は各文で6個を使い、[同時到着と確定応答喪失](../tools/check_article_replay.py)を別に検査します。
