# 代理 shell 的快照檢查

## 1.40 在 Agent 真正執行工具的環境停止第一筆寫入

2026-12-17　`python3 -B demo/codex-sandbox.py --require-native` 在 macOS 透過 `agentic-git run` 啟動 Codex CLI 0.178.0 的 `sandbox` 命令，再由沙箱內的 shell 使用 `AGENTIC_GIT_BIN` 執行預檢。只有預檢成功才建立一次性測試檔。這項對照不會呼叫模型。

實測 `agent_preflight` 回報 `edit_started: false`，原因是 `worktree_metadata`。內層腳本依約退出 78，外層 `--require-native` 回報 `native_unavailable` 並退出 1。三組獨立 Git 對照保留原修改。已建立識別碼時，快照內容正確，原生 Git 仍無法取得 `index.lock`。外層預檢通過無法證明內層具備權限。

`python3 -B demo/test-codex-sandbox.py` 的五個離線測試涵蓋正常復原、CLI 路徑遺失、PATH 遭替換、預覽失敗、寫回失敗與診斷退出碼。正常對照使用相同 ref 與完整 OID 核對 JSON 預覽及實際結果，只有內容和工作區均符合才通過。受限環境若無法預覽，就不執行寫回。

## 1.15 首次檢查

2026-12-16 在 macOS、Git 2.39.5、Codex CLI 0.178.0 實測。目的是在改檔前分辨 Git 路徑、綁定和寫入權限。執行 `snapshots doctor` 時要和代理使用相同的 shell、工作目錄及沙箱，結果才有參考價值。

| 拋棄式工作區 | 檢查與實際操作 | 原修改 |
| --- | --- | --- |
| 一般受管 shell | 13 項檢查通過 | 不變 |
| Codex workspace-write | 12 項通過，worktree_metadata 失敗 | 不變 |
| 同一沙箱首次使用受管 Git | 無法建立工作區識別碼，嚴格模式拒絕執行 | 保留 |
| 同一沙箱原生 Git | 無法建立 index.lock，退出碼 128 | 保留 |
| 同一沙箱已有識別碼 | 成功保存一份新快照，原生 Git 仍無法建立 index.lock | 保留，另有備份 |

`worktree_id` 只代表現有識別碼可接受，首次尚未建立也合法。`worktree_metadata` 會嘗試建立隨機檔，未有識別碼時也會確認能建立硬連結。`index` 只檢查當下能否讀取、是否已有鎖檔，使用備份選項時另檢查支援的暫存內容。這些檢查不會建立真正的 index.lock。

## 重跑

```sh
cargo build --release --locked
python3 -B demo/check-doctor.py
python3 -B demo/codex-sandbox.py
```

最後一項需要 macOS 和 Codex CLI，只執行 sandbox 子命令，不呼叫模型。測試使用拋棄式 repo 和工作區，核對原始檔案、index、識別碼、refs、管理標記與測試檔清理。已有識別碼的對照先在一般 shell 完成一次成功的受管復原，再把不同的修改交給沙箱。這個對照與外層救援都不算 Codex 原生通過。維持 1.4 不發布。

## 1.19 判讀原生操作的先決條件

```sh
python3 -B demo/test-codex-sandbox.py
python3 -B demo/codex-sandbox.py --require-native
```

第一個指令只使用本機 Git 和拋棄式工作區，驗證成功、無法從快照救回及錯誤退出三種情況。第二個指令才會執行 Codex 的 workspace-write 沙箱。受管 Git 成功時，還要在同一沙箱政策下用完整 OID 取回原修改。任一項失敗都不能通過。

| 最後一列 status | 預設退出碼 | --require-native 退出碼 |
| --- | --- | --- |
| native_ready | 0 | 0 |
| native_unavailable | 0 | 1 |
| diagnostic_error | 2 | 2 |

本機重跑兩種模式的結果一致。未通過的檢查是 `worktree_metadata`。首次建立識別碼失敗，原生 Git 及已有識別碼的受管 Git 均無法取得 index.lock。後者雖已保存一份逐位元組相符的快照，仍列為 `native_unavailable`。三項操作都保留原先修改。預設退出碼 0 代表完成診斷，需以 `--require-native` 檢查可用性。兩種模式的 `live_cli_tested` 都是 false，通過仍需另跑真實模型測試。
