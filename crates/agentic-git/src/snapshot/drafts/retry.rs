//! A new checkpoint alone would bless whatever the previous writer left
//! behind. The owner must supply the first receipt and separately approve
//! the exact commit that the next writer is allowed to build on.
use super::{git, git_path, reason, Check, Guard, Repo, Report, STALE};
use crate::snapshot::{in_checkout, receipt::Receipt};
use sha2::{Digest, Sha256};
use std::{
    env, fs,
    io::ErrorKind,
    path::{Path, PathBuf},
    process::Command,
};

const REF: &str = "AGENTIC_GIT_RETRY_REF";
const OID: &str = "AGENTIC_GIT_RETRY_OID";
const HEAD: &str = "AGENTIC_GIT_RETRY_HEAD";
const MOVED: &str = "HEAD differs from the approved handoff commit";

pub(crate) struct Retry {
    first: Guard,
    head: String,
}

fn read_guard(repo: &Repo<'_>, agent: &str, file: &Path) -> Result<Guard, String> {
    let top = git_path(repo.git, repo.root, "--show-toplevel")?;
    let receipt = Receipt::read(file, &top)?;
    if !receipt.paired_checkpoint_for(agent) {
        return Err(STALE.into());
    }
    Ok(Guard {
        refname: receipt.refname,
        oid: receipt.oid,
    })
}

impl Retry {
    pub(crate) fn valid_head(s: &str) -> bool {
        git::oid(s) && s.bytes().any(|c| c != b'0')
    }

    pub(super) fn load(
        repo: &Repo<'_>,
        agent: &str,
        file: &Path,
        head: &str,
    ) -> Result<Self, String> {
        let parent = file
            .parent()
            .filter(|p| !p.as_os_str().is_empty())
            .unwrap_or(Path::new("."));
        if in_checkout(&parent.canonicalize().map_err(|_| STALE)?) {
            return Err("keep the first receipt outside the checkout".into());
        }
        Ok(Self {
            first: read_guard(repo, agent, file)?,
            head: head.to_owned(),
        })
    }

    pub(crate) fn prepare(
        git: &str,
        root: &Path,
        branch: &str,
        agent: &str,
        file: &Path,
        head: &str,
    ) -> Result<Self, String> {
        let repo = Repo { git, root };
        let retry = Self::load(&repo, agent, file, head)?;
        retry.check_before(&repo, branch, agent)?;
        // Compare objects, never a branch supplied by the child. The
        // checkpoint's first parent is the original task's starting commit.
        repo.descendant(&format!("{}^1", retry.first.oid), head)?;
        Ok(retry)
    }

    // Only this exact first receipt shares the rolling record. An intervening
    // ordinary launch cannot replace it. Always check the first receipt too.
    // A previous attempt may have failed after losing a *new* draft.
    fn check_before(&self, repo: &Repo<'_>, branch: &str, agent: &str) -> Result<PathBuf, String> {
        if repo.text(&["rev-parse", "--verify", "HEAD"])? != self.head {
            return Err(MOVED.into());
        }
        if let Some(error) = reason(&self.first.inspect(repo, branch, agent, Check::Retry)) {
            return Err(error);
        }
        let (path, last) = self.previous(repo, agent)?;
        let Some(last) = last else { return Ok(path) };
        if let Some(error) = reason(&last.inspect(repo, branch, agent, Check::Retry)) {
            return Err(error);
        }
        repo.descendant(&format!("{}^1", last.oid), &self.head)?;
        Ok(path)
    }

    pub(super) fn first(&self) -> &Guard {
        &self.first
    }

    pub(super) fn previous(
        &self,
        repo: &Repo<'_>,
        agent: &str,
    ) -> Result<(PathBuf, Option<Guard>), String> {
        let private = git_path(repo.git, repo.root, "--absolute-git-dir")?;
        self.previous_in(repo, agent, &private)
    }

    pub(super) fn previous_in(
        &self,
        repo: &Repo<'_>,
        agent: &str,
        private: &Path,
    ) -> Result<(PathBuf, Option<Guard>), String> {
        use std::fmt::Write;
        let mut key = String::with_capacity(64);
        for byte in Sha256::digest(format!("{}:{}", self.first.refname, self.first.oid)) {
            write!(key, "{byte:02x}").expect("formatting into a string");
        }
        let path = private.join(format!("agentic-git-retry-{key}.json"));
        match fs::symlink_metadata(&path) {
            Err(err) if err.kind() == ErrorKind::NotFound => return Ok((path, None)),
            Err(_) => return Err("cannot inspect previous retry".into()),
            Ok(_) => {}
        }
        let last = read_guard(repo, agent, &path)?;
        Ok((path, Some(last)))
    }

    // The session claim serializes launchers, not external writers. Recheck
    // between creating the new checkpoint and handing control to the child.
    pub(crate) fn confirm(
        &self,
        git: &str,
        root: &Path,
        branch: &str,
        agent: &str,
        fresh: &crate::snapshot::PublishedSnapshot,
    ) -> Result<PathBuf, String> {
        let repo = Repo { git, root };
        let base = repo.text(&["rev-parse", "--verify", &format!("{}^1", fresh.oid)])?;
        if !fresh.paired || base != self.head {
            return Err(MOVED.into());
        }
        self.check_before(&repo, branch, agent)
    }

    // A child's self-check uses the same pair as the launcher. The parent
    // keeps its own in-memory copy and never trusts values from the child.
    pub(crate) fn configure(child: &mut Command, retry: Option<&Self>) {
        child.env_remove(REF).env_remove(OID).env_remove(HEAD);
        if let Some(r) = retry {
            child
                .env(REF, &r.first.refname)
                .env(OID, &r.first.oid)
                .env(HEAD, &r.head);
        }
    }

    pub(super) fn session() -> Result<Option<Self>, String> {
        if [REF, OID, HEAD].iter().all(|k| env::var_os(k).is_none()) {
            return Ok(None);
        }
        let head = env::var(HEAD).map_err(|_| STALE)?;
        if !Self::valid_head(&head) {
            return Err(STALE.into());
        }
        Ok(Some(Self {
            first: Guard {
                refname: env::var(REF).map_err(|_| STALE)?,
                oid: env::var(OID).map_err(|_| STALE)?,
            },
            head,
        }))
    }

    pub(super) fn delivery(
        retry: Option<&Self>,
        current: Report,
        repo: &Repo<'_>,
        branch: &str,
        agent: &str,
    ) -> Result<Report, String> {
        let Some(retry) = retry else {
            return Ok(current);
        };
        if !current.issues.is_empty() {
            return Ok(current);
        }
        let head = repo.text(&["rev-parse", "--verify", "HEAD"])?;
        repo.descendant(&retry.head, &head)?;
        let first = retry.first.inspect(repo, branch, agent, Check::Handoff)?;
        if head != repo.text(&["rev-parse", "--verify", "HEAD"])? {
            return Err("HEAD changed during handoff verification".into());
        }
        Ok(first)
    }
}
