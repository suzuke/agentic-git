"""A managed client losing one setting must not become an unguarded operator."""
import json
import os
import subprocess as sp
import sys
from tempfile import TemporaryDirectory

from reliability import BIN, Lab

CLIENT = r"""
import json, os, subprocess as sp, sys
cli, primary = sys.argv[1:]
assert not sys.stdin.isatty() and sys.stdin.read(1) == ''
current = dict(os.environ)
lost_agent = current.copy()
del lost_agent['AGENTIC_GIT_AGENT']
lost_home = current.copy()
del lost_home['AGENTIC_GIT_HOME']
lost_both = lost_agent.copy()
del lost_both['AGENTIC_GIT_HOME']
peer = dict(current, AGENTIC_GIT_AGENT='beta')
legacy = dict(lost_both, AGEND_HOME=current['AGENTIC_GIT_HOME'], AGEND_INSTANCE_NAME='alpha')

def doctor(env):
    p = sp.run([cli, 'snapshots', 'doctor', '--json'], capture_output=True, env=env, timeout=15)
    data = json.loads(p.stdout)
    assert p.returncode == (0 if data['ok'] else 1)
    return data

assert doctor(current)['ok'] and doctor(legacy)['ok']
total = 0
for env in (lost_agent, lost_home, lost_both, peer, dict(current, AGENTIC_GIT_AGENT='unknown')):
    report = doctor(env)
    assert not report['ok'] and not report['checks']['binding']
    for args in (['restore', '--', 'sample'], ['checkout', '--', 'sample'],
                 ['reset', '--hard'], ['branch', '-D', 'other']):
        p = sp.run(['git', *args], cwd=primary, env=env, capture_output=True, timeout=15)
        assert p.returncode == 1 and not p.stdout, (args[0], p.returncode)
        assert b'unbound' in p.stderr and b'BYPASS' not in p.stderr
        total += 1
print(json.dumps(total))
"""


def check():
    with TemporaryDirectory(prefix='ag context ') as tmp:
        lab = Lab(tmp)
        lab.git('branch', 'other')
        alpha, beta = (lab.provision(who) for who in ('alpha', 'beta'))
        for who, wt in [('primary', lab.repo), ('alpha', alpha), ('beta', beta)]:
            (wt / 'sample').write_text(f'{who} stage')
            lab.git('add', 'sample', cwd=wt)
            (wt / 'sample').write_text(f'{who} draft')

        def state():
            return (lab.git('show-ref'), [(lab.state_of(wt), lab.git('symbolic-ref', 'HEAD', cwd=wt),
                    lab.git('status', '--porcelain', cwd=wt)) for wt in (lab.repo, alpha, beta)])

        before = state()
        cmd = [BIN, 'run', '--agent', 'alpha', '--branch', 'alpha/work', '--no-summary',
               '--', sys.executable, '-IB', '-c', CLIENT, BIN, lab.repo]
        p = sp.run(cmd, cwd=lab.repo, env=lab.env, stdin=sp.DEVNULL, capture_output=True, timeout=90)
        assert p.returncode == 0 and not p.stderr, p.stderr[-400:]
        total = json.loads(p.stdout)
        assert total == 20 and state() == before
        assert not (lab.repo / 'fleet_events.jsonl').exists()

        env = lab.guarded(alpha)
        signature = lab.state / 'runtime/alpha/binding.json.sig'
        saved = signature.read_bytes()
        for data in (None, b'invalid signature'):
            if data is None:
                signature.unlink()
            else:
                signature.write_bytes(data)
            for flags in (['--worktree', '--', 'sample'], ['--', 'sample'], ['-SW', '--', 'sample']):
                p = sp.run(['git', 'restore', *flags], cwd=lab.repo, env=env,
                           stdin=sp.DEVNULL, capture_output=True, timeout=15)
                assert p.returncode == 1 and b'unbound' in p.stderr and not p.stdout
                total += 1
            assert state() == before
        signature.write_bytes(saved)
        events = (lab.state / 'fleet_events.jsonl').read_text().splitlines()
        denies = [r for r in map(json.loads, events) if r['event'] == 'deny']
        assert all(r['disposition'] == 'deny' and 'unbound' in r['reason'] for r in denies)
        assert len(denies) == total - 8  # no log target for the two missing-home cases

        # A fresh operator, with no agent or run marker, keeps solo recovery.
        del env['AGENTIC_GIT_AGENT']
        lab.run('git', 'restore', '--', 'sample', cwd=lab.repo, env=env)
        ref, = lab.refs()
        assert '/noagent/' in ref and lab.saved_sample(ref) == b'primary draft'
        assert (lab.repo / 'sample').read_bytes() == b'primary stage'
        assert state()[1][1:] == before[1][1:]
        return dict(denied=total, recorded=len(denies), solo=True)


def relative_home():
    with TemporaryDirectory(prefix='ag relative ') as tmp:
        lab = Lab(tmp)
        env = dict(lab.env, AGENTIC_GIT_HOME='../relative state', PATH=os.defpath)
        # Only the launcher's absolute path is supplied. No installed CLI,
        # shell startup file or inherited variable should be necessary.
        child = 'test -x "$AGENTIC_GIT_BIN"; "$AGENTIC_GIT_BIN" snapshots doctor --json'
        cmd = [BIN, 'run', '--agent', 'alias', '--branch', 'alias/work', '--no-summary',
               '--', 'sh', '-ec', child]
        for _ in range(2):
            p = sp.run(cmd, cwd=lab.repo, env=env, stdin=sp.DEVNULL, capture_output=True, timeout=30)
            assert p.returncode == 0 and not p.stderr and json.loads(p.stdout)['ok'], p.stderr[:300]
        return True


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required')
    print(json.dumps(dict(check(), relative_home=relative_home())))
