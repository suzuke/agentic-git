"""Exercise guarded pruning with real Git refs in disposable SHA-1 and SHA-256 repos."""
import subprocess
from tempfile import TemporaryDirectory

from reliability import BIN, GIT, Lab, PREFIX

if not __debug__:
    raise SystemExit('Assertions required')


def check(lab, auto):
    wt = lab.provision('alpha')
    sibling = lab.provision('beta')
    same = [lab.state_of(d) for d in (lab.repo, wt, sibling)]
    head = lab.git('rev-parse', 'HEAD')
    old = lab.run(GIT, 'commit-tree', 'HEAD^{tree}', '-m', 'reset snapshot',
                  env=dict(lab.env, GIT_COMMITTER_DATE='2000-01-01T00:00:00Z'))
    stem = PREFIX + 'alpha/20000101T000000Z-'
    expired = stem + '0-reset'
    saved = stem + '7-save'
    checkpoint = stem + '8-checkpoint'
    symbolic = stem + '1-reset'
    fresh = stem + '2-restore'
    moved = stem + '3-cherry-pick'
    changed_type = stem + '4-merge'
    kept = {
        'refs/heads/keep-me': old,
        'refs/agentic-git/state/keep': old,
        'refs/agentic-git/snapshots-misc/keep': old,
        PREFIX + 'alpha/unrelated': old,
        PREFIX + 'alpha/20000231T000000Z-1-reset': old,
        PREFIX + 'alpha/20000101T000000Z-x-reset': old,
        stem + '5-unknown': old,
        stem + '6-reset/sub': old,
        fresh: head,
    }
    for ref, oid in {**kept, expired: old, saved: old, checkpoint: old, moved: old, changed_type: old}.items():
        lab.git('update-ref', ref, oid)
    lab.git('symbolic-ref', symbolic, 'refs/heads/keep-me')
    # A replacement object must not make a current recovery point look expired.
    lab.git('replace', head, old)
    lab.git('pack-refs', '--all')
    cmd = [BIN, 'snapshots', 'prune', '--repo', wt]
    if not auto:
        for flags in [['--older-than', '18446744073709551615d'],
                      ['--older-than', '7d', '--older-than', '0d'],
                      ['--repo', str(lab.repo)]]:
            before = lab.git('show-ref')
            result = subprocess.run([*cmd, *flags], cwd=wt, env=lab.env, capture_output=True, timeout=20)
            assert result.returncode == 2, (flags, result.stdout, result.stderr)
            assert lab.git('show-ref') == before
        for key in ('GIT_DIR', 'GIT_COMMON_DIR', 'GIT_WORK_TREE', 'GIT_OBJECT_DIRECTORY'):
            before = lab.git('show-ref')
            result = subprocess.run(cmd, cwd=wt, env=dict(lab.env, **{key: str(lab.repo / '.git')}),
                                    capture_output=True, timeout=20)
            assert result.returncode and key.encode() in result.stderr, (key, result)
            assert lab.git('show-ref') == before

    # Resolve the race precisely between enumeration and the first deletion.
    gate = lab.root / 'change-refs'
    gate.write_text('''#!/bin/sh
set -eu
if test "${3:-}" = update-ref && test ! -e "$ONCE"; then
    case " $* " in *" -d "*|*" --stdin "*)
        : > "$ONCE"
        "$REAL" -C "$2" update-ref "$MOVED" HEAD
        "$REAL" -C "$2" symbolic-ref "$CHANGED_TYPE" refs/heads/keep-me
        ;;
    esac
fi
exec "$REAL" "$@"
''')
    gate.chmod(0o700)
    once = lab.root / 'once'
    env = dict(lab.guarded(wt) if auto else lab.env, AGENTIC_GIT_REAL_GIT=str(gate),
               REAL=GIT, ONCE=str(once), MOVED=moved, CHANGED_TYPE=changed_type)
    if auto:
        (wt / 'sample').write_text('local edit')
        lab.run('git', 'reset', '--hard', cwd=wt, env=env)
    else:
        result = lab.run(*cmd, env=env)
        assert result.splitlines() == ['pruned ' + expired, 'pruned ' + saved,
                                       'pruned ' + checkpoint, '3 snapshot ref(s) pruned'], result
    assert once.exists(), 'race injection did not run'
    assert not {expired, saved, checkpoint}.intersection(lab.refs())
    assert lab.git('rev-parse', moved) == head
    for ref, oid in kept.items():
        assert lab.git('rev-parse', ref) == oid, ref
    for ref in (symbolic, changed_type):
        assert lab.git('symbolic-ref', ref) == 'refs/heads/keep-me'
    assert [lab.state_of(d) for d in (lab.repo, wt, sibling)] == same
    if auto:
        new, = lab.refs() - set(kept) - {symbolic, changed_type, moved}
        assert lab.git('show', new + ':sample') == 'local edit'
    else:
        assert lab.run(*cmd) == '0 snapshot ref(s) pruned'


for fmt in ['sha1', 'sha256']:
    for auto in [True, False]:
        with TemporaryDirectory() as tmp:
            check(Lab(tmp, object_format=fmt), auto)
        print(fmt, 'automatic' if auto else 'manual', 'prune preserved unrelated and changed refs')
