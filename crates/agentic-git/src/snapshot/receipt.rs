//! A receipt selects an existing save. The caller independently selects the
//! worktree. Never use a path embedded in JSON for I/O or Git arguments.
use super::{inventory, preview::path_value, SnapshotRow, SNAPSHOT_REF_PREFIX};
use serde::{Deserialize, Serialize};
use std::fs::{self, File};
use std::io::Read;
use std::path::Path;

// Enough for a hex-encoded root and all six fields. Never wait for EOF from
// a pipe, follow a link, or echo arbitrary JSON into the agent's diagnostics.
const LIMIT: u64 = 64 * 1024;
const INVALID: &str = "invalid receipt. Use the original checkpoint or save JSON.";

#[derive(Deserialize, Serialize)]
#[serde(untagged, deny_unknown_fields)]
enum Root {
    Text(String),
    Bytes { bytes_hex: String },
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Receipt {
    #[serde(rename = "ref")]
    pub(super) refname: String,
    pub(super) oid: String,
    who: String,
    op: String,
    repo: Root,
    index_backup: String,
}

impl Receipt {
    pub(super) fn read(file: &Path, root: &Path) -> Result<Self, String> {
        if !fs::symlink_metadata(file).is_ok_and(|m| m.is_file() && m.len() <= LIMIT) {
            return Err("receipt requires a regular file up to 64 KiB".into());
        }
        let mut options = File::options();
        options.read(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
        }
        let reader = options
            .open(file)
            .map_err(|e| format!("open receipt: {e}"))?;
        if !reader.metadata().is_ok_and(|m| m.is_file()) {
            return Err(INVALID.into());
        }
        let mut bytes = Vec::new();
        reader
            .take(LIMIT + 1)
            .read_to_end(&mut bytes)
            .map_err(|e| format!("read receipt: {e}"))?;
        Self::parse(&bytes, root.as_os_str().as_encoded_bytes())
    }

    fn parse(bytes: &[u8], root: &[u8]) -> Result<Self, String> {
        if bytes.len() as u64 > LIMIT {
            return Err(INVALID.into());
        }
        let receipt: Self = serde_json::from_slice(bytes).map_err(|_| INVALID)?;
        if !matches!(receipt.op.as_str(), "checkpoint" | "save")
            || !matches!(receipt.index_backup.as_str(), "none" | "present")
            || !matches!(receipt.oid.len(), 40 | 64)
            || !receipt
                .oid
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            || receipt.oid.bytes().all(|b| b == b'0')
            || !receipt.refname.starts_with(SNAPSHOT_REF_PREFIX)
            || receipt.refname.chars().any(char::is_control)
        {
            return Err(INVALID.into());
        }
        if serde_json::json!(&receipt.repo) != path_value(root) {
            return Err("receipt belongs to a different worktree. Check the assigned root.".into());
        }
        Ok(receipt)
    }

    pub(super) fn paired_checkpoint_for(&self, agent: &str) -> bool {
        self.who == agent && self.op == "checkpoint" && self.index_backup == "present"
    }

    // The normal resolver has already checked worktree identity, ref and
    // full OID. Compare the remaining claims against that same pinned row.
    pub(super) fn check(&self, git: &str, dir: &Path, row: &SnapshotRow) -> Result<(), String> {
        let parents = inventory::parent_metadata(git, dir, std::slice::from_ref(row))?;
        if row.who != self.who
            || row.op != self.op
            || row.subject != format!("{} snapshot", self.op)
            || inventory::backup_status(row, &parents) != self.index_backup
        {
            return Err("receipt does not match the selected snapshot".into());
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn receipt_root_must_match_the_exact_worktree_bytes() {
        // Exercise byte paths even on filesystems that require UTF-8 names.
        let root = b"/work/\xff";
        let mut receipt = json!({
            "ref": "refs/agentic-git/snapshots/noagent/20261217T000000Z-0-save",
            "oid": "f".repeat(40), "op": "save", "repo": path_value(root),
            "who": "noagent", "index_backup": "none",
        });
        let raw = receipt.to_string();
        assert!(Receipt::parse(raw.as_bytes(), root).is_ok());
        assert!(Receipt::parse(raw.as_bytes(), b"/work/\xfe").is_err());
        assert!(Receipt::parse(raw.as_bytes(), "/work/�".as_bytes()).is_err());
        receipt["repo"] = json!("/work/�");
        assert!(Receipt::parse(receipt.to_string().as_bytes(), root).is_err());
        receipt["repo"] = json!({"bytes_hex": "2f776f726b2fff", "other": []});
        assert!(Receipt::parse(receipt.to_string().as_bytes(), root).is_err());
    }
}
