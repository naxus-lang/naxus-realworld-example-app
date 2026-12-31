"""Verify the actual, pinned application migrations in a fresh socket-only cluster."""
from collections import Counter
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
import json
import shutil
import subprocess
import sys

from check import HERE, MIGRATIONS, PIN, run

TABLES = ('User', 'Account', 'Article', 'Comment', 'Follow', 'Favorite', 'RefreshToken')
SERIAL = ('User', 'Account', 'Article', 'Comment', 'RefreshToken')
RECORD = 'IdempotencyRecord'
SEED = """
SET LOCAL search_path=realworld;
INSERT INTO "User" ("publicId","updatedAt",username,email,bio) VALUES
 ('author','2026-01-02 03:04:05.678','alice','a@example.invalid',NULL),
 ('peer','2026-01-03 00:00:00','bob','b@example.invalid','');
INSERT INTO "Account" ("updatedAt","userId",provider,sub,email)
 VALUES (now(),1,'test','sub1','a@example.invalid');
INSERT INTO "Article" (slug,title,body,tags,"userId") VALUES
 ('first','記事','one',NULL,1), ('second','記事','two','{}',1),
 ('third','記事','three',ARRAY['a,b','日本語','a,b',''],1);
INSERT INTO "Comment" ("publicId","updatedAt",body,"articleId","userId")
 VALUES ('c',now(),'reply',1,2);
INSERT INTO "Follow" ("followerId","followingId") VALUES (1,2),(2,1);
INSERT INTO "Favorite" ("userId","articleId") VALUES (2,1);
INSERT INTO "RefreshToken" (token,"userId","expiresAt") VALUES ('fixture',1,'2027-01-01');
"""

# Inspect the system catalogs independently of the SDK planner. Keep column order,
# sequence ownership, constraint actions and full index definitions in the comparison.
CATALOG = """
WITH t AS (SELECT oid,relname::text AS name FROM pg_class
           WHERE relnamespace='realworld'::regnamespace AND relkind='r')
SELECT json_build_array('table',name) FROM t
UNION ALL
SELECT json_build_array('column',name,a.attname,a.attnum,format_type(a.atttypid,a.atttypmod),
                        a.attnotnull,pg_get_expr(d.adbin,t.oid),pg_get_serial_sequence(t.oid::regclass::text,a.attname))
FROM t JOIN pg_attribute a ON a.attrelid=t.oid
LEFT JOIN pg_attrdef d ON d.adrelid=t.oid AND d.adnum=a.attnum
WHERE a.attnum>0 AND NOT a.attisdropped
UNION ALL
SELECT json_build_array(CASE WHEN i.indisprimary THEN 'primary' WHEN i.indisunique THEN 'unique' ELSE 'index' END,
                        name,pg_get_indexdef(i.indexrelid))
FROM t JOIN pg_index i ON i.indrelid=t.oid
UNION ALL
SELECT json_build_array('foreign',name,k.conname,pg_get_constraintdef(k.oid),k.confupdtype,k.confdeltype)
FROM t JOIN pg_constraint k ON k.conrelid=t.oid AND k.contype='f'
UNION ALL
SELECT json_build_array('sequence',sequencename,data_type,start_value,min_value,max_value,increment_by,cycle,cache_size)
FROM pg_sequences WHERE schemaname='realworld'
"""


def catalog(c):
    return {tuple(json.loads(line)) for line in c.sql(CATALOG).splitlines()}


def check_initial(items):
    assert Counter(row[0] for row in items) == dict(table=7, column=42, primary=7, unique=7, index=11,
                                                    foreign=9, sequence=5)
    fields = {(r[1], r[2]): r[4:] for r in items if r[0] == 'column'}
    assert {k for k, v in fields.items() if not v[1]} == {
        ('Article', 'tags'), ('Article', 'description'), ('User', 'bio'), ('User', 'image')}
    assert fields['Article', 'tags'] == ('text[]', False, None, None)
    assert {v[0] for v in fields.values() if v[0].startswith('timestamp')} == {'timestamp(3) without time zone'}
    assert all(r[-2:] == ('c', 'c') for r in items if r[0] == 'foreign')
    assert {k: v[3] for k, v in fields.items() if v[3]} == {
        (name, 'id'): f'realworld."{name}_id_seq"' for name in SERIAL}


def check_additions(before, after):
    assert not before - after
    extra = after - before
    handles = {r for r in extra if r[1] == 'SessionAccess'}
    assert Counter(r[0] for r in handles) == dict(table=1, column=3, primary=1, index=2, foreign=1)
    assert {(r[2], r[4], r[5]) for r in handles if r[0] == 'column'} == {
        ('digest', 'text', True), ('sessionId', 'integer', True),
        ('expiresAt', 'timestamp(3) without time zone', True)}
    assert all(r[-2:] == ('c', 'c') and '"RefreshToken"' in r[3] for r in handles if r[0] == 'foreign')
    extra -= handles
    assert {r for r in extra if r[1] != RECORD} == {
        ('column', 'Article', 'version', 10, 'integer', True, '1', None)}
    assert Counter(r[0] for r in extra if r[1] == RECORD) == dict(table=1, column=12, primary=1, index=2)
    fields = [(r[2], r[4], r[5], r[6], r[7]) for r in sorted(extra, key=lambda r: r[3] if r[0] == 'column' else 0)
              if r[:2] == ('column', RECORD)]
    names = ('actorId operation requestKey target inputDigest createdAt resultExpiresAt keyExpiresAt '
             'resultKind httpStatus responseVersion responseBody').split()
    assert fields == [(name, 'integer' if name in ('actorId', 'httpStatus', 'responseVersion') else
                       'timestamp(3) without time zone' if name.endswith('At') else 'text', i < 8, None, None)
                      for i, name in enumerate(names)]
    assert {r[2].split(' USING ')[1] for r in extra if r[0] in ('index', 'primary')} == {
        'btree ("actorId", operation, "requestKey")', 'btree ("resultExpiresAt")', 'btree ("keyExpiresAt")'}
    print('SessionAccess with cascade, Article.version int4 DEFAULT 1 NOT NULL, replay table, ordered triple key and two expiry indexes added')


def snapshot(c):
    data = ' UNION ALL '.join(f"""SELECT '{t}',to_jsonb(r)-'version' FROM realworld."{t}" r""" for t in TABLES)
    seq = ' UNION ALL '.join(f"""SELECT '{t}',last_value,is_called FROM realworld."{t}_id_seq" """ for t in SERIAL)
    return c.sql(data + ' ORDER BY 1,2'), c.sql(seq + ' ORDER BY 1')


def verify_cascades(c):
    # Use explicit ids. A rolled-back nextval would still advance a sequence.
    assert c.sql("""
    BEGIN; SET LOCAL search_path=realworld;
    UPDATE "Article" SET id=41 WHERE id=1;
    UPDATE "User" SET id=51 WHERE id=1;
    UPDATE "User" SET id=52 WHERE id=2;
    SELECT (SELECT count(*) FROM "Comment" WHERE "articleId"=41 AND "userId"=52),
           (SELECT count(*) FROM "Favorite" WHERE "articleId"=41 AND "userId"=52),
           (SELECT count(*) FROM "Follow" WHERE ("followerId","followingId") IN ((51,52),(52,51))),
           (SELECT count(*) FROM "Account" WHERE "userId"=51),
           (SELECT count(*) FROM "RefreshToken" WHERE "userId"=51),
           (SELECT count(*) FROM "Article" WHERE "userId"=51);
    DELETE FROM "User" WHERE id=51;
    SELECT (SELECT count(*) FROM "User"), (SELECT count(*) FROM "Account"),
           (SELECT count(*) FROM "Article"), (SELECT count(*) FROM "Favorite"),
           (SELECT count(*) FROM "Follow"), (SELECT count(*) FROM "Comment"),
           (SELECT count(*) FROM "RefreshToken");
    ROLLBACK""") == '1|1|2|1|1|3\n1|0|0|0|0|0|0'


def pins():
    versions = MIGRATIONS / 'versions'
    expected = []
    for name, parent, count in [('initial', '-', 84), ('replay', 'initial', 17), ('sessions', 'replay', 8)]:
        source = (versions / (name + '.sql')).read_bytes()
        assert len(source.splitlines()) == count and source.endswith(b'\n') and b'\r' not in source
        expected.append(f'{name} {parent} {sha256(source).hexdigest()} transaction\n')
    assert (MIGRATIONS / 'approved').read_bytes() == ''.join(expected).encode()
    assert (MIGRATIONS / 'namespace').read_bytes() == b'realworld'
    return expected


def settled(c, first, approved):
    assert c.history() == f'initial|1|{first}|\nreplay|1|applied|\nsessions|1|applied|'
    rows = c.sql('SELECT version,parent,sha256 FROM naxus_migration.history ORDER BY seq')
    assert rows == '\n'.join('|'.join(x.split()[:3]).replace('|-|', '||') for x in approved)
    journal = c.sql('SELECT * FROM naxus_migration.history ORDER BY seq')
    state = snapshot(c)
    c.run('deploy')
    c.run('status')
    assert 'candidate' not in c.run('diff')
    c.run('dev --create-only unchanged', 'unchanged')
    assert not (c.dir / 'drafts/unchanged.sql').exists()
    assert c.sql('SELECT * FROM naxus_migration.history ORDER BY seq') == journal
    assert state == snapshot(c)
    print(first, 'three pinned hashes/parents, unchanged data, journal and sequences on redeploy, zero re-diff')


def orm(c, sdk, root, mode):
    folder = root / ('orm-' + mode)
    (folder / 'generated').mkdir(parents=True)
    driver = sdk / 'bin/naxus-compiler'
    flags = ['--release'] if mode == 'release' else []
    run(driver, 'build', HERE / 'main.nx', sdk, 'gen', *flags, cwd=folder)
    output = run('./gen/naxus', cwd=folder)
    assert 'primary|IdempotencyRecord|IdempotencyRecord_pkey|actorId,operation,requestKey|btree|asc' in output
    assert 'column|Article|version|integer|required|1' in output
    generated = {p.name: p.read_bytes() for p in (folder / 'generated').iterdir()}
    assert len(generated) == 45, len(generated)
    entry = folder / 'main.nx'
    program = (HERE / 'versioned.nx').read_text().replace('host=/private/naxus-test-socket ', '')
    entry.write_text(program)
    run(driver, 'build', entry, sdk, 'client', *flags, cwd=folder)
    ir = (folder / 'client/main.ll').read_text()
    assert '@PQsendQueryPrepared' in ir and 'PgMigration' not in ir and '@nxpq_open' not in ir
    c.sql('GRANT USAGE ON SCHEMA realworld TO writer; '
          'GRANT SELECT,INSERT,UPDATE ON realworld."Article",realworld."IdempotencyRecord" TO writer; '
          'GRANT USAGE ON SEQUENCE realworld."Article_id_seq" TO writer')
    sql = subprocess.check_output([folder/'client/naxus'], cwd=folder, env=dict(c.env, PGDATABASE=c.db),
                                  text=True, timeout=20)
    assert sql.endswith('WHERE "actorId" = $1::integer AND "operation" = $2::text AND "requestKey" = $3::text\n'), sql
    for before, after in [('ignore_actorId__operation__requestKey', 'ignore_actorId__operation'),
                          ('select_actorId__operation__requestKey', 'select_actorId__requestKey'),
                          ('articles.insert(save, post)', 'articles.ignore_version(save, post)')]:
        entry.write_text(program.replace(before, after))
        error = run(driver, 'compile', entry, sdk/'packages', 'bad.ll', cwd=folder, status=1)
        assert 'unresolved method' in error and not (folder/'bad.ll').exists(), error
    print(mode, '45 generated files, native int default, triple conflict/return/read, three invalid partial keys rejected')
    return generated


def replay_storage(c):
    # Check the storage contract only, using fixed instants rather than wall time.
    assert c.sql("""
    BEGIN; SET LOCAL search_path=realworld;
    SELECT count(*) FROM "IdempotencyRecord"
     WHERE "resultExpiresAt"="createdAt"+interval '24 hours'
       AND "keyExpiresAt"="createdAt"+interval '7 days' AND "responseBody" IS NOT NULL;
    INSERT INTO "IdempotencyRecord"
      ("actorId",operation,"requestKey",target,"inputDigest","createdAt","resultExpiresAt","keyExpiresAt")
    SELECT v.actor,v.op,v.k,target,"inputDigest","createdAt","resultExpiresAt","keyExpiresAt"
      FROM "IdempotencyRecord" CROSS JOIN (VALUES
        (2,'article.create','K1'),(1,'comment.create','K1'),(1,'article.create','K2')) v(actor,op,k);
    DELETE FROM "User" WHERE id=1;
    SELECT count(*) FROM "IdempotencyRecord";
    UPDATE "IdempotencyRecord" SET "responseBody"=NULL
      WHERE "resultExpiresAt"<=timestamp '2026-12-28 00:00:00.123';
    INSERT INTO "IdempotencyRecord" SELECT * FROM "IdempotencyRecord"
      ON CONFLICT ("actorId",operation,"requestKey") DO NOTHING;
    DELETE FROM "IdempotencyRecord" WHERE "keyExpiresAt"<=timestamp '2027-01-03 00:00:00.122';
    SELECT count(*),count("responseBody") FROM "IdempotencyRecord";
    DELETE FROM "IdempotencyRecord" WHERE "keyExpiresAt"<=timestamp '2027-01-03 00:00:00.123';
    SELECT count(*) FROM "IdempotencyRecord";
    ROLLBACK""") == '1\n4\n4|0\n0'
    print('independent actor/operation/key, no cascade on delete, 24h result removal and 7d key expiry fixture OK')


def interrupted_upgrade(c, dev, fixed, role, final):
    # Reject the last index after the table, column and first index have been created.
    c.select(dev)
    c.sql('CREATE SCHEMA realworld; SET LOCAL search_path=realworld;\n' + fixed, role)
    c.sql(SEED)
    original = snapshot(c)
    initial = catalog(c)
    c.run('baseline initial')
    c.sql("""CREATE FUNCTION public.reject_expiry() RETURNS event_trigger LANGUAGE plpgsql AS $$
      BEGIN
        IF to_regclass('realworld."IdempotencyRecord_keyExpiresAt_idx"') IS NOT NULL THEN
          RAISE EXCEPTION 'injected';
        END IF;
      END $$;
      CREATE EVENT TRIGGER reject_expiry ON ddl_command_end WHEN TAG IN ('CREATE INDEX')
      EXECUTE FUNCTION public.reject_expiry()""")
    command = 'dev --confirm ' + dev
    c.fail(command, 'ddl-P0001')
    c.sql('DROP EVENT TRIGGER reject_expiry')
    assert catalog(c) == initial and snapshot(c) == original
    assert c.history().endswith('replay|1|failed|ddl-P0001')
    c.fail(command, 'resolve-required')
    c.fail('resolve --applied replay', 'drift')
    c.run('resolve --rolled-back replay')
    c.run(command)
    assert c.history().endswith('replay|1|rolled-back|ddl-P0001\nreplay|2|applied|\nsessions|1|applied|')
    assert catalog(c) == final and snapshot(c) == original
    assert 'candidate' not in c.run('diff')
    print('last-index failure rolled back both additions, stopped until verified resolution, retry OK')


def verify(sdk, upstream, compiler, root):
    support = run_path(str(compiler / 'scripts/bootstrap/test-pg-deployment.py'))
    approved = pins()
    role = support['ROLE']
    fixed = run('git', '-C', upstream, 'show', PIN + 'migrations/20251225173241_init/migration.sql', cwd=root)
    with support['cluster'](53072) as (env, sql):
        support['setup'](sql)
        c = support['Project'](sdk, root, env)
        support['privileges'](c)
        shutil.copytree(MIGRATIONS, c.dir, ignore=shutil.ignore_patterns('pulled.nx', 'drafts'))
        (c.dir / 'drafts').mkdir()
        c.select('existing')
        c.sql('CREATE SCHEMA realworld; SET LOCAL search_path=realworld;\n' + fixed, role)
        initial = catalog(c)
        check_initial(initial)
        c.sql(SEED)
        original = snapshot(c)
        verify_cascades(c)
        c.fail('baseline replay', 'baseline-version')
        c.fail('deploy', 'drift')
        c.sql('ALTER SEQUENCE realworld."Article_id_seq" OWNED BY NONE', role)
        c.fail('baseline initial', 'unsupported')
        c.sql('ALTER SEQUENCE realworld."Article_id_seq" OWNED BY realworld."Article".id', role)
        c.sql('ALTER TABLE realworld."Article" ALTER COLUMN "updatedAt" DROP DEFAULT', role)
        c.fail('baseline initial', 'drift changed column Article.updatedAt')
        c.sql('ALTER TABLE realworld."Article" ALTER COLUMN "updatedAt" SET DEFAULT CURRENT_TIMESTAMP', role)
        assert c.sql("SELECT to_regnamespace('naxus_migration') IS NULL") == 't'
        assert snapshot(c) == original and catalog(c) == initial
        c.run('baseline initial')
        c.fail('baseline initial', 'already-managed')
        assert c.history() == 'initial|1|baseline|'
        assert snapshot(c) == original and catalog(c) == initial
        c.fail('status', 'pending replay')
        print('2a8ad33 seeded all 7 tables, baseline refused wrong version, serial ownership and timestamp drift')

        # Recreate the pending draft with only the prior version in a private copy.
        # The reviewed files and the applied version are never regenerated on deploy.
        pending = c.dir / 'versions/replay.sql'
        manifest = c.dir / 'approved'
        sessions = c.dir / 'versions/sessions.sql'
        sessions.rename(root/'sessions.sql')
        schema = c.dir / 'schema.nx'
        model = schema.read_text()
        start = model.index('    // Each short-lived')
        schema.write_text(model[:start] + model[model.index('  }', start):])
        manifest.write_text(approved[0])
        pending.rename(root/'pending.sql')
        c.run('dev --create-only replay', approved[1].strip())
        draft = c.dir / 'drafts/replay.sql'
        assert draft.read_bytes() == (root/'pending.sql').read_bytes()
        (root/'pending.sql').rename(pending)
        schema.write_text(model)
        (root/'sessions.sql').rename(sessions)
        manifest.write_text(''.join(approved).replace('replay initial ', 'replay other '))
        c.fail('deploy', 'history-parent')
        manifest.write_text(''.join(approved))
        pending.write_bytes(draft.read_bytes() + b'-- changed\n')
        c.fail('deploy', 'history-checksum')
        pending.write_bytes((MIGRATIONS / 'versions/replay.sql').read_bytes())
        assert c.history() == 'initial|1|baseline|' and snapshot(c) == original and catalog(c) == initial
        sessions.rename(root/'sessions.sql')
        manifest.write_text(''.join(approved[:2]))
        c.run('deploy', contains=['applied replay'])
        c.run('dev --create-only sessions', approved[2].strip())
        assert (c.dir/'drafts/sessions.sql').read_bytes() == (root/'sessions.sql').read_bytes()
        (root/'sessions.sql').rename(sessions)
        manifest.write_text(''.join(approved))
        c.run('deploy', contains=['applied sessions'])
        final = catalog(c)
        check_additions(initial, final)
        assert snapshot(c) == original
        assert c.sql('SELECT version, tags IS NULL, cardinality(tags) FROM realworld."Article" ORDER BY id') == (
            '1|t|\n1|f|0\n1|f|4')
        verify_cascades(c)
        c.sql((HERE/'constraints.sql').read_text())
        print('all 7 unique indexes, Follow and Favorite keys, all 9 missing parents and required version enforced')
        settled(c, 'baseline', approved)
        c.sql('ALTER TABLE realworld."Article" ALTER COLUMN version SET DEFAULT 2', role)
        c.fail('deploy', 'drift changed column Article.version')
        c.sql('ALTER TABLE realworld."Article" ALTER COLUMN version SET DEFAULT 1', role)
        assert snapshot(c) == original
        generated = orm(c, sdk, root, 'debug')
        replay_storage(c)

        c.select(support['LIVE'])
        assert c.sql("SELECT to_regnamespace('realworld') IS NULL") == 't'
        c.fail('baseline initial', 'drift')
        c.run('deploy', contains=['applied initial', 'applied replay', 'applied sessions'])
        assert catalog(c) == final
        c.sql(SEED)
        assert c.sql('SELECT count(*) FROM realworld."Article" WHERE version=1') == '3'
        assert snapshot(c)[1] == original[1]
        verify_cascades(c)
        c.sql((HERE/'constraints.sql').read_text())
        assert generated == orm(c, sdk, root, 'release')
        replay_storage(c)
        settled(c, 'applied', approved)
        interrupted_upgrade(c, support['DEV'], fixed, role, final)
        c.select(support['LIVE'])
        c.run('db pull')
        pulled = (c.dir/'pulled.nx').read_text()
        assert '"primary", "actorId", "operation", "requestKey"' in pulled
        assert '"Article", "version", "integer", false, "1"' in pulled
        (c.dir/'schema.nx').write_text(pulled)
        assert 'candidate' not in c.run('diff')
        assert c.sql("SELECT to_regnamespace('realworld') IS NULL", db='naxus_shadow_cli') == 't'
        print('matching empty deploy and data baseline, 5 sequences, all CASCADE edges, pull roundtrip OK')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Enable assertions')
    with TemporaryDirectory() as tmp:
        verify(*(Path(p).resolve(strict=True) for p in sys.argv[1:4]), Path(tmp).resolve())
