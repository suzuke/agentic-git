"""Replay the OpenCode 1.19 snapshot protocol with no model or personal data."""
import hashlib
import subprocess
from tempfile import TemporaryDirectory
from reliability import Lab

if not __debug__:
    raise SystemExit('Assertions required')

CONFIG = ['-c', 'core.autocrlf=false', '-c', 'core.longpaths=true', '-c', 'core.symlinks=true']
READ = [*CONFIG, '-c', 'core.quotepath=false']
ADD = ['add', '--all', '--sparse', '--pathspec-from-file=-', '--pathspec-file-nul']
BRANCHES = ['--no-optional-locks', *CONFIG[:2], '-c', 'core.fsmonitor=false', *READ[2:],
            'for-each-ref', '--format=%(refname:short)', 'refs/heads']
OTHERS = ['ls-files', '--full-name', '--others', '--exclude-standard', '-z', '--', '.']
DIFF = ['diff-files', '--name-only', '-z', '--', '.']

with TemporaryDirectory() as tmp:
    lab = Lab(tmp)
    wt = lab.provision('opencode')
    other = lab.provision('other')
    data = lab.root / 'data'
    root = data / 'opencode/snapshot' / lab.git('rev-parse', 'HEAD')
    store = root / hashlib.sha1(bytes(wt)).hexdigest()
    lab.git('init', '-q', '--bare', str(store))
    (wt / 'sample').write_text('different staged')
    lab.git('add', 'sample', cwd=wt)
    (wt / 'sample').write_text('working file')
    (wt / 'note').write_text('untracked')
    env = dict(lab.guarded(wt), XDG_DATA_HOME=str(data))

    def target(path=store, work=wt):
        return ['--git-dir', str(path), '--work-tree', str(work)]

    def saved():
        return [lab.state_of(d) for d in (lab.repo, wt, other)], lab.git('show-ref')

    before = saved()

    def invoke(args, input_data=b'', *, reject=False, cwd=wt, overrides=None):
        p = subprocess.run(['git', *args], cwd=cwd, input=input_data, timeout=20,
                           env=dict(env, **(overrides or {})), capture_output=True)
        assert saved() == before, ('real checkout was changed', args)
        assert (p.returncode != 0) == reject, (args, p.returncode, p.stderr)
        if reject:
            assert b'denied' in p.stderr.lower(), p.stderr
        return p.stdout

    payload = b'sample\x00note\x00'
    # Run add first so the previous accidental redirect to the real index is observable.
    invoke([*CONFIG, *target(), *ADD], payload)
    tree = invoke([*target(), 'write-tree']).decode().strip()
    assert lab.git('--git-dir', str(store), 'show', tree + ':sample') == 'working file'
    assert lab.git('--git-dir', str(store), 'show', tree + ':note') == 'untracked'
    assert b'opencode/work' in invoke(BRANCHES).splitlines()
    # OpenCode also seeds its private index and reads the project's existing objects.
    alternate = store / 'objects/info/alternates'
    borrowed = str(lab.repo / '.git/objects') + '\n'
    alternate.write_text(borrowed)
    assert invoke([*CONFIG, *target(), 'cat-file', '--batch'],
                  (tree + ':sample\n').encode()).endswith(b'working file\n')
    remaining = invoke([*READ, *target(), *OTHERS]).split(b'\x00')
    assert b'note' not in remaining and b'.agend-managed' in remaining
    assert invoke([*READ, *target(), *DIFF]) == b''
    (wt / 'note').write_text('updated')
    assert invoke([*READ, *target(), *DIFF]) == b'note\x00'
    (lab.repo / '.git/info/exclude').write_text('ignore.me\n')
    assert invoke([*READ, *target(wt / '.git'), 'check-ignore', '--no-index', '--stdin', '-z'],
                  b'ignore.me\x00note\x00') == b'ignore.me\x00'
    invoke([*CONFIG, *target(), *ADD], payload)
    latest = invoke([*target(), 'write-tree']).decode().strip()
    assert latest != tree and lab.git('--git-dir', str(store), 'show', latest + ':note') == 'updated'
    assert (store / 'objects' / latest[:2] / latest[2:]).is_file()
    assert not (lab.repo / '.git/objects' / latest[:2] / latest[2:]).exists()
    assert lab.git('show', ':sample', cwd=wt) == 'different staged'
    assert not lab.git('ls-files', 'note', cwd=wt)

    # Invalid shapes must not silently fall back to staging in the real worktree.
    original = (store / 'index').read_bytes()
    sibling_store = root / hashlib.sha1(bytes(other)).hexdigest()
    lab.git('init', '-q', '--bare', str(sibling_store))
    for invalid in [
        [*BRANCHES, 'refs/tags'],
        [*CONFIG, *target(), 'cat-file', '--batch', '--filters'],
        [*CONFIG, '--git-dir=' + str(store), '--work-tree', str(wt), *ADD],
        [*CONFIG, *target(), 'add', '--all'],
        [*CONFIG, *target(), 'reset', '--hard'],
        [*target(), 'restore', '--worktree', '--', 'sample'],
        [*target(), 'checkout', '--', 'sample'],
        [*target(), 'branch', 'unexpected'],
        [*CONFIG, *target(), 'update-index', '--refresh'],
        [*CONFIG, *target(work=other), *ADD],
        [*CONFIG, *target(sibling_store), *ADD],
        [*CONFIG, *target(lab.repo / '.git'), *ADD],
        [*CONFIG, *target(), *ADD, '--force'],
        ['-c', 'core.ignorecase=true', *CONFIG, *target(), *ADD],
        [*READ, *target(), *DIFF, 'sample'],
        [*READ, *target(work=lab.repo), *DIFF],
        [*target(), 'write-tree', '--missing-ok'],
        [*READ, *target(lab.repo / '.git'), 'check-ignore', '--no-index', '--stdin', '-z'],
    ]:
        invoke(invalid, payload, reject=True)
    invoke([*CONFIG, *target(), *ADD], payload, reject=True, cwd=lab.repo)
    invoke([*CONFIG, *target(), *ADD], payload, reject=True, overrides={'AGENTIC_GIT_AGENT': 'missing'})
    for key, path in [('GIT_INDEX_FILE', lab.root / 'alternative-index'),
                      ('GIT_OBJECT_DIRECTORY', lab.repo / '.git/objects'),
                      ('GIT_COMMON_DIR', lab.repo / '.git'),
                      ('GIT_DIR', wt / '.git'), ('GIT_WORK_TREE', lab.repo)]:
        invoke([*CONFIG, *target(), *ADD], payload, reject=True, overrides={key: str(path)})
    assert not (lab.root / 'alternative-index').exists()
    for bad in [str(sibling_store / 'objects') + '\n', borrowed + borrowed, '../objects\n']:
        alternate.write_text(bad)
        invoke([*CONFIG, *target(), *ADD], payload, reject=True)
    alternate.unlink()
    for file in [alternate, store / 'index']:
        if file.exists():
            file.rename(store / 'kept')
        file.symlink_to(lab.repo / '.git/index')
        invoke([*CONFIG, *target(), *ADD], payload, reject=True)
        file.unlink()
        if (store / 'kept').exists():
            (store / 'kept').rename(file)
    (store / 'commondir').write_text(str(lab.repo / '.git'))
    invoke([*CONFIG, *target(), *ADD], payload, reject=True)
    (store / 'commondir').unlink()
    store.rename(root / 'saved')
    store.symlink_to(sibling_store, target_is_directory=True)
    invoke([*CONFIG, *target(), *ADD], payload, reject=True)
    assert not (sibling_store / 'index').exists()
    assert (root / 'saved/index').read_bytes() == original
    print('OpenCode inventory and staging isolated, unsafe targets refused')
