"""Paired wall-clock measurement of opt-in index backups including the shim."""
from statistics import median
from tempfile import TemporaryDirectory
from time import monotonic
from reliability import Lab

if not __debug__:
    raise SystemExit('Assertions required')

with TemporaryDirectory() as tmp:
    lab = Lab(tmp, 9999)
    wt = lab.provision('alpha')
    timings = [[], []]
    for i in range(6):
        for enabled in (i % 2, 1 - i % 2):
            before = lab.refs()
            (wt / 'sample').write_text('staged')
            lab.git('add', 'sample', cwd=wt)
            (wt / 'sample').write_text('unstaged')
            env = dict(lab.guarded(wt), AGENTIC_GIT_BACKUP_INDEX=str(enabled))
            start = monotonic()
            lab.run('git', 'reset', '--hard', cwd=wt, env=env)
            timings[enabled].append((monotonic() - start) * 1000)
            ref, = lab.refs() - before
            assert lab.git('show', ref + ':sample') == 'unstaged'
            if enabled:
                assert lab.git('show', ref + '^2:sample') == 'staged'
    print('10000 files, median ms off/on', [round(median(t), 1) for t in timings])
