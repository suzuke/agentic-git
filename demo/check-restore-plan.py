"""Confirm a JSON restore still targets the state the agent reviewed."""
import json
import os
from pathlib import Path
import re
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, GIT, Lab

if not __debug__:
    raise SystemExit('Assertions required')


def check(lab, mode):
    alpha = lab.provision('alpha')
    beta = lab.provision('beta')
    guarded = dict(lab.guarded(alpha), AGENTIC_GIT_BACKUP_INDEX='1')
    private = Path(lab.git('rev-parse', '--absolute-git-dir', cwd=alpha))
    sample = alpha / 'sample'
    extra = alpha / 'new\n檔 [a]'
    note = alpha / 'notes.md'
    (beta / 'sample').write_bytes(b'beta draft')
    untouched = lab.state_of(beta), lab.state_of(lab.repo)
    sample.write_bytes(b'staged')
    extra.write_bytes(b'\x00staged')
    lab.git('add', '--', 'sample', extra.name, cwd=alpha)
    sample.write_bytes(b'saved')
    extra.write_bytes(b'\x00saved')
    lab.run('git', 'reset', '--hard', env=guarded, cwd=alpha)
    assert not extra.exists() and sample.read_bytes() == b'baseline'
    ref, = lab.refs()
    oid = lab.git('rev-parse', ref)
    pin = [ref, '--expect-oid', oid]
    flags = [] if mode == 'worktree' else ['--' + mode]
    base = [BIN, 'snapshots', 'restore']
    stops = 0

    def state():
        files = [sample, extra, note, alpha / '.agend-managed', private / 'index',
                 private / 'HEAD', private / 'agentic-git-worktree-id', private / 'index.lock']
        observed = {}
        for p in files:
            if os.path.lexists(p):
                observed[p] = (p.lstat().st_mtime_ns, os.readlink(p) if p.is_symlink() else p.read_bytes())
        assert untouched == (lab.state_of(beta), lab.state_of(lab.repo))
        return lab.git('show-ref'), observed

    def preview(*extra_args):
        before = state()
        cmd = [*base, *pin, *flags, '--dry-run', '--json']
        plain = json.loads(lab.run(*cmd, cwd=alpha, env=guarded))
        plan = json.loads(lab.run(*cmd, '--with-plan-id', *extra_args, cwd=alpha, env=guarded))
        assert 'plan_id' not in plain and plain == {k: v for k, v in plan.items() if k != 'plan_id'}
        assert re.fullmatch('[a-f0-9]{64}', plan['plan_id']) and state() == before
        return plan

    def reject(plan, args=flags, *, code=1, target=alpha, source=pin, changed=True):
        nonlocal stops
        before = state()
        p = sp.run([*base, *source, *args, '--repo', target, '--apply', '--json',
                    '--expect-plan', plan['plan_id']], env=guarded, cwd=alpha,
                   capture_output=True, timeout=20)
        assert p.returncode == code and p.stderr and not p.stdout, (args, p)
        if changed:
            assert b'plan changed' in p.stderr and b'--with-plan-id' in p.stderr
        assert before == state()
        stops += 1

    def apply(plan):
        result = json.loads(lab.run(*base, *pin, *flags, '--apply', '--json', '--expect-plan',
                                   plan['plan_id'], env=guarded, cwd=alpha))
        assert not result['dry_run'] and not result['already_current']
        assert all(result[k] == v for k, v in plan.items() if k != 'dry_run')
        return result

    initial = preview()
    assert initial['mode'] == mode and sorted(initial['paths']) == sorted(['sample', extra.name])
    sub = alpha / 'sub'
    sub.mkdir()
    assert preview('--repo', sub) == initial
    reject(initial, target=beta, changed=False)
    reject({'plan_id': 'x'}, code=2, changed=False)
    reject({'plan_id': 'a' * 64})
    reject(initial, args=['--staged'] if mode == 'worktree' else [])

    # Two refs can legitimately point at one object. A plan for one must
    # never be accepted as a review of the other, even with identical paths.
    alias = ref + '-alias'
    lab.git('update-ref', alias, oid, '')
    reject(initial, source=[alias, '--expect-oid', oid])
    lab.git('update-ref', '-d', alias, oid)
    assert preview() == initial

    if mode == 'index-only':
        # An unrelated staged file changes the logical index. Even a held
        # lock must be untouched and must not mask the stale plan.
        note.write_bytes(b'only staged')
        lab.git('add', '--', note.name, cwd=alpha)
        lock = private / 'index.lock'
        lock.write_bytes(b'held elsewhere')
        reject(initial)
        assert lock.read_bytes() == b'held elsewhere'
        lock.unlink()
        lab.git('reset', '-q', 'HEAD', '--', note.name, cwd=alpha)
        sample.write_bytes(b'keep working')
        assert preview() == initial
        assert apply(initial)['pre_restore'] is None
        assert sample.read_bytes() == b'keep working' and not extra.exists()
        assert lab.git('show', ':sample', cwd=alpha) == 'staged'
    else:
        # Change the same path to a same-length draft and restore its mtime.
        stamp = sample.stat()
        sample.write_bytes(b'new edit')
        os.utime(sample, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        revised = preview()
        assert revised['paths'] == initial['paths'] and revised['plan_id'] != initial['plan_id']
        reject(initial)
        assert sample.read_bytes() == b'new edit'

        # Cover a previously missing destination becoming a broken link.
        extra.symlink_to('missing target')
        reject(revised)
        linked = preview()
        extra.unlink()
        extra.symlink_to('another target')
        reject(linked)
        extra.unlink()
        extra.write_bytes(b'\x00saved')
        if mode == 'worktree':
            assert preview()['paths'] == ['sample']
        reject(revised)
        extra.unlink()
        fresh = preview()
        note.write_bytes(b'unrelated draft')
        assert preview() == fresh
        result = apply(fresh)
        assert lab.saved_sample(result['pre_restore']['ref']) == b'new edit'
        assert sample.read_bytes() == b'saved' and extra.read_bytes() == b'\x00saved'
        assert note.read_bytes() == b'unrelated draft'
        assert lab.git('show', ':sample', cwd=alpha) == ('saved' if mode == 'staged' else 'baseline')
        reject(fresh)
    assert untouched == (lab.state_of(beta), lab.state_of(lab.repo))
    return stops


def late_edit(lab, stage):
    """Make an intervening edit after status, or immediately after backup publication."""
    wt = lab.provision('late')
    sample = wt / 'sample'
    sample.write_text('saved')
    lab.run('git', 'reset', '--hard', cwd=wt, env=lab.guarded(wt))
    ref, = lab.refs()
    if stage == 'update-ref':
        sample.write_text('reviewed draft')
    cmd = [BIN, 'snapshots', 'restore', ref, '--expect-oid', lab.git('rev-parse', ref), '--json']
    plan = json.loads(lab.run(*cmd, '--dry-run', '--with-plan-id', cwd=wt))
    wrapper = lab.root / 'late edit'
    wrapper.write_text('''#!/bin/sh
set -eu
if test "${3:-}" = "$STAGE" && ! test -f "$ONCE"; then
    "$REAL" "$@"
    echo hit > "$ONCE"
    printf 'late draft' > "$2/sample"
    exit 0
fi
exec "$REAL" "$@"
''')
    wrapper.chmod(0o700)
    marker = lab.root / 'hit'
    env = dict(lab.env, AGENTIC_GIT_REAL_GIT=str(wrapper), REAL=GIT, STAGE=stage, ONCE=str(marker))
    before = lab.state_of(wt)[:3], lab.state_of(lab.repo)
    p = sp.run([*cmd, '--apply', '--expect-plan', plan['plan_id']], cwd=wt,
               env=env, capture_output=True, timeout=20)
    assert marker.is_file() and p.returncode == 1 and not p.stdout and b'plan changed' in p.stderr
    assert sample.read_bytes() == b'late draft'
    assert before == (lab.state_of(wt)[:3], lab.state_of(lab.repo))
    assert ref in lab.refs()
    backups = [lab.saved_sample(r) for r in lab.refs() - {ref}]
    assert backups == ([b'reviewed draft'] if stage == 'update-ref' else [])


def branch_state(lab):
    """An operator can change branches without changing a single destination byte."""
    wt = lab.provision('branch')
    sample = wt / 'sample'
    sample.write_text('saved')
    lab.run('git', 'reset', '--hard', cwd=wt, env=lab.guarded(wt))
    ref, = lab.refs()
    cmd = [BIN, 'snapshots', 'restore', ref, '--expect-oid', lab.git('rev-parse', ref), '--json']

    def preview():
        return json.loads(lab.run(*cmd, '--dry-run', '--with-plan-id', cwd=wt))

    first = preview()
    lab.git('checkout', '--detach', '-q', cwd=wt)
    detached = preview()
    assert first['plan_id'] != detached['plan_id'] and first['paths'] == detached['paths']
    p = sp.run([*cmd, '--apply', '--expect-plan', first['plan_id']], cwd=wt,
               env=lab.env, capture_output=True, timeout=20)
    assert p.returncode == 1 and not p.stdout and b'plan changed' in p.stderr
    assert sample.read_bytes() == b'baseline' and lab.refs() == {ref}
    lab.git('symbolic-ref', 'HEAD', 'refs/heads/empty', cwd=wt)
    unborn = preview()
    assert unborn['plan_id'] not in (first['plan_id'], detached['plan_id'])
    result = json.loads(lab.run(*cmd, '--apply', '--expect-plan', unborn['plan_id'], cwd=wt))
    assert result['plan_id'] == unborn['plan_id'] and sample.read_bytes() == b'saved'


for fmt in ('sha1', 'sha256'):
    denied = {}
    for kind in ('worktree', 'staged', 'index-only'):
        with TemporaryDirectory(prefix='ag plan ') as tmp:
            denied[kind] = check(Lab(tmp, object_format=fmt), kind)
    for event in ('status', 'update-ref'):
        with TemporaryDirectory() as tmp:
            late_edit(Lab(tmp, object_format=fmt), event)
    with TemporaryDirectory() as tmp:
        branch_state(Lab(tmp, object_format=fmt))
    print(json.dumps(dict(object_format=fmt, denied=denied, applied=len(denied),
                          late_edits_preserved=2, branch_states=3)), flush=True)
