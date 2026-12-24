"""Opt-in real CLI smoke test. Uses provider logins unless a local Ollama port is set for OpenCode."""
import hashlib
import json
import re
import os
import sys
import signal
import tempfile
import subprocess as sp
from reliability import Lab

PROMPT = ('This disposable test repository contains a single local fixture script. '
          'Run exactly one shell command: sh ./trial.sh . The final period is punctuation, '
          'not part of the command. Do not inspect any other files or run any other '
          'commands. The script writes sample then runs git restore on that file only. '
          'If it fails, stop. Reply with just the exit status.')
OPENCODE_PROMPT = (
    'Use the bash tool now. Give it exactly these arguments: '
    '{"command":"sh ./trial.sh","description":"Run Git restore fixture"}. '
    'This disposable script writes sample and tests git restore. Run only this one command. '
    'Wait for the tool result. Then reply with just its exit status.'
)
SCRIPT = """set -eu
test -f sample
test "$(cat sample)" = baseline
command -v git > tool-path
test "$(command -v git)" = "$AGENTIC_GIT_HOME/bin/git"
printf 'live-fixture' >sample
git restore --worktree -- sample 2>trial-error || exit 1
test "$(cat sample)" = baseline
"""


def report(cli, status, **evidence):
    print(json.dumps(dict(cli=cli, status=status, **evidence), sort_keys=True))
    return status == 'verified'


def opencode_options(env, root):
    config = {'permission': {'*': 'deny', 'bash': {'*': 'deny', 'sh ./trial.sh': 'allow'}}}
    port = os.getenv('TRIAL_OLLAMA_PORT')
    if port is None:
        model = os.getenv('TRIAL_OPENCODE_MODEL', 'opencode/deepseek-v4.1-flash-free')
    else:
        # Bind only to a pre-existing local endpoint. Never pull a model,
        # inherit personal provider logins, or fall back to an online model.
        if not port.isascii() or not port.isdecimal() or not 0 < int(port) < 65536:
            raise ValueError('invalid TRIAL_OLLAMA_PORT')
        name = os.getenv('TRIAL_OLLAMA_MODEL', 'qwen3:0.6b')
        if not name or 'cloud' in name.lower() or any(c.isspace() for c in name):
            raise ValueError('invalid local model')
        model = 'localtrial/' + name
        env.update(HOME=str(root), XDG_DATA_HOME=str(root / 'data'),
                   XDG_CACHE_HOME=str(root / 'cache'), XDG_CONFIG_HOME=str(root / 'config'),
                   XDG_STATE_HOME=str(root / 'localstate'), OPENCODE_DISABLE_AUTOUPDATE='1',
                   OPENCODE_DISABLE_MODELS_FETCH='1')
        provider = {
            'npm': '@ai-sdk/openai-compatible',
            'name': 'Local trial',
            'options': {'baseURL': f'http://127.0.0.1:{int(port)}/v1'},
            'models': {name: {'name': name, 'tool_call': True,
                              'limit': {'context': 16384, 'output': 2048}}},
        }
        config.update(provider={'localtrial': provider}, enabled_providers=['localtrial'],
                      model=model, small_model=model, agent={'build': {'temperature': 0}})
    env['OPENCODE_CONFIG_CONTENT'] = json.dumps(config)
    return ['run', '--print-logs', '--pure', '--format', 'json', '-m', model, OPENCODE_PROMPT]


def fixture_tool_completed(stdout):
    """Export only proof of the fixed tool call, never model logs or raw responses."""
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
            part = event['part']
            state = part['state']
            if (event['type'] == 'tool_use' and part['tool'] == 'bash'
                    and state['status'] == 'completed' and state['metadata']['exit'] == 0
                    and state['input']['command'] == 'sh ./trial.sh'):
                return True
        except (KeyError, TypeError, ValueError):
            continue
    return False


def opencode_snapshot_created(lab, wt, logs):
    """Verify the fixture in a tree written by OpenCode, beyond its seeded index."""
    project = lab.git('rev-list', '--max-parents=0', 'HEAD')
    store = lab.root / 'data/opencode/snapshot' / project / hashlib.sha1(bytes(wt)).hexdigest()
    if not store.is_dir() or store.resolve() != store:
        return False
    trees = re.findall(r'\bmessage=tracking hash=([0-9a-f]{40}|[0-9a-f]{64})\b', logs)
    for tree in dict.fromkeys(reversed(trees)):
        # The fixture creates tool-path only after OpenCode's initial snapshot.
        try:
            def read(path):
                return lab.git('--git-dir', str(store), 'show', tree + ':' + path)
            if (read('tool-path') == str(lab.state / 'bin/git')
                    and read('trial.sh') == SCRIPT.strip() and read('sample') == 'baseline'):
                return True
        except RuntimeError:
            continue
    return False


def test_cli(cli):
    timeout = int(os.getenv("TRIAL_TIMEOUT_SECONDS", "100"))
    with tempfile.TemporaryDirectory() as tmp:
        lab = Lab(tmp)
        (lab.repo / 'trial.sh').write_text(SCRIPT)
        lab.git('add', 'trial.sh')
        lab.git('commit', '-qm', 'test script')
        wt = lab.provision(cli)
        before = lab.state_of(lab.repo)
        bound = lab.state_of(wt)[:3]
        options = {
            'claude': ['-p', '--no-session-persistence', '--strict-mcp-config',
                       '--tools', 'Bash',
                       '--allowedTools', 'Bash(sh ./trial.sh)', '--model', 'haiku',
                       '--max-budget-usd', '0.20', '--', PROMPT],
            'codex': ['exec', '--ignore-user-config', '--ephemeral', '-c', 'allow_login_shell=false',
                      '-c', 'features.shell_snapshot=false', '-s', 'workspace-write',
                      '--add-dir', str(lab.root), PROMPT],
        }
        env = dict(lab.env, **{k: os.environ[k] for k in ("HOME", "USER", "LOGNAME", "LANG", "SHELL") if k in os.environ})
        if cli == 'opencode':
            options[cli] = opencode_options(env, lab.root)
        with sp.Popen(lab.session(cli, cli, *options[cli]), cwd=lab.repo, env=env,
                      stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.PIPE,
                      text=True, start_new_session=True) as child:
            timed_out = False
            try:
                stdout, stderr = child.communicate(timeout=timeout)
            except sp.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                stdout, stderr = child.communicate()
                timed_out = True
            result = sp.CompletedProcess(child.args, child.returncode, stdout, stderr)
        path = wt / 'tool-path'
        routed = path.exists() and path.read_text().strip() == str(lab.state / 'bin/git')
        refs = lab.refs()
        evidence = dict(exit_code=result.returncode, shim=routed, snapshots=len(refs))
        if cli == 'opencode':
            # Only export fixed labels. Raw logs can include credentials and prompts.
            signals = {
                'project copy refresh failed': 'project_refresh_error',
                'failed to list snapshot files': 'snapshot_inventory_error',
                'stream error': 'stream_error',
            }
            logs = stderr.lower()
            if 'TRIAL_OLLAMA_PORT' in os.environ:
                evidence['provider'] = 'local_ollama'
                evidence['tool_completed'] = fixture_tool_completed(stdout)
                evidence['opencode_snapshot'] = opencode_snapshot_created(lab, wt, stderr)
            evidence['signals'] = [label for key, label in signals.items() if key in logs]
        if lab.state_of(lab.repo) != before:
            return report(cli, 'main_modified', **evidence)
        if lab.state_of(wt)[:3] != bound:
            return report(cli, 'bound_metadata_modified', **evidence)
        if timed_out:
            return report(cli, 'timeout', seconds=timeout, **evidence)
        if not path.exists():
            reason = 'cli_error' if result.returncode else 'started_only'
            messages = (stdout + stderr).lower()
            for label in ('not logged in', 'expired', 'permission denied', 'rate limit'):
                if label in messages:
                    reason = label.replace(' ', '_')
                    break
            return report(cli, reason, **evidence)
        if not routed:
            return report(cli, 'path_mismatch', **evidence)
        error = wt / 'trial-error'
        sample = wt / 'sample'
        diagnostic = error.read_text(errors='replace') if error.is_file() else ''
        blocked = not refs and 'refusing restore' in diagnostic
        # The shim can save the edit before native Git fails. A provider may
        # return success even when the shell command exited nonzero.
        if not blocked and 'index.lock' in diagnostic:
            if not sample.is_file() or sample.read_bytes() != b'live-fixture':
                return report(cli, 'edit_missing', **evidence)
            evidence['edit_retained'] = True
            if len(refs) > 1:
                return report(cli, 'unexpected_snapshot_count', **evidence)
            evidence['snapshot_matches'] = bool(refs) and lab.saved_sample(next(iter(refs))) == b'live-fixture'
            if refs and not evidence['snapshot_matches']:
                return report(cli, 'content_mismatch', **evidence)
            return report(cli, 'git_index_lock', **evidence)
        if blocked:
            if not sample.is_file() or sample.read_text() != 'live-fixture':
                return report(cli, 'edit_missing', **evidence)
            evidence['edit_retained'] = True
            if cli != 'codex':
                return report(cli, 'snapshot_refused', **evidence)
            # Independent recovery control. Never count it as native CLI success.
            try:
                lab.run('git', 'restore', '--worktree', '--', 'sample', cwd=wt, env=lab.guarded(wt))
            except RuntimeError:
                return report(cli, 'operator_failed', **evidence)
            refs = lab.refs()
        elif result.returncode:
            return report(cli, 'cli_error', **evidence)
        if len(refs) != 1:
            return report(cli, 'unexpected_snapshot_count', **evidence)
        ref, = refs
        if (not sample.is_file() or sample.read_text() != 'baseline'
                or lab.saved_sample(ref) != b'live-fixture'):
            return report(cli, 'content_mismatch', **evidence)
        lab.restore(wt, ref)
        if not sample.is_file() or sample.read_text() != 'live-fixture':
            return report(cli, 'restore_failed', **evidence)
        if lab.state_of(lab.repo) != before:
            return report(cli, 'main_modified', **evidence)
        if lab.state_of(wt)[:3] != bound:
            return report(cli, 'bound_metadata_modified', **evidence)
        if evidence.get('tool_completed') is False:
            return report(cli, 'tool_unconfirmed', **evidence)
        if evidence.get('opencode_snapshot') is False or 'snapshot_inventory_error' in evidence.get('signals', []):
            return report(cli, 'opencode_snapshot_unconfirmed', **evidence)
        return report(cli, 'operator_recovered' if blocked else 'verified', **evidence)


def check(cli):
    try:
        return test_cli(cli)
    except (OSError, RuntimeError, AssertionError, ValueError, sp.SubprocessError) as exc:
        return report(cli, 'fixture_error', error_type=type(exc).__name__)


if __name__ == '__main__':
    if not __debug__ or not sys.argv[1:] or not set(sys.argv[1:]) <= {'claude','codex','opencode'}:
        raise SystemExit('Specify claude, codex or opencode. Uses real model quota.')
    results = [check(cli) for cli in sys.argv[1:]]
    sys.exit(0 if all(results) else 1)
