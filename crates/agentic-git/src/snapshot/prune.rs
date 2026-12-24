//! Expiry is best effort. Delete only the exact direct ref examined for age.
use super::{check_worktree_env, object_reader, SNAPSHOT_REF_PREFIX};
use std::io::{BufRead, BufReader, Write};
use std::path::Path;
use std::process::Stdio;
use std::time::{SystemTime, UNIX_EPOCH};

// Listing stays compatible with older, unrecognized rows. Destructive pruning
// accepts only the names our snapshot writer generates.
fn recognized_name(name: &str) -> bool {
    let Some((who, tail)) = name
        .strip_prefix(SNAPSHOT_REF_PREFIX)
        .and_then(|s| s.split_once('/'))
    else {
        return false;
    };
    let mut parts = tail.splitn(3, '-');
    let (Some(stamp), Some(seq), Some(op)) = (parts.next(), parts.next(), parts.next()) else {
        return false;
    };
    !who.is_empty()
        && who
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'))
        && stamp.len() == 16
        && chrono::NaiveDateTime::parse_from_str(stamp, "%Y%m%dT%H%M%SZ").is_ok()
        && seq
            .parse::<u64>()
            .is_ok_and(|n| n < 1000 && n.to_string() == seq)
        && matches!(
            op,
            "merge"
                | "rebase"
                | "pull"
                | "cherry-pick"
                | "revert"
                | "am"
                | "reset"
                | "clean"
                | "stash"
                | "checkout"
                | "restore"
                | "save"
                | "checkpoint"
                | "switch"
                | "submodule"
        )
}

/// One transaction per candidate. A concurrent update to a single ref should
/// never prevent cleanup of other expired snapshots.
fn delete_unchanged(git: &str, dir: &Path, name: &str, oid: &str) -> bool {
    let Ok(mut tx) = object_reader(git, true)
        .arg("-C")
        .arg(dir)
        .args(["update-ref", "--no-deref", "--stdin"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
    else {
        return false;
    };
    // EOF before commit aborts the transaction. Always close stdin and reap
    // the child, including protocol errors and stale expected OIDs.
    let requested = (|| -> Option<()> {
        let input = tx.stdin.as_mut()?;
        let mut output = BufReader::new(tx.stdout.take()?);
        writeln!(input, "start\ndelete {name} {oid}\nprepare").ok()?;
        for expected in ["start: ok", "prepare: ok"] {
            let mut line = String::new();
            output.read_line(&mut line).ok()?;
            if line.trim_end() != expected {
                return None;
            }
        }
        // Even --no-deref can remove a new symref pointing at the same OID.
        // Inspect the actual ref while Git holds its transaction lock.
        let current = object_reader(git, true)
            .arg("-C")
            .arg(dir)
            .args([
                "for-each-ref",
                "--format=%(refname)%09%(objectname)%09%(symref)",
                name,
            ])
            .output()
            .ok()?;
        if !current.status.success() || current.stdout != format!("{name}\t{oid}\t\n").as_bytes() {
            return None;
        }
        writeln!(input, "commit").ok()?;
        let mut line = String::new();
        output.read_line(&mut line).ok()?;
        (line.trim_end() == "commit: ok").then_some(())
    })();
    let succeeded = tx.wait().is_ok_and(|s| s.success());
    requested.is_some() && succeeded
}

pub(crate) fn prune_refs(
    git: &str,
    dir: &Path,
    ttl_secs: u64,
    exclude_ref: Option<&str>,
) -> Result<Vec<String>, String> {
    check_worktree_env("pruning snapshots")?;
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    let out = object_reader(git, true)
        .arg("-C")
        .arg(dir)
        .args([
            "for-each-ref",
            "--format=%(committerdate:unix)%09%(objecttype)%09%(objectname)%09%(symref)%09%(refname)",
            SNAPSHOT_REF_PREFIX,
        ])
        .output()
        .map_err(|e| format!("spawn `for-each-ref`: {e}"))?;
    if !out.status.success() {
        return Err(format!(
            "`for-each-ref` failed: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        ));
    }
    let mut pruned = Vec::new();
    for bytes in out.stdout.split(|&b| b == b'\n') {
        // Never turn a lossy path conversion into a deletion target.
        let Ok(line) = std::str::from_utf8(bytes) else {
            continue;
        };
        let mut fields = line.splitn(5, '\t');
        let (Some(ts), Some("commit"), Some(oid), Some(""), Some(name)) = (
            fields.next(),
            fields.next(),
            fields.next(),
            fields.next(),
            fields.next(),
        ) else {
            continue;
        };
        let Ok(ts) = ts.parse::<u64>() else { continue };
        if now.saturating_sub(ts) <= ttl_secs
            || exclude_ref == Some(name)
            || !matches!(oid.len(), 40 | 64)
            || !oid.bytes().all(|b| b.is_ascii_hexdigit())
            || !recognized_name(name)
        {
            continue;
        }
        if delete_unchanged(git, dir, name, oid) {
            pruned.push(name.to_owned());
        }
    }
    Ok(pruned)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_writer_shapes_are_eligible() {
        let name = |s: &str| format!("{SNAPSHOT_REF_PREFIX}alpha/{s}");
        assert!(recognized_name(&name("20240229T235959Z-999-cherry-pick")));
        for invalid in [
            "20230229T235959Z-1-reset",
            "20240101T120000Z-1-reset/more",
            "20240101T120000Z-1-unknown",
            "20240101T120000Z-00-restore",
            "20240101T120000Z-1000-restore",
            "20240101T120000Z--restore",
            "20240101T120000Z-1-",
        ] {
            assert!(!recognized_name(&name(invalid)), "{invalid}");
        }
        assert!(!recognized_name("refs/heads/20240101T120000Z-0-reset"));
    }
}
