# naxus-realworld-example-app

[共通ルール](https://github.com/naxus-lang/naxus-docs/blob/main/AGENTS.md) と[並行作業の手順](https://github.com/naxus-lang/naxus-docs/blob/main/development/parallel.md)に従います。隣接する `../naxus-docs/.agents/skills/` の対象スキルを参照します。

開始・再開時は [共通の GitHub Issues](https://github.com/naxus-lang/naxus-docs/issues) で既存の Issue 番号・対象領域・工程を確認します。[運用手順](https://github.com/naxus-lang/naxus-docs/blob/main/issues/README.md) と [Naxus Development](https://github.com/orgs/naxus-lang/projects/1) を参照します。新規課題は naxus-docs に集約し、管理する課題には `[Compiler] Short English title` のように領域名を付け、英語の要約、日本語の詳細、英語のラベルを使います。番号は GitHub が付けます。外部報告の領域名は受付後に補い、移行済みの旧 ID は本文に残します。公開できない内容を転記しません。

本人レビューでは原因分類と具体的な解決方法を 1 件ずつ合意し、検証方法も記録してから次へ進みます。未決なら修正・終了は保留します。設計課題とバグは別々の Issue として関連付けます。実装後に検証根拠と終了日を Issue に記録し、個別に Close します。参照は `Refs naxus-lang/naxus-docs#番号` とし、マージで自動終了させません。
