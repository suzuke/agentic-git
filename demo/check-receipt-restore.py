"""Read a task receipt as a pinned version. The destination is always independent."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import signal
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, GIT, Lab

if not __debug__:
    raise SystemExit('Assertions required')


def restore(lab, cwd, file, *args, env=None, code=0):
    p = sp.run([BIN, 'snapshots', 'restore', '--receipt', file, '--json', *args],
               cwd=cwd, env=env or lab.env, capture_output=True, stdin=sp.DEVNULL, timeout=30)
    assert p.returncode == code, (p.returncode, args, p.stderr[:180])
    if code:
        assert p.stderr and not p.stdout and b'private-content' not in p.stderr
        if code == 1:
            assert len(p.stderr) < 512
        return p.stderr
    assert not p.stderr, p.stderr
    return json.loads(p.stdout)


def state(lab, wt):
    private = Path(lab.git('rev-parse', '--absolute-git-dir', cwd=wt))
    assert not (private / 'index.lock').exists()
    return lab.state_of(wt), (private / 'index').read_bytes(), lab.git('symbolic-ref', 'HEAD', cwd=wt)


def manual(lab):
    wt, beta = (lab.provision(who) for who in ('alpha', 'beta'))
    env = dict(lab.guarded(wt), AGENTIC_GIT_BACKUP_INDEX='1')
    sample = wt / 'sample'
    sample.write_text('staged')
    lab.git('add', 'sample', cwd=wt)
    sample.write_text('worktree')
    record = lab.root / '任務 檔.json'
    original = lab.run(BIN, 'snapshots', 'save', '--json', cwd=wt, env=env)
    task = json.loads(original)
    assert task['index_backup'] == 'present' and task['op'] == 'save'
    record.write_text(json.dumps(task, indent=2) + '\n')
    lab.git('reset', '--mixed', '-q', 'HEAD', cwd=wt)
    sample.write_text('after')
    sub = wt / 'subdir'
    sub.mkdir()

    def preview(*flags):
        plan = restore(lab, sub, record, '--dry-run', *flags, env=env)
        pinned = lab.run(BIN, 'snapshots', 'restore', task['ref'], '--expect-oid', task['oid'],
                         '--dry-run', '--with-plan-id', '--json', '--repo', wt, *flags)
        assert plan == json.loads(pinned) and plan['paths'] == ['sample']
        return plan

    fixed = state(lab, wt), state(lab, beta), state(lab, lab.repo), lab.refs()
    work, staged, index = (preview(*flags) for flags in ([], ['--staged'], ['--index-only']))
    assert len({r['plan_id'] for r in (work, staged, index)}) == 3
    apply = ['--apply', '--expect-plan', work['plan_id']]
    assert restore(lab, lab.repo, record, '--repo', wt, '--dry-run') == work
    restore(lab, wt, record, '--apply', env=env, code=2)
    restore(lab, wt, record, *apply, '--staged', env=env, code=1)
    restore(lab, beta, record, *apply, code=1)
    restore(lab, wt, record, *apply, '--repo', beta, env=env, code=1)
    restore(lab, wt, record, '--yes', '--dry-run', env=env, code=2)

    bad = lab.root / 'bad'
    for patch in [
            {'who': 'beta'}, {'repo': str(beta)}, {'op': 'checkpoint'}, {'unexpected': True},
            {'index_backup': 'none'}, {'ref': 'HEAD'}, {'oid': task['oid'][:7]},
            {'oid': 'a' * len(task['oid'])}, {'oid': None}, {'ref': task['ref'] + '\nprivate-content'},
            {'repo': {'bytes_hex': os.fsencode(wt).hex()}}, {'ref': ''},
            {'ref': task['ref'] + 'private-content' * 500}]:
        bad.write_text(json.dumps({**task, **patch}))
        restore(lab, wt, bad, *apply, env=env, code=1)
    for data in [b'', b'\xff', b'[]', b'{"private-content":', original.encode() * 2,
                 b'{"who":"private-content",' + original.encode()[1:],
                 b' ' * 65536 + original.encode()]:
        bad.write_bytes(data)
        restore(lab, wt, bad, *apply, env=env, code=1)
    bad.unlink()
    restore(lab, wt, bad, *apply, env=env, code=1)
    restore(lab, wt, sub, *apply, env=env, code=1)
    bad.symlink_to(record)
    restore(lab, wt, bad, *apply, env=env, code=1)
    bad.unlink()
    if hasattr(os, 'mkfifo'):
        os.mkfifo(bad)
        restore(lab, wt, bad, *apply, env=env, code=1)

    # Move the precise ref after review. Never take the latest in its place.
    moved = lab.git('rev-parse', 'HEAD', cwd=wt)
    lab.git('update-ref', task['ref'], moved, task['oid'])
    restore(lab, wt, record, *apply, env=env, code=1)
    assert lab.git('rev-parse', task['ref']) == moved
    lab.git('update-ref', task['ref'], task['oid'], moved)
    assert fixed == (state(lab, wt), state(lab, beta), state(lab, lab.repo), lab.refs())

    result = restore(lab, wt, record, '--index-only', '--apply',
                     '--expect-plan', index['plan_id'], env=env)
    assert result['mode'] == 'index-only' and sample.read_text() == 'after'
    assert lab.git('show', ':sample', cwd=wt) == 'staged'
    restore(lab, wt, record, '--staged', '--apply', '--expect-plan', staged['plan_id'], env=env, code=1)
    assert b'refusing to overwrite staged' in restore(
        lab, wt, record, '--staged', '--dry-run', env=env, code=1)
    assert lab.git('show', ':sample', cwd=wt) == 'staged' and sample.read_text() == 'after'
    lab.git('reset', '--mixed', '-q', 'HEAD', cwd=wt)
    current = preview('--staged')
    result = restore(lab, wt, record, '--staged', '--apply',
                     '--expect-plan', current['plan_id'], env=env)
    assert result['mode'] == 'staged' and lab.saved_sample(result['pre_restore']['oid']) == b'after'
    assert sample.read_text() == lab.git('show', ':sample', cwd=wt) == 'worktree'
    assert (state(lab, beta), state(lab, lab.repo)) == fixed[1:3]


def delayed_recovery(lab):
    """Interrupt Alpha while Beta holds its lease, then recover the earlier task."""
    alpha, beta = (lab.provision(who) for who in ('alpha', 'beta'))
    original = state(lab, lab.repo)
    for who, wt in [('alpha', alpha), ('beta', beta)]:
        (wt / 'sample').write_text(who + ' draft')
        (wt / 'note 📝').write_bytes(who.encode() + b'\0note\n')
    first = state(lab, alpha)
    record, peer, latest = (lab.root / name for name in ('a.json', 'b.json', 'next.json'))

    def launch(who, path, script):
        return [BIN, 'run', '--no-summary', '--agent', who, '--branch', who + '/work',
                '--checkpoint-file', path, '--', 'sh', '-ec', script]

    @contextmanager
    def task(who, path):
        cmd = launch(who, path, '''printf '%s running' "$AGENTIC_GIT_AGENT" >sample
rm "note 📝"
echo ready
read -r reply
test "$reply" = finish
printf '%s done' "$AGENTIC_GIT_AGENT" >after''')
        proc = sp.Popen(cmd, cwd=lab.repo, env=lab.env, stdin=sp.PIPE, stdout=sp.PIPE,
                        stderr=sp.PIPE, start_new_session=True)
        try:
            yield proc
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate(timeout=15)

    with task('beta', peer) as b, task('alpha', record) as a:
        for p in (a, b):
            assert select.select([p.stdout], [], [], 35)[0] and p.stdout.readline() == b'ready\n'
            assert p.poll() is None
        saved = json.loads(record.read_bytes())
        assert saved['op'] == 'checkpoint' and saved['repo'] == str(alpha)
        other = state(lab, beta)
        os.killpg(a.pid, signal.SIGKILL)
        assert a.communicate(timeout=15) == (b'', b'') and a.returncode == -signal.SIGKILL
        lab.run(*launch('alpha', latest, 'printf later >sample; printf keep >extra'))
        assert lab.saved_sample(json.loads(latest.read_bytes())['oid']) == b'alpha running'
        before = state(lab, alpha), lab.refs()
        assert len(before[1]) == 3
        env = lab.guarded(alpha)
        plan = restore(lab, alpha, record, '--dry-run', env=env)
        assert set(plan['paths']) == {'sample', 'note 📝'} and plan['ref'] == saved['ref']
        apply = ['--apply', '--expect-plan', plan['plan_id']]
        for wrong in (peer, latest):
            restore(lab, alpha, wrong, *apply, env=env, code=1)
        assert before == (state(lab, alpha), lab.refs())
        (alpha / 'sample').write_text('final')
        assert b'plan changed' in restore(lab, alpha, record, *apply, env=env, code=1)
        assert (alpha / 'sample').read_text() == 'final' and lab.refs() == before[1]
        fresh = restore(lab, alpha, record, '--dry-run', env=env)
        assert fresh['plan_id'] != plan['plan_id']
        result = restore(lab, alpha, record, '--apply', '--expect-plan', fresh['plan_id'], env=env)
        assert result['oid'] == saved['oid'] and result['ref'] == saved['ref']
        assert lab.saved_sample(result['pre_restore']['oid']) == b'final'
        assert state(lab, alpha) == first and (alpha / 'extra').read_text() == 'keep'
        assert (alpha / 'note 📝').read_bytes() == b'alpha\0note\n'
        assert state(lab, beta) == other and not (beta / 'note 📝').exists() and b.poll() is None
        assert b.communicate(input=b'finish\n', timeout=20) == (b'', b'') and b.returncode == 0
    assert state(lab, beta) == other and (beta / 'after').read_text() == 'beta done'
    assert state(lab, lab.repo) == original and len(lab.refs()) == 4


def late_change(lab):
    """A replaced receipt during the safety backup must stop the write."""
    wt = lab.provision('alpha')
    file = lab.root / 'owner.json'
    sample = wt / 'sample'
    file.write_text(lab.run(BIN, 'snapshots', 'save', '--json', cwd=wt))
    sample.write_text('keep draft')
    plan = restore(lab, wt, file, '--dry-run')
    before = state(lab, wt), lab.refs()
    gate = lab.root / 'replace-receipt'
    gate.write_text('''#!/bin/sh
if test "$3" = commit-tree; then printf '{}' >"$HOME/owner.json"; fi
exec "$REAL" "$@"
''')
    gate.chmod(0o700)
    env = dict(lab.env, AGENTIC_GIT_REAL_GIT=str(gate), REAL=GIT)
    error = restore(lab, wt, file, '--apply', '--expect-plan', plan['plan_id'], env=env, code=1)
    assert b'receipt' in error and file.read_text() == '{}' and state(lab, wt) == before[0]
    backup, = lab.refs() - before[1]
    assert lab.saved_sample(backup) == b'keep draft'


for fmt in ('sha1', 'sha256'):
    for check in (manual, delayed_recovery, late_change):
        with TemporaryDirectory(prefix='ag 版本 ') as tmp:
            check(Lab(tmp, object_format=fmt))
            print(fmt, check.__name__, 'OK')
