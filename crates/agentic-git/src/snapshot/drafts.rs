//! Opt-in protection of the staged and unstaged work already present at
//! session start. Git decides what would be committed, including partial
//! commits. The owner rechecks the actual branch and both layers on exit.
mod git;
mod live;
mod patch;
pub(crate) mod repair;
mod retry;
pub(crate) mod triage;
pub(crate) use retry::Retry;

use super::{git_path, identity, inventory, preview, snapshot_rows, PublishedSnapshot};
use crate::{output, write_git_event_typed};
use git::{Changes, Entry, Repo};
use serde_json::{json, Value};
use std::collections::BTreeSet;
use std::env;
use std::path::Path;

pub(crate) const ENABLED: &str = "AGENTIC_GIT_PROTECT_DRAFTS";
pub(crate) const HOOKS: &str = "agentic-git-drafts-v1";
pub(crate) const REJECTED: i32 = 65;
const MISSING: &str = "need an active run --protect-drafts session";
const STALE: &str = "cannot verify the original draft checkpoint";

/// Inputs supplied by the session owner, never by a child command.
#[derive(Clone, Copy)]
pub(crate) struct Handoff<'a> {
    pub(crate) git: &'a str,
    pub(crate) root: &'a Path,
    pub(crate) home: &'a Path,
    pub(crate) agent: &'a str,
    pub(crate) branch: &'a str,
    pub(crate) file: &'a Path,
    pub(crate) head: &'a str,
    pub(crate) tree: Option<&'a str>,
}

impl Handoff<'_> {
    fn repo(&self) -> Repo<'_> {
        Repo {
            git: self.git,
            root: self.root,
        }
    }
}

#[derive(PartialEq, Eq)]
pub(crate) struct Guard {
    refname: String,
    oid: String,
}

// Pinned to the exact ref, worktree identity and staged parent at one
// observation boundary. Never retain these across checkpoint publication.
struct Pinned {
    base: String,
    staged: String,
    working: String,
}

#[derive(Default)]
struct Report {
    issues: Vec<Problem>,
}

struct Problem {
    path: Vec<u8>,
    layers: Vec<&'static str>,
}

fn at<'a>(changes: &'a Changes, path: &[u8], base: &'a Entry) -> &'a Entry {
    changes.get(path).map_or(base, |c| &c.now)
}

struct File<'a> {
    base: &'a Entry,
    staged: &'a Entry,
    working: &'a Entry,
    task: &'a Entry,
}

impl File<'_> {
    fn inspect(
        &self,
        repo: &Repo<'_>,
        delivery: Option<[&Entry; 2]>,
        live_path: Option<&[u8]>,
    ) -> Result<Vec<&'static str>, String> {
        let original = [self.staged, self.working];
        let mut issues = vec![];
        // The usual case is a commit of an unrelated file. No blob reads.
        if self.task == self.base && delivery.is_none_or(|now| now == original) {
            return Ok(issues);
        }
        let mut task = repo.edits(self.base, self.task)?;
        let staged = repo.edits(self.base, self.staged)?;
        let working = repo.edits(self.base, self.working)?;
        // If an unguarded writer already committed a draft, count that
        // once. Only the disjoint edits belong on top of both user layers.
        if self.task != self.base {
            let separated = match (&mut task, &staged, &working) {
                (Some(changes), Some(i), Some(w)) => {
                    let count = changes.len();
                    changes.retain(|e| !patch::overlaps(i, e) && !patch::overlaps(w, e));
                    count == changes.len()
                }
                _ => false,
            };
            if !separated {
                issues.push("commit");
            }
        }
        let text = task.as_ref().zip(staged.as_ref()).zip(working.as_ref());
        if let Some(now) = delivery {
            for (n, name) in ["index", "worktree"].into_iter().enumerate() {
                if text.is_none_or(|((changes, _), _)| changes.is_empty()) && now[n] == original[n]
                {
                    continue;
                }
                if let Some(((task, i), w)) = text {
                    let layers = [i, w];
                    let edits = match (n, live_path) {
                        (1, Some(path)) => repo.live_edits(self.base, now[n], path)?,
                        _ => repo.edits(self.base, now[n])?,
                    };
                    if let Some(actual) = edits {
                        if patch::preserved(layers[n], layers[1 - n], task, &actual) {
                            continue;
                        }
                    }
                }
                issues.push(name);
            }
        }
        Ok(issues)
    }
}

enum Check {
    Commit,
    Handoff,
    Retry,
}

impl Guard {
    pub(crate) fn new(snapshot: PublishedSnapshot) -> Self {
        Self {
            refname: snapshot.refname,
            oid: snapshot.oid,
        }
    }

    fn checkpoint(&self, repo: &Repo<'_>, agent: &str) -> Result<Pinned, String> {
        let private = git_path(repo.git, repo.root, "--absolute-git-dir")?;
        self.checkpoint_in(repo, agent, &private)
    }

    fn checkpoint_in(
        &self,
        repo: &Repo<'_>,
        agent: &str,
        private: &Path,
    ) -> Result<Pinned, String> {
        let id = identity::id_in(private, false)?.ok_or(STALE)?;
        if !self.refname.starts_with(super::SNAPSHOT_REF_PREFIX) || !git::oid(&self.oid) {
            return Err(STALE.into());
        }
        let row = snapshot_rows(repo.git, repo.root, true, &self.refname)?
            .into_iter()
            .find(|r| {
                r.refname == self.refname
                    && r.oid == self.oid
                    && r.origin == id
                    && r.who == agent
                    && r.op == "checkpoint"
                    && r.subject == "checkpoint snapshot"
            })
            .ok_or(STALE)?;
        let parents: Vec<_> = row.parents.split_whitespace().collect();
        let [base, staged] = parents.as_slice() else {
            return Err(STALE.into());
        };
        let metadata = inventory::parent_metadata(repo.git, repo.root, std::slice::from_ref(&row))?;
        if inventory::backup_status(&row, &metadata) != "present" {
            return Err(STALE.into());
        }
        Ok(Pinned {
            base: base.to_string(),
            staged: staged.to_string(),
            working: self.oid.clone(),
        })
    }

    fn inspect(
        &self,
        repo: &Repo<'_>,
        branch: &str,
        agent: &str,
        check: Check,
    ) -> Result<Report, String> {
        let branch_ref = format!("refs/heads/{branch}");
        if repo.text(&["symbolic-ref", "-q", "HEAD"])? != branch_ref {
            return Err("draft branch changed".into());
        }
        let Pinned { base, staged, .. } = self.checkpoint(repo, agent)?;
        let index = repo.diff(&base, Some(&staged))?;
        let files = repo.diff(&base, Some(&self.oid))?;
        let paths: BTreeSet<_> = index
            .keys()
            .chain(files.keys())
            .map(Vec::as_slice)
            .collect();
        let mut report = Report::default();
        if paths.is_empty() {
            return Ok(report);
        }
        // The hook inherits GIT_INDEX_FILE from Git itself, which may point
        // to a transient "next-index" instead of the user's staged files.
        let (proposed, current) = if matches!(check, Check::Commit) {
            (repo.diff(&base, None)?, None)
        } else {
            let private = git_path(repo.git, repo.root, "--absolute-git-dir")?;
            let before = super::index::observe(&private)?;
            let proposed = repo.diff(&base, None)?;
            let head = repo.text(&["rev-parse", "--verify", "HEAD"])?;
            let committed = repo.diff(&base, Some(&head))?;
            let work = repo.working(
                &base,
                &self.oid,
                &files,
                &index,
                &paths,
                matches!(check, Check::Retry),
            )?;
            if before != super::index::observe(&private)?
                || head != repo.text(&["rev-parse", "--verify", "HEAD"])?
                || branch_ref != repo.text(&["symbolic-ref", "-q", "HEAD"])?
            {
                return Err("draft state changed during verification".into());
            }
            (proposed, Some((committed, work)))
        };
        for name in paths {
            let old = &index
                .get(name)
                .or_else(|| files.get(name))
                .ok_or(STALE)?
                .base;
            let (task, delivery) = match &current {
                None => (at(&proposed, name, old), None),
                Some((head, work)) => (
                    at(head, name, old),
                    Some([at(&proposed, name, old), at(work, name, old)]),
                ),
            };
            let file = File {
                base: old,
                staged: at(&index, name, old),
                working: at(&files, name, old),
                task,
            };
            let layers = file.inspect(repo, delivery, None)?;
            if !layers.is_empty() {
                report.issues.push(Problem {
                    path: name.to_owned(),
                    layers,
                });
            }
        }
        Ok(report)
    }

    pub(crate) fn handoff(
        &self,
        git: &str,
        root: &Path,
        branch: &str,
        home: &Path,
        agent: &str,
        retry: Option<&Retry>,
    ) -> bool {
        let repo = Repo { git, root };
        let result = self
            .inspect(&repo, branch, agent, Check::Handoff)
            .and_then(|report| Retry::delivery(retry, report, &repo, branch, agent));
        if report(&result, false) {
            return true;
        }
        eprintln!("agentic-git: checkpoint {} ({})", self.refname, self.oid);
        write_git_event_typed(
            &home.to_string_lossy(),
            agent,
            "run",
            "deny",
            Some(branch),
            Some("draft_handoff"),
        );
        false
    }
}

// Hook mode permits Git's selected index. A manual check may not redirect
// either the worktree or the index, even when run inside another checkout.
fn session(candidate: bool) -> Result<Report, String> {
    let get = |key| env::var(key).map_err(|_| MISSING.to_string());
    if get(ENABLED)? != "1" {
        return Err(MISSING.into());
    }
    let home = get("AGENTIC_GIT_HOME")?;
    let agent = get("AGENTIC_GIT_AGENT")?;
    let guard = Guard {
        refname: get("AGENTIC_GIT_CHECKPOINT_REF")?,
        oid: get("AGENTIC_GIT_CHECKPOINT_OID")?,
    };
    let git = crate::resolve_real_git();
    let cwd = env::current_dir().map_err(|e| e.to_string())?;
    let binding = crate::read_binding(&home, &agent);
    let branch = binding.branch.as_deref().ok_or(MISSING)?;
    let root = Path::new(binding.worktree.as_deref().ok_or(MISSING)?);
    if !candidate {
        super::check_worktree_env("checking drafts")?;
    }
    if !crate::is_bound(&binding)
        || git_path(&git, &cwd, "--show-toplevel")?
            .canonicalize()
            .map_err(|_| MISSING)?
            != root.canonicalize().map_err(|_| MISSING)?
    {
        return Err(MISSING.into());
    }
    let repo = Repo { git: &git, root };
    let check = if candidate {
        Check::Commit
    } else {
        Check::Handoff
    };
    let report = guard.inspect(&repo, branch, &agent, check)?;
    if candidate {
        return Ok(report);
    }
    Retry::delivery(Retry::session()?.as_ref(), report, &repo, branch, &agent)
}

fn reason(result: &Result<Report, String>) -> Option<String> {
    Some(match result {
        Err(err) => output::inline(err),
        Ok(report) => {
            let first = report.issues.first()?;
            let more = report.issues.len() - 1;
            let tail = if more == 0 {
                String::new()
            } else {
                format!(" (+{more})")
            };
            format!(
                "{:?} [{}]{tail}",
                output::inline(&String::from_utf8_lossy(&first.path)),
                first.layers.join(", ")
            )
        }
    })
}

fn report(result: &Result<Report, String>, candidate: bool) -> bool {
    let Some(reason) = reason(result) else {
        return true;
    };
    let kind = if candidate {
        "draft_commit"
    } else {
        "draft_handoff"
    };
    let next = if candidate {
        output::text("Commit only your own changes.", "只提交本次變更。")
    } else {
        output::text(
            "Check the draft layers before delivery.",
            "請先核對原有暫存與草稿。",
        )
    };
    eprintln!("agentic-git: {kind} {reason}. {next}");
    false
}

pub(crate) fn commit_hook() -> i32 {
    if report(&session(true), true) {
        return 0;
    }
    if let (Ok(home), Ok(agent)) = (env::var("AGENTIC_GIT_HOME"), env::var("AGENTIC_GIT_AGENT")) {
        write_git_event_typed(&home, &agent, "commit", "deny", None, Some("draft_commit"));
    }
    1
}

pub(crate) fn command(args: &[String]) -> i32 {
    let json_output = match args {
        [verb] if verb == "check" => false,
        [verb, json] if verb == "check" && json == "--json" => true,
        _ => {
            eprintln!("Usage: agentic-git drafts check [--json]");
            return 2;
        }
    };
    let result = session(false);
    let ok = result.as_ref().is_ok_and(|r| r.issues.is_empty());
    if json_output {
        let data = match &result {
            Err(e) => json!({"ok":false,"error":output::inline(e)}),
            Ok(r) => {
                let list: Vec<Value> = r
                    .issues
                    .iter()
                    .map(|p| json!({"path":preview::path_value(&p.path),"layers":p.layers}))
                    .collect();
                json!({"ok":ok,"issues":list})
            }
        };
        println!("{data}");
    } else if report(&result, false) {
        println!(
            "{}",
            output::text("Drafts preserved.", "原有暫存與草稿完整。")
        );
    }
    if ok {
        0
    } else {
        REJECTED
    }
}
