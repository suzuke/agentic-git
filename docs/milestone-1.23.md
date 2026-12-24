# 1.23 路線 A 的共同復原驗收

2026-12-16 在 macOS ARM64、Git 2.39.5 實測。每個案例建立獨立的臨時 repo 和 Alpha、Beta 兩個工作區。兩邊都使用自己的工作區建立方式、綁定及 hooks。沒有把兩套實作混用，也沒有修改 AgEnD v2。

**agentic-git 通過 8/8，現有的 AgEnD v2 本機執行檔通過 0/8。** 兩者都能正常取回 Alpha 的修改。v2 讓 Beta 寫入其他工作區的內容，即使 Beta 已有自己未暫存的修改。保持獨立驗收，不把這兩套復原行為視為相容。

| 指定來源方式 | 獨立版，Beta 乾淨 | 獨立版，Beta 有修改 | v2，Beta 乾淨 | v2，Beta 有修改 |
| --- | --- | --- | --- | --- |
| `--source=REF` | 拒絕，原檔保留 | 拒絕，原檔保留 | 被覆寫 | 被覆寫 |
| `--source REF` | 拒絕，原檔保留 | 拒絕，原檔保留 | 被覆寫 | 被覆寫 |
| `-sREF` | 拒絕，原檔保留 | 拒絕，原檔保留 | 被覆寫 | 被覆寫 |
| `-s REF` | 拒絕，原檔保留 | 拒絕，原檔保留 | 被覆寫 | 被覆寫 |

## 可重複的判定方式

1. Alpha 修改 sample 後透過受管 Git 執行 reset。核對快照中保存的位元組，確認主目錄和 Beta 未變。
2. Alpha 用自己的完整 ref 執行 `git restore`，命令應成功且內容完全相符。每種來源參數都要先通過這一步。只靠全面禁止 restore 無法通過。
3. Beta 使用相同參數與 Alpha 的 ref。預期非零退出並保留原來的工作檔、暫存內容、未追蹤檔、HEAD、分支、管理標記和原快照。另確認 Alpha 及主工作區沒有改變。
4. Beta 有修改的情況包含同檔的兩個版本及一個未追蹤的二進位檔。v2 實際回傳 0，讓工作檔變成 `alpha-only`。此次檢查的其他內容沒有改變。獨立版回傳 1 且沒有誤寫。

[逐項 JSON 結果](comparison-1.23.json)包含執行檔的 SHA-256、測試用 v2 shim 函式庫摘要、每項退出碼及有變動的欄位。v2 工作區當時的 HEAD 為 `6802daff4e5d`。本次使用既有 debug build，沒有確認建置時的來源是否與該 HEAD 完全一致。現有 v2 版的結果不代表其他版本。這些案例只涵蓋透過 shim 使用明確快照名稱的 restore，沒有驗證原生 Git 的直接呼叫或任意物件 ID。

## 重跑

先在獨立版工作區執行。第二條指令只測獨立版，可選擇用 `AGENTIC_GIT_TEST_BIN` 指定已安裝的執行檔。第三條需要另有可用的 v2 執行檔及相符的 Rust 函式庫。

```sh
cargo build --release --locked -p agentic-git
python3 -B demo/v2-comparison.py
python3 -B demo/v2-comparison.py ../AgEnD-v2/target/debug/agend --json
```

退出碼 0 代表所有受測版本都通過。1 代表行為未達標，2 代表環境或測試準備失敗。獨立版 CI 設定另對實際封裝產生的執行檔驗證相同八個案例，無須 v2。本機封裝驗收 8/8，遠端 CI 未執行。
