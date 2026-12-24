"""Exercise the real interactive prompts in a PTY, with no user profile or agent."""
import errno
import json
import os
from pathlib import Path
import pty
import runpy
import select
import signal
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
from time import monotonic
import unicodedata
import unittest

from reliability import BIN, Lab

DEMO = Path(__file__).resolve().parent
KIT = Path(os.environ['AGENTIC_TRIAL_KIT']).resolve() if 'AGENTIC_TRIAL_KIT' in os.environ else None
PROMPT = '練習 › '


class Terminal:
    """Use the system PTY, so TTY detection, shell quoting and prompts are exercised."""
    def __init__(self, command, cwd, env):
        self.pid, self.fd = pty.fork()
        if not self.pid:
            os.chdir(cwd)
            os.execve(command[0], command, env)

    def read(self, until=None, send=None):
        if send is not None:
            os.write(self.fd, (send + '\n').encode())
        data = bytearray()
        deadline = monotonic() + 30
        while True:
            wait = max(0, deadline - monotonic())
            if not wait or not select.select([self.fd], [], [], wait)[0]:
                raise TimeoutError(f'Expected {until!r} in {data[-300:]!r}')
            try:
                chunk = os.read(self.fd, 4096)
            except OSError as exc:
                if exc.errno != errno.EIO:
                    raise
                chunk = b''
            if not chunk:
                if until:
                    raise EOFError(data[-500:])
                break
            data += chunk
            if until and data.endswith(until.encode()):
                break
        return data.decode('utf-8').replace('\r', '')

    def finish(self, command):
        data = self.read(send=command)
        _, status = os.waitpid(self.pid, 0)
        self.pid = None
        return os.waitstatus_to_exitcode(status), data

    def close(self):
        os.close(self.fd)
        if self.pid:
            try:
                os.kill(self.pid, signal.SIGHUP)
            except ProcessLookupError:
                pass
            os.waitpid(self.pid, 0)


class Interactive(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix='ag test 中文 ')
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.env = dict(HOME=str(self.base), PATH=os.environ['PATH'], TERM='dumb',
                        TMPDIR=str(self.base), LC_ALL='en_US.UTF-8', AGENTIC_GIT_BIN=str(BIN))
        self.menu = [sys.executable, '-B', str(DEMO / 'recovery-trial.py')]
        self.shell = ['/bin/bash', str(DEMO / 'playground.sh')]
        if KIT:
            self.menu = [str(KIT / 'start.command')]
            self.shell = self.menu + ['--playground']
            self.env['AGENTIC_GIT_BIN'] = 'missing'

    def terminal(self, command, **extra):
        t = Terminal(command, self.base, dict(self.env, **extra))
        self.addCleanup(t.close)
        return t

    def test_menu_refuses_beta_then_recovers_without_scoring(self):
        t = self.terminal(self.menu)
        start = t.read('› ')
        self.assertIn('[1/3]', start)
        self.assertLessEqual(len(start.splitlines()), 5)
        self.assertIn('[2/3]', t.read('› ', '2'))
        denied = t.read('› ', '2')
        self.assertIn('Beta 未變', denied)
        self.assertIn('[1/3]', denied)
        self.assertIn('報表和筆記', t.read('› ', '1'))
        plan = t.read('› ', '2')
        for term in ('[3/3]', 'Alpha', 'notes.md', 'report.csv'):
            self.assertIn(term, plan)
        code, end = t.finish('y')
        self.assertEqual(code, 0)
        for term in ('137', 'Beta 未變', '練習專案已清除'):
            self.assertIn(term, end)
        for term in ('耗時', '選錯', '最短', '多做'):
            self.assertNotIn(term, end)

    def test_statistics_are_optional_and_quit_is_not_a_success(self):
        t = self.terminal(self.menu + ['--verbose'])
        t.read('› ')
        code, end = t.finish('q')
        self.assertEqual(code, 1)
        self.assertIn('未寫回', end)
        self.assertIn('耗時', end)
        self.assertNotIn('完成  ', end)

    def test_guide_reaches_exit_without_requesting_the_next_step(self):
        t = self.terminal(self.shell)
        start = t.read(PROMPT)
        self.assertIn('下一步會自動出現', start)
        self.assertIn('exit 離開', start)
        # Only send fixed fixture commands after seeing exactly one matching hint.
        def check_step(output, number, command):
            self.assertIn(f'[{number}/4]', output)
            self.assertEqual([s.strip() for s in output.splitlines() if s.startswith('  ')],
                             [command])
            self.assertNotIn('ag-next', output)
            self.assertLessEqual(len(output.splitlines()), 6)
            for line in output.splitlines():
                width = sum(2 if unicodedata.east_asian_width(c) in ('W', 'F') else 1 for c in line)
                self.assertLessEqual(width, 60, line)

        check_step(start, 1, 'git checkout main')
        blocked = t.read(PROMPT, 'git checkout main')
        self.assertIn('已攔下', blocked)
        check_step(blocked, 2, "echo '# SAVE ME' >> solver.py")
        dirty = t.read(PROMPT, "echo '# SAVE ME' >> solver.py")
        check_step(dirty, 3, 'git restore --worktree -- solver.py')
        clean = t.read(PROMPT, 'git restore --worktree -- solver.py')
        check_step(clean, 4, 'agentic-git recover')
        for cancel in ['q', '']:
            preview = t.read('取消 › ', 'agentic-git recover')
            self.assertIn('solver.py', preview)
            self.assertIn('只改工作檔', preview)
            self.assertNotIn('SAVE ME', preview)
            again = t.read(PROMPT, cancel)
            self.assertIn('未寫回', again)
            check_step(again, 4, 'agentic-git recover')
        t.read('取消 › ', 'agentic-git recover')
        self.assertIn('# SAVE ME', t.read('取消 › ', 'v'))
        done = t.read(PROMPT, 'y')
        for text in ['暫存區未變', '完成', '# SAVE ME', 'exit']:
            self.assertIn(text, done)
        self.assertNotIn('[3/4]', done)
        self.assertEqual(t.read(PROMPT, 'tail -1 solver.py').splitlines()[-2], '# SAVE ME')
        code, output = t.finish('exit')
        self.assertEqual(code, 0)
        self.assertIn('已清除', output)
        self.assertFalse(list(self.base.iterdir()))

    def test_hints_repeat_after_wrong_input_or_failed_preview(self):
        t = self.terminal(self.shell)
        t.read(PROMPT)
        for cmd in ['ag-next', 'git checkot main', 'ag-next']:
            self.assertIn('[1/4]', t.read(PROMPT, cmd))
        self.assertIn('[2/4]', t.read(PROMPT, 'git checkout main'))
        for cmd in ['false', 'ag-next', 'agentic-git snapshots restore --dry-run', 'ag-next']:
            hint = t.read(PROMPT, cmd)
            self.assertIn('[2/4]', hint)
            self.assertNotIn('git restore --worktree', hint)
            self.assertNotIn('agentic-git recover', hint)
            self.assertNotIn('完成', hint)
        t.read(PROMPT, "echo '# SAVE ME' >> solver.py")
        for cmd in ['git restore --worktree -- missing', 'ag-next', 'ag-next']:
            self.assertIn('[3/4]', t.read(PROMPT, cmd))
        self.assertIn('# SAVE ME', t.read(PROMPT, 'tail -1 solver.py'))
        self.assertIn('1 份快照', t.read(PROMPT, 'agentic-git snapshots list'))
        retried = t.read(PROMPT, 'git restore --worktree -- solver.py')
        self.assertIn('[4/4]', retried)
        self.assertIn('agentic-git recover', retried)
        self.assertIn('選快照', t.read('取消 › ', 'agentic-git recover'))
        self.assertIn('solver.py', t.read('取消 › ', '1'))
        self.assertIn('完成', t.read(PROMPT, 'y'))
        self.assertEqual(t.finish('exit')[0], 0)

    def test_hints_pause_on_extra_edits_links_or_missing_protection(self):
        t = self.terminal(self.shell)
        t.read(PROMPT)
        self.assertIn('[2/4]', t.read(PROMPT, 'ag-help 6'))
        outside = t.read(PROMPT, 'cd "$CANONICAL_CHECKOUT"')
        self.assertIn('cd -- "$PLAYGROUND_ROOT"', outside)
        for cmd in ['ag-next', 'ag-help 4']:
            hint = t.read(PROMPT, cmd)
            self.assertIn('已離開練習目錄', hint)
            self.assertNotIn('solver.py', hint)
        self.assertIn('[2/4]', t.read(PROMPT, 'cd -- "$PLAYGROUND_ROOT"'))
        t.read(PROMPT, "echo '# SAVE ME' >> solver.py")
        for cmd in ['export AGENTIC_GIT_SNAPSHOTS=0', 'ag-next']:
            hint = t.read(PROMPT, cmd)
            self.assertIn('snapshots doctor', hint)
            self.assertNotIn('git restore', hint)
        self.assertIn('[3/4]', t.read(PROMPT, 'export AGENTIC_GIT_SNAPSHOTS=strict'))
        for cmd in ['echo extra >> solver.py', 'ag-next',
                    'mv solver.py original && ln -s original solver.py; ag-next']:
            hint = t.read(PROMPT, cmd)
            self.assertIn('暫停引導', hint)
            self.assertNotIn('git restore', hint)
        self.assertIn('extra', t.read(PROMPT, 'tail -1 original'))
        self.assertEqual(t.finish('exit')[0], 0)

    def test_help_allows_free_exploration_and_explicit_resume(self):
        t = self.terminal(self.shell)
        t.read(PROMPT)
        self.assertIn('ag-next', t.read(PROMPT, 'ag-help'))
        for n in [1, 2, 3, 4, 5, 7, 8]:
            example = t.read(PROMPT, 'ag-help ' + str(n))
            self.assertNotIn('[1/4]', example)
            self.assertIn('\n  ', example)
        self.assertNotIn('[2/4]', t.read(PROMPT, 'git checkout main'))
        self.assertIn('[2/4]', t.read(PROMPT, 'ag-next'))
        self.assertEqual(t.finish('exit')[0], 0)

    def test_real_shell_short_output_and_opt_in_details(self):
        # The wrapper must not act on this caller's Git state or startup file.
        marker = self.base / 'outside-index'
        marker.write_bytes(b'leave alone')
        t = self.terminal(self.shell, GIT_INDEX_FILE=str(marker), GIT_DIR='missing',
                          SHELL='/nonexistent', AGENTIC_GIT_BYPASS='1',
                          GIT_CONFIG_NOSYSTEM='', AGENTIC_GIT_SNAPSHOTS='0')
        start = t.read(PROMPT)
        self.assertIn('git checkout main', start)
        self.assertLessEqual(len(start.splitlines()), 6)
        for term in ('CHEAT', 'default interactive shell', 'AGENTIC_GIT_BYPASS', 'git push'):
            self.assertNotIn(term, start)

        def run(cmd):
            return t.read(PROMPT, cmd)

        self.assertIn('demo/playground', run('git branch --show-current'))
        self.assertIn('嚴格模式', run('agentic-git snapshots doctor'))
        blocked = run('git checkout main')
        self.assertIn('已攔下', blocked)
        self.assertIn('demo/playground', blocked)
        for term in ('AGENTIC_GIT_BYPASS', 'worktrees/', 'task run-session'):
            self.assertNotIn(term, blocked)
        self.assertIn('AGENTIC_GIT_BYPASS', run('AGENTIC_GIT_OUTPUT=full git checkout main'))
        self.assertIn('demo/playground', run('git branch --show-current'))
        self.assertIn('"$PLAYGROUND_HOME/pg"', run('ag-help 3'))
        self.assertIn('# SAVE ME', run('ag-next'))
        run("echo '# SAVE ME' >> solver.py")
        run('git restore --worktree -- solver.py')
        self.assertNotIn('# SAVE ME', run('tail -1 solver.py'))
        listing = run('agentic-git snapshots list')
        self.assertIn('1 份快照', listing)
        self.assertNotIn('refs/', listing)
        self.assertIn('refs/agentic-git/', run('agentic-git snapshots list --verbose'))
        plan = run('agentic-git snapshots restore --dry-run')
        self.assertIn('solver.py', plan)
        self.assertNotIn('refs/', plan)
        self.assertNotIn('worktrees/', plan)
        detail = run('agentic-git snapshots restore --dry-run --verbose')
        self.assertIn('Preview refs/agentic-git/', detail)
        self.assertNotIn('# SAVE ME', run('tail -1 solver.py'))
        restored = run('agentic-git snapshots restore')
        self.assertIn('已復原', restored)
        self.assertIn('暫存區未變', restored)
        self.assertIn('# SAVE ME', run('tail -1 solver.py'))
        code, end = t.finish('exit')
        self.assertEqual(code, 0)
        self.assertIn('暫存專案已清除', end)
        self.assertNotIn('re-enter:', end)
        self.assertEqual(marker.read_bytes(), b'leave alone')
        self.assertEqual(list(self.base.iterdir()), [marker])


class TwoWorktrees(unittest.TestCase):
    def test_recheck_target_and_permissions_before_writing(self):
        for fmt in ('sha1', 'sha256'):
            with self.subTest(fmt=fmt), TemporaryDirectory(prefix='ag 目標 ') as tmp:
                lab = Lab(tmp, object_format=fmt)
                alpha, beta = (lab.provision(who) for who in ('alpha', 'beta'))
                env = dict(lab.env, AGENTIC_GIT_LANG='zh-TW')
                sample = alpha / 'sample'
                sample.write_bytes(b'keep me')
                lab.run('git', 'restore', '--worktree', '--', 'sample',
                        cwd=alpha, env=lab.guarded(alpha))
                before = lab.state_of(alpha), lab.state_of(beta), lab.refs()
                link = lab.root / 'target'
                link.symlink_to(alpha)
                t = Terminal([BIN, 'recover', '--repo', link], lab.repo, env)
                self.addCleanup(t.close)
                self.assertIn(str(alpha), t.read('取消 › '))
                link.unlink()
                link.symlink_to(beta)
                code, end = t.finish('y')
                self.assertEqual(code, 1, end)
                self.assertIn('未寫回', end)
                self.assertEqual(before, (lab.state_of(alpha), lab.state_of(beta), lab.refs()))

                subdir = alpha / 'nested'
                subdir.mkdir()
                t = Terminal([BIN, 'recover'], subdir, env)
                self.addCleanup(t.close)
                self.assertIn(str(alpha), t.read('取消 › '))
                mode = sample.stat().st_mode
                sample.chmod(mode ^ 0o100)
                code, end = t.finish('y')
                self.assertEqual(code, 1, end)
                self.assertIn('已變動', end)
                self.assertEqual(before, (lab.state_of(alpha), lab.state_of(beta), lab.refs()))

    def test_recover_the_two_trial_files_using_the_real_picker(self):
        # Use the same data as the menu, including Beta's staged edit and draft.
        trial = runpy.run_path(str(DEMO / 'recovery-trial.py'))
        with TemporaryDirectory(prefix='ag 兩個工作區 ') as tmp:
            lab = Lab(tmp)
            alpha, beta, rows, intact = trial['prepare'](lab)
            before = lab.refs()
            env = dict(lab.env, AGENTIC_GIT_LANG='zh-TW')
            t = Terminal([BIN, 'recover'], beta, env)
            self.addCleanup(t.close)
            code, empty = t.finish(None)
            self.assertEqual(code, 1, empty)
            self.assertNotIn('alpha', empty)
            self.assertTrue(intact())
            t = Terminal([BIN, 'recover'], alpha, env)
            self.addCleanup(t.close)
            prompt = '取消 › '
            menu = t.read(prompt)
            self.assertIn('notes.md +1', menu)
            self.assertIn('report.csv', menu)
            self.assertIn(rows['clean']['oid'][:8], menu)
            partial = t.read(prompt, '1')
            self.assertIn('report.csv', partial)
            self.assertNotIn('notes.md', partial)
            t.read(prompt, 'b')
            full = t.read(prompt, '2')
            for s in ['notes.md', 'report.csv', '只改工作檔', '寫回全部 2 項']:
                self.assertIn(s, full)
            preview = t.read(prompt, 'v')
            self.assertIn('June,137', preview)
            self.assertIn(trial['NEW'].decode().strip(), preview)
            self.assertTrue(intact())
            self.assertEqual(trial['contents'](alpha), (trial['BASE'], None))
            code, end = t.finish('y')
            self.assertEqual(code, 0, end)
            self.assertEqual(trial['contents'](alpha), (trial['EDIT'], trial['NEW']))
            self.assertEqual(lab.refs(), before)
            self.assertTrue(intact())


class LocalRepository(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix='ag output 中文 ')
        self.addCleanup(tmp.cleanup)
        self.lab = Lab(tmp.name)
        self.wt = self.lab.provision('alpha')
        self.env = dict(self.lab.env, AGENTIC_GIT_LANG='zh-TW', AGENTIC_GIT_OUTPUT='compact')

    def cli(self, *args, cwd=None, code=0, env=None):
        p = sp.run([BIN, 'snapshots', *args], cwd=cwd or self.wt, env=env or self.env,
                   text=True, capture_output=True, timeout=30)
        self.assertEqual(p.returncode, code, p.stderr)
        # Doctor reports failed checks on stdout even when exiting 1.
        uses_stderr = code and not (args[0] == 'doctor' and code == 1)
        self.assertFalse(p.stdout if uses_stderr else p.stderr)
        return p.stderr if uses_stderr else p.stdout

    def reset(self, wt, content):
        (wt / 'sample').write_text(content)
        self.lab.run('git', 'reset', '--hard', cwd=wt, env=self.lab.guarded(wt))


class Recovery(LocalRepository):
    def picker(self, *args, cwd=None, **extra):
        t = Terminal([BIN, 'recover', *args], cwd or self.wt, dict(self.env, **extra))
        self.addCleanup(t.close)
        return t

    def test_choose_older_snapshot_and_view_only_on_request(self):
        other = self.lab.provision('beta')
        self.reset(other, 'private beta')
        self.reset(self.wt, 'first version\n\x1b[2J\n')
        first, = [r for r in self.lab.refs() if '/alpha/' in r]
        self.reset(self.wt, 'second version')
        before = self.lab.refs()
        original = self.lab.state_of(self.wt)
        beta = self.lab.state_of(other)
        t = self.picker()
        choices = t.read('› ')
        self.assertIn('1–2 / 2', choices)
        self.assertNotIn('beta', choices)
        self.assertEqual(choices.count('sample'), 2)
        self.assertIn(self.lab.git('rev-parse', first)[:8], choices)
        self.assertIn('請選', t.read('› ', 'y'))
        self.assertIn('請選', t.read('› ', '3'))
        plan = t.read('› ', '1')
        self.assertIn('只改工作檔', plan)
        self.assertNotIn('second version', plan)
        self.assertIn('second version', t.read('› ', 'v'))
        self.assertIn('選快照', t.read('› ', 'b'))
        self.assertIn('sample', t.read('› ', '2'))
        body = t.read('› ', 'v')
        self.assertIn('first version', body)
        self.assertNotIn('\x1b', body)
        self.assertIn(r'\u{1b}', body)
        self.assertEqual(self.lab.state_of(self.wt), original)
        self.assertEqual(self.lab.refs(), before)
        code, end = t.finish('y')
        self.assertEqual(code, 0, end)
        self.assertIn('暫存區未變', end)
        self.assertEqual(self.lab.state_of(self.wt), original[:3] + (self.lab.saved_sample(first),))
        self.assertEqual(self.lab.state_of(other), beta)
        self.assertEqual(self.lab.refs(), before)

    def test_paging_already_current_and_cancel(self):
        for i in range(4):
            self.reset(self.wt, 'version ' + str(i))
        (self.wt / 'sample').write_text('version 3')
        original = self.lab.state_of(self.wt)
        before = self.lab.refs()
        t = self.picker(AGENTIC_GIT_LANG='en')
        self.assertIn('1–3 / 4', t.read('› '))
        self.assertIn('Already up to date', t.read('› ', '1'))
        self.assertIn('this page', t.read('› ', '4'))
        self.assertIn('4–4 / 4', t.read('› ', 'n'))
        self.assertIn('1–3 / 4', t.read('› ', 'p'))
        t.read('› ', 'n')
        self.assertIn('working tree only', t.read('› ', '4'))
        self.assertIn('version 0', t.read('› ', 'v'))
        self.assertIn('Nothing restored', t.finish('q')[1])
        self.assertEqual(self.lab.state_of(self.wt), original)
        self.assertEqual(self.lab.refs(), before)

    def test_enter_eof_and_non_terminal_never_confirm(self):
        self.reset(self.wt, 'keep me')
        before = self.lab.refs()
        original = self.lab.state_of(self.wt)
        for cancel in ['', 'n', 'q', None]:
            t = self.picker()
            self.assertIn('預覽', t.read('› '))
            self.assertIn('尚未寫回', t.read('› ', 'yes'))
            if cancel is None:
                os.write(t.fd, b'\x04')
            code, end = t.finish(cancel)
            self.assertEqual(code, 1, end)
            self.assertIn('未寫回', end)
        for flags in [[], ['--yes'], ['--dry-run'], ['--apply', '--json'], ['--staged'],
                      ['--repo'], ['--repo', '--yes'], ['--repo', '.', '--repo', '.'], list(before)]:
            p = sp.run([BIN, 'recover', *flags], env=self.env, cwd=self.wt, text=True,
                       input='y\n', capture_output=True, timeout=30)
            self.assertEqual(p.returncode, 2, flags)
            self.assertFalse(p.stdout)
            self.assertIn('互動終端機' if not flags else 'recover [--repo', p.stderr)
        for script in ['echo y | "$1" recover', '"$1" recover >/dev/null']:
            t = Terminal(['/bin/sh', '-c', script, 'test', BIN], self.wt, self.env)
            self.addCleanup(t.close)
            code, end = t.finish(None)
            self.assertEqual(code, 2, end)
            self.assertIn('互動終端機', end)
        self.assertEqual(self.lab.refs(), before)
        self.assertEqual(self.lab.state_of(self.wt), original)

    def test_reject_changed_target_and_path_list(self):
        (self.wt / 'notes.md').write_text('draft')
        self.reset(self.wt, 'saved')
        before = self.lab.refs()
        sample = self.wt / 'sample'
        original = sample.read_bytes()
        for change in ['same path', 'more paths', 'fewer paths']:
            sample.write_bytes(original)
            notes = self.wt / 'notes.md'
            notes.write_text('draft')
            t = self.picker()
            plan = t.read('› ')
            self.assertIn('sample', plan)
            self.assertNotIn('notes.md', plan)
            if change == 'same path':
                sample.write_text('modified')
            elif change == 'more paths':
                notes.unlink()
            else:
                sample.write_text('saved')
            expected = self.lab.state_of(self.wt)
            code, end = t.finish('y')
            self.assertEqual(code, 1, end)
            self.assertIn('已變動', end)
            self.assertEqual(self.lab.state_of(self.wt), expected)
            self.assertEqual(notes.exists(), change != 'more paths')
            self.assertEqual(self.lab.refs(), before)

    def test_pinned_ref_and_replacement_objects(self):
        self.reset(self.wt, 'chosen')
        ref, = self.lab.refs()
        oid = self.lab.git('rev-parse', ref)
        t = self.picker()
        t.read('› ')
        self.reset(self.wt, 'unreviewed')
        other, = self.lab.refs() - {ref}
        self.lab.git('update-ref', ref, other, oid)
        self.assertIn('快照已變動', t.finish('y')[1])
        self.assertEqual((self.wt / 'sample').read_text(), 'baseline')
        self.lab.git('update-ref', ref, oid)
        self.lab.git('update-ref', '-d', other)
        t = self.picker()
        t.read('› ')
        self.lab.git('update-ref', '-d', ref)
        self.assertIn('已不存在', t.finish('y')[1])
        self.assertFalse(self.lab.refs())
        self.lab.git('update-ref', ref, oid)
        self.lab.git('replace', oid, 'HEAD')
        t = self.picker()
        self.assertIn('預覽', t.read('› '))
        self.assertIn('chosen', t.read('› ', 'v'))
        code, end = t.finish('y')
        self.assertEqual(code, 0, end)
        self.assertEqual((self.wt / 'sample').read_text(), 'chosen')

    def test_foreign_only_and_invalid_git_environment(self):
        self.assertIn('沒有快照', self.picker().finish(None)[1])
        other = self.lab.provision('beta')
        self.reset(other, 'private beta')
        before = self.lab.refs()
        self.assertIn('找不到屬於', self.picker().finish(None)[1])
        redirected = self.picker(GIT_WORK_TREE=str(other))
        self.assertIn('unset GIT_WORK_TREE', redirected.finish(None)[1])
        self.assertEqual(self.lab.refs(), before)
        for wt in [other, self.wt]:
            self.assertEqual((wt / 'sample').read_text(), 'baseline')

    def test_session_assignment_checked_before_selection_and_again_at_write(self):
        other = self.lab.provision('beta')
        self.reset(other, 'private beta')
        self.reset(self.wt, 'own edit')
        before = self.lab.refs(), self.lab.state_of(self.wt), self.lab.state_of(other)
        managed = dict(AGENTIC_GIT_AGENT='alpha', AGENTIC_GIT_RUN_WORKTREE=str(self.wt))
        code, message = self.picker('--repo', other, **managed).finish(None)
        self.assertEqual(code, 1, message)
        self.assertNotIn('sample', message)
        self.assertNotIn('private beta', message)
        allowed = self.picker(**managed)
        self.assertIn('sample', allowed.read('› '))
        (self.lab.state / 'runtime/alpha/binding.json.sig').unlink()
        code, message = allowed.finish('y')
        self.assertEqual(code, 1, message)
        self.assertEqual(before, (self.lab.refs(), self.lab.state_of(self.wt), self.lab.state_of(other)))
        log = (self.lab.state / 'fleet_events.jsonl').read_text().splitlines()
        self.assertEqual([r['subcommand'] for r in map(json.loads, log) if r['event'] == 'deny'],
                         ['recover', 'snapshots restore'])

    def test_backup_and_staged_data_survive(self):
        self.reset(self.wt, 'saved')
        sample = self.wt / 'sample'
        sample.write_text('staged')
        self.lab.git('add', 'sample', cwd=self.wt)
        sample.write_text('unsaved')
        before = self.lab.refs()
        original = self.lab.state_of(self.wt)
        t = self.picker('--repo', self.wt, cwd=self.lab.repo)
        self.assertIn(str(self.wt), t.read('› '))
        self.assertEqual(self.lab.refs(), before)
        code, end = t.finish('y')
        self.assertEqual(code, 0, end)
        self.assertIn('已備份', end)
        self.assertEqual(self.lab.state_of(self.wt), original[:3] + (b'saved',))
        backup, = self.lab.refs() - before
        self.assertEqual(self.lab.saved_sample(backup), b'unsaved')
        self.assertEqual(self.lab.git('show', ':sample', cwd=self.wt), 'staged')

    def test_more_paths_binary_and_escaped_filenames(self):
        files = {'a\nb': b'a' * 200000, 'b': b'\x00binary', 'c': b'1\n2\n3\n4\n5\n6\n7\n',
                 'd': b'last', 'e': b'end'}
        for name, data in files.items():
            (self.wt / name).write_bytes(data)
        self.lab.run('git', 'clean', '-f', cwd=self.wt, env=self.lab.guarded(self.wt))
        t = self.picker()
        plan = t.read('› ')
        self.assertIn('另有 2 個路徑', plan)
        self.assertIn('寫回全部 5 項', plan)
        self.assertNotIn('--verbose', plan)
        self.assertIn(r'a\nb', plan)
        details = t.read('› ', 'a')
        self.assertIn('  e\n', details)
        body = t.read('› ', 'v')
        self.assertEqual(body.count('無法顯示'), 2)
        self.assertIn('省略 1 行', body)
        self.assertIn('另有 2 個路徑', body)
        self.assertNotIn('binary', body)
        self.assertFalse(any((self.wt / name).exists() for name in files))
        code, end = t.finish('y')
        self.assertEqual(code, 0, end)
        self.assertIn('5 個路徑', end)
        for name, data in files.items():
            self.assertEqual((self.wt / name).read_bytes(), data)


class CompactReports(LocalRepository):
    """Force the terminal view over a pipe. JSON is always independent of this choice."""
    def test_current_only_and_no_implicit_choice(self):
        other = self.lab.provision('beta')
        self.reset(other, 'beta')
        self.assertIn('0 份快照', self.cli('list'))
        self.assertIn('未寫回', self.cli('restore', code=1))
        for n in range(4):
            self.reset(self.wt, str(n))
        brief = self.cli('list')
        self.assertIn('4 份快照', brief)
        self.assertEqual(brief.count('reset 前'), 3)
        self.assertNotIn('beta', brief)
        self.assertIn('另有 2 份', brief)
        detail = self.cli('list', '--verbose')
        self.assertEqual(detail, self.cli('list', env=self.lab.env))
        self.assertEqual(detail.count('refs/agentic-git/snapshots/'), 5)
        self.assertIn('beta', detail)
        self.assertIn('多份快照', self.cli('restore', code=2))
        self.assertIn('refusing to guess', self.cli('restore', '--verbose', code=2))
        self.assertEqual((self.wt / 'sample').read_text(), 'baseline')
        self.assertEqual(len(self.lab.refs()), 5)
        self.assertEqual(self.cli('list', '--json'), self.cli('list', '--json', env=self.lab.env))

    def test_preview_hides_overflow_only_in_brief_view(self):
        files = ['one', 'two', 'three', 'four', 'five', 'x\ny']
        for name in files:
            (self.wt / name).write_text(name)
        self.lab.run('git', 'clean', '-f', cwd=self.wt, env=self.lab.guarded(self.wt))
        before = self.lab.refs()
        brief = self.cli('restore', '--dry-run', '--repo', self.wt, cwd=self.lab.repo)
        self.assertIn(str(self.wt), brief)
        self.assertIn('6 個路徑', brief)
        self.assertIn('另有 3 個路徑', brief)
        self.assertIn('--verbose', brief)
        detail = self.cli('restore', '--dry-run', '--verbose')
        self.assertIn('refs/agentic-git/', detail)
        self.assertIn(r'x\ny', detail)
        for name in files[:-1]:
            self.assertIn(name, detail)
        plan = self.cli('restore', '--json', '--dry-run')
        self.assertEqual(plan, self.cli('restore', '--json', '--dry-run', env=self.lab.env))
        self.assertCountEqual(json.loads(plan)['paths'], files)
        self.assertEqual(before, self.lab.refs())
        self.assertFalse(any((self.wt / name).exists() for name in files))
        self.assertIn('6 個路徑', self.cli('restore'))
        for name in files:
            self.assertEqual((self.wt / name).read_text(), name)

    def test_flags_modes_diagnostics_and_unmodified_json(self):
        self.reset(self.wt, 'work in progress')
        for args in [('doctor',), ('list',), ('restore', '--dry-run')]:
            self.cli(*args, '--verbose', '--json', code=2)
            self.cli(*args, '--json', '--verbose', code=2)
        failed = self.cli('doctor', code=1)
        self.assertIn('檢查未通過', failed)
        self.assertLessEqual(len(failed.splitlines()), 2)
        self.assertIn('shim_path', self.cli('doctor', '--verbose', code=1))
        self.assertEqual(self.cli('doctor', '--json', code=1, env=self.lab.env),
                         self.cli('doctor', '--json', code=1))
        english = dict(self.env, AGENTIC_GIT_LANG='en')
        self.assertIn('working tree only', self.cli('restore', '--dry-run', env=english))
        self.assertIn('同時改工作檔和暫存區', self.cli('restore', '--dry-run', '--staged'))
        self.assertIn('已同步暫存', self.cli('restore', '--staged'))
        self.assertEqual(self.lab.git('show', ':sample', cwd=self.wt), 'work in progress')


if __name__ == '__main__':
    unittest.main()
