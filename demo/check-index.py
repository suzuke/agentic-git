"""Opt-in staged content with real shim and disposable linked checkouts."""
from tempfile import TemporaryDirectory
from pathlib import Path
import subprocess
from reliability import BIN, GIT, Lab

if not __debug__:
    raise SystemExit('Assertions required')

with TemporaryDirectory() as tmp:
    lab = Lab(tmp)
    wt = lab.provision('alpha')
    other = lab.provision('beta')
    original = [lab.state_of(w) for w in (lab.repo, other)]

    def git(*args):
        return lab.git(*args, cwd=wt)

    sample = wt / 'sample'
    sample.write_text('staged')
    git('add', 'sample')
    sample.write_text('unstaged')
    (wt / 'new').write_text('index only')
    git('add', 'new')
    (wt / 'new').unlink()
    (wt / 'loose').write_text('untracked')
    index_before = git('ls-files', '-s')
    env = dict(lab.guarded(wt), AGENTIC_GIT_BACKUP_INDEX='1')
    lab.run('git', 'reset', '--hard', cwd=wt, env=env)
    ref, = lab.refs()
    cmd = [BIN, 'snapshots', 'restore', ref, '--index-only', '--repo']
    index = Path(git('rev-parse', '--absolute-git-dir')) / 'index'
    lock = index.with_name('index.lock')

    def reject(reason, *args, cwd=wt, extra=None):
        before = index.read_bytes(), sample.read_bytes(), lab.refs()
        try:
            lab.run(*cmd, cwd, *args, env=dict(lab.env, **(extra or {})))
        except RuntimeError as exc:
            assert reason in str(exc), exc
        else:
            raise AssertionError(reason)
        assert before == (index.read_bytes(), sample.read_bytes(), lab.refs())

    reject('no matching worktree', cwd=other)
    reject('unset GIT_INDEX_FILE', extra={'GIT_INDEX_FILE': str(index)})
    reject('incompatible', '--staged')
    lock.write_text('owned')
    reject('index.lock')
    assert lock.read_text() == 'owned'
    lock.unlink()
    before = index.read_bytes(), lab.refs()
    assert 'sample' in lab.run(*cmd, wt, '--dry-run')
    assert before == (index.read_bytes(), lab.refs()) and not lock.exists()
    (wt / 'intent').write_text('pending')
    git('add', '-N', 'intent')
    reject('intent-to-add')
    git('reset', '--', 'intent')
    # Build an unresolved three-stage index without moving HEAD.
    blobs = [git('rev-parse', spec) for spec in ('HEAD:sample', ref + '^2:sample', ref + ':sample')]
    entries = '0 ' + '0' * len(blobs[0]) + '\tsample\n'
    entries += ''.join(f'100644 {oid} {stage}\tsample\n' for stage, oid in enumerate(blobs, 1))
    subprocess.run([GIT, 'update-index', '--index-info'], input=entries, text=True,
                   cwd=wt, env=lab.env, check=True)
    unmerged = git('ls-files', '-u')
    assert len(unmerged.splitlines()) == 3
    reject('conflict')
    blocked = subprocess.run(['git', 'reset', '--hard'], cwd=wt, env=env,
                             text=True, capture_output=True)
    assert blocked.returncode and 'conflict' in blocked.stderr, blocked.stderr
    assert git('ls-files', '-u') == unmerged and sample.read_text() == 'baseline'
    git('reset', '--hard')
    sample.write_text('newer')
    git('add', 'sample')
    reject('staged changes')
    git('reset', '--hard')
    lab.restore(wt, ref)
    assert git('show', ':sample') == 'baseline'
    lab.run(*cmd, wt)
    assert git('ls-files', '-s') == index_before
    assert git('show', ':sample') == 'staged' and sample.read_text() == 'unstaged'
    assert git('show', ':new') == 'index only' and not (wt / 'new').exists()
    assert (wt / 'loose').read_text() == 'untracked'
    assert [lab.state_of(w) for w in (lab.repo, other)] == original
    git('commit', '-qm', 'move HEAD')
    reject('HEAD mismatch')
    prior = lab.refs()
    sample.write_text('legacy')
    lab.run('git', 'reset', '--hard', cwd=wt, env=lab.guarded(wt))
    legacy, = lab.refs() - prior
    cmd[3] = legacy
    reject('no index backup')
    lab.restore(wt, legacy)
    assert sample.read_text() == 'legacy'
    git('add', '-f', '.agend-managed')
    before = lab.state_of(wt)
    try:
        lab.run('git', 'reset', '--hard', cwd=wt, env=env)
    except RuntimeError as exc:
        assert 'managed marker' in str(exc), exc
    else:
        raise AssertionError('managed marker accepted')
    assert lab.state_of(wt) == before
    print('separate index and worktree recovery verified')

with TemporaryDirectory() as tmp:
    lab = Lab(tmp)
    wt = lab.provision('gamma')
    env = dict(lab.guarded(wt), AGENTIC_GIT_BACKUP_INDEX='1')
    odd = wt / 'two\nlines'
    odd.write_bytes(b'\x00staged')
    lab.git('add', '--', odd.name, cwd=wt)
    lab.git('rm', '-q', '--', 'sample', cwd=wt)
    expected = lab.git('ls-files', '-s', cwd=wt)
    lab.run('git', 'reset', '--hard', cwd=wt, env=env)
    ref, = lab.refs()
    cmd = [BIN, 'snapshots', 'restore', ref, '--index-only', '--repo', wt]
    pair = [subprocess.Popen(cmd, cwd=wt, env=lab.env, text=True,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(2)]
    results = [(p.communicate(timeout=20)[1], p.returncode) for p in pair]
    assert sum(code == 0 for _, code in results) == 1, results
    assert any('index.lock' in err or 'staged changes' in err for err, _ in results), results
    assert lab.git('ls-files', '-s', cwd=wt) == expected
    assert not odd.exists() and (wt / 'sample').read_text() == 'baseline'
    print('staged deletion, newline path and concurrent restore verified')

# Failure in either concurrent pipeline must leave the checkout intact,
# publish no ref and clean up both private indexes before returning.
with TemporaryDirectory() as tmp:
    lab = Lab(tmp)
    wt = lab.provision('delta')
    env = dict(lab.guarded(wt), AGENTIC_GIT_BACKUP_INDEX='1')
    private = Path(lab.git('rev-parse', '--absolute-git-dir', cwd=wt))
    (wt / 'sample').write_text('staged')
    lab.git('add', 'sample', cwd=wt)
    (wt / 'sample').write_text('unstaged')

    def failed_backup(settings, reason):
        before = lab.state_of(wt), lab.refs()
        p = subprocess.run(['git', 'reset', '--hard'], cwd=wt, env=settings,
                           text=True, capture_output=True, timeout=20)
        assert p.returncode and reason in p.stderr and 'refusing reset' in p.stderr, p.stderr
        assert before == (lab.state_of(wt), lab.refs())
        assert not list(private.glob('agentic-index-*'))
        assert not list(lab.root.glob('agentic-git-snapshot-index-*'))

    failed_backup(dict(env, TMPDIR=str(lab.root / 'missing')), 'create snapshot index')
    (wt / 'intent').write_text('unsaved')
    lab.git('add', '-N', 'intent', cwd=wt)
    failed_backup(env, 'intent-to-add')
    assert (wt / 'intent').read_text() == 'unsaved'
    lab.git('reset', '--', 'intent', cwd=wt)
    lab.run('git', 'reset', '--hard', cwd=wt, env=env)
    ref, = lab.refs()
    assert lab.git('show', ref + ':sample') == 'unstaged'
    assert lab.git('show', ref + '^2:sample') == 'staged'
    print('both backup failure paths and retry verified')
