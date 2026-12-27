# M27.10　多言語・SEO・コンテンツ

[起動手順](../README.md#ローカルで画面を起動する) ・ [画面の操作](web.md) ・ [初期 HTML の接続](initial.md) ・ [API](server.md)

## 英語と日本語の画面を開く

入口から /ja と /en を直接開けます。たとえば /ja/article/first?from=home で English を選ぶと、/en/article/first?from=home に移ります。表示言語を変えても記事・タグ・プロフィール・コメントのデータは翻訳しません。

- [開発中継](../tools/tags_server.py)は先頭の言語を優先します。言語がなければ Accept-Language の英日候補と優先度を読み、候補がなければ英語へ302で転送します。クエリを保持し、応答に Vary と no-store を付けます。API、画像、robots.txt、sitemap.xml などは言語転送の対象外です。
- 言語を変えると文書を読み直します。ブラウザではクエリとフラグメント、接続前のリンクでは公開用の検索条件を引き継ぎます。未送信の下書きは保存しません。同じ言語のアプリ内リンクでは従来の Router と Store を使います。末尾のスラッシュが一つの場合は同じ経路として検索条件を復元します。
- ログイン画面を経由する際は、元の画面と type、tab、tag、author、favorited、offset、limit、from をタブ内に保存します。認可コードやトークンを戻り先に含めません。[復帰画面](../apps/client/initial/return.html)は10分以内の同一オリジン・同一言語で許可した画面だけを一度使います。登録保留と拒否は選んだ言語の登録画面とログイン画面に戻します。保存できなければブラウザの言語を使います。認可の判定は[サーバー](auth.md)に残ります。
- [言語ごとのビルド](../tools/locales.py)は専用の一時コピーでルートに接頭辞を付けます。SDK が必須とする / には未登録画面を割り当て、通常の文書要求は中継で転送します。英語版は日本語の表示リテラルとテンプレートを[対訳表](../apps/client/i18n/en.json)で変換してからコンパイルします。未収録の日本語はビルドエラーになります。表示用の日本語だけを翻訳し、業務上の判定や保存に日本語の表示リテラルを使わないでください。
- [エラーの変換](../apps/client/i18n/error-text.nx)は共有17コード、汎用エラー、版競合・入力競合・結果期限、入力検査の理由を扱います。不明なコードを表示文に連結しません。再送の可否は HTTP 状態、応答の型、元のコードで判断します。
- [文書生成とブラウザ](../tools/route_pages.py)は、各言語で同じコンパイル済み画面を使います。初期値、言語、経路、アドレス、ビルドと DOM を照合します。違う言語のモジュールが届けば URL の言語で一度だけ再取得します。対応する初期値を使用できなければ通常の画面生成と GET に戻ります。

## 記事と検索向けの情報

[記事の本文](../apps/client/pages/reader.html)は公開記事の詳細だけ Markdown にします。編集欄、コメント、プロフィールはテキストのままです。[字句解析](../apps/client/vendor/marked.mjs)には移植元と同じ Marked 18.0.14 の配布済み ES module を使います。[ライセンス](../apps/client/vendor/marked.LICENSE)を同梱しています。追加のネットワーク取得はありません。

[要素の変換](../apps/client/initial/markdown.mjs)は見出し、段落、強調、打消し、引用、箇条書きと番号付きリスト、コード、区切り、改行、リンクを扱います。記事見出しの下から始めます。生 HTML と未対応の記法は文字として扱います。画像は代替テキストだけを表示します。リンクはサイト内の絶対パスか HTTP・HTTPS で認証情報を含まないものに限定します。解析前の長さが131,072 UTF-16単位を超える場合、変換が10,000トークンまたは深さ24を超える場合、解析失敗時は本文をテキストとして表示します。初期表示では文字と属性をエスケープし、接続時は同じトークンから作った DOM と照合します。以後も innerHTML への代入は使いません。

[メタ情報](../apps/client/initial/content.mjs)は初期表示と画面の切替で共用します。タイトル、説明、Open Graph、Twitter Card を更新し、公開画面には検索条件を除いた canonical と英日 alternate を付けます。記事は題名、説明と先頭3タグを使用します。開発環境は文書全体に X-Robots-Tag で noindex, nofollow を指定しています。

|配信先|内容|
|---|---|
|/og?title=First&tags=one,two|[macOS の描画処理](../tools/card.swift)で作る1200×630の PNG です。初回は swiftc で一時実行ファイルを作ります。タイトルとタグは標準入力から文字列として渡します。|
|/robots.txt|開発中継自身の sitemap.xml を示します。|
|/sitemap.xml|[公開データの変換](../tools/discovery.py)が、英日のホーム、プライバシー、記事を載せます。記事の最終更新日時を保持します。不正な応答や上流の失敗は503です。|
|/api/sitemap|Native の既存 JSON です。各記事の slug と updatedAt だけを返します。|

画像と XML の生成は開発中継が担当します。外部の Host ヘッダーを正規 URL に使いません。大規模なサイトマップの分割、他 OS の画像生成、本番向けの URL と公開設定は含みません。

## プライバシーと解析

[プライバシーポリシー](../apps/client/pages/privacy.html)に、公開範囲、必要な Cookie、タブ内の記録、解析の内容と設定変更を記載します。ローカル試験用の説明です。

[ブラウザの処理](../apps/client/initial/connect.mjs)は localStorage の cookie-consent に accepted または rejected を保存します。選択前、拒否、リセット、不正値、読み取り不能時は解析しません。許可後に表示した経路の種類と言語だけを同じオリジンの /_analytics に送ります。クエリだけの変更は数えません。送信に Cookie、認証情報、参照元を含めず、転送と再送は行いません。受信側は許可した値をメモリ上で集計し、終了時に破棄します。外部解析、広告、Google への実通信はありません。

## 試験

README の前提を整え、アプリ直下で実行します。

~~~sh
python3 -B tools/check_translations.py --upstream "$HOME/Projects/angular-nestjs-realworld-example-app"
python3 -B tools/check_content.py
python3 -B tools/check_routes.py
python3 -B tools/check_shell.py
python3 -B tools/check_screens.py
~~~

[翻訳試験](../tools/check_translations.py)は移植元の比較基準（Angular・NestJS 版 2a8ad33）のエラー辞書と、英日それぞれの Naxus の実行結果を照合します。[ブラウザ試験](../tools/check_content.py)は実際の開発配信で HTTP、DOM、履歴、認証復帰、配信の混在、解析の送信件数と受信件数を確認します。--quick で Debug のみ、--screenshots で Release の匿名画面と画像を未作成のディレクトリに保存できます。Naxus 版の旧通信試験で使う M27.3 の 4c8d0dc は別の一時コピーでのみ使用します。
