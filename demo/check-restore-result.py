"""End-to-end consumer of doctor, inventory, preview, pinned restore and undo."""
import json
import subprocess
from tempfile import TemporaryDirectory

from reliability import BIN, Lab

if not __debug__:
    raise SystemExit('Assertions required')


def exercise(lab, mode):
    wt = lab.provision('alpha')
    other = lab.provision('beta')
    untouched = [lab.state_of(d) for d in (other, lab.repo)]
    env = dict(lab.guarded(wt), AGENTIC_GIT_BACKUP_INDEX='1')
    assert json.loads(lab.run(BIN, 'snapshots', 'doctor', '--json', cwd=wt, env=env))['ok']
    sample = wt / 'sample'
    name = 'line\nbreak [x] 中文'
    extra = wt / name
    sample.write_text('staged')
    extra.write_bytes(b'\x00staged')
    lab.git('add', '--', 'sample', name, cwd=wt)
    sample.write_text('working')
    extra.write_bytes(b'\x00working')
    lab.run('git', 'reset', '--hard', cwd=wt, env=env)
    assert not extra.exists()
    row, = json.loads(lab.run(BIN, 'snapshots', 'list', '--repo', wt, '--json'))
    assert row['index_backup'] == 'present' and row['worktree'] == 'current'
    assert len(row['oid']) in (40, 64)
    flags = [] if mode == 'worktree' else ['--' + mode]
    restore = [BIN, 'snapshots', 'restore']
    pin = [row['ref'], '--expect-oid', row['oid']]
    command = [*restore, *pin, '--repo', wt, *flags]
    apply = ['--apply', '--json']

    def state():
        return (lab.git('show-ref'), lab.state_of(wt), extra.read_bytes() if extra.exists() else None,
                [lab.state_of(d) for d in (other, lab.repo)])

    def reject(args, code):
        before = state()
        r = subprocess.run([*restore, *args], cwd=wt, env=lab.env, capture_output=True, timeout=20)
        assert r.returncode == code and not r.stdout and r.stderr, (args, r)
        assert state() == before

    for invalid in [[*pin, '--json'], [*pin, '--apply'], [*pin, *apply, '--dry-run'],
                    [*pin, *apply, '--apply'], [*pin, *apply, '--repo', str(wt), '--repo', str(other)],
                    [row['ref'], *apply], [*apply, '--yes'], [*apply, '--expect-oid', row['oid']]]:
        reject(invalid, 2)
    reject([*pin, *apply, '--repo', str(other), *flags], 1)
    reject([row['ref'], '--expect-oid', '1' * len(row['oid']), *apply, *flags], 1)
    if mode == 'worktree':
        sample.write_text('newer edit')
    before = state()
    plan = json.loads(lab.run(*command, '--dry-run', '--json'))
    assert state() == before and plan['mode'] == mode and plan['dry_run']
    assert sorted(plan['paths']) == sorted(['sample', name])
    result = json.loads(lab.run(*command, *apply))
    assert result['dry_run'] is False and result['already_current'] is False
    assert result['path_count'] == 2
    for field in ['ref', 'oid', 'repo', 'mode', 'paths', 'path_count']:
        assert plan[field] == result[field], (plan, result)
    if mode == 'index-only':
        assert sample.read_text() == 'baseline' and not extra.exists()
        assert lab.git('show', ':sample', cwd=wt) == 'staged'
        assert result['pre_restore'] is None
        reject([*pin, *flags, *apply], 1)  # never overwrite an existing staged version
    else:
        assert sample.read_text() == 'working' and extra.read_bytes() == b'\x00working'
        assert lab.git('show', ':sample', cwd=wt) == ('baseline' if mode == 'worktree' else 'working')
        before = state()
        repeat = json.loads(lab.run(*command, *apply))
        assert state() == before and repeat['already_current'] and repeat['path_count'] == 0
        assert repeat['paths'] == [] and repeat['pre_restore'] is None
        if mode == 'worktree':
            undo = result['pre_restore']
            assert lab.git('show', undo['oid'] + ':sample') == 'newer edit'
            restored = json.loads(lab.run(*restore, undo['ref'], '--expect-oid', undo['oid'],
                                          '--repo', wt, *apply))
            assert restored['oid'] == undo['oid'] and sample.read_text() == 'newer edit'
            assert extra.read_bytes() == b'\x00working'  # recovery never deletes later paths
        else:
            assert result['pre_restore'] is None
    assert [lab.state_of(d) for d in (other, lab.repo)] == untouched


for fmt in ['sha1', 'sha256']:
    for mode in ['worktree', 'staged', 'index-only']:
        with TemporaryDirectory() as root:
            exercise(Lab(root, object_format=fmt), mode)
        print(fmt, mode, 'pinned execution and result OK')


def repeat_and_recheck(tmp):
    """Match content and symlink targets, then restore a different index."""
    lab = Lab(tmp)
    wt = lab.provision('repeat')
    sample = wt / 'sample'
    data = wt / 'binary'
    link = wt / 'pointer'
    sample.write_text('working')
    data.write_bytes(b'\x00one')
    link.symlink_to('sample')
    lab.run('git', 'reset', '--hard', cwd=wt, env=lab.guarded(wt))
    ref, = lab.refs()
    oid = lab.git('rev-parse', ref)
    restore = [BIN, 'snapshots', 'restore', ref, '--expect-oid', oid, '--json', '--repo', wt]

    def run(action, *args):
        return json.loads(lab.run(*restore, action, *args))

    assert run('--apply')['paths'] == ['sample']
    before = lab.git('show-ref'), data.stat().st_mtime_ns, link.lstat().st_mtime_ns
    assert run('--dry-run')['paths'] == [] and run('--apply')['already_current']
    assert (lab.git('show-ref'), data.stat().st_mtime_ns, link.lstat().st_mtime_ns) == before
    data.write_bytes(b'\x00two')
    link.unlink()
    link.symlink_to('binary')
    assert run('--dry-run')['paths'] == ['binary', 'pointer']
    result = run('--apply')
    assert result['paths'] == ['binary', 'pointer'] and result['pre_restore']
    assert data.read_bytes() == b'\x00one' and str(link.readlink()) == 'sample'
    # Only the real index is different. Worktree-only and staged plans must differ.
    assert run('--dry-run')['paths'] == []
    assert run('--dry-run', '--staged')['paths'] == ['binary', 'pointer', 'sample']
    assert run('--apply', '--staged')['path_count'] == 3
    assert lab.git('show', ':sample', cwd=wt) == 'working'
    assert lab.git('show', ':pointer', cwd=wt) == 'sample'
    assert run('--apply', '--staged')['already_current']
    assert not list(lab.root.glob('agentic-git-compare-*'))


def moved_backup(tmp):
    """A concurrent ref update must not alter the OID in a successful report."""
    from reliability import GIT
    lab = Lab(tmp)
    wt = lab.provision('race')
    sample = wt / 'sample'
    sample.write_text('restored')
    lab.run('git', 'reset', '--hard', cwd=wt, env=lab.guarded(wt))
    ref, = lab.refs()
    oid = lab.git('rev-parse', ref)
    sample.write_text('original edit')
    wrapper = lab.root / 'replace-backup-ref'
    wrapper.write_text('''#!/bin/sh
set -eu
if test "${3:-}" = update-ref && test "${4:-}" = --no-deref; then
    "$REAL" "$@"
    "$REAL" -C "$2" update-ref "$5" "$MOVED_TO" "$6"
    exit 0
fi
exec "$REAL" "$@"
''')
    wrapper.chmod(0o700)
    env = dict(lab.env, AGENTIC_GIT_REAL_GIT=str(wrapper), REAL=GIT, MOVED_TO=oid)
    cmd = [BIN, 'snapshots', 'restore', '--repo', wt, '--apply', '--json']
    data = json.loads(lab.run(*cmd, ref, '--expect-oid', oid, env=env))
    backup = data['pre_restore']
    assert data['oid'] == lab.git('rev-parse', backup['ref']) == oid
    assert sample.read_text() == 'restored'
    assert lab.git('show', backup['oid'] + ':sample') == 'original edit'
    before = lab.git('show-ref'), lab.state_of(wt)
    p = subprocess.run([*cmd, backup['ref'], '--expect-oid', backup['oid']], cwd=wt,
                       env=lab.env, capture_output=True, timeout=20)
    assert p.returncode == 1 and not p.stdout and (lab.git('show-ref'), lab.state_of(wt)) == before


for scenario in [repeat_and_recheck, moved_backup]:
    with TemporaryDirectory() as root:
        scenario(root)
    print(scenario.__name__, 'OK')
