# Naxus RealWorld Example App

M27 で [Angular・NestJS 版](https://github.com/motora-dev/angular-nestjs-realworld-example-app) の全機能を Naxus Web、Naxus Native、PostgreSQL に移植します。現在は移植範囲の棚卸しと共有エラーコードの試験まで進んでいます。アプリ本体はまだ起動できません。

## 移植の基準

[宣言一覧](docs/inventory.md) は移植元のローカルブランチ ci/skip-database-migrate のコミット 2a8ad33 を固定して生成します。未コミットの変更は含めません。試験ファイル177件は移植範囲を調べる手掛かりです。合格数は振る舞いごとに別途記録します。

Python 3、Git、Naxus SDK、Node.js を PATH に設定し、このリポジトリ直下で実行します。

    python3 tools/inventory.py ../../angular-nestjs-realworld-example-app --check
    python3 tools/check_codes.py

最初のコマンドは固定版の宣言と一覧を照合します。--check を外すと一覧を再生成します。抽出処理は固定版の宣言形式に合わせているため、版を変えるときはルートの書き方や件数も再確認します。次のコマンドは一時 Workspace に試験用 client と server を作り、packages/error-code の17件の文字列を JS と Native の debug・release で検証します。HTTP ステータス別の型制約と翻訳は未検証です。

## 工程と対応範囲

| 工程 | 移植元で確認する対象 | Naxus 側の方針・進捗 |
|---|---|---|
| M27.0 | 接続と復旧の前提 | Naxus 本体の記事デモで実証済み。復旧シナリオを再利用します。 |
| M27.1 | 画面12経路とフォールバック、API 27操作、7モデル、試験と配信 | 宣言一覧を作成済み。個々の動作は各工程で照合します。 |
| M27.2 | packages/error-code、共有 DTO | エラー文字列のみ移植済み。apps/client と apps/server から共有パッケージを参照し、共有側からアプリへの依存を禁止する構成を試します。 |
| M27.3 | NestJS の入力検証、OpenAPI、応答と例外 | HttpClient と HTTP サーバーで JSON、配列、整数、null・省略、Cookie、リダイレクト、取消を検証します。 |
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
