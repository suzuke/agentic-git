#!/usr/bin/python3 -IB
"""Check this local agentic-git bundle without a model or user input."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import sys

# The packaged entry point is named "verify". Fix the set of paths here,
# rather than reading arbitrary paths from a possibly damaged checksum file.
FILES = (
    'bin/agentic-git', 'verify', 'checks/check-agent-session.py', 'checks/reliability.py',
    'checks/verify-recovery.py', 'checks/codex-sandbox.py', 'README.md', 'LICENSE', 'NOTICE',
)


def manifest(read):
    return ''.join(f'{hashlib.sha256(read(name)).hexdigest()}  {name}\n' for name in FILES).encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--require-codex-native', action='store_true',
                        help='also require local Codex workspace-write recovery')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    binary = root / 'bin/agentic-git'

    def read(name):
        path = root / name
        if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
            raise ValueError(name)
        return path.read_bytes()

    try:
        if read('SHA256SUMS') != manifest(read) or not os.access(binary, os.X_OK):
            raise ValueError('bundle')
    except (OSError, ValueError):
        report = dict(ok=False, scope='agent-session', error='integrity', checks=[], live_cli_tested=False)
        if args.require_codex_native:
            report.update(offline_ok=False, codex_native=dict(status='not_run', exit_code=None, edit_started=None))
        print(json.dumps(report, sort_keys=True))
        return 1

    runner = root / 'checks/verify-recovery.py'
    sys.argv = [str(runner), '--binary', str(binary), '--agent-only', '--json']
    if args.require_codex_native:
        sys.argv.append('--require-codex-native')
    return runpy.run_path(str(runner))['main']()


if __name__ == '__main__':
    sys.exit(main())
