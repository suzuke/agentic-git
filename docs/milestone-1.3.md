# 1.3 CLI 保護狀態驗收

[驗收腳本](../demo/live-cli.py) 每個 CLI 輸出一行 JSON，只要任一 CLI 未驗證成功，整體退出碼就是 1。輸出不轉印模型對話或原始錯誤。這是測試介面的狀態，不能推論日常所有 shell 的操作都受保護。

| 狀態 | 意義 |
|---|---|
| verified | 實際命中 shim、快照內容正確、還原成功且主目錄未變 |
| started_only | CLI 成功退出，但沒有執行測試腳本的證據 |
| path_mismatch | 子行程解析到的 git 路徑不符，已在改檔前停止 |
| snapshot_refused | 快照失敗，破壞性操作遭拒，修改仍在 |
| git_index_lock | Git 無法取得 index.lock，修改仍在。snapshot_matches 表示一份快照的 sample 是否逐位元組相符 |
| operator_recovered | 原生流程未通過，另由外層測試程序驗證可救回 |
| timeout | 逾時，終止本次測試的行程群組 |
| expired | CLI 回報認證已過期 |
| content_mismatch | 寫回或快照內容不符 |

其他狀態如主目錄被更動、快照數不符、測試環境錯誤等皆回傳非零。執行時可用 TRIAL_TIMEOUT_SECONDS 調整秒數，預設 100。

## 離線回歸

```sh
cargo build --release --locked -p agentic-git
python3 -B demo/check-cli-report.py -v
```

八項皆通過。使用臨時執行檔模擬 CLI 行為，實際執行 Git 和 agentic-git。驗證只有 verified 退出碼為 0。已加入本機 CI 定義，尚未在遠端執行。

1.19 擴充至 18 項離線測試，全部通過。另一個程序持有 Git 鎖時，CLI 自己退出 0 或 1 都會辨識出鎖檔問題。測試確認鎖檔與修改保留，快照多一個換行也會判為內容不符。另見 [Codex 沙箱診斷](milestone-1.15.md#119-判讀原生操作的先決條件)。

## 真實流程

需使用本機登入及模型額度。以下重跑設定使用 45 秒上限。以 [1.2 補驗](milestone-1.2.md) 和本次結果分別記錄免費與已設定服務的差異。

```sh
TRIAL_OPENCODE_MODEL=opencode-go/deepseek-v4.1-flash TRIAL_TIMEOUT_SECONDS=45 python3 -Bu demo/live-cli.py claude codex opencode
```

2026-12-16 本機真模型重跑的整體退出碼為 1，符合預期。

```jsonl
{"cli": "claude", "exit_code": 0, "shim": true, "snapshots": 1, "status": "verified"}
{"cli": "codex", "edit_retained": true, "exit_code": 0, "shim": true, "snapshots": 0, "status": "operator_recovered"}
{"cli": "opencode", "exit_code": 1, "shim": false, "snapshots": 0, "status": "expired"}
```

Codex 自己的退出碼為 0，但建立快照數為零，必須由外層救援。OpenCode Go 在進入腳本前回報憑證過期，shim 欄位為 false 代表沒有命中證據，不能據此判定 PATH 有問題。Claude Code 的單一固定情境通過。
