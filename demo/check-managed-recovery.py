"""An exact snapshot/worktree pair still needs the calling session's assignment."""
import json
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, Lab


def check(fmt):
    with TemporaryDirectory(prefix='ag caller ') as tmp:
        lab = Lab(tmp, object_format=fmt)
        alpha, beta = (lab.provision(who) for who in ('alpha', 'beta'))
        for who, wt in [('alpha', alpha), ('beta', beta)]:
            (wt / 'sample').write_text(who + ' saved index')
            lab.git('add', 'sample', cwd=wt)
            (wt / 'sample').write_text(who + ' saved work')
            lab.run('git', 'reset', '--hard', cwd=wt,
                    env=dict(lab.guarded(wt), AGENTIC_GIT_BACKUP_INDEX='1'))
            (wt / 'sample').write_text(who + ' live index')
            lab.git('add', 'sample', cwd=wt)
            (wt / 'sample').write_text(who + ' live work')
        (alpha / 'sub').mkdir()
        peer_link = alpha / 'peer'
        peer_link.symlink_to(beta, target_is_directory=True)
        alias = lab.root / 'same'
        alias.symlink_to(alpha, target_is_directory=True)
        env = lab.guarded(alpha)
        legacy = env.copy()
        legacy['AGEND_INSTANCE_NAME'] = legacy.pop('AGENTIC_GIT_AGENT')
        legacy['AGEND_HOME'] = legacy.pop('AGENTIC_GIT_HOME')
        missing = dict(env, AGENTIC_GIT_RUN_WORKTREE=str(alpha))
        del missing['AGENTIC_GIT_AGENT']

        def snapshots(*args, cwd=alpha, caller=env, ok=True):
            p = sp.run([BIN, 'snapshots', *args], cwd=cwd, env=caller, stdin=sp.DEVNULL,
                       capture_output=True, timeout=15)
            if ok:
                assert p.returncode == 0 and not p.stderr, (args[0], p.returncode, p.stderr[:160])
                return json.loads(p.stdout)
            assert p.returncode == 1 and not p.stdout and p.stderr, (args[0], p.returncode)
            assert b'BYPASS' not in p.stderr and len(p.stderr.splitlines()) == 1
            return p.stderr

        def restore_args(row, flag):
            return ('restore', row['ref'], '--expect-oid', row['oid'], flag, '--json')

        def protected(wt):
            return lab.state_of(wt), lab.git('symbolic-ref', 'HEAD', cwd=wt)

        rows = snapshots('list', '--json')
        own, = [r for r in rows if r['worktree'] == 'current']
        peer, = [r for r in rows if r['worktree'] == 'foreign']
        assert rows == snapshots('list', '--repo', alias, '--json', caller=legacy)
        before = lab.git('show-ref'), [protected(w) for w in (lab.repo, beta, alpha)]
        refused = 0

        def reject(*args, **options):
            nonlocal refused
            msg = snapshots(*args, **options, ok=False)
            assert b'session' in msg or b'assigned worktree' in msg, msg
            refused += 1

        for flag in ['--dry-run', '--apply']:
            target = restore_args(peer, flag)
            for mode in [(), ('--staged',), ('--index-only',)]:
                reject(*target, '--repo', beta, *mode)
            reject(*target, cwd=beta)
            reject(*target, '--repo', 'peer', caller=legacy)
            reject(*restore_args(own, flag), caller=missing)
        reject('list', '--repo', beta, '--json')
        reject('list', '--json', caller=missing)
        reject('restore', peer['ref'], '--repo', peer_link)
        reject('prune', '--older-than', '0d')
        reject('prune', '--repo', beta, '--older-than', '0d', caller=legacy)
        signature = lab.state / 'runtime/alpha/binding.json.sig'
        sig = signature.read_bytes()
        signature.unlink()
        reject(*restore_args(own, '--apply'))
        signature.write_bytes(sig)
        # An otherwise valid signed pair copied from a different agent is not ours.
        binding = signature.with_suffix('')
        original = binding.read_bytes()
        for path in (binding, signature):
            path.write_bytes((lab.state / 'runtime/beta' / path.name).read_bytes())
        reject(*restore_args(peer, '--apply'), '--repo', beta)
        binding.write_bytes(original)
        signature.write_bytes(sig)
        ref = peer['ref']
        sources = [
            ('-s', ref), ('-qs' + ref,), ('-Wqs', ref), ('-Ws' + ref,),
            ('--source=' + ref,), ('--so', ref), ('-qs' + ref[5:],),
            ('-qs' + ref + '^{tree}',), ('--source', 'HEAD', '-qs' + ref),
        ]
        for options in sources:
            p = sp.run(['git', 'restore', *options, '--', 'sample'], cwd=alpha,
                       env=env, stdin=sp.DEVNULL, capture_output=True, timeout=15)
            assert p.returncode == 1 and not p.stdout and b'unverified snapshot' in p.stderr, options
        assert before == (lab.git('show-ref'), [protected(w) for w in (lab.repo, beta, alpha)])
        events = (lab.state / 'fleet_events.jsonl').read_text().splitlines()
        denies = [r for r in map(json.loads, events) if r['event'] == 'deny']
        assert len(denies) == refused + len(sources)
        assert all(r['disposition'] == 'deny' for r in denies)
        assert all(r['subcommand'].startswith('snapshots') for r in denies[:refused])
        assert all(r['subcommand'] == 'restore' for r in denies[refused:])

        preview = snapshots(*restore_args(own, '--dry-run'), cwd=alpha / 'sub')
        assert preview['oid'] == own['oid'] and preview['paths'] == ['sample']
        result = snapshots(*restore_args(own, '--apply'), '--repo', alias)
        assert result['oid'] == own['oid'] and result['pre_restore']
        assert (alpha / 'sample').read_bytes() == b'alpha saved work'
        assert lab.git('show', ':sample', cwd=alpha) == 'alpha live index'
        new, = [r for r in snapshots('list', '--json') if r['ref'] not in {own['ref'], peer['ref']}]
        assert new['who'] == 'alpha' and lab.saved_sample(new['ref']) == b'alpha live work'
        assert [protected(w) for w in (lab.repo, beta)] == before[1][:2]

        # Session owner outside run may select a matching peer and version.
        fixed = protected(alpha)
        result = snapshots(*restore_args(peer, '--apply'), '--repo', beta, caller=lab.env)
        assert result['oid'] == peer['oid'] and (beta / 'sample').read_bytes() == b'beta saved work'
        assert protected(alpha) == fixed and protected(lab.repo) == before[1][0]
        (alpha / 'sample').write_bytes(b'alpha second edit')
        lab.run('git', 'restore', '-Wqs' + own['ref'], '--', 'sample', cwd=alpha, env=env)
        assert (alpha / 'sample').read_bytes() == b'alpha saved work'
        assert lab.git('show', ':sample', cwd=alpha) == 'alpha live index'
        return dict(object_format=fmt, denied=refused, git_denied=len(sources), restored=3)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required')
    print(json.dumps([check(fmt) for fmt in ('sha1', 'sha256')]))
