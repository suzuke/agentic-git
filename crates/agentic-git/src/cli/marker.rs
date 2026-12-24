//! The root marker belongs to a session. Never truncate an existing file or
//! follow a link to create it, even if a checkout hook ran after preflight.
use super::git_bypass_cmd;
use agentic_git_core::{binding, integrity_core};
use std::fs;
use std::io::{ErrorKind, Write};
use std::path::Path;

const MARKER: &str = ".agend-managed";

pub(super) fn create(path: &Path, data: &[u8]) -> std::io::Result<()> {
    fs::File::create_new(path)?.write_all(data)
}

fn read_regular(path: &Path) -> Result<Option<Vec<u8>>, String> {
    match fs::symlink_metadata(path) {
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(None),
        Ok(m) if m.is_file() => fs::read(path)
            .map(Some)
            .map_err(|e| format!("cannot read {} ({e})", path.display())),
        Ok(_) => Err(format!("expected a regular file at {}", path.display())),
        Err(e) => Err(format!("cannot inspect {} ({e})", path.display())),
    }
}

pub(super) fn signed_binding(
    home: &Path,
    agent: &str,
) -> Result<Option<binding::BindingV1>, String> {
    let dir = home.join("runtime").join(agent);
    let doc = read_regular(&dir.join("binding.json"))?;
    let tag = read_regular(&dir.join("binding.json.sig"))?;
    let (bytes, tag) = match (doc, tag) {
        (None, None) => return Ok(None),
        (Some(doc), Some(tag)) => (doc, tag),
        _ => return Err(format!("incomplete binding at {}", dir.display())),
    };
    let invalid = || format!("cannot verify signed binding at {}", dir.display());
    let tag = std::str::from_utf8(&tag).map_err(|_| invalid())?;
    integrity_core::verify(home, &bytes, tag).map_err(|_| invalid())?;
    let json = std::str::from_utf8(&bytes).map_err(|_| invalid())?;
    let doc = binding::decode(json).map_err(|_| invalid())?;
    if doc.agent.as_deref() != Some(agent)
        || doc.task_id.as_deref().is_none_or(str::is_empty)
        || doc
            .issued_at
            .as_deref()
            .is_none_or(|s| s.is_empty() || s.contains(['\r', '\n']))
    {
        return Err(invalid());
    }
    Ok(Some(doc))
}

/// Check the top-level entries, including directories, even in a sparse
/// checkout. Keep the original --base for Git's upstream tracking behavior.
pub(super) fn check_tree(git: &str, repo: &Path, base: &str) -> Result<(), String> {
    if base.starts_with('-') || base.is_empty() {
        return Err("invalid --base, specify a commit or ref".into());
    }
    let out = git_bypass_cmd(git)
        .args(["ls-tree", "-z", "--name-only", "--full-tree", base, "--"])
        .current_dir(repo)
        .output()
        .map_err(|e| e.to_string())?;
    if !out.status.success() {
        return Err(format!("cannot read the tree for {base:?}"));
    }
    if out
        .stdout
        .split(|&b| b == 0)
        .any(|p| p.eq_ignore_ascii_case(MARKER.as_bytes()))
    {
        return Err(format!(
            "{base:?} already tracks the reserved root path {MARKER}"
        ));
    }
    Ok(())
}

pub(super) enum Mode {
    Create,
    Reuse,
    Inspect,
}

/// Recheck the actual checkout after creation, or after verifying the signed
/// binding on reuse. A missing marker can be reconstructed from that binding.
/// Existing user data, staged changes and mismatched markers are never replaced.
pub(super) fn ensure(
    git: &str,
    wt: &Path,
    branch: &str,
    agent: &str,
    issued_at: &str,
    mode: Mode,
) -> Result<(), String> {
    if !fs::symlink_metadata(wt).is_ok_and(|m| m.is_dir())
        || !fs::symlink_metadata(wt.join(".git")).is_ok_and(|m| m.is_file())
    {
        return Err("expected a linked worktree with its own Git file".into());
    }
    let actual = git_bypass_cmd(git)
        .args(["symbolic-ref", "--quiet", "HEAD"])
        .current_dir(wt)
        .output()
        .map_err(|e| e.to_string())?;
    if !actual.status.success() || actual.stdout != format!("refs/heads/{branch}\n").as_bytes() {
        return Err(format!("worktree is not on the expected branch {branch:?}"));
    }
    check_tree(git, wt, "HEAD")?;
    // Triage validates every index entry after excluding split indexes.
    // Even ls-files can update the shared index's modification time.
    if !matches!(mode, Mode::Inspect) {
        let staged = git_bypass_cmd(git)
            .env("GIT_OPTIONAL_LOCKS", "0")
            .args([
                "ls-files",
                "-z",
                "--cached",
                "--",
                ":(top,icase,literal).agend-managed",
            ])
            .current_dir(wt)
            .output()
            .map_err(|e| e.to_string())?;
        if !staged.status.success() || !staged.stdout.is_empty() {
            return Err(format!("expected {MARKER} to be absent from the index"));
        }
    }
    let expected = format!("agent={agent}\nleased_at={issued_at}\n");
    let path = wt.join(MARKER);
    if !matches!(mode, Mode::Create) {
        if let Some(current) = read_regular(&path)? {
            return if current == expected.as_bytes() {
                Ok(())
            } else {
                Err(format!(
                    "{MARKER} does not match the signed session binding"
                ))
            };
        }
    }
    if matches!(mode, Mode::Inspect) {
        return Err(format!("missing {MARKER}"));
    }
    create(&path, expected.as_bytes())
        .map_err(|e| format!("cannot create {} ({e})", path.display()))?;
    if matches!(mode, Mode::Reuse) {
        eprintln!("agentic-git: restored missing {MARKER} from the signed session binding");
    }
    Ok(())
}
