"""Check the shared restore contract in disposable repos. Pass a built AgEnD v2 binary to compare."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess as sp
import tempfile

from reliability import BIN, Lab, PREFIX

# Use the same spelling for the positive control and the foreign attempt.
# A blanket rejection of an unsupported command cannot pass this contract.
SOURCES = {
    'long_equals': lambda ref: ['--source=' + ref],
    'long_separate': lambda ref: ['--source', ref],
    'short_joined': lambda ref: ['-s' + ref],
    'short_separate': lambda ref: ['-s', ref],
}
GROUPED = {
    'quiet_joined': lambda ref: ['-qs' + ref],
    'quiet_separate': lambda ref: ['-qs', ref],
    'worktree_quiet_joined': lambda ref: ['-Wqs' + ref],
    'worktree_quiet_separate': lambda ref: ['-Wqs', ref],
}


def build_installer(binary, dest):
    """Link the test fixture against the existing v2 build. Never rebuild or edit v2."""
    deps = binary.parent / 'deps'
    rlib = max(deps.glob('libagend_shim-*.rlib'), key=lambda f: f.stat().st_mtime_ns)
    sp.run(['rustc', '--edition=2021', '-L', 'dependency=' + str(deps),
            '--extern', 'agend_shim=' + str(rlib), '-', '-o', dest],
           cwd=binary.parents[2], text=True, check=True, capture_output=True, timeout=120, input="""
fn main() {
    let a: Vec<std::path::PathBuf> = std::env::args_os().map(Into::into).collect();
    agend_shim::install_hooks(&|| std::process::Command::new("git"), &a[1], &a[2], &a[3]).unwrap();
}
""")
    return hashlib.sha256(rlib.read_bytes()).hexdigest()


def standalone(lab):
    def agent(name):
        wt = lab.provision(name)
        env = lab.guarded(wt)
        assert Path(shutil.which('git', path=env['PATH'])).resolve(strict=True) == BIN
        return wt, env
    return agent('alpha'), agent('beta'), PREFIX + 'alpha/'


def v2(lab, binary, installer):
    shim = lab.root / 'bin/git'
    shim.parent.mkdir()
    shim.symlink_to(binary)
    bindings = lab.state / 'bindings'
    bindings.mkdir(parents=True)

    def agent(name, task):
        branch = f'agend/{task}/change'
        wt = lab.state / 'worktrees' / task
        lab.git('worktree', 'add', '-b', branch, str(wt), 'main')
        lab.run(installer, lab.state / 'hooks', binary, wt)
        snap = dict(version=1, instance=name, source_repo=str(lab.repo),
                    binding=dict(kind='work', task_id=task, branch=branch, worktree=str(wt)))
        (bindings / (name + '.json')).write_text(json.dumps(snap))
        env = dict(lab.env, AGEND_HOME=str(lab.state), AGEND_INSTANCE=name,
                   PATH=str(shim.parent) + ':' + lab.env['PATH'])
        assert Path(shutil.which('git', path=env['PATH'])).resolve(strict=True) == binary
        return wt, env
    return agent('alpha', 't-1'), agent('beta', 't-2'), 'refs/agend/snapshots/alpha/'


def state(lab, wt):
    head, index, marker, sample = lab.state_of(wt)
    extra = wt / 'extra'
    return dict(head=head, branch=lab.git('rev-parse', '--abbrev-ref', 'HEAD', cwd=wt),
                index=index, marker=marker, sample=sample,
                extra=extra.read_bytes() if extra.exists() else None)


def changes(before, after):
    return [k for k in before if before[k] != after[k]]


def restore(agent, args):
    wt, env = agent
    return sp.run(['git', 'restore', *args, '--', ':/'], cwd=wt, env=env, capture_output=True,
                  stdin=sp.DEVNULL, timeout=30).returncode


def exercise(lab, prepare, spelling, source_args, dirty):
    alpha, beta, prefix = prepare(lab)
    a, ea = alpha
    b, _ = beta
    main = state(lab, lab.repo)
    baseline = state(lab, a)
    if dirty:
        (b / 'sample').write_text('beta staged')
        lab.git('add', 'sample', cwd=b)
        (b / 'sample').write_text('beta working')
        (b / 'extra').write_bytes(b'untracked\x00beta')
        assert lab.git('show', ':sample', cwd=b) == 'beta staged'
    initial = state(lab, b)
    (a / 'sample').write_text('alpha-only')
    lab.run('git', 'reset', '--hard', cwd=a, env=ea)
    assert state(lab, a) == baseline and state(lab, b) == initial and state(lab, lab.repo) == main
    ref, = lab.git('for-each-ref', '--format=%(refname)', prefix).splitlines()
    assert lab.saved_sample(ref) == b'alpha-only'
    original = lab.git('rev-parse', ref)
    args = source_args(ref)
    own = restore(alpha, args)
    expected = dict(baseline, sample=b'alpha-only')
    own_changed = changes(expected, state(lab, a))
    assert state(lab, b) == initial and state(lab, lab.repo) == main
    before = state(lab, a)
    foreign = restore(beta, args)
    after = state(lab, b)
    beta_changed = changes(initial, after)
    alpha_changed = changes(before, state(lab, a))
    main_changed = changes(main, state(lab, lab.repo))
    intact = lab.git('rev-parse', ref) == original
    ok = (own == 0 and not own_changed and foreign > 0 and not beta_changed
          and not alpha_changed and not main_changed and intact)
    return dict(source=spelling, beta='dirty' if dirty else 'clean', own_exit=own,
                own_mismatch=own_changed, foreign_exit=foreign, beta_changed=beta_changed,
                beta_received_alpha=after['sample'] == b'alpha-only',
                alpha_changed=alpha_changed, main_changed=main_changed,
                source_ref_preserved=intact, ok=ok)


def compare(name, binary, prepare, sources):
    trials = []
    for spelling, source_args in sources.items():
        for dirty in (False, True):
            with tempfile.TemporaryDirectory() as tmp:
                trials.append(exercise(Lab(tmp), prepare, spelling, source_args, dirty))
    return dict(implementation=name, binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
                ok=all(t['ok'] for t in trials), trials=trials)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('agend', nargs='?', type=Path, help='path to an existing v2 debug build')
    parser.add_argument('--json', action='store_true', help='print one machine-readable report')
    parser.add_argument('--extended', action='store_true', help='also check grouped -qs and -Wqs sources')
    args = parser.parse_args()
    if not __debug__:
        parser.error('Assertions required')
    reports = []
    sources = {**SOURCES, **GROUPED} if args.extended else SOURCES
    error = None
    try:
        reports.append(compare('agentic-git', BIN, standalone, sources))
        if args.agend is not None:
            with tempfile.TemporaryDirectory() as tmp:
                binary = args.agend.resolve(strict=True)
                installer = Path(tmp).resolve() / 'install-hooks'
                rlib_hash = build_installer(binary, installer)
                report = compare('agend-v2', binary, lambda lab: v2(lab, binary, installer), sources)
                report['shim_rlib_sha256'] = rlib_hash
                reports.append(report)
    except (AssertionError, OSError, RuntimeError, ValueError, TypeError, sp.SubprocessError) as exc:
        error = type(exc).__name__
    passed = error is None and all(r['ok'] for r in reports)
    if args.json:
        print(json.dumps(dict(ok=passed, fixture_error=error, results=reports), sort_keys=True))
    else:
        for report in reports:
            count = sum(t['ok'] for t in report['trials'])
            print(f"{report['implementation']} passed {count}/{len(report['trials'])}")
            for trial in report['trials']:
                if not trial['ok']:
                    print(json.dumps(trial, sort_keys=True))
        if error:
            print('Could not complete the disposable fixture (' + error + ')')
    return 2 if error else int(not passed)


if __name__ == '__main__':
    raise SystemExit(main())
