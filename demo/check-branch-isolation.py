"""Check bound Git commands against real branch, index and worktree state."""
import json
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import Lab

# 'other' exists, is not checked out elsewhere, and has a different tip.
# Git itself would allow a switch, even with the quiet flags or trailing --.
DENIED = (
    ('checkout', 'other'),
    ('checkout', '-q', 'other'),
    ('checkout', '--quiet', '-f', 'other'),
    ('checkout', '--conflict', 'merge', 'other'),
    ('checkout', 'other', '--'),
    ('checkout', '--pathspec-from-file=empty', 'other'),
    ('checkout', '--pathspec-from-file', 'empty', 'other'),
    ('checkout', '-'),
    ('checkout', '-qbnew'),
    ('checkout', '-B', 'other'),
    ('checkout', '--orphan', 'orphan'),
    ('checkout', '--detach', 'alpha/work'),
    ('checkout', '--det', 'alpha/work'),
    ('checkout', '--ignore-other-worktrees', '-qf', 'beta/work'),
    ('switch', '--quiet', 'other'),
    ('switch', '--', 'other'),
    ('switch', '-qf', 'other'),
    ('switch', '--discard-changes', 'other'),
    ('switch', '--detach', 'HEAD'),
    ('switch', '-c', 'new'),
    ('switch', '--force-create=other'),
    ('switch', '-'),
    ('-C', '.', '-c', 'advice.detachedHead=false', 'switch', '-q', 'other'),
)


def check():
    with TemporaryDirectory(prefix='ag branch ') as tmp:
        lab = Lab(tmp)
        lab.git('branch', 'other')
        (lab.repo / 'sample').write_bytes(b'new base')
        lab.git('commit', '-qam', 'second')
        alpha, beta = (lab.provision(who) for who in ('alpha', 'beta'))
        # Positive control plus previous branch for the "-" shorthand.
        for branch in ('other', 'alpha/work'):
            lab.git('checkout', '-q', branch, cwd=alpha)
            assert lab.git('branch', '--show-current', cwd=alpha) == branch
        env = lab.guarded(alpha)
        (alpha / 'empty').write_bytes(b'')
        (alpha / 'paths').write_bytes(b'sample\n')
        sample = alpha / 'sample'
        for wt in (lab.repo, beta, alpha):
            (wt / 'sample').write_text(f'{wt.name} staged')
            lab.git('add', 'sample', cwd=wt)
            (wt / 'sample').write_text(f'{wt.name} draft')

        def state(wt):
            return lab.git('symbolic-ref', 'HEAD', cwd=wt), lab.state_of(wt)

        def protected():
            return state(lab.repo), state(beta), lab.git('show-ref', '--heads')

        def guarded(*args, **settings):
            return sp.run(['git', *args], cwd=alpha, env=dict(env, **settings),
                          stdin=sp.DEVNULL, capture_output=True, timeout=15)

        before, peer, refs = state(alpha), protected(), lab.refs()
        for args in DENIED:
            p = guarded(*args)
            assert p.returncode == 1 and not p.stdout, (args, p.returncode)
            assert b'cross-branch' in p.stderr and b'BYPASS' not in p.stderr, args
            assert len(p.stderr.splitlines()) == 1, args
            assert state(alpha) == before, args
        # Localized diagnostic must name the parsed target, never the flag.
        p = guarded('checkout', '-q', 'other', AGENTIC_GIT_OUTPUT='compact', AGENTIC_GIT_LANG='zh-TW')
        assert p.returncode == 1 and b'other' in p.stderr and b'-q' not in p.stderr
        assert state(alpha) == before and protected() == peer and lab.refs() == refs
        events = (lab.state / 'fleet_events.jsonl').read_text().splitlines()
        denied = [r for r in map(json.loads, events) if r['event'] == 'deny']
        assert len(denied) == len(DENIED) + 1
        assert all(r['agent'] == 'alpha' and r['disposition'] == 'deny'
                   and 'cross-branch' in r['reason'] for r in denied)
        assert "'other'" in denied[-1]['reason']

        def discard(args, expected):
            saved = b'edit before ' + b' '.join(s.encode() for s in args)
            sample.write_bytes(saved)
            old_refs = lab.refs()
            p = guarded(*args)
            assert p.returncode == 0, (args, p.returncode)
            ref, = lab.refs() - old_refs
            assert lab.saved_sample(ref) == saved, args
            assert sample.read_bytes() == expected, args
            assert state(alpha)[0] == before[0] and protected() == peer, args

        discard(('checkout', '-q', 'other', '--', 'sample'), b'baseline')
        discard(('checkout', '--', 'sample'), b'baseline')
        discard(('checkout', '--pathspec-from-file=paths'), b'baseline')
        discard(('switch', '-qf', 'alpha/work'), b'new base')
        discard(('switch', '--discard-changes', '--', 'alpha/work'), b'new base')
        return dict(denials=len(denied), verified_snapshots=len(lab.refs() - refs))


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required')
    print(json.dumps(check()))
