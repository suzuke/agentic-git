//! One standalone launcher per home and agent. Different agents retain
//! independent lifetimes, including when they share a source repository.
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{self, ErrorKind};
use std::path::Path;

fn reserved(meta: &Metadata) -> bool {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if meta.nlink() != 1 {
            return false;
        }
    }
    meta.is_file() && meta.len() == 0
}

fn open(path: &Path, create: bool) -> io::Result<File> {
    match fs::symlink_metadata(path) {
        Ok(m) if !reserved(&m) => return Err(ErrorKind::AlreadyExists.into()),
        Err(e) if e.kind() != ErrorKind::NotFound => return Err(e),
        _ => {}
    }
    let mut options = OpenOptions::new();
    options
        .read(true)
        .write(create)
        .create(create)
        .truncate(false);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let file = options.open(path)?;
    if !reserved(&file.metadata()?) {
        return Err(ErrorKind::AlreadyExists.into());
    }
    Ok(file)
}

/// A diagnostic must never provision a missing lock. Exclude active
/// launchers while allowing multiple readers of an idle assignment.
pub(super) fn inspect(home: &Path, agent: &str, exclusive: bool) -> Result<File, &'static str> {
    let path = home.join("locks").join(format!("agent-{agent}.lock"));
    let file = open(&path, false).map_err(|_| "invalid_assignment")?;
    let lock = if exclusive {
        fs4::FileExt::try_lock(&file)
    } else {
        fs4::FileExt::try_lock_shared(&file)
    };
    lock.map_err(|err| match err {
        fs4::TryLockError::WouldBlock => "active_session",
        fs4::TryLockError::Error(_) => "invalid_assignment",
    })?;
    Ok(file)
}

/// Keep this file open through the child's exit. Never unlink the lock:
/// a concurrent opener could otherwise be holding the previous inode.
pub(super) fn claim(home: &Path, agent: &str) -> Result<File, (i32, String)> {
    let path = home.join("locks").join(format!("agent-{agent}.lock"));
    let failure = |e: io::Error| {
        (
            1,
            format!("cannot acquire the session lock for {agent}: {e}"),
        )
    };
    let file = open(&path, true).map_err(failure)?;
    match fs4::FileExt::try_lock(&file) {
        Ok(()) => Ok(file),
        Err(fs4::TryLockError::WouldBlock) => Err((
            75,
            format!("{agent} already active. Retry after exit or choose a different --agent."),
        )),
        Err(fs4::TryLockError::Error(e)) => Err(failure(e)),
    }
}
