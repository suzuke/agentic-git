//! Opt-in staged content. The second parent keeps the index tree reachable
//! for exactly the same lifetime as the worktree snapshot.
use super::{git_bypass, git_path, now_ident_date, SnapshotRow};
use std::fs::{self, File};
use std::path::{Path, PathBuf};
use std::process::Command;

struct Scratch(PathBuf);

fn lock(private: &Path) -> Result<Scratch, String> {
    let path = private.join("index.lock");
    File::create_new(&path).map_err(|e| format!("index.lock: {e}"))?;
    Ok(Scratch(path))
}

// Saving a baseline only reads the real index. Taking index.lock for that
// read would leave every future Git command blocked if the agent is killed.
// Reject a held lock (including a dangling symlink) or a changed index.
pub(super) fn observe(private: &Path) -> Result<Option<[u8; 32]>, String> {
    observe_chunks(private, None, |_| {})
}

pub(super) fn observe_chunks(
    private: &Path,
    held: Option<&Path>,
    mut inspect: impl FnMut(&[u8]),
) -> Result<Option<[u8; 32]>, String> {
    use sha2::{Digest, Sha256};
    use std::io::{ErrorKind, Read};

    // A repair keeps a hard link to its own lock until post-write
    // verification. Only that exact file may be treated as our lock.
    let unlocked = || match fs::symlink_metadata(private.join("index.lock")) {
        #[cfg(unix)]
        Ok(meta)
            if held.is_some_and(|path| {
                use std::os::unix::fs::MetadataExt;
                meta.is_file()
                    && fs::symlink_metadata(path).is_ok_and(|own| {
                        own.is_file() && own.dev() == meta.dev() && own.ino() == meta.ino()
                    })
            }) =>
        {
            Ok(())
        }
        Err(e) if e.kind() == ErrorKind::NotFound && held.is_none() => Ok(()),
        _ => Err("index.lock present or inaccessible. Wait for Git before retrying."),
    };
    unlocked()?;
    let mut options = File::options();
    options.read(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let mut file = match options.open(private.join("index")) {
        Ok(f) => f,
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(format!("read Git index: {e}")),
    };
    let meta = file.metadata().map_err(|e| e.to_string())?;
    if !meta.is_file() {
        return Err("expected a regular Git index".into());
    }
    let mut digest = Sha256::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        digest.update(meta.dev().to_be_bytes());
        digest.update(meta.ino().to_be_bytes());
    }
    let mut buf = [0; 32 * 1024];
    let mut remaining = meta.len();
    while remaining != 0 {
        let n = remaining.min(buf.len() as u64) as usize;
        file.read_exact(&mut buf[..n])
            .map_err(|e| format!("read Git index: {e}"))?;
        inspect(&buf[..n]);
        digest.update(&buf[..n]);
        remaining -= n as u64;
    }
    unlocked()?;
    Ok(Some(digest.finalize().into()))
}

// Run Git on the locked private copy. A worktree-only restore discards the
// copy, while an explicitly staged restore commits it by atomic rename.
pub(super) fn with_copy(
    private: &Path,
    staged: bool,
    run: impl FnOnce(&Path) -> Result<(), String>,
) -> Result<(), String> {
    let mut lock = lock(private)?;
    let index = private.join("index");
    fs::copy(&index, &lock.0).map_err(|e| e.to_string())?;
    run(&lock.0)?;
    if staged {
        fs::rename(&lock.0, &index).map_err(|e| e.to_string())?;
        lock.0.clear();
    }
    Ok(())
}

impl Drop for Scratch {
    fn drop(&mut self) {
        if !self.0.as_os_str().is_empty() {
            let _ = fs::remove_file(&self.0);
        }
    }
}

fn run(cmd: &mut Command, args: &[&str]) -> Result<Vec<u8>, String> {
    let out = cmd.args(args).output().map_err(|e| e.to_string())?;
    if !out.status.success() {
        return Err(format!(
            "index {} failed: {}",
            args[0],
            String::from_utf8_lossy(&out.stderr)
        ));
    }
    Ok(out.stdout)
}

fn command(git: &str, dir: &Path) -> Command {
    let mut c = git_bypass(git);
    c.arg("-C")
        .arg(dir)
        .args(["-c", "core.fsmonitor=false"])
        .env("GIT_NO_REPLACE_OBJECTS", "1")
        .env("GIT_NO_LAZY_FETCH", "1")
        .env("GIT_OPTIONAL_LOCKS", "0");
    c
}

fn text(cmd: &mut Command, args: &[&str]) -> Result<String, String> {
    String::from_utf8(run(cmd, args)?)
        .map(|s| s.trim().to_owned())
        .map_err(|e| e.to_string())
}

pub(super) fn validate(git: &str, dir: &Path, index: &Path) -> Result<(), String> {
    let cmd = || {
        let mut c = command(git, dir);
        c.env("GIT_INDEX_FILE", index);
        c
    };
    let entries = run(
        &mut cmd(),
        &["ls-files", "-v", "--full-name", "-z", "--", ":/"],
    )?;
    if entries
        .split(|b| *b == 0)
        .any(|p| !p.is_empty() && (!p.starts_with(b"H ") || super::is_management_path(&p[2..])))
    {
        return Err("unsupported index flags, conflict or managed marker".into());
    }
    let changes = |flag: &str| {
        run(
            &mut cmd(),
            &[
                "diff",
                "--cached",
                "--no-ext-diff",
                "--no-textconv",
                "--name-only",
                "-z",
                flag,
                "HEAD",
                "--",
                ":/",
            ],
        )
    };
    if changes("--ita-invisible-in-index")? != changes("--ita-visible-in-index")? {
        return Err("intent-to-add entries cannot be backed up".into());
    }
    Ok(())
}

pub(super) fn subject(id: &str) -> String {
    format!("agentic-index-v1 {id}")
}

pub(super) fn backup(
    git: &str,
    dir: &Path,
    private: &Path,
    head: &str,
    id: &str,
) -> Result<String, String> {
    if std::env::var_os("GIT_INDEX_FILE").is_some() {
        return Err("cannot back up an alternate index".into());
    }
    let path = private.join(format!(
        "agentic-index-{:032x}",
        getrandom::u64().map_err(|e| e.to_string())?
    ));
    let mut copy = File::create_new(&path).map_err(|e| e.to_string())?;
    let tmp = Scratch(path);
    let mut src = File::open(private.join("index")).map_err(|e| e.to_string())?;
    std::io::copy(&mut src, &mut copy).map_err(|e| e.to_string())?;
    drop(copy);
    validate(git, dir, &tmp.0)?;
    let tree = text(
        command(git, dir).env("GIT_INDEX_FILE", &tmp.0),
        &["write-tree"],
    )?;
    let mut cmd = command(git, dir);
    for role in ["AUTHOR", "COMMITTER"] {
        cmd.env(format!("GIT_{role}_NAME"), "agentic-git")
            .env(format!("GIT_{role}_EMAIL"), "agentic-git@localhost")
            .env(format!("GIT_{role}_DATE"), now_ident_date());
    }
    text(
        &mut cmd,
        &["commit-tree", &tree, "-p", head, "-m", &subject(id)],
    )
}

pub(super) fn apply(
    git: &str,
    dir: &Path,
    row: &SnapshotRow,
    preview: bool,
) -> Result<Vec<Vec<u8>>, String> {
    match row.parents.split_whitespace().count() {
        0 | 1 => return Err("snapshot has no index backup".into()),
        2 => {}
        _ => return Err("invalid index backup parent count".into()),
    }
    let oid = &row.oid;
    let id = &row.origin;
    let cmd = || command(git, dir);
    let private = git_path(git, dir, "--absolute-git-dir")?;
    let index = private.join("index");
    let parent = format!("{oid}^2");
    let info = text(&mut cmd(), &["show", "-s", "--format=%P%n%s", &parent])
        .map_err(|_| "snapshot has no index backup".to_string())?;
    let head = text(&mut cmd(), &["rev-parse", "--verify", "HEAD"])?;
    if info != format!("{head}\n{}", subject(id))
        || text(&mut cmd(), &["rev-parse", &format!("{oid}^1")])? != head
    {
        return Err("index backup identity or HEAD mismatch".into());
    }
    let paths = run(
        &mut cmd(),
        &[
            "diff",
            "--no-renames",
            "--name-only",
            "-z",
            &head,
            &parent,
            "--",
        ],
    )?;
    let paths: Vec<_> = paths
        .split(|b| *b == 0)
        .filter(|p| !p.is_empty())
        .map(<[u8]>::to_vec)
        .collect();
    if paths.iter().any(|p| super::is_management_path(p)) {
        return Err("managed marker in backup".into());
    }
    let lock = if preview { None } else { Some(lock(&private)?) };
    validate(git, dir, &index)?;
    if !run(
        &mut cmd(),
        &["diff", "--cached", "--name-only", "-z", &head, "--"],
    )?
    .is_empty()
    {
        return Err("refusing to overwrite staged changes".into());
    }
    if let Some(mut lock) = lock {
        if !paths.is_empty() {
            fs::copy(&index, &lock.0).map_err(|e| e.to_string())?;
            run(
                cmd().env("GIT_INDEX_FILE", &lock.0),
                &["read-tree", "--reset", &parent],
            )?;
            if text(&mut cmd(), &["rev-parse", "--verify", "HEAD"])? != head {
                return Err("HEAD changed during index restore".into());
            }
            fs::rename(&lock.0, &index).map_err(|e| e.to_string())?;
            lock.0.clear();
        }
    }
    Ok(paths)
}
