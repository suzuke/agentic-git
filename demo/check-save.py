"""An agent pins a checkpoint before a tool edits files without invoking Git."""
import json
from pathlib import Path
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, GIT, Lab, PREFIX

if not __debug__:
    raise SystemExit('Assertions required')


def exercise(lab, fmt):
    wt, other = (lab.provision(who) for who in ('alpha', 'beta'))
    env = lab.guarded(wt)
    sample, extra = wt / 'sample', wt / '子目錄' / 'draft [x]'
    extra.parent.mkdir()
    peer = wt / 'peer'
    peer.symlink_to(other, target_is_directory=True)
    save = [BIN, 'snapshots', 'save']
    frozen = [lab.state_of(d) for d in (lab.repo, other)]

    def private(path):
        return Path(lab.git('rev-parse', '--absolute-git-dir', cwd=path))

    def state():
        return (lab.git('show-ref'), lab.state_of(wt), index.read_bytes(),
                [lab.state_of(d) for d in (lab.repo, other)])

    index = private(wt) / 'index'
    identity = 'agentic-git-worktree-id'
    identities = [private(d) / identity for d in (lab.repo, other, wt)]
    before = state()

    def refuse(cmd, caller=env, code=1):
        p = sp.run(cmd, env=caller, cwd=wt, capture_output=True, stdin=sp.DEVNULL, timeout=20)
        assert p.returncode == code and not p.stdout and p.stderr, (cmd, p)

    for args in (['--json', '--json'], ['--repo', '--json'], ['--repo', ''],
                 ['--repo', '.', '--repo', other], ['--dry-run'], ['--message', 'x']):
        refuse([*save, *args], code=2)
    for mode in ('off', '0', '', 'bogus'):
        refuse(save, dict(env, AGENTIC_GIT_SNAPSHOTS=mode))
    refuse(save, dict(lab.env, AGEND_GIT_SNAPSHOTS='off'))
    refuse(save, dict(lab.env, GIT_INDEX_FILE=str(index)))
    for dest in (lab.repo, other, peer):
        refuse([*save, '--repo', dest, '--json'])
    refuse(save, dict(env, GIT_DIR=str(private(other))))
    refuse(save, dict(env, AGENTIC_GIT_RUN_WORKTREE=str(other)))
    signature = lab.state / 'runtime/alpha/binding.json.sig'
    sig = signature.read_bytes()
    signature.unlink()
    refuse(save)
    signature.write_bytes(sig)
    assert state() == before and not any(path.exists() for path in identities)
    events = map(json.loads, (lab.state / 'fleet_events.jsonl').read_text().splitlines())
    denies = [e for e in events if e['event'] == 'deny']
    assert len(denies) == 6 and all(e['subcommand'] == 'snapshots save' for e in denies)

    peer.unlink()
    clean = json.loads(lab.run(*save, '--json', cwd=extra.parent, env=env))
    assert clean['repo'] == str(wt) and clean['index_backup'] == 'none'
    assert lab.saved_sample(clean['oid']) == b'baseline'
    assert clean['ref'].startswith(PREFIX + 'alpha/') and clean['ref'].endswith('-save')
    assert len(clean['oid']) == (40 if fmt == 'sha1' else 64)
    assert state()[1:] == before[1:] and lab.refs() == {clean['ref']}

    sample.write_text('staged')
    lab.git('add', 'sample', cwd=wt)
    sample.write_bytes(b'work in progress\n')
    extra.write_bytes(b'\0untracked')
    (wt / '.gitignore').write_text('*.private\n')
    (wt / 'secret.private').write_text('excluded')
    before = state()
    paired = dict(env, AGENTIC_GIT_BACKUP_INDEX='1')
    receipt = json.loads(lab.run(*save, '--repo', extra.parent, '--json', cwd=wt, env=paired))
    ref, oid = receipt['ref'], receipt['oid']
    assert state()[1:] == before[1:] and lab.refs() == {clean['ref'], ref}
    assert receipt == dict(ref=ref, oid=oid, who='alpha', op='save', repo=str(wt), index_backup='present')
    assert lab.saved_sample(oid) == b'work in progress\n'
    assert lab.git('show', oid + '^2:sample') == 'staged'
    assert lab.git('ls-tree', '--name-only', oid, '--', '.agend-managed', 'secret.private') == ''
    rows = json.loads(lab.run(BIN, 'snapshots', 'list', '--json', cwd=wt, env=env))
    row, = [r for r in rows if r['ref'] == ref]
    assert row['worktree'] == 'current'
    assert all(row[k] == v for k, v in receipt.items() if k != 'repo')

    # A second save may now be "latest". Only the receipt identifies our edit.
    sample.write_text('tool overwrite')
    extra.unlink()
    later = wt / 'newer'
    later.write_text('keep me')
    human = lab.run(*save, cwd=wt, env=dict(env, AGENTIC_GIT_LANG='zh_TW'))
    assert human.startswith('已儲存 ' + PREFIX) and len(human.splitlines()) == 1
    assert len(lab.refs()) == 3
    cmd = [BIN, 'snapshots', 'restore', ref, '--expect-oid', oid, '--json']
    plan = json.loads(lab.run(*cmd, '--dry-run', '--with-plan-id', cwd=wt, env=env))
    assert set(plan['paths']) == {'sample', '子目錄/draft [x]'}
    result = json.loads(lab.run(*cmd, '--apply', '--expect-plan', plan['plan_id'], cwd=wt, env=env))
    assert result['oid'] == oid and lab.saved_sample(result['pre_restore']['oid']) == b'tool overwrite'
    assert sample.read_bytes() == b'work in progress\n' and extra.read_bytes() == b'\0untracked'
    assert later.read_text() == 'keep me' and state()[1:] == before[1:]
    assert [lab.state_of(d) for d in (lab.repo, other)] == frozen
    assert not any(p.exists() for p in identities[:2])

    # Force a failure and a concurrent change at the update-ref boundary.
    gate = lab.root / 'publish'
    gate.write_text('''#!/bin/sh
set -eu
if test "$3" = update-ref && test "$4" = --no-deref; then
    test "$MOVE" = 1 || exit 9
    "$REAL" "$@"
    "$REAL" -C "$2" update-ref "$5" HEAD "$6"
    exit 0
fi
exec "$REAL" "$@"
''')
    gate.chmod(0o700)
    caller = dict(env, REAL=GIT, AGENTIC_GIT_REAL_GIT=str(gate), AGENTIC_GIT_SNAPSHOTS='1')
    before = state()
    refuse([*save, '--json'], dict(caller, MOVE='0'))
    assert state() == before
    moved = json.loads(lab.run(*save, '--json', cwd=wt, env=dict(caller, MOVE='1')))
    assert lab.saved_sample(moved['oid']) == sample.read_bytes()
    assert lab.git('rev-parse', moved['ref']) != moved['oid']
    before = state()
    refuse([BIN, 'snapshots', 'restore', moved['ref'], '--expect-oid', moved['oid'], '--apply', '--json'])
    assert state() == before

    operator = json.loads(lab.run(*save, '--json', '--repo', wt))
    assert operator['who'] == 'noagent' and operator['repo'] == str(wt)
    assert lab.saved_sample(operator['oid']) == sample.read_bytes()


for fmt in ('sha1', 'sha256'):
    with TemporaryDirectory(prefix='ag save ') as tmp:
        exercise(Lab(tmp, object_format=fmt), fmt)
    print(fmt, 'manual save, isolation, pinned recovery and ref races OK')
