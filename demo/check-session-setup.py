"""Shared homes must not replace unrelated files or publish partial hooks."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, Lab

SHIM = 'bin/git'
HOOK = 'hooks/agentic-git/prepare-commit-msg'
REF_HOOK = 'hooks/agentic-git/reference-transaction'


def signature(path):
    st = path.lstat()
    if path.is_symlink():
        content = os.readlink(path)
    elif path.is_file():
        content = path.read_bytes()
    else:
        content = sorted(p.name for p in path.iterdir())
    return st.st_ino, st.st_mode, st.st_mtime_ns, content


def collision(relative, kind):
    with TemporaryDirectory(prefix='ag setup ') as tmp:
        lab = Lab(tmp)
        path = lab.state / relative
        path.parent.mkdir(parents=True)
        other = lab.root / 'other'
        other.mkdir()
        owner = other / 'keep'
        owner.write_bytes(b'owner data\n')
        if kind == 'file':
            path.write_bytes(owner.read_bytes())
        elif kind == 'symlink':
            path.symlink_to(owner)
        elif kind == 'directory':
            path.mkdir()
        elif kind == 'redirect':
            path.symlink_to(other, target_is_directory=True)
        elif kind == 'dangling':
            path.symlink_to(other / 'missing')
        elif kind == 'hardlink':
            os.link(owner, path)
        else:
            raise ValueError(kind)

        def state():
            return (signature(path), signature(owner), signature(other), lab.git('show-ref'),
                    lab.git('worktree', 'list', '--porcelain'), lab.state_of(lab.repo))

        before = state()
        p = sp.run(lab.session('alpha', 'pwd'), cwd=lab.repo, env=lab.env,
                   stdin=sp.DEVNULL, capture_output=True, timeout=20)
        assert p.returncode == 1 and not p.stdout, (relative, kind, p.returncode)
        assert b'AGENTIC_GIT_HOME' in p.stderr and len(p.stderr.splitlines()) == 1, p.stderr
        assert before == state(), (relative, kind)
        assert not (lab.state / 'runtime/alpha/binding.json').exists()


def concurrent():
    with TemporaryDirectory(prefix='ag setup ') as tmp:
        shared = Path(tmp).resolve() / 'shared'
        labs = []
        for i in range(4):
            root = shared.parent / f'source{i}'
            root.mkdir()
            lab = Lab(root)
            lab.state = shared
            lab.env['AGENTIC_GIT_HOME'] = str(shared)
            labs.append(lab)

        def start(i, attempt):
            lab = labs[i]
            agent = f'worker{i}'
            branch = f'{agent}/work'
            command = '''test "$(command -v git)" = "$AGENTIC_GIT_HOME/bin/git"
                pwd -P
                "$AGENTIC_GIT_BIN" snapshots doctor --json
                printf '%s' "$1" > sample
                git commit -qam task'''
            result = lab.run(BIN, 'run', '--agent', agent, '--branch', branch, '--no-summary',
                             '--', 'sh', '-ec', command, 'setup', f'{i}/{attempt}')
            path, report = result.splitlines()
            wt = Path(path)
            assert wt == shared / 'worktrees' / agent / branch
            assert json.loads(report)['ok'] and (wt / 'sample').read_text() == f'{i}/{attempt}'
            assert lab.git('branch', '--show-current', cwd=wt) == branch
            message = lab.git('log', '-1', '--format=%B', cwd=wt)
            assert f'Agentic-Agent: {agent}' in message and f'Agentic-Branch: {branch}' in message
            assert lab.git('branch', '--show-current') == 'main'
            return wt

        with ThreadPoolExecutor(max_workers=len(labs)) as pool:
            worktrees = list(pool.map(lambda i: start(i, 1), range(len(labs))))
            assert (shared / SHIM).resolve() == BIN

            def installed():
                return {p: signature(p) for d in ('bin', 'hooks/agentic-git')
                        for p in (shared / d).iterdir()}

            first = installed()
            assert set(first) == {shared / s for s in (SHIM, HOOK, REF_HOOK)}
            assert list(pool.map(lambda i: start(i, 2), range(len(labs)))) == worktrees
            assert installed() == first
            return len(labs)


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('Assertions required')
    cases = [(SHIM, k) for k in ('file', 'symlink', 'dangling', 'directory')]
    cases += [(path, k) for path in (HOOK, REF_HOOK) for k in ('file', 'symlink', 'hardlink')]
    cases += [(path, 'redirect') for path in (
        'bin', 'hooks', 'hooks/agentic-git', 'runtime', 'runtime/alpha',
        'worktrees', 'worktrees/alpha', 'worktrees/alpha/alpha', 'worktrees/alpha/alpha/work',
    )]
    for entry in cases:
        collision(*entry)
    print(json.dumps(dict(collisions=len(cases), shared_home_sessions=concurrent())))
