# Naxus RealWorld Example App

M27 で [Angular・NestJS 版](https://github.com/motora-dev/angular-nestjs-realworld-example-app) の全機能を Naxus Web、Naxus Native、PostgreSQL に移植します。M27.2 の Workspace で両方の検証用エントリを実行できます。Web 画面、HTTP サーバー、DB 接続は未実装です。

## 移植の基準

[宣言一覧](docs/inventory.md) は移植元のローカルブランチ ci/skip-database-migrate のコミット 2a8ad33 を固定して生成します。未コミットの変更は含めません。試験ファイル177件は移植範囲を調べる手掛かりです。合格数は振る舞いごとに別途記録します。

Python 3.11 以上（tomllib）、Git、`List<string>` フィールド対応の自己ホスト版 Naxus 開発 SDK、Node.js を PATH に設定し、このリポジトリ直下で実行します。

    python3 tools/inventory.py "$HOME/Projects/angular-nestjs-realworld-example-app" --check
    python3 tools/check_codes.py
    python3 tools/check_workspace.py

最初のコマンドは固定版の宣言と一覧を照合します。--check を外すと一覧を再生成します。抽出処理は固定版の宣言形式に合わせているため、版を変えるときはルートの書き方や件数も再確認します。次のコマンドは一時 Workspace に試験用 client と server を作り、packages/error-code の17件の文字列を JS と Native の debug・release で検証します。HTTP ステータス別の型制約と翻訳は未検証です。

## M27.2 の実行と境界

[naxus.workspace.toml](naxus.workspace.toml) で4メンバーを登録します。apps/client は JS、apps/server は Native です。両方が packages/error-code と packages/contracts を依存先に宣言します。共有側の公開対象は [ErrorCode](packages/error-code/src/error-code.nx) と [TagsDto](packages/contracts/src/tags-dto.nx) の2型です。共有パッケージ同士の依存はありません。画面状態は client、PostgreSQL の行型は server 内に置きます。

    naxus --package client check
    naxus --package client build
    node .naxus/out/client/debug/main.mjs
    naxus --package client build --release
    node .naxus/out/client/release/main.mjs
    naxus --package server check
    naxus --package server build
    .naxus/out/server/debug/server
    naxus --package server build --release
    .naxus/out/server/release/server

4構成とも `VALIDATION_ERROR`、`2`、`日本語` をこの順で1行ずつ出力します。後の2行は TagsDto のリスト長と2番目の値です。[Workspace 試験](tools/check_workspace.py) では実際の入口を検査・ビルド・実行した後、一時コピーで片側に17件の出力を追加し、他方の全成果物の SHA-256 と実行結果が変わらないことを両方向で確認します。共有エラーコードの変更と復元は両側の全4構成に反映されることを確認します。

| 不正な変更 | 使用した開発 SDK の check | [アプリ側の検査](tools/boundaries.py) |
|---|---|---|
| 未宣言のパッケージ参照、相対パスでの越境 | NX2612 | 拒否 |
| 公開パスに対する別の型名 | unresolved | 拒否 |
| 共有側からアプリへの循環依存 | workspace cycle | 拒否 |
| 循環を作らない逆依存、アプリ間の通常・開発依存宣言 | 通過 | 拒否 |
| 共有側に追加した内部クラスの直接 import | 通過 | 拒否 |

アプリ側ではメンバーと依存宣言を照合し、全 .nx のパッケージ間 import を公開パスと型名の組で検査します。現時点の単一名の import 構文に限定しています。28件の不正例のうち12件は SDK 単体の check を通過するため、変更時は Workspace 試験も実行します。

### 配列 DTO と M27.3 の確認事項

    python3 tools/probe_tags.py

[client](apps/client/main.nx) の入口で次のようにリストを初期化します。[server](apps/server/main.nx) でも同じ共有型を使います。

~~~nx
let result = new TagsDto { tags: new List<string> {} };
result.tags.add("日本語");
~~~

所有するリストを返す関数の直接指定も可能です。例えば `new TagsDto { tags: this.read(true) }` と書きます。名前付きリストや借用したリストを指定すると検査で拒否されます。`List<TagsDto>` への格納には独立した複製が必要なため、まだ対応していません。従来の開発 SDK では宣言時に `unsupported field type TagsDto.tags` と診断されます。

[DTO 試験](tools/probe_tags.py) は一時 Workspace で共有フィールド名を変え、両入口の check と debug・release ビルドが失敗すること、元に戻すと再び実行できることを検証します。空配列、Unicode、順序と重複、別々に返した値の独立性、名前付きリストの拒否も対象です。

#### M27.3 に引き継ぐ GET /api/tags

固定版の NestJS で Prisma と認証をモックにし、実際の api 接頭辞を付けてループバックで3件を照合しました。HTTP 200 の JSON オブジェクトで `tags` は必須の文字列配列です。記事なしでは `{"tags":[]}`、重複のある入力では `{"tags":["tag1","tag2","tag3"]}` でした。サーバーは Set と引数なしの sort() を使い、重複を取り除いて UTF-16 のコード単位で整列します。空文字や正規化形式の違いを保持し、𠮷 が U+E000 より先になることも確認しました。DTO 自体は整列や重複除去を行いません。

現行の HttpClient では応答が行に変換され、ルートのオブジェクトと1件の配列の区別や、配列の全要素の型検証ができません。次工程で JSON 変換方法を決めます。空配列は成功とし、欠落、null、非配列、非文字列の混入、不正なルート、破損 JSON、取消時に既存の表示が残ることを試験します。コールバック終了前に検査済みの値を確保する必要があります。RealWorld の HTTP 往復と PostgreSQL 接続は未実装です。

## 工程と対応範囲

| 工程 | 移植元で確認する対象 | Naxus 側の方針・進捗 |
|---|---|---|
| M27.0 | 接続と復旧の前提 | Naxus 本体の記事デモで実証済み。復旧シナリオを再利用します。 |
| M27.1 | 画面12経路とフォールバック、API 27操作、7モデル、試験と配信 | 宣言一覧を作成済み。個々の動作は各工程で照合します。 |
| M27.2 | packages/error-code、共有 DTO | 個別ビルド、共有エラーコード、配列を持つ TagsDto、依存境界を開発 SDK で検証済みです。 |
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
