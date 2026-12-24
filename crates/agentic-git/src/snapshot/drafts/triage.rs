//! Decide whether another writer may start. No checkout, snapshot, index
//! refresh, write-tree, clean filter, or invocation of the task command.
use super::{
    at, git_path, live::working_entry, patch, preview, Entry, File, Handoff, Pinned, Repo, Retry,
};
use crate::snapshot::{destination, index};
use serde::Serialize;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;

type Result<T> = std::result::Result<T, &'static str>;
const INVALID: &str = "checkpoint_unverified";
const CHANGED: &str = "state_changed";
const UNREADABLE: &str = "cannot_compare";

#[derive(Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub(crate) enum Decision {
    Ready,
    Repair,
    Review,
}

// Keep raw names and typed entries until the CLI boundary. A merged target
// might not yet exist in Git. Only apply is allowed to publish its bytes.
#[derive(Clone, PartialEq, Eq)]
struct Candidate {
    entry: Entry,
    content: Option<Vec<u8>>,
}

pub(super) struct Target {
    pub(super) path: Vec<u8>,
    pub(super) layer: &'static str,
    pub(super) entry: Entry,
    pub(super) content: Option<Vec<u8>>,
}

pub(crate) struct Outcome {
    pub(crate) decision: Decision,
    pub(crate) reason: &'static str,
    pub(crate) issues: Vec<Value>,
    pub(super) targets: Vec<Target>,
    pub(super) files: BTreeMap<Vec<u8>, Entry>,
    pub(super) index: [u8; 32],
}

impl Outcome {
    pub(crate) fn review(reason: &'static str) -> Self {
        Self {
            decision: Decision::Review,
            reason,
            issues: vec![],
            targets: vec![],
            files: BTreeMap::new(),
            index: [0; 32],
        }
    }

    pub(crate) fn json(&self) -> Value {
        json!({
            "ok": self.decision == Decision::Ready,
            "decision": self.decision,
            "reason": self.reason,
            "issues": self.issues,
            "targets": self.targets.iter().map(|t| json!({
                "path": preview::path_value(&t.path), "layer": t.layer,
                "mode": t.entry.mode, "oid": t.entry.oid,
            })).collect::<Vec<_>>(),
        })
    }
}

impl File<'_> {
    // Reconstruct the staged and unstaged targets separately on the approved
    // commit. A full-file replacement is only a candidate if the damaged
    // layer is a known version. Unknown edits must never be thrown away.
    fn targets(&self, repo: &Repo<'_>) -> Option<[Candidate; 2]> {
        if self.task == self.base {
            return Some([self.staged, self.working].map(|e| Candidate {
                entry: e.clone(),
                content: None,
            }));
        }
        let base = repo.blob(self.base).ok()?;
        let edits = |entry: &Entry| {
            let patch = repo.edits(self.base, entry).ok()??;
            let bytes = patch::project(&base, &patch, &[])?;
            (self.base.with_content(&bytes).ok()? == *entry).then_some(patch)
        };
        let task = edits(self.task)?;
        let target = |layer: &Entry| {
            let projected = patch::project(&base, &edits(layer)?, &task)?;
            Some(Candidate {
                entry: self.base.with_content(&projected).ok()?,
                content: Some(projected),
            })
        };
        Some([target(self.staged)?, target(self.working)?])
    }

    fn proposal(&self, repo: &Repo<'_>, actual: [&Entry; 2], layers: &[&str]) -> Option<Proposal> {
        if layers.is_empty() || layers.contains(&"commit") {
            return Some(Proposal::new());
        }
        let targets = self.targets(repo)?;
        let mut proposal = Proposal::new();
        for (i, layer) in ["index", "worktree"].into_iter().enumerate() {
            if !layers.contains(&layer) {
                continue;
            }
            if !targets[i].entry.regular()
                || *actual[i] == targets[i].entry
                || !self.known(actual[i], &targets)
                || (!actual[i].regular() && actual[i].mode != "000000")
            {
                return None;
            }
            proposal.insert(layer, targets[i].clone());
        }
        Some(proposal)
    }

    fn known(&self, observed: &Entry, targets: &[Candidate; 2]) -> bool {
        [
            self.base,
            self.task,
            self.staged,
            self.working,
            &targets[0].entry,
            &targets[1].entry,
        ]
        .contains(&observed)
    }
}

type Proposal = BTreeMap<&'static str, Candidate>;

#[derive(Default)]
struct Observations {
    files: BTreeMap<Vec<u8>, Entry>,
    problems: BTreeMap<Vec<u8>, BTreeSet<&'static str>>,
    proposals: BTreeMap<Vec<u8>, Proposal>,
    ambiguous: bool,
}

impl Observations {
    fn inspect(&mut self, repo: &Repo<'_>, pinned: &Pinned, head: &str) -> Result<()> {
        let Pinned {
            base,
            staged,
            working,
        } = pinned;
        repo.descendant(base, head)
            .map_err(|_| "history_mismatch")?;
        let index = repo.diff(base, Some(staged)).map_err(|_| UNREADABLE)?;
        let files = repo.diff(base, Some(working)).map_err(|_| UNREADABLE)?;
        let paths: BTreeSet<_> = index
            .keys()
            .chain(files.keys())
            .map(Vec::as_slice)
            .collect();
        if paths.is_empty() {
            return Ok(());
        }
        let cached = repo.diff(base, None).map_err(|_| UNREADABLE)?;
        let committed = repo.diff(base, Some(head)).map_err(|_| UNREADABLE)?;
        let mut names = Vec::new();
        for name in &paths {
            names.extend_from_slice(b"./");
            names.extend_from_slice(name);
            names.push(0);
        }
        repo.check_draft_paths(&names)?;
        // A raw tree diff needs only IDs, including for a missing blob.
        // Verify protected contents before either trusting a diff or
        // proposing to restore those contents.
        let objects = index
            .values()
            .chain(files.values())
            .flat_map(|c| [&c.base, &c.now])
            .chain(
                paths
                    .iter()
                    .filter_map(|name| committed.get(*name).map(|c| &c.now)),
            );
        let cached_objects = paths
            .iter()
            .filter_map(|name| cached.get(*name).map(|c| &c.now));
        repo.check_sources(objects.chain(cached_objects))
            .map_err(|_| INVALID)?;
        let track_mode = repo.file_mode().map_err(|_| UNREADABLE)?;
        for name in paths {
            let original = &index
                .get(name)
                .or_else(|| files.get(name))
                .ok_or(INVALID)?
                .base;
            let file = File {
                base: original,
                staged: at(&index, name, original),
                working: at(&files, name, original),
                task: at(&committed, name, original),
            };
            let live = working_entry(repo.root, name, head.len()).map_err(|_| UNREADABLE)?;
            // The retry checker reads into an index seeded from the saved
            // worktree. When core.filemode=false, Git keeps that regular
            // file's original mode regardless of the filesystem's execute bit.
            let mut comparable = live.clone();
            if !track_mode && comparable.regular() && file.working.regular() {
                comparable.mode.clone_from(&file.working.mode);
            }
            let actual = [at(&cached, name, original), &comparable];
            let layers = file
                .inspect(repo, Some(actual), Some(name))
                .map_err(|_| UNREADABLE)?;
            let proposal = file.proposal(repo, actual, &layers).unwrap_or_else(|| {
                self.ambiguous = true;
                Proposal::new()
            });
            if !layers.is_empty() {
                self.problems
                    .entry(name.to_vec())
                    .or_default()
                    .extend(layers);
            }
            // Two checkpoints may cover the same file. Compare the affected
            // layers and exact targets, including a vote to leave a layer alone.
            if self
                .proposals
                .get(name)
                .is_some_and(|prev| prev != &proposal)
            {
                self.ambiguous = true;
            }
            self.proposals.insert(name.to_vec(), proposal);
            if self.files.get(name).is_some_and(|prev| prev != &live) {
                return Err(CHANGED);
            }
            self.files.insert(name.to_vec(), live);
        }
        Ok(())
    }

    fn recheck(&self, repo: &Repo<'_>, width: usize) -> Result<()> {
        let mut names = vec![];
        for (name, original) in &self.files {
            let now = working_entry(repo.root, name, width).map_err(|_| CHANGED)?;
            if now != *original {
                return Err(CHANGED);
            }
            let restores_file = self
                .proposals
                .get(name)
                .is_some_and(|p| p.contains_key("worktree"));
            if now.mode != "000000" || restores_file {
                names.extend_from_slice(b"./");
                names.extend_from_slice(name);
                names.push(0);
            }
        }
        if destination::first_ignored(repo.git, repo.root, &names)
            .map_err(|_| UNREADABLE)?
            .is_some()
        {
            return Err("ignored_draft");
        }
        Ok(())
    }

    fn finish(self, tree_matches: bool, index: [u8; 32]) -> Outcome {
        let (decision, reason) = if self.problems.values().any(|p| p.contains("commit")) {
            (Decision::Review, "draft_in_commit")
        } else if !tree_matches {
            (Decision::Review, "tree_mismatch")
        } else if self.ambiguous {
            (Decision::Review, "ambiguous_changes")
        } else if !self.problems.is_empty() {
            (Decision::Repair, "draft_mismatch")
        } else {
            (Decision::Ready, "verified")
        };
        // Return no partial suggestions when any path needs review.
        let mut targets = Vec::new();
        if decision == Decision::Repair {
            for (path, proposed) in self.proposals {
                for (layer, candidate) in proposed {
                    targets.push(Target {
                        path: path.clone(),
                        layer,
                        entry: candidate.entry,
                        content: candidate.content,
                    });
                }
            }
        }
        let issues = self
            .problems
            .into_iter()
            .map(|(path, layers)| {
                json!({
                    "path":preview::path_value(&path),"layers":layers
                })
            })
            .collect();
        Outcome {
            decision,
            reason,
            issues,
            targets,
            files: self.files,
            index,
        }
    }
}

// Even Git's read-only commands refresh sharedindex.<id> on some versions.
// Look for the `link` extension and its referenced file before allowing Git
// to open this index. An old, unreferenced shared index must not block a retry.
// Retain the small overlap between chunks for a split signature or object ID.
fn baseline(private: &Path, width: usize, held: Option<&Path>) -> Result<[u8; 32]> {
    use std::fmt::Write;
    let mut bytes = Vec::new();
    let span = 8 + width / 2;
    let mut shared = false;
    let digest = index::observe_chunks(private, held, |chunk| {
        bytes.extend_from_slice(chunk);
        for ext in bytes.windows(span).filter(|e| e.starts_with(b"link")) {
            let mut name = String::from("sharedindex.");
            for byte in &ext[8..] {
                write!(&mut name, "{byte:02x}").expect("writing to a string");
            }
            if !matches!(std::fs::symlink_metadata(private.join(name)), Err(e) if e.kind() == std::io::ErrorKind::NotFound) {
                shared = true;
                break;
            }
        }
        bytes.drain(..bytes.len().saturating_sub(span - 1));
    }).map_err(|_| "index_busy")?;
    if shared {
        return Err("split_index");
    }
    digest.ok_or("missing_index")
}

pub(super) fn git_idle(private: &Path) -> Result<()> {
    for name in [
        "MERGE_HEAD",
        "rebase-merge",
        "rebase-apply",
        "CHERRY_PICK_HEAD",
        "REVERT_HEAD",
        "sequencer",
        "BISECT_START",
        "REBASE_HEAD",
    ] {
        match std::fs::symlink_metadata(private.join(name)) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
            _ => return Err("git_in_progress"),
        }
    }
    Ok(())
}

// The full approved commit pins every tracked path. A dispatcher with an
// independent expected tree can additionally reject out-of-scope contents.
pub(crate) fn inspect(handoff: &Handoff<'_>, held: Option<&Path>) -> Result<Outcome> {
    let Handoff {
        git,
        root,
        agent,
        branch,
        file,
        head,
        tree,
        ..
    } = *handoff;
    let repo = handoff.repo();
    let private = git_path(git, root, "--absolute-git-dir").map_err(|_| UNREADABLE)?;
    let check_head = || {
        git_idle(&private)?;
        if repo
            .text(&["symbolic-ref", "-q", "HEAD"])
            .map_err(|_| UNREADABLE)?
            != format!("refs/heads/{branch}")
            || repo
                .text(&["rev-parse", "--verify", "HEAD"])
                .map_err(|_| UNREADABLE)?
                != head
        {
            return Err("head_mismatch");
        }
        Ok(())
    };
    check_head()?;
    let tree_matches = match tree {
        Some(expected) => {
            repo.text(&["rev-parse", "--verify", "HEAD^{tree}"])
                .map_err(|_| UNREADABLE)?
                == expected
        }
        None => true,
    };
    inspect_index(
        handoff,
        &private,
        held,
        tree_matches,
        |seen| {
            let sources = || {
                let retry = Retry::load(&repo, agent, file, head).map_err(|_| INVALID)?;
                let (_, last) = retry.previous(&repo, agent).map_err(|_| INVALID)?;
                Ok::<_, &'static str>((retry, last))
            };
            let (retry, last) = sources()?;
            for guard in std::iter::once(retry.first()).chain(last.iter()) {
                let pinned = guard.checkpoint(&repo, agent).map_err(|_| INVALID)?;
                seen.inspect(&repo, &pinned, head)?;
            }
            let (again, previous) = sources()?;
            if again.first() != retry.first() || previous != last {
                return Err(CHANGED);
            }
            for guard in std::iter::once(retry.first()).chain(last.iter()) {
                guard.checkpoint(&repo, agent).map_err(|_| CHANGED)?;
            }
            Ok(())
        },
        check_head,
    )
}

// Dispatch authenticates the full source (including both receipts, marker,
// binding, HEAD, tree and checkpoint parents) on both sides of this scan.
// Do not resolve the same receipts again inside an already pinned read.
pub(super) fn inspect_pinned(
    h: &Handoff<'_>,
    private: &Path,
    inputs: &[Pinned],
) -> Result<Outcome> {
    if inputs.is_empty() || h.tree.is_none() {
        return Err(INVALID);
    }
    inspect_index(
        h,
        private,
        None,
        true,
        |seen| {
            let repo = h.repo();
            for pinned in inputs {
                seen.inspect(&repo, pinned, h.head)?;
            }
            Ok(())
        },
        || git_idle(private),
    )
}

fn inspect_index(
    h: &Handoff<'_>,
    private: &Path,
    held: Option<&Path>,
    tree_matches: bool,
    compare: impl FnOnce(&mut Observations) -> Result<()>,
    check_head: impl FnOnce() -> Result<()>,
) -> Result<Outcome> {
    let before = baseline(private, h.head.len(), held)?;
    index::validate(h.git, h.root, &private.join("index")).map_err(|_| "unsupported_index")?;
    let mut seen = Observations::default();
    compare(&mut seen)?;
    seen.recheck(&h.repo(), h.head.len())?;
    check_head()?;
    if index::observe_chunks(private, held, |_| {}).map_err(|_| CHANGED)? != Some(before) {
        return Err(CHANGED);
    }
    Ok(seen.finish(tree_matches, before))
}
