//! Owner-authorized repair of a complete set of verified draft layers.
//! No HEAD movement, task execution, worktree-wide checkout or staging.
mod files;
mod journal;
mod plan;
mod transaction;

use super::{git_path, preview, triage, Entry, Handoff, Repo, Retry};
use crate::snapshot::{destination, identity};
use files::Image;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::{Path, PathBuf};

type Result<T> = std::result::Result<T, &'static str>;
const CHANGED: &str = "state_changed";
const IO: &str = "repair_io";
const INVALID: &str = "checkpoint_unverified";
const UNVERIFIED: &str = "backup_unverified";
const PENDING: &str = "repair_pending";
const STORE: &str = "agentic-git-repairs";

#[derive(Clone, Copy)]
pub(crate) enum Action<'a> {
    Preview,
    Apply(&'a str),
    Verify(&'a str),
    Rollback(&'a str),
}

impl Action<'_> {
    pub(crate) fn writes(self) -> bool {
        matches!(self, Self::Apply(_) | Self::Rollback(_))
    }
}

fn hex(bytes: &[u8]) -> String {
    use std::fmt::Write;
    let mut id = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        write!(&mut id, "{b:02x}").expect("writing to string");
    }
    id
}

pub(crate) fn digest(bytes: &[u8]) -> String {
    hex(&Sha256::digest(bytes))
}

fn hash(value: &impl serde::Serialize) -> Result<String> {
    Ok(digest(&serde_json::to_vec(value).map_err(|_| IO)?))
}

fn check_idle(dir: &Path) -> Result<()> {
    if files::exists(dir)? {
        files::directory(dir)?;
        if files::exists(&dir.join("pending"))? {
            return Err(PENDING);
        }
    }
    Ok(())
}

pub(crate) fn idle(git: &str, root: &Path) -> Result<()> {
    let private = git_path(git, root, "--absolute-git-dir").map_err(|_| IO)?;
    check_idle(&private.join(STORE))
}

struct Scope<'a> {
    h: &'a Handoff<'a>,
    private: PathBuf,
    store: PathBuf,
    verify: &'a dyn Fn() -> Result<()>,
}

// Keep the byte path last: even with embedded newlines only the two
// object IDs are line-delimited. No lossy path conversion or pathspecs.
fn parse_approval<'a>(raw: &'a [u8], head: &str, private: &Path) -> Result<&'a str> {
    let mut fields = raw
        .strip_suffix(b"\n")
        .ok_or(CHANGED)?
        .splitn(3, |&b| b == b'\n');
    let observed = fields.next().ok_or(CHANGED)?;
    let tree = std::str::from_utf8(fields.next().ok_or(CHANGED)?).map_err(|_| CHANGED)?;
    let path = fields.next().ok_or(CHANGED)?;
    if observed != head.as_bytes() || path != private.as_os_str().as_encoded_bytes() {
        return Err("head_mismatch");
    }
    if tree.len() != head.len() || !Retry::valid_head(tree) {
        return Err(CHANGED);
    }
    Ok(tree)
}

impl Repo<'_> {
    fn approved_tree(&self, head: &str, private: &Path) -> Result<String> {
        let result = self
            .command()
            .args([
                "rev-parse",
                "--revs-only",
                "HEAD",
                "HEAD^{tree}",
                "--absolute-git-dir",
                "--",
            ])
            .output()
            .map_err(|_| CHANGED)?;
        if !result.status.success() {
            return Err(CHANGED);
        }
        parse_approval(&result.stdout, head, private).map(str::to_owned)
    }
}

struct Source {
    digest: String,
    generation: String,
    inputs: Vec<super::Pinned>,
}

impl Scope<'_> {
    fn owner(&self) -> Result<String> {
        let h = self.h;
        let id = identity::id_in(&self.private, false)
            .map_err(|_| INVALID)?
            .ok_or(INVALID)?;
        let first = h.file.canonicalize().map_err(|_| INVALID)?;
        hash(&(
            "agentic-git/repair-owner/v1",
            first.as_os_str().as_encoded_bytes(),
            digest(&files::read(h.file, 65536).map_err(|_| INVALID)?),
            h.root.as_os_str().as_encoded_bytes(),
            self.private.as_os_str().as_encoded_bytes(),
            id,
            h.agent,
            h.branch,
            h.head,
            h.tree,
        ))
    }

    // The first receipt and the rolling retry receipt are independent. A
    // plain intervening launch cannot stand in for either of them.
    fn source(&self) -> Result<String> {
        Ok(self.read_source()?.digest)
    }

    fn read_source(&self) -> Result<Source> {
        (self.verify)()?;
        triage::git_idle(&self.private)?;
        let h = self.h;
        let repo = h.repo();
        let tree = repo.approved_tree(h.head, &self.private)?;
        if h.tree.is_some_and(|expected| expected != tree) {
            return Err("tree_mismatch");
        }
        let retry = Retry::load(&repo, h.agent, h.file, h.head).map_err(|_| INVALID)?;
        let (last_file, last) = retry
            .previous_in(&repo, h.agent, &self.private)
            .map_err(|_| INVALID)?;
        let mut receipts = Vec::new();
        let mut inputs = Vec::new();
        for (guard, path) in std::iter::once((retry.first(), h.file))
            .chain(last.as_ref().map(|r| (r, last_file.as_path())))
        {
            inputs.push(
                guard
                    .checkpoint_in(&repo, h.agent, &self.private)
                    .map_err(|_| INVALID)?,
            );
            let canonical = path.canonicalize().map_err(|_| INVALID)?;
            receipts.push((
                canonical.as_os_str().as_encoded_bytes().to_owned(),
                digest(&files::read(path, 65536).map_err(|_| INVALID)?),
                &guard.refname,
                &guard.oid,
            ));
        }
        let binding = h.home.join("runtime").join(h.agent);
        // The same checkpoint pair remains the same handoff when a receipt
        // is copied, reformatted or passed by another path.
        let generation = hash(&(
            "agentic-git/draft-handoff/v1",
            receipts
                .iter()
                .map(|(_, _, name, oid)| (*name, *oid))
                .collect::<Vec<_>>(),
        ))?;
        let source = hash(&(
            "agentic-git/repair-source/v1",
            self.owner()?,
            tree,
            receipts,
            digest(&files::read(&binding.join("binding.json"), 1 << 20)?),
            digest(&files::read(&binding.join("binding.json.sig"), 4096)?),
            digest(&files::read(&h.root.join(".agend-managed"), 65536)?),
        ))?;
        Ok(Source {
            digest: source,
            generation,
            inputs,
        })
    }

    fn latest(&self) -> Result<Option<String>> {
        let file = self.store.join("latest");
        if !files::exists(&file)? {
            return Ok(None);
        }
        let bytes = files::read(&file, 64)?;
        if bytes.len() != 64 || !bytes.iter().all(u8::is_ascii_hexdigit) {
            return Err(IO);
        }
        String::from_utf8(bytes).map(Some).map_err(|_| IO)
    }

    fn destination(&self, name: &[u8]) -> Result<PathBuf> {
        destination::occupied(self.h.root, name).map_err(|_| CHANGED)?;
        let actual = self
            .h
            .root
            .join(destination::as_path(name).map_err(|_| CHANGED)?);
        files::directory(actual.parent().ok_or(CHANGED)?).map_err(|_| "missing_parent")?;
        Ok(actual)
    }
}

pub(crate) fn execute(
    h: &Handoff<'_>,
    action: Action<'_>,
    verify: &dyn Fn() -> Result<()>,
) -> Result<Value> {
    let private = git_path(h.git, h.root, "--absolute-git-dir").map_err(|_| IO)?;
    files::directory(&private)?;
    let store = private.join(STORE);
    let scope = Scope {
        h,
        private,
        store,
        verify,
    };
    if action.writes() && !cfg!(any(target_os = "macos", target_os = "linux")) {
        return Err("unsupported_platform");
    }
    match action {
        Action::Preview | Action::Apply(_) => {
            check_idle(&scope.store)?;
            let plan = plan::Plan::read(&scope, None)?;
            if let Action::Apply(approved) = action {
                if plan.id != approved {
                    return Err("plan_changed");
                }
                transaction::apply(&scope, plan)
            } else {
                Ok(json!({"ok":true,"status":"preview","plan_id":plan.id,
                    "repo":preview::path_value(h.root.as_os_str().as_encoded_bytes()),
                    "head":h.head,"tree":plan.tree,"changes":plan.changes}))
            }
        }
        Action::Verify(id) | Action::Rollback(id) => {
            let journal = journal::Journal::load(&scope, id)?;
            journal.verify_slots()?;
            if matches!(action, Action::Verify(_)) {
                Ok(journal.reply("verified", None))
            } else {
                transaction::rollback(&scope, &journal)
            }
        }
    }
}

/// Authorize a single dispatch under the same session claim as the child.
/// Recompute after checkpoint publication, before advancing the rolling
/// receipt. A backup from a different handoff never approves this one.
pub(crate) fn dispatch_state(
    h: &Handoff<'_>,
    approved: Option<&str>,
    verify: &dyn Fn() -> Result<()>,
) -> Result<String> {
    let private = git_path(h.git, h.root, "--absolute-git-dir").map_err(|_| IO)?;
    files::directory(&private)?;
    let store = private.join(STORE);
    check_idle(&store)?;
    let scope = Scope {
        h,
        private,
        store,
        verify,
    };
    let Source {
        digest: source,
        generation,
        inputs,
    } = scope.read_source()?;
    let now = triage::inspect_pinned(h, &scope.private, &inputs)?;
    if now.decision != triage::Decision::Ready {
        return Err(now.reason);
    }
    let latest = scope.latest()?;
    if approved.is_some() && approved != latest.as_deref() {
        return Err("repair_not_latest");
    }
    let mut backup = None;
    if let Some(id) = latest.as_deref() {
        let signed = journal::Journal::manifest(&scope, id).map_err(|_| UNVERIFIED)?;
        // A bounded dispatch always has an independent tree check. A prior
        // repair might have pinned only the commit. Check it under that exact
        // original contract without weakening the outer tree requirement.
        let unpinned = Handoff { tree: None, ..*h };
        let other = Scope {
            h: &unpinned,
            private: scope.private.clone(),
            store: scope.store.clone(),
            verify,
        };
        let original = if signed.record.owner == scope.owner()? {
            &scope
        } else {
            &other
        };
        let relevant = match &signed.record.generation {
            Some(key) => key == &generation,
            None => {
                signed.record.owner == original.owner()?
                    && signed.record.source == original.source()?
            }
        };
        if approved.is_some() {
            if !relevant {
                return Err("repair_changed");
            }
            let journal = journal::Journal::load(original, id)?;
            transaction::confirm_applied(original, &journal, &now)?;
            backup = Some(journal.checksum);
        } else if relevant {
            return Err("repair_approval_required");
        }
    }
    check_idle(&scope.store)?;
    if scope.source()? != source || scope.latest()? != latest {
        return Err(CHANGED);
    }
    plan::verify_files(&scope, &now.files)?;
    if crate::snapshot::index::observe(&scope.private).map_err(|_| CHANGED)? != Some(now.index) {
        return Err(CHANGED);
    }
    hash(&(
        "agentic-git/dispatch-state/v1",
        source,
        latest,
        backup,
        now.index,
        plan::work_id(&now.files)?,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn approval_needs_the_exact_head_tree_width_and_private_directory() {
        let dir = Path::new("/repo\nname/.git/worktrees/task\n");
        for width in [40, 64] {
            let head = "a".repeat(width);
            let tree = "b".repeat(width);
            let data = format!("{head}\n{tree}\n{}\n", dir.display());
            assert_eq!(
                parse_approval(data.as_bytes(), &head, dir),
                Ok(tree.as_str())
            );
            assert_eq!(
                parse_approval(data.as_bytes(), &tree, dir),
                Err("head_mismatch")
            );
            assert_eq!(
                parse_approval(data.as_bytes(), &head, Path::new("/repo")),
                Err("head_mismatch")
            );
            for bad in [
                data.trim_end().to_owned(),
                format!("{data}another\n"),
                data.replace(&tree, &"0".repeat(width)),
                data.replace(&tree, &"g".repeat(width)),
                data.replace(&tree, &"b".repeat(104 - width)),
                data.replace(&tree, "HEAD^{tree}"),
                data.replace(&tree, ""),
            ] {
                assert!(parse_approval(bad.as_bytes(), &head, dir).is_err());
            }
        }
    }

    #[cfg(unix)]
    #[test]
    fn approval_does_not_normalize_git_directory_bytes() {
        use std::os::unix::ffi::OsStrExt;
        let head = "1".repeat(40);
        let tree = "2".repeat(40);
        let dir = Path::new(std::ffi::OsStr::from_bytes(b"/tmp/\xff\n.git"));
        let mut data = format!("{head}\n{tree}\n").into_bytes();
        data.extend_from_slice(b"/tmp/\xff\n.git\n");
        assert_eq!(parse_approval(&data, &head, dir), Ok(tree.as_str()));
        assert_eq!(
            parse_approval(&data, &head, Path::new("/tmp/�\n.git")),
            Err("head_mismatch")
        );
    }
}
