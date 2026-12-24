# 1.9 復原前核對快照版本

在同一工作區建立 A、B 兩份快照，讀取 A 的清單後，把 A 的 ref 移到 B。既有的預覽跟隨 ref，顯示 B 的內容。現在呼叫端可從同一筆清單取得 ref 和完整的 oid，預覽與執行都傳入 `--expect-oid`。這個選項不接受自動挑選快照。

[指令用法](../README.zh-TW.md#復原指定版本) · [驗收腳本](../demo/check-expect-oid.py)

- 所有模式共用工作區身分驗證及 OID 核對，接著才會計算差異、建立復原前快照或取得暫存區鎖。真正交給 Git 的來源是由該 ref 解析出的完整 OID。
- 使用指定版本時，查詢原始物件以避免本機 replace 規則將相同 OID 導向不同內容。這個條件不鎖定目的端，其他程序仍可能修改檔案。
- 兩種實際 Git 倉庫格式（SHA-1、SHA-256）各自驗證工作區、同時暫存、只復原暫存區及其預覽。測試涵蓋 ref 改指同工作區的另一個合法快照、ref 被刪除、跨工作區、無效輸入及本機替代物件。拒絕時核對 refs、暫存區檔案、追蹤與未追蹤內容均不變。

## 本機重跑

```sh
cargo build --release --locked
python3 -B demo/check-expect-oid.py
python3 -B demo/check-inventory.py
python3 -B demo/check-index.py
python3 -B demo/check-ref-failure.py
python3 -B demo/check-cli-report.py
bash demo/worktree-isolation.sh "$PWD/target/release/agentic-git"
GIT_CONFIG_GLOBAL=/dev/null cargo test --workspace --locked --no-fail-fast
cargo clippy --workspace --locked --all-targets -- -D warnings
```

上述測試在本機通過，包含 358 項一般 Rust 測試及 11 項離線 CLI 測試。新增 SHA-1 與 SHA-256 驗收至 CI 定義，未在遠端執行。不改變 1.4 發布門檻。
