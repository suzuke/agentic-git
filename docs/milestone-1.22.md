# 1.22 本機整合驗收

2026-12-16，macOS ARM64，Apple Git 2.39.5，Rust 與 Cargo 1.98.1，Python 3.11.8，Codex CLI 0.178.0。版本為 `0.3.0-alpha.1`。工作區以 `07409a6e489f` 為基底，封裝來源記錄為 `dirty: true`。該提交本身無法重建這份試用版。未建立新提交、標籤或公開套件。

## 可以驗證的範圍

| 檢查 | 本機結果 |
| --- | --- |
| Rust 全工作區 | 384 項通過，0 失敗，0 略過。含 18 項平時略過的測試，五個持續測試各跑 60 秒 |
| 靜態檢查 | Clippy 全目標、git diff --check 和新增 Rust 模組的格式檢查通過 |
| 工作區 rustfmt | 未通過。基底有 20 個檔案與 rustfmt 不符，現有 19 個，均在原先名單內 |
| 安裝後的 CLI | 在含空白、中文的安裝路徑和沒有開發版 target 的新目錄執行，18 組離線驗收通過，另通過 5 項驗收工具和 3 項沙箱診斷工具自測 |
| Cargo 封裝 | 三個 crate 都能從封裝建置。逐一核對 47 個 Rust 來源檔及封裝內附帶的原始檔案 |
| 封裝後再安裝 | 從本機套件庫安裝，最初的隔離測試和相同的 18 組延伸驗收全部通過。兩次的驗收項目與順序相同 |
| 原始跨工作區案例 | Beta 無自己的快照時拒絕寫入，sample 及標記保留。Alpha 可以取回自己的修改，主目錄不變 |
| Codex workspace-write | 未通過。首次使用無法寫入識別碼，有識別碼可保存修改，原生 Git 仍無法建立 index.lock。三種失敗都保留修改 |

### 從工作區重跑

```sh
cargo build --release --locked -p agentic-git
GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1 AGENTIC_SOAK_DURATION=60 \
  cargo test --workspace --locked --no-fail-fast -- --include-ignored
cargo clippy --workspace --locked --all-targets -- -D warnings
python3 -B demo/test-verify-recovery.py
python3 -B demo/test-codex-sandbox.py
python3 -B demo/verify-recovery.py --extended --json
```

預設與延伸模式的差異見[驗收說明](../demo/README.md#offline-recovery-checks)。`live_cli_tested` 固定為 false。真實的 Claude Code 和 OpenCode 結果是先前階段的單獨實測，見 [CLI 狀態](milestone-1.3.md)與 [OpenCode 九輪本機測試](milestone-1.12.md)。這一輪沒有呼叫模型。

### 核對封裝

在使用標準 Cargo 來源設定的環境從工作區根目錄執行。已有完整依賴快取時可加上 `--offline`。

```sh
cargo package --workspace --locked --allow-dirty --target-dir target/package-candidate
bash demo/worktree-isolation.sh "$PWD/target/package-candidate/debug/agentic-git"
shasum -a 256 target/package-candidate/package/*.crate
```

本機的套件鏡像會把尚未發布的本機依賴轉至鏡像查找。驗收時使用暫時的 Cargo 目錄，從現有快取讀取依賴，依 Cargo.lock 核對 66 個 SHA-256，再離線建置。另用三個實際封裝與鎖定依賴組成暫時的本機套件庫，從乾淨目錄按名稱及版本安裝。沒有修改使用者的 Cargo 設定。

| 本次檔案 | SHA-256 |
| --- | --- |
| agentic-audit-append-0.2.1.crate | `7c4a919aac384b7bff3808732b3a93b54c1da547226ddb17be5bff4812c66a71` |
| agentic-git-core-0.2.1.crate | `477be3d6a78f49b874e3fe6d8a076a5b953b132ad71bd71cd145cf1d3cb8a230` |
| agentic-git-0.3.0-alpha.1.crate | `331296dfd951b19017a3913fb5fe846a2b097efab416e6eec6844241eefd7721` |

這些摘要只識別本機這一批檔案。其他編譯器、版本控制狀態或重新打包可能產生不同摘要。

### 仍待確認

```sh
python3 -B demo/codex-sandbox.py --require-native
```

本機退出碼 1，最後一列為 `native_unavailable`。[判讀方式](milestone-1.15.md#119-判讀原生操作的先決條件)。保留原本的沙箱政策。這項先決條件通過後，仍需另驗證真實 CLI 在自己的 shell 呼叫受管 Git、成功建立快照、取回指定修改，且其他工作區不受影響。1.4 尚未通過，維持本機試用。遠端 CI、Linux 與 Windows 未在這輪執行。
