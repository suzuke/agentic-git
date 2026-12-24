"""Classify the disposable fixture. Never read shell history or run a suggested action."""
import json
import os
from pathlib import Path
import stat
import subprocess as sp
import sys


BASE = b'def solve():\n    pass  # TODO\n'
EDITED = BASE + b'# SAVE ME\n'


def read(*args):
    return sp.run(args, check=True, timeout=5, stdin=sp.DEVNULL, stdout=sp.PIPE,
                  stderr=sp.DEVNULL, env=dict(os.environ, GIT_OPTIONAL_LOCKS='0',
                                             GIT_NO_REPLACE_OBJECTS='1')).stdout


def denied(home):
    # Only the existing demo audit event tells us that the expected refusal happened.
    events = home / 'fleet_events.jsonl'
    if not events.is_file() or events.is_symlink():
        return False
    with events.open(encoding='utf-8') as stream:
        for line in stream:
            event = json.loads(line)
            if (event.get('agent') == 'playground' and event.get('event') == 'deny'
                    and event.get('subcommand') == 'checkout'
                    and "cannot switch to 'main'" in event.get('reason', '')):
                return True
    return False


def state(root, home, git, cli, skip_branch, saw_loss):
    if Path.cwd() != root or root != home / 'worktrees/playground/demo/playground':
        return 'outside'
    if (any(k in os.environ for k in ('GIT_DIR', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE',
                                      'GIT_WORK_TREE', 'GIT_OBJECT_DIRECTORY'))
            or os.environ.get('AGENTIC_GIT_HOME') != str(home)
            or os.environ.get('AGENTIC_GIT_REAL_GIT') != git):
        return 'check'
    solver = root / 'solver.py'
    if not solver.exists() or solver.is_symlink():
        return 'unexpected'
    info = solver.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o111
            or info.st_size > len(EDITED)):
        return 'unexpected'
    data = solver.read_bytes()
    if (data not in (BASE, EDITED)
            or read(git, 'branch', '--show-current').strip() != b'demo/playground'
            or read(git, 'show', ':solver.py') != BASE):
        return 'unexpected'

    # A misspelled pathspec can create a snapshot before Git fails. Only
    # count the edit as back if an earlier prompt actually saw it missing.
    if data == EDITED:
        if saw_loss:
            return 'done'
        if not json.loads(read(cli, 'snapshots', 'doctor', '--json'))['ok']:
            return 'check'
        return 'discard'

    results = json.loads(read(cli, 'snapshots', 'list', '--json'))
    rows = [r for r in results if r['worktree'] == 'current']
    if not rows:
        if saw_loss:
            return 'missing'
        if not skip_branch and not denied(home):
            return 'branch'
        return 'edit'

    # Only guide a choice when every offered version has the exercise's scope.
    # Bound the work on each prompt after repeated failed native Git commands.
    if len(rows) > 3:
        return 'multiple'
    for row in rows:
        if (row['op'] != 'restore' or row['who'] != 'playground'
                or read(git, 'cat-file', 'blob', row['oid'] + ':solver.py') != EDITED):
            return 'unexpected'
        plan = json.loads(read(cli, 'snapshots', 'restore', row['ref'], '--expect-oid', row['oid'],
                               '--dry-run', '--json'))
        if (plan['repo'] != str(root) or plan['paths'] != ['solver.py']
                or plan['mode'] != 'worktree' or plan['oid'] != row['oid']):
            return 'unexpected'
    return 'recover' if len(rows) == 1 else 'choose'


if __name__ == '__main__':
    try:
        print(state(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3], sys.argv[4],
                    sys.argv[5] == '1', sys.argv[6] == '1'))
    except (OSError, sp.SubprocessError, KeyError, TypeError, ValueError):
        print('check')
