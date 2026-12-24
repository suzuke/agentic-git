"""Compare ordinary Git, two manual backups and managed Git in disposable worktrees."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, GIT, Lab

spec = importlib.util.spec_from_file_location('exercise', Path(__file__).with_name('recovery-trial.py'))
trial = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trial)
METHODS = ('unprepared', 'stash', 'stash_untracked', 'managed')


def worktrees(lab, managed, dirty):
    (lab.repo / trial.REPORT).write_bytes(trial.BASE)
    lab.git('add', trial.REPORT)
    lab.git('commit', '-qm', 'monthly totals')

    def create(who):
        if managed:
            return lab.provision(who)
        path = lab.root / who
        lab.git('worktree', 'add', '-q', '-b', who + '/work', path, 'main')
        return path

    a, b = create('alpha'), create('beta')
    if dirty:
        (b / trial.REPORT).write_bytes(b'month,total\nJune,120\n')
        lab.git('add', trial.REPORT, cwd=b)
        (b / trial.REPORT).write_bytes(b'month,total\nJune,125\n')
        (b / trial.NOTE).write_text('Beta draft')
    (a / trial.REPORT).write_bytes(trial.EDIT)
    (a / trial.NOTE).write_bytes(trial.NEW)
    return a, b


def state(lab, wt):
    head, index, marker, sample = lab.state_of(wt)
    report, notes = trial.contents(wt)
    return dict(head=head, index=index, marker=marker, sample=sample, report=report, notes=notes,
                branch=lab.git('branch', '--show-current', cwd=wt))


def compare(lab, method, dirty):
    managed = method == 'managed'
    a, b = worktrees(lab, managed, dirty)
    original, beta, main = [state(lab, p) for p in (a, b, lab.repo)]

    # hash-object without -w computes names without storing either file.
    oids = [lab.git('hash-object', '--', file, cwd=a) for file in (trial.REPORT, trial.NOTE)]

    def stored():
        result = sp.run([GIT, 'cat-file', '--batch-check=%(objecttype)'], cwd=a, env=lab.env,
                        input='\n'.join(oids) + '\n', timeout=15, check=True,
                        capture_output=True, text=True)
        lines = result.stdout.splitlines()
        assert len(lines) == len(oids)
        assert all(line in ('blob', oid + ' missing') for oid, line in zip(oids, lines))
        return [line == 'blob' for line in lines]

    assert stored() == [False, False]
    source = None
    if method in ('stash', 'stash_untracked'):
        flags = ['-u'] if method == 'stash_untracked' else []
        lab.git('stash', 'push', *flags, '-m', 'before cleanup', cwd=a)
        source = lab.git('rev-parse', 'refs/stash', cwd=a)
        # Leave the original changes available to the simulated assistant.
        lab.git('stash', 'apply', source, cwd=a)
        assert state(lab, a) == original
    env = lab.guarded(a) if managed else lab.env
    git = 'git' if managed else GIT
    lab.run(git, 'clean', '-f', '--', trial.NOTE, cwd=a, env=env)
    assert trial.contents(a) == (trial.EDIT, None)
    lab.run(git, 'reset', '--hard', cwd=a, env=env)
    assert state(lab, a) == dict(original, report=trial.BASE, notes=None)
    assert state(lab, b) == beta and state(lab, lab.repo) == main
    saved = stored()
    if managed:
        rows = json.loads(lab.run(BIN, 'snapshots', 'list', '--repo', a, '--json'))
        snapshot, = [r for r in rows if r['op'] == 'clean' and r['worktree'] == 'current']
        source = snapshot['oid']
        assert {r['op'] for r in rows} == {'clean', 'reset'} and len(rows) == 2

    def restore(wt):
        if managed:
            cmd = [BIN, 'snapshots', 'restore', snapshot['ref'], '--repo', wt,
                   '--expect-oid', source, '--apply', '--json']
        else:
            cmd = [GIT, 'stash', 'apply', source]
        return sp.run(cmd, cwd=wt, env=lab.env, capture_output=True, timeout=30, stdin=sp.DEVNULL)

    own_exit = foreign_exit = None
    if source:
        own_exit = restore(a).returncode
        assert own_exit == 0 and state(lab, b) == beta
    own = state(lab, a)
    assert own == dict(original, report=trial.EDIT if saved[0] else trial.BASE,
                       notes=trial.NEW if saved[1] else None)
    if source:
        result = restore(b)
        foreign_exit = result.returncode
        if managed:
            assert foreign_exit == 1 and b'worktree' in result.stderr and not result.stdout
    after = state(lab, b)
    changed = [k for k in beta if beta[k] != after[k]]
    assert state(lab, a) == own and state(lab, lab.repo) == main
    assert saved == [method != 'unprepared', method in ('stash_untracked', 'managed')]
    assert not managed or not changed
    if source:
        ref = snapshot['ref'] if managed else 'refs/stash'
        assert lab.git('rev-parse', ref) == source
    return dict(method=method, beta='dirty' if dirty else 'clean',
                stored_blobs=dict(report=saved[0], notes=saved[1]),
                own_exit=own_exit, report_recovered=own['report'] == trial.EDIT,
                notes_recovered=own['notes'] == trial.NEW, foreign_exit=foreign_exit,
                beta_changed=changed, main_unchanged=True)


def main():
    if not __debug__:
        raise SystemExit('Run with Python assertions enabled.')
    rows = []
    for method in METHODS:
        for dirty in (False, True):
            with TemporaryDirectory(prefix='ag-baseline-') as tmp:
                rows.append(compare(Lab(tmp), method, dirty))
    print(json.dumps(dict(git=sp.check_output([GIT, '--version'], text=True).strip(),
                          sha256=hashlib.sha256(BIN.read_bytes()).hexdigest(), participant_count=0,
                          trials=rows), indent=2))


if __name__ == '__main__':
    main()
