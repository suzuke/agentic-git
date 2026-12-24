"""Usage: python3 -B demo/profile-snapshot.py path/to/old/agentic-git [rounds]."""
import json
import sys
import time
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from reliability import Lab, BIN, GIT

def phases(path):
    commands = {}
    times = {}
    for line in path.read_text().splitlines():
        event = json.loads(line)
        if event['event'] == 'cmd_name':
            commands[event['sid']] = event['name']
        elif event['event'] == 'exit':
            name = commands.get(event['sid'])
            if name:
                times[name] = times.get(name, 0) + event['t_abs'] * 1000
    return {k: round(v, 2) for k,v in times.items()}

def compare(lab, old, reverse):
    wt = lab.provision('perf')
    env = lab.guarded(wt)
    link = lab.state / 'bin/git'
    assert link.is_symlink() and lab.root in link.parents
    times = {k: [] for k in ('git','old','new')}
    for i in range(6):
        trees = []
        sequence = ['git','old','new']
        sequence = sequence[i%3:] + sequence[:i%3]
        for name in (sequence[::-1] if (reverse + i) % 2 else sequence):
            link.unlink()
            link.symlink_to(old if name == 'old' else BIN)
            (wt / 'sample').write_text(f'dirty-{i}')
            before = lab.refs()
            start = time.monotonic()
            lab.run(GIT if name == 'git' else 'git','reset','--hard',cwd=wt,
                    env=lab.env if name == 'git' else env)
            times[name].append((time.monotonic()-start)*1000)
            assert (wt / 'sample').read_text() == 'baseline'
            if name != 'git':
                ref, = lab.refs() - before
                assert lab.git('show',ref+':sample') == f'dirty-{i}'
                trees.append(lab.git('rev-parse',ref+'^{tree}'))
        assert len(set(trees)) == 1
    for name, binary in [('old',old),('new',BIN)]:
        link.unlink()
        link.symlink_to(binary)
        trace = lab.root / name
        (wt / 'sample').write_text('profile')
        lab.run('git','reset','--hard',cwd=wt,env=dict(env,GIT_TRACE2_EVENT=str(trace)))
        print(name, phases(trace))
    t = {k:round(median(v),2) for k,v in times.items()}
    print(t)
    return t['old']-t['git'], t['new']-t['git']

if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('assertions required')
    rounds = []
    for i in range(int(sys.argv[2]) if len(sys.argv)>2 else 3):
        with TemporaryDirectory() as tmp:
            rounds.append(compare(Lab(tmp,9999),Path(sys.argv[1]).resolve(strict=True),i))
    a,b = map(median,zip(*rounds))
    print('median added ms',round(a,2),round(b,2),'reduction %',round(100*(1-b/a),2))
