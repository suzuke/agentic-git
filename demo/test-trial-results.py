"""Offline tests. No real users, result discovery, network, or provider CLIs."""
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


results = load_script('trial-results')
trial = load_script('recovery-trial')
GOOD = dict(schema=1, mode='guided', complete=True, report_recovered=True, notes_recovered=True,
            protected_state_intact=True, wrong_worktree_choices=0, previews=1, applications=1,
            selections=3, extra_selections=0, seconds=8.5)
QUIT = dict(GOOD, complete=False, notes_recovered=False, report_recovered=False, applications=0,
            previews=0, selections=1, wrong_worktree_choices=1, extra_selections=None, seconds=2)
AUTO = dict(mode='self_test', scenarios=3, ok=True, participant_count=0)
SCRIPT = dict(GOOD, mode='scripted', seconds=None)
ERROR = dict(schema=2, mode='scripted', attempt='a'*32, failure='protection')


class Results(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.n = 0

    def save(self, data):
        self.n += 1
        path = self.root / f'private-input-{self.n}.json'
        path.write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
        return path

    def cli(self, *paths, code=0):
        p = sp.run([sys.executable, '-B', results.__file__, '--json', *paths], cwd=self.root,
                   capture_output=True, timeout=10, text=True)
        self.assertEqual(p.returncode, code, p.stderr)
        self.assertEqual(p.stderr, '')
        self.assertNotIn('private-', p.stdout)
        self.assertNotIn(str(self.root), p.stdout)
        self.assertNotIn('a'*32, p.stdout)
        return json.loads(p.stdout)

    def test_no_discovery_or_inferred_people(self):
        self.save(GOOD)
        self.assertEqual(self.cli(code=3)['inputs'], 0)
        data = self.cli(self.save(AUTO), self.save(SCRIPT), code=3)
        self.assertEqual((data['self_tests'], data['scripted'], data['guided']), (1, 1, 0))
        self.assertIsNone(data['completion_rate'])
        self.assertIsNone(data['unique_participants'])

    def test_completed_medians_and_all_wrong_choices(self):
        slow = dict(GOOD, previews=4, applications=2, wrong_worktree_choices=2, selections=10,
                    extra_selections=7, seconds=15)
        data = self.cli(*(self.save(row) for row in (slow, QUIT, GOOD, AUTO, SCRIPT)))
        self.assertEqual((data['guided'], data['completed'], data['completion_rate']), (3, 2, 2/3))
        self.assertEqual(data['median_seconds_completed'], 11.75)
        self.assertEqual(data['median_extra_selections_completed'], 3.5)
        self.assertEqual((data['wrong_worktree_choices'], data['wrong_worktree_runs']), (3, 2))
        self.assertIsNone(data['unique_participants'])

    def test_zero_completions_is_distinct_from_no_data(self):
        partial = dict(GOOD, complete=False, notes_recovered=False, extra_selections=None)
        data = self.cli(self.save(QUIT), self.save(partial))
        self.assertEqual(data['completion_rate'], 0)
        self.assertIsNone(data['median_seconds_completed'])
        self.assertIsNone(data['median_extra_selections_completed'])

    def test_new_attempts_do_not_collapse_identical_measurements(self):
        a, b = self.root / 'a', self.root / 'b'
        with patch('sys.stdout', new_callable=io.StringIO):
            self.assertTrue(trial.save_result(a, GOOD))
            self.assertTrue(trial.save_result(b, GOOD))
        x, y = json.loads(a.read_bytes()), json.loads(b.read_bytes())
        self.assertNotEqual(x['attempt'], y['attempt'])
        os.link(a, self.root / 'copy')
        data = self.cli(a, b, a, self.root / 'copy', self.save(dict(reversed(list(x.items())))))
        self.assertEqual((data['guided'], data['duplicate_rows'], data['legacy_rows']), (2, 3, 0))
        self.assertNotIn(x['attempt'], json.dumps(data))

    def test_legacy_dedupes_by_values(self):
        data = self.cli(self.save(QUIT), self.save(dict(QUIT, seconds=2.0)))
        self.assertEqual((data['guided'], data['duplicate_rows'], data['legacy_rows']), (1, 1, 1))

    def test_conflicting_attempts_are_excluded_in_both_orders(self):
        a = self.save(dict(GOOD, schema=2, attempt='a'*32))
        b = self.save(dict(QUIT, schema=2, attempt='a'*32))
        self.assertEqual(self.cli(a, b, code=2), self.cli(b, a, code=2))
        data = self.cli(a, self.save(ERROR), code=1)
        self.assertEqual((data['guided'], data['invalid_positions'], data['protection_failures']),
                         (0, [1, 2], 1))

    def test_review_on_errors_even_if_scripted(self):
        for row in (dict(GOOD, protected_state_intact=False), ERROR, dict(ERROR, failure='exercise')):
            data = self.cli(self.save(GOOD), self.save(row), code=1)
            self.assertIsNone(data['completion_rate'])
            self.assertIsNone(data['median_seconds_completed'])
            self.assertEqual(data['protection_failures'] + data['exercise_errors'], 1)

    def test_exit_after_protection_failure_saves_minimal_signal(self):
        dest = self.root / 'failure.json'
        # The final invariant must still be checked after the user quits.
        with patch.object(trial, 'Lab'), patch.object(
                trial, 'prepare', return_value=(self.root, self.root, {}, lambda: False)), \
                patch('builtins.input', return_value='q'), patch.object(sys.stdin, 'isatty', return_value=True), \
                patch.object(sys, 'argv', ['trial', '--save', str(dest)]), \
                patch('sys.stdout', new_callable=io.StringIO), patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(trial.main(), 2)
        row = results.read_row(dest)
        self.assertEqual(set(row), {'schema', 'attempt', 'mode', 'failure'})
        self.assertEqual((row['mode'], row['failure']), ('guided', 'protection'))
        self.assertEqual(self.cli(dest, code=1)['protection_failures'], 1)

    def test_environment_failure_does_not_export_diagnostics(self):
        dest = self.root / 'failure.json'
        with patch.object(trial, 'Lab', side_effect=RuntimeError('private-diagnostic')), \
                patch.object(sys, 'argv', ['trial', '--save', str(dest)]), \
                patch('sys.stdout', new_callable=io.StringIO) as out, \
                patch('sys.stderr', new_callable=io.StringIO) as err:
            self.assertEqual(trial.main(), 2)
        self.assertNotIn('private-', out.getvalue() + err.getvalue() + dest.read_text())
        self.assertEqual(self.cli(dest, code=1)['exercise_errors'], 1)

    def test_invalid_inputs_are_localized_without_echo(self):
        bad = [b'{', b'\xff', b'['*1500+b']'*1500, b' '*9000, b'{"mode":1,"mode":2}', [],
               dict(GOOD, account='private-value'), dict(GOOD, seconds=float('nan')),
               dict(GOOD, seconds=float('inf')), dict(GOOD, seconds=10**500)]
        data = self.cli(self.save(GOOD), *map(self.save, bad), code=2)
        self.assertEqual(data['invalid_positions'], list(range(2, len(bad)+2)))
        self.assertIsNone(data['completion_rate'])
        with self.assertRaises(ValueError):
            results.read_row(self.save(json.dumps(GOOD).replace('{', '{"schema":1,').encode()))

    def test_reject_links_directories_fifo_and_missing(self):
        link, fifo = self.root / 'link', self.root / 'fifo'
        link.symlink_to(self.save(GOOD))
        os.mkfifo(fifo)
        self.assertEqual(self.cli(link, fifo, self.root, self.root / 'missing', code=2)['invalid'], 4)

    def test_reject_contradictions_and_wrong_types(self):
        for changed in (dict(schema=True), dict(mode=[]), dict(attempt='0'*32),
                        dict(schema=2, attempt='0'), dict(previews=0), dict(applications=0),
                        dict(wrong_worktree_choices=1), dict(applications=True), dict(selections=-1),
                        dict(selections=3.0), dict(extra_selections=False), dict(seconds=-1),
                        dict(seconds=True), dict(seconds=0.001), dict(mode='scripted'),
                        dict(report_recovered=False), dict(complete=False), dict(complete=1)):
            with self.subTest(changed=changed):
                self.assertFalse(results.valid(dict(GOOD, **changed)))
        for row in (dict(AUTO, participant_count=False), dict(AUTO, ok=1), dict(QUIT, selections=0),
                    dict(QUIT, extra_selections=0), dict(ERROR, failure='private-message')):
            self.assertFalse(results.valid(row))


if __name__ == '__main__':
    unittest.main()
