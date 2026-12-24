#!/bin/bash
# Black-box acceptance test. Only writes in a new disposable repo.
set -eu
if [ "$#" -ne 1 ] || [ ! -x "$1" ]; then echo 'usage: bash worktree-isolation.sh /absolute/path/to/agentic-git' >&2; exit 2; fi
bin="$(cd "$(dirname "$1")" && pwd -P)/$(basename "$1")"
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
real=$(command -v git)
env -i HOME="$tmp" PATH="$(dirname "$real"):/usr/bin:/bin" GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null AGENTIC_GIT_HOME="$tmp/state" AGENTIC_GIT_REAL_GIT="$real" BIN="$bin" /bin/sh <<'INNER'
set -eu
cd "$HOME"
"$BIN" version
git init -q -b main project
cd project
git config user.name Fixture
git config user.email fixture@example.invalid
echo baseline > sample
git add sample
git commit -qm initial
"$BIN" run --agent beta --branch beta/work -- sh -ec 'pwd -P > "$HOME/beta"'
"$BIN" run --agent alpha --branch alpha/work -- sh -ec '
  pwd -P > "$HOME/alpha"
  echo alpha-only > sample
  git reset --hard
  grep -qx baseline sample'
a=$(cat "$HOME/alpha")
b=$(cat "$HOME/beta")
test "$a" != "$b"
grep -qx baseline "$b/sample"
git for-each-ref --format='%(refname)' refs/agentic-git/snapshots/
cp "$b/.agend-managed" "$HOME/beta-before"
status=0
"$BIN" snapshots restore --repo "$b" || status=$?
echo "beta restore exit=$status, beta sample=$(cat "$b/sample")"
grep -qx baseline sample
echo "beta marker after restore: $(head -1 "$b/.agend-managed")"
if ! grep -qx baseline "$b/sample"; then
  echo "FAIL: beta received changes from another worktree" >&2
  exit 1
fi
test "$status" -eq 1
cmp "$HOME/beta-before" "$b/.agend-managed"
"$BIN" snapshots restore --repo "$a" --dry-run > "$HOME/preview"
cat "$HOME/preview"
grep -q '"sample"' "$HOME/preview"
grep -qx baseline "$a/sample"
"$BIN" snapshots restore --repo "$a"
grep -qx alpha-only "$a/sample"
echo 'PASS: beta unchanged, alpha restored'
INNER
