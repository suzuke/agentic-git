"""Prove strict mode keeps local edits when Git cannot publish a snapshot."""
import subprocess
from tempfile import TemporaryDirectory

from reliability import Lab, PREFIX

if not __debug__:
    raise SystemExit('Assertions required')

with TemporaryDirectory() as tmp:
    lab = Lab(tmp)
    wt = lab.provision('alpha')
    sibling = lab.provision('beta')
    (wt / 'sample').write_bytes(b'staged')
    lab.git('add', 'sample', cwd=wt)
    (wt / 'sample').write_bytes(b'unstaged')
    extra = wt / 'extra'
    extra.write_bytes(b'\x00binary')
    # A ref at the namespace root prevents creating any snapshot beneath it.
    conflict = PREFIX.rstrip('/')
    lab.git('update-ref', conflict, 'HEAD', '')
    head = lab.git('rev-parse', 'HEAD')

    def state():
        return ([lab.state_of(path) for path in (lab.repo, wt, sibling)],
                extra.read_bytes(), lab.git('show-ref'))

    before = state()
    for args in [('reset', '--hard'), ('clean', '-fd'), ('restore', '--worktree', '--', 'sample')]:
        p = subprocess.run(['git', *args], cwd=wt, env=lab.guarded(wt),
                           capture_output=True, text=True, timeout=20)
        assert p.returncode and 'update-ref failed' in p.stderr and 'refusing' in p.stderr, p.stderr
        assert state() == before, args
        print(args[0], 'refused safely')

    lab.git('update-ref', '-d', conflict, head)
    lab.run('git', 'reset', '--hard', cwd=wt, env=lab.guarded(wt))
    ref, = lab.refs()
    assert (wt / 'sample').read_bytes() == b'baseline'
    assert lab.git('show', ref + ':sample') == 'unstaged'
    assert lab.git('show', ref + ':extra') == '\x00binary'
    lab.restore(wt, ref)
    assert (wt / 'sample').read_bytes() == b'unstaged'
    assert extra.read_bytes() == b'\x00binary'
    assert lab.state_of(lab.repo) == before[0][0]
    assert lab.state_of(sibling) == before[0][2]
    print('retry and content recovery verified')
