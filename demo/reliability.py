"""Disposable worktree integration checks. Requires Python 3.9+, Git, release binary."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
import os
import shutil
import signal
import subprocess as sp
import time

DEFAULT_BIN = Path(__file__).resolve().parents[1] / 'target/release/agentic-git'
BIN = Path(os.environ.get('AGENTIC_GIT_TEST_BIN', DEFAULT_BIN)).resolve()
GIT = shutil.which('git')
PREFIX = 'refs/agentic-git/snapshots/'


class Lab:
    def __init__(self, tmp, count=0, *, object_format=None):
        self.root = Path(tmp).resolve()
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.state = self.root / 'state'
        self.env = dict(HOME=str(self.root), PATH=os.environ['PATH'], TMPDIR=str(self.root),
                        GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1',
                        AGENTIC_GIT_HOME=str(self.state), AGENTIC_GIT_REAL_GIT=GIT)
        fmt = [f'--object-format={object_format}'] if object_format else []
        self.git('init', '-qb', 'main', *fmt)
        self.git("config", "gc.auto", "0")
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        (self.repo / 'sample').write_text('baseline')
        if count:
            data = self.repo / 'data'
            data.mkdir()
            for i in range(count):
                (data / str(i)).write_bytes((str(i).encode() + b'.' * 1024)[:1024])
        self.git('add', '-A')
        self.git('commit', '-qm', 'baseline')

    def run(self, *args, cwd=None, env=None, timeout=90):
        p = sp.run(args, cwd=cwd or self.repo, env=env or self.env, capture_output=True,
                   text=True, timeout=timeout)
        if p.returncode:
            # CLI argument errors precede the usage text. Keep that first line
            # as well as any final Git diagnostics when truncating long output.
            details = p.stderr
            if len(details) > 1000:
                details = details[:500] + '\n...\n' + details[-500:]
            raise RuntimeError(f'{args[0]} exit {p.returncode}: {details}')
        return p.stdout.strip()

    def git(self, *args, cwd=None):
        return self.run(GIT, *args, cwd=cwd)

    def session(self, who, *cmd):
        return [BIN, 'run', '--agent', who, '--branch', who + '/work', '--', *cmd]

    def provision(self, who):
        wt = Path(self.run(*self.session(who, 'pwd', '-P')))
        assert self.root in wt.parents
        assert self.git('branch', '--show-current', cwd=wt) == who + '/work'
        return wt

    def guarded(self, wt):
        return dict(self.env, AGENTIC_GIT_AGENT=wt.parent.parent.name,
                    AGENTIC_GIT_SNAPSHOTS='strict', PATH=str(self.state / 'bin') + ':' + self.env['PATH'])

    def refs(self):
        return set(self.git('for-each-ref', '--format=%(refname)', PREFIX).splitlines())

    def saved_sample(self, ref):
        # Content checks must preserve trailing newlines and arbitrary bytes.
        return sp.run([GIT, 'show', ref + ':sample'], env=self.env, cwd=self.repo, timeout=30,
                      capture_output=True, check=True).stdout

    def state_of(self, wt):
        marker = wt / '.agend-managed'
        return (self.git('rev-parse', 'HEAD', cwd=wt), self.git('ls-files', '-s', cwd=wt),
                marker.read_bytes() if marker.exists() else None, (wt / 'sample').read_bytes())

    def restore(self, wt, ref):
        return self.run(BIN, 'snapshots', 'restore', ref, '--repo', wt)


def parallel(lab):
    pair = [lab.provision(w) for w in ['alpha', 'beta']]
    baseline = [lab.state_of(w) for w in [lab.repo] + pair]
    with ThreadPoolExecutor(2) as pool:
        for i in range(5):
            before = lab.refs()
            def reset(wt):
                (wt / 'sample').write_text(f'{wt.parent.name}-{i}')
                lab.run('git', 'reset', '--hard', cwd=wt, env=lab.guarded(wt))
            list(pool.map(reset, pair))
            refs = lab.refs() - before
            assert len(refs) == 2, refs
            assert [lab.state_of(w) for w in [lab.repo] + pair] == baseline
            for wt, other in [pair, pair[::-1]]:
                untouched = lab.state_of(other)
                ref, = [r for r in refs if r.startswith(PREFIX + wt.parent.name + '/')]
                lab.restore(wt, ref)
                assert (wt / 'sample').read_text() == f'{wt.parent.name}-{i}'
                assert lab.state_of(wt)[:3] == baseline[1 + pair.index(wt)][:3]
                assert lab.state_of(other) == untouched and lab.state_of(lab.repo) == baseline[0]
                (wt / 'sample').write_text('baseline')
    print('parallel: 5 rounds, 10 restores OK')

    # Pause our Git child during snapshot creation. Only kill our own new process group.
    wt = pair[0]
    (wt / 'sample').write_text('pending')
    old = [lab.state_of(w) for w in [lab.repo] + pair]
    before = lab.refs()
    wrapper = lab.root / 'interrupt-git'
    wrapper.write_text('''#!/bin/sh
if [ "$3" = commit-tree ]; then
    touch "$HOME/paused"
    sleep 30
fi
exec "$REAL" "$@"
''')
    wrapper.chmod(0o700)
    env = dict(lab.guarded(wt), AGENTIC_GIT_REAL_GIT=str(wrapper), REAL=GIT)
    p = sp.Popen(['git', 'reset', '--hard'], cwd=wt, env=env, start_new_session=True)
    try:
        for _ in range(500):
            if (lab.root / 'paused').exists() or p.poll() is not None:
                break
            time.sleep(.01)
        assert (lab.root / 'paused').exists() and p.poll() is None
    finally:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()
    assert lab.refs() == before
    assert old == [lab.state_of(w) for w in [lab.repo] + pair]
    lab.run('git', 'reset', '--hard', cwd=wt, env=lab.guarded(wt))
    ref, = lab.refs() - before
    assert lab.state_of(wt) == baseline[1]
    lab.restore(wt, ref)
    assert old == [lab.state_of(w) for w in [lab.repo] + pair]
    assert not list(lab.root.glob('agentic-git-snapshot-index-*'))
    print('interruption: commit-tree stopped, retry restored OK; residual temp files:',
          len(list(lab.root.glob('agentic-git-snapshot-index-*'))))


def benchmark(lab, n):
    wt = lab.provision('perf')
    times = [[], []]
    def size():
        return int(lab.git('count-objects', '-v').split('size: ')[1].splitlines()[0])
    initial = size()
    for i in range(6):
        for kind in [i % 2, 1 - i % 2]:
            (wt / 'sample').write_text(f'dirty-{i}')
            env = lab.guarded(wt) if kind else lab.env
            start = time.monotonic()
            lab.run('git' if kind else GIT, 'reset', '--hard', cwd=wt, env=env)
            times[kind].append((time.monotonic() - start) * 1000)
            assert (wt / 'sample').read_text() == 'baseline'
    fresh = lab.refs()
    assert len(fresh) == 6
    print('files', n + 1, 'median ms raw, guarded', [round(median(t), 1) for t in times],
          'loose KiB delta', size() - initial)
    expired = PREFIX + 'perf/20000101T000000Z-0-reset'
    oid = lab.run(GIT, 'commit-tree', 'HEAD^{tree}', '-m', 'expired',
                  env=dict(lab.env, GIT_COMMITTER_DATE='2000-01-01T00:00:00Z'))
    lab.git('update-ref', expired, oid)
    assert expired in lab.refs()
    lab.run(BIN, 'snapshots', 'prune', '--older-than', '7d', '--repo', wt)
    assert lab.refs() == fresh
    lab.run(BIN, 'snapshots', 'restore', '--yes', '--repo', wt)
    assert (wt / 'sample').read_text() == 'dirty-5'
    print('prune: expired removed, all fresh kept, latest recovered OK')


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required')
    with TemporaryDirectory() as tmp:
        parallel(Lab(tmp))
    for n in [99, 9999]:
        with TemporaryDirectory() as tmp:
            benchmark(Lab(tmp, n), n)
