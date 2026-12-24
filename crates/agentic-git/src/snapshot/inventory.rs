//! Read-only snapshot metadata. Restore always rechecks the chosen object.
use super::{git_bypass, identity::valid_id, index, read_snapshots, worktree_id, SnapshotRow};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::Path;

pub(super) fn parent_metadata(
    git: &str,
    dir: &Path,
    rows: &[SnapshotRow],
) -> Result<HashMap<String, String>, String> {
    // Inspect the pinned second parents in bounded batches, even for long histories.
    let mut parents: Vec<_> = rows
        .iter()
        .filter_map(|row| row.parents.split_whitespace().nth(1))
        .collect();
    parents.sort_unstable();
    parents.dedup();
    let mut metadata = HashMap::new();
    for batch in parents.chunks(128) {
        let out = git_bypass(git)
            .arg("-C")
            .arg(dir)
            .env("GIT_NO_REPLACE_OBJECTS", "1")
            .env("GIT_OPTIONAL_LOCKS", "0")
            .args([
                "log",
                "--no-walk=unsorted",
                "--no-show-signature",
                "--no-color",
                "--format=%H%x09%P%x09%s",
            ])
            .args(batch)
            .arg("--")
            .output()
            .map_err(|e| e.to_string())?;
        if !out.status.success() {
            return Err(format!(
                "inspect index parents: {}",
                String::from_utf8_lossy(&out.stderr).trim()
            ));
        }
        for line in String::from_utf8_lossy(&out.stdout).lines() {
            if let Some((oid, info)) = line.split_once('\t') {
                metadata.insert(oid.to_owned(), info.to_owned());
            }
        }
    }

    Ok(metadata)
}

pub(super) fn backup_status(row: &SnapshotRow, metadata: &HashMap<String, String>) -> &'static str {
    let parents: Vec<_> = row.parents.split_whitespace().collect();
    match parents.as_slice() {
        [] | [_] => "none",
        [head, second]
            if valid_id(&row.origin)
                && metadata.get(*second).is_some_and(|info| {
                    info == &format!("{head}\t{}", index::subject(&row.origin))
                }) =>
        {
            "present"
        }
        _ => "invalid",
    }
}

pub(crate) fn list_json(git: &str, dir: &Path) -> Result<Value, String> {
    let rows = read_snapshots(git, dir, true)?;
    if rows.is_empty() {
        return Ok(json!([]));
    }
    let local = worktree_id(git, dir, false)?;
    let metadata = parent_metadata(git, dir, &rows)?;
    let mut output = Vec::with_capacity(rows.len());
    for row in rows {
        let origin = if row.origin.is_empty() {
            "legacy"
        } else if !valid_id(&row.origin) {
            "invalid"
        } else if local.as_ref() == Some(&row.origin) {
            "current"
        } else {
            "foreign"
        };
        let backup = backup_status(&row, &metadata);
        output.push(json!({
            "ref": row.refname, "oid": row.oid, "when": row.when, "op": row.op,
            "who": row.who, "subject": row.subject, "worktree": origin,
            "index_backup": backup, "base": row.parents.split_whitespace().next(),
        }));
    }
    Ok(Value::Array(output))
}
