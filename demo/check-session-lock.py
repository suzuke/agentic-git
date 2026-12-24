"""Only one standalone run at a time may own a given home/agent assignment."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import select
import subprocess as sp
from tempfile import TemporaryDirectory
from threading import Barrier

from reliability import BIN, Lab

HOLD = '''printf '%s' staged > sample
git add sample
printf '%s' draft > sample
pwd -P
read -r finish
test "$finish" = done'''


def command(*args, branch='alpha/work'):
    return [BIN, 'run', '--no-summary', '--agent', 'alpha', '--branch', branch, '--', *args]


def start(lab, branch='alpha/work'):
    return sp.Popen(command('sh', '-ec', HOLD, branch=branch), cwd=lab.repo, env=lab.env, stdin=sp.PIPE,
                    stdout=sp.PIPE, stderr=sp.PIPE)


def ready(proc):
    assert select.select([proc.stdout], [], [], 25)[0], 'session did not start or refuse'
    line = proc.stdout.readline()
    return Path(os.fsdecode(line.rstrip(b'\n'))) if line else None


def release(proc):
    out, err = proc.communicate(b'done\n', timeout=15)
    return proc.returncode, out, err


def invoke(lab, *cmd, env=None, branch='alpha/work'):
    p = sp.run(command(*cmd, branch=branch), cwd=lab.repo, env=env or lab.env,
               stdin=sp.DEVNULL, capture_output=True, timeout=10)
    return p.returncode, p.stdout, p.stderr


def busy(result):
    code, out, err = result
    assert code == 75 and not out and b'already active' in err, result
    assert len(err.splitlines()) == 1 and b'BYPASS' not in err


def protected(lab):
    return (lab.git('show-ref'), lab.git('worktree', 'list', '--porcelain'),
            lab.state_of(lab.repo), (lab.repo / '.git/config').read_bytes())


def overlap():
    with TemporaryDirectory(prefix='ag overlap ') as tmp:
        lab = Lab(tmp)
        proc = start(lab)
        try:
            wt = ready(proc)
            assert wt == lab.state / 'worktrees/alpha/alpha/work'
            assert lab.git('show', ':sample', cwd=wt) == 'staged'
            assert (wt / 'sample').read_bytes() == b'draft'
            peer = lab.provision('beta')
            files = [lab.state / 'runtime/alpha' / name for name in ('binding.json', 'binding.json.sig')]

            def state():
                return (protected(lab), lab.state_of(wt), lab.state_of(peer),
                        [p.read_bytes() for p in files])

            before = state()
            alias = lab.root / 'alias'
            alias.symlink_to(lab.state, target_is_directory=True)
            legacy = dict(lab.env, AGEND_HOME=str(alias))
            del legacy['AGENTIC_GIT_HOME']
            for env, branch in [(None, 'alpha/work'), (legacy, 'alpha/new'), (legacy, 'alpha/work')]:
                busy(invoke(lab, 'sh', '-ec', 'echo overwrote > sample', env=env, branch=branch))
            assert state() == before
            lines = (lab.state / 'fleet_events.jsonl').read_text().splitlines()
            denied = [r for r in map(json.loads, lines) if r['event'] == 'deny']
            assert len(denied) == 3 and all(r['subcommand'] == 'run' and r['agent'] == 'alpha'
                                            and r['disposition'] == 'deny' for r in denied)
        finally:
            result = release(proc)
        assert result == (0, b'', b''), result
        for args, code in [(('sh', '-c', 'exit 23'), 23), (('missing-setup-test-command',), 127),
                           (('sh', '-c', 'kill -TERM $$'), 143)]:
            assert invoke(lab, *args)[0] == code
            assert invoke(lab, 'pwd', '-P') == (0, os.fsencode(wt) + b'\n', b'')
            assert state() == before


def first_use():
    with TemporaryDirectory(prefix='ag same agent ') as tmp:
        root = Path(tmp).resolve()
        shared = root / 'state'
        labs = []
        for i in range(4):
            project = root / f'project{i}'
            project.mkdir()
            lab = Lab(project)
            lab.env['AGENTIC_GIT_HOME'] = str(shared)
            labs.append(lab)
        before = [protected(lab) for lab in labs]
        gate = Barrier(len(labs))

        def race(lab):
            gate.wait(timeout=20)
            return start(lab, lab.root.name + '/work')

        with ThreadPoolExecutor(max_workers=len(labs)) as pool:
            procs = list(pool.map(race, labs))
        try:
            paths = [ready(p) for p in procs]
        finally:
            results = [release(p) for p in procs]
        winner, = [i for i, path in enumerate(paths) if path]
        for i, (lab, result) in enumerate(zip(labs, results)):
            if i == winner:
                branch = lab.root.name + '/work'
                assert result == (0, b'', b'') and paths[i] == shared / 'worktrees/alpha' / branch
                assert invoke(lab, 'true', branch=branch) == (0, b'', b'')
            else:
                busy(result)
                assert protected(lab) == before[i]
                assert not (shared / 'worktrees/alpha' / lab.root.name).exists()
        assert (paths[winner] / 'sample').read_bytes() == b'draft'


def occupied():
    for kind in ('file', 'directory', 'symlink', 'hardlink'):
        with TemporaryDirectory(prefix='ag lock ') as tmp:
            lab = Lab(tmp)
            path = lab.state / 'locks/agent-alpha.lock'
            path.parent.mkdir(parents=True)
            original = lab.root / 'original'
            original.write_bytes(b'')
            if kind == 'file':
                path.write_bytes(b'owner')
            elif kind == 'directory':
                path.mkdir()
            elif kind == 'symlink':
                path.symlink_to(original)
            else:
                os.link(original, path)
            before = protected(lab), path.lstat()
            code, out, err = invoke(lab, 'pwd')
            assert code == 1 and not out and b'lock' in err, kind
            assert before == (protected(lab), path.lstat()) and not original.read_bytes()
            assert not (lab.state / 'runtime/alpha/binding.json').exists()


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required')
    overlap()
    first_use()
    occupied()
    print(json.dumps(dict(duplicate_denials=3, concurrent_projects=4, winners=1, lock_conflicts=4)))
