"""A tool can preserve mtime across a same-size overwrite. Check bytes, not status."""
import json
import os
from pathlib import Path
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, Lab

if not __debug__:
    raise SystemExit('Assertions required')


def run(lab, staged):
    lab.git('config', 'core.checkStat', 'minimal')
    lab.git('config', 'core.trustctime', 'false')
    root = lab.provision('cache')
    env = lab.guarded(root)
    sample = root / 'sample'
    private = Path(lab.git('rev-parse', '--absolute-git-dir', cwd=root))
    index, lock = private / 'index', private / 'index.lock'
    start = [BIN, 'run', '--agent', 'cache', '--branch', 'cache/work',
             '--no-summary', '--checkpoint', '--']
    save = [BIN, 'snapshots', 'save', '--json']

    def write(data, dest=sample):
        dest.write_bytes(data)
        os.utime(dest, ns=(1234567890000000000, 1234567890000000000))

    def reject(cmd, caller, reason):
        before = lab.git('show-ref'), sample.read_bytes(), index.read_bytes()
        p = sp.run(cmd, cwd=lab.repo if cmd[1] == 'run' else root, env=caller, timeout=30,
                   stdin=sp.DEVNULL, capture_output=True)
        assert p.returncode == 1 and not p.stdout and reason in p.stderr, p
        assert before == (lab.git('show-ref'), sample.read_bytes(), index.read_bytes())

    write(b'baseline')
    lab.git('add', 'sample', cwd=root)
    before = index.read_bytes()
    lock.write_bytes(b'busy')
    reject(save, env, b'index.lock')
    reject([*start, 'sh', '-c', 'echo started'], lab.env, b'index.lock')
    assert lock.read_bytes() == b'busy' and not lab.refs()
    lock.unlink()
    initial = json.loads(lab.run(*save, cwd=root, env=env))
    assert lab.saved_sample(initial['oid']) == b'baseline'
    write(b'critical')
    assert sample.read_bytes() != lab.saved_sample(initial['oid'])
    # The old cache is deliberately reproducible here on ordinary Git.
    hidden = lab.git('diff', '--name-only', '--', 'sample', cwd=root) == ''
    direct = json.loads(lab.run(*save, cwd=root, env=dict(env, AGENTIC_GIT_BACKUP_INDEX='1')))
    assert lab.saved_sample(direct['oid']) == b'critical'
    assert lab.saved_sample(direct['oid'] + '^2') == b'baseline'
    checkpoint = lab.run(*start, 'sh', '-ec', 'echo "$AGENTIC_GIT_CHECKPOINT_OID"')
    assert lab.saved_sample(checkpoint) == b'critical'
    assert index.read_bytes() == before and not lock.exists()

    args = [BIN, 'snapshots', 'restore', initial['ref'], '--expect-oid', initial['oid'], '--json']
    if staged:
        args.append('--staged')

    def preview():
        return json.loads(lab.run(*args, '--dry-run', '--with-plan-id', cwd=root, env=env))

    def apply(plan):
        return [*args, '--apply', '--expect-plan', plan['plan_id']]

    plan = preview()
    assert plan['paths'] == ['sample'] and index.read_bytes() == before
    write(b'new edit')
    reject(apply(plan), env, b'plan changed')
    current = preview()
    assert current['paths'] == ['sample'] and current['plan_id'] != plan['plan_id']
    result = json.loads(lab.run(*apply(current), cwd=root, env=env))
    assert result['paths'] == ['sample'] and sample.read_bytes() == b'baseline'
    assert lab.saved_sample(result['pre_restore']['oid']) == b'new edit'
    assert not preview()['paths'] and not lock.exists()
    assert lab.git('show', ':sample', cwd=root) == 'baseline'
    if not staged:
        assert index.read_bytes() == before

    # A dirty file that status misses must also trigger the automatic guard.
    write(b'baseline')
    lab.git('add', 'sample', cwd=root)
    write(b'keep me!')
    prior = lab.refs()
    lab.run('git', 'reset', '--hard', cwd=root, env=env)
    auto, = lab.refs() - prior
    assert lab.saved_sample(auto) == b'keep me!'
    assert not lock.exists()

    # Tracked paths keep their index membership under later ignore rules.
    # Include a tab, line break, Unicode, glob syntax and a non-root invocation.
    nested = root / '子目錄'
    nested.mkdir()
    name = nested / 'a\tb\n[x]'
    write(b'first', name)
    lab.git('add', '--', name, cwd=root)
    (root / '.gitignore').write_text('子目錄/\n')
    secret = nested / 'ignored'
    secret.write_text('excluded')
    write(b'later', name)
    before = index.read_bytes()
    saved = json.loads(lab.run(*save, cwd=nested, env=env))
    assert lab.git('show', saved['oid'] + ':' + str(name.relative_to(root))) == 'later'
    assert not lab.git('ls-tree', saved['oid'], '--', str(secret.relative_to(root)))
    assert index.read_bytes() == before and not lock.exists()
    return hidden


for fmt in ('sha1', 'sha256'):
    for staged in (False, True):
        with TemporaryDirectory(prefix='ag stat ') as tmp:
            hidden = run(Lab(tmp, object_format=fmt), staged)
        print(fmt, 'staged' if staged else 'worktree', 'preserved mtime, native cache missed:', hidden)
