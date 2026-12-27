"""Exercise pull and baseline only in a private cluster using the pinned initial database."""
from pathlib import Path
from runpy import run_path
import sys
from tempfile import TemporaryDirectory

from check import MIGRATIONS, PIN, run


def verify(sdk, upstream, compiler, root):
    support = run_path(str(compiler / 'scripts/bootstrap/test-pg-deployment.py'))
    fixed = run('git', '-C', upstream, 'show', PIN+'migrations/20251225173241_init/migration.sql', cwd=root)
    with support['cluster'](52965) as (env, sql):
        support['setup'](sql)
        c = support['Project'](sdk, root, env)
        support['privileges'](c)
        c.run('init realworld')
        entry = c.dir / 'schema.nx'
        model = (MIGRATIONS / 'schema.nx').read_text()
        # Select the fixed schema without re-declaring any of the seven tables.
        additions = '    this.additions(columns, keys);'
        assert model.count(additions) == 1
        entry.write_text(model.replace(additions, ''))
        created = c.run('dev --create-only initial')
        draft = c.dir / 'drafts/initial.sql'
        source = draft.read_text()
        assert len(source.splitlines()) == 84 and support['digest'](source) in created
        assert source.encode() == (MIGRATIONS / 'versions/initial.sql').read_bytes()
        c.approve('initial', source)
        c.select('existing')
        c.sql('CREATE SCHEMA realworld; SET LOCAL search_path=realworld;\n' + fixed, support['ROLE'])
        c.run('db pull')
        pulled = (c.dir / 'pulled.nx').read_text()
        assert pulled.count('schema.column(') == 42 and pulled.count('schema.foreign(') == 9
        assert pulled.count('schema.key(') == 25 and 'Example' not in pulled
        c.run('baseline initial')
        assert c.history() == 'initial|1|baseline|'
        assert 'candidate' not in c.run('diff')
        entry.write_text(pulled)
        assert 'candidate' not in c.run('diff')
        c.run('deploy')
        assert c.history() == 'initial|1|baseline|'
        c.select(support['LIVE'])
        c.run('deploy')
        assert c.history() == 'initial|1|applied|'
        assert 'candidate' not in c.run('diff')
        assert draft.read_text() == source
        print('2a8ad33 CLI: 84 preview statements, 7 tables, 42 columns, 25 keys/indexes, 9 references, '
              'baseline, pull roundtrip, deploy, zero re-diff OK')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Enable assertions')
    with TemporaryDirectory() as directory:
        verify(*(Path(p).resolve() for p in sys.argv[1:4]), Path(directory).resolve())
