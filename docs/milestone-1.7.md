# 1.7 選用暫存區備份的延遲

驗收門檻為額外耗時下降至少 20%。在同一台 macOS 機器上使用 release 建置，每輪建立 10,000 個檔案，交替執行各六次開啟與關閉備份的受保護 reset --hard。每次都核對工作區快照，開啟備份時另核對第二個 parent 的暫存內容。計時範圍包含 shim 及 Git 指令，不含驗證。

| 版本與輪次 | 關閉中位數 ms | 開啟中位數 ms | 開啟減關閉 ms |
| --- | ---: | ---: | ---: |
| 修改前 1 | 463.2 | 569.4 | 106.2 |
| 修改前 2 | 384.2 | 509.2 | 125.0 |
| 修改前 3 | 451.3 | 544.1 | 92.8 |
| 修改後 1 | 328.7 | 345.6 | 16.9 |
| 修改後 2 | 413.7 | 410.4 | −3.3 |
| 修改後 3 | 430.1 | 423.4 | −6.7 |

三輪差值的中位數從 106.2 ms 降至 −3.3 ms，達到上限 84.96 ms。兩個負數視為測量波動。以開啟備份的整體耗時來看，三輪中位數由 544.1 ms 降至 410.4 ms，約降低 24.6%。前後測分開執行，系統負載及快取都有可能影響比較，這些數字只代表本機結果。

工作區識別、索引副本及備份共用一次 Git 管理目錄查詢。只有選用備份時才新增執行緒。工作區與暫存區各自使用私有 index，兩者都完成才寫入快照 ref。這不會鎖住使用者的整個工作區，其他程序同時編輯檔案時仍無法保證兩份內容是同一瞬間的狀態。

## 重跑

```sh
cargo build --release --locked
for i in 1 2 3; do python3 -B demo/profile-index.py || exit 1; done
python3 -B demo/check-index.py
python3 -B demo/check-ref-failure.py
python3 -B demo/check-cli-report.py
GIT_CONFIG_GLOBAL=/dev/null cargo test --workspace --locked --no-fail-fast
cargo clippy --workspace --locked -- -D warnings
```

故障測試分別使用無法建立工作區索引的暫存目錄，以及暫存區的 intent-to-add 項目。嚴格模式必須拒絕 reset，保持原內容和 refs，清除私有索引。解除故障後須能重試並取回兩個不同版本。
