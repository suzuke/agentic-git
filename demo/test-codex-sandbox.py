"""Offline controls for the sandbox diagnostic. Never launch a provider CLI."""
from copy import deepcopy
import importlib.util
import io
import json
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from reliability import Lab

spec = importlib.util.spec_from_file_location('sandbox_control', Path(__file__).with_name('codex-sandbox.py'))
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
native_result = runpy.run_path(str(Path(__file__).with_name('verify-recovery.py')))['native_result']


def summary(code, rows):
    return native_result(code, '\n'.join(json.dumps(row) for row in rows))


class SandboxControl(unittest.TestCase):
    def test_local_fixture_can_recover_both_edits(self):
        with TemporaryDirectory() as tmp:
            rows = probe.diagnose(Lab(tmp), [])
        result = {row['mode']: row for row in rows}
        self.assertEqual(result['prerequisites']['status'], 'native_ready')
        self.assertEqual(summary(0, rows)['checkpoint_preview'], 'verified')
        self.assertEqual(summary(0, rows)['receipt_preview'], 'verified')
        self.assertFalse(result['prerequisites']['live_cli_tested'])
        self.assertTrue(result['agent_preflight']['edit_started'])
        self.assertEqual(result['agent_preflight']['exit_code'], 0)
        for name in ('guarded', 'existing_identity'):
            self.assertTrue(result[name]['snapshot_matches'])
            self.assertEqual(result[name]['preview_exit_code'], 0)
            self.assertTrue(result[name]['recovered'])
            self.assertEqual(result[name]['undo_exit_code'], 0)
        self.assertEqual(result['native']['snapshots'], 0)
        # Check the runner against the real successful report, including
        # preview and undo, without requiring an installed provider CLI.
        self.assertEqual(summary(0, rows)['status'], 'native_ready')

        # Hold the success summary unchanged and perturb one real observation.
        # Each required check must remain present, boolean and passing.
        for mode in ('host', 'workspace-write'):
            for name in result[mode]['doctor']['checks']:
                for bad in (None, False, 1, 'missing'):
                    with self.subTest(mode=mode, field=name, bad=bad):
                        changed = deepcopy(result)
                        checks = changed[mode]['doctor']['checks']
                        if bad == 'missing':
                            del checks[name]
                        else:
                            checks[name] = bad
                        self.assertEqual(summary(0, changed.values())['status'], 'diagnostic_error')
        for mode, name, bad in [
                ('agent_preflight', 'failed_checks', ['worktree_metadata']),
                ('guarded', 'snapshots', 0), ('guarded', 'preserved', True),
                ('native', 'snapshots', 1), ('existing_identity', 'preview_exit_code', False),
                ('existing_identity', 'undo_exit_code', False)]:
            with self.subTest(mode=mode, field=name, bad=bad):
                changed = deepcopy(result)
                changed[mode][name] = bad
                self.assertEqual(summary(0, changed.values())['status'], 'diagnostic_error')
        text = '\n'.join(json.dumps(row) for row in rows)
        key = '"worktree_metadata": true'
        self.assertIn(key, text)
        duplicate = text.replace(key, '"worktree_metadata": false, ' + key, 1)
        self.assertEqual(native_result(0, duplicate)['status'], 'diagnostic_error')

    def test_lost_checkpoint_receipt_cannot_verify_preview(self):
        with TemporaryDirectory() as tmp:
            wrapper = Path(tmp) / 'drop-receipt'
            wrapper.write_text('#!/bin/sh\nunset AGENTIC_GIT_CHECKPOINT_OID\nexec "$@"\n')
            wrapper.chmod(0o700)
            self.assertEqual(probe.checkpoint_preview(Lab(tmp), [wrapper]),
                             (dict(exit_code=78, unchanged=True), None))

    def test_file_access_is_independent_of_version_preview(self):
        with TemporaryDirectory() as tmp:
            wrapper = Path(tmp) / 'no-receipts'
            wrapper.write_text('#!/bin/sh\nif test "$4" = inspect-files; then exit 13; fi\nexec "$@"\n')
            wrapper.chmod(0o700)
            preview, receipts = probe.checkpoint_preview(Lab(tmp), [wrapper])
            self.assertTrue(preview['matched'])
            self.assertEqual(receipts, dict(exit_code=13, unchanged=True))

    def test_snapshot_without_undo_cannot_pass(self):
        # A local command prefix denies only the undo step. All Git and shim
        # operations still run against the real disposable linked checkout.
        with TemporaryDirectory() as tmp:
            wrapper = Path(tmp) / 'local-control'
            wrapper.write_text('''#!/bin/sh
case " $* " in *" --apply "*) exit 23;; esac
exec "$@"
''')
            wrapper.chmod(0o700)
            rows = probe.diagnose(Lab(tmp), [wrapper])
        self.assertEqual(rows[-1]['status'], 'native_unavailable')
        self.assertEqual(rows[-1]['failed_operations'], ['guarded', 'existing_identity'])
        failures = [row for row in rows if row.get('stage') == 'undo_failed']
        self.assertEqual([row['undo_exit_code'] for row in failures], [23, 23])
        self.assertEqual(summary(1, rows)['status'], 'native_unavailable')

    def test_setup_cannot_write_if_the_actual_shell_drops_settings(self):
        for scrub, reason in [('unset AGENTIC_GIT_BIN', 'launcher_cli'),
                              ('export PATH=/usr/bin:/bin', 'shim_path')]:
            with self.subTest(reason=reason), TemporaryDirectory() as tmp:
                wrapper = Path(tmp) / 'child-environment'
                wrapper.write_text(f'#!/bin/sh\nif [ "$1" = sh ]; then {scrub}; fi\nexec "$@"\n')
                wrapper.chmod(0o700)
                rows = probe.diagnose(Lab(tmp), [wrapper])
                entry, = [r for r in rows if r['mode'] == 'agent_preflight']
                self.assertEqual(entry['exit_code'], 78)
                self.assertFalse(entry['edit_started'])
                self.assertIn(reason, entry['failed_checks'])
                self.assertIn(reason, rows[-1]['failed_checks'])
                self.assertEqual(rows[-1]['status'], 'native_unavailable')
                self.assertEqual(rows[-1]['failed_operations'], [])

    def test_missing_preview_stops_before_apply(self):
        with TemporaryDirectory() as tmp:
            wrapper = Path(tmp) / 'block-preview'
            wrapper.write_text('''#!/bin/sh
case " $* " in *" --dry-run "*) exit 24;; esac
exec "$@"
''')
            wrapper.chmod(0o700)
            rows = probe.diagnose(Lab(tmp), [wrapper])
        self.assertEqual(rows[-1]['status'], 'native_unavailable')
        failures = [r for r in rows if r.get('stage') == 'preview_failed']
        self.assertEqual([r['preview_exit_code'] for r in failures], [24, 24])
        self.assertTrue(all('undo_exit_code' not in r for r in failures))

    def exercise(self, args, status, error=None):
        with patch.object(probe, 'diagnose', return_value=[dict(status=status)], side_effect=error), \
                patch.object(probe, 'Lab'), patch('sys.stdout', new_callable=io.StringIO) as stream:
            code = probe.main(args)
        self.assertNotIn('private-data', stream.getvalue())
        self.assertEqual(json.loads(stream.getvalue())['status'], status)
        return code

    def test_exit_codes(self):
        self.assertEqual(self.exercise([], 'native_unavailable'), 0)
        self.assertEqual(self.exercise(['--require-native'], 'native_unavailable'), 1)
        self.assertEqual(self.exercise(['--require-native'], 'native_ready'), 0)
        for args in ([], ['--require-native']):
            self.assertEqual(self.exercise(args, 'diagnostic_error', OSError('private-data')), 2)


if __name__ == '__main__':
    unittest.main()
