//! A caller can save a baseline before a tool writes files without using Git.
//! Publish even for a clean tree. Never guess the result from a later listing.
use super::{access, check_worktree_env, git_path, preview, publish_with_index, who_for};
use crate::env_compat_os;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

pub(crate) struct Saved {
    pub(crate) snapshot: super::PublishedSnapshot,
    root: PathBuf,
    agent: String,
    op: &'static str,
}

impl Saved {
    pub(crate) fn json(&self) -> Value {
        let backup = if self.snapshot.paired {
            "present"
        } else {
            "none"
        };
        json!({
            "ref": self.snapshot.refname, "oid": self.snapshot.oid,
            "repo": preview::path_value(self.root.as_os_str().as_encoded_bytes()),
            "op": self.op, "who": who_for(&self.agent), "index_backup": backup,
        })
    }
}

// An explicit request opts in when no automatic snapshot mode was set.
// Respect an explicit opt-out, including in an inherited legacy environment.
fn check_mode() -> Result<(), String> {
    if let Some(mode) = env_compat_os("AGENTIC_GIT_SNAPSHOTS") {
        if !matches!(mode.to_str().map(str::trim), Some("strict" | "1")) {
            return Err("saving requires AGENTIC_GIT_SNAPSHOTS=strict or 1".into());
        }
    }
    Ok(())
}

pub(crate) fn check_launcher() -> Result<(), String> {
    access::checkpoint_launcher()?;
    check_worktree_env("starting a checkpoint session")?;
    check_mode()
}

/// Only for the signed worktree provisioned and claimed by run.
pub(crate) fn checkpoint(
    git: &str,
    root: &Path,
    agent: &str,
    protect: bool,
) -> Result<Saved, String> {
    let top = git_path(git, root, "--show-toplevel")?;
    if top.canonicalize().map_err(|e| e.to_string())?
        != root.canonicalize().map_err(|e| e.to_string())?
    {
        return Err("cannot verify the session worktree".into());
    }
    capture(git, top, agent.to_owned(), "checkpoint", protect)
}

pub(crate) fn save(git: &str, dir: &Path) -> Result<Saved, String> {
    let caller = access::target(git, dir, "snapshots save")?;
    check_worktree_env("saving a worktree")?;
    check_mode()?;
    let (root, agent) = match caller {
        Some(target) => (target.root, target.agent),
        None => (git_path(git, dir, "--show-toplevel")?, String::new()),
    };
    capture(git, root, agent, "save", false)
}

fn capture(
    git: &str,
    root: PathBuf,
    agent: String,
    op: &'static str,
    require_index: bool,
) -> Result<Saved, String> {
    let snapshot = publish_with_index(git, &root, &agent, op, require_index)?;
    Ok(Saved {
        snapshot,
        root,
        agent,
        op,
    })
}
