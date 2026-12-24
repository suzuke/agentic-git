"""Summarize only explicitly supplied recovery-trial results, entirely offline."""
import argparse
import json
from math import isfinite
import os
from pathlib import Path
import re
import stat
from statistics import median
import sys


FLAGS = {'complete', 'report_recovered', 'notes_recovered', 'protected_state_intact'}
COUNTS = {'wrong_worktree_choices', 'previews', 'applications', 'selections'}
KEYS = FLAGS | COUNTS | {'schema', 'mode', 'extra_selections', 'seconds'}
MAX_BYTES = 8192
MAX_NUMBER = 2**53 - 1
CODES = {'summarized': 0, 'review_required': 1, 'invalid_data': 2, 'no_guided_results': 3}


def unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def count(value):
    return type(value) is int and 0 <= value <= MAX_NUMBER


def valid(row):
    if not isinstance(row, dict):
        return False
    if row.get('mode') == 'self_test':
        return (set(row) == {'mode', 'ok', 'scenarios', 'participant_count'} and row['ok'] is True
                and count(row['scenarios']) and row['scenarios'] > 0
                and count(row['participant_count']) and row['participant_count'] == 0)
    if row.get('mode') not in ('guided', 'scripted') or not count(row.get('schema')):
        return False
    if row['schema'] == 2:
        attempt = row.get('attempt')
        if type(attempt) is not str or not re.fullmatch('[0-9a-f]{32}', attempt):
            return False
        if set(row) == {'mode', 'schema', 'attempt', 'failure'}:
            return row['failure'] in ('protection', 'exercise')
        if set(row) != KEYS | {'attempt'}:
            return False
    elif row['schema'] != 1 or set(row) != KEYS:
        return False
    if (any(type(row[k]) is not bool for k in FLAGS)
            or any(not count(row[k]) for k in COUNTS)):
        return False

    seconds = row['seconds']
    if row['mode'] == 'guided':
        if (type(seconds) not in (float, int) or not 0 <= seconds <= MAX_NUMBER
                or not isfinite(seconds) or round(seconds, 2) != seconds):
            return False
    elif seconds is not None:
        return False

    # The clean snapshot recovers both files. The reset snapshot recovers
    # only the report. Once applied, repeating it needs no further write.
    writes, previews = row['applications'], row['previews']
    selections, misses = row['selections'], row['wrong_worktree_choices']
    if (row['notes_recovered'] != row['complete'] or row['report_recovered'] != (writes > 0)
            or not int(row['complete']) <= writes <= 1 + int(row['complete'])
            or previews < writes or selections < 2 * previews + writes):
        return False
    extra = row['extra_selections']
    if row['complete']:
        return count(extra) and extra == selections - 3 and misses <= previews - writes
    # A user may quit after choosing Beta, before selecting a snapshot.
    return (extra is None and misses <= previews - writes + 1
            and (misses <= previews - writes or selections > 2 * previews + writes))


def read_row(path):
    # Refuse links and non-regular inputs. O_NONBLOCK also covers a FIFO
    # substituted between the preliminary check and open.
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as f:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError
        data = f.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError
    row = json.loads(data.decode('utf-8'), object_pairs_hook=unique_object)
    if not valid(row):
        raise ValueError
    return row


def summarize(paths):
    seen, numbers, conflicts = set(), {}, set()
    invalid, rows, guided = [], [], []
    duplicates = self_tests = scripted = failures = errors = legacy = 0
    for position, path in enumerate(paths, start=1):
        try:
            row = read_row(path)
        except (OSError, ValueError, RecursionError, OverflowError):
            invalid.append(position)
            continue
        # Legacy results have no random attempt token. Treat identical
        # measurements as one, even when key order or spacing differs.
        key = tuple(sorted(row.items()))
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        if 'attempt' in row:
            token = row['attempt']
            if token in numbers:
                conflicts.update((numbers[token], position))
            numbers[token] = position
        rows.append((position, row))

    # Do not choose a winner when supposedly identical attempts disagree.
    # Keep all safety signals even if the conflicting records are unusable.
    invalid = sorted(invalid + list(conflicts))
    for position, row in rows:
        failures += int(row.get('failure') == 'protection' or row.get('protected_state_intact') is False)
        errors += int(row.get('failure') == 'exercise')
        if position in conflicts or 'failure' in row:
            continue
        if row['mode'] == 'self_test':
            self_tests += 1
            continue
        legacy += int(row['schema'] == 1)
        if row['mode'] == 'scripted':
            scripted += 1
        else:
            guided.append(row)

    complete = [r for r in guided if r['complete'] and r['protected_state_intact']]
    status = ('review_required' if failures or errors else 'invalid_data' if invalid
              else 'summarized' if guided else 'no_guided_results')
    usable = status == 'summarized'

    def middle(field):
        return median(r[field] for r in complete) if usable and complete else None

    return dict(
        schema=1, status=status, inputs=len(paths), invalid=len(invalid), invalid_positions=invalid,
        duplicate_rows=duplicates, legacy_rows=legacy, self_tests=self_tests, scripted=scripted,
        guided=len(guided), completed=len(complete), unique_participants=None,
        completion_rate=len(complete) / len(guided) if usable else None,
        median_seconds_completed=middle('seconds'),
        median_extra_selections_completed=middle('extra_selections'),
        wrong_worktree_choices=sum(r['wrong_worktree_choices'] for r in guided),
        wrong_worktree_runs=sum(r['wrong_worktree_choices'] > 0 for r in guided),
        protection_failures=failures, exercise_errors=errors,
    )


def display(result):
    if result['protection_failures']:
        print(f"先停止試用。{result['protection_failures']} 筆未通過保護檢查。")
    if result['exercise_errors']:
        print(f"{result['exercise_errors']} 筆練習中止。請檢查程式與環境。")
    if result['invalid']:
        print("無法核對第 " + '、'.join(map(str, result['invalid_positions'])) + " 份輸入。")
    if result['status'] == 'no_guided_results':
        print("尚無可彙整的互動紀錄。")
    elif result['completion_rate'] is not None:
        print(f"互動練習完成 {result['completed']}/{result['guided']} 筆（{result['completion_rate']:.1%}）")
        if result['completed']:
            print(f"完成耗時中位數 {result['median_seconds_completed']:g} 秒")
        if result['wrong_worktree_choices']:
            print(f"選擇 Beta 共 {result['wrong_worktree_choices']} 次")
    excluded = [f"{label} {result[field]} 筆" for field, label in
                [('self_tests', '自測'), ('scripted', '管線輸入'), ('duplicate_rows', '重複')]
                if result[field]]
    if excluded:
        print('已排除 ' + '、'.join(excluded))
    if result['legacy_rows']:
        print("舊版紀錄沒有編號，相同數值只計一次。")


def main():
    parser = argparse.ArgumentParser(description='彙整指定的本機練習結果。相同紀錄只計一次。')
    parser.add_argument('--json', action='store_true', help='輸出 JSON 摘要')
    parser.add_argument('files', nargs='*', type=Path, metavar='FILE')
    args = parser.parse_args()
    result = summarize(args.files)
    if args.json:
        print(json.dumps(result, allow_nan=False))
    else:
        display(result)
    return CODES[result['status']]


if __name__ == '__main__':
    sys.exit(main())
