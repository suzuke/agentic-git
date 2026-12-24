//! Interactive and JSON clients review a read-only plan without holding a lock.
//! The actual write reuses restore's worktree checks, pinned OID and backup.
mod plan;
pub(super) use plan::plan_id;

use super::{
    check_restore_env, checked_restore, destination::as_path, object_reader, restore_candidates,
    restore_snapshot, Preview, RestoreError, RestoreOpts, RestoreOutcome, SnapshotRow,
};
use std::ffi::OsString;
use std::fs;
use std::io::{self, Read};
use std::path::Path;
use std::process::Stdio;
use std::time::SystemTime;

pub(crate) fn candidates(git: &str, dir: &Path) -> Result<Vec<SnapshotRow>, RestoreError> {
    check_restore_env()?;
    let target = super::access::target(git, dir, "recover").map_err(RestoreError::Git)?;
    let root = target.as_ref().map_or(dir, |t| t.root.as_path());
    restore_candidates(git, root, None, true)
}

// Menu hint only. Compare the capture to its original base, even when a
// second parent stores a staged backup. The separate preview determines writes.
pub(crate) fn saved_files(git: &str, dir: &Path, row: &SnapshotRow) -> Option<(Vec<u8>, usize)> {
    let mut cmd = object_reader(git, true);
    cmd.arg("-C").arg(dir).args([
        "diff-tree",
        "--no-commit-id",
        "--name-only",
        "-r",
        "-z",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--diff-filter=AMT",
        "--ignore-submodules=all",
    ]);
    cmd.arg(row.parents.split_whitespace().next().unwrap_or("--root"));
    let out = cmd.arg(&row.oid).arg("--").output().ok()?;
    if !out.status.success() {
        return None;
    }
    let mut names = out
        .stdout
        .split(|b| *b == 0)
        .filter(|name| !name.is_empty() && !super::is_management_path(name));
    Some((names.next()?.to_vec(), names.count()))
}

pub(crate) struct Review {
    pub(crate) plan: RestoreOutcome,
    before: Vec<Option<Stamp>>,
}

// Detect edits, replacement, permission changes and missing files while
// waiting for input. No file contents are read and leaf links are not followed.
// This is an optimistic check, not a lock against concurrent Git operations.
#[derive(PartialEq, Eq)]
struct Stamp {
    kind: fs::FileType,
    bytes: u64,
    modified: SystemTime,
    #[cfg(unix)]
    identity: (u64, u64, u32, i64, i64),
}

fn stamps(plan: &RestoreOutcome) -> Result<Vec<Option<Stamp>>, RestoreError> {
    #[cfg(unix)]
    use std::os::unix::fs::MetadataExt;
    plan.paths
        .iter()
        .map(|name| {
            let path = as_path(name).map_err(RestoreError::Git)?;
            let meta = match fs::symlink_metadata(plan.repo.join(path)) {
                Ok(meta) => meta,
                Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
                Err(e) => return Err(RestoreError::Git(format!("inspect {path:?}: {e}"))),
            };
            Ok(Some(Stamp {
                kind: meta.file_type(),
                bytes: meta.len(),
                modified: meta
                    .modified()
                    .map_err(|e| RestoreError::Git(e.to_string()))?,
                #[cfg(unix)]
                identity: (
                    meta.dev(),
                    meta.ino(),
                    meta.mode(),
                    meta.ctime(),
                    meta.ctime_nsec(),
                ),
            }))
        })
        .collect()
}

fn pinned(row: &SnapshotRow) -> RestoreOpts<'_> {
    RestoreOpts {
        target_ref: Some(&row.refname),
        expect_oid: Some(&row.oid),
        ..RestoreOpts::default()
    }
}

impl Review {
    pub(crate) fn preview(git: &str, dir: &Path, row: &SnapshotRow) -> Result<Self, RestoreError> {
        let opts = RestoreOpts {
            preview: Some(Preview::Text),
            ..pinned(row)
        };
        let plan = restore_snapshot(git, dir, &opts)?;
        let before = stamps(&plan)?;
        Ok(Self { plan, before })
    }

    pub(super) fn check(&self, current: &RestoreOutcome) -> Result<(), RestoreError> {
        if current.repo != self.plan.repo
            || current.row.origin != self.plan.row.origin
            || current.paths != self.plan.paths
            || stamps(current)? != self.before
        {
            return Err(RestoreError::PlanChanged);
        }
        Ok(())
    }

    pub(crate) fn apply(&self, git: &str, dir: &Path) -> Result<RestoreOutcome, RestoreError> {
        checked_restore(git, dir, &pinned(&self.plan.row), Some(self))
    }

    // Read the pinned blob only on explicit request. No pager, textconv,
    // checkout or symlink traversal. Bound even a very large binary blob.
    pub(crate) fn excerpt(&self, git: &str, name: &[u8]) -> Option<String> {
        const LIMIT: u64 = 8192;
        let mut spec = OsString::from(&self.plan.row.oid);
        spec.push(":");
        spec.push(as_path(name).ok()?);
        let mut child = object_reader(git, true)
            .arg("-C")
            .arg(&self.plan.repo)
            .args(["cat-file", "blob"])
            .arg(spec)
            .stdin(Stdio::null())
            .stderr(Stdio::null())
            .stdout(Stdio::piped())
            .spawn()
            .ok()?;
        let mut bytes = Vec::new();
        let read = child.stdout.take()?.take(LIMIT + 1).read_to_end(&mut bytes);
        let status = child.wait().ok()?;
        read.ok()?;
        if !status.success() || bytes.len() as u64 > LIMIT || bytes.contains(&0) {
            return None;
        }
        String::from_utf8(bytes).ok()
    }
}
