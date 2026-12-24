"""Exercise managed Git clean in synthetic repositories only."""
from tempfile import TemporaryDirectory
import subprocess as sp
from reliability import Lab

if not __debug__:
    raise SystemExit('Assertions required')


def exercise(tmp, fmt):
    lab = Lab(tmp, object_format=fmt)
    wt, sibling = [lab.provision(agent) for agent in ('alpha', 'beta')]
    marker = wt / '.agend-managed'
    original = [lab.state_of(d) for d in (wt, sibling, lab.repo)]
    assert original[0][2]
    guard = lab.guarded(wt)
    nested = wt / 'data'
    nested.mkdir()
    note = nested / 'file with spaces'
    note.write_bytes(b'new\x00file')
    child = nested / marker.name
    child.write_text('ordinary user file')
    (wt / 'keep.txt').write_text('keep')
    (wt / '.gitignore').write_text('*.secret\n')
    secret = wt / 'private.secret'
    secret.write_text('ignored')
    dash = wt / '-nfx'
    dash.write_text('path')

    def invariant():
        assert original == [lab.state_of(d) for d in (wt, sibling, lab.repo)]
        assert secret.read_text() == 'ignored' and (wt / 'keep.txt').read_text() == 'keep'

    def clean(*args, cwd=wt, env=guard, reject=None, prefix=(), reply=''):
        p = sp.run(['git', *prefix, 'clean', *args], cwd=cwd, env=env, input=reply, text=True,
                   capture_output=True, timeout=20)
        if reject is None:
            assert p.returncode == 0, (args, p.stderr)
        else:
            assert p.returncode and reject in p.stderr, (args, p.returncode, p.stderr)
        invariant()
        return p.stdout

    for args in (['-ndf'], ['-nfdx'], ['-nfdX'], ['--dry-run', '--force', '--', '.agend-managed'],
                 ['-fn', '-e', '--', '--', 'data'], ['-nf', '--exclude=!/.agend-managed']):
        output = clean(*args)
        assert '.agend-managed' not in output, (args, output)
        assert not lab.refs() and child.is_file() and dash.is_file()

    # The default clean.requireForce policy still delegates Git's own error.
    clean('-d', reject='clean.requireForce')
    assert not lab.refs()
    for args in (['-fdx'], ['-fX'], ['-fe!*.secret'], ['--force', '--exclude', '!*.secret'],
                 ['-f', '--exclude=!*.secret', '--', 'private.secret'], ['-i', '-x']):
        clean(*args, reject='ignored files')
        assert not lab.refs()
    clean('-fd', prefix=['-C', str(wt)], reject='leading git global options')
    assert not lab.refs() and child.is_file()
    clean('-fd', '-ekeep.txt', '--exclude=.gitignore')
    assert not nested.exists() and not dash.exists()
    first, = lab.refs()
    listing = lab.git('ls-tree', '-r', '--name-only', first).splitlines()
    assert 'data/.agend-managed' in listing and marker.name not in listing
    assert 'private.secret' not in listing
    lab.restore(wt, first)
    assert child.read_text() == 'ordinary user file'
    assert note.read_bytes() == b'new\x00file' and dash.read_text() == 'path'
    invariant()

    # Anything after the path separator is data. A short -e value can also
    # contain characters that would be destructive in an option cluster.
    before = lab.refs()
    (nested / '-nfx').write_text('nested')
    clean('-feindex', '--', '-nfx', cwd=nested)
    assert len(lab.refs() - before) == 1 and dash.is_file() and not (nested / '-nfx').exists()
    assert child.exists()
    clean('-f', '--', '-nfx')
    assert not dash.exists()
    clean('-f', '--', marker.name)
    clean('-f', '-e', '--', '--', marker.name)
    assert marker.read_bytes() == original[0][2]

    for args, reply in [(['-i'], '1\n'), (['-n', '--no-dry-run', '-f'], '')]:
        trial = wt / 'trial'
        trial.write_text('recover')
        before = lab.refs()
        clean(*args, '--', 'trial', reply=reply)
        saved, = lab.refs() - before
        assert not trial.exists() and lab.git('show', saved + ':trial') == 'recover'

    # The root marker can itself match ignore rules. Its exclusion must not
    # break capture of unrelated changes, or be inverted by clean -X.
    (wt / '.gitignore').write_text('*.secret\n/.agend-managed\n')
    assert marker.name not in clean('-nfX')
    alternate = dict(guard, AGENTIC_GIT_SNAPSHOTS='1')
    clean('-fX', '--', marker.name, env=alternate)
    clean('-f', '-e!/.agend-managed', '--', marker.name, env=alternate)
    before = lab.refs()
    clean('--force', '--', 'data/file with spaces')
    ref, = lab.refs() - before
    assert not note.exists()
    lab.restore(wt, ref)
    assert note.read_bytes() == b'new\x00file'

    # A nested repository's uncommitted content cannot be reconstructed
    # from the outer gitlink. Double force must stop before either is lost.
    inner = wt / 'private-repo'
    lab.git('init', '-q', '-b', 'main', f'--object-format={fmt}', str(inner))
    (inner / 'file').write_text('nested')
    lab.git('add', 'file', cwd=inner)
    lab.git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
            'commit', '-qm', 'initial', cwd=inner)
    (inner / 'file').write_text('unsaved nested edit')
    before = lab.refs()
    for args in (['-ffd'], ['-fd', '--force'], ['--force', '--force', '--', 'private-repo']):
        clean(*args, reject='nested Git')
    lab.git('config', 'clean.requireForce', 'false')
    clean('-fd', '--', 'private-repo', reject='nested Git')
    assert before == lab.refs() and (inner / 'file').read_text() == 'unsaved nested edit'
    clean('-d', '--', 'data')
    ref, = lab.refs() - before
    assert not nested.exists()
    lab.restore(wt, ref)
    assert child.read_text() == 'ordinary user file'
    assert (inner / 'file').read_text() == 'unsaved nested edit'
    invariant()

    # A clean in a separate nested repo must never remove same-named files
    # in the bound worktree. The nested project owns its own recovery refs.
    lab.git('config', 'user.name', 'Fixture', cwd=inner)
    lab.git('config', 'user.email', 'fixture@example.invalid', cwd=inner)
    (wt / 'isolated').write_text('outer')
    (inner / 'isolated').write_text('inner')
    before = lab.refs()
    clean('-f', '--', 'isolated', cwd=inner)
    assert (wt / 'isolated').read_text() == 'outer' and not (inner / 'isolated').exists()
    assert lab.refs() == before
    inner_ref = lab.git('for-each-ref', '--format=%(refname)', 'refs/agentic-git/snapshots/', cwd=inner)
    assert lab.git('show', inner_ref + ':isolated', cwd=inner) == 'inner'
    assert (inner / 'file').read_text() == 'unsaved nested edit'
    print(fmt, 'clean coverage, marker and recovery OK')


for object_format in ('sha1', 'sha256'):
    with TemporaryDirectory() as tmp:
        exercise(tmp, object_format)
