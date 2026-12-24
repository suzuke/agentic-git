//! Owner-only, read-only counterpart of `run --protect-drafts --retry-from`.
//! Never call run's provisioning, hook installation or snapshot publication.
use super::{
    check_reuse, marker, resolve_home, resolve_source_repo, session, valid_branch_path,
    validate_agent_name,
};
use crate::snapshot::drafts::{
    self,
    triage::{self, Decision, Outcome},
    Retry,
};
use crate::{env_compat_os, output, resolve_real_git, snapshot, RUN_WORKTREE};
use std::path::Path;

const USAGE: &str = "Usage: agentic-git drafts triage --agent <name> --branch <branch> --retry-from <file> --expect-head <oid> [--expect-tree <oid>] [--json]";

pub(super) struct Request<'a> {
    pub(super) agent: &'a str,
    pub(super) branch: &'a str,
    pub(super) file: &'a Path,
    pub(super) head: String,
    pub(super) tree: Option<String>,
}

pub(super) fn parse(args: &[String]) -> Option<Request<'_>> {
    let (mut agent, mut branch, mut file, mut head, mut tree) = (None, None, None, None, None);
    let mut json = false;
    let mut it = args.iter().map(String::as_str);
    while let Some(key) = it.next() {
        let slot = match key {
            "--agent" => &mut agent,
            "--branch" => &mut branch,
            "--retry-from" => &mut file,
            "--expect-head" => &mut head,
            "--expect-tree" => &mut tree,
            "--json" if !json => {
                json = true;
                continue;
            }
            _ => return None,
        };
        let value = it.next()?;
        if value.is_empty() || value.starts_with('-') || slot.replace(value).is_some() {
            return None;
        }
    }
    let (agent, branch, head) = (agent?, branch?, head?);
    if validate_agent_name(agent).is_err()
        || !valid_branch_path(branch)
        || !Retry::valid_head(head)
        || tree.is_some_and(|id| id.len() != head.len() || !Retry::valid_head(id))
    {
        return None;
    }
    Some(Request {
        agent,
        branch,
        file: Path::new(file?),
        head: head.to_ascii_lowercase(),
        tree: tree.map(str::to_ascii_lowercase),
    })
}

pub(super) fn with_owner<T>(
    req: Request<'_>,
    exclusive: bool,
    operation: impl FnOnce(
        &drafts::Handoff<'_>,
        &dyn Fn() -> Result<(), &'static str>,
    ) -> Result<T, &'static str>,
) -> Result<T, &'static str> {
    if env_compat_os("AGENTIC_GIT_AGENT").is_some() || std::env::var_os(RUN_WORKTREE).is_some() {
        return Err("owner_required");
    }
    snapshot::check_worktree_env("checking a handoff").map_err(|_| "invalid_environment")?;
    let home = resolve_home();
    let home = if home.is_absolute() {
        home
    } else {
        home.canonicalize().map_err(|_| "invalid_assignment")?
    };
    let _lock = session::inspect(&home, req.agent, exclusive)?;
    let git = resolve_real_git();
    let source = resolve_source_repo(&git).map_err(|_| "invalid_assignment")?;
    let root = home.join("worktrees").join(req.agent).join(req.branch);
    let verify = || {
        check_reuse(
            &home,
            req.agent,
            req.branch,
            &root,
            &source,
            &git,
            marker::Mode::Inspect,
        )
        .ok_or("invalid_assignment")?
        .map_err(|_| "invalid_assignment")
    };
    verify()?;
    let handoff = drafts::Handoff {
        git: &git,
        root: &root,
        home: &home,
        agent: req.agent,
        branch: req.branch,
        file: req.file,
        head: &req.head,
        tree: req.tree.as_deref(),
    };
    operation(&handoff, &verify)
}

fn inspect(req: Request<'_>) -> Result<Outcome, &'static str> {
    with_owner(req, false, |handoff, verify| {
        drafts::repair::idle(handoff.git, handoff.root)?;
        let outcome = triage::inspect(handoff, None)?;
        verify()?;
        Ok(outcome)
    })
}

pub(super) const LOCAL_GIT: [(&str, &str); 5] = [
    ("GIT_ALLOW_PROTOCOL", ""),
    ("GIT_NO_LAZY_FETCH", "1"),
    ("GIT_TERMINAL_PROMPT", "0"),
    ("GIT_NO_REPLACE_OBJECTS", "1"),
    ("GIT_OPTIONAL_LOCKS", "0"),
];

pub(super) fn local_git() {
    // This standalone command exits after inspection. Set these before
    // spawning any threads or Git helpers, including shared metadata readers.
    // Older Git versions may ignore GIT_NO_LAZY_FETCH.
    for (key, value) in LOCAL_GIT {
        std::env::set_var(key, value);
    }
}

pub(super) fn run(args: &[String]) -> i32 {
    let json = args.iter().any(|s| s == "--json");
    let Some(request) = parse(args) else {
        if json {
            println!("{}", Outcome::review("invalid_request").json());
        } else {
            eprintln!("{USAGE}");
        }
        return 2;
    };
    local_git();
    let outcome = inspect(request).unwrap_or_else(Outcome::review);
    if json {
        println!("{}", outcome.json());
    } else {
        let next = match outcome.decision {
            Decision::Ready => output::text(
                "Ready. Retry with the same receipt and approved commit.",
                "可接手。以原紀錄和核准提交重試。",
            ),
            Decision::Repair => output::text(
                "Pause. Check the affected draft layers before repair.",
                "先修復。請核對受影響的草稿版本。",
            ),
            Decision::Review => output::text(
                "Hold for review. Keep the worktree unchanged.",
                "待審查。保留工作區，暫停派工。",
            ),
        };
        if outcome.decision == Decision::Ready {
            println!("{next}");
        } else if outcome.issues.is_empty() {
            println!("{next} [{}]", outcome.reason);
        } else {
            let paths = output::text("Affected paths", "影響路徑數");
            println!(
                "{next} [{}] {paths} {}",
                outcome.reason,
                outcome.issues.len()
            );
        }
    }
    if outcome.decision == Decision::Ready {
        0
    } else {
        drafts::REJECTED
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_accept_an_explicit_assignment_and_pinned_versions() {
        let good = format!(
            "--agent alpha --branch alpha/work --retry-from first.json --expect-head {}",
            "B".repeat(40)
        );
        let args = |s: &str| s.split_whitespace().map(String::from).collect::<Vec<_>>();
        assert_eq!(parse(&args(&good)).unwrap().head, "b".repeat(40));
        assert!(parse(&args(&format!(
            "--expect-tree {} --json {good}",
            "f".repeat(40)
        )))
        .is_some());
        for extra in [
            "--agent beta",
            "--branch other",
            "--json --json",
            "--retry-from second.json",
            "--expect-tree HEAD",
            "--apply",
            "-- run",
        ] {
            assert!(parse(&args(&format!("{good} {extra}"))).is_none());
        }
        for invalid in [
            good.replace("alpha/work", "../work"),
            good.replace("first.json", "--json"),
            good.replace(&"B".repeat(40), "aaaaaaa"),
            good.replace("--agent alpha", ""),
            good.replace("--retry-from first.json", ""),
        ] {
            assert!(parse(&args(&invalid)).is_none());
        }
    }
}
