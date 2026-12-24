# 1.2 快照延遲與 1.1 補驗 · 2026-12-16

**效能驗收通過，三種 CLI 的完整支援仍未通過。** 測試使用 macOS ARM64、Git 2.39.5、同一台機器的 release 建置。兩個本機 binary 都標為 0.3.0-alpha.1，沒有對外發布。

## 三輪對照

每輪重新建立 10,000 個已追蹤檔案，變更一個 sample 檔。原生 Git、修改前、修改後各六次交替執行同一個 reset --hard。每次檢查工作目錄回到基線，兩份快照的 sample 等於本輪修改，且整棵 Git tree 的物件 ID 一致。共 18 組皆通過。

| 輪次 | 原生 Git ms | 舊版 ms | 新版 ms | 舊版額外 ms | 新版額外 ms |
|---|---:|---:|---:|---:|---:|
| 1 | 91.54 | 1785.20 | 325.53 | 1693.66 | 233.99 |
| 2 | 93.52 | 1813.45 | 358.74 | 1719.93 | 265.22 |
| 3 | 91.03 | 1808.61 | 320.40 | 1717.58 | 229.37 |

每欄為該輪中位數。先扣除同輪原生耗時，再取三輪差值的中位數，額外耗時由 1717.58 ms 降為 233.99 ms，降低 **86.38%**。這不是所有 Git 指令的加速比例。樣本為本機單檔小幅修改，未驗證 LFS、大量二進位變更或網路磁碟。

另在每輪各版本多跑一次 Git Trace2，未混入上述計時。三輪的 add 中位數從 1400.04 ms 降為 20.17 ms，write-tree 從 71.75 ms 降為 3.89 ms。新版本 ls-files 檢查約 3 ms。詳見[量測原始摘要](profile-1.2.txt)。

## 實作與正確性

[建立快照](../crates/agentic-git/src/snapshot.rs)時，對至少 128 KiB 的一般 Git 索引複製一份私有副本並保留修改時間，沿用 Git 的檔案資訊快取。仍執行 add -A 納入實際變更與未追蹤檔。若有替代索引、特殊旗標、衝突或管理標記等不適用情形，退回空白暫存索引。未改動工作目錄原本的索引。

新增測試核對已暫存後又修改的內容、刪檔、未追蹤檔、管理標記、原始索引逐位元組不變，以及 assume-unchanged 退回完整掃描後的 tree 一致性。一般測試 355 通過、0 失敗、18 個既有壓力測試略過。Clippy、release 建置、雙工作目錄隔離、復原示範、五輪並行、中斷重試、過期清理都通過。另一次萬檔驗證為 Git 93.0 ms、受管 325.8 ms。

## 真實 CLI 補驗

- Claude Code 2.1.347 在受控腳本內命中受管 Git，產生一份快照，還原後內容正確。
- Codex CLI 0.178.0 命中受管 Git。沙箱內快照未產生，嚴格模式拒絕操作且編輯仍在。外層獨立測試成功保存和取回變更。不可把外層救援當作原生通過。
- OpenCode 1.19.4 用免費模型重試，100 秒逾時。沒有足夠證據判斷是模型端或 CLI 端問題。未變更金鑰或放寬權限。

## 重跑

[效能腳本](../demo/profile-snapshot.py) 需提供修改前的執行檔。此工作區已備份於 target/before12/agentic-git，清除 target 前另行保存。僅在腳本自建的暫存專案切換 shim。

```sh
cargo build --release --locked
python3 -B demo/profile-snapshot.py target/before12/agentic-git 3
python3 -B demo/reliability.py
cargo test --workspace --locked
cargo clippy --workspace --locked -- -D warnings
```

- baseline SHA-256 `c632629dd2c305f1d35af6531e95433f097f89569236e08441e95d4969f24029`
- optimized SHA-256 `ead9baeae061ffe02485febab07d742a3593eb4516fc8a0060e79d7617b1747b`
