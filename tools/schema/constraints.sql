-- Exercises the migrated tables in the private cluster. Explicit IDs leave SERIAL untouched.
BEGIN;
SET LOCAL search_path=realworld;
DO $checks$
DECLARE
  test record;
  failed_name text;
BEGIN
  FOR test IN SELECT * FROM (VALUES
    ('User_publicId_key', $$UPDATE "User" SET "publicId"='author' WHERE id=2$$),
    ('User_email_key', $$UPDATE "User" SET email='a@example.invalid' WHERE id=2$$),
    ('User_username_key', $$UPDATE "User" SET username='alice' WHERE id=2$$),
    ('Article_slug_key', $$UPDATE "Article" SET slug='first' WHERE id=2$$),
    ('Account_provider_sub_key', $$INSERT INTO "Account" SELECT 9, now(), now(), 2, provider, sub, email FROM "Account"$$),
    ('Comment_publicId_key', $$INSERT INTO "Comment" SELECT 9, "publicId", now(), now(), body, 2, 1 FROM "Comment"$$),
    ('RefreshToken_token_key', $$INSERT INTO "RefreshToken" SELECT 9, token, 2, now(), now() FROM "RefreshToken"$$),
    ('Favorite_pkey', $$INSERT INTO "Favorite" SELECT * FROM "Favorite"$$),
    ('Follow_pkey', $$INSERT INTO "Follow" SELECT * FROM "Follow"$$)
  ) AS cases(expected, stmt) LOOP
    BEGIN
      EXECUTE test.stmt;
      RAISE EXCEPTION 'missing uniqueness check %', test.expected;
    EXCEPTION WHEN unique_violation THEN
      GET STACKED DIAGNOSTICS failed_name = CONSTRAINT_NAME;
      IF failed_name IS DISTINCT FROM test.expected THEN RAISE; END IF;
    END;
  END LOOP;
  FOR test IN SELECT * FROM (VALUES
    ('Account', 'userId'), ('Article', 'userId'), ('Comment', 'articleId'), ('Comment', 'userId'),
    ('Follow', 'followerId'), ('Follow', 'followingId'), ('Favorite', 'userId'),
    ('Favorite', 'articleId'), ('RefreshToken', 'userId')
  ) AS cases(tbl, col) LOOP
    BEGIN
      EXECUTE format('UPDATE %I SET %I=-99',test.tbl,test.col);
      RAISE EXCEPTION 'missing foreign key on %.%', test.tbl, test.col;
    EXCEPTION WHEN foreign_key_violation THEN
      GET STACKED DIAGNOSTICS failed_name = CONSTRAINT_NAME;
      IF failed_name IS DISTINCT FROM test.tbl || '_' || test.col || '_fkey' THEN RAISE; END IF;
    END;
  END LOOP;
  BEGIN
    UPDATE "Article" SET version=NULL;
    RAISE EXCEPTION 'nullable version';
  EXCEPTION WHEN not_null_violation THEN NULL;
  END;
END
$checks$;
ROLLBACK;
