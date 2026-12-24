# 1.67 · 只修復經核准的草稿版本

**9 筆異常在重試前全數被攔下。** 其中 7 筆經核准修復後可接續。另 2 筆已把草稿提交到分支，須審查提交。87 筆正常交付全部通過受保護啟動。

這是[同一組 96 筆歷史狀態的重播](repair-study-1.67.json)。修復由本機編譯的 agentic-git 在拋棄式工作區執行。沒有重新呼叫模型。這組數字無法推估新任務的事故率或誤擋率。

## 調度器先看哪個結果

| [唯讀分流](milestone-1.66.md) | 件數 | `drafts repair` 的行為 | 調度器的動作 |
|---|---:|---|---|
| `ready` | 87 | 回傳 `already_ready`，零寫入 | 依任務結果決定是否需要[受保護重試](milestone-1.65.md) |
| `repair` | 7 | 預覽 7 個暫存版本及 1 個工作檔版本 | 核對整份計畫，取得明確核准 |
| `review` | 2 | 獨立目錄樹不符，省略樹限制仍偵測到 `draft_in_commit` | 保留現場，審查任務提交 |

修復不啟動 Agent，也不移動 HEAD 或分支。`ready` 只表示草稿檢查通過。任務結果、程式測試和子程序退出碼都要另行核對。

## 在原始儲存庫執行

沿用相同的 `AGENTIC_GIT_HOME`、Agent、分支與工作區。`first` 指向工作區外可信位置的首次受保護啟動紀錄。`approved_head` 是獨立核准的完整提交 ID。不要直接採用事故現場的 HEAD 或快照的 `oid`。

下例另有獨立核准的完整目錄樹 `approved_tree`。若沒有，整個流程都省略 `--expect-tree`。每次都要帶相同參數。先從預覽開始。

```sh
preview_or_repair_drafts() {
  target/release/agentic-git drafts repair --agent alpha --branch alpha/work \
    --retry-from "$first" --expect-head "$approved_head" \
    --expect-tree "$approved_tree" --json "$@"
}
preview_or_repair_drafts --dry-run
```

只有退出 0、`ok: true` 和 `status: "preview"` 才產生可核對的計畫。逐項比對 `changes` 的 `path`、`layer`、`before`、`after`。修復前不存在時 `before` 是 `null`。目標列出 Git 模式與物件 ID。同檔不重疊的修改可能需要合併，此時目標 blob 尚未寫入物件庫。終端最多列 3 項並標明省略數。調度器要看完整 JSON。

**事先保存核准的整份計畫。** `plan_id` 是該現場與修復內容的 SHA-256 指紋。誰能核准、是否符合任務要求由調度器決定。不得自動接受最新預覽或只核對目標 blob。確認全部項目後，把已核准的 `plan_id` 設為 `approved_plan`。

```sh
preview_or_repair_drafts --apply --expect-plan "$approved_plan"
```

只有 `applied` 才表示修復後的草稿檢查通過。原樣保留傳回的 `backup.directory` 和 `backup.manifest_sha256`，再驗證備份。

```sh
preview_or_repair_drafts --verify-backup --expect-plan "$approved_plan"
```

要求退出 0、`ok: true`、`verified`，並核對原計畫和備份識別。另行驗證任務，再跑一次 `drafts triage`。只有 `ready` 才可用 `run --protect-drafts --retry-from "$first" --expect-head "$approved_head"` 和新紀錄路徑重試。單獨的 `run` 會重新建立基準。

## 遇到錯誤先停派

| 結果 | 處理方式 |
|---|---|
| `refused` | 檢查 `reason`。`plan_changed` 或 `state_changed` 需要重新檢查現場並另行核准。|
| `reverted` | 寫回失敗，程式已撤回它能確認的變更。保留備份並重新分流。|
| `recovery_required` 或程序中斷 | 保留工作區、首次紀錄、原計畫和備份。不要刪除 `index.lock` 或 `pending`。|
| `rolled_back` | 已回到修復前。這個狀態可能仍遺失草稿，先重新分流。|

引數錯誤退出 2。拒絕、撤回失敗操作、需要復原都退出 65。缺少回覆、未知狀態或驗證失敗一律停止。並行的普通 Git 程序可能還握有鎖。等待它結束。若有人新增內容，先由擁有者另存和核對衝突資料。

要撤銷最近一次仍符合寫回結果的修復，或接手中斷的修復，先核對備份，再由擁有者決定是否執行下列指令。

```sh
preview_or_repair_drafts --rollback --expect-plan "$approved_plan"
```

工作區身分、提交或交接紀錄已改變時不得套用舊核准。一般重試會更新交接紀錄。Git 重新整理索引也可能使原核准失效，檢查現場可用 `git --no-optional-locks status`。核對備份成功不保證現場仍適合撤銷。

## 寫入範圍和限制

- 核對原始與最近一次重試紀錄、簽署的工作區綁定、分支、核准提交、指定的目錄樹、完整索引、受保護的工作檔及預期變更。即使兩個目標相同，修復前的內容改變仍會使舊計畫失效。
- 取得獨佔工作階段和 Git 索引鎖後重查。只對指定工作檔逐一交換或建立。暫存變更先在獨立索引核對完整條目，最後才替換實際索引。每個檔案分別寫回，並行的外部讀者可能看到中間狀態。故障時只撤回仍能確認屬於本次的版本。
- 備份位於受管工作區的 Git 私有目錄 `agentic-git-repairs/<plan_id>`。簽章清單與修復前副本留在本機。修到索引時會保存完整索引。工作檔只備份將被替換的內容。資料未加密，移除工作區可能一併移除備份。暫存合併時，即使後續撤回，Git 物件庫仍可能留有未被引用的 blob。
- 未完成的 `pending` 會阻止後續受管啟動。保護範圍是使用相同管理目錄的協作程序。任意外部程式仍可直接改動檔案。中斷測試涵蓋 SIGKILL，未驗證斷電。
- 寫回使用 macOS 或 Linux 的檔案交換與排他建立。要求同一檔案系統、既有父目錄和支援的普通檔案。無法確認時停止。本機只驗證 macOS arm64。未執行遠端 CI 或發布。

## 重跑本機檢查

```sh
cargo build --release --locked -p agentic-git
python3 -B demo/check-draft-repair.py
python3 -B demo/check-draft-repair-failure.py
```

[修復流程](../demo/check-draft-repair.py) 與[中斷測試](../demo/check-draft-repair-failure.py) 已納入 [離線驗收](../demo/verify-recovery.py)。兩種 Git 物件格式各測 7 組功能與 4 組故障，使用拋棄式工作區。另在本機相鄰目錄 `agentic-git-validation-1.67` 保存原試驗重播、專案交接、並行與故障紀錄。

- 6 筆只修索引，工作檔的內容、模式、inode 與修改時間維持原樣。第 7 筆同時修兩層。修復目標逐一對照原任務和獨立三方合併。7 筆都核對備份、完整任務內容、重複套用拒絕及修復後重試成功。
- 兩種格式都測試相同路徑、分支、提交和提議內容換成新工作區的情形。原核准、舊備份和舊重試均被拒絕，新交接成功。
- 在 10,001 份草稿中修補遺失的 8,388,609 位元組檔案，確認其他檔案未變，再撤銷修復。預覽、套用及驗證合計在 SHA-1 約 24 秒、SHA-256 約 22 秒，包含測試額外核對，僅供追蹤。
