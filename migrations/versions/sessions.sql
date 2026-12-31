CREATE TABLE "realworld"."SessionAccess" ();
ALTER TABLE "realworld"."SessionAccess" ADD COLUMN "digest" text NOT NULL;
ALTER TABLE "realworld"."SessionAccess" ADD COLUMN "sessionId" integer NOT NULL;
ALTER TABLE "realworld"."SessionAccess" ADD COLUMN "expiresAt" timestamp(3) NOT NULL;
ALTER TABLE "realworld"."SessionAccess" ADD CONSTRAINT "SessionAccess_pkey" PRIMARY KEY ("digest");
CREATE INDEX "SessionAccess_sessionId_idx" ON "realworld"."SessionAccess" ("sessionId");
CREATE INDEX "SessionAccess_expiresAt_idx" ON "realworld"."SessionAccess" ("expiresAt");
ALTER TABLE "realworld"."SessionAccess" ADD CONSTRAINT "SessionAccess_sessionId_fkey" FOREIGN KEY ("sessionId") REFERENCES "realworld"."RefreshToken" ("id") ON DELETE CASCADE ON UPDATE CASCADE;
