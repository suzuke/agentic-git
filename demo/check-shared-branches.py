"""Prove managed branch operations cannot rename, delete or replace a peer's branch."""
import json
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import Lab


def check(fmt, legacy):
    with TemporaryDirectory(prefix='ag refs ') as tmp:
        lab = Lab(tmp, object_format=fmt)
        lab.git('branch', 'other')
        lab.git('update-ref', 'refs/remotes/origin/other', 'HEAD')
        (lab.repo / 'sample').write_bytes(b'new base')
        lab.git('commit', '-qam', 'second')
        alpha, beta = (lab.provision(who) for who in ('alpha', 'beta'))
        lab.git('branch', '--set-upstream-to=main', 'beta/work')
        for wt in (lab.repo, beta, alpha):
            (wt / 'sample').write_text(f'{wt.name} staged')
            lab.git('add', 'sample', cwd=wt)
            (wt / 'sample').write_text(f'{wt.name} draft')
        env = lab.guarded(alpha)
        if legacy:
            for key, name in (('HOME', 'HOME'), ('AGENT', 'INSTANCE_NAME'),
                              ('REAL_GIT', 'REAL_GIT'), ('SNAPSHOTS', 'GIT_SNAPSHOTS')):
                env['AGEND_' + name] = env.pop('AGENTIC_GIT_' + key)

        def guarded(*args, cwd=alpha, **settings):
            return sp.run(['git', *args], cwd=cwd, env=dict(env, **settings),
                          stdin=sp.DEVNULL, capture_output=True, timeout=15)

        def state():
            return (lab.git('show-ref'), lab.git('config', '--local', '--list'),
                    [(lab.git('symbolic-ref', 'HEAD', cwd=wt), lab.state_of(wt))
                     for wt in (lab.repo, beta, alpha)])

        scratch = lab.root / 'independent'
        lab.git('clone', '-q', '--no-local', lab.repo, scratch)
        lab.git('branch', 'other', cwd=scratch)
        before = state()
        denied = (
            ('branch', '-M', 'beta/work', 'renamed'),
            ('branch', '-m', 'renamed'),
            ('branch', '--mov', 'other', 'renamed'),
            ('branch', '-D', 'other'),
            ('branch', '-qd', 'other'),
            ('branch', '--delete', '--', 'other'),
            ('branch', '-f', 'other', 'HEAD'),
            ('branch', '-C', 'other'),
            ('branch', '--copy', '--force', 'other'),
            ('branch', '-rD', 'origin/other'),
            ('branch', '--set-upstream-to=other', 'beta/work'),
            ('branch', '--set-upstream-to', 'other', 'beta/work'),
            ('branch', '-quother', 'beta/work'),
            ('branch', '--unset-upstream', 'beta/work'),
            ('branch', '--edit-description', 'beta/work'),
            ('-c', 'color.ui=never', 'branch', '-qM', 'other', 'renamed'),
            ('-C', lab.repo, 'branch', '-D', 'other'),
            ('-C', lab.repo, 'branch', '-uother'),
            ('-C', scratch, '--git-dir=' + str(lab.repo / '.git'), 'branch', '-D', 'other'),
        )
        for args in denied:
            p = guarded(*args)
            assert p.returncode == 1 and not p.stdout, (args, p.returncode)
            assert b'cross-branch' in p.stderr and b'BYPASS' not in p.stderr, args
            assert len(p.stderr.splitlines()) == 1, args
        assert state() == before
        events = (lab.state / 'fleet_events.jsonl').read_text().splitlines()
        records = [r for r in map(json.loads, events) if r['event'] == 'deny']
        assert len(records) == len(denied)
        assert all(r['agent'] == 'alpha' and r['subcommand'] == 'branch'
                   and r['disposition'] == 'deny' and 'cross-branch' in r['reason'] for r in records)

        # Reads match native Git. Mutations are local to an independent store.
        for flags in [(), ('--show-current',), ('-avv',), ('--list', 'beta/*'),
                      ('--contains', 'HEAD'), ('--merged', 'HEAD'), ('--points-at', 'HEAD'),
                      ('--format=%(refname)', '--sort=refname', '--list', '--', 'other')]:
            p = guarded('branch', *flags)
            assert p.returncode == 0, flags
            assert p.stdout.decode().strip() == lab.git('branch', *flags, cwd=alpha), flags
        assert guarded('-C', scratch, 'branch', '-M', 'other', 'copy').returncode == 0
        assert guarded('-C', scratch, 'branch', '-qucopy').returncode == 0
        assert lab.git('config', 'branch.main.merge', cwd=scratch) == 'refs/heads/copy'
        assert guarded('branch', '-D', 'copy', cwd=scratch).returncode == 0
        assert not lab.git('branch', '--list', 'other', 'copy', cwd=scratch)
        assert state() == before

        # Preserve non-overwriting local backups and own tracking settings.
        assert guarded('branch', 'backup', 'HEAD').returncode == 0
        assert guarded('branch', '-c', 'copy').returncode == 0
        assert guarded('branch', 'other').returncode != 0
        for name in ('backup', 'copy'):
            assert lab.git('rev-parse', name) == lab.git('rev-parse', 'alpha/work')
        assert guarded('branch', '-umain').returncode == 0
        assert lab.git('config', 'branch.alpha/work.merge') == 'refs/heads/main'
        assert guarded('branch', '--unset-upstream', 'alpha/work').returncode == 0
        assert guarded('branch', '--set-upstream-to', 'other', 'alpha/work').returncode == 0
        assert lab.git('config', 'branch.alpha/work.merge') == 'refs/heads/other'
        assert lab.git('config', 'branch.beta/work.merge') == 'refs/heads/main'
        assert state()[2] == before[2] and not lab.refs()
        return dict(object_format=fmt, legacy=legacy, denied=len(records))


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required')
    print(json.dumps([check('sha1', False), check('sha256', True)]))
