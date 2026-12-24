//! Optional at-most-once admission for a trusted local dispatcher. Ordinary
//! retries still support multiple attempts. Dispatch never applies a repair.
mod ledger;
use super::{
    check_reuse, marker, resolve_home, triage, valid_branch_path, validate_agent_name, RunArgs,
};
use crate::snapshot::drafts::repair::digest;
use crate::{
    env_compat_os, output,
    snapshot::drafts::{repair, Handoff, Retry, REJECTED},
    RUN_WORKTREE,
};
use serde_json::{json, Value};
use std::{
    ffi::OsString,
    path::{Path, PathBuf},
    process::Command,
};

type Result<T> = std::result::Result<T, &'static str>;
const INVALID: &str = "invalid_dispatch";
const USAGE: &str = "Usage: agentic-git drafts status --job <id> [--json]";

fn valid_job(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 128
        && s.as_bytes()[0].is_ascii_alphanumeric()
        && s.bytes().all(|b| {
            b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'.' | b'_' | b'-')
        })
}

pub(super) fn option(
    args: &mut RunArgs,
    flag: &str,
    value: Option<&String>,
) -> std::result::Result<(), String> {
    let value = value.ok_or_else(|| format!("{flag} requires a value"))?;
    let (slot, v) = match flag {
        "--retry-once" if valid_job(value) => (&mut args.retry_once, value.clone()),
        "--expect-tree" if Retry::valid_head(value) => {
            (&mut args.expect_tree, value.to_ascii_lowercase())
        }
        "--after-repair"
            if value.len() == 64
                && value
                    .bytes()
                    .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase()) =>
        {
            (&mut args.after_repair, value.clone())
        }
        _ => return Err(format!("invalid {flag} value")),
    };
    if slot.replace(v).is_some() {
        return Err(format!("duplicate {flag}"));
    }
    Ok(())
}

pub(super) fn validate(a: &RunArgs, flags: &[String]) -> std::result::Result<(), String> {
    if a.retry_once.is_none() && a.after_repair.is_none() && a.expect_tree.is_none() {
        return Ok(());
    }
    let unique = |k: &str| flags.iter().filter(|s| s.as_str() == k).count() == 1;
    if a.retry_once.is_none()
        || !a.protect_drafts
        || a.retry_from.is_none()
        || !matches!((&a.expect_head,&a.expect_tree),(Some(h),Some(t)) if h.len()==t.len())
        || !a
            .agent
            .as_deref()
            .is_some_and(|s| validate_agent_name(s).is_ok())
        || !a.branch.as_deref().is_some_and(valid_branch_path)
        || a.checkpoint_file.is_none()
        || !unique("--agent")
        || !unique("--branch")
    {
        return Err("--retry-once needs one agent, branch, protected retry, expected tree and new checkpoint file".into());
    }
    Ok(())
}

fn owner() -> Result<()> {
    if env_compat_os("AGENTIC_GIT_AGENT").is_some() || std::env::var_os(RUN_WORKTREE).is_some() {
        return Err("owner_required");
    }
    Ok(())
}

pub(super) struct Job {
    request: ledger::Request,
    file: PathBuf,
    inherited: Vec<(&'static str, Option<OsString>)>,
}

pub(super) fn prepare(a: &RunArgs) -> Result<Option<Job>> {
    let Some(job) = a.retry_once.as_deref() else {
        return Ok(None);
    };
    if !cfg!(unix) {
        return Err("unsupported_platform");
    }
    owner()?;
    ledger::available(&resolve_home(), job)?;
    // Keep owner-side Git local during all launch and handoff checks, without
    // removing or adding any network capability in the task itself.
    let inherited = triage::LOCAL_GIT
        .iter()
        .map(|&(k, _)| (k, std::env::var_os(k)))
        .collect();
    triage::local_git();
    let file = a.retry_from.clone().ok_or(INVALID)?;
    let agent = a.agent.as_deref().ok_or(INVALID)?;
    let branch = a.branch.as_deref().ok_or(INVALID)?;
    let head = a.expect_head.clone().ok_or(INVALID)?;
    let tree = a.expect_tree.clone().ok_or(INVALID)?;
    let req = triage::Request {
        agent,
        branch,
        file: &file,
        head: head.clone(),
        tree: Some(tree.clone()),
    };
    let handoff_sha256 = triage::with_owner(req, false, |h, verify| {
        repair::dispatch_state(h, a.after_repair.as_deref(), verify)
    })?;
    let request = ledger::Request {
        job: job.to_owned(),
        agent: agent.into(),
        branch: branch.into(),
        head,
        tree,
        after_repair: a.after_repair.clone(),
        handoff_sha256,
        argv_sha256: digest(&serde_json::to_vec(&a.cmd).map_err(|_| INVALID)?),
    };
    Ok(Some(Job {
        request,
        file,
        inherited,
    }))
}

impl Job {
    pub(super) fn reserve(&self, home: &Path, child: &mut Command) -> Result<()> {
        for (key, value) in &self.inherited {
            match value {
                Some(v) => child.env(key, v),
                None => child.env_remove(key),
            };
        }
        self.request.reserve(home)
    }

    pub(super) fn confirm(&self, home: &Path, root: &Path, git: &str, source: &Path) -> Result<()> {
        let r = &self.request;
        let h = Handoff {
            git,
            root,
            home,
            agent: &r.agent,
            branch: &r.branch,
            file: &self.file,
            head: &r.head,
            tree: Some(&r.tree),
        };
        let verify = || {
            check_reuse(
                home,
                &r.agent,
                &r.branch,
                root,
                source,
                git,
                marker::Mode::Inspect,
            )
            .ok_or("invalid_assignment")?
            .map_err(|_| "invalid_assignment")
        };
        if repair::dispatch_state(&h, r.after_repair.as_deref(), &verify)? != r.handoff_sha256 {
            return Err("dispatch_changed");
        }
        self.request.confirm(home)
    }

    pub(super) fn finish(
        &self,
        home: &Path,
        child: Option<i32>,
        ok: bool,
        code: i32,
    ) -> Result<()> {
        self.request.finish(home, child, ok, code)
    }
}

pub(super) fn denied(reason: &str) -> ! {
    let msg = match reason {
        "dispatch_reserved" => output::text(
            "Job already reserved. Check drafts status --job <id> --json.",
            "任務已登記。請查 drafts status --job <id> --json。",
        ),
        "repair_approval_required" => output::text(
            "Check the approved repair before using --after-repair <plan_id>.",
            "請先核對修復紀錄，再指定 --after-repair <plan_id>。",
        ),
        _ => output::text(
            "Dispatch held. Check the original handoff.",
            "暫停派工。請先核對原交接紀錄。",
        ),
    };
    eprintln!("agentic-git: {msg} [{reason}]");
    std::process::exit(if reason == "active_session" {
        75
    } else {
        REJECTED
    });
}

fn report(job: &str) -> Result<Value> {
    owner()?;
    let (request, result) = ledger::lookup(&resolve_home(), job)?;
    let (status, child, handoff, code) = match result {
        None => ("pending", None, None, None),
        Some(r) => {
            let state = match (r.child_exit, r.handoff_ok, r.exit_code) {
                (None, _, _) => "spawn_failed",
                (_, false, _) => "handoff_failed",
                (Some(0), true, 0) => "completed",
                _ => "child_failed",
            };
            (state, r.child_exit, Some(r.handoff_ok), Some(r.exit_code))
        }
    };
    Ok(
        json!({"ok":status=="completed","status":status,"request_sha256":request.id()?,
        "request":request,"started":code.map(|_|child.is_some()),
        "child_exit":child,"handoff_ok":handoff,"exit_code":code}),
    )
}

pub(super) fn status(args: &[String]) -> i32 {
    let machine = args.iter().any(|s| s == "--json");
    let job = match args {
        [k, id] if k == "--job" => Some(id),
        [k, id, j] if k == "--job" && j == "--json" => Some(id),
        [j, k, id] if k == "--job" && j == "--json" => Some(id),
        _ => None,
    };
    let Some(job) = job.filter(|id| valid_job(id)) else {
        if machine {
            println!(
                "{}",
                json!({"ok":false,"status":"unavailable","reason":"invalid_request"})
            )
        } else {
            eprintln!("{USAGE}")
        }
        return 2;
    };
    let record = report(job)
        .unwrap_or_else(|reason| json!({"ok":false,"status":"unavailable","reason":reason}));
    if machine {
        println!("{record}");
    } else {
        let state = record["status"].as_str().unwrap_or("unavailable");
        let detail = record["reason"]
            .as_str()
            .map(|s| format!(" [{s}]"))
            .unwrap_or_default();
        println!("{job}  {state}{detail}");
        if let (Some(code), Some(ok)) =
            (record["exit_code"].as_i64(), record["handoff_ok"].as_bool())
        {
            println!(
                "child_exit={}  handoff_ok={ok}  exit_code={code}",
                record["child_exit"]
            );
        } else {
            println!(
                "{}",
                output::text(
                    "Hold dispatch. Check the original job.",
                    "請暫停派工，核對原始任務。"
                )
            );
        }
    }
    if record["ok"] == true {
        0
    } else {
        REJECTED
    }
}

#[cfg(test)]
mod tests {
    use super::super::parse_run_args;
    use super::*;
    fn request(extra: &str) -> Vec<String> {
        format!("--agent alpha --branch a/work --protect-drafts --retry-from /first --expect-head {} --checkpoint-file /next {extra} -- echo --retry-once raw","a".repeat(40))
            .split_whitespace().map(str::to_string).collect()
    }

    #[test]
    fn job_keys_are_unambiguous_and_never_paths() {
        for k in [
            "",
            "A",
            "../x",
            "/tmp",
            "a b",
            "-id",
            "a\\b",
            "β",
            "a\n",
            &"a".repeat(129),
        ] {
            assert!(!valid_job(k));
        }
        for k in ["0", "work.7", "batch-1_a", &"z".repeat(128)] {
            assert!(valid_job(k));
        }
    }

    #[test]
    fn require_one_pinned_assignment_and_explicit_command() {
        let head = "f".repeat(40);
        let flags = format!("--retry-once job-1 --expect-tree {head}");
        let parsed = parse_run_args(&request(&flags)).unwrap();
        assert_eq!(parsed.cmd, ["echo", "--retry-once", "raw"]);
        assert_eq!(parsed.retry_once.as_deref(), Some("job-1"));
        assert!(parse_run_args(&request("")).unwrap().retry_once.is_none());
        assert!(parse_run_args(&request(&format!(
            "{flags} --after-repair {}",
            "3".repeat(64)
        )))
        .is_ok());
        for extra in [
            "--retry-once job-1",
            &format!("--expect-tree {head}"),
            &format!("--after-repair {}", "2".repeat(64)),
            &format!("{flags} --after-repair bad"),
            &format!("{flags} --retry-once job-1"),
            &format!("{flags} --branch a/work"),
            &format!("{flags} --agent alpha"),
            &format!("{flags} --expect-tree {head}"),
            &format!("--retry-once job-1 --expect-tree {}", "1".repeat(64)),
        ] {
            assert!(parse_run_args(&request(extra)).is_err(), "{extra}");
        }
        for flag in [
            "--agent",
            "--branch",
            "--checkpoint-file",
            "--retry-from",
            "--expect-head",
            "--protect-drafts",
        ] {
            let mut args = request(&flags);
            let pos = args.iter().position(|s| s == flag).unwrap();
            args.remove(pos);
            if flag != "--protect-drafts" {
                args.remove(pos);
            }
            assert!(parse_run_args(&args).is_err(), "{flag}");
        }
    }
}
