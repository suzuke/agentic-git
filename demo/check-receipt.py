"""An owner can recover by task without receiving a byte from the agent."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import stat
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, GIT, Lab

if not __debug__:
    raise SystemExit('Assertions required')


def check(lab):
    folder = lab.root / '任務 記錄'
    folder.mkdir()
    done = lab.root / 'started'
    commands = ['sh', '-ec', 'touch "$1"', 'child', done]
    protected = lab.state_of(lab.repo)
    before = lab.git('show-ref')

    def launch(path, *cmd, who='alpha', env=None):
        args = [BIN, 'run', '--no-summary', '--branch', who + '/work', '--agent', who,
                '--checkpoint-file', path, '--', *cmd]
        return sp.run(args, cwd=lab.repo, env=env or lab.env, stdin=sp.DEVNULL,
                      capture_output=True, timeout=40)

    def refused(path, env=None):
        result = launch(path, *commands, env=env)
        assert result.returncode == 1 and not result.stdout and not done.exists(), result
        assert b'--checkpoint-file' in result.stderr, result.stderr

    existing = folder / 'previous.json'
    existing.write_bytes(b'never truncate')
    link = folder / 'existing-link'
    link.symlink_to(existing)
    broken = folder / 'broken'
    broken.symlink_to(folder / 'absent')
    alias = folder / 'project'
    alias.symlink_to(lab.repo, target_is_directory=True)
    for path in (existing, link, broken, folder, folder / 'absent/a', str(folder / 'new') + '/',
                 str(folder / 'new') + '/.', lab.repo / 'task',
                 lab.repo / '.git/receipt', alias / 'task'):
        refused(path)
    assert not lab.state.exists() and lab.git('show-ref') == before
    assert not (folder / 'new').exists()
    assert existing.read_bytes() == b'never truncate' and link.is_symlink() and broken.is_symlink()
    assert not (lab.repo / 'task').exists() and not (lab.repo / '.git/receipt').exists()

    first = folder / '1.json'
    read = ['sh', '-ec', 'cat "$1"; echo "$AGENTIC_GIT_CHECKPOINT_REF"; '
            'echo "$AGENTIC_GIT_CHECKPOINT_OID"', 'child', first]
    result = launch(os.path.relpath(first, lab.repo), *read)
    assert result.returncode == 0 and not result.stderr, result.stderr
    contents, ref, oid = result.stdout.decode().splitlines()
    assert first.read_bytes() == (contents + '\n').encode()
    record = json.loads(contents)
    assert record['ref'] == ref and record['oid'] == oid and record['op'] == 'checkpoint'
    assert record['who'] == 'alpha' and record['index_backup'] == 'none'
    if os.name == 'posix':
        assert stat.S_IMODE(first.stat().st_mode) & 0o077 == 0
    wt = Path(record['repo'])
    assert wt == lab.provision('alpha')
    refused(first)
    refused(wt / 'receipt')
    assert lab.refs() == {ref} and not (wt / 'receipt').exists()

    sample = wt / 'sample'
    sample.write_bytes(b'first task')
    second, third = folder / '2.json', folder / '3.json'
    no_exec = launch(second, 'missing-ag-test-command')
    assert no_exec.returncode == 127 and not no_exec.stdout
    sample.write_bytes(b'second task')
    interrupted = launch(third, 'sh', '-ec', 'printf overwritten > sample; kill -TERM $$')
    assert interrupted.returncode == 143 and not interrupted.stdout
    assert sample.read_bytes() == b'overwritten'
    target, recent = [json.loads(p.read_bytes()) for p in (second, third)]
    assert lab.saved_sample(target['oid']) == b'first task'
    assert lab.saved_sample(recent['oid']) == b'second task'
    restore = [BIN, 'snapshots', 'restore', target['ref'], '--expect-oid', target['oid'],
               '--repo', target['repo'], '--json']
    plan = json.loads(lab.run(*restore, '--dry-run', '--with-plan-id'))
    assert plan['paths'] == ['sample'] and plan['repo'] == str(wt)
    out = json.loads(lab.run(*restore, '--apply', '--expect-plan', plan['plan_id']))
    assert lab.saved_sample(out['pre_restore']['oid']) == b'overwritten'
    assert sample.read_bytes() == b'first task'

    # Occupy the destination after preflight but before receipt publication.
    gate = lab.root / 'racing writer'
    gate.write_text('''#!/bin/sh
set -eu
if test "${3:-}" = update-ref && test "${4:-}" = --no-deref; then
    "$REAL" "$@"
    ln -s "$EXISTING" "$RECEIPT"
    exit 0
fi
exec "$REAL" "$@"
''')
    gate.chmod(0o700)
    raced = folder / 'race'
    prior = lab.refs()
    refused(raced, dict(lab.env, AGENTIC_GIT_REAL_GIT=str(gate), REAL=GIT,
                        EXISTING=str(existing), RECEIPT=str(raced)))
    saved, = lab.refs() - prior
    assert saved.endswith('-checkpoint') and lab.saved_sample(saved) == b'first task'
    assert raced.is_symlink() and raced.read_bytes() == b'never truncate'

    shared = folder / 'shared.json'
    with ThreadPoolExecutor(2) as pool:
        launches = list(pool.map(lambda who: launch(shared, 'sh', '-ec', 'echo "$AGENTIC_GIT_AGENT"',
                                                who=who), ['alpha', 'beta']))
    assert sorted(p.returncode for p in launches) == [0, 1]
    winner, = [p for p in launches if p.returncode == 0]
    loser, = [p for p in launches if p.returncode != 0]
    assert not loser.stdout and b'--checkpoint-file' in loser.stderr
    row = json.loads(shared.read_bytes())
    assert winner.stdout == (row['who'] + '\n').encode() and not winner.stderr
    assert lab.git('rev-parse', row['ref']) == row['oid']
    assert not list(folder.glob('.agentic-git-*.tmp'))
    assert not done.exists() and lab.state_of(lab.repo) == protected


for fmt in ('sha1', 'sha256'):
    with TemporaryDirectory(prefix='ag receipt ') as tmp:
        check(Lab(tmp, object_format=fmt))
    print(fmt, 'owner receipts, exact recovery after failure, publication races OK')
