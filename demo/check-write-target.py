"""The snapshot and the destructive Git write must share one worktree."""
import json
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import Lab


def check():
    with TemporaryDirectory(prefix='ag target ') as tmp:
        lab = Lab(tmp)
        (lab.repo / 'nested').mkdir()
        (lab.repo / 'nested/sample').write_bytes(b'nested base')
        (lab.repo / '-S').write_bytes(b'flag base')
        lab.git('add', '--', 'nested/sample', '-S')
        lab.git('commit', '-qm', 'paths')
        alpha, beta = (lab.provision(who) for who in ('alpha', 'beta'))
        env = lab.guarded(alpha)
        for who, wt in [('primary', lab.repo), ('beta', beta), ('alpha', alpha)]:
            (wt / 'sample').write_text(f'{who} staged')
            lab.git('add', 'sample', cwd=wt)
            (wt / 'sample').write_text(f'{who} draft')
            (wt / 'nested/sample').write_text(f'{who} nested draft')
        private = lab.git('rev-parse', '--absolute-git-dir', cwd=alpha)
        common = lab.repo / '.git'
        back = lab.root / 'back to alpha'
        back.symlink_to(alpha, target_is_directory=True)
        (alpha / 'outside').symlink_to(lab.repo, target_is_directory=True)
        scratch = lab.root / 'other repo'
        lab.git('clone', '-q', '--no-local', lab.repo, scratch)
        (scratch / 'sample').write_bytes(b'independent draft')
        draft = lab.repo / 'untracked.txt'
        draft.write_bytes(b'primary untracked')

        def state(wt):
            return (lab.state_of(wt), lab.git('symbolic-ref', 'HEAD', cwd=wt),
                    (wt / 'nested/sample').read_bytes(), (wt / '-S').read_bytes())

        def protected():
            return state(lab.repo), state(beta), lab.git('show-ref', '--heads'), draft.read_bytes()

        def guarded(*args, cwd=alpha, **settings):
            return sp.run(['git', *args], cwd=cwd, env=dict(env, **settings),
                          stdin=sp.DEVNULL, capture_output=True, timeout=15)

        denied = [
            (('-C', lab.repo, 'restore', '--', 'sample'), {}),
            (('-C', lab.repo, 'restore', '-SW', '--', 'sample'), {}),
            (('-C', lab.repo, 'restore', '--staged', '--', 'sample'), {}),
            (('-C', lab.repo, 'checkout', '--', 'sample'), {}),
            (('-C', lab.repo, 'checkout', '--ignore-other-worktrees', '-qf', 'alpha/work'), {}),
            (('-C', lab.repo, 'switch', '--ignore-other-worktrees', '--discard-changes', 'alpha/work'), {}),
            (('-C', 'outside', 'restore', '--', 'sample'), {}),
            (('-C', lab.root, '-C', 'repo', 'checkout', '--', 'sample'), {}),
            (('-C', 'missing', 'restore', '--', 'sample'), {}),
            (('--git-dir=' + str(common), '--work-tree=' + str(lab.repo), 'checkout', '--', 'sample'), {}),
            (('--git-dir', common, '--work-tree', lab.repo, 'restore', '--', 'sample'), {}),
            (('-c', 'core.worktree=' + str(lab.repo), 'restore', '--', 'sample'), {}),
            (('--config-env=core.worktree=OVERRIDE', 'restore', '--', 'sample'), {'OVERRIDE': str(lab.repo)}),
            (('restore', '--', 'sample'), {'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'core.worktree',
                                          'GIT_CONFIG_VALUE_0': str(lab.repo)}),
            (('restore', '--', 'sample'), {'GIT_WORK_TREE': str(lab.repo)}),
            (('restore', '-S', '--', 'sample'), {'GIT_INDEX_FILE': str(common / 'index')}),
            (('checkout', '--', 'sample'), {'GIT_DIR': str(common), 'GIT_WORK_TREE': str(lab.repo)}),
            (('switch', '-qf', 'alpha/work'), {'GIT_COMMON_DIR': str(common)}),
            (('-C', lab.repo, 'restore', '--', 'sample'), {'AGENTIC_GIT_SNAPSHOTS': '0'}),
            (('-C', lab.root / 'missing', '-C', alpha, 'restore', '--', 'sample'), {}),
            (('-C', lab.repo, 'reset', '--hard'), {}),
            (('reset', '--hard'), {'GIT_WORK_TREE': str(lab.repo)}),
            (('clean', '-fd'), {'GIT_DIR': str(common), 'GIT_WORK_TREE': str(lab.repo)}),
            (('add', 'sample'), {'GIT_DIR': str(common), 'GIT_WORK_TREE': str(lab.repo)}),
            (('-C', scratch, '--git-dir', common, '--work-tree', lab.repo, 'add', 'sample'), {}),
            (('-C', scratch, '--git-dir=' + str(common), '--work-tree=' + str(lab.repo), 'reset', '--hard'), {}),
            (('-C', scratch, '-c', 'core.worktree=' + str(lab.repo), 'reset', '--hard'), {}),
        ]
        before, peers, refs = state(alpha), protected(), lab.refs()
        for args, extra in denied:
            p = guarded(*args, **extra)
            assert p.returncode == 1 and not p.stdout, (args, p.returncode)
            assert b'worktree' in p.stderr and b'denied' in p.stderr and b'BYPASS' not in p.stderr, args
        assert state(alpha) == before and protected() == peers and lab.refs() == refs
        lines = (lab.state / 'fleet_events.jsonl').read_text().splitlines()
        records = [r for r in map(json.loads, lines) if r['event'] == 'deny']
        assert len(records) == len(denied)
        assert all(r['agent'] == 'alpha' and r['disposition'] == 'deny' and 'worktree' in r['reason']
                   for r in records)
        assert (scratch / 'sample').read_bytes() == b'independent draft'
        assert guarded('-C', scratch, 'reset', '--hard').returncode == 0
        assert (scratch / 'sample').read_bytes() == b'baseline'
        assert lab.git('for-each-ref', '--format=%(refname)', 'refs/agentic-git/snapshots', cwd=scratch)
        assert state(alpha) == before and protected() == peers and lab.refs() == refs

        def discard(cwd, args, path, expected):
            old_refs = lab.refs()
            saved = 'saved ' + str(len(old_refs))
            (alpha / path).write_text(saved)
            p = guarded(*args, cwd=cwd)
            assert p.returncode == 0, (args, p.returncode, p.stderr[:200])
            ref, = lab.refs() - old_refs
            assert lab.git('show', ref + ':' + path) == saved
            assert (alpha / path).read_bytes() == expected
            assert lab.saved_sample(ref) == b'alpha draft'
            assert (alpha / 'sample').read_bytes() == b'alpha draft'
            assert lab.git('rev-parse', '--absolute-git-dir', cwd=alpha) == private
            assert protected() == peers

        sub = alpha / 'nested'
        discard(alpha, ('-C', 'nested', 'restore', '--', 'sample'), 'nested/sample', b'nested base')
        discard(sub, ('restore', '--', 'sample'), 'nested/sample', b'nested base')
        discard(sub, ('-C', '.', 'checkout', '--', 'sample'), 'nested/sample', b'nested base')
        discard(lab.repo, ('-C', back, '-c', 'color.ui=never', '-C', 'nested', 'checkout', '--', 'sample'),
                'nested/sample', b'nested base')
        discard(alpha, ('restore', '--', '-S'), '-S', b'flag base')
        discard(alpha, ('restore', '--staged', '-qW', '--', 'nested/sample'), 'nested/sample', b'nested base')
        (alpha / '-b').write_bytes(b'nested/sample\n')
        discard(alpha, ('checkout', '--pathspec-from-file', '-b'), 'nested/sample', b'nested base')
        (alpha / '-S').write_bytes(b'nested/sample\n')
        discard(alpha, ('restore', '--pathspec-from-f', '-S'), 'nested/sample', b'nested base')
        old = lab.refs()
        p = guarded('reset', '--ha', 'HEAD')
        assert p.returncode == 0
        ref, = lab.refs() - old
        assert lab.saved_sample(ref) == b'alpha draft' and (alpha / 'sample').read_bytes() == b'baseline'
        assert protected() == peers
        return dict(denied=len(denied), snapshots=len(lab.refs() - refs))


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required')
    print(json.dumps(check()))
