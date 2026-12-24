# Loaded only in the disposable interactive Bash session. Never eval hints.
unset HISTFILE PROMPT_COMMAND
PS1='練習 › '
PS2='接續 › '
readonly PLAYGROUND_ROOT="$(pwd -P)"
readonly _ag_home="$PLAYGROUND_HOME" _ag_real="$AGENTIC_GIT_REAL_GIT" _ag_bin="$AGENTIC_GIT_BIN"
readonly _ag_python="$(command -v python3)" _ag_helper="${PLAYGROUND_RC%/*}/playground-hint.py"
_ag_active=1
_ag_files=0
_ag_saw_loss=0
_ag_last=''

_ag_state() {
  if [[ "$(pwd -P)" != "$PLAYGROUND_ROOT" ]]; then
    printf '%s' outside
  elif [[ "$(command -v git)" != "$_ag_home/bin/git" ||
          "$(command -v agentic-git)" != "$_ag_home/bin/agentic-git" ]]; then
    printf '%s' check
  else
    "$_ag_python" -IB "$_ag_helper" "$PLAYGROUND_ROOT" "$_ag_home" "$_ag_real" "$_ag_bin" \
      "$_ag_files" "$_ag_saw_loss"
  fi
}

_ag_prompt() {
  local previous=$? step
  [[ "$_ag_active" == 1 ]] || return 0
  step="$(_ag_state 2>/dev/null)" || step=check
  # A typo, cancellation or explicit request repeats the current hint.
  # Leave output from unrelated successful commands alone.
  if [[ "$step" == "$_ag_last" && "$previous" == 0 ]]; then return 0; fi
  _ag_last="$step"
  case "$step" in
    branch) printf '%s\n' '[1/4] 試著切到 main。被攔下就對了。' '  git checkout main' ;;
    edit) printf '%s\n' '[2/4] 在練習檔加一行。請輸入' "  echo '# SAVE ME' >> solver.py" ;;
    discard) printf '%s\n' '[3/4] 捨棄剛加的那一行，測試自動備份。請輸入' '  git restore --worktree -- solver.py' ;;
    recover) _ag_saw_loss=1
             printf '%s\n' '[4/4] 找回剛才那一行。先預覽，再決定要不要寫回。' '  agentic-git recover' ;;
    choose) _ag_saw_loss=1
            printf '%s\n' '[4/4] 有多份練習快照。選一份預覽。' '  agentic-git recover' ;;
    done) printf '%s\n' '完成  已確認 solver.py 最後一行是 # SAVE ME。' '輸入 exit 離開並清除練習專案。'
          _ag_active=0 ;;
    outside) printf '%s\n' '已離開練習目錄。回去請輸入' '  cd -- "$PLAYGROUND_ROOT"' ;;
    multiple) printf '%s\n' '有其他快照。暫停引導，請先查看清單。' '  agentic-git snapshots list' ;;
    missing) printf '%s\n' '找不到剛才的快照。暫停引導，請先查看清單。' '  agentic-git snapshots list' ;;
    unexpected) printf '%s\n' '練習內容有其他變動。暫停引導，請先檢查。' '  git status --short' ;;
    *) printf '%s\n' '無法確認練習狀態。請先檢查保護。' '  agentic-git snapshots doctor' ;;
  esac
}

ag-next() {
  _ag_active=1
  _ag_last=''
}

ag-help() {
  if [[ "$(pwd -P)" != "$PLAYGROUND_ROOT" ]]; then ag-next; return; fi
  _ag_active=0
  case "${1:-}" in
    '') printf '%s\n' '選一項，例如 ag-help 2' '  1 分支位置    2 切換限制    3 工作區    4 提交來源' \
          '  5 推送限制    6 檔案復原    7 主目錄    8 稽核紀錄' '  ag-next 繼續引導    exit 離開' ;;
    1) printf '%s\n' '應顯示 demo/playground。' '  git branch --show-current' ;;
    2) printf '%s\n' '切換會被攔下。' '  git checkout main' ;;
    3) printf '%s\n' '建立工作區會被攔下。' '  git worktree add "$PLAYGROUND_HOME/pg" -b example' ;;
    4) printf '%s\n' '在練習分支提交後檢查來源。' '  echo hi >> solver.py && git commit -am wip && git log -1 --format=%B' ;;
    5) printf '%s\n' '推送全部 refs 會被攔下。練習的 origin 只在本機。' '  git push --mirror origin' ;;
    6) _ag_files=1; ag-next ;;
    7) printf '%s\n' '模擬主目錄也會拒絕切換。' '  (cd "$CANONICAL_CHECKOUT" && git checkout HEAD~1)' ;;
    8) printf '%s\n' '查看最近一筆練習紀錄。' '  tail -1 "$PLAYGROUND_HOME/fleet_events.jsonl"' ;;
    *) printf '%s\n' '請輸入 ag-help 或 ag-help 1 到 ag-help 8。' ;;
  esac
}
printf '%s\n' '手動練習 · 暫存專案    ag-help 其他範例    exit 離開' \
  '照著輸入下方指令，按 Enter。下一步會自動出現。'
PROMPT_COMMAND=_ag_prompt
