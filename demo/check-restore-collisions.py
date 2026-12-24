"""A restore must never erase material excluded from the undo snapshot."""
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from reliability import BIN, Lab

if not __debug__:
    raise SystemExit('Assertions required')


def scenarios(tmp):
    lab = Lab(tmp)
    wt = lab.provision('safety')
    other = lab.provision('other')
    pristine = [lab.state_of(root) for root in (lab.repo, other)]
    private = Path(lab.git('rev-parse', '--absolute-git-dir', cwd=wt))
    index = private / 'index'
    sample = wt / 'sample'
    marker = wt / '.agend-managed'
    marker_before = marker.read_bytes()
    exclude = lab.repo / '.git' / 'info' / 'exclude'
    nested = wt / 'nested'
    nested.mkdir()
    draft = nested / 'draft\nfile'
    colon = wt / ':(glob)literal'
    draft.write_text('old draft')
    colon.write_text('old colon')
    sample.write_text('old content')
    lab.run('git', 'reset', '--hard', cwd=wt, env=lab.guarded(wt))
    draft.unlink()
    colon.unlink()
    ref, = lab.refs()
    oid = lab.git('rev-parse', ref)
    command = [BIN, 'snapshots', 'restore', ref, '--repo', wt, '--expect-oid', oid]

    def state():
        files = {}
        for path in wt.rglob('*'):
            if path.is_symlink():
                data = ('symlink', path.readlink())
            elif path.is_file():
                data = ('file', path.read_bytes())
            else:
                data = ('dir',)
            files[str(path.relative_to(wt))] = data
        return lab.git('show-ref'), index.read_bytes(), index.stat().st_mtime_ns, files

    def reject(reason, *options):
        before = state()
        for extra in (['--dry-run'], ['--dry-run', '--json'], []):
            p = subprocess.run([*command, *options, *extra], env=lab.env, cwd=wt,
                               text=True, capture_output=True, timeout=20)
            assert p.returncode == 1 and reason in p.stderr, (reason, p)
            assert not p.stdout and state() == before, p
            assert not (private / 'index.lock').exists()

    # Paths that no longer belong to the index and are now ignored cannot be
    # saved by the usual undo snapshot. Unrelated ignored files are fine.
    exclude.write_text('nested/\n:(glob)literal\nunrelated\n')
    draft.write_text('new ignored')
    reject('ignored')
    reject('ignored', '--staged')
    draft.unlink()
    colon.write_text('new ignored colon')
    reject('ignored')
    colon.unlink()
    exclude.write_text('unrelated\n')
    keep = wt / 'unrelated'
    keep.write_text('must stay private')

    # Both a directory at the exact path and an obstructed ancestor matter.
    draft.mkdir()
    (draft / 'new').write_text('not in the old snapshot')
    reject('directory')
    (draft / 'new').unlink()
    draft.rmdir()
    nested.rmdir()
    nested.write_text('unrelated file in the way')
    reject('ancestor')
    nested.unlink()
    nested.symlink_to(other, target_is_directory=True)
    reject('ancestor')
    nested.unlink()
    nested.mkdir()

    # The old snapshot contains ordinary files. That same directory might
    # now belong to another repository (a .git directory or worktree file).
    nested_git = nested / '.git'
    nested_git.mkdir()
    draft.write_text('nested edits')
    reject('nested repository')
    reject('nested repository', '--staged')
    nested_git.rmdir()
    nested_git.write_text('gitdir: elsewhere\n')
    reject('nested repository')
    assert draft.read_text() == 'nested edits'
    draft.unlink()
    nested_git.unlink()

    for flag in ('assume-unchanged', 'skip-worktree'):
        lab.git('update-index', '--' + flag, 'sample', cwd=wt)
        sample.write_text('hidden edit')
        reject('flagged')
        reject('flagged', '--staged')
        lab.git('update-index', '--no-' + flag, 'sample', cwd=wt)

    # A staged edit and the visible edit can be two independent versions.
    sample.write_text('important staged')
    lab.git('add', 'sample', cwd=wt)
    sample.write_text('important working')
    reject('staged changes', '--staged')
    lab.run(*command)
    assert sample.read_text() == 'old content'
    assert lab.git('show', ':sample', cwd=wt) == 'important staged'
    undo, = lab.refs() - {ref}
    assert lab.git('show', undo + ':sample') == 'important working'
    assert not lab.git('ls-tree', undo, '--', 'unrelated')
    assert keep.read_text() == 'must stay private'
    assert draft.read_text() == 'old draft' and colon.read_text() == 'old colon'
    assert marker.read_bytes() == marker_before

    # An unrelated staged path shouldn't prevent an explicit staged restore.
    lab.git('reset', '--hard', cwd=wt)
    (wt / 'other-file').write_text('staged elsewhere')
    lab.git('add', 'other-file', cwd=wt)
    preview = json.loads(lab.run(*command, '--staged', '--json', '--dry-run'))
    assert 'sample' in preview['paths']
    lab.run(*command, '--staged')
    assert lab.git('show', ':other-file', cwd=wt) == 'staged elsewhere'
    assert lab.git('show', ':sample', cwd=wt) == 'old content'
    assert pristine == [lab.state_of(root) for root in (lab.repo, other)]


def tracked_ignored(tmp):
    lab = Lab(tmp)
    wt = lab.provision('tracked')
    (lab.repo / '.git' / 'info' / 'exclude').write_text('sample\nprivate\n')
    (wt / 'sample').write_text('tracked local edits')
    (wt / 'private').write_text('untracked and ignored')
    lab.run('git', 'reset', '--hard', cwd=wt, env=lab.guarded(wt))
    ref, = lab.refs()
    assert lab.git('show', ref + ':sample') == 'tracked local edits'
    assert not lab.git('ls-tree', ref, '--', 'private')
    lab.restore(wt, ref)
    assert (wt / 'sample').read_text() == 'tracked local edits'
    assert (wt / 'private').read_text() == 'untracked and ignored'


def flagged_reset(tmp):
    lab = Lab(tmp)
    wt = lab.provision('hidden')
    for flag in ('assume-unchanged', 'skip-worktree'):
        before = lab.refs()
        lab.git('update-index', '--' + flag, 'sample', cwd=wt)
        (wt / 'sample').write_text(flag)
        assert lab.git('status', '--porcelain', '--', 'sample', cwd=wt) == ''
        lab.run('git', 'reset', '--hard', cwd=wt, env=lab.guarded(wt))
        ref, = lab.refs() - before
        assert lab.git('show', ref + ':sample') == flag
        lab.git('update-index', '--no-' + flag, 'sample', cwd=wt)


if __name__ == '__main__':
    for run in (scenarios, tracked_ignored, flagged_reset):
        with TemporaryDirectory() as tmp:
            run(tmp)
            print(run.__name__, 'verified')
