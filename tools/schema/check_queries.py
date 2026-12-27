"""Run generated Native queries on the initial schema from the pinned migration."""
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory
import subprocess
import sys

from check import HERE, MIGRATIONS, PIN, compare, initial_generator, run

# Keep the existing schema generator and its output-only tests independent of ORM.
IMPORTS = """import { PgQueries } from '@naxus/orm/generate/pg-queries';
import { PgSelect } from '@naxus/orm/generate/pg-select';
import { SelectPart } from '@naxus/orm/generate/select-part';
"""
QUERIES = """    if (this.queries.emit("realworld", columns, keys, "generated") == false) { return 2.0; }
    let page = new List<SelectPart> {};
    page.add(this.select.join("a", "comments", "c", true));
    page.add(this.select.field("a", "id", "id"));
    page.add(this.select.field("a", "slug", "slug"));
    page.add(this.select.field("c", "body", "message"));
    page.add(this.select.order("c", "id", false));
    page.add(this.select.page());
    if (this.select.emit("realworld", columns, keys, "Article", "a", "ArticlePage", page, "generated") == false) { return 3.0; }
    let pairs = new List<SelectPart> {};
    pairs.add(this.select.join("f", "follower", "a", false));
    pairs.add(this.select.join("f", "following", "b", false));
    pairs.add(this.select.field("a", "username", "source"));
    pairs.add(this.select.field("b", "username", "target"));
    if (this.select.emit("realworld", columns, keys, "Follow", "f", "FollowNames", pairs, "generated") == false) { return 4.0; }
"""
SEED = """
INSERT INTO "User" ("publicId", "updatedAt", username, email)
VALUES ('u1', now(), 'alice', 'a@example.test'), ('u2', now(), 'bob', 'b@example.test');
INSERT INTO "Article" (slug, title, body, "userId") VALUES ('first', 'title', 'body', 1);
INSERT INTO "Comment" ("publicId", "updatedAt", body, "articleId", "userId")
VALUES ('c1', now(), 'one', 1, 2), ('c2', now(), 'two', 1, 2);
CREATE ROLE reader LOGIN;
GRANT USAGE ON SCHEMA realworld TO reader;
GRANT SELECT ON ALL TABLES IN SCHEMA realworld TO reader;
"""
EXPECTED = ('INSERT INTO "realworld"."Article" ("slug", "title", "body", "tags", "userId")'
            ' VALUES ($1::text, $2::text, $3::text, $4::text[], $5::integer) RETURNING'
            ' "id", "createdAt", "updatedAt", "slug", "title", "description", "body", "tags", "userId"\n')


def verify(sdk, source, compiler, work):
    driver = sdk/'bin/naxus-compiler'
    cluster = run_path(str(compiler/'scripts/test-web-pg.py'))['cluster']
    ddl = run('git', '-C', source, 'show', PIN+'migrations/20251225173241_init/migration.sql', cwd=work)
    schema = initial_generator()
    assert schema.count('    return 0.0;') == 1
    schema = IMPORTS + schema.replace('private schema: PgSchema',
                                      'private schema: PgSchema, private queries: PgQueries, private select: PgSelect')
    schema = schema.replace('    return 0.0;', QUERIES+'    return 0.0;')
    program = (HERE/'queries.nx').read_text().replace('host=/private/naxus-test-socket ', '')
    previous = None
    for mode, flags in [('debug', []), ('release', ['--release'])]:
        root = work/mode
        out = root/'generated'
        out.mkdir(parents=True)
        entry = root/'main.nx'
        (root/'schema.nx').write_bytes((MIGRATIONS/'schema.nx').read_bytes())
        entry.write_text(schema)
        run(driver, 'build', entry, sdk, 'schema', *flags, cwd=root)
        compare(source, run('./schema/naxus', cwd=root))
        files = {p.name: p.read_bytes() for p in out.iterdir()}
        assert len(files) == 39
        if previous:
            assert previous == files
        previous = files
        assert b'ignore_provider__sub(' in files['account-query.nx']
        assert b'ignore_username(' in files['user-query.nx']
        assert b'ignore_token(' in files['refresh-token-query.nx']
        assert b'ignore_publicId(' in files['comment-query.nx']
        entry.write_text(program)
        run(driver, 'build', entry, sdk, 'app', *flags, cwd=root)
        with cluster(52545) as (env, sql):
            sql('CREATE SCHEMA realworld; SET search_path TO realworld;\n'+ddl+SEED)
            response = subprocess.check_output([root/'app/naxus'], env=env, cwd=root, text=True, timeout=20)
            assert response == EXPECTED, response
            assert sql('SELECT "userId","articleId" FROM realworld."Favorite"') == '2|1'
            assert sql('SELECT count(*) FROM realworld."Article"') == '2'
            assert sql("SELECT count(*) FROM pg_stat_activity WHERE application_name='nx_schema_queries'") == '0'
        print(mode, '39 generated files, 5 binds, 1 favorite, 2 parents, 2 comments, follower and following OK')
    for old, new, diagnostic in [
        ('ignore_userId__articleId', 'ignore_userId', 'unresolved method'),
        ('ignore_userId__articleId', 'ignore_articleId', 'unresolved method'),
        ('ignore_followerId__followingId', 'ignore_followingId', 'unresolved method'),
        ('articles.insert(save, post)', 'articles.ignore_title(save, post)', 'unresolved method'),
        ('articles.insert(save, post)', 'articles.ignore_userId(save, post)', 'unresolved method'),
        ('articles.insert(save, post)', 'articles.ignore_slug(save, favorite)', 'FavoriteInsert'),
    ]:
        assert old in program
        entry.write_text(program.replace(old, new))
        result = run(driver, 'compile', entry, sdk/'packages', 'bad.ll', cwd=root, status=1)
        assert diagnostic in result and not (root/'bad.ll').exists(), result
        print('rejected', new)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('requires assertions')
    with TemporaryDirectory() as tmp:
        verify(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]), Path(tmp).resolve())
