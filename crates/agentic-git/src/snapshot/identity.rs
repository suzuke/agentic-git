//! A linked worktree has its own Git administrative directory even though
//! snapshot refs are shared. Git removes that directory on worktree removal.
use super::git_bypass;
use std::fs;
use std::path::{Path, PathBuf};

pub(super) fn git_path(git: &str, dir: &Path, flag: &str) -> Result<PathBuf, String> {
    let out = git_bypass(git)
        .arg("-C")
        .arg(dir)
        .args(["rev-parse", flag])
        .output()
        .map_err(|e| e.to_string())?;
    if !out.status.success() {
        return Err(String::from_utf8_lossy(&out.stderr).into_owned());
    }
    let bytes = out.stdout.strip_suffix(b"\n").unwrap_or(&out.stdout);
    #[cfg(unix)]
    let path = {
        use std::os::unix::ffi::OsStrExt;
        PathBuf::from(std::ffi::OsStr::from_bytes(bytes))
    };
    #[cfg(not(unix))]
    let path = PathBuf::from(std::str::from_utf8(bytes).map_err(|e| e.to_string())?);
    if !path.is_absolute() {
        return Err("Git returned a relative worktree path".into());
    }
    Ok(path)
}

pub(super) fn valid_id(id: &str) -> bool {
    id.len() == 32 && id.bytes().all(|b| b.is_ascii_hexdigit())
}

pub(super) fn worktree_id(git: &str, dir: &Path, create: bool) -> Result<Option<String>, String> {
    let private = git_path(git, dir, "--absolute-git-dir")?;
    id_in(&private, create)
}

pub(super) fn id_in(private: &Path, create: bool) -> Result<Option<String>, String> {
    let path = private.join("agentic-git-worktree-id");
    let read = || {
        use std::io::{ErrorKind, Read};
        let invalid = || "invalid agentic-git worktree identity".to_owned();
        match fs::symlink_metadata(&path) {
            Err(e) if e.kind() == ErrorKind::NotFound => return Ok(None),
            Ok(m) if m.is_file() && m.len() == 32 => (),
            _ => return Err(invalid()),
        }
        let mut options = fs::File::options();
        options.read(true);
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
        }
        let file = options.open(&path).map_err(|_| invalid())?;
        if !file.metadata().is_ok_and(|m| m.is_file()) {
            return Err(invalid());
        }
        let mut id = String::new();
        file.take(33)
            .read_to_string(&mut id)
            .map_err(|_| invalid())?;
        valid_id(&id).then_some(Some(id)).ok_or_else(invalid)
    };
    let id = read()?;
    if !create || id.is_some() {
        return Ok(id);
    }

    // Publish a complete ID exactly once, even for simultaneous first snapshots.
    let mut random = [0u8; 16];
    getrandom::fill(&mut random).map_err(|e| e.to_string())?;
    let id = format!("{:032x}", u128::from_le_bytes(random));
    let tmp = private.join(format!("agentic-git-id-{id}.tmp"));
    fs::write(&tmp, &id).map_err(|e| format!("write worktree identity: {e}"))?;
    let result = fs::hard_link(&tmp, &path);
    let _ = fs::remove_file(tmp);
    match result {
        Ok(()) => Ok(Some(id)),
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => read(),
        Err(e) => Err(format!("publish worktree identity: {e}")),
    }
}
