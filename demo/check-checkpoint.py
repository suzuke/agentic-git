"""A launch checkpoint survives direct file edits and a nonzero child exit."""
import json
import os
from pathlib import Path
import select
import signal
import subprocess as sp
from tempfile import TemporaryDirectory
import time

from reliability import BIN, GIT, Lab, PREFIX

if not __debug__:
    raise SystemExit('Assertions required')


def exercise(lab, fmt):
    start = [BIN, 'run', '--no-summary', '--agent', 'alpha', '--branch', 'alpha/work']
    stale = dict(lab.env, AGENTIC_GIT_CHECKPOINT_REF='stale', AGENTIC_GIT_CHECKPOINT_OID='old')
    sentinel = lab.root / 'started'
    blocked = ['sh', '-ec', 'touch "$1"', 'child', sentinel]

    def launch(*command, env=stale, checkpoint=True, code=0):
        opts = ['--checkpoint'] if checkpoint else []
        p = sp.run([*start, *opts, '--', *command], cwd=lab.repo, env=env,
                   capture_output=True, stdin=sp.DEVNULL, timeout=30)
        assert p.returncode == code and not sentinel.exists(), (p.returncode, p.stderr)
        if code in (1, 75, 127):
            assert not p.stdout and p.stderr
            return p.stderr
        assert not p.stderr, p.stderr
        return p.stdout

    original = lab.state_of(lab.repo)
    for key, mode in [('AGENTIC_GIT_SNAPSHOTS', '0'), ('AGEND_GIT_SNAPSHOTS', 'off'),
                      ('AGENTIC_GIT_SNAPSHOTS', 'unknown'), ('GIT_DIR', str(lab.repo / '.git')),
                      ('GIT_INDEX_FILE', str(lab.root / 'other-index'))]:
        launch(*blocked, env=dict(stale, **{key: mode}), code=1)
        assert not lab.state.exists() and not lab.refs()
    assert lab.git('branch', '--format=%(refname)') == 'refs/heads/main'

    receipt = r'''printf '%s\n%s\n' "$AGENTIC_GIT_CHECKPOINT_REF" "$AGENTIC_GIT_CHECKPOINT_OID"'''
    first = launch('sh', '-ec', receipt + '\npwd -P').decode().splitlines()
    ref, oid, path = first
    wt = Path(path)
    assert lab.root in wt.parents and lab.refs() == {ref}
    assert ref.startswith(PREFIX + 'alpha/') and ref.endswith('-checkpoint')
    assert len(oid) == (40 if fmt == 'sha1' else 64) and lab.git('rev-parse', ref) == oid
    assert lab.saved_sample(oid) == b'baseline'
    assert lab.git('ls-tree', '--name-only', oid) == 'sample'
    other = lab.provision('beta')
    (other / 'sample').write_bytes(b'peer')
    peer = lab.state_of(other)

    # No opt-in means no capture and no stale inherited handoff.
    before = lab.refs()
    assert launch('sh', '-ec', r'''
test -z "${AGENTIC_GIT_CHECKPOINT_REF+x}"
test -z "${AGENTIC_GIT_CHECKPOINT_OID+x}"
printf '%s' child-only''', checkpoint=False) == b'child-only'
    assert lab.refs() == before
    sample, note = wt / 'sample', wt / 'notes'
    sample.write_bytes(b'staged')
    lab.git('add', 'sample', cwd=wt)
    sample.write_bytes(b'work in progress\n')
    note.write_bytes(b'\0draft')
    prior = lab.state_of(wt)
    paired = dict(stale, AGENTIC_GIT_BACKUP_INDEX='1')

    # A managed shell cannot request launch authority, even via the legacy alias.
    for extra in [dict(AGENTIC_GIT_RUN_WORKTREE=str(wt)), dict(AGEND_INSTANCE_NAME='beta')]:
        launch(*blocked, env=dict(stale, **extra), code=1)
    assert lab.refs() == before and lab.state_of(wt) == prior

    # Fail the publish step in best-effort mode. The explicit save is required.
    gate = lab.root / 'no-ref'
    gate.write_text('''#!/bin/sh
if test "$3" = update-ref && test "$4" = --no-deref; then exit 9; fi
exec "$REAL" "$@"
''')
    gate.chmod(0o700)
    fail = dict(stale, REAL=GIT, AGENTIC_GIT_REAL_GIT=str(gate), AGENTIC_GIT_SNAPSHOTS='1')
    assert b'agent not started' in launch(*blocked, env=fail, code=1)
    assert lab.refs() == before and lab.state_of(wt) == prior and note.read_bytes() == b'\0draft'
    events = map(json.loads, (lab.state / 'fleet_events.jsonl').read_text().splitlines())
    assert any(e['event'] == 'deny' and e['subcommand'] == 'run --checkpoint'
               and e['agent'] == 'alpha' and e['target_branch'] == 'alpha/work' for e in events)

    # This child never uses git. Recover after a crash with a brand new process.
    edit = receipt + '\nprintf changed >sample\nrm notes\nexit 17'
    ref, oid = launch('sh', '-ec', edit, env=paired, code=17).decode().splitlines()
    assert lab.refs() - before == {ref} and lab.git('rev-parse', ref) == oid
    assert not note.exists() and sample.read_bytes() == b'changed'
    assert lab.git('show', oid + '^2:sample') == 'staged'
    rows = json.loads(lab.run(BIN, 'snapshots', 'list', '--repo', wt, '--json'))
    row, = [r for r in rows if r['ref'] == ref]
    assert row['worktree'] == 'current' and row['op'] == 'checkpoint' and row['who'] == 'alpha'
    assert row['oid'] == oid and row['index_backup'] == 'present'
    restore = [BIN, 'snapshots', 'restore', ref, '--expect-oid', oid, '--repo', wt, '--json']
    plan = json.loads(lab.run(*restore, '--dry-run', '--with-plan-id'))
    assert set(plan['paths']) == {'sample', 'notes'}
    out = json.loads(lab.run(*restore, '--apply', '--expect-plan', plan['plan_id']))
    assert lab.saved_sample(out['pre_restore']['oid']) == b'changed'
    assert lab.state_of(wt) == prior and note.read_bytes() == b'\0draft'

    # An interrupted or missing command must leave a usable checkpoint behind.
    for command, code in [(['sh', '-c', 'kill -TERM $$'], 143), (['missing-ag-child'], 127)]:
        before = lab.refs()
        launch(*command, code=code)
        new, = lab.refs() - before
        assert new.endswith('-checkpoint') and lab.saved_sample(new) == prior[-1]
    before = lab.refs()
    with sp.Popen([*start, '--', 'sh', '-ec', 'echo ready; read -r reply'], cwd=lab.repo,
                  env=lab.env, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE) as owner:
        try:
            assert select.select([owner.stdout], [], [], 25)[0], 'session did not start'
            assert owner.stdout.readline() == b'ready\n'
            launch(*blocked, code=75)
            assert lab.refs() == before
        finally:
            owner.communicate(input=b'quit\n', timeout=15)
        assert owner.returncode == 0
    assert lab.state_of(wt) == prior and note.read_bytes() == b'\0draft'
    assert lab.state_of(lab.repo) == original and lab.state_of(other) == peer


def interruption(lab, launch):
    wt = lab.provision('alpha')
    (wt / 'sample').write_bytes(b'pending')
    private = Path(lab.git('rev-parse', '--absolute-git-dir', cwd=wt))
    lock = private / 'index.lock'
    record, started = lab.root / 'task.json', lab.root / 'started'
    if launch:
        cwd, env = lab.repo, lab.env
        cmd = [BIN, 'run', '--no-summary', '--agent', 'alpha', '--branch', 'alpha/work',
               '--checkpoint-file', record, '--', 'sh', '-ec', 'touch "$1"', 'task', started]
    else:
        cwd, env = wt, lab.guarded(wt)
        cmd = [BIN, 'snapshots', 'save', '--json']

    gate = lab.root / 'during-capture'
    gate.write_text('''#!/bin/sh
set -e
if test "$3" = commit-tree; then
    case "$ACTION" in
        stop) touch "$HOME/paused"; sleep 30 ;;
        lock) set -C; printf other >"$LOCK" ;;
        stage) "$REAL" -C "$2" add -- sample ;;
        switch) "$REAL" -C "$2" symbolic-ref HEAD refs/heads/other ;;
    esac
fi
exec "$REAL" "$@"
''')
    gate.chmod(0o700)
    lab.git('branch', 'other')
    guarded = dict(env, REAL=GIT, LOCK=str(lock), AGENTIC_GIT_REAL_GIT=str(gate),
                   AGENTIC_GIT_SNAPSHOTS='1')
    prior = lab.state_of(wt)
    original = lab.state_of(lab.repo)
    index = (private / 'index').read_bytes()
    before = lab.refs()

    # Kill just this fixture's process group, before the ref is published.
    proc = sp.Popen(cmd, cwd=cwd, env=dict(guarded, ACTION='stop'), start_new_session=True,
                    stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE)
    try:
        paused = lab.root / 'paused'
        deadline = time.monotonic() + 20
        while not paused.exists() and proc.poll() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        assert paused.exists() and proc.poll() is None
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
        stdout, _ = proc.communicate(timeout=10)
    assert proc.returncode == -signal.SIGKILL and not stdout
    assert not lock.exists() and not record.exists() and not started.exists()
    assert lab.refs() == before and lab.state_of(wt) == prior
    assert (private / 'index').read_bytes() == index

    # A fresh process can retry immediately, without deleting any Git lock.
    result = lab.run(*cmd, cwd=cwd, env=env)
    saved = json.loads(record.read_bytes() if launch else result)
    assert started.exists() == launch and lab.refs() - before == {saved['ref']}
    assert lab.saved_sample(saved['oid']) == b'pending'
    if launch:
        record.unlink()
        started.unlink()
    before = lab.refs()
    for action in ('lock', 'switch', 'stage'):
        p = sp.run(cmd, cwd=cwd, env=dict(guarded, ACTION=action),
                   capture_output=True, stdin=sp.DEVNULL, timeout=30)
        assert p.returncode == 1 and not p.stdout, (action, p.returncode, p.stderr)
        assert lab.refs() == before and not record.exists() and not started.exists()
        assert lab.state_of(lab.repo) == original
        if action == 'lock':
            assert b'index.lock' in p.stderr and lock.read_bytes() == b'other'
            lock.unlink()  # Only the lock this fixture just created.
        elif action == 'switch':
            assert lab.git('branch', '--show-current', cwd=wt) == 'other'
            lab.git('symbolic-ref', 'HEAD', 'refs/heads/alpha/work', cwd=wt)
        else:
            assert lab.git('show', ':sample', cwd=wt) == 'pending'
        if action != 'stage':
            assert lab.state_of(wt) == prior and (private / 'index').read_bytes() == index
        else:
            assert lab.state_of(wt)[2:] == prior[2:]
        assert not lock.exists()


for fmt in ('sha1', 'sha256'):
    with TemporaryDirectory(prefix='ag launch ') as tmp:
        exercise(Lab(tmp, object_format=fmt), fmt)
    for launch in (False, True):
        with TemporaryDirectory(prefix='ag interrupted ') as tmp:
            interruption(Lab(tmp, object_format=fmt), launch)
    print(fmt, 'checkpoint isolation, interruption, pinned recovery and failures OK')
