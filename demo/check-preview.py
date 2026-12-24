"""Prove JSON restore plans are read-only and usable for pinned execution."""
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from reliability import BIN, GIT, Lab, PREFIX

if not __debug__:
    raise SystemExit('Assertions required')

with TemporaryDirectory() as tmp:
    lab = Lab(tmp)
    wt = lab.provision('plan')
    other = lab.provision('other')
    private = Path(lab.git('rev-parse', '--absolute-git-dir', cwd=wt))
    identity = private / 'agentic-git-worktree-id'
    guarded = dict(lab.guarded(wt), AGENTIC_GIT_BACKUP_INDEX='1')
    sample = wt / 'sample'
    odd = '路徑\n"quoted"\t.txt'
    staged = 'only in index'
    sample.write_text('staged')
    (wt / staged).write_text('index')
    lab.git('add', '--', 'sample', staged, cwd=wt)
    (wt / staged).unlink()
    sample.write_text('working')
    (wt / odd).write_bytes(b'\x00first')
    lab.run('git', 'reset', '--hard', cwd=wt, env=guarded)
    (wt / odd).unlink()
    ref, = lab.refs()
    oid = lab.git('rev-parse', ref)
    restore = [BIN, 'snapshots', 'restore']
    pin = [ref, '--expect-oid', oid]
    preview = ['--json', '--dry-run']
    roots = [lab.repo, wt, other]
    admin = [Path(lab.git('rev-parse', '--absolute-git-dir', cwd=w)) for w in roots]

    def state():
        files = [p for w in roots for p in w.iterdir() if p.is_file()]
        files += [d / name for d in admin for name in ('index', 'agentic-git-worktree-id', 'index.lock')]
        return lab.git('show-ref'), {p: (p.read_bytes(), p.stat().st_mtime_ns)
                                      if p.exists() else None for p in files}

    def readonly(*args, repo=wt, code=0):
        before = state()
        p = subprocess.run([*restore, '--repo', repo, *args], cwd=repo,
                           env=lab.env, text=True, capture_output=True, timeout=20)
        assert p.returncode == code and state() == before, (args, p.stdout, p.stderr)
        if code:
            assert not p.stdout and p.stderr, p
        return p.stdout

    subdir = wt / 'subdir'
    subdir.mkdir()
    for mode, args, expected in (
        ('worktree', [], ['sample', odd]),
        ('staged', ['--staged'], ['sample', odd]),
        ('index-only', ['--index-only'], ['sample', staged]),
    ):
        readonly(*pin, *args, '--json', code=2)
        readonly(*pin, *args, *preview, repo=other, code=1)
        readonly(ref, '--expect-oid', '1' * len(oid), *args, *preview, code=1)
        out = readonly(*pin, *args, '--dry-run')
        assert out.startswith('Preview index only' if mode == 'index-only' else 'Preview ' + ref)
        plan = json.loads(readonly(*preview, *args, *pin, repo=subdir))
        assert plan['dry_run'] is True and plan['mode'] == mode, plan
        assert plan['repo'] == str(wt) and (plan['ref'], plan['oid']) == (ref, oid)
        assert plan['path_count'] == len(expected) and sorted(plan['paths']) == sorted(expected), plan

    # Apply exactly the worktree version returned by the automatic preview.
    auto = json.loads(readonly('--staged', '--dry-run', '--json'))
    lab.run(*restore, auto['ref'], '--expect-oid', auto['oid'], '--staged', cwd=wt)
    assert sample.read_text() == 'working' and (wt / odd).read_bytes() == b'\x00first'
    assert not (wt / staged).exists()
    empty = json.loads(readonly(*pin, *preview))
    assert empty['path_count'] == 0 and empty['paths'] == []
    readonly(*pin, *preview, '--index-only', code=1)

    # Manufacture non-UTF-8 tree entries directly so even filesystems that
    # cannot create those names can exercise the path encoder.
    blob = lab.git('rev-parse', 'HEAD:sample').encode()
    raw = b''.join(b'100644 blob ' + blob + b'\t' + path + b'\x00'
                   for path in (b'a-\xfe', b'a-\xff', b'sample'))
    tree = subprocess.run([GIT, 'mktree', '-z'], cwd=wt, input=raw, check=True,
                          env=lab.env, capture_output=True).stdout.decode().strip()
    message = 'fixture\n\nAgentic-Worktree: ' + identity.read_text()
    raw_oid = lab.git('commit-tree', tree, '-p', 'HEAD', '-m', message, cwd=wt)
    raw_ref = PREFIX + 'plan/20200101T000000Z-0-reset'
    lab.git('update-ref', raw_ref, raw_oid, '')
    readonly(*preview, code=2)  # ambiguous with no ref or --yes
    raw_plan = json.loads(readonly(raw_ref, '--expect-oid', raw_oid, *preview))
    checked = json.loads(readonly(raw_ref, '--expect-oid', raw_oid, *preview, '--with-plan-id'))
    assert len(checked.pop('plan_id')) == 64 and checked == raw_plan
    encoded = [p['bytes_hex'] for p in raw_plan['paths'] if isinstance(p, dict)]
    assert [bytes.fromhex(v) for v in encoded] == [b'a-\xfe', b'a-\xff'], raw_plan
    print('JSON previews verified: modes, source, destination, no writes and raw path bytes')
