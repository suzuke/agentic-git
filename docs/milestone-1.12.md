# OpenCode 本機模型驗收

2026-12-16 在 macOS、本機 Ollama 0.40.16、Qwen3 0.6B 和 OpenCode 1.19.4 測試。遠端的 opencode/hy4-flash-free 在 45 秒後逾時，沒有執行腳本。本機改用只監聽 127.0.0.1、關閉雲端推論的獨立 Ollama 服務及拋棄式模型目錄。測試本身不下載模型，也不改變日常使用的 OpenCode 設定。

## 重跑

準備已載入本機模型的 Ollama 端點。下例使用預設埠，實際測試使用臨時埠。不要把代理雲端服務的端點當成本機推論。

```sh
cargo build --release --locked
TRIAL_OLLAMA_PORT=11434 TRIAL_OLLAMA_MODEL=qwen3:0.6b TRIAL_TIMEOUT_SECONDS=45 \
  python3 -B demo/live-cli.py opencode
python3 -B demo/check-cli-report.py
```

測試使用獨立 HOME、XDG 目錄和只包含本機端點的 provider 設定。保留 `--pure`，唯一允許的工具命令是 `sh ./trial.sh`。模型只回覆成功而沒有呼叫工具時，狀態為 started_only。若缺少完成該命令的工具事件，即使檔案驗證通過也會回報 tool_unconfirmed。

## 結果

| 原始三輪 | 工具完成 | 命中 shim | 快照數 | 結果 |
| --- | --- | --- | ---: | --- |
| 1 | 是 | 是 | 1 | verified |
| 2 | 是 | 是 | 1 | verified |
| 3 | 否 | 否 | 0 | started_only |

成功案例同時驗證快照原文、檔案復原、主目錄未變、受管工作區的 HEAD、index 項目和標記未變。這只能證明受控腳本可行，小型模型有時不會呼叫工具。另有 15 個離線測試通過，包括假回覆、暫存區被意外改動及忽略無效端點的情況。

三輪都另有 snapshot_inventory_error。它來自 OpenCode 自己的獨立 Git 快照目錄。原生 Git 對照顯示它會接續使用 diff-files、ls-files、check-ignore、add 及 write-tree。後續調整需確保 add 不會寫入受管工作區的真正 index。Codex 沙箱問題仍在，維持不發布。

## 1.13 獨立快照目錄

2026-12-16 在拋棄式工作區重播 OpenCode 1.19.4 的指令，確認原有路由會移除批次 `add` 指定的 `--git-dir`，把原本要交給 OpenCode 的檔案暫存進使用者的 index。僅開放 `diff-files` 會讓後續這個風險浮現。

現在只在受管工作區根目錄，且工作區綁定、環境、目錄結構和參數都符合預期時，保留 OpenCode 指定的獨立 Git 目錄。OpenCode 使用工作區絕對路徑的 SHA-1 作為目錄名稱，這個雜湊只用來配對路徑。允許它透過 `objects/info/alternates` 讀取同一個 repo 的既有物件。新增的物件及 index 都留在獨立目錄。其他工作區、額外參數、重新導向的 index 或無法辨識的外部批次暫存會遭拒絕。

```sh
python3 -B demo/check-opencode-store.py
python3 -B demo/check-cli-report.py
```

離線重播驗證了原有暫存內容、工作區、兄弟工作區、主目錄、refs 和管理標記均未被誤改。另有 16 項回報測試通過。本機模型驗收現在會讀取 OpenCode 回報的 Git tree，檢查測試腳本、基準檔和執行後才產生的 Git 路徑檔，避免把預先填好的 index 當成成功。缺少證據或仍有清單錯誤時回報 `opencode_snapshot_unconfirmed`，退出碼為 1。

| 加強後的三批測試 | 完整通過 | 僅啟動 | 快照清單錯誤 |
| --- | ---: | ---: | ---: |
| 第一批 | 1 | 2 | 0 |
| 第二批 | 2 | 1 | 0 |
| 加入拒絕未辨識的獨立目錄操作後 | 2 | 1 | 0 |

以上是同一本機模型與固定腳本的九輪實測。五次工具呼叫皆完成雙方快照及復原檢查，四次未執行工具。測試結束已移除本次的模型目錄並關閉臨時服務。未測試所有版本或其他 provider。OpenCode 會把可見的未追蹤檔案包含在自己的本機快照中，本次也觀察到 `.agend-managed` 的副本。agentic-git 自己的復原仍排除這個標記。相同使用者權限下的 PATH 工具無法提供系統層隔離。
