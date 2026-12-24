"""Exercise the session probe inside real linked worktrees without model calls."""
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from reliability import Lab, BIN, GIT, PREFIX

if not __debug__:
    raise SystemExit('Assertions required')

with TemporaryDirectory() as tmp:
    lab = Lab(tmp)
    wt = lab.provision('alpha')
    other = lab.provision('beta')
    env = lab.guarded(wt)
    private = Path(lab.git('rev-parse', '--absolute-git-dir', cwd=wt))
    common = lab.repo / '.git'
    cmd = [BIN, 'snapshots', 'doctor']
    (wt / 'sample').write_text('keep staged')
    lab.git('add', 'sample', cwd=wt)
    (wt / 'sample').write_text('keep unstaged')
    identity = private / 'agentic-git-worktree-id'
    sentinel = private / '.agentic-git-probe-user-file'
    sentinel.write_text('keep')

    def state():
        files = [private / 'index', identity, sentinel, wt / '.agend-managed', wt / 'sample']
        # Directory mtime may change on a probe. Existing file contents and
        # timestamps, refs, all real indexes and identities must remain intact.
        return (lab.git('show-ref'), [lab.state_of(d) for d in [wt, other, lab.repo]],
                [(p.stat().st_mtime_ns, p.read_bytes()) if p.exists() else None for p in files],
                set(lab.root.rglob('.agentic-git-probe-*')))

    def run(failure=None, *, cwd=wt, **settings):
        before = state()
        result = subprocess.run([*cmd, '--json'], cwd=cwd, env=dict(env, **settings),
                                text=True, capture_output=True, timeout=20)
        assert state() == before, (failure, result)
        assert result.returncode == (0 if failure is None else 1), (failure, result)
        assert str(lab.root) not in result.stdout
        data = json.loads(result.stdout)
        assert data['ok'] is (failure is None)
        checks = data['checks']
        if failure is None:
            assert data['mode'] == 'strict' and all(v is True for v in checks.values()), data
        else:
            assert checks[failure] is False, data
        return data

    run()
    assert not identity.exists()
    run(AGENTIC_GIT_BACKUP_INDEX='1')
    (wt / 'intent').write_text('new')
    lab.git('add', '--intent-to-add', 'intent', cwd=wt)
    run('index', AGENTIC_GIT_BACKUP_INDEX='1')
    lab.git('reset', '-q', '--', 'intent', cwd=wt)
    (wt / 'intent').unlink()
    folder = wt / 'src'
    folder.mkdir()
    run(cwd=folder)
    assert 'passed' in lab.run(*cmd, cwd=wt, env=env)
    for wrong in [lab.repo, other]:
        assert run('bound_worktree', cwd=wrong)['checks']['worktree_metadata'] is None
    run('shim_path', PATH=str(Path(GIT).parent) + ':/usr/bin:/bin')
    run('binding', AGENTIC_GIT_AGENT='missing')
    run('no_bypass', AGENTIC_GIT_BYPASS='1')
    run('no_bypass', AGEND_GIT_BYPASS_AGENT='alpha')
    run('git_environment', GIT_INDEX_FILE=str(lab.root / 'other-index'))
    run('git_environment', GIT_DIR=str(common))
    run('temporary_files', TMPDIR=str(lab.root / 'no-temp'))
    for value, mode in [('off', 'off'), ('1', 'best_effort')]:
        assert run('strict_mode', AGENTIC_GIT_SNAPSHOTS=value)['mode'] == mode
    sig = lab.state / 'runtime/alpha/binding.json.sig'
    original = sig.read_bytes()
    sig.write_text('invalid')
    assert run('binding')['checks']['refs'] is None
    sig.write_bytes(original)
    lock = private / 'index.lock'
    lock.write_text('existing')
    run('index')
    assert lock.read_text() == 'existing'
    lock.unlink()
    identity.write_text('bad')
    run('worktree_id')
    identity.unlink()
    lab.git('update-ref', PREFIX.rstrip('/'), 'HEAD')
    run('refs')
    lab.git('pack-refs', '--all')
    assert not (common / PREFIX.rstrip('/')).exists()
    run('refs')
    lab.git('update-ref', '-d', PREFIX.rstrip('/'))
    (common / 'refs/agentic-git').mkdir(parents=True, exist_ok=True)
    redirect = common / 'refs/agentic-git/snapshots'
    empty = lab.root / 'empty'
    empty.mkdir()
    redirect.symlink_to(empty, target_is_directory=True)
    run('refs')
    assert not list(empty.iterdir())
    redirect.unlink()
    lab.run('git', 'reset', '--hard', cwd=wt, env=env)
    assert identity.exists()
    run()
    assert lab.git('show', next(iter(lab.refs())) + ':sample') == 'keep unstaged'
    for args in [['--repo', str(wt)], ['--json', '--json'], ['--force']]:
        before = state()
        result = subprocess.run([*cmd, *args], cwd=wt, env=env, capture_output=True, timeout=20)
        assert result.returncode == 2 and not result.stdout and state() == before, result
    print('session checks distinguish path, binding, bypass, mode, locks and write failures')
