//! Install the shared session tools before changing the source repository.
//! Sessions reuse complete files. A different installation or a user file
//! at the same path must remain untouched, including through links.
use super::{HOOK_PREPARE_COMMIT_MSG, HOOK_REFERENCE_TRANSACTION};
use std::fs;
use std::io::{ErrorKind, Write};
use std::path::{Path, PathBuf};

fn conflict(path: &Path) -> String {
    format!("path already in use {path:?}. Choose a separate AGENTIC_GIT_HOME.")
}

/// The home itself may be an operator-selected alias. Below it, create and
/// check each component individually before putting files underneath it.
pub(super) fn directory(path: &Path) -> Result<(), String> {
    match fs::create_dir(path) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == ErrorKind::AlreadyExists => {
            if fs::symlink_metadata(path).is_ok_and(|m| m.is_dir()) {
                Ok(())
            } else {
                Err(conflict(path))
            }
        }
        Err(e) => Err(format!("create {path:?}: {e}")),
    }
}

fn installed(path: &Path, bytes: &[u8]) -> Result<bool, String> {
    let meta = match fs::symlink_metadata(path) {
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(false),
        Err(e) => return Err(format!("inspect {path:?}: {e}")),
        Ok(m) => m,
    };
    if !meta.is_file() || meta.len() != bytes.len() as u64 {
        return Err(conflict(path));
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if meta.permissions().mode() & 0o100 == 0 {
            return Err(conflict(path));
        }
    }
    if !fs::read(path).is_ok_and(|data| data == bytes) {
        return Err(conflict(path));
    }
    Ok(true)
}

/// Publish only a complete file, without ever opening an existing one for
/// writing. Different repos may initialize the same home simultaneously.
fn executable(path: &Path, bytes: &[u8]) -> Result<(), String> {
    if installed(path, bytes)? {
        return Ok(());
    }
    let mut random = [0; 8];
    getrandom::fill(&mut random).map_err(|e| format!("session setup: {e}"))?;
    let tmp = path.with_file_name(format!(".agentic-{:016x}.tmp", u64::from_ne_bytes(random)));
    let mut file = fs::File::create_new(&tmp).map_err(|e| format!("create {tmp:?}: {e}"))?;
    let result = (|| {
        file.write_all(bytes)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            file.set_permissions(fs::Permissions::from_mode(0o755))?;
        }
        drop(file);
        fs::hard_link(&tmp, path)
    })();
    let _ = fs::remove_file(&tmp);
    match result {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == ErrorKind::AlreadyExists && installed(path, bytes)? => Ok(()),
        Err(e) => Err(format!("install {path:?}: {e}")),
    }
}

#[cfg(unix)]
fn shim(bin: &Path, exe: &Path) -> Result<(), String> {
    let path = bin.join("git");
    match std::os::unix::fs::symlink(exe, &path) {
        Ok(()) => Ok(()),
        Err(e) if e.kind() == ErrorKind::AlreadyExists => {
            if path.is_symlink() && fs::canonicalize(&path).is_ok_and(|p| p == exe) {
                Ok(())
            } else {
                Err(conflict(&path))
            }
        }
        Err(e) => Err(format!("install {path:?}: {e}")),
    }
}

#[cfg(not(unix))]
fn shim(bin: &Path, exe: &Path) -> Result<(), String> {
    let bytes = fs::read(exe).map_err(|e| format!("read {exe:?}: {e}"))?;
    executable(
        &bin.join(if cfg!(windows) { "git.exe" } else { "git" }),
        &bytes,
    )
}

const PROTECTED_HOOK: &str = concat!(
    include_str!("../../assets/hooks/protect-drafts"),
    "\n",
    include_str!("../../assets/hooks/prepare-commit-msg")
);

// A caller may supply -c core.hooksPath=... (including through Git config
// environment variables). Pin this worktree's hook after all global flags
// and check its installation again before invoking Git.
pub(crate) fn protect_commit(home: &str, args: &mut Vec<String>) -> Result<(), String> {
    if std::env::var_os(crate::snapshot::drafts::ENABLED).is_none() {
        return Ok(());
    }
    let hooks = Path::new(home)
        .join("hooks")
        .join(crate::snapshot::drafts::HOOKS);
    if !installed(&hooks.join("prepare-commit-msg"), PROTECTED_HOOK.as_bytes())? {
        return Err("missing draft protection hook".into());
    }
    let i = crate::subcommand_index(args).ok_or("cannot identify commit command")?;
    let path = hooks.to_str().ok_or("invalid hooks path")?;
    args.splice(i..i, ["-c".into(), format!("core.hooksPath={path}")]);
    Ok(())
}

pub(super) fn prepare(
    home: &Path,
    agent: &str,
    branch: &str,
    protect: bool,
) -> Result<(PathBuf, PathBuf), String> {
    directory(&home.join("runtime").join(agent))?;
    // Validate the path without creating it. A mismatched branch may name
    // a subdirectory of an existing checkout. Check reuse before mkdir.
    let mut worktree = home.join("worktrees");
    for part in std::iter::once(agent).chain(branch.split('/')) {
        worktree.push(part);
        match fs::symlink_metadata(&worktree) {
            Err(e) if e.kind() == ErrorKind::NotFound => break,
            Err(e) => return Err(format!("inspect {worktree:?}: {e}")),
            Ok(m) if m.is_dir() => {}
            Ok(_) => return Err(conflict(&worktree)),
        }
    }
    // Preserve byte-for-byte compatibility with homes already using the normal
    // trailer hook. Git runs prepare-commit-msg against its selected index,
    // including --only, --all and --no-verify.
    let hooks = home.join("hooks").join(if protect {
        crate::snapshot::drafts::HOOKS
    } else {
        "agentic-git"
    });
    directory(&hooks)?;
    let exe = std::env::current_exe()
        .and_then(fs::canonicalize)
        .map_err(|e| format!("current_exe: {e}"))?;
    shim(&home.join("bin"), &exe)?;
    let hook = if protect {
        PROTECTED_HOOK
    } else {
        HOOK_PREPARE_COMMIT_MSG
    };
    executable(&hooks.join("prepare-commit-msg"), hook.as_bytes())?;
    executable(
        &hooks.join("reference-transaction"),
        HOOK_REFERENCE_TRANSACTION.as_bytes(),
    )?;
    #[cfg(windows)]
    executable(
        &hooks.join("prepare-commit-msg.ps1"),
        super::HOOK_PREPARE_COMMIT_MSG_PS1.as_bytes(),
    )?;
    Ok((exe, hooks))
}

pub(super) fn checkout_parents(home: &Path, agent: &str, branch: &str) -> Result<(), String> {
    let mut parent = home.join("worktrees").join(agent);
    directory(&parent)?;
    if let Some((prefix, _)) = branch.rsplit_once('/') {
        for part in prefix.split('/') {
            parent.push(part);
            directory(&parent)?;
        }
    }
    Ok(())
}
