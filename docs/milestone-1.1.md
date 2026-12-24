# 1.1 驗收紀錄 · 2026-12-16

**決策：暫緩對外試用。** 測試環境為 macOS ARM64、Git 2.39.5、agentic-git 0.3.0-alpha.1。多個工作目錄的快照和復原案例通過，三種 CLI 的實際支援狀況卻不同。版本啟動成功不能代表 Agent 在自己的 shell 內也使用受管 Git。

## 真實 CLI

[測試程式](../demo/live-cli.py) 讓模型只執行固定的 sh ./trial.sh。腳本驗證 git 路徑，寫入合成內容，執行 git restore --worktree -- sample。外部測試再比對主目錄、快照內容及還原結果。這是工具呼叫測試，沒有驗證模型能獨立完成開發任務。各 CLI 的實驗在開發過程中分批執行，並非全部在最後一次編譯後重跑。

| CLI | 觀察 | 判定 |
|---|---|---|
| Claude Code 2.1.347 | Haiku 執行腳本，實際命中 shim，產生一份快照並取回 live-fixture。重跑成功 | 此情境通過 |
| Codex CLI 0.178.0 | 初次測試 shell 的 git 路徑不符，腳本寫入前停止。停用 login shell 與 shell snapshot 後命中 shim，workspace-write 下建立快照收到 Operation not permitted | 完整流程未通過。strict 保留未提交修改，獨立的外層測試程序另行執行受管操作並成功取回修改 |
| OpenCode 1.19.4 | Go 回報金鑰過期，OpenRouter free 及 OpenCode 兩個免費模型各等待 100 秒仍未完成 | 尚未取得有效工具呼叫證據，不能推論是 shim 問題 |

保留 Codex 沙箱。直接用 run 啟動 codex 時現在會提示相容性問題。結束摘要顯示設定的快照模式，無法保證子 shell 一定沿用 PATH。外層復原僅為測試對照，產品未自動代替 CLI 重試。

## 並行、中斷及成本

[可重跑的腳本](../demo/reliability.py) 使用暫存 repo，直接執行受管 Git，不需登入。兩個獨立 worktree 各跑五輪 reset 及復原，共十次。每輪核對主目錄和雙方的 sample、HEAD、索引項目及管理標記，沒有發現跨目錄誤寫。

在快照執行到 commit-tree 前中止測試程序群組。首次發現一份暫存索引殘留，已改為 write-tree 結束後立即移除。重測此中斷位置沒有殘留，原修改仍在，重試後能還原。更早的中斷點、斷電及完整故障矩陣尚未驗證。

| 已追蹤檔案數 | 原生 Git 中位數 | 含快照的 Git 中位數 | 每次增加 | 六份快照的 loose object 增量 |
|---|---:|---:|---:|---:|
| 100 | 71.5 ms | 246.8 ms | 175.3 ms | 72 KiB |
| 10,000 | 95.2 ms | 1,793.0 ms | 1,697.8 ms | 72 KiB |

每組各跑六次，交替先後順序。只改 sample，其他檔案各 1 KiB，計時包含程序啟動。使用 git count-objects -v 的 size，未計算整個磁碟占用。第一次出現負增量是量測中發生物件打包，因此正式樣本僅在臨時 repo 關閉 gc.auto。兩組都驗證七天清理會刪除人工建立的過期 ref，保留六個新 ref，最新內容可復原。刪 ref 不等於立即回收 Git 物件。這是本機單輪基線，未做跨機器或大檔案推估。

## 與 AgEnD v2 的共同驗收

v2 基準為本機 6802daf。agend-shim 單元測試 59 項，shim_git、shim_location_matrix、shim_route_scope 整合測試分別 14、6、10 項，皆通過。後續見 [1.23 兩工作區共同驗收](milestone-1.23.md)。

[對照腳本](../demo/v2-comparison.py) 使用 v2 的 install_hooks、真實 agend 執行檔及兩組測試 binding。Alpha 的 reset 產生快照，自身復原正常。Beta 在自己的合法工作目錄執行 git restore 並明確指定 Alpha 的快照 ref 時，sample 變為 alpha-only。腳本以 exit 1 標示未通過。這與自動選錯唯一快照不同，需在 v2 的 Git 來源規則另行修正。本次沒有修改 v2 原始碼。

獨立版在相同的直接指定來源情境也曾誤寫。現在對受管 restore、checkout、reset、switch 和 read-tree 的顯式快照名稱核對工作目錄來源，拒絕其他工作目錄、沒有來源資料和簡寫的 ref，保留同目錄完整 ref 的 checkout。此規則限制快照名稱，並非對所有物件 ID、別名或直接呼叫原生 Git 的存取控制。

## 重跑方式

在 agentic-git-0.3 根目錄執行。測試會自行建立臨時 Git repo。

```sh
cargo build --release --locked
cargo test --workspace --locked
cargo clippy --workspace --locked -- -D warnings
python3 -B demo/reliability.py
bash demo/worktree-isolation.sh "$PWD/target/release/agentic-git"
(cd ../AgEnD-v2 && cargo test --locked -p agend-shim && cargo test --locked -p agend --test shim_git --test shim_route_scope --test shim_location_matrix)
python3 -B demo/v2-comparison.py ../AgEnD-v2/target/debug/agend
```

真模型指令需本機登入並消耗額度，只在明確指定 CLI 時執行。Codex 外層救援成功仍回傳非零，避免誤當原生通過。

```sh
python3 -B demo/live-cli.py claude
python3 -B demo/live-cli.py codex
python3 -B demo/live-cli.py opencode
```
