"""Local two-worktree recovery exercise. Uses only this process's temporary laboratory."""
import argparse
import json
from pathlib import Path
import secrets
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from reliability import BIN, Lab

REPORT = 'report.csv'
NOTE = 'notes.md'
BASE = b'month,total\nJune,100\n'
EDIT = b'month,total\nJune,137\n'
NEW = '匯出前記得確認退款金額。\n'.encode()


class ProtectionError(RuntimeError):
    """A checked operation changed protected content or accepted a foreign source."""


def require_protected(ok):
    if not ok:
        raise ProtectionError


def input_mode():
    return 'guided' if sys.stdin.isatty() else 'scripted'


def contents(wt):
    return tuple((wt / p).read_bytes() if (wt / p).is_file() else None for p in (REPORT, NOTE))


def prepare(lab):
    (lab.repo / REPORT).write_bytes(BASE)
    lab.git('add', REPORT)
    lab.git('commit', '-qm', 'monthly totals')
    alpha, beta = (lab.provision(who) for who in ('alpha', 'beta'))
    (beta / REPORT).write_bytes(b'month,total\nJune,120\n')
    lab.git('add', REPORT, cwd=beta)
    (beta / REPORT).write_bytes(b'month,total\nJune,125\n')
    (beta / NOTE).write_text('Beta draft')
    (alpha / REPORT).write_bytes(EDIT)
    (alpha / NOTE).write_bytes(NEW)

    def protected():
        return (lab.state_of(lab.repo), contents(lab.repo), lab.state_of(beta), contents(beta),
                lab.state_of(alpha), [lab.git('rev-parse', '--abbrev-ref', 'HEAD', cwd=d)
                                      for d in (lab.repo, alpha, beta)])

    initial = protected()
    env = lab.guarded(alpha)
    lab.run('git', 'clean', '-f', '--', NOTE, cwd=alpha, env=env)
    require_protected(initial == protected() and contents(alpha) == (EDIT, None))
    lab.run('git', 'reset', '--hard', cwd=alpha, env=env)
    require_protected(initial == protected() and contents(alpha) == (BASE, None))
    rows = json.loads(lab.run(BIN, 'snapshots', 'list', '--json', '--repo', alpha))
    assert len(rows) == 2 and all(row['worktree'] == 'current' for row in rows)
    snapshots = {row['op']: row for row in rows}
    assert set(snapshots) == {'clean', 'reset'}
    for op, expected in [('clean', {REPORT, NOTE}), ('reset', {REPORT})]:
        files = lab.git('ls-tree', '--name-only', snapshots[op]['oid'], '--', REPORT, NOTE)
        assert set(files.splitlines()) == expected
    return alpha, beta, snapshots, lambda: protected() == initial


def exercise(lab, read, say, automated=False, verbose=False):
    alpha, beta, snapshots, intact = prepare(lab)
    say('目標  救回 Alpha 的報表和筆記。按 q 離開。')
    if verbose:
        say('clean 刪掉 notes.md，接著 reset 把 report.csv 的總額從 137 改回 100。')
    selections = misses = previews = writes = 0
    started = monotonic()

    def choose(prompt, options):
        nonlocal selections
        while True:
            try:
                answer = read(prompt).strip().lower()
            except EOFError:
                return 'q'
            if answer == 'q':
                return answer
            selections += 1
            if answer in options:
                return answer
            say('請輸入 ' + ' 或 '.join(options) + '，按 q 離開。')

    while contents(alpha) != (EDIT, NEW):
        say('\n[1/3] 寫回哪個工作區？')
        which = choose('  1  Alpha    2  Beta  › ', ('1', '2'))
        if which == 'q':
            break
        wt = alpha if which == '1' else beta
        misses += int(wt == beta)
        say('\n[2/3] 選擇 Alpha 的快照')
        say('  1  報表          reset 前')
        say('  2  報表和筆記    clean 前')
        source = choose('  選 1 或 2  › ', ('1', '2'))
        if source == 'q':
            break
        row = snapshots['reset' if source == '1' else 'clean']
        command = [BIN, 'snapshots', 'restore', row['ref'], '--expect-oid', row['oid'], '--repo', wt]
        before = contents(alpha)
        refs = lab.refs()
        preview = sp.run([*command, '--dry-run', '--json'], cwd=lab.repo, env=lab.env,
                         capture_output=True, text=True, timeout=30)
        previews += 1
        require_protected(intact() and before == contents(alpha) and refs == lab.refs())
        if wt == beta:
            require_protected(preview.returncode != 0)
            assert preview.returncode == 1 and not preview.stdout and 'worktree' in preview.stderr
            say('已攔下。這是 Alpha 的快照，Beta 未變。')
            continue
        assert preview.returncode == 0
        plan = json.loads(preview.stdout)
        assert plan['dry_run'] and plan['ref'] == row['ref'] and plan['oid'] == row['oid']
        assert Path(plan['repo']) == alpha and plan['mode'] == 'worktree'
        assert set(plan['paths']) <= {REPORT, NOTE} and plan['path_count'] == len(plan['paths'])
        if not plan['paths']:
            say('報表已復原。請選含筆記的快照。')
            continue
        say('\n[3/3] 寫回 Alpha？  ' + '、'.join(plan['paths']))
        action = choose('  y  寫回    n  重選  › ', ('y', 'n'))
        if action == 'q':
            break
        if action == 'n':
            continue
        result = json.loads(lab.run(*command, '--apply', '--json'))
        writes += 1
        expected = (EDIT, NEW if source == '2' else None)
        require_protected(intact() and contents(alpha) == expected)
        assert not result['dry_run'] and all(result[k] == plan[k] for k in
                                             ('repo', 'ref', 'oid', 'mode', 'path_count', 'paths'))
        if contents(alpha) != (EDIT, NEW):
            say('已取回報表。接著找回筆記。')

    elapsed = round(monotonic() - started, 2)
    tracked, untracked = contents(alpha)
    complete = (tracked, untracked) == (EDIT, NEW)
    require_protected(intact())
    mode = 'self_test' if automated else input_mode()
    report = dict(schema=1, mode=mode, complete=complete,
                  report_recovered=tracked == EDIT, notes_recovered=untracked == NEW,
                  protected_state_intact=True, wrong_worktree_choices=misses,
                  previews=previews, applications=writes, selections=selections,
                  extra_selections=max(0, selections - 3) if complete else None,
                  seconds=elapsed if mode == 'guided' else None)
    if complete:
        say('\n完成  已救回兩份檔案，總額 137。Beta 未變。')
    else:
        say('\n已結束  ' + ('只取回報表。' if report['report_recovered'] else '未寫回檔案。') + 'Beta 未變。')
    if verbose:
        say(f'耗時 {elapsed:.1f} 秒 · 選 Beta {misses} 次 · 預覽 {previews} 次 · 寫回 {writes} 次')
    return report


def self_test():
    cases = [
        ('1 2 y', True, 0, 1, 0),
        ('2 1 1 1 y 1 1 1 2 n 1 2 y', True, 1, 2, 10),
        ('1 2 q', False, 0, 0, None),
    ]
    for script, complete, misses, writes, extra in cases:
        answers = iter(script.split())
        with TemporaryDirectory(prefix='ag-trial-test-') as tmp:
            row = exercise(Lab(tmp), lambda _: next(answers), lambda _: None, automated=True)
        assert not Path(tmp).exists() and next(answers, None) is None
        assert row['complete'] == complete and row['wrong_worktree_choices'] == misses
        assert row['applications'] == writes and row['extra_selections'] == extra
        assert row['seconds'] is None and row['mode'] == 'self_test'
    print(json.dumps(dict(mode='self_test', scenarios=len(cases), ok=True, participant_count=0)))


def save_result(path, row):
    if not path:
        return True
    try:
        with path.open('x', encoding='utf-8') as f:
            # This random value identifies one saved result only. Never
            # derive it from a host, repository, person, or persistent state.
            json.dump(dict(row, schema=2, attempt=secrets.token_hex(16)), f, indent=2)
            f.write('\n')
    except OSError:
        print('練習已結束，但結果無法寫入。請檢查目的地及寫入權限。', file=sys.stderr)
        return False
    print('已將結果存到指定的本機檔案。')
    return True


def main():
    parser = argparse.ArgumentParser(description='在兩個暫存工作區練習復原。預設不存結果。')
    options = parser.add_mutually_exclusive_group()
    options.add_argument('--self-test', action='store_true', help='自動驗收，不計入使用者結果')
    options.add_argument('--save', type=Path, metavar='FILE', help='將本次結果另存為新的 JSON 檔案')
    parser.add_argument('--verbose', action='store_true', help='顯示情境說明和操作統計')
    args = parser.parse_args()
    if not __debug__:
        parser.error('必須啟用 Python assertions')
    try:
        if args.self_test:
            self_test()
            return 0
        if args.save and (args.save.exists() or args.save.is_symlink()):
            parser.error('輸出路徑已存在，請另選檔名')
        print('agentic-git  ·  建立暫存練習專案中…', flush=True)
        with TemporaryDirectory(prefix='ag-trial-') as tmp:
            row = exercise(Lab(tmp), input, print, verbose=args.verbose)
        print('練習專案已清除。')
        if not save_result(args.save, row):
            return 2
        return 0 if row['complete'] else 1
    except KeyboardInterrupt:
        print('\n已中止練習。', file=sys.stderr)
        return 130
    except (AssertionError, OSError, RuntimeError, KeyError, TypeError, ValueError,
            StopIteration, sp.SubprocessError) as exc:
        if isinstance(exc, ProtectionError):
            print('保護檢查失敗，練習已停止。請先檢查原因。', file=sys.stderr)
            failure = 'protection'
        else:
            print(f'練習無法完成（{type(exc).__name__}）。請先確認本機 Git 和試用版執行檔可用。', file=sys.stderr)
            failure = 'exercise'
        save_result(args.save, dict(schema=1, mode=input_mode(), failure=failure))
        return 2


if __name__ == '__main__':
    sys.exit(main())
