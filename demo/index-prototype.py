"""Disposable experiment only. No production restore path uses this format."""
from tempfile import TemporaryDirectory

from reliability import Lab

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
    # Proof of concept only. In production create the tree on a private index.
    tree = git('write-tree')
    index_commit = git('commit-tree', tree, '-m', 'index prototype')
    lab.run('git', 'reset', '--hard', cwd=wt, env=lab.guarded(wt))
    ref, = lab.refs()
    oid = git('rev-parse', ref)
    # Test reachability with one ref. Never pass experimental commits to the shim.
    pair = git('commit-tree', oid + '^{tree}', '-p', oid, '-p', index_commit,
               '-m', 'paired prototype')
    git('update-ref', 'refs/experiment/pair', pair, '')
    assert git('rev-parse', 'refs/experiment/pair^2^{tree}') == tree
    lab.restore(wt, ref)
    assert sample.read_text() == 'unstaged'
    assert git('show', ':sample') == 'baseline'
    assert git('ls-files', '-s') != index_before
    print('default restore recovered worktree only')
    # Only in the isolated fixture with known clean index and unchanged HEAD.
    git('read-tree', pair + '^2')
    assert git('ls-files', '-s') == index_before
    assert git('show', ':sample') == 'staged' and sample.read_text() == 'unstaged'
    assert git('show', ':new') == 'index only' and not (wt / 'new').exists()
    assert (wt / 'loose').read_text() == 'untracked'
    assert [lab.state_of(w) for w in (lab.repo, other)] == original
    print('paired prototype recovered separate index and worktree')
