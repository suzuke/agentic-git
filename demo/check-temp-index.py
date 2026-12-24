"""Keep temporary indexes and lock files out of captured trees, including on failure."""
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from reliability import BIN, GIT, Lab

if not __debug__:
    raise SystemExit('Assertions required')


def exercise(lab):
    wt = lab.provision('alpha')
    sibling = lab.provision('beta')
    private = Path(lab.git('rev-parse', '--absolute-git-dir', cwd=wt))
    nested = wt / 'tmp :[test]\n私有'
    nested.mkdir()
    alias = lab.root / 'alias'
    alias.symlink_to(nested, target_is_directory=True)
    keep = nested / 'agentic-git-snapshot-index-user'
    keep.write_text('real untracked content')
    sample = wt / 'sample'
    expected = {b'sample', bytes(keep.relative_to(wt))}
    main = [lab.state_of(p) for p in (lab.repo, sibling)]

    def clean():
        assert sorted(nested.iterdir()) == [keep]
        for prefix in ('agentic-git-snapshot-index-', 'agentic-git-compare-', 'agentic-index-'):
            assert set(lab.root.rglob(prefix + '*')) <= {keep}, prefix
        assert keep.read_text() == 'real untracked content'
        assert [lab.state_of(p) for p in (lab.repo, sibling)] == main

    for i, tmp in enumerate([wt, nested, alias, sibling, lab.root, 'tmp :[test]\n私有']):
        paired = i % 2 == 1
        env = dict(lab.guarded(wt), TMPDIR=str(tmp), AGENTIC_GIT_BACKUP_INDEX=str(int(paired)))
        before = lab.refs()
        sample.write_text(f'staged-{i}')
        lab.git('add', 'sample', cwd=wt)
        sample.write_text(f'working-{i}')
        lab.run('git', 'reset', '--hard', cwd=wt, env=env)
        new, = lab.refs() - before
        files = subprocess.check_output([GIT, 'ls-tree', '--name-only', '-rz', new],
                                        cwd=wt, env=lab.env, timeout=20)
        assert set(files.split(b'\0')[:-1]) == expected, (tmp, files)
        assert lab.git('show', new + ':sample') == f'working-{i}'
        if paired:
            assert lab.git('show', new + '^2:sample') == f'staged-{i}'
        clean()
        oid = lab.git('rev-parse', new)
        cmd = [BIN, 'snapshots', 'restore', new, '--expect-oid', oid, '--json']
        refs = lab.refs()
        preview = json.loads(lab.run(*cmd, '--dry-run', cwd=wt, env=env))
        assert preview['paths'] == ['sample'] and lab.refs() == refs
        result = json.loads(lab.run(*cmd, '--apply', cwd=wt, env=env))
        assert result['paths'] == ['sample'] and sample.read_text() == f'working-{i}'
        assert json.loads(lab.run(*cmd, '--apply', cwd=wt, env=env))['already_current']
        clean()

    # Leave a lock file in the scratch directory before Git fails. Do not
    # confuse this with the user's private index.lock, which must survive.
    wrapper = lab.root / 'fail-tree'
    wrapper.write_text('''#!/bin/sh
set -eu
for arg in "$@"; do
    if test "$arg" = write-tree && test -n "${GIT_INDEX_FILE:-}"; then
        case "$GIT_INDEX_FILE" in
            *agentic-git-snapshot-index-*) echo busy > "$GIT_INDEX_FILE.lock"; exit 1 ;;
        esac
    fi
done
exec "$REAL" "$@"
''')
    wrapper.chmod(0o700)
    lock = private / 'index.lock'
    lock.write_text('other operation')
    env = dict(lab.guarded(wt), TMPDIR=str(alias), AGENTIC_GIT_REAL_GIT=str(wrapper), REAL=GIT)
    for paired in ['0', '1']:
        before = lab.refs(), lab.state_of(wt)
        p = subprocess.run(['git', 'reset', '--hard'], cwd=wt, env=dict(env, AGENTIC_GIT_BACKUP_INDEX=paired),
                           capture_output=True, timeout=20)
        assert p.returncode and b'write-tree' in p.stderr and b'refusing reset' in p.stderr, p.stderr
        assert (lab.refs(), lab.state_of(wt)) == before and lock.read_text() == 'other operation'
        clean()
    lock.unlink()
    print('temporary index isolation, real files, failure cleanup and lock ownership OK')


with TemporaryDirectory() as tmp:
    exercise(Lab(tmp))
