//! Scratch Git indexes have their own directory. Neither the index nor Git's
//! adjacent lock can be a candidate for this or a concurrent checkout capture.
use std::fs;
use std::io::{self, ErrorKind};
use std::path::{Path, PathBuf};

pub(crate) fn in_checkout(path: &Path) -> bool {
    path.ancestors().any(|parent| {
        !matches!(fs::symlink_metadata(parent.join(".git")), Err(e) if e.kind() == ErrorKind::NotFound)
    })
}

pub(super) fn parent(private: &Path) -> io::Result<PathBuf> {
    // Resolve once, including relative TMPDIR and aliases, before passing a
    // path to git -C. Never exclude the whole user's temp directory from add.
    let tmp = fs::canonicalize(std::env::temp_dir())?;
    if !tmp.is_dir() {
        return Err(io::Error::other("temporary path is not a directory"));
    }
    if !in_checkout(&tmp) {
        return Ok(tmp);
    }
    let private = fs::canonicalize(private)?;
    // Git always excludes .git components. A separately configured admin
    // directory inside ordinary checkout content does not have that property.
    if !private.iter().any(|part| part.eq_ignore_ascii_case(".git")) && in_checkout(&private) {
        return Err(io::Error::other(
            "no isolated location for a temporary Git index",
        ));
    }
    Ok(private)
}

pub(super) fn with_index<T>(
    private: &Path,
    label: &str,
    run: impl FnOnce(&Path) -> Result<T, String>,
) -> Result<T, String> {
    let mut random = [0; 16];
    getrandom::fill(&mut random).map_err(|e| e.to_string())?;
    let mut builder = fs::DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    let dir = parent(private)
        .map_err(|e| format!("create snapshot index: {e}"))?
        .join(format!(
            "agentic-git-{label}-{:032x}",
            u128::from_le_bytes(random)
        ));
    builder
        .create(&dir)
        .map_err(|e| format!("create snapshot index: {e}"))?;
    let index = dir.join("index");
    let result = run(&index);
    // Only clean names in the directory this invocation created. Never
    // remove an existing index.lock or recursively delete unknown files.
    let _ = fs::remove_file(index);
    let _ = fs::remove_file(dir.join("index.lock"));
    fs::remove_dir(dir).map_err(|e| format!("clean up snapshot index: {e}"))?;
    result
}
