"""Run a noninteractive client under agentic-git run. No model, PTY or host checkout."""
import json
import subprocess as sp
import sys
from tempfile import TemporaryDirectory

from reliability import BIN, Lab

# The child receives no stdin. Recovery decisions use exit codes and explicit
# machine reports, never the ordering of a human-readable snapshot listing.
CLIENT = r"""
import json, os, subprocess as sp, sys
from pathlib import Path

cli = os.environ['AGENTIC_GIT_BIN']
assert Path(cli).is_absolute() and Path(cli).samefile(sys.argv[1])
assert not any(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))
assert sys.stdin.read(1) == ''
assert Path.cwd() == Path(sys.argv[2])


def execute(*args, code=0, **settings):
    p = sp.run(args, env=dict(os.environ, **settings), capture_output=True, timeout=15)
    assert p.returncode == code, (args[0], p.returncode)
    if code:
        assert not p.stdout and p.stderr
        return p.stderr
    assert not p.stderr, args[0]
    return p.stdout


def report(*args, **settings):
    return json.loads(execute(cli, 'snapshots', *args, '--json', **settings))


assert report('doctor')['ok']
assert execute('git', 'branch', '--show-current').strip() == b'alpha/work'
initial = execute('git', 'status', '--porcelain')
blocked = execute('git', 'checkout', 'main', code=1)
assert len(blocked.splitlines()) == 1
for key in (b'denied', b'cross-branch', b'alpha/work'):
    assert key in blocked
for key in (b'BYPASS', b'TASK_ID', bytes(Path.cwd())):
    assert key not in blocked
detail = execute('git', 'checkout', 'main', code=1, AGENTIC_GIT_OUTPUT='full')
assert b'AGENTIC_GIT_BYPASS=1' in detail and b'cross-branch' in detail
assert execute('git', 'status', '--porcelain') == initial
assert execute('git', 'branch', '--show-current').strip() == b'alpha/work'

sample = Path('sample')
saved = b'alpha edit\n'
sample.write_bytes(saved)
execute('git', 'restore', '--worktree', '--', 'sample')
assert sample.read_bytes() == b'baseline'
rows = report('list')
assert rows == report('list', AGENTIC_GIT_OUTPUT='full') == report('list', AGENTIC_GIT_OUTPUT='compact')
own, = (r for r in rows if r['worktree'] == 'current' and r['op'] == 'restore')
start, = (r for r in rows if r['worktree'] == 'current' and r['op'] == 'checkpoint')
assert start['ref'] == os.environ['AGENTIC_GIT_CHECKPOINT_REF']
assert start['oid'] == os.environ['AGENTIC_GIT_CHECKPOINT_OID']
receipt = json.loads(Path(sys.argv[4]).read_bytes())
assert receipt['repo'] == str(Path.cwd())
assert all(start[key] == receipt[key] for key in ('who', 'op', 'ref', 'oid', 'index_backup'))
assert execute('git', 'show', start['oid'] + ':sample') == b'baseline'
foreign, = (r for r in rows if r['worktree'] == 'foreign')
assert own['who'] == 'alpha' and own['op'] == 'restore'
assert len(own['oid']) == int(sys.argv[3])
restore = ['restore', own['ref'], '--expect-oid', own['oid']]
for flag in ('--dry-run', '--apply'):
    execute(cli, 'snapshots', 'restore', foreign['ref'], '--expect-oid', foreign['oid'],
            flag, '--json', code=1)
    assert sample.read_bytes() == b'baseline'
preview = report(*restore, '--dry-run', '--with-plan-id')
assert preview['dry_run'] and preview['mode'] == 'worktree'
assert preview['paths'] == ['sample'] and preview['oid'] == own['oid']
assert sample.read_bytes() == b'baseline'
execute(cli, 'snapshots', 'restore', own['ref'], '--expect-oid', foreign['oid'],
        '--apply', '--json', code=1)
assert sample.read_bytes() == b'baseline'
assert len(preview['plan_id']) == 64
result = report(*restore, '--apply', '--expect-plan', preview['plan_id'])
assert not result['dry_run'] and result['pre_restore'] is None
assert all(preview[k] == result[k] for k in ('ref', 'oid', 'repo', 'mode', 'paths', 'path_count', 'plan_id'))
assert sample.read_bytes() == saved
# Reusing the first approval after a successful write must stop, even for
# a no-op. An explicit fresh preview gives a new approval for the new state.
execute(cli, 'snapshots', *restore, '--apply', '--json', '--expect-plan', preview['plan_id'], code=1)
now = report(*restore, '--dry-run', '--with-plan-id')
assert not now['paths'] and now['plan_id'] != preview['plan_id']
assert report(*restore, '--apply', '--expect-plan', now['plan_id'])['already_current']
assert report(*restore, '--apply')['already_current']
assert report('list') == rows

# Patch tools can overwrite a file without ever running git. Keep the receipt
# instead of inferring which snapshot is ours from the order of the inventory.
receipt = report('save')
assert receipt['who'] == 'alpha' and receipt['op'] == 'save'
record = Path(os.environ['HOME']) / 'manual save.json'
with record.open('x') as f:
    json.dump(receipt, f)
pin = ['restore', '--receipt', record]
sample.write_bytes(b'patch tool')
plan = report(*pin, '--dry-run')
assert (plan['ref'], plan['oid']) == (receipt['ref'], receipt['oid'])
assert plan['paths'] == ['sample'] and plan['repo'] == str(Path.cwd())
applied = report(*pin, '--apply', '--expect-plan', plan['plan_id'])
assert applied['oid'] == receipt['oid'] and sample.read_bytes() == saved
assert execute('git', 'show', applied['pre_restore']['oid'] + ':sample') == b'patch tool'
print(json.dumps(dict(denial_bytes=len(blocked), full_bytes=len(detail))))
"""


def check(fmt):
    with TemporaryDirectory(prefix='ag agent ') as tmp:
        lab = Lab(tmp, object_format=fmt)
        alpha, beta = (lab.provision(who) for who in ('alpha', 'beta'))
        (beta / 'sample').write_bytes(b'beta saved')
        lab.run('git', 'restore', '--worktree', '--', 'sample', cwd=beta, env=lab.guarded(beta))
        (beta / 'sample').write_bytes(b'beta staged')
        lab.git('add', 'sample', cwd=beta)
        (beta / 'sample').write_bytes(b'beta draft')
        note = beta / 'notes.md'
        note.write_bytes(b'beta only')

        def protected():
            return lab.state_of(lab.repo), lab.state_of(beta), note.read_bytes(), lab.state_of(alpha)[:3]

        before = protected()
        refs = lab.refs()
        record = lab.root / 'task.json'
        cmd = [BIN, 'run', '--no-summary', '--checkpoint-file', record, '--agent', 'alpha',
               '--branch', 'alpha/work', '--', sys.executable, '-IB', '-c', CLIENT, BIN,
               alpha, '40' if fmt == 'sha1' else '64', record]
        env = dict(lab.env, AGENTIC_GIT_BIN=str(lab.root / 'stale'))
        p = sp.run(cmd, cwd=lab.repo, env=env, stdin=sp.DEVNULL, capture_output=True, timeout=90)
        assert p.returncode == 0 and not p.stderr, p.stderr[-1200:]
        assert protected() == before
        assert (alpha / 'sample').read_bytes() == b'alpha edit\n'
        new = lab.refs() - refs
        task = json.loads(record.read_bytes())
        assert task['ref'] in new and lab.saved_sample(task['oid']) == b'baseline'
        assert sorted(lab.saved_sample(ref) for ref in new) == [
            b'alpha edit\n', b'alpha edit\n', b'baseline', b'patch tool']
        events = (lab.state / 'fleet_events.jsonl').read_text().splitlines()
        denied = [r for r in map(json.loads, events) if r['agent'] == 'alpha' and r['event'] == 'deny']
        assert len(denied) == 2
        assert all(r['subcommand'] == 'checkout' and r['disposition'] == 'deny' for r in denied)
        assert denied[0]['reason'] == denied[1]['reason'] and 'cross-branch' in denied[0]['reason']
        return dict(object_format=fmt, **json.loads(p.stdout))


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required')
    print(json.dumps(dict(live_cli_tested=False, checks=[check(f) for f in ('sha1', 'sha256')])))
