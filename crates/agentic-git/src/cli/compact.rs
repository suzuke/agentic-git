//! Short human-readable views. Full reports and JSON keep all identifiers.
use crate::output::{chinese, inline, text};
use crate::snapshot::{RestoreMode, RestoreOutcome, SnapshotRow};
use std::path::Path;

pub(super) const PREVIEW_LIMIT: usize = 3;

pub(super) fn list(git: &str, repo: &Path, mut rows: Vec<SnapshotRow>) -> Result<(), String> {
    let total = rows.len();
    if total == 0 {
        println!("{}", text("No snapshots yet.", "目前沒有快照。"));
        return Ok(());
    }
    crate::snapshot::keep_current(git, repo, &mut rows)?;
    let count = rows.len();
    if chinese() {
        println!("這個工作區有 {count} 份快照");
    } else {
        println!("Snapshots in this worktree · {count}");
    }
    for row in rows.iter().take(PREVIEW_LIMIT) {
        if count == 1 {
            println!("  {}", label(row));
        } else {
            println!("  {}  {}", label(row), short_id(row));
        }
    }
    if count > 1 || total > count {
        let hidden = total - count.min(PREVIEW_LIMIT);
        if hidden > 0 {
            if chinese() {
                println!("另有 {hidden} 份未列出。");
            } else {
                println!("{hidden} more not shown.");
            }
        }
        println!(
            "{}",
            text(
                "All refs · agentic-git snapshots list --verbose",
                "完整清單  agentic-git snapshots list --verbose"
            )
        );
    }
    Ok(())
}

pub(super) fn label(row: &SnapshotRow) -> String {
    let when = chrono::DateTime::parse_from_rfc3339(&row.when)
        .map(|date| {
            date.with_timezone(&chrono::Local)
                .format("%Y-%m-%d %H:%M:%S")
                .to_string()
        })
        .unwrap_or_else(|_| "—".to_string());
    let op = inline(&row.op);
    let who = inline(&row.who);
    if chinese() {
        format!("{when}  {op} 前  {who}")
    } else {
        format!("{when}  before {op}  {who}")
    }
}

pub(super) fn short_id(row: &SnapshotRow) -> &str {
    row.oid.get(..8).unwrap_or("—")
}

pub(super) fn filename(bytes: &[u8]) -> String {
    // Preserve control characters, leading/trailing whitespace and non-UTF8 bytes.
    match std::str::from_utf8(bytes) {
        Ok(name) if name.trim() == name && !name.contains(['\\', '"']) && inline(name) == name => {
            name.to_owned()
        }
        Ok(name) => format!("{name:?}"),
        Err(_) => bytes.iter().map(|b| format!("\\x{b:02x}")).collect(),
    }
}

pub(super) fn restore(outcome: &RestoreOutcome, preview: bool) {
    report(outcome, preview, false)
}

pub(super) fn review(outcome: &RestoreOutcome) {
    report(outcome, true, true)
}

fn report(outcome: &RestoreOutcome, preview: bool, interactive: bool) {
    let zh = chinese();
    let paths = &outcome.paths;
    let count = paths.len();
    let scope = match (outcome.mode, preview) {
        (RestoreMode::Worktree, true) => text("working tree only", "只改工作檔"),
        (RestoreMode::Worktree, false) => text("index unchanged", "暫存區未變"),
        (RestoreMode::Staged, true) => text("working tree and index", "同時改工作檔和暫存區"),
        (RestoreMode::Staged, false) => text("also staged", "已同步暫存"),
        (RestoreMode::IndexOnly, _) => text("index only", "只改暫存區"),
    };
    if count == 0 {
        println!(
            "{}",
            text("Already up to date. No changes.", "內容已相同，沒有變更。")
        );
        return;
    }
    let action = if preview {
        text("Preview", "預覽")
    } else {
        text("Restored", "已復原")
    };
    let item = if count == 1 {
        filename(&paths[0])
    } else if zh {
        format!("{count} 個路徑")
    } else {
        format!("{count} paths")
    };
    println!("{action}  {item} · {scope}");
    // Keep the destination visible when targeting a different directory.
    if std::env::current_dir().as_deref().ok() != Some(&outcome.repo) {
        println!(
            "  {}  {}",
            text("Target", "目標"),
            filename(outcome.repo.as_os_str().as_encoded_bytes())
        );
    }
    if preview && count > 1 {
        for path in paths.iter().take(PREVIEW_LIMIT) {
            println!("  {}", filename(path));
        }
        if count > PREVIEW_LIMIT {
            let more = count - PREVIEW_LIMIT;
            if interactive && zh {
                println!("  另有 {more} 個路徑。輸入 a 查看全部。");
            } else if interactive {
                println!("  {more} more. Type a to see every path.");
            } else if zh {
                println!("  另有 {more} 個路徑。加 --verbose 查看完整預覽。");
            } else {
                println!("  {more} more. Add --verbose to see every path.");
            }
        }
    }
    if outcome.pre_restore.is_some() {
        println!(
            "{}",
            text(
                "Previous state saved. See agentic-git snapshots list --verbose.",
                "已備份復原前的狀態。用 agentic-git snapshots list --verbose 查看。"
            )
        );
    }
}

pub(super) fn restore_error(error: &crate::snapshot::RestoreError) -> Option<i32> {
    use crate::snapshot::RestoreError::*;
    let (status, message) = match error {
        NoSnapshots => (1, text("No snapshots yet.", "目前沒有快照。")),
        Ambiguous(_) => (
            2,
            text(
                "Multiple snapshots. Run agentic-git recover to choose and preview.",
                "有多份快照，尚未寫回。用 agentic-git recover 選擇並預覽。",
            ),
        ),
        PlanChanged => (
            1,
            text(
                "Worktree changed. Nothing restored. Run agentic-git recover again.",
                "工作檔已變動，未寫回。請重新執行 agentic-git recover。",
            ),
        ),
        OidMismatch { .. } => (
            1,
            text(
                "Snapshot changed. Preview it again before restoring.",
                "快照已變動，尚未寫回。請重新預覽。",
            ),
        ),
        Git(message) if message.starts_with("no matching worktree snapshot") => (
            1,
            text(
                "No matching snapshot for this worktree. Nothing restored.",
                "找不到屬於這個工作區的快照，未寫回檔案。",
            ),
        ),
        _ => return None,
    };
    eprintln!("{message}");
    Some(status)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn filenames_keep_significant_bytes_and_cannot_inject_lines() {
        assert_eq!(filename("報表 1.csv".as_bytes()), "報表 1.csv");
        assert_eq!(filename(b" leading"), "\" leading\"");
        assert_eq!(filename(b"x\na"), r#""x\na""#);
        assert_eq!(filename(b"x\xff"), r"\x78\xff");
        assert_ne!(filename(b"x\xff"), filename(b"\\x78\\xff"));
    }
}
