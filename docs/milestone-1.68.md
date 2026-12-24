# 1.68 · 同一筆重試最多啟動一次

**佇列可能重送工作時，用 `--retry-once "$job"`。** 同一可信管理目錄共用派工編號。即使換指令、Agent、分支或收據路徑，已登記的編號也不能再次啟動。使用普通[受保護重試](milestone-1.65.md)仍能有意地執行多次。

在[原 96 筆歷史交付](dispatch-study-1.68.json)中，87 筆正常全數啟動，9 筆異常全數停止。7 筆核准修復後成功啟動，2 筆已有草稿進入提交，保留審查。共 94 次成功啟動，94 次重送全部拒絕。

## 調度器怎麼用

先確認任務值得重試，核對[草稿分流](milestone-1.66.md)與獨立核准的提交及目錄樹。需要[修復](milestone-1.67.md)時，先走完核准、寫入、核對備份和任務檢查。限次派工不會自行核准，也不會自行修復。

在原始儲存庫執行，沿用首次啟動的 `AGENTIC_GIT_HOME`、Agent 和分支。範例的子程序只檢查草稿。部署時把 `--` 後面換成已經核准的命令。

```sh
target/release/agentic-git run --agent alpha --branch alpha/work \
  --protect-drafts --retry-from "$first" \
  --expect-head "$approved_head" --expect-tree "$approved_tree" \
  --retry-once "$job" --checkpoint-file "$next" --no-summary \
  -- sh -ec '"$AGENTIC_GIT_BIN" drafts check --json'
```

- `first` 指向可信位置的第一次啟動收據。`next` 是工作區外尚未使用的新路徑。`approved_head` 和 `approved_tree` 都是完整的 Git 物件 ID，由可信調度器提供。
- `job` 由調度器事先分配。使用 1 至 128 個小寫英數字或 `.`、`_`、`-`，開頭必須是英數字。同一筆工作在所有重送和重啟中沿用相同值。多個專案共用管理目錄時，也要避免派工編號碰撞。
- 若本次交接剛經過修復，須在 `--` 之前加上 `--after-repair "$approved_plan"`。工具會核對最新計畫、已簽署備份、交接紀錄及寫回結果。先前這筆修復只指定提交時，限次啟動仍要求完整目錄樹。
- `run` 把標準輸出留給子程序。保留退出碼。無論正常退出、連線中斷或重送被拒，都可另行查詢。

```sh
target/release/agentic-git drafts status --job "$job" --json
```

## 怎麼判斷結果

查詢不會派工。先核對 `request` 的任務、Agent、分支、核准提交和目錄樹是否符合自己的請求。再看 `status`。任務完整性仍須用獨立驗收判斷。

| `status` | 意義 | 下一步 |
|---|---|---|
| `completed` | 子程序退出 0，草稿檢查通過 | 驗收工作內容 |
| `child_failed` | 子程序失敗，草稿檢查通過 | 查看 `child_exit` |
| `handoff_failed` | 草稿檢查未通過 | 保留現場，重新分流 |
| `spawn_failed` | 無法啟動命令 | 檢查命令與權限 |
| `pending` | 已登記，尚無可確認的結果 | 等待執行者，若已中斷則查核現場 |
| `unavailable` | 找不到紀錄、無權查詢或驗證失敗 | 核對管理目錄、編號及 `reason` |

只有 `completed` 的查詢退出 0 且 `ok: true`。其餘結果退出 65，引數錯誤退出 2。`pending` 的 `started`、`child_exit`、`handoff_ok` 和 `exit_code` 都是 `null`。沒有結果或沒有新收據都無法證明子程序尚未執行。

啟動指令與結果查詢的退出碼用途不同。若子程序退出 42 且損壞草稿，`run` 保留 42，查詢回傳 `handoff_failed`、`child_exit: 42`、`handoff_ok: false`。子程序退出 0 但交付失敗，`run` 才會把退出碼改為 65。工作階段忙碌可能回傳 75。遇到重送拒絕，請查原工作紀錄，勿臨時換編號重跑。

## 保證範圍

1. 啟動前先唯讀核對交接。取得工作階段鎖後，在 `AGENTIC_GIT_HOME/dispatch` 下排他建立任務目錄並同步到磁碟。目錄名稱來自派工編號的 SHA-256。啟動新快照後另核對原始與最近一次交接、工作區身分、提交、目錄樹、索引及受保護的檔案。
2. 啟動與結果各自保存簽署紀錄。`request.argv_sha256` 使用命令與引數的緊湊 UTF-8 JSON 陣列計算。派工紀錄不保存指令明文。指紋未涵蓋環境變數、命令檔內容或外部服務狀態。調度器仍須控制這些輸入。
3. 同一編號可能啟動零次。例如剛登記就中斷，紀錄會留待查核。重送不會自動取回名額。若子程序已完成，但啟動器在記錄結果前中斷，草稿即使為 `ready`，派工狀態仍會是 `pending`。
4. 僅適用同一可信本機管理目錄，須保留任務目錄及簽章金鑰。變更管理目錄、刪除紀錄、更換編號、使用普通 `run` 或直接執行命令都會離開此保護範圍。請保留需要防止重送的所有紀錄。沒有跨主機協調、結果自動回收或對外部副作用的交易保證。

## 離線驗收

```sh
cargo build --release --locked -p agentic-git
python3 -B demo/check-draft-dispatch.py
python3 -B demo/check-draft-dispatch-failure.py
```

[派工與結果](../demo/check-draft-dispatch.py)及[競爭與中斷](../demo/check-draft-dispatch-failure.py)都使用拋棄式工作區。兩種 Git 格式各測 5 組基本情境、2 組並行與 6 個中斷或干擾情境。測試也核對舊的普通重試、查詢零寫入和執行者輸出。

本機相鄰的 `agentic-git-validation-1.68` 另存專案實際修改的隔離交接、1.67 舊備份升級、相同路徑換工作區身分和 8 個程序競爭的紀錄。只驗證 macOS arm64。以上啟動均為本機測試子程序，沒有呼叫模型，無法從這批數字推估模型自然誤操作率。
