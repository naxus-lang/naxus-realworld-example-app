# 移植元の宣言一覧

対象コミット 2a8ad3312b7cbcbdbfe6b12dc9aa68273d98a95d

tools/inventory.py で生成します。実行結果や移植済みの件数は含みません。

## 画面とフォールバック（言語接頭辞を除く）（13）

- /  (Server)
- /article/:slug  (Server)
- /editor  (Client)
- /editor/:slug  (Client)
- /profile/:username  (Server)
- /settings  (Client)
- /login  (Client)
- /register  (Client)
- /error/401  (Server)
- /error/403  (Server)
- /error/404  (Server)
- /privacy-policy  (Server)
- /**  (Server)

## HTTP API（27）

- DELETE /api/articles/:slug  (apps/server/src/domains/article-edit/article-edit.controller.ts)
- DELETE /api/articles/:slug/comments/:id  (apps/server/src/domains/article-edit/article-edit.controller.ts)
- DELETE /api/articles/:slug/favorite  (apps/server/src/domains/article-edit/article-edit.controller.ts)
- DELETE /api/profiles/:username/follow  (apps/server/src/domains/profile/profile.controller.ts)
- GET /api/articles  (apps/server/src/domains/article-list/article-list.controller.ts)
- GET /api/articles/:slug  (apps/server/src/domains/article/article.controller.ts)
- GET /api/articles/:slug/comments  (apps/server/src/domains/article/article.controller.ts)
- GET /api/articles/:slug/edit  (apps/server/src/domains/article-edit/article-edit.controller.ts)
- GET /api/articles/feed  (apps/server/src/domains/article-list/article-list.controller.ts)
- GET /api/auth/callback  (apps/server/src/modules/auth/auth.controller.ts)
- GET /api/auth/check-session  (apps/server/src/modules/auth/auth.controller.ts)
- GET /api/auth/login/google  (apps/server/src/modules/auth/auth.controller.ts)
- GET /api/auth/me  (apps/server/src/modules/auth/auth.controller.ts)
- GET /api/auth/pending-registration  (apps/server/src/modules/auth/auth.controller.ts)
- GET /api/profiles/:username  (apps/server/src/domains/profile/profile.controller.ts)
- GET /api/sitemap  (apps/server/src/domains/sitemap/sitemap.controller.ts)
- GET /api/tags  (apps/server/src/domains/article-list/article-list.controller.ts)
- GET /api/user  (apps/server/src/domains/user/user.controller.ts)
- POST /api/articles  (apps/server/src/domains/article-edit/article-edit.controller.ts)
- POST /api/articles/:slug/comments  (apps/server/src/domains/article-edit/article-edit.controller.ts)
- POST /api/articles/:slug/favorite  (apps/server/src/domains/article-edit/article-edit.controller.ts)
- POST /api/auth/logout  (apps/server/src/modules/auth/auth.controller.ts)
- POST /api/auth/refresh  (apps/server/src/modules/auth/auth.controller.ts)
- POST /api/auth/register  (apps/server/src/modules/auth/auth.controller.ts)
- POST /api/profiles/:username/follow  (apps/server/src/domains/profile/profile.controller.ts)
- PUT /api/articles/:slug  (apps/server/src/domains/article-edit/article-edit.controller.ts)
- PUT /api/user  (apps/server/src/domains/user/user.controller.ts)

## PostgreSQL モデル（7）

- User
- Account
- Article
- Comment
- Follow
- Favorite
- RefreshToken

## 共有エラーコード（17）

- INTERNAL_SERVER_ERROR
- UNAUTHORIZED
- FORBIDDEN
- USER_NOT_FOUND
- EMAIL_ALREADY_EXISTS
- USERNAME_ALREADY_EXISTS
- ARTICLE_NOT_FOUND
- COMMENT_NOT_FOUND
- VALIDATION_ERROR
- USERNAME_REQUIRED
- USERNAME_TOO_SHORT
- USERNAME_INVALID_FORMAT
- EMAIL_INVALID
- TITLE_REQUIRED
- DESCRIPTION_REQUIRED
- BODY_REQUIRED
- COMMENT_BODY_REQUIRED

## 試験ファイルの配置（3）

- apps/client  74 件
- apps/server  102 件
- packages/error-code  1 件

## GitHub Actions（5）

- .github/workflows/cd-database.yml
- .github/workflows/cd-gcp.yml
- .github/workflows/cd-preview.yml
- .github/workflows/ci-check.yml
- .github/workflows/ci-test.yml
