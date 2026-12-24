"""Read-only snapshot inventory against real disposable worktrees."""
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from reliability import BIN, Lab, PREFIX

if not __debug__:
    raise SystemExit('Assertions required')

with TemporaryDirectory() as tmp:
    lab = Lab(tmp)
    alpha, beta = (lab.provision(name) for name in ('alpha', 'beta'))
    roots = [alpha, beta, lab.repo]
    private = {w: Path(lab.git('rev-parse', '--absolute-git-dir', cwd=w)) for w in roots}
    listing = [BIN, 'snapshots', 'list']

    def state():
        files = [d / name for d in private.values()
                 for name in ('index', 'agentic-git-worktree-id')]
        return (lab.git('show-ref'), [(p.stat().st_mtime_ns, p.read_bytes())
                                      if p.exists() else None for p in files])

    def inventory(wt):
        before = state()
        raw = lab.run(*listing, '--json', '--repo', wt)
        assert raw == lab.run(*listing, '--repo', wt, '--json')
        assert state() == before
        rows = json.loads(raw)
        assert isinstance(rows, list)
        indexed = {row['ref']: row for row in rows}
        assert len(indexed) == len(rows) and set(indexed) == lab.refs()
        return indexed

    assert inventory(alpha) == {}
    assert lab.run(*listing, '--repo', alpha) == '(no snapshots)'
    assert not (private[alpha] / 'agentic-git-worktree-id').exists()

    def snapshot(wt, paired):
        before = lab.refs()
        (wt / 'sample').write_text('staged')
        lab.git('add', 'sample', cwd=wt)
        (wt / 'sample').write_text('working')
        lab.run('git', 'reset', '--hard', cwd=wt,
                env=dict(lab.guarded(wt), AGENTIC_GIT_BACKUP_INDEX=str(int(paired))))
        ref, = lab.refs() - before
        return ref

    a = snapshot(alpha, True)
    b = snapshot(beta, False)
    head = lab.git('rev-parse', 'HEAD')
    identity = (private[alpha] / 'agentic-git-worktree-id').read_text()
    trailer = 'Agentic-Worktree: ' + identity

    def fixture(name, message, *parents):
        ref = PREFIX + 'alpha/20260101T000000Z-0-' + name
        args = [item for oid in parents for item in ('-p', oid)]
        oid = lab.git('commit-tree', 'HEAD^{tree}', *args, '-m', message)
        lab.git('update-ref', ref, oid)
        return ref

    legacy = fixture('old', '舊版 "snapshot"\titem', head)
    broken = fixture('broken', 'snapshot\n\nAgentic-Worktree: bad', head)
    fake = fixture('merge', 'snapshot\n\n' + trailer, head, b)
    wrong_base = fixture('wrong', 'snapshot\n\n' + trailer, b, a + '^2')
    extra = fixture('extra', 'snapshot\n\n' + trailer, head, a + '^2', b)
    # Rename the branch without changing worktree identity.
    lab.git('branch', '-m', 'renamed', cwd=alpha)
    rows = inventory(alpha)
    assert rows[a]['worktree'] == 'current' and rows[a]['index_backup'] == 'present'
    assert rows[a]['base'] == head and rows[a]['oid'] == lab.git('rev-parse', a)
    assert rows[b]['worktree'] == 'foreign' and rows[b]['index_backup'] == 'none'
    assert rows[legacy]['worktree'] == 'legacy' and rows[legacy]['subject'] == '舊版 "snapshot"\titem'
    assert rows[broken]['worktree'] == 'invalid'
    assert rows[fake]['index_backup'] == rows[wrong_base]['index_backup'] == 'invalid'
    assert rows[extra]['index_backup'] == 'invalid'
    other = inventory(beta)
    assert other[a]['worktree'] == 'foreign' and other[b]['worktree'] == 'current'
    assert other[a]['index_backup'] == 'present'
    assert inventory(lab.repo)[a]['worktree'] == 'foreign'
    assert not (private[lab.repo] / 'agentic-git-worktree-id').exists()
    assert lab.run(*listing, '--repo', alpha).splitlines()[0].split() == [
        'REF', 'WHEN', 'OP', 'WHO', 'SUBJECT']
    for wt, ref in [(beta, a), (alpha, legacy), (alpha, fake), (alpha, wrong_base), (alpha, extra)]:
        before = state()
        p = subprocess.run([BIN, 'snapshots', 'restore', ref, '--index-only', '--repo', wt],
                           cwd=wt, env=lab.env, text=True, capture_output=True, timeout=20)
        assert p.returncode and state() == before, p.stderr
    print('inventory verified: origin, index metadata, text compatibility and read-only queries')
