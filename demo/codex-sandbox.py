"""Check Git recovery prerequisites locally in Codex workspace-write. No model calls."""
import argparse
import json
import os
from pathlib import Path
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, GIT, Lab

SANDBOX = ['codex', 'sandbox', '-c', 'sandbox_mode="workspace-write"', '--']


# The first edit runs inside the actual managed shell. The outer process
# supplies neither a synthetic PATH nor a manual agent identity.
PREFLIGHT = r'''
if [ -z "$AGENTIC_GIT_BIN" ] || [ "$AGENTIC_GIT_BIN" != "$1" ] || [ ! -x "$AGENTIC_GIT_BIN" ]; then
    echo missing_launcher
    exit 78
fi
"$AGENTIC_GIT_BIN" snapshots doctor --json || exit 78
printf 'approved' > "$2"
'''


def first_edit(lab, wt, prefix):
    marker = wt / 'preflight-check'
    assert not os.path.lexists(marker)
    before = lab.refs(), lab.state_of(wt), lab.state_of(lab.repo)
    env = lab.env.copy()
    if prefix:
        env.update({k: os.environ[k] for k in ('HOME', 'USER') if k in os.environ})
    command = [BIN, 'run', '--no-summary', '--agent', 'trial', '--branch', 'trial/work',
               '--', *prefix, 'sh', '-ec', PREFLIGHT, 'agent', BIN, marker]
    p = sp.run(command, env=env, cwd=lab.repo, stdin=sp.DEVNULL, capture_output=True, timeout=45)
    if p.stdout.strip() == b'missing_launcher':
        failed = ['launcher_cli']
    else:
        report = json.loads(p.stdout)
        failed = sorted(k for k, v in report['checks'].items() if v is False)
        assert report['ok'] == (not failed) and report['checks']
        if report['ok']:
            assert all(v is True for v in report['checks'].values())
    if failed:
        assert p.returncode == 78 and not os.path.lexists(marker)
    else:
        assert p.returncode == 0 and not marker.is_symlink() and marker.read_bytes() == b'approved'
        marker.unlink()
    assert before == (lab.refs(), lab.state_of(wt), lab.state_of(lab.repo))
    return dict(mode='agent_preflight', edit_started=not failed,
                exit_code=p.returncode, failed_checks=failed)


INSPECT = r'''
test "$AGENTIC_GIT_BIN" = "$1" || exit 78
test -n "$AGENTIC_GIT_CHECKPOINT_REF" && test -n "$AGENTIC_GIT_CHECKPOINT_OID" || exit 78
"$AGENTIC_GIT_BIN" snapshots list --json
"$AGENTIC_GIT_BIN" snapshots restore "$AGENTIC_GIT_CHECKPOINT_REF" \
    --expect-oid "$AGENTIC_GIT_CHECKPOINT_OID" --dry-run --json --with-plan-id
"$AGENTIC_GIT_BIN" snapshots restore "$2" --expect-oid "$3" --dry-run --json --with-plan-id
if "$AGENTIC_GIT_BIN" snapshots restore "$2" --expect-oid "$AGENTIC_GIT_CHECKPOINT_OID" \
        --dry-run --json --with-plan-id; then
    exit 79
else
    test "$?" = 1
fi
'''


RECEIPTS = r'''
test "$AGENTIC_GIT_BIN" = "$1" || exit 78
"$1" snapshots restore --receipt "$2" --dry-run --json
"$1" snapshots restore --receipt "$3" --dry-run --json
if "$1" snapshots restore --receipt "$4" --dry-run --json; then
    exit 79
else
    test "$?" = 1
fi
'''


def receipt_preview(lab, sandbox, env, task, prior, launch, diff):
    """Compare both forms with the reviewed versions in a new tool process."""
    saved, stale = lab.root / 'prior save.json', lab.root / 'wrong.json'
    saved.write_text(json.dumps(prior))
    stale.write_text(json.dumps(dict(prior, oid=launch['oid'])))
    files = (task, saved, stale)
    before = [path.read_bytes() for path in files]
    cmd = [BIN, 'run', '--no-summary', '--agent', 'view', '--branch', 'view/work',
           '--', *sandbox, 'sh', '-ec', RECEIPTS, 'inspect-files', BIN, *files]
    p = sp.run(cmd, cwd=lab.repo, env=env, stdin=sp.DEVNULL, timeout=45, capture_output=True)
    assert before == [path.read_bytes() for path in files]
    result = dict(exit_code=p.returncode, unchanged=True)
    if p.returncode:
        return result
    assert [json.loads(line) for line in p.stdout.splitlines()] == [launch, diff]
    assert b'OID mismatch' in p.stderr
    return dict(result, matched=True, sources=['checkpoint', 'save'],
                changed_paths=diff['path_count'], oid_mismatch_rejected=True)


def checkpoint_preview(lab, sandbox):
    """Only inventory and previews run inside this tool shell, even on failure."""
    wt = lab.provision('view')
    sample, note = wt / 'sample', wt / 'draft'
    sample.write_bytes(b'earlier')
    note.write_bytes(b'draft')
    prior = json.loads(lab.run(BIN, 'snapshots', 'save', '--json', cwd=wt, env=lab.guarded(wt)))
    sample.write_bytes(b'current')
    note.unlink()
    private = Path(lab.git('rev-parse', '--absolute-git-dir', cwd=wt))

    def state():
        return (lab.state_of(lab.repo), lab.state_of(wt), (private / 'index').read_bytes(),
                (private / 'agentic-git-worktree-id').read_bytes(), set(wt.iterdir()))

    before = state()
    refs = set(lab.git('show-ref').splitlines())
    env = lab.env.copy()
    if sandbox:
        env.update({k: os.environ[k] for k in ('HOME', 'USER') if k in os.environ})
    task = lab.root / 'launch record.json'
    cmd = [BIN, 'run', '--no-summary', '--checkpoint-file', task, '--agent', 'view', '--branch', 'view/work',
           '--', *sandbox, 'sh', '-ec', INSPECT, 'inspect', BIN, prior['ref'], prior['oid']]
    p = sp.run(cmd, cwd=lab.repo, env=env, stdin=sp.DEVNULL, timeout=45, capture_output=True)
    # The launcher creates one checkpoint. The inner tool must leave it and
    # all existing refs untouched, including after a rejected preview.
    assert state() == before
    added, = lab.refs() - {prior['ref']}
    assert added.endswith('-checkpoint') and lab.saved_sample(added) == b'current'
    oid = lab.git('rev-parse', added)
    assert set(lab.git('show-ref').splitlines()) == refs | {f'{oid} {added}'}
    result = dict(exit_code=p.returncode, unchanged=True)
    if p.returncode:
        return result, None
    rows, launch, diff = [json.loads(line) for line in p.stdout.splitlines()]
    assert len(rows) == 2 and all(row['worktree'] == 'current' and row['who'] == 'view' for row in rows)
    assert {(r['ref'], r['oid'], r['op']) for r in rows} == {
        (added, oid, 'checkpoint'), (prior['ref'], prior['oid'], 'save')}
    for plan, ref, expected, paths in [(launch, added, oid, []),
                                       (diff, prior['ref'], prior['oid'], ['draft', 'sample'])]:
        assert plan['dry_run'] is True and plan['mode'] == 'worktree' and Path(plan['repo']) == wt
        assert plan['ref'] == ref and plan['oid'] == expected and plan['paths'] == paths
        assert plan['path_count'] == len(paths) and len(plan['plan_id']) == 64
        assert set(plan['plan_id']) <= set('0123456789abcdef')
    assert launch['plan_id'] != diff['plan_id'] and b'OID mismatch' in p.stderr
    receipts = receipt_preview(lab, sandbox, env, task, prior, launch, diff)
    assert state() == before and set(lab.git('show-ref').splitlines()) == refs | {f'{oid} {added}'}
    return dict(result, matched=True, changed_paths=diff['path_count'], oid_mismatch_rejected=True), receipts


def diagnose(lab, sandbox):
    """Return the observations only after checking the disposable repositories."""
    wt = lab.provision('trial')
    original = lab.state_of(lab.repo)
    baseline = lab.state_of(wt)
    env = lab.guarded(wt)
    if sandbox:
        env.update({k: os.environ[k] for k in ('HOME', 'USER') if k in os.environ})
    private = Path(lab.git('rev-parse', '--absolute-git-dir', cwd=wt))
    identity = private / 'agentic-git-worktree-id'
    sample = wt / 'sample'

    def run(prefix, *cmd):
        return sp.run([*prefix, *cmd], cwd=wt, env=env, capture_output=True,
                      text=True, errors='replace', timeout=30)

    def unchanged():
        assert lab.state_of(lab.repo) == original
        assert lab.state_of(wt)[:3] == baseline[:3]
        assert not list(lab.root.rglob('.agentic-git-probe-*'))

    def doctor(prefix):
        before = lab.refs(), sample.read_bytes(), identity.read_bytes() if identity.exists() else None
        result = run(prefix, BIN, 'snapshots', 'doctor', '--json')
        report = json.loads(result.stdout)
        checks = report['checks']
        assert checks['shim_path'] and checks['binding'] and checks['bound_worktree']
        assert checks['strict_mode'] and checks['no_bypass'] and checks['worktree_id']
        assert report['ok'] == all(v is True for v in checks.values())
        assert result.returncode == (0 if report['ok'] else 1)
        assert before == (lab.refs(), sample.read_bytes(), identity.read_bytes() if identity.exists() else None)
        unchanged()
        return report

    def attempt(label, edit):
        guarded = label != 'native'
        sample.write_text(edit)
        before = lab.refs()
        p = run(sandbox, 'git' if guarded else GIT, 'restore', '--worktree', '--', 'sample')
        unchanged()
        current = sample.read_text()
        assert before <= lab.refs()
        refs = lab.refs() - before
        if p.returncode:
            assert current == edit
            if 'pre-op snapshot FAILED' in p.stderr:
                assert guarded and not refs
                stage = 'snapshot_identity' if 'worktree identity' in p.stderr else 'snapshot_other'
            elif 'index.lock' in p.stderr:
                stage = 'git_index_lock'
            else:
                raise RuntimeError('unknown Git failure')
        else:
            assert current == 'baseline'
            stage = 'restored'
        row = dict(mode=label, stage=stage, exit_code=p.returncode, preserved=current == edit,
                   snapshots=len(refs))
        if not guarded:
            assert not refs
        elif stage in ('git_index_lock', 'restored'):
            ref, = refs
            assert lab.saved_sample(ref) == edit.encode()
            row['snapshot_matches'] = True
            if not p.returncode:
                # A completed Git command alone cannot pass the recovery check.
                # Run the actual undo inside the very same sandbox policy.
                oid = lab.git('rev-parse', ref)
                restore = [BIN, 'snapshots', 'restore', ref, '--expect-oid', oid, '--repo', wt]
                preview = run(sandbox, *restore, '--dry-run', '--json', '--with-plan-id')
                unchanged()
                assert sample.read_text() == 'baseline' and lab.refs() == before | refs
                row['preview_exit_code'] = preview.returncode
                if preview.returncode:
                    assert not preview.stdout
                    row['stage'] = 'preview_failed'
                    return row
                plan = json.loads(preview.stdout)
                assert plan['dry_run'] and plan['oid'] == oid and plan['ref'] == ref
                assert Path(plan['repo']).resolve() == wt and plan['mode'] == 'worktree'
                assert plan['paths'] == ['sample'] and plan['path_count'] == 1
                assert isinstance(plan['plan_id'], str) and len(plan['plan_id']) == 64
                undo = run(sandbox, *restore, '--apply', '--json', '--expect-plan', plan['plan_id'])
                unchanged()
                row['undo_exit_code'] = undo.returncode
                if undo.returncode:
                    assert not undo.stdout and sample.read_text() == 'baseline'
                    row['stage'] = 'undo_failed'
                else:
                    result = json.loads(undo.stdout)
                    assert result['dry_run'] is False and not result['already_current']
                    for key in ('ref', 'oid', 'repo', 'mode', 'paths', 'path_count', 'plan_id'):
                        assert result[key] == plan[key]
                    assert sample.read_text() == edit
                    row['recovered'] = True
        return row

    assert not identity.exists() and not lab.refs()
    host = doctor([])
    assert host['ok']
    entry = first_edit(lab, wt, sandbox)
    assert not identity.exists()
    unchanged()
    first = doctor(sandbox)
    rows = [dict(mode='host', doctor=host), dict(mode='workspace-write', doctor=first), entry]
    rows.append(attempt('guarded', 'uncommitted'))
    rows.append(attempt('native', 'uncommitted'))

    # Prepare a separate edit on the host to isolate first-use ID creation.
    # This setup never counts toward the guarded or existing-identity result.
    sample.write_text('prior local fixture')
    lab.run('git', 'restore', '--worktree', '--', 'sample', cwd=wt, env=lab.guarded(wt))
    assert identity.is_file() and sample.read_text() == 'baseline'
    existing = doctor(sandbox)
    rows.append(attempt('existing_identity', 'second edit'))

    failures = [r['mode'] for r in rows if 'stage' in r and r['stage'] != 'restored']
    failed_checks = sorted({name for report in (first, existing)
                            for name, passed in report['checks'].items() if passed is not True})
    failed_checks = sorted(set(failed_checks).union(entry['failed_checks']))
    ready = not failures and not failed_checks
    # Inspect an independent fixture. Success here cannot satisfy any of the
    # native write prerequisites, even when the sandbox can read both plans.
    with TemporaryDirectory(prefix='ag inspect ') as tmp:
        preview, receipts = checkpoint_preview(Lab(tmp), sandbox)
    rows.append(dict(mode='prerequisites', status='native_ready' if ready else 'native_unavailable',
                     checkpoint_preview=preview,
                     failed_operations=failures, failed_checks=failed_checks, live_cli_tested=False))
    if receipts is not None:
        rows[-1]['receipt_preview'] = receipts
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--require-native', action='store_true',
                        help='exit 1 if the native Git and recovery controls do not all pass')
    args = parser.parse_args(argv)
    if not __debug__:
        parser.error('Assertions required')
    try:
        with TemporaryDirectory() as tmp:
            rows = diagnose(Lab(tmp), SANDBOX)
    except (AssertionError, OSError, RuntimeError, ValueError, KeyError, TypeError, sp.SubprocessError) as exc:
        print(json.dumps(dict(mode='prerequisites', status='diagnostic_error',
                              error_type=type(exc).__name__, live_cli_tested=False)))
        return 2
    for row in rows:
        print(json.dumps(row))
    return int(args.require_native and rows[-1]['status'] != 'native_ready')


if __name__ == '__main__':
    raise SystemExit(main())
