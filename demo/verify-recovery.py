"""Recovery checks for one CLI. Runs offline unless a sandbox probe is requested."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

DEMO = Path(__file__).resolve().parent
DEFAULT_BIN = DEMO.parent / 'target/release/agentic-git'
# Explicit list. Live CLI/model tests and machine-specific sandbox probes must
# never be picked up implicitly by a directory scan.
CHECKS = (
    'agent-session', 'branch-isolation', 'checkpoint',
    'clean', 'cli-report', 'doctor', 'draft-boundaries', 'draft-dispatch',
    'draft-dispatch-failure', 'draft-repair', 'draft-repair-failure',
    'draft-retry', 'draft-triage', 'drafts',
    'expect-oid', 'index', 'inventory', 'managed-recovery', 'opencode-store',
    'preview', 'prune', 'receipt', 'receipt-restore', 'ref-failure', 'restore-collisions', 'restore-plan', 'restore-result',
    'save', 'session-context',
    'session-lock', 'session-marker', 'session-setup', 'shared-branches', 'stat', 'temp-index', 'write-target',
)


def cases(binary, extended, agent_only=False):
    for name in ('agent-session',) if agent_only else CHECKS:
        yield name, [sys.executable, '-B', DEMO / f'check-{name}.py']
    if agent_only:
        return
    yield 'multi-agent', ['bash', DEMO / 'multi-agent' / 'verify.sh']
    yield 'worktree-isolation', ['bash', DEMO / 'worktree-isolation.sh', binary]
    yield 'recovery-demo', ['bash', DEMO / 'recovery-demo.sh']
    if extended:
        yield 'playground', ['bash', DEMO / 'playground.sh', '--scripted']
        yield 'reliability', [sys.executable, '-Bu', DEMO / 'reliability.py']


def child(cmd, env, timeout=300):
    with subprocess.Popen(cmd, env=env, cwd=env['HOME'], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                          errors='replace', start_new_session=True) as proc:
        try:
            output, _ = proc.communicate(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate()
            if isinstance(exc, KeyboardInterrupt):
                raise
            return 124, 'Timed out'
        return proc.returncode, output


# Required fields emitted by snapshots doctor in this checkout. A future
# additional check must also pass, even before this list is updated.
DOCTOR_CHECKS = {
    'binding', 'bound_worktree', 'git_environment', 'git_metadata', 'index',
    'no_bypass', 'objects', 'refs', 'shim_path', 'strict_mode',
    'temporary_files', 'worktree_id', 'worktree_metadata',
}
OPERATIONS = ('guarded', 'native', 'existing_identity')


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('duplicate JSON field')
    return obj


def valid_operation(row):
    """Check observed effects as well as the final stage reported for an operation."""
    stage, code, count = row['stage'], row['exit_code'], row['snapshots']
    if type(code) is not int or type(count) is not int or row['preserved'] is not (code != 0):
        return False
    if row['mode'] == 'native' or code:
        if any(k in row for k in ('preview_exit_code', 'undo_exit_code', 'recovered')):
            return False
    if count == 0 and 'snapshot_matches' in row:
        return False
    if row['mode'] == 'native':
        return count == 0 and stage == ('restored' if code == 0 else 'git_index_lock')
    if stage in ('snapshot_identity', 'snapshot_other'):
        return code != 0 and count == 0
    if count != 1 or row['snapshot_matches'] is not True:
        return False
    if code:
        return stage == 'git_index_lock'
    preview = row['preview_exit_code']
    if type(preview) is not int:
        return False
    if preview:
        return stage == 'preview_failed' and 'undo_exit_code' not in row and 'recovered' not in row
    undo = row['undo_exit_code']
    if type(undo) is not int:
        return False
    if undo:
        return stage == 'undo_failed' and 'recovered' not in row
    return stage == 'restored' and row['recovered'] is True


def preview_status(observation, *, receipt=False):
    """A read-only success cannot turn a failed write check into a pass."""
    code = observation['exit_code']
    if type(code) is not int or observation['unchanged'] is not True:
        raise ValueError('invalid preview controls')
    if code:
        if set(observation) != {'exit_code', 'unchanged'}:
            raise ValueError('unexpected success claims after failure')
        return 'unavailable'
    if (observation['matched'] is not True or observation['oid_mismatch_rejected'] is not True
            or type(observation['changed_paths']) is not int or observation['changed_paths'] != 2):
        raise ValueError('incomplete preview controls')
    if receipt and observation.get('sources') != ['checkpoint', 'save']:
        raise ValueError('missing receipt comparisons')
    return 'verified'


def native_result(code, output):
    """Accept only a complete diagnostic from codex-sandbox.py --require-native."""
    error = dict(status='diagnostic_error', exit_code=code, edit_started=None)
    if code not in (0, 1):
        return error
    try:
        rows = [json.loads(line, object_pairs_hook=unique_object) for line in output.splitlines()]
        by_mode = {row['mode']: row for row in rows}
        required = {'host', 'workspace-write', 'agent_preflight', *OPERATIONS, 'prerequisites'}
        if set(by_mode) != required or len(rows) != len(required):
            return error
        summary, entry = by_mode['prerequisites'], by_mode['agent_preflight']
        started = entry['edit_started']
        checks, operations = summary['failed_checks'], summary['failed_operations']
        for items in (checks, operations, entry['failed_checks']):
            if not isinstance(items, list) or not all(isinstance(v, str) and v.isidentifier() for v in items):
                return error
            if len(set(items)) != len(items):
                return error
        expected_start = not entry['failed_checks']
        if (summary['live_cli_tested'] is not False or started is not expected_start
                or type(entry['exit_code']) is not int or entry['exit_code'] != (0 if started else 78)):
            return error
        observed = set(entry['failed_checks'])
        for mode in ('host', 'workspace-write'):
            doctor = by_mode[mode]['doctor']
            detail = doctor['checks']
            if (doctor['mode'] != 'strict' or not isinstance(detail, dict)
                    or not DOCTOR_CHECKS.issubset(detail)):
                return error
            if any(v is not None and not isinstance(v, bool) for v in detail.values()):
                return error
            failed = {k for k, v in detail.items() if v is not True}
            passed = not failed
            if doctor['ok'] is not passed or (mode == 'host' and not passed):
                return error
            observed.update(failed)
        # The summary also includes a later doctor check after identity creation.
        if not observed.issubset(checks) or not all(valid_operation(by_mode[m]) for m in OPERATIONS):
            return error
        if operations != [m for m in OPERATIONS if by_mode[m]['stage'] != 'restored']:
            return error
        ready = code == 0
        expected = 'native_ready' if ready else 'native_unavailable'
        if summary['status'] != expected or ready != (not checks and not operations):
            return error
        result = dict(status=expected, exit_code=code, edit_started=started,
                      failed_checks=checks, failed_operations=operations)
        if 'checkpoint_preview' in summary:
            result['checkpoint_preview'] = preview_status(summary['checkpoint_preview'])
        if 'receipt_preview' in summary:
            if result.get('checkpoint_preview') != 'verified':
                return error
            result['receipt_preview'] = preview_status(summary['receipt_preview'], receipt=True)
        return result
    except (KeyError, TypeError, ValueError, RecursionError):
        return error


def verify(binary, extended, machine, require_codex=False, *, agent_only=False):
    rows = []
    with TemporaryDirectory(prefix='ag-verify-') as tmp:
        # Isolate this suite from existing sign-ins, Git settings, sessions
        # and bypass flags. Git push demonstrations only use local bare repos.
        env = dict(HOME=tmp, TMPDIR=tmp, PATH=os.environ['PATH'], GIT_ALLOW_PROTOCOL='file',
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
                   AGENTIC_GIT_BIN=str(binary), AGENTIC_GIT_TEST_BIN=str(binary))
        code, version = child([binary, 'version'], env, timeout=15)
        version = version.strip()
        if code or not version.startswith('agentic-git ') or not version.endswith(' (cli)'):
            raise ValueError('Expected the agentic-git CLI executable')
        for name, cmd in cases(binary, extended, agent_only):
            if not machine:
                print(f'Checking {name} ...', flush=True)
            start = monotonic()
            try:
                code, output = child(cmd, env)
            except OSError as exc:
                code, output = 1, str(exc)
            rows.append(dict(name=name, exit_code=code, seconds=round(monotonic() - start, 2)))
            if code:
                print(f'{name} failed (exit {code})\n{output[-2500:]}', file=sys.stderr)
            elif not machine and extended and name == 'reliability':
                print(output.rstrip())
        report = dict(ok=bool(rows) and all(r['exit_code'] == 0 for r in rows), version=version, checks=rows,
                      live_cli_tested=False)
        if agent_only:
            report['binary_sha256'] = hashlib.sha256(binary.read_bytes()).hexdigest()
        if require_codex:
            if not machine:
                print('Checking Codex workspace-write ...', flush=True)
            # Retain the selected executable and disposable HOME. No provider
            # credentials, bypass flags or custom Codex config are forwarded.
            probe_env = dict(env)
            if 'USER' in os.environ:
                probe_env['USER'] = os.environ['USER']
            try:
                code, output = child([sys.executable, '-B', DEMO / 'codex-sandbox.py',
                                      '--require-native'], probe_env)
            except OSError:
                code, output = 2, ''
            native = native_result(code, output)
            report.update(offline_ok=report['ok'], codex_native=native,
                          ok=report['ok'] and native['status'] == 'native_ready')
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binary', type=Path, default=DEFAULT_BIN,
                        help='CLI to test (defaults to target/release/agentic-git)')
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument('--extended', action='store_true',
                       help='also run the scripted playground, parallel recovery and large fixtures')
    scope.add_argument('--agent-only', action='store_true',
                       help='only check a noninteractive agent session with SHA-1 and SHA-256')
    parser.add_argument('--require-codex-native', action='store_true',
                        help='also require recovery in the local Codex workspace-write sandbox (no model)')
    parser.add_argument('--json', action='store_true', help='print one JSON summary')
    args = parser.parse_args()
    try:
        binary = args.binary.resolve(strict=True)
        if not binary.is_file() or not os.access(binary, os.X_OK):
            raise ValueError('Expected an executable file')
        report = verify(binary, args.extended, args.json, args.require_codex_native,
                        agent_only=args.agent_only)
    except (OSError, ValueError) as exc:
        print(f'Cannot start offline checks ({exc}). Build with cargo build --release --locked '
              'or pass --binary PATH.', file=sys.stderr)
        report = dict(ok=False, checks=[], live_cli_tested=False, error='setup')
        if args.require_codex_native:
            report.update(offline_ok=False, codex_native=dict(status='not_run', exit_code=None, edit_started=None))
    if args.agent_only:
        report['scope'] = 'agent-session'
    if args.json:
        print(json.dumps(report, sort_keys=True))
    elif report['checks']:
        passed = sum(row['exit_code'] == 0 for row in report['checks'])
        print(f"{report['version']} passed {passed}/{len(report['checks'])} offline checks.")
        if args.require_codex_native:
            native = report['codex_native']
            print('Codex workspace-write', native['status'], *native.get('failed_checks', []))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    sys.exit(main())
