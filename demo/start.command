#!/bin/bash
# Launch from an unpacked local trial. Keep the caller's working directory so
# an optional relative --save destination is resolved where the user expects.
set -eu
here="$(cd "$(dirname "$0")" && pwd -P)"
if [ ! -x "$here/bin/agentic-git" ] || [ ! -f "$here/demo/recovery-trial.py" ]; then
  echo '找不到試用版執行檔。請先解壓縮完整套件。' >&2
  exit 2
fi
if [ "${1:-}" = --playground ]; then
  if [ "$#" -ne 1 ] || [ ! -f "$here/demo/playground.sh" ] ||
      [ ! -f "$here/demo/playground.bash" ] || [ ! -f "$here/demo/playground-hint.py" ]; then
    echo '請解壓完整套件，單獨執行 ./start.command --playground。' >&2
    exit 2
  fi
  exec /usr/bin/env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin LC_ALL=en_US.UTF-8 \
    TERM="${TERM:-dumb}" TMPDIR=/tmp AGENTIC_GIT_BIN="$here/bin/agentic-git" \
    /bin/bash "$here/demo/playground.sh" --interactive
fi
if [ "${1:-}" = --help ] || [ "${1:-}" = -h ]; then
  printf '%s\n' '選單練習  ./start.command' '手動練習  ./start.command --playground' \
    '操作統計  ./start.command --verbose' '另存結果  ./start.command --save FILE' '自動檢查  ./start.command --self-test'
  exit 0
fi
exec /usr/bin/env -i PATH=/usr/bin:/bin:/usr/sbin:/sbin LC_ALL=en_US.UTF-8 \
  TMPDIR=/tmp AGENTIC_GIT_TEST_BIN="$here/bin/agentic-git" \
  /usr/bin/python3 -EsB -X utf8 "$here/demo/recovery-trial.py" "$@"
