"""Check the offline runner's binary selection, scope and failure handling."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile
import unittest
from unittest.mock import patch

RUNNER = Path(__file__).with_name('verify-recovery.py').resolve()
spec = importlib.util.spec_from_file_location('verify_recovery', RUNNER)
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)


class OfflineRunner(unittest.TestCase):
    def test_default_scope(self):
        cases = list(verify.cases(verify.DEFAULT_BIN, False))
        # Only the study replay needs a separate frozen data set. Every
        # self-contained Git check, including all draft checks, must run.
        scripts = {p.stem[6:] for p in RUNNER.parent.glob('check-*.py')}
        self.assertEqual(scripts, set(verify.CHECKS) | {'draft-study'})
        self.assertNotIn('draft-study', dict(cases))
        self.assertTrue({'drafts', 'draft-boundaries', 'draft-dispatch',
                         'draft-dispatch-failure', 'draft-repair',
                         'draft-repair-failure', 'draft-retry', 'draft-triage'} <= set(dict(cases)))
        self.assertEqual(len(cases), len(verify.CHECKS) + 3)
        self.assertIn('agent-session', dict(cases))
        self.assertIn('multi-agent', dict(cases))
        self.assertFalse(any('live-cli.py' in str(cmd) or 'codex-sandbox.py' in str(cmd)
                             for _, cmd in verify.cases(verify.DEFAULT_BIN, True)))

    def test_failure_is_reported_and_later_checks_still_run(self):
        def tests(binary, extended, agent_only):
            self.assertFalse(agent_only)
            yield 'fails', [sys.executable, '-c', 'raise SystemExit(27)']
            yield 'later', [sys.executable, '-c',
                            'import os,sys; assert os.environ["AGENTIC_GIT_TEST_BIN"]==sys.argv[1]; '
                            'assert os.environ["AGENTIC_GIT_BIN"]==sys.argv[1]; '
                            'assert "AGENTIC_GIT_BYPASS" not in os.environ; '
                            'assert "OPENAI_API_KEY" not in os.environ', binary]

        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / 'test cli'
            binary.write_text("#!/bin/sh\necho 'agentic-git fixture (cli)'\n")
            binary.chmod(0o700)
            with patch.object(verify, 'cases', tests), patch.dict(os.environ, {
                    'AGENTIC_GIT_BYPASS': '1', 'OPENAI_API_KEY': 'synthetic'}), \
                    patch('sys.stderr'):
                report = verify.verify(binary, False, True)
        self.assertFalse(report['ok'])
        self.assertFalse(report['live_cli_tested'])
        self.assertEqual([r['exit_code'] for r in report['checks']], [27, 0])

    def test_agent_only_selects_the_noninteractive_client(self):
        entries = list(verify.cases(verify.DEFAULT_BIN, False, agent_only=True))
        self.assertEqual(entries, [('agent-session', [sys.executable, '-B',
                                                      RUNNER.parent / 'check-agent-session.py'])])
        with tempfile.TemporaryDirectory() as tmp:
            cmd = [sys.executable, '-B', RUNNER, '--agent-only', '--json', '--binary', Path(tmp) / 'absent']
            p = sp.run(cmd, cwd=tmp, capture_output=True, timeout=10)
            self.assertEqual(p.returncode, 1)
            self.assertEqual(json.loads(p.stdout)['scope'], 'agent-session')
            p = sp.run([*cmd, '--extended'], cwd=tmp, capture_output=True, timeout=10)
            self.assertEqual(p.returncode, 2)
            self.assertFalse(p.stdout)

    def test_missing_binary_fails_without_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = sp.run([sys.executable, '-B', RUNNER, '--json', '--binary', Path(tmp) / 'absent'],
                       cwd=tmp, text=True, capture_output=True, timeout=10)
        self.assertEqual(p.returncode, 1)
        report = json.loads(p.stdout)
        self.assertFalse(report['ok'])
        self.assertEqual(report['checks'], [])
        self.assertEqual(report['error'], 'setup')

    def test_unrelated_binary_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / 'wrong version'
            exe.write_text("#!/bin/sh\necho 'another program'\n")
            exe.chmod(0o700)
            p = sp.run([sys.executable, '-B', RUNNER, '--json', '--binary', exe],
                       cwd=tmp, text=True, capture_output=True, timeout=10)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(json.loads(p.stdout), dict(ok=False, checks=[], live_cli_tested=False,
                                                  error='setup'))

    def test_hung_child_has_timeout_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, message = verify.child([sys.executable, '-c', 'import time; time.sleep(30)'],
                                         dict(HOME=tmp, PATH=os.environ['PATH']), timeout=0.25)
        self.assertEqual((code, message), (124, 'Timed out'))


class CodexGate(unittest.TestCase):
    def fixture(self, ready=True):
        host = dict.fromkeys(verify.DOCTOR_CHECKS, True)
        sandbox = dict(host, worktree_metadata=ready)
        rows = [
            dict(mode='host', doctor=dict(mode='strict', ok=True, checks=host)),
            dict(mode='workspace-write', doctor=dict(mode='strict', ok=ready, checks=sandbox)),
            dict(mode='agent_preflight', edit_started=ready, exit_code=0 if ready else 78,
                 failed_checks=[] if ready else ['worktree_metadata']),
        ]
        for mode in ('guarded', 'native', 'existing_identity'):
            row = dict(mode=mode, stage='restored' if ready else 'git_index_lock',
                       exit_code=0 if ready else 128, preserved=not ready,
                       snapshots=0 if mode == 'native' else 1)
            if mode != 'native':
                row.update(snapshot_matches=True)
            if ready and mode != 'native':
                row.update(preview_exit_code=0, undo_exit_code=0, recovered=True)
            rows.append(row)
        rows.append(dict(mode='prerequisites', live_cli_tested=False,
                         status='native_ready' if ready else 'native_unavailable',
                         failed_checks=[] if ready else ['worktree_metadata'],
                         failed_operations=[] if ready else ['guarded', 'native', 'existing_identity']))
        return rows

    def lines(self, rows):
        return '\n'.join(map(json.dumps, rows))

    def report(self, offline, native, requested=True):
        calls = []
        binary = Path('/example path/bin/agentic-git')

        def fake_child(cmd, env, timeout=300):
            if cmd == [binary, 'version']:
                return 0, 'agentic-git fixture (cli)'
            if cmd == ['offline']:
                return offline, ''
            self.assertEqual(cmd[-2:], [RUNNER.parent / 'codex-sandbox.py', '--require-native'])
            self.assertEqual(env['AGENTIC_GIT_TEST_BIN'], str(binary))
            self.assertEqual(env['HOME'], env['TMPDIR'])
            self.assertNotIn('OPENAI_API_KEY', env)
            self.assertNotIn('AGENTIC_GIT_BYPASS', env)
            self.assertNotIn('CODEX_HOME', env)
            calls.append(cmd)
            return native

        with patch.object(verify, 'cases', return_value=[('offline', ['offline'])]), \
                patch.object(verify, 'child', side_effect=fake_child), patch('sys.stderr'), \
                patch.dict(os.environ, OPENAI_API_KEY='fake', AGENTIC_GIT_BYPASS='1', CODEX_HOME='/fake'):
            result = verify.verify(binary, True, True, require_codex=requested)
        self.assertEqual(len(calls), int(requested))
        self.assertFalse(result['live_cli_tested'])
        return result

    def test_offline_default_does_not_invoke_codex(self):
        result = self.report(0, None, requested=False)
        self.assertTrue(result['ok'])
        self.assertEqual(set(result), {'checks', 'ok', 'version', 'live_cli_tested'})

    def test_both_results_are_required_and_reported(self):
        for offline in (0, 27):
            for ready in (True, False):
                result = self.report(offline, (int(not ready), self.lines(self.fixture(ready))))
                self.assertEqual(result['ok'], not offline and ready)
                self.assertEqual(result['offline_ok'], not offline)
                self.assertEqual(result['codex_native']['edit_started'], ready)
                self.assertEqual(result['codex_native']['status'],
                                 'native_ready' if ready else 'native_unavailable')

    def test_preview_success_never_upgrades_native_access(self):
        rows = self.fixture(ready=False)
        result = dict(exit_code=0, unchanged=True, matched=True, changed_paths=2,
                      oid_mismatch_rejected=True)
        rows[-1]['checkpoint_preview'] = result
        report = self.report(0, (1, self.lines(rows)))
        self.assertFalse(report['ok'])
        self.assertEqual(report['codex_native']['status'], 'native_unavailable')
        self.assertEqual(report['codex_native']['checkpoint_preview'], 'verified')
        for wrong in [dict(result, unchanged=False), dict(result, matched=1),
                      dict(result, exit_code=False), dict(result, exit_code=24),
                      dict(result, changed_paths=2.0), dict(result, oid_mismatch_rejected=False),
                      {}, None]:
            rows[-1]['checkpoint_preview'] = wrong
            self.assertEqual(verify.native_result(1, self.lines(rows))['status'], 'diagnostic_error')
        rows[-1]['checkpoint_preview'] = dict(exit_code=24, unchanged=True)
        self.assertEqual(verify.native_result(1, self.lines(rows))['checkpoint_preview'], 'unavailable')

    def test_receipt_preview_requires_both_sources_and_a_matching_control(self):
        preview = dict(exit_code=0, unchanged=True, matched=True, changed_paths=2,
                       oid_mismatch_rejected=True)
        success = dict(preview, sources=['checkpoint', 'save'])
        for ready in (True, False):
            rows = self.fixture(ready)
            code = int(not ready)
            rows[-1]['receipt_preview'] = success
            self.assertEqual(verify.native_result(code, self.lines(rows))['status'], 'diagnostic_error')
            rows[-1]['checkpoint_preview'] = preview
            result = verify.native_result(code, self.lines(rows))
            self.assertEqual(result['receipt_preview'], 'verified')
            self.assertEqual(result['status'], 'native_ready' if ready else 'native_unavailable')
            for wrong in [preview, dict(success, sources=['save', 'save']),
                          dict(success, exit_code=1), dict(success, unchanged=False),
                          dict(success, oid_mismatch_rejected=False)]:
                rows[-1]['receipt_preview'] = wrong
                self.assertEqual(verify.native_result(code, self.lines(rows))['status'], 'diagnostic_error')
            rows[-1]['receipt_preview'] = dict(exit_code=13, unchanged=True)
            result = verify.native_result(code, self.lines(rows))
            self.assertEqual(result['receipt_preview'], 'unavailable')
            self.assertEqual(result['checkpoint_preview'], 'verified')
            rows[-1]['checkpoint_preview'] = dict(exit_code=78, unchanged=True)
            self.assertEqual(verify.native_result(code, self.lines(rows))['status'], 'diagnostic_error')

    def test_missing_or_inconsistent_evidence_cannot_pass(self):
        valid = self.fixture()
        incomplete = self.fixture()
        del incomplete[3]['undo_exit_code']
        incorrect = self.fixture()
        incorrect[5]['recovered'] = False
        cases = [(0, 'private data'), (124, 'timeout'), (2, 'private data'),
                 (0, self.lines(valid[1:])), (0, self.lines(valid + valid[:1])),
                 (1, self.lines(valid)), (0, self.lines(incomplete)), (0, self.lines(incorrect))]
        for native in cases:
            result = self.report(0, native)
            self.assertFalse(result['ok'])
            self.assertEqual(result['codex_native']['status'], 'diagnostic_error')
            self.assertNotIn('private data', json.dumps(result))

    def test_success_requires_consistent_checks_and_effects(self):
        for index, path, bad in [
            (0, 'doctor.mode', 'off'), (0, 'doctor.checks', {}),
            (1, 'doctor.checks.worktree_metadata', False), (1, 'doctor.checks.index', None),
            (1, 'doctor.checks.refs', 1), (1, 'doctor.checks.unknown', False),
            (2, 'failed_checks', ['worktree_metadata']), (2, 'exit_code', False),
            (3, 'snapshots', 0), (3, 'preserved', True), (4, 'snapshots', 1),
            (4, 'snapshot_matches', True), (4, 'recovered', True),
            (4, 'exit_code', False), (5, 'snapshots', True), (5, 'undo_exit_code', False),
        ]:
            with self.subTest(row=index, field=path, value=bad):
                rows = self.fixture()
                obj = rows[index]
                *keys, last = path.split('.')
                for key in keys:
                    obj = obj[key]
                obj[last] = bad
                self.assertEqual(verify.native_result(0, self.lines(rows))['status'], 'diagnostic_error')

    def test_missing_check_and_duplicate_json_fields_are_invalid(self):
        rows = self.fixture()
        del rows[1]['doctor']['checks']['index']
        duplicate = self.lines(self.fixture()).replace('"ok": true', '"ok": false, "ok": true', 1)
        for text in (self.lines(rows), duplicate):
            self.assertEqual(verify.native_result(0, text)['status'], 'diagnostic_error')

    def test_inconsistent_failures_dont_claim_a_specific_cause(self):
        for index, key, bad in [(2, 'exit_code', 0), (3, 'snapshots', 0), (4, 'preserved', False),
                                (5, 'recovered', True), (5, 'undo_exit_code', 0),
                                (-1, 'failed_operations', ['native']), (-1, 'failed_checks', []),
                                (-1, 'failed_checks', ['worktree_metadata', 'worktree_metadata'])]:
            rows = self.fixture(ready=False)
            rows[index][key] = bad
            self.assertEqual(verify.native_result(1, self.lines(rows))['status'], 'diagnostic_error')

    def test_no_sandbox_on_missing_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = sp.run([sys.executable, '-B', RUNNER, '--json', '--require-codex-native',
                        '--binary', Path(tmp) / 'absent'], text=True, capture_output=True, timeout=10)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(json.loads(p.stdout)['codex_native']['status'], 'not_run')


if __name__ == '__main__':
    unittest.main()
