//! A matching snapshot and destination are necessary but not sufficient:
//! a managed caller also needs a signed assignment to that destination.
use super::{check_worktree_env, git_path};
use crate::{env_compat, is_bound, read_binding, write_git_event_typed, RUN_WORKTREE};
use std::fs;
use std::path::{Path, PathBuf};

const MISSING: &str = "invalid session binding. Stop and check the session assignment.";
const MISMATCH: &str = "use the assigned worktree for this session.";
const PRUNE: &str = "pruning affects the whole repository. Ask the session owner to run it.";

pub(crate) struct Target {
    pub(crate) root: PathBuf,
    pub(super) agent: String,
}

struct Caller {
    agent: String,
    home: String,
}

impl Caller {
    fn managed() -> Option<Self> {
        let agent = env_compat("AGENTIC_GIT_AGENT").unwrap_or_default();
        if agent.is_empty() && std::env::var_os(RUN_WORKTREE).is_none() {
            return None;
        }
        let home = env_compat("AGENTIC_GIT_HOME").unwrap_or_default();
        Some(Self { agent, home })
    }

    fn deny(&self, operation: &str, reason: &str) -> String {
        write_git_event_typed(
            &self.home,
            &self.agent,
            operation,
            "deny",
            None,
            Some(reason),
        );
        reason.to_owned()
    }
}

/// Preserve the operator's explicit --repo workflow. For a managed session,
/// pin the directory before reading any refs, computing paths or taking locks.
pub(crate) fn target(git: &str, dir: &Path, operation: &str) -> Result<Option<Target>, String> {
    let Some(caller) = Caller::managed() else {
        return Ok(None);
    };
    let binding = read_binding(&caller.home, &caller.agent);
    let root = binding
        .worktree
        .as_deref()
        .filter(|_| is_bound(&binding))
        .and_then(|wt| fs::canonicalize(wt).ok())
        .ok_or_else(|| caller.deny(operation, MISSING))?;
    if check_worktree_env("checking the assigned worktree").is_err()
        || !fs::canonicalize(dir).is_ok_and(|p| p.starts_with(&root))
        || git_path(git, dir, "--show-toplevel")
            .ok()
            .and_then(|p| fs::canonicalize(p).ok())
            .as_ref()
            != Some(&root)
    {
        return Err(caller.deny(operation, MISMATCH));
    }
    Ok(Some(Target {
        root,
        agent: caller.agent,
    }))
}

/// The normal automatic retention policy has a fixed TTL. An explicit CLI
/// prune can request zero days and affects sibling worktrees as well.
pub(crate) fn manual_prune() -> Result<(), String> {
    match Caller::managed() {
        Some(caller) => Err(caller.deny("snapshots prune", PRUNE)),
        None => Ok(()),
    }
}

/// A running agent can save its own assigned worktree. It cannot use the
/// launcher's checkpoint path to capture a different session.
pub(super) fn checkpoint_launcher() -> Result<(), String> {
    match Caller::managed() {
        Some(caller) => Err(caller.deny(
            "run --checkpoint",
            "start checkpoints from the session owner or use snapshots save here.",
        )),
        None => Ok(()),
    }
}
