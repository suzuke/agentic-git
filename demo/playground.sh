#!/usr/bin/env bash
#
# playground.sh — a hands-on GUARDED SESSION you drive yourself, to see each
# agentic-git capability fire with your own commands. Unlike recovery-demo.sh
# (a scripted pass/fail check), this drops you into a real guarded shell with one hint at a time. Type ag-help to explore all eight examples.
#
#   ./demo/playground.sh          # interactive (needs a TTY)
#   ./demo/playground.sh --scripted   # non-interactive: run every scene + assert
#   AGENTIC_GIT_BIN=$(command -v agentic-git) ./demo/playground.sh   # test an install
#
# Nothing here touches your real repos: it builds throwaway repos in a temp dir
# (removed on exit) and never pushes to a real remote.

set -eu
unset CDPATH ENV BASH_ENV PROMPT_COMMAND

SCRIPTED=0
case "${1:-}" in
  --scripted) SCRIPTED=1 ;;
  --interactive) [ -t 0 ] || { echo '請從互動終端機啟動手動練習。' >&2; exit 2; } ;;
  '') ;;
  *) echo 'Usage: playground.sh [--scripted | --interactive]' >&2; exit 2 ;;
esac
[ "$#" -le 1 ] || { echo 'Usage: playground.sh [--scripted | --interactive]' >&2; exit 2; }
[ -t 0 ] || SCRIPTED=1   # no TTY (CI, pipe) → scripted, never hang on an interactive shell

c() { printf '\033[%sm' "$1"; }  # color; c 0 resets
say()  { printf '\n%s▸ %s%s\n' "$(c '1;36')" "$*" "$(c 0)"; }
fail() { printf '\n%s✗ FAIL: %s%s\n' "$(c '1;31')" "$*" "$(c 0)" >&2; exit 1; }
ok()   { printf '  %s✓ %s%s\n' "$(c '1;32')" "$*" "$(c 0)"; }

here="$(cd "$(dirname "$0")/.." && pwd)"
BIN="${AGENTIC_GIT_BIN:-$here/target/release/agentic-git}"
if [ -n "${AGENTIC_GIT_BIN:-}" ] && [ ! -x "$BIN" ]; then
  fail "AGENTIC_GIT_BIN is not executable"
fi
if [ ! -x "$BIN" ]; then
  say "Building agentic-git (set AGENTIC_GIT_BIN to skip)"
  ( cd "$here" && cargo build --release -p agentic-git >/dev/null ) || fail "build failed"
fi
BIN="$(cd "$(dirname "$BIN")" && pwd)/$(basename "$BIN")"

# A real (non-shim) git, and a PATH with shim dirs stripped (robust even where
# git is already wrapped by another shim).
resolve_real_git() { local d IFS=:; for d in $PATH; do case "$d" in *.agentic-git*|*.agend-terminal*) continue ;; esac; [ -x "$d/git" ] && { printf '%s\n' "$d/git"; return 0; }; done; return 1; }
REAL_GIT="$(resolve_real_git)" || fail "no real (non-shim) git on PATH"
sanitized_path() { local d IFS=: out; out="$(dirname "$REAL_GIT")"; for d in $PATH; do case "$d" in *.agentic-git*|*.agend-terminal*) continue ;; esac; out="$out:$d"; done; printf '%s\n' "$out"; }

# The fixture owns every config, index, remote and history file used here.
# Never inherit a caller's checkout, auth helpers, hooks, or shell startup file.
work="$(mktemp -d "${TMPDIR:-/tmp}/ag-playground.XXXXXXXX")" || fail "Cannot create a temporary directory"
work="$(cd "$work" && pwd -P)" || fail "Cannot access the temporary directory"
cleanup() {
  if rm -rf -- "$work"; then
    if [ "$SCRIPTED" = 0 ]; then printf '\n%s\n' '練習結束，暫存專案已清除。'; fi
  else
    printf 'Cleanup failed: %s\n' "$work" >&2
    exit 1
  fi
}
trap cleanup EXIT
for var in $(compgen -e); do
  case "$var" in GIT_*|AGEND_*|AGENTIC_GIT_*) unset "$var" ;; esac
done
export HOME="$work" TMPDIR="$work" GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 \
       GIT_ALLOW_PROTOCOL=file GIT_TERMINAL_PROMPT=0 HISTFILE=/dev/null
project="$work/project"; canonical="$work/canonical"; bare="$work/origin.git"; home="$work/agentic-home"
export GIT_AUTHOR_NAME=you GIT_AUTHOR_EMAIL=you@example.com \
       GIT_COMMITTER_NAME=you GIT_COMMITTER_EMAIL=you@example.com
mkdir -p "$project" "$canonical"
"$REAL_GIT" init -q --bare "$bare"
"$REAL_GIT" -C "$project" init -q -b main
"$REAL_GIT" -C "$project" remote add origin "$bare"
printf 'def solve():\n    pass  # TODO\n' > "$project/solver.py"
"$REAL_GIT" -C "$project" add -A && "$REAL_GIT" -C "$project" commit -qm "project baseline"
"$REAL_GIT" -C "$project" push -q origin main
# a separate repo that stands in for YOUR real project checkout (has an origin
# remote → the shim treats it as a protected canonical checkout)
"$REAL_GIT" -C "$canonical" init -q -b main
"$REAL_GIT" -C "$canonical" remote add origin https://example.invalid/your-project.git
printf 'print("your real work")\n' > "$canonical/app.py"
"$REAL_GIT" -C "$canonical" add -A && "$REAL_GIT" -C "$canonical" commit -qm base
"$REAL_GIT" -C "$canonical" commit -q --allow-empty -m "more of your work"

run_session() {  # run_session <shell-command>
  ( cd "$project" && \
    AGENTIC_GIT_HOME="$home" AGENTIC_GIT_REAL_GIT="$REAL_GIT" AGENTIC_GIT_BIN="$BIN" \
    CANONICAL_CHECKOUT="$canonical" PLAYGROUND_HOME="$home" PLAYGROUND_RC="$here/demo/playground.bash" \
    PATH="$(sanitized_path)" \
    "$BIN" run --no-summary --agent playground --branch demo/playground -- /bin/sh -c "$1" )
}

if [ "$SCRIPTED" = 0 ]; then
  export AGENTIC_GIT_LANG=zh-TW BASH_SILENCE_DEPRECATION_WARNING=1
  mkdir -p "$home/bin"
  ln -s "$BIN" "$home/bin/agentic-git"
  [ -r "$here/demo/playground.bash" ] || fail "Missing playground.bash"
  [ -r "$here/demo/playground-hint.py" ] || fail "Missing playground-hint.py"
  command -v python3 >/dev/null || fail "手動引導需要 Python 3。"
  run_session 'exec /bin/bash --noprofile --rcfile "$PLAYGROUND_RC" -i'
  exit $?
fi

# ── Scripted: drive every scene and assert (CI-safe, no TTY needed) ──────────
say "agentic-git playground — scripted mode ($("$BIN" version))"
probe='
set -u
fail() { printf "SCENE-FAIL: %s\n" "$*"; exit 1; }
git rev-parse --abbrev-ref HEAD | grep -qx demo/playground || fail "① not on agent branch"
git checkout main 2>&1 | grep -q "cross-branch" || fail "② checkout not denied"
git worktree add "$PLAYGROUND_HOME/pg-s" -b y 2>&1 | grep -q "worktree lifecycle" || fail "③ worktree not denied"
echo hi >> solver.py; git commit -qam wip; git log -1 --format=%B | grep -q "Agentic-Agent: playground" || fail "④ no trailer"
git push --mirror origin 2>&1 | grep -q -- "--mirror" || fail "⑤a mirror not denied"
echo KEY > fleet.yaml; git add fleet.yaml; git commit -qam oops
git push origin HEAD 2>&1 | grep -q "trust-root file" || fail "⑤b trust-root leak not denied"
git rm -q --cached fleet.yaml; git commit -qam un
printf "KEEPME\n" >> solver.py; git reset --hard >/dev/null 2>&1
tail -1 solver.py | grep -qx KEEPME && fail "⑥ reset did not discard"
"$AGENTIC_GIT_BIN" snapshots restore --repo "$PWD" >/dev/null 2>&1
tail -1 solver.py | grep -qx KEEPME || fail "⑥ restore did not recover"
( cd "$CANONICAL_CHECKOUT" && git checkout HEAD~1 2>&1 | grep -q "cross-branch" ) || fail "⑦ containment"
AGENTIC_GIT_BYPASS=1 git push --mirror origin >/dev/null 2>&1 || fail "⑧ bypass push did not succeed"
grep bypass "$AGENTIC_GIT_HOME/fleet_events.jsonl" 2>/dev/null | grep -q "\"push\"" || fail "⑧ bypass not audited"
echo ALL-SCENES-OK
'
out="$(run_session "$probe" 2>&1)" || { printf '%s\n' "$out" >&2; fail "playground session failed"; }
echo "$out" | grep -q "ALL-SCENES-OK" || { echo "$out" | grep -E "SCENE-FAIL|ERROR" | head; fail "a scene did not behave as documented"; }
ok "① isolation  ② cross-branch deny  ③ worktree deny  ④ provenance trailer"
ok "⑤ push guard (mirror + trust-root leak)  ⑥ one-command recovery"
ok "⑦ containment (your checkout is safe)  ⑧ audited bypass (logged)"
say "PLAYGROUND VERIFIED — every capability behaved as the cheat-sheet promises."
