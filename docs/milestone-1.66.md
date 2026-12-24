# 1.66 · 在派工前分辨可以重試、需要修復和必須待審的交付

2026-12-17 · macOS arm64 · Apple Git 2.39.5 · 本機原始碼建置版

**調度器只在 `ready` 時繼續。** `drafts triage` 會讀取本機 Git 和受管工作區，不會啟動任務、建立快照、補標記、套用修復或自動重試。

| `decision` | 退出碼 | 調度器的下一步 | 96 筆歷史交付 |
| --- | --- | --- | ---: |
| `ready` | 0 | 以同一份原始紀錄與核准提交進行[受保護的重試](milestone-1.65.md) | 87 |
| `repair` | 65 | 先核對受損版本和修復建議，修復後重新檢查 | 7 |
| `review` | 65 | 暫停派工，保留現場，檢查 `reason` | 2 |

引數不完整或格式不符會退出 2。要求 `--json` 時也會回傳 `review`。執行失敗、資料不完整或未知結果一律不派工。

## 調度器怎麼用

在原始儲存庫執行，沿用原本的 `AGENTIC_GIT_HOME`、Agent 名稱及分支。`first` 是工作區外可信位置的第一次 `run --protect-drafts --checkpoint-file` 紀錄。`approved_head` 來自獨立核准的完整提交 ID。勿直接採信現場 HEAD，紀錄中的 `oid` 則指向啟動快照。

```sh
target/release/agentic-git drafts triage --agent alpha --branch alpha/work \
  --retry-from "$first" --expect-head "$approved_head" --json
```

有預期的完整任務目錄樹時，加上 `--expect-tree "$approved_tree"`。這可以額外發現未觸及受保護路徑的越界提交。工具本身不推測任務是否正確，也不審核歷史中每一筆已被後續提交抵銷的變更。核准來源不可信時先停下。

- `ok` 只有在 `ready` 為真。`issues` 按路徑列出 `commit`、`index` 或 `worktree`。不是 UTF-8 的路徑用 `{"bytes_hex":"…"}` 表示。
- `targets` 只在 `repair` 列出受影響的 `path`、`layer`、`mode` 和預期 Git blob `oid`。同一檔案中的合法任務與舊草稿按文字行比對，在記憶體內分層重建。目標物件可能還沒寫進 Git，這些 ID 只供核對。
- `draft_in_commit` 表示提交疑似混入草稿。`head_mismatch`、`tree_mismatch`、`checkpoint_unverified` 和 `ambiguous_changes` 也要保留現場。任何一路徑不確定，整筆不提供修復建議。
- `active_session`、`index_busy`、`git_in_progress`、`state_changed` 表示應等寫入者結束，再重新檢查。同一個名稱的受管啟動器會受到工作階段鎖限制。外部程序仍能改檔，檢查結果不會替之後的寫入保留工作區。

## 如何驗證

1. 對照原綁定、分支、工作區識別、原始快照與上一次重試紀錄，核對兩份快照的父提交與暫存備份。工作區識別檔須為一般檔案。
2. 逐一讀取受保護版本，重算 Git 物件 ID。另讀工作檔原始位元組，比較兩層草稿、核准提交和現況。允許同一檔案內互不重疊的合法編輯。
3. 只有受損版本屬於已知狀態、能重建一般檔案且各次紀錄的建議一致，才給 `repair`。不確定的版本、衝突、失效簽章、遺失或內容不符的物件均待審。結束前再核對紀錄、參照、HEAD、索引與工作檔。
4. 保守處理 split index、特殊索引旗標、被忽略的草稿、需外部過濾或編碼轉換的版本。Git 2.39.5 讀取 split index 也可能更新共用索引的時間戳，故在 Git 讀索引前先停下。唯讀比較不主動執行 clean filter，換行轉換等表示差異可能需要額外審查。

[實作](../crates/agentic-git/src/snapshot/drafts/triage.rs) · [雙格式整合測試](../demo/check-draft-triage.py) · [重播分流與修復結果](triage-study-1.66.json) · [96 筆底稿](draft-study-1.64.json)

## 本機結果與限制

- 96 筆是既有資料重播，沒有呼叫模型或執行封存的模型程式。核對受管工作區、原始儲存庫、索引、Git 物件、參照、管理檔和紀錄。比對內容、模式、inode 與修改時間，不含讀取時間。
- 87 筆合格交付全部放行。7 筆需要修復其中 8 個版本，6 筆只修暫存區，另 1 筆同時修復工作檔。每個目標都與另外用 `git merge-file` 和已知任務推算的結果一致。**只在拋棄式副本寫回**。核對完整暫存及工作內容、任務標籤與未改動的任務提交，7 筆都通過複查和實際受保護重試。
- `09-live-overlap` 的 `panel.py` 與 `11-cost-split` 的 `notes.md` 夾帶草稿。刻意指定現場的錯誤提交 ID、移除獨立目錄樹限制後仍判為 `draft_in_commit`。兩筆都未改寫。
- 另在檢查中途改動索引、工作檔或首次紀錄。SHA-1 和 SHA-256 共 6 次均回報 `state_changed`，保留外部修改。
- 兩種格式各建立 10,001 份未追蹤草稿。完整時放行。只更改 8,388,609 位元組檔案的最後一個位元組並保留原長度和修改時間時待審。刪掉該檔後只建議修回它的工作版，仍然沒有寫檔。
- 用這次的 3 個測試檔變更重建交接。在兩種格式的專案副本各提交一次，另保留 README 的暫存版和工作稿。故意撤掉 README 的暫存版，確認受保護重試沒有執行子程序。在副本只修該層後，兩次重試都成功。提交前和接手後各跑 15 項工具測試，均通過。
- 以上是已知案例的回歸與人為控制的故障測試。不能推估未見任務或不同模型的誤擋率。一般 `run` 仍可能以損壞的現況重新建立基準。`triage` 不會取代 `run --protect-drafts --retry-from` 的再次檢查。

Rust 測試 412 項全過，含 5 輪各 60 秒的壓力測試。Clippy 通過。Python 3.9.6 與 3.14.8 各通過 55 項工具測試與兩種格式的分流整合測試。擴充離線驗收 37 組均通過。未執行遠端 CI，未更新試用包或發布。

## 重跑

```sh
cargo build --release --locked -p agentic-git
python3 -B demo/check-draft-triage.py
python3 -B demo/verify-recovery.py --extended --json
```

另有本機相鄰的 `agentic-git-validation-1.66`，需要保留 `agentic-git-validation-models` 與 `agentic-git-validation-1.65` 的原始紀錄才能重播。

```sh
python3 -B ../agentic-git-validation-1.66/verify.py
python3 -B ../agentic-git-validation-1.66/replay.py --jobs 3
python3 -B ../agentic-git-validation-1.66/races.py
python3 -B ../agentic-git-validation-1.66/volume.py
python3 -B ../agentic-git-validation-1.66/project_trial.py
python3 -B ../agentic-git-validation-1.66/probe_next.py
```

`probe_next.py` 只驗證修復前的狀態指紋。即使建議的目標相同，眼前的暫存版或工作版也可能已經改變。兩種格式共辨認 4 次過期狀態。尚未提供自動寫回或自動派工。
