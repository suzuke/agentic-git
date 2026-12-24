"""Pin the snapshot returned by list --json in disposable SHA-1 and SHA-256 repos."""
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from reliability import BIN, Lab

if not __debug__:
    raise SystemExit('Assertions required')


def check(lab, width):
    wt = lab.provision('alpha')
    other = lab.provision('beta')
    guarded = dict(lab.guarded(wt), AGENTIC_GIT_BACKUP_INDEX='1')
    sample = wt / 'sample'
    private = Path(lab.git('rev-parse', '--absolute-git-dir', cwd=wt))
    index = private / 'index'

    def snapshot(version):
        before = lab.refs()
        sample.write_text(version + ' staged')
        lab.git('add', 'sample', cwd=wt)
        sample.write_text(version + ' working')
        lab.run('git', 'reset', '--hard', cwd=wt, env=guarded)
        ref, = lab.refs() - before
        rows = json.loads(lab.run(BIN, 'snapshots', 'list', '--json', '--repo', wt))
        row, = [r for r in rows if r['ref'] == ref]
        assert row['worktree'] == 'current' and row['index_backup'] == 'present'
        assert len(row['oid']) == width
        return ref, row['oid']

    ref, oid = snapshot('first')
    second, new_oid = snapshot('second')
    cmd = [BIN, 'snapshots', 'restore', '--repo', wt]
    pin = [ref, '--expect-oid', oid]

    def state():
        files = [(p.name, p.read_bytes()) for p in sorted(wt.iterdir()) if p.is_file()]
        return lab.git('show-ref'), index.read_bytes(), index.stat().st_mtime_ns, files

    def readonly(args, code, message, repo=wt):
        before = state()
        p = subprocess.run([BIN, 'snapshots', 'restore', '--repo', repo, *args],
                           cwd=repo, env=lab.env, text=True, capture_output=True, timeout=20)
        assert p.returncode == code, (args, p.stderr, p.stdout)
        assert message in (p.stderr if code else p.stdout), (args, p.stderr, p.stdout)
        assert before == state() and not (private / 'index.lock').exists(), args
        if code:
            assert not p.stdout, p.stdout

    untouched = [lab.state_of(w) for w in (other, lab.repo)]
    sample.write_text('do not overwrite')
    (wt / 'untracked').write_bytes(b'\x00local')
    # Neither automatic selection nor invalid arguments can fall through to a write.
    readonly(['--expect-oid', oid, '--yes'], 2, 'explicit snapshot ref')
    readonly([ref, '--expect-oid', oid[:12]], 2, 'full nonzero')
    readonly([*pin, '--expect-oid', new_oid], 2, 'only once')
    readonly(pin, 1, 'no matching worktree', repo=other)
    readonly([ref, '--expect-oid', new_oid], 1, 'OID mismatch')
    readonly([*pin, '--dry-run'], 0, oid)
    # A ref moved to another valid snapshot of this same checkout.
    lab.git('update-ref', ref, new_oid, oid)
    for mode in ([], ['--staged'], ['--index-only']):
        for extra in ([], ['--dry-run']):
            readonly([*pin, *mode, *extra], 1, 'OID mismatch')
    if width == 64:
        readonly([ref, '--expect-oid', new_oid[:40]], 1, 'OID mismatch')
    readonly([ref, '--dry-run'], 0, new_oid)
    lab.git('update-ref', '-d', ref, new_oid)
    readonly(pin, 1, 'no such snapshot')
    lab.git('update-ref', ref, oid, '')

    # Even if Git is configured to replace a commit, use the reviewed object.
    lab.git('replace', ref, second)
    for mode in ([], ['--staged'], ['--index-only']):
        readonly([*pin, *mode, '--dry-run'], 0, 'sample')
    lab.run(*cmd, '--expect-oid', oid.upper(), ref)
    assert sample.read_text() == 'first working'
    assert lab.git('show', ':sample', cwd=wt) == 'baseline'
    lab.run(*cmd, *pin, '--index-only')
    assert lab.git('show', ':sample', cwd=wt) == 'first staged'
    assert sample.read_text() == 'first working'
    lab.git('reset', '--hard', cwd=wt)
    lab.run(*cmd, *pin, '--staged')
    assert sample.read_text() == 'first working'
    assert lab.git('show', ':sample', cwd=wt) == 'first working'
    assert (wt / 'untracked').read_bytes() == b'\x00local'
    assert untouched == [lab.state_of(w) for w in (other, lab.repo)]
    print(f'{width}-digit OIDs verified for all modes, stale refs, replacement and isolation')


for fmt, size in [('sha1', 40), ('sha256', 64)]:
    with TemporaryDirectory() as tmp:
        check(Lab(tmp, object_format=fmt), size)
