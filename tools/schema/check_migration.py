"""Compare the SDK planner with the unmodified SQL and declarations at the upstream pin."""
from pathlib import Path
from runpy import run_path
import sys
from tempfile import TemporaryDirectory

from check import MIGRATIONS, PIN, run


def verify(sdk, upstream, compiler, root):
    support = run_path(str(compiler / 'scripts/bootstrap/test-pg-migration.py'))
    entry = support['FIXTURE'].read_text()
    (root / 'schema.nx').write_bytes((MIGRATIONS / 'schema.nx').read_bytes())
    # Replace just the test schema, retaining the SDK test's manifest and output protocol.
    start = entry.index('    // Begin declaration.')
    end = entry.index('    // End declaration.')
    entry_point = entry[:start].replace("private schema: PgSchema", "private schema: Schema")
    program = "import { Schema } from '../schema.nx';\n" + entry_point.replace(
        'let space = "library"', 'let space = "realworld"') + '    this.schema.initial(columns, keys);\n' + entry[end:]
    ddl = run('git', '-C', upstream, 'show', PIN+'migrations/20251225173241_init/migration.sql', cwd=root)
    history = 'CREATE SCHEMA realworld; SET LOCAL search_path=realworld;\n' + ddl
    grant = 'GRANT USAGE ON SCHEMA realworld TO observer; GRANT SELECT ON ALL TABLES IN SCHEMA realworld TO observer;'
    baseline = None
    with support['cluster'](52946) as (env, sql):
        support['databases'](sql)
        for mode in ('debug', 'release'):
            exe = support['build'](sdk, root/mode, program, mode == 'release')
            diff = support['Cases'](exe, env, sql).run
            sql('SET client_min_messages=warning; DROP SCHEMA IF EXISTS realworld CASCADE')
            generated, _ = diff('initial')
            assert generated == diff('initial')[0]
            assert generated.encode() == (MIGRATIONS/'versions/initial.sql').read_bytes()
            if baseline:
                assert baseline == generated
            baseline = generated
            for token, n in [('CREATE TABLE', 7), ('ADD COLUMN', 42), ('PRIMARY KEY', 7),
                             ('CREATE UNIQUE INDEX', 7), ('CREATE INDEX', 11), ('FOREIGN KEY', 9),
                             (' serial ', 5), (' ON DELETE CASCADE ON UPDATE CASCADE', 9)]:
                assert generated.count(token) == n, (token, generated)
            sql(generated + grant)
            assert diff('initial', [generated]) == ('', [])
            assert diff('initial', [history]) == ('', [])
            sql('SET client_min_messages=warning; DROP SCHEMA realworld CASCADE; ' + history + grant)
            assert diff('initial', [generated]) == ('', [])
            sql('ALTER TABLE realworld."Article" ALTER COLUMN tags SET NOT NULL')
            diff('initial', [history], 'drift', ['drift changed column Article.tags'])
            sql('ALTER TABLE realworld."Article" ALTER COLUMN tags DROP NOT NULL; '
                'ALTER SEQUENCE realworld."Article_id_seq" OWNED BY NONE')
            diff('initial', [history], 'drift', ['drift changed column Article.id'])
            print(mode, '2a8ad33, 7 tables, 42 columns, 7 primary keys, 18 indexes, 9 foreign keys, '
                  'bidirectional catalog match, zero re-diff, nullability and serial drift OK')
    print('identical Debug and Release SQL')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Enable assertions')
    with TemporaryDirectory() as directory:
        verify(*(Path(p).resolve() for p in sys.argv[1:4]), Path(directory).resolve())
