//! Check only the paths the selected restore would change. Git can otherwise
//! remove a directory or an ignored file absent from the undo snapshot.
use super::{git_bypass, index_entries, run_with_input};
use std::collections::BTreeSet;
use std::fs;
use std::path::{Component, Path};

pub(super) fn as_path(bytes: &[u8]) -> Result<&Path, String> {
    #[cfg(unix)]
    {
        use std::os::unix::ffi::OsStrExt;
        Ok(Path::new(std::ffi::OsStr::from_bytes(bytes)))
    }
    #[cfg(not(unix))]
    {
        Ok(Path::new(
            std::str::from_utf8(bytes).map_err(|e| e.to_string())?,
        ))
    }
}

// Inspect ancestors in order without following a symlink outside this checkout.
pub(super) fn occupied(dir: &Path, name: &[u8]) -> Result<bool, String> {
    let relative = as_path(name)?;
    let mut path = dir.to_owned();
    let mut parts = relative.components().peekable();
    while let Some(part) = parts.next() {
        let Component::Normal(component) = part else {
            return Err(format!("invalid snapshot path {relative:?}"));
        };
        if component.eq_ignore_ascii_case(".git")
            || (path == dir && component.eq_ignore_ascii_case(".agend-managed"))
        {
            return Err(format!("reserved snapshot path {relative:?}"));
        }
        path.push(component);
        let meta = match fs::symlink_metadata(&path) {
            Ok(meta) => meta,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(false),
            Err(e) => return Err(format!("inspect {relative:?}: {e}")),
        };
        if parts.peek().is_some() {
            if !meta.is_dir() {
                return Err(format!(
                    "non-directory ancestor blocks restore of {relative:?}"
                ));
            }
            // The parent may have become a separate repository since the
            // snapshot. Its files are outside the outer undo snapshot.
            match fs::symlink_metadata(path.join(".git")) {
                Ok(_) => return Err(format!("nested repository blocks restore of {relative:?}")),
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
                Err(e) => return Err(format!("inspect {relative:?}: {e}")),
            }
        } else if meta.is_dir() {
            return Err(format!(
                "refusing to replace directory {relative:?} with a file"
            ));
        } else if !meta.is_file() && !meta.is_symlink() {
            return Err(format!("refusing to replace special file {relative:?}"));
        }
    }
    Ok(true)
}

pub(super) fn first_ignored(git: &str, dir: &Path, input: &[u8]) -> Result<Option<String>, String> {
    if input.is_empty() {
        return Ok(None);
    }
    // Respect the real index. A tracked file can match an ignore rule and
    // still be captured. Prefixes in input make leading ':' literal.
    const NO_MONITOR: &str = "core.fsmonitor=false";
    let args = ["-c", NO_MONITOR, "check-ignore", "-z", "--stdin"];
    let mut cmd = git_bypass(git);
    cmd.arg("-C").arg(dir);
    cmd.env("GIT_OPTIONAL_LOCKS", "0").args(args);
    let out = run_with_input(&mut cmd, input, "check-ignore")?;
    match out.status.code() {
        Some(1) => Ok(None),
        Some(0) => {
            let name = out.stdout.split(|b| *b == 0).next().unwrap_or_default();
            Ok(Some(String::from_utf8_lossy(name).into_owned()))
        }
        _ => Err(format!(
            "check-ignore failed: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        )),
    }
}

// A file may occupy an ancestor of a staged path or vice versa. Checking
// exact names alone would miss a file/directory transition in the index.
fn overlaps(changed: &BTreeSet<&[u8]>, staged: &[u8]) -> bool {
    if changed.contains(staged)
        || staged
            .iter()
            .enumerate()
            .any(|(i, b)| *b == b'/' && changed.contains(&staged[..i]))
    {
        return true;
    }
    let mut prefix = staged.to_vec();
    prefix.push(b'/');
    changed
        .range(prefix.as_slice()..)
        .next()
        .is_some_and(|p| p.starts_with(&prefix))
}

fn check_staged(git: &str, dir: &Path, changed: &BTreeSet<&[u8]>) -> Result<(), String> {
    let out = git_bypass(git)
        .arg("-C")
        .arg(dir)
        .env("GIT_OPTIONAL_LOCKS", "0")
        .env("GIT_NO_REPLACE_OBJECTS", "1")
        .args([
            "diff",
            "--cached",
            "--name-only",
            "--no-renames",
            "--ita-visible-in-index",
            "--ignore-submodules=none",
            "-z",
            "--",
        ])
        .output()
        .map_err(|e| e.to_string())?;
    if !out.status.success() {
        return Err(format!(
            "check staged changes: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        ));
    }
    for name in out.stdout.split(|b| *b == 0).filter(|p| !p.is_empty()) {
        if overlaps(changed, name) {
            return Err(format!(
                "refusing to overwrite staged changes at {:?}; omit --staged to keep the index",
                String::from_utf8_lossy(name)
            ));
        }
    }
    Ok(())
}

// Return whether a worktree-only comparison needs to account for files
// that exist on disk but are absent from the real index.
pub(super) fn check(
    git: &str,
    dir: &Path,
    paths: &[Vec<u8>],
    staged: bool,
) -> Result<bool, String> {
    if paths.is_empty() {
        return Ok(false);
    }
    let mut input = Vec::new();
    let mut untracked = BTreeSet::new();
    for name in paths {
        if occupied(dir, name)? {
            if !staged {
                untracked.insert(name.as_slice());
            }
            input.extend_from_slice(b"./");
            input.extend_from_slice(name);
            input.push(0);
        }
    }
    if let Some(name) = first_ignored(git, dir, &input)? {
        return Err(format!(
            "refusing to overwrite ignored path {name:?}; move it aside before retrying"
        ));
    }
    let changed: BTreeSet<_> = paths.iter().map(Vec::as_slice).collect();
    let entries = index_entries(git, dir)?;
    for entry in entries.split(|b| *b == 0).filter(|e| !e.is_empty()) {
        let name = entry.get(2..).ok_or("invalid index entry")?;
        if entry.starts_with(b"H ") {
            untracked.remove(name);
        } else if overlaps(&changed, name) {
            return Err(format!(
                "refusing to overwrite a flagged or unmerged path {:?}",
                String::from_utf8_lossy(name)
            ));
        }
    }
    if staged {
        check_staged(git, dir, &changed)?;
    }
    Ok(!untracked.is_empty())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn staged_file_directory_overlap_requires_whole_component() {
        let paths = BTreeSet::from([b"a/b".as_slice(), b"notes.txt".as_slice()]);
        for path in [b"a".as_slice(), b"a/b", b"a/b/c", b"notes.txt/sub"] {
            assert!(overlaps(&paths, path));
        }
        for path in [b"a/bb".as_slice(), b"a/c", b"notes", b"notes.txt2"] {
            assert!(!overlaps(&paths, path));
        }
    }
}
