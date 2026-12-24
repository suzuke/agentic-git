//! An editor can preserve mtime across a same-size overwrite. With coarse
//! stat comparisons, Git can then reuse an old blob, miss a diff, or skip a
//! requested checkout. Drop just the suspect cache entries on a private index
//! by feeding their unchanged modes and object IDs back to Git.
use super::{
    destination::as_path, git_bypass, git_path, is_management_path, run_with_input, scratch,
};
use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};

#[cfg(unix)]
fn suspect(meta: &fs::Metadata) -> bool {
    use std::os::unix::fs::MetadataExt;
    // A backdated edit changes ctime. Also recheck whole-second timestamps
    // where a filesystem may have rounded two different instants together.
    meta.ctime() != meta.mtime() || meta.ctime_nsec() != meta.mtime_nsec() || meta.mtime_nsec() == 0
}

#[cfg(not(unix))]
fn suspect(_meta: &fs::Metadata) -> bool {
    true
}

// Do not descend through a parent that has become a symlink. Git handles
// those tree changes, and restore separately checks all destination paths.
fn recheck(root: &Path, name: &[u8], dirs: &mut HashSet<PathBuf>) -> Result<bool, String> {
    let relative = as_path(name)?;
    let mut path = root.to_owned();
    let mut parts = relative.components().peekable();
    while let Some(component) = parts.next() {
        let std::path::Component::Normal(part) = component else {
            return Err("invalid path in Git index".into());
        };
        path.push(part);
        if parts.peek().is_some() && dirs.contains(&path) {
            continue;
        }
        let meta = match fs::symlink_metadata(&path) {
            Ok(meta) => meta,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(false),
            Err(e) => return Err(format!("inspect index path: {e}")),
        };
        if parts.peek().is_none() {
            return Ok((meta.is_file() || meta.is_symlink()) && suspect(&meta));
        }
        if !meta.is_dir() {
            return Ok(false);
        }
        dirs.insert(path.clone());
    }
    Err("empty path in Git index".into())
}

pub(super) struct Scan {
    pub(super) special: bool,
    entries: Vec<u8>,
}

impl Scan {
    pub(super) fn read(
        git: &str,
        root: &Path,
        index: &Path,
        only: Option<&HashSet<&[u8]>>,
    ) -> Result<Self, String> {
        let out = git_bypass(git)
            .env("GIT_INDEX_FILE", index)
            .arg("-C")
            .arg(root)
            .env("GIT_OPTIONAL_LOCKS", "0")
            .args(["ls-files", "-v", "--stage", "--full-name", "-z"])
            .output()
            .map_err(|e| e.to_string())?;
        if !out.status.success() {
            return Err(format!(
                "read index entries: {}",
                String::from_utf8_lossy(&out.stderr).trim()
            ));
        }
        let mut special = false;
        let mut entries = Vec::new();
        let mut dirs = HashSet::new();
        for line in out
            .stdout
            .split(|b| *b == 0)
            .filter(|line| !line.is_empty())
        {
            let tab = line
                .iter()
                .position(|b| *b == b'\t')
                .ok_or("invalid Git index entry")?;
            let name = &line[tab + 1..];
            if !line.starts_with(b"H ") || is_management_path(name) {
                special = true;
            } else if !line.starts_with(b"H 160000 ")
                && only.is_none_or(|paths| paths.contains(name))
                && recheck(root, name, &mut dirs)?
            {
                entries.extend_from_slice(&line[2..]);
                entries.push(0);
            }
        }
        Ok(Self { special, entries })
    }

    pub(super) fn reset(&self, git: &str, root: &Path, private_index: &Path) -> Result<(), String> {
        if self.entries.is_empty() {
            return Ok(());
        }
        let mut cmd = git_bypass(git);
        cmd.arg("-C")
            .arg(root)
            .env("GIT_INDEX_FILE", private_index)
            .args([
                "-c",
                "core.splitIndex=false",
                "update-index",
                "-z",
                "--index-info",
            ]);
        let out = run_with_input(&mut cmd, &self.entries, "refresh private index")?;
        if !out.status.success() {
            return Err(format!(
                "refresh private index: {}",
                String::from_utf8_lossy(&out.stderr).trim()
            ));
        }
        Ok(())
    }

    pub(super) fn needs_reset(&self) -> bool {
        !self.entries.is_empty()
    }
}

pub(super) fn copy_index(path: &Path, tmp: &Path) -> Result<bool, String> {
    use std::fs::File;
    if std::env::var_os("GIT_INDEX_FILE").is_some() {
        return Err("unset GIT_INDEX_FILE before taking a snapshot".into());
    }
    let mut index = match File::open(path) {
        Ok(file) => file,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(false),
        Err(e) => return Err(format!("read Git index: {e}")),
    };
    let modified = index
        .metadata()
        .and_then(|m| m.modified())
        .map_err(|e| e.to_string())?;
    let mut copy = File::create_new(tmp).map_err(|e| format!("create snapshot index: {e}"))?;
    std::io::copy(&mut index, &mut copy).map_err(|e| e.to_string())?;
    copy.set_modified(modified).map_err(|e| e.to_string())?;
    Ok(true)
}

// Git's diff auto-refresh can rewrite stat data despite GIT_OPTIONAL_LOCKS=0.
// Allow the content comparison to refresh only a disposable copy.
pub(super) fn view<T>(
    git: &str,
    root: &Path,
    run: impl FnOnce(&Path, &Scan) -> Result<T, String>,
) -> Result<T, String> {
    let private = git_path(git, root, "--absolute-git-dir")?;
    scratch::with_index(&private, "compare", |tmp| {
        copy_index(&private.join("index"), tmp)?;
        let scan = Scan::read(git, root, tmp, None)?;
        scan.reset(git, root, tmp)?;
        run(tmp, &scan)
    })
}

pub(super) fn restore(
    git: &str,
    root: &Path,
    paths: &[Vec<u8>],
    staged: bool,
    run: impl FnOnce(Option<&Path>) -> Result<(), String>,
) -> Result<(), String> {
    // Avoid replacing the real index or taking over Git's own lock when no
    // destination has an ambiguous timestamp.
    let mut dirs = HashSet::new();
    let mut needed = false;
    for name in paths {
        if recheck(root, name, &mut dirs)? {
            needed = true;
            break;
        }
    }
    if !needed {
        return run(None);
    }
    let selected = paths.iter().map(Vec::as_slice).collect();
    let private = git_path(git, root, "--absolute-git-dir")?;
    if !private
        .join("index")
        .try_exists()
        .map_err(|e| e.to_string())?
    {
        return run(None);
    }
    super::index::with_copy(&private, staged, |copy| {
        let scan = Scan::read(git, root, copy, Some(&selected))?;
        scan.reset(git, root, copy)?;
        run(Some(copy))
    })
}
