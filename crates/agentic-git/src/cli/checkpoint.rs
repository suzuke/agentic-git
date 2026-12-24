//! Publish the launch receipt to the owner even if exec fails. The child
//! never needs to relay a protocol over its own stdout or stderr.
use super::RunArgs;
use crate::snapshot::{drafts, in_checkout, save};
use std::fs;
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::process::Command;

pub(super) struct Checkpoint {
    file: Option<PathBuf>,
    protect: bool,
}

pub(super) fn prepare(args: &RunArgs) -> Result<Option<Checkpoint>, String> {
    if !args.protect_drafts && !args.checkpoint && args.checkpoint_file.is_none() {
        return Ok(None);
    }
    save::check_launcher()?;
    let file = args
        .checkpoint_file
        .as_deref()
        .map(destination)
        .transpose()?;
    Ok(Some(Checkpoint {
        file,
        protect: args.protect_drafts,
    }))
}

fn destination(path: &Path) -> Result<PathBuf, String> {
    const INVALID: &str = "--checkpoint-file needs a new file outside a checkout";
    let name = path.file_name().ok_or(INVALID)?;
    let parent = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let dir = fs::canonicalize(parent).map_err(|e| format!("--checkpoint-file directory: {e}"))?;
    if !dir.is_dir()
        || !path
            .as_os_str()
            .as_encoded_bytes()
            .ends_with(name.as_encoded_bytes())
        || name.eq_ignore_ascii_case(".git")
        || in_checkout(&dir)
    {
        return Err(INVALID.into());
    }
    let dest = dir.join(name);
    match fs::symlink_metadata(&dest) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(dest),
        _ => Err(INVALID.into()),
    }
}

// The caller's file always uses create-if-absent. Only the private record
// under the claimed worktree's Git directory may advance to the next attempt.
enum Destination {
    Caller,
    Retry,
}

fn publish(path: &Path, saved: &save::Saved, kind: Destination) -> io::Result<()> {
    let id = getrandom::u64().map_err(|e| io::Error::other(e.to_string()))?;
    let tmp = path.with_file_name(format!(".agentic-git-checkpoint-{id:016x}.tmp"));
    let mut options = fs::OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let mut file = options.open(&tmp)?;
    let result = (|| {
        writeln!(file, "{}", saved.json())?;
        file.sync_all()?;
        drop(file);
        match kind {
            Destination::Caller => fs::hard_link(&tmp, path),
            Destination::Retry => fs::rename(&tmp, path),
        }
    })();
    if result.is_ok() && matches!(kind, Destination::Retry) {
        return Ok(());
    }
    let cleanup = fs::remove_file(&tmp);
    result.and(cleanup)
}

pub(super) fn remember(path: &Path, saved: &save::Saved) -> Result<(), String> {
    publish(path, saved, Destination::Retry)
        .map_err(|_| "cannot save the latest retry checkpoint".to_owned())
}

impl Checkpoint {
    pub(super) fn capture(
        self,
        git: &str,
        worktree: &Path,
        agent: &str,
        child: &mut Command,
    ) -> Result<Option<save::Saved>, String> {
        let saved = save::checkpoint(git, worktree, agent, self.protect)?;
        if let Some(path) = self.file {
            // A checkout or a parent symlink may have appeared during setup.
            if destination(&path).as_ref() != Ok(&path) {
                return Err("snapshot kept. Recheck the --checkpoint-file destination.".into());
            }
            publish(&path, &saved, Destination::Caller)
                .map_err(|e| format!("snapshot kept. Cannot write --checkpoint-file: {e}"))?;
        }
        child
            .env("AGENTIC_GIT_CHECKPOINT_REF", &saved.snapshot.refname)
            .env("AGENTIC_GIT_CHECKPOINT_OID", &saved.snapshot.oid);
        if self.protect {
            child.env(drafts::ENABLED, "1");
            Ok(Some(saved))
        } else {
            Ok(None)
        }
    }
}
