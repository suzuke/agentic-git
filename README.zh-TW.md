# agentic-git

給 AI 程式助手的 Git 操作防護與快照工具。

**0.3.0-alpha.1 原始碼預覽版**。開發已回到這個獨立儲存庫，延續 [AgEnD Terminal 的程式碼](https://github.com/suzuke/agend-terminal/tree/184a5feff9d530834e44c4324118e0966675494f/vendor/agentic-git)。公開套件 0.2.5 尚未包含這次的復原功能。

```sh
cargo build --release --locked -p agentic-git
python3 -B demo/verify-recovery.py --agent-only --json
```

這項離線檢查使用一次性 Git 工作區。自動交接前請先看[驗證範圍與限制](GOALS.md)。

[Agent 非互動驗收](demo/check-agent-session.py) · [雙工作區隔離](demo/multi-agent/README.md) · [AgEnD v2 對照](docs/milestone-1.42.md)

工作區包含 Git 工具、共用契約和稽核紀錄寫入套件。三者可在本機共同建置。[現有發布流程](.github/workflows/release.yml)只處理共用契約與 Git 工具，正式發布前還需確認套件庫能取得相符的 `agentic-audit-append` 版本。

## 接手已有暫存或草稿的工作區

用本機原始碼建置的版本。調度器在派工時加上 `--protect-drafts`。原先的試用包沒有這個選項。

```sh
cargo build --release --locked -p agentic-git
target/release/agentic-git run --agent alpha --branch alpha/work \
  --protect-drafts --no-summary -- sh -ec '"$AGENTIC_GIT_BIN" drafts check --json'
```

把 `--` 後面的檢查指令換成實際 Agent 即可派工。同一個 home、Agent 和分支可接手上次留下的工作區。保護範圍是這個工作區在啟動時已有的內容。新建工作區不會帶入原目錄的未提交修改。

- `draft_commit` 會在提交前拒絕夾帶草稿的版本。可以重新挑選要提交的內容。
- 交付前在同一工作階段執行 `"$AGENTIC_GIT_BIN" drafts check --json`。關注 `commit`、`index` 和 `worktree`。
- `draft_handoff` 表示不能交付。子程序成功時，調度器會收到退出碼 65。先保留工作區和啟動快照，暫停重新派工。

啟用後會把原暫存內容、工作檔和未追蹤且未忽略的檔案存入本機 Git 物件。請先排除敏感資料。建議搭配 `--checkpoint-file` 保存每次派工的版本。遇到問題不會自動覆寫檔案。[限制、復原與 9 組案例](docs/milestone-1.64.md)

### 同一工作區安全重試

**第一次派工就保留紀錄。** 在上面的 `--protect-drafts` 後加上 `--checkpoint-file "$first"`。調度器要先設定 `first` 和 `next`，兩者是工作區外可信目錄中不同且尚未使用的絕對路徑。

重試時沿用相同的 home、Agent 名稱、分支及工作區。`approved_head` 取自審核通過的完整提交 ID。快照紀錄裡的 `oid` 指向快照。事故後也別直接信任目前的 HEAD。

先在原始儲存庫執行唯讀分流。只有 `ready` 會讓下面的 `&&` 繼續派工。`repair` 表示先核對草稿修復建議，`review` 表示保留現場待審。兩者都不會寫回檔案。若有獨立核准的完整目錄樹，在 `triage` 加上 `--expect-tree "$approved_tree"`。[分流結果與限制](docs/milestone-1.66.md)

```sh
target/release/agentic-git drafts triage --agent alpha --branch alpha/work \
  --retry-from "$first" --expect-head "$approved_head" --json &&
target/release/agentic-git run --agent alpha --branch alpha/work \
  --protect-drafts --retry-from "$first" --expect-head "$approved_head" \
  --checkpoint-file "$next" --no-summary -- sh -ec '"$AGENTIC_GIT_BIN" drafts check --json'
```

看到 `draft_retry` 和退出碼 65，表示 Agent 尚未啟動。保留現場並核對差異。每次重試都用第一份紀錄，另給新的輸出檔名。單獨重開 `run` 會以現況為新基準，先前遺失的草稿可能被漏掉。[交接驗證與限制](docs/milestone-1.65.md)

### 只修復受損的草稿

分流回傳 `repair` 時，在原始儲存庫預覽要改的路徑與層。若指定 `--expect-tree`，後續操作都沿用相同值。

```sh
target/release/agentic-git drafts repair --agent alpha --branch alpha/work \
  --retry-from "$first" --expect-head "$approved_head" --dry-run --json
```

核准整份 `changes` 後，將核准的 `plan_id` 存入 `approved_plan`，把 `--dry-run` 換成 `--apply --expect-plan "$approved_plan"`。核對備份、任務內容和新的 `ready` 結果後再重試。遇到 `recovery_required` 要停止派工，保留工作區和備份。[驗證、復原和限制](docs/milestone-1.67.md)

### 防止佇列重複啟動

同一個核准任務重送時，沿用同一個 `job` 和可信的 `AGENTIC_GIT_HOME`。核對任務後，在上面的受保護 `run` 加上 `--retry-once "$job" --expect-tree "$approved_tree"`。若剛完成修復，另加 `--after-repair "$approved_plan"`。

Agent 的標準輸出維持原樣。調度器另外查結果。

```sh
target/release/agentic-git drafts status --job "$job" --json
```

**先核對請求。** 同一編號換指令，查到的 `completed` 仍屬於原指令。用調度器先前保存的 `request_sha256`、完整 `request` 和預期命令核對。相符且已完成才驗收產出。缺少可信紀錄、`pending` 或 `unavailable` 時暫停，勿換編號重送。

[派工範例](docs/milestone-1.68.md) · [重試成本與重啟後核對](docs/milestone-1.69.md)

## 讓 Agent 執行 Git

已有本機 `agentic-git-macos-arm64.zip` 時，解壓後在資料夾內執行 `./verify`。調度器會收到一份 JSON。檢查退出碼 0、`ok: true` 和 `binary_sha256`。範圍是兩種 Git 物件格式的非互動工作階段，不包含完整回歸或模型。詳見[套件用法](demo/AGENT.md)。

若工作流程依賴 Codex 的原生 Git 復原，改用 `./verify --require-codex-native`。須同時看到 `ok: true` 和 `codex_native.status` 為 `native_ready`。`checkpoint_preview: verified` 表示能檢視指定版本，`receipt_preview: verified` 表示能用測試目錄中的兩種紀錄取得相同預覽。任一欄缺少都不能推定該能力可用。實際工具環境的寫入預檢仍須通過。

在本機編譯後，先跑一個不用登入、不呼叫模型的自動驗收。

```sh
cargo build --release --locked -p agentic-git
python3 -B demo/verify-recovery.py --agent-only --json
export PATH="$PWD/target/release:$PATH"
```

在試用專案裡用 `agentic-git run --no-summary --agent alpha --branch alpha/work -- <Agent 命令>` 啟動。Agent 沿用一般 Git 指令。

1. 在 Agent 實際執行工具的環境先跑 `"$AGENTIC_GIT_BIN" snapshots doctor --json`。退出碼非零就停在改檔前。`run` 會提供同版本執行檔的絕對路徑。
2. 直接改檔或執行格式化工具前，先暫停其他寫入，執行 `"$AGENTIC_GIT_BIN" snapshots save --json`。成功後把完整 JSON 存到工作區外的任務紀錄。失敗就停下。
3. 指令被攔下時，讀取非零退出碼與標準錯誤中的原因，留在指定分支。完整原因另存於稽核紀錄。
4. 復原時先[用任務紀錄預覽](#用任務紀錄復原)。若要救回自動快照，從 `snapshots list --json` 選擇 `worktree` 為 `current` 的版本，用同一個 ref 和完整 OID [取得預覽識別碼](#檢查預覽後有沒有新修改)。

詳見[受管工作目錄](#使用受管工作目錄)。Codex 原生沙箱的 Git 寫入限制仍待解決。

工作階段內的 `snapshots save`、`snapshots list`、`snapshots restore` 和 `recover` 會核對簽章指定的工作區。清單仍會標示其他工作區的版本。即使帶入其他工作區正確的 `--repo`、快照和 OID，也不能代它復原。寫回前產生的安全快照會記錄執行的 Agent。

調度器可在啟動 Agent 前先取得任務快照。每個任務使用一個新檔名。

```sh
agentic-git run --no-summary --agent alpha --branch alpha/work \
  --checkpoint-file "$HOME/alpha-task-001.json" -- \
  sh -ec '"$AGENTIC_GIT_BIN" snapshots doctor --json'
```

紀錄檔須放在工作區之外的既有目錄，檔案系統須支援硬連結。已存在的檔名會讓啟動停止。即使子程序啟動失敗，調度器仍可從事先寫好的紀錄取得 `repo`、`ref` 和 `oid`。若只需要把版本交給子程序，改用 `--checkpoint`。兩種方式都會提供 `AGENTIC_GIT_CHECKPOINT_REF` 和 `AGENTIC_GIT_CHECKPOINT_OID`。

重用工作區會保存上次草稿。新建工作區從基底提交開始，原目錄未提交的修改仍留在原處。

主動儲存涵蓋整個工作區，即使從子目錄操作或目前沒有變更也會建立快照。未追蹤且未忽略的檔案會存入 Git 物件，請先排除敏感資料。清單內 `op` 為 `checkpoint` 表示啟動快照，`save` 表示主動儲存。

兩種儲存都會在開始時及發布前核對分支、HEAD 和索引。若發現變動、索引鎖或停用快照，操作會停止，要求快照的啟動器也不會啟動 Agent。檢查期間沒有鎖住工作檔，請先暫停其他寫入再重試。

受管的 `checkout` 和 `switch` 會攔下切換其他分支、分離 HEAD、建立並切換新分支。請用完整的長選項名稱。要從其他版本取回檔案，用 `git restore --source=REF -- PATH` 或 `git checkout REF -- PATH`。只加 `--` 或提供空的路徑清單仍可能切換分支。

查詢分支用 `git branch --list`，建立不覆寫的備份用 `git branch backup HEAD`。共用儲存庫內的 `git branch` 刪除、改名、強制寫入及設定其他分支交由工作階段管理者處理。確認為獨立的儲存庫仍可管理自己的分支。這層保護只涵蓋受管指令，直接呼叫原生 Git 或底層寫入參照的指令仍有風險。

讓 `checkout`、`switch` 和 `restore` 留在指定工作區。`-C` 可以指向該區或其子目錄。明確指向其他工作區或另行設定 Git 目錄、工作樹或索引時，工具會在操作前拒絕。檔案路徑以實際操作的目錄為準，快照仍涵蓋整個工作區。

## 選用的手動練習

[中文練習說明](demo/TRIAL.zh-TW.md)。先救回 Alpha 的報表和筆記。程式只操作暫存專案，預設不儲存結果。

```sh
cargo build --release --locked -p agentic-git
python3 -B demo/recovery-trial.py
```

Apple Silicon Mac 可執行 `python3 -B demo/pack-trial.py` 建立本機試用包並自測。解開 `target/agentic-git-trial-macos-arm64.zip`，執行裡面的 `start.command`。已解壓的版本只需要 macOS 上可用的 Git 和 Python 3.9 以上版本。套件僅供本機驗收，沒有經過 Apple 公證。

### 手動試一次

在解壓目錄執行 `./start.command --playground`。如果已經在原始碼目錄，只要執行這一行。

```sh
bash demo/playground.sh
```

看到 **[1/4]** 就是自動提示版。照著下方那一行輸入，按 Enter。被攔下後會自動顯示下一行。用 `ag-next` 重看，`ag-help` 找其他範例，`exit` 離開。無須事先設定環境變數。

### 在有快照的工作區復原

```sh
agentic-git recover
```

只有一份快照會直接預覽。多份時先選編號。檔名是當時變更的線索，實際寫入範圍以預覽為準。用 `v` 看短文字片段，`b` 重選。

**只有輸入 `y` 才會寫回工作檔。** 暫存區保持原樣。按 Enter 或輸入 `q` 取消。預覽後會重新核對版本、目標目錄、路徑和檔案狀態，復原期間仍請暫停其他寫入。自動化腳本沿用 `snapshots restore`。

### 只在需要時展開

- 預設顯示當前工作區最近三份快照，預覽最多列三條路徑。超過時會顯示省略數。
- 在 `snapshots list`、`snapshots doctor` 或 `snapshots restore --dry-run` 後加 `--verbose` 查看詳細資訊。核對計畫時請保留 `--dry-run`。
- 終端機預設短版。管線中的快照報告保留完整格式，受管 Git 的拒絕訊息預設一行英文。`AGENTIC_GIT_OUTPUT=full` 顯示含繞過方式的管理員診斷。`compact` 使用本地化短版，可指定 `AGENTIC_GIT_LANG=zh-TW` 或 `en`。JSON 與稽核紀錄保持原格式。
- 想保留選單結果，可在解壓目錄執行 `./start.command --save my-trial.json`。預設不顯示操作統計，需要時另加 `--verbose`。

**相容性提醒**　Claude Code 已通過受控改檔測試。Codex 的子 shell 可能重設 PATH，沙箱也可能禁止建立快照。OpenCode 透過本機模型完成受控復原，工具呼叫仍有波動。詳見 [CLI 實測](docs/milestone-1.1.md)及 [OpenCode 本機驗收](docs/milestone-1.12.md)。

## 在拋棄式專案試用

在 macOS 或 Linux 上準備好 Git、Bash 和 Python 3.9 以上版本後，可從本目錄一次執行離線驗收。

```sh
cargo build --release --locked -p agentic-git
python3 -B demo/verify-recovery.py
```

預設包含雙 Agent 並行、草稿保護與重試測試。用 `--binary /完整路徑/agentic-git` 指定已安裝的執行檔。加上 `--extended --json` 會一併執行[示範情境及可靠性測試](demo/README.md)，輸出一份 JSON。任何一組失敗都會傳回非零退出碼。離線驗收不會呼叫模型，`live_cli_tested` 固定為 false。實際 CLI 的相容性仍需另行確認。

若要把本機 Codex 沙箱一起列為必要條件，在 macOS 執行下列指令。

```sh
python3 -B demo/verify-recovery.py --require-codex-native --json
```

只在離線測試和原生復原都通過時，`ok` 才是 true。若 `offline_ok` 為 true、`codex_native.status` 為 `native_unavailable`，請先停止依賴原生復原的任務。這項本機診斷不會呼叫模型。詳見[退出碼與欄位](demo/README.md#codex-sandbox-gate)。

在本目錄執行下列指令。兩個示範都會自建暫存 Git repo，無須模型或登入。

```sh
cargo build --release --locked -p agentic-git
export AGENTIC_GIT_BIN="$PWD/target/release/agentic-git"
bash demo/worktree-isolation.sh "$AGENTIC_GIT_BIN"
bash demo/recovery-demo.sh
```

第一個示範會建立 Alpha 和 Beta 兩個工作目錄，確認只有 Alpha 能還原自己的快照。第二個示範驗證已追蹤修改及未追蹤檔案的復原。

## 使用受管工作目錄

在試用 Git 專案中啟動 shell。也可把最後的 sh 換成已安裝的 agent 命令。run 會建立分支、worktree、簽署的綁定資料和 Git hooks，並透過 PATH 提供受管 git。

```sh
"$AGENTIC_GIT_BIN" run --agent trial --branch trial/work -- sh
```

請使用專用的 `AGENTIC_GIT_HOME`。相同執行檔、不同 Agent 名稱可以跨專案共用此目錄。若 `bin/git` 指向其他安裝版本或 hook 已有不同內容，`run` 會在建立分支前停止。請為新版本指定另一個目錄，保留原目錄給既有工作階段。

**退出碼 75** 表示同一目錄已有同名 `run` 執行中。請等原工作階段結束再重用。要並行就使用不同名稱和分支。鎖由系統釋放，請保留空的鎖檔。

工作區的根目錄保留 `.agend-managed` 給工作階段使用。如果基準提交已追蹤同名檔案、目錄或符號連結，`run` 會在建立工作區前停止。若 Git hook 在 checkout 期間建立同名項目，程式保留現場並停止，請先檢查錯誤訊息中的工作區路徑。

重用時會核對綁定簽章、來源 repo、分支、工作區及標記內容。若只有標記遺失，而且 HEAD 和索引都沒有佔用這個名稱，程式會用原簽署資料補回。如果標記與綁定不符，原檔會保留，代理不會啟動。請保留本機修改並確認分支和版本。[重跑工作階段測試](demo/check-session-marker.py)。

在 Agent 實際使用的工具環境執行檢查。若要讓腳本在第一次改檔前確認復原條件，可將這一行放在改檔指令之前。

```sh
"$AGENTIC_GIT_BIN" snapshots doctor --json || exit 78
```

這裡的 78 由腳本指定。`run` 無法代替內層沙箱做檢查，仍需由 Agent 或調度器接入這一步。

檢查要求嚴格模式、有效的簽署綁定及正確的工作區。確認目標後會在暫存目錄、私有 Git 目錄、物件目錄和快照 ref 最近存在的上層目錄建立隨機測試檔並移除。首次使用還會測試硬連結。過程不建立識別碼、快照或 ref，不改動索引和工作區檔案。

JSON 的 `checks` 中，true 表示通過，false 表示失敗，null 代表未檢查。退出碼 0、1、2 分別表示通過、檢查失敗、參數無效。結果只涵蓋當前程序和時間點，shell 別名、絕對路徑、後續鎖檔及另一層沙箱都可能改變結果。完整操作另見 [Codex 沙箱對照](docs/milestone-1.15.md)。

退出後，將下方 worktree 設為畫面列出的路徑。先預覽要寫回的檔案，核對來源及目的地。多筆快照時指定完整 ref，避免選到不同時間點。

```sh
worktree="/path/to/your/worktree"
"$AGENTIC_GIT_BIN" snapshots list --repo "$worktree"
"$AGENTIC_GIT_BIN" snapshots restore --repo "$worktree" --dry-run
"$AGENTIC_GIT_BIN" snapshots restore --repo "$worktree"
```

- list --verbose 列出整個 repo 的快照。restore 只允許相同工作目錄識別碼的快照。--yes 取符合條件的最新一筆。預覽不會鎖定後續選取結果。
- 移除 worktree 後重建，即使名稱和路徑相同也會得到新識別碼。同一 worktree 內不同任務共用快照。舊版無識別碼的快照可用 `git show "$ref:path/to/file"` 檢視，請在預設七天清理期限前另存需要的內容。
- 還原預設保留 Git 暫存區。--staged 會連同暫存區一起寫入。預設只保存工作目錄內容。根目錄的 .agend-managed 會排除。
- run 預設 strict，必要快照建立失敗會停止操作，也會拒絕有 -x 或 -X 的強制 clean。明確設定 AGENTIC_GIT_SNAPSHOTS=1 會沿用舊版警告後繼續的行為，0 則停用。直接使用 shim 預設停用。
- 自動快照只涵蓋經過攔截器的受支援 Git 操作。直接寫檔前要先主動儲存。忽略的未追蹤檔、stash 和巢狀專案內的修改不在範圍內。復原會保留之後新增的檔案。

詳見[英文說明](README.md)與[整合契約](docs/embedder-contract-v1.md)。授權採 Apache-2.0，見 [NOTICE](NOTICE)。

### 清除未追蹤檔案

在受管工作區內先執行 `git clean -nd` 預覽。預覽不建立快照。清理會保留根目錄的 `.agend-managed`，子目錄內的同名檔案仍按一般規則處理。在子目錄執行時，路徑相對於該目錄。在另一個獨立 Git 專案內執行時，清理和快照都屬於該專案。受管清理請先切到目標目錄，帶前置 `-C` 等全域選項的 clean 仍會拒絕。

嚴格模式拒絕可能刪除忽略檔的 `-x`、`-X` 和以 `!` 開頭的排除規則。也拒絕雙重強制清理，例如 `git clean -ffd`。若專案已設定 `clean.requireForce=false`，Git 會自帶一層強制，此時請先預覽，再用 `git clean -d` 清理。互動式清理也會先備份。

外層快照裡的 Git 連結只保留巢狀專案的提交編號。工作區復原略過這些連結，也會拒絕把舊檔案寫入後來才建立的巢狀專案。請在各自的專案備份未提交內容。可執行 `python3 -B demo/check-clean.py` 重跑測試。

### 復原前的衝突檢查

預覽與寫入共用檢查。如果目標會覆蓋被忽略的未追蹤檔、同名目錄、特殊檔案、未解決的合併衝突或有特殊索引旗標的路徑，指令會停止。路徑中間有檔案或符號連結阻擋時也會停止。先保存目前內容，排除衝突再重跑預覽。

若 `--staged` 會覆蓋已有的暫存變更，請先省略 `--staged` 只復原工作目錄。其他路徑的暫存變更會保留。一般的已追蹤檔案即使符合新的忽略規則仍會納入快照，未追蹤的忽略檔不會納入。建立快照時若設定了 `GIT_INDEX_FILE`，或特殊索引狀態使工具無法安全保留已追蹤檔案，嚴格模式會拒絕繼續。

### 暫存索引的位置

快照和未追蹤檔案比對會使用各自的暫存索引。若系統的暫存目錄指向 Git 工作區內部，程式會改用該任務的私有 Git 目錄，避免把暫存索引及鎖檔一起存入快照。使用者放在該目錄的普通檔案仍按原本的 Git 規則處理。一般成功或失敗都會清理內部檔案。強制終止或斷電可能中斷清理。

### 另存暫存區內容

啟動受保護的工作階段前設定 `AGENTIC_GIT_BACKUP_INDEX=1`，新快照會額外保留暫存的檔案版本。同一檔案先暫存再修改時，可以分別取回兩個版本。此功能只保存內容，不保留 index 中繼資料。需要已有 HEAD 的一般工作區。衝突、意圖新增、特殊索引旗標或暫存管理標記都可能讓嚴格模式拒絕操作。

若要取回兩個版本，先按原流程復原工作目錄，再用同一個明確指定的快照復原暫存區。

```sh
agentic-git snapshots restore "$ref" --repo "$worktree" --index-only --dry-run
agentic-git snapshots restore "$ref" --repo "$worktree" --index-only
```

只有原工作區、HEAD 相同且目前沒有暫存變更時才能執行。舊快照仍可復原工作目錄。`--staged` 會將復原的工作目錄版本放入暫存區，不能與 `--index-only` 合用。

### 用 JSON 查詢快照

```sh
agentic-git snapshots list --repo "$worktree" --json
```

成功時回傳整個 repo 的 JSON 陣列，沒有快照時為 `[]`。省略 `--json` 保留原本的文字表格。每筆包含 `ref`、`oid`、`when`、`op`、`who`、`subject`、`base`、`worktree`、`index_backup`。`base` 是第一個 parent，沒有時為 `null`。

| 欄位 | 值與意義 |
| --- | --- |
| `worktree` | `current` 識別符合目前工作區、`foreign` 其他工作區、`legacy` 無識別資訊、`invalid` 識別格式異常 |
| `index_backup` | `present` 第二個 parent 的工作區識別與基準提交符合、`none` 無第二個 parent、`invalid` 結構或資訊不符 |

查詢不建立工作區識別。即使看到 `current` 和 `present`，也要用明確的 ref 執行 `snapshots restore "$ref" --repo "$worktree" --index-only --dry-run` 檢查當前 HEAD 和暫存區。清單不鎖定 ref，實際復原時會重新驗證。

### 復原指定版本

從同一筆 `snapshots list --json` 結果取得 `ref` 和 `oid`，選擇 `worktree` 為 `current` 的快照。預覽及實際復原都傳入同一組值。

```sh
agentic-git snapshots restore "$ref" --repo "$worktree" --expect-oid "$oid" --dry-run
agentic-git snapshots restore "$ref" --repo "$worktree" --expect-oid "$oid"
```

`--expect-oid` 也能搭配 `--staged` 或 `--index-only`。請使用快照本身的完整物件 ID，SHA-1 為 40 碼，SHA-256 為 64 碼。縮寫、無效參數或未提供明確的 ref 會以狀態碼 2 結束。若 ref 已移動或消失，指令會以狀態碼 1 停止，保留工作區、暫存區與既有快照。請重新查詢並檢視版本，避免自動改用最新快照。

核對通過後，復原直接讀取該物件，忽略本機的 Git replace 規則。這只限定快照來源，預覽不會鎖住工作區。如果後續檔案有異動，請重新預覽。省略旗標時沿用原本的選取方式。

### 用任務紀錄復原

把 `$file` 指向 `run --checkpoint-file` 產生的檔案，或 `snapshots save --json` 的完整輸出。先在指定的工作區執行預覽。

```sh
"$AGENTIC_GIT_BIN" snapshots restore --receipt "$file" --dry-run --json
```

核對 `repo`、`mode`、`paths` 和版本。核准後暫停其他寫入，把回傳的 `plan_id` 帶入第二步。

```sh
"$AGENTIC_GIT_BIN" snapshots restore --receipt "$file" --apply --json --expect-plan "$plan_id"
```

調度器可在外部使用 CLI 絕對路徑，兩步都加上 `--repo "$worktree"`。紀錄只用來選版本，不能更換目標工作區。紀錄本身沒有簽章，請保管好檔案和核准的識別碼。失敗時先核對任務，再重新預覽。

### 檢查預覽後有沒有新修改

先要求預覽識別碼，取回 JSON 中的 `plan_id`。

```sh
"$AGENTIC_GIT_BIN" snapshots restore "$ref" --expect-oid "$oid" --dry-run --json --with-plan-id
```

核對預覽，暫停其他寫入者。只有確定要套用時，才帶入剛才取得的 `plan_id`。

```sh
"$AGENTIC_GIT_BIN" snapshots restore "$ref" --expect-oid "$oid" --apply --json --expect-plan "$plan_id"
```

若預覽已過期，指令會退出 1，stdout 為空。請重新預覽和判斷，避免直接重試。兩個選項都省略時，原指令和 JSON 格式不變。

識別碼涵蓋工作區、分支、HEAD、快照、模式與預計寫入的路徑。寫回檔案時會核對內容、檔案屬性及符號連結目標。更新暫存區時另核對索引項目。三種復原模式都能使用，兩次須選同一種。

這項檢查需要讀取即將覆寫的檔案，不會鎖住工作區。工具在檢查狀態和備份後會再核對一次。若此時發現新修改，已建立的安全快照會保留。最後一次核對與 Git 寫入之間仍有時間差。詳見[兩種物件格式的實測](demo/check-restore-plan.py)。

### 用 JSON 預覽復原

```sh
agentic-git snapshots restore "$ref" --repo "$worktree" --expect-oid "$oid" --dry-run --json
```

可加上 `--staged` 或 `--index-only`。回傳物件包含 `dry_run`、`ref`、`oid`、`repo`、`mode`、`path_count` 和 `paths`。`repo` 指向實際工作目錄根目錄，`mode` 是 `worktree`、`staged` 或 `index-only`。`paths` 是相對於根目錄的路徑陣列，無變更時為空陣列。一般路徑使用 UTF-8 字串，無法解碼的路徑以 `{"bytes_hex":"612fff"}` 表示原始位元組。

若預覽使用自動選取，寫入時要傳入預覽回傳的 ref 和 oid，並保持相同的工作目錄與模式。預覽不鎖定目的端，使用者修改檔案後應重新預覽。

### 用 JSON 取得實際復原結果

```sh
agentic-git snapshots restore "$ref" --repo "$worktree" --expect-oid "$oid" --apply --json
```

這個指令會寫入檔案。使用 `--apply --json` 時，可直接指定 ref 和完整 OID，或[提供任務紀錄](#用任務紀錄復原)及核准過的預覽識別碼。單獨使用 `--json` 或 `--apply`，或把 `--apply` 與 `--dry-run` 混用，皆在執行前拒絕。文字模式維持原有用法。

成功時 stdout 只有一個 JSON 物件，欄位沿用預覽格式，`dry_run` 是 false，`paths` 和 `path_count` 記錄這次成功操作的路徑。若已符合，`already_current` 為 true 且清單為空。`pre_restore` 在建立復原前快照時包含該備份的 `ref` 和 `oid`，其他情況為 null。要取回備份時使用這一組值重新預覽與復原。取回備份不會刪除後來新建的檔案，也不會自動恢復暫存區。`--index-only` 仍要求沒有待提交變更。

失敗時依非零退出碼及 stderr 處理，不會輸出成功結果。若 Git 在寫入中途失敗，請重新核對檔案與清單。完整串接範例見 [六組端對端測試](demo/check-restore-result.py)。

### 快照保留與清理

成功建立操作前快照後，預設清理同一個 repo 中超過七天的快照。所有連結工作區共用這些 refs，手動清理也會作用於整個 repo。清理前可先用 `snapshots list --json` 查看時間與來源。

手動清理由管理者在受管工作階段外執行。

```sh
agentic-git snapshots prune --repo "$worktree" --older-than 7d
```

以原始提交時間判斷，超過指定天數才清理。`0d` 可能清除幾乎所有既有快照。只處理 `refs/agentic-git/snapshots/` 下符合已知命名格式且直接指向提交的 ref。刪除前會鎖定 ref，再次核對類型及 OID。已變動、無法鎖定或驗證失敗的項目會保留，不計入刪除數。清理 ref 之後，Git 物件仍可能佔用磁碟空間。
