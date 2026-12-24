# agentic-git 開發與驗證進度

**0.3.0-alpha.1 是原始碼預覽版。** 目前的工作是整合獨立儲存庫，保留舊版相容性，核對離線測試、套件和原始碼審查結果。版本標籤與套件發布另行決定。

## 目前目標 · 1.72 短任務派工身分核對

重啟後，調度器有時只能看到已完成的工作。僅憑工作編號和完成狀態，無法確認這次派工就是當初核准的請求。若缺少獨立保存的可信請求紀錄，保留待查，勿自動驗收或重送。詳見[調度器核對方式](docs/milestone-1.69.md)。

下一步要分別核對原始派工、預期決策、實際決策與可確認的執行結果。分開記錄身分不一致、錯誤放行、正常誤擋與證據不足。先確認正常任務與重啟後的紀錄可追溯，再評估能否擴大自動處理。現有的一般回歸測試不能替代這項驗收。

另外保留兩項獨立驗證。1.60 需確認原生沙箱下的寫入與復原。1.63 只觀察原本就要執行且有授權的工作區交接。離線重播不列入自然事件。

## 從原始碼核對

在 macOS 或 Linux 的儲存庫根目錄執行。需要 Git、Rust 與 Python 3.9 以上。

```sh
cargo test --workspace --locked
cargo build --release --locked -p agentic-git
python3 -B demo/verify-recovery.py --agent-only --json
```

[完整的離線檢查](demo/README.md#offline-recovery-checks)和[持續整合流程](.github/workflows/ci.yml)涵蓋更多情境。模擬工作流程、原生沙箱、模型實測與現場交接請分開記錄。

## 階段成果

| 進度 | 說明與驗證範圍 |
|---|---|
| 1.1 至 1.30 | [工作區隔離](docs/milestone-1.1.md)、[快照效能](docs/milestone-1.2.md)、[先決條件](docs/milestone-1.15.md)、[離線驗收](docs/milestone-1.22.md)、[終端試用](docs/milestone-1.30.md) |
| 1.42 | [跨工作區復原對照](docs/milestone-1.42.md) |
| 1.64 至 1.67 | [保護草稿](docs/milestone-1.64.md)、[受保護重試](docs/milestone-1.65.md)、[交接判斷](docs/milestone-1.66.md)、[分層修復](docs/milestone-1.67.md) |
| 1.68 至 1.71 | [限次派工](docs/milestone-1.68.md)、[重試成本與重啟後核對](docs/milestone-1.69.md) |

階段文件反映當時的環境與結果。部分舊研究使用相鄰的本機驗證目錄、舊二進位檔或獨立授權的工具。這些材料未隨儲存庫提供，請從上面的離線檢查開始。
