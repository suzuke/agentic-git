"""CLI provisioning and reuse controls. All inputs live in disposable repos."""
from pathlib import Path
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, Lab

if not __debug__:
    raise SystemExit('Assertions required')

NAME = '.agend-managed'


def launch(lab, *, base=None, error=None):
    called = lab.root / 'child-called'
    args = [BIN, 'run', '--agent', 'alpha', '--branch', 'alpha/work']
    if base is not None:
        args += ['--base', base]
    args += ['--', 'sh', '-ec', 'pwd -P >"$1"', 'child', called]
    assert not called.exists()
    p = sp.run(args, cwd=lab.repo, env=lab.env, text=True, capture_output=True, timeout=30)
    if error is not None:
        assert p.returncode == 1 and error in p.stderr and not called.exists(), (error, p)
        return
    assert p.returncode == 0 and called.is_file(), p
    path = Path(called.read_text().rstrip('\n'))
    called.unlink()
    assert lab.root in path.parents
    return path


def collision(lab, kind):
    path = lab.repo / NAME
    if kind == 'file':
        path.write_text('repository data')
    elif kind == 'directory':
        path.mkdir()
        (path / 'data').write_text('keep')
    elif kind == 'link':
        path.symlink_to('sample')
    lab.git('add', '--', NAME)
    lab.git('commit', '-qm', 'reserved path')
    commit = lab.git('rev-parse', 'HEAD')
    before = (lab.git('show-ref'), lab.git('worktree', 'list', '--porcelain'))
    launch(lab, error=NAME)
    assert before == (lab.git('show-ref'), lab.git('worktree', 'list', '--porcelain'))
    assert lab.git('status', '--porcelain') == ''
    assert (lab.repo / 'sample').read_text() == 'baseline'
    assert not (lab.state / 'runtime/alpha/binding.json').exists()
    assert not (lab.state / 'worktrees/alpha/alpha/work').exists()

    # Inspect the actual requested base, even when it differs from HEAD.
    lab.git('rm', '-rq', '--', NAME)
    lab.git('commit', '-qm', 'safe root')
    launch(lab, base=commit, error=NAME)
    wt = launch(lab, base='HEAD')
    assert (wt / NAME).read_text().startswith('agent=alpha\n')
    assert (wt / 'sample').read_text() == 'baseline'


def reuse(lab):
    for name in ('../unintended/path', str(lab.root / 'unexpected/path')):
        p = sp.run([BIN, 'run', '--agent', 'alpha', '--branch', name, '--', 'true'],
                   cwd=lab.repo, env=lab.env, capture_output=True, text=True, timeout=20)
        assert p.returncode == 2 and 'invalid --branch path' in p.stderr
    assert not (lab.state / 'worktrees/unintended').exists()
    assert not (lab.root / 'unexpected').exists()
    wt = launch(lab)
    marker = wt / NAME
    expected = marker.read_bytes()
    (wt / 'sample').write_text('keep my work')
    runtime = lab.state / 'runtime/alpha'
    doc = runtime / 'binding.json'
    tag = runtime / 'binding.json.sig'
    binding, signature = doc.read_bytes(), tag.read_bytes()
    original = lab.state_of(lab.repo)
    stamp = marker.stat().st_mtime_ns
    assert launch(lab) == wt and marker.stat().st_mtime_ns == stamp

    marker.write_text('unrelated data')
    launch(lab, error=NAME)
    assert marker.read_text() == 'unrelated data'
    marker.unlink()
    marker.symlink_to('sample')
    launch(lab, error=NAME)
    assert marker.is_symlink() and (wt / 'sample').read_text() == 'keep my work'
    marker.unlink()
    marker.mkdir()
    launch(lab, error=NAME)
    assert marker.is_dir()
    marker.rmdir()

    for broken, content in [(tag, b'wrong'), (doc, b'{}'), (doc, b'not json')]:
        original_bytes = broken.read_bytes()
        broken.write_bytes(content)
        launch(lab, error='binding')
        assert broken.read_bytes() == content and not marker.exists()
        broken.write_bytes(original_bytes)
    tag.unlink()
    launch(lab, error='binding')
    assert not marker.exists() and not tag.exists()
    tag.write_bytes(signature)

    lab.git('switch', '-qc', 'other-branch', cwd=wt)
    launch(lab, error='expected branch')
    assert not marker.exists()
    lab.git('switch', '-q', 'alpha/work', cwd=wt)
    marker.write_text('staged data')
    lab.git('add', '-f', '--', NAME, cwd=wt)
    marker.unlink()
    launch(lab, error='index')
    assert not marker.exists() and lab.git('show', ':' + NAME, cwd=wt) == 'staged data'
    lab.git('restore', '--staged', '--', NAME, cwd=wt)
    assert launch(lab) == wt and marker.read_bytes() == expected
    assert doc.read_bytes() == binding and tag.read_bytes() == signature
    assert lab.state_of(lab.repo) == original and not lab.refs()
    assert (wt / 'sample').read_text() == 'keep my work'


def checkout_hook(lab):
    # A hook can create a marker after the base check and before run writes
    # it. Even then, never replace an existing entry or follow the link.
    hook = lab.repo / '.git/hooks/post-checkout'
    hook.write_text('#!/bin/sh\nln -s sample .agend-managed\n')
    hook.chmod(0o700)
    launch(lab, error='cannot create')
    wt = lab.state / 'worktrees/alpha/alpha/work'
    assert (wt / NAME).is_symlink() and (wt / 'sample').read_text() == 'baseline'
    assert not (lab.state / 'runtime/alpha/binding.json').exists()
    assert (lab.repo / 'sample').read_text() == 'baseline'


for fmt in ('sha1', 'sha256'):
    for kind in ('file', 'directory', 'link'):
        with TemporaryDirectory() as tmp:
            collision(Lab(tmp, object_format=fmt), kind)
    for test in (reuse, checkout_hook):
        with TemporaryDirectory() as tmp:
            test(Lab(tmp, object_format=fmt))
    print(fmt, 'session marker checks OK')
