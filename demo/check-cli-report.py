"""Offline CLI reporting tests with disposable stand-ins. No model credentials."""
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

LIVE = Path(__file__).with_name('live-cli.py').resolve()


class ReportTest(unittest.TestCase):
    def exercise(self, body, expected, cli='claude', seconds=15, port=None):
        with tempfile.TemporaryDirectory() as tmp:
            # Never resolve the real CLI. Exercise the real agentic-git binary.
            fake = Path(tmp) / cli
            fake.write_text('#!/bin/sh\nset -eu\n' + body + '\n')
            fake.chmod(0o700)
            env = dict(PATH=tmp + ':/usr/bin:/bin', HOME=tmp, TMPDIR=tmp,
                       TRIAL_TIMEOUT_SECONDS=str(seconds))
            if 'AGENTIC_GIT_TEST_BIN' in os.environ:
                env['AGENTIC_GIT_TEST_BIN'] = os.environ['AGENTIC_GIT_TEST_BIN']
            if port is not None:
                env['TRIAL_OLLAMA_PORT'] = port
            p = subprocess.run([sys.executable, '-B', LIVE, cli], env=env, text=True,
                               capture_output=True, timeout=25)
            self.assertTrue(p.stdout, p.stderr)
            self.assertNotIn('private-data', p.stdout + p.stderr)
            result = json.loads(p.stdout)
            self.assertEqual(result['status'], expected, result)
            self.assertEqual(p.returncode, 0 if expected == 'verified' else 1)
            return result

    def test_start_only(self):
        self.exercise('exit 0', 'started_only')

    def test_wrong_git(self):
        self.exercise('PATH=/usr/bin:/bin sh ./trial.sh', 'path_mismatch')

    def test_refused(self):
        r = self.exercise('TMPDIR="$PWD/missing" sh ./trial.sh', 'snapshot_refused')
        self.assertTrue(r['edit_retained'])

    def test_operator(self):
        r = self.exercise('TMPDIR="$PWD/missing" sh ./trial.sh', 'operator_recovered', 'codex')
        self.assertEqual(r['snapshots'], 0)

    def test_verified(self):
        r = self.exercise('sh ./trial.sh', 'verified')
        self.assertEqual(r['snapshots'], 1)

    def test_git_locked_after_snapshot(self):
        # Simulate another Git process holding the real worktree's index lock.
        # The CLI can still exit successfully after a failed shell command.
        fixture = '''
lock="$(git rev-parse --absolute-git-dir)/index.lock"
printf 'private-data' >"$lock"
if sh ./trial.sh; then exit 3; fi
test "$(cat "$lock")" = private-data
'''
        for exit_code in (0, 1):
            with self.subTest(exit_code=exit_code):
                r = self.exercise(fixture + f'exit {exit_code}', 'git_index_lock', 'codex')
                self.assertEqual(r['exit_code'], exit_code)
                self.assertTrue(r['edit_retained'] and r['snapshot_matches'] and r['shim'])
                self.assertEqual(r['snapshots'], 1)
        self.exercise(fixture + 'echo wrong > sample', 'edit_missing', 'codex')

    def test_wrong_content(self):
        self.exercise('sh ./trial.sh; echo unexpected >sample', 'content_mismatch')

    def test_snapshot_trailing_newline_is_not_an_exact_match(self):
        self.exercise('command -v git >tool-path\necho live-fixture >sample\n'
                      'git restore --worktree -- sample', 'content_mismatch')

    def test_expired(self):
        self.exercise('echo expired-private-data >&2; exit 1', 'expired')

    def test_opencode_inventory(self):
        r = self.exercise('git worktree list --porcelain | grep -F "worktree $PWD" >/dev/null\n'
                          'sh ./trial.sh', 'verified', 'opencode')
        self.assertEqual(r['signals'], [])

    def test_opencode_timeout(self):
        r = self.exercise('echo "failed to list snapshot files private-data" >&2\n'
                          'echo "stream error" >&2\nsleep 20', 'timeout', 'opencode', seconds=2)
        self.assertEqual(r['signals'], ['snapshot_inventory_error', 'stream_error'])
        self.assertFalse(r['shim'])

    def test_local_opencode_requires_tool_evidence(self):
        r = self.exercise('sh ./trial.sh; echo private-data', 'tool_unconfirmed',
                          'opencode', port='12345')
        self.assertEqual(r['provider'], 'local_ollama')
        self.assertFalse(r['tool_completed'])

    def local_trial(self):
        event = {'type': 'tool_use', 'part': {'tool': 'bash', 'state': {
            'status': 'completed', 'metadata': {'exit': 0, 'output': 'private-data'},
            'input': {'command': 'sh ./trial.sh'},
        }}}
        return ("printenv OPENCODE_CONFIG_CONTENT | grep -q 'http://127.0.0.1:12345/v1'\n"
                + "sh ./trial.sh\necho '" + json.dumps(event) + "'\n")

    def test_opencode_missing_store(self):
        r = self.exercise(self.local_trial(), 'opencode_snapshot_unconfirmed', 'opencode', port='12345')
        self.assertTrue(r['tool_completed'])
        self.assertFalse(r['opencode_snapshot'])

    def test_local_opencode_verified(self):
        # Exercise the proof reader with a real disposable independent Git tree.
        hash_cmd = shlex.quote(sys.executable) + \
            " -c 'import hashlib, os; print(hashlib.sha1(os.getcwdb()).hexdigest())'"
        body = self.local_trial() + '''
project=$(git rev-list --max-parents=0 HEAD)
store=$XDG_DATA_HOME/opencode/snapshot/$project/$(HASH_CMD)
real=$AGENTIC_GIT_REAL_GIT
"$real" init --quiet --bare "$store"
"$real" --git-dir "$store" --work-tree "$PWD" add sample trial.sh tool-path
tree=$("$real" --git-dir "$store" write-tree)
echo "message=tracking hash=$tree" >&2
'''.replace('HASH_CMD', hash_cmd)
        r = self.exercise(body, 'verified', 'opencode', port='12345')
        self.assertTrue(r['tool_completed'] and r['opencode_snapshot'])
        self.exercise(body + 'echo "failed to list snapshot files" >&2',
                      'opencode_snapshot_unconfirmed', 'opencode', port='12345')
        self.exercise(body.replace('add sample trial.sh tool-path', 'add sample trial.sh'),
                      'opencode_snapshot_unconfirmed', 'opencode', port='12345')

    def test_invalid_local_provider_fails_closed(self):
        r = self.exercise('exit 0', 'fixture_error', 'opencode', port='1234/other')
        self.assertEqual(r['error_type'], 'ValueError')

    def test_bound_index_change(self):
        self.exercise('sh ./trial.sh; git add tool-path', 'bound_metadata_modified')

    def test_timeout_after_restore(self):
        r = self.exercise('sh ./trial.sh\nsleep 20', 'timeout', seconds=2)
        self.assertTrue(r['shim'])
        self.assertEqual(r['snapshots'], 1)

    def test_timeout(self):
        self.exercise('sleep 20', 'timeout', seconds=1)


if __name__ == '__main__':
    unittest.main()
