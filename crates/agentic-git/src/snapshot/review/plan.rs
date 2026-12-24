//! An optimistic, stateless check between two JSON invocations. The digest
//! conveys no authority. Both calls must independently pass restore's checks.
use super::{as_path, object_reader, stamps, RestoreError, RestoreOutcome, Stamp};
use crate::snapshot::RestoreMode;
use sha2::{Digest, Sha256};
use std::fmt::Write;
use std::fs;
use std::io::{self, Read};
use std::path::Path;
use std::time::UNIX_EPOCH;

// Length-prefix variable fields, including raw Git filenames and link targets.
fn field(hash: &mut Sha256, value: &[u8]) {
    hash.update((value.len() as u64).to_be_bytes());
    hash.update(value);
}

fn destination(hash: &mut Sha256, path: &Path, stamp: &Stamp) -> io::Result<()> {
    let nanos = match stamp.modified.duration_since(UNIX_EPOCH) {
        Ok(delta) => delta.as_nanos() as i128,
        Err(e) => -(e.duration().as_nanos() as i128),
    };
    hash.update(nanos.to_be_bytes());
    #[cfg(unix)]
    {
        let (dev, ino, mode, sec, nsec) = stamp.identity;
        hash.update(dev.to_be_bytes());
        hash.update(ino.to_be_bytes());
        hash.update(mode.to_be_bytes());
        hash.update(sec.to_be_bytes());
        hash.update(nsec.to_be_bytes());
    }
    if stamp.kind.is_symlink() {
        hash.update(b"link");
        field(hash, fs::read_link(path)?.as_os_str().as_encoded_bytes());
    } else if stamp.kind.is_file() {
        hash.update(b"file");
        let mut options = fs::File::options();
        #[cfg(unix)]
        {
            use std::os::unix::fs::OpenOptionsExt;
            options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
        }
        let mut file = options.read(true).open(path)?;
        if !file.metadata()?.is_file() {
            return Err(io::Error::other("expected a regular file"));
        }
        // Include bytes even on filesystems with coarse timestamps. Bound
        // the read to the observed length if a writer continues appending.
        hash.update(stamp.bytes.to_be_bytes());
        let mut left = stamp.bytes;
        let mut buf = [0; 32 * 1024];
        while left > 0 {
            let n = left.min(buf.len() as u64) as usize;
            file.read_exact(&mut buf[..n])?;
            hash.update(&buf[..n]);
            left -= n as u64;
        }
    } else {
        return Err(io::Error::other("unsupported restore destination"));
    }
    Ok(())
}

pub(in crate::snapshot) fn plan_id(
    git: &str,
    plan: &RestoreOutcome,
) -> Result<String, RestoreError> {
    let mut hash = Sha256::new();
    hash.update(b"agentic-git/restore-plan/v1\0");
    field(&mut hash, plan.repo.as_os_str().as_encoded_bytes());
    field(&mut hash, plan.row.origin.as_bytes());
    field(&mut hash, plan.row.refname.as_bytes());
    field(&mut hash, plan.row.oid.as_bytes());
    hash.update([match plan.mode {
        RestoreMode::Worktree => 1,
        RestoreMode::Staged => 2,
        RestoreMode::IndexOnly => 3,
    }]);

    let read = |args: &[&str], optional: bool| {
        let out = object_reader(git, true)
            .arg("-C")
            .arg(&plan.repo)
            .env("GIT_OPTIONAL_LOCKS", "0")
            .args(args)
            .output()
            .map_err(|e| RestoreError::Git(e.to_string()))?;
        let absent = optional && out.status.code() == Some(1) && out.stdout.is_empty();
        if !(out.status.success() || absent) || !out.stderr.is_empty() {
            return Err(RestoreError::Git(format!(
                "cannot read {} for restore plan",
                args[0]
            )));
        }
        Ok(out.stdout)
    };
    // Unborn branches have a name only. Detached checkouts have a commit
    // only. Neither query should interpret a file named HEAD as a revision.
    let head = read(&["rev-parse", "--verify", "--quiet", "HEAD"], true)?;
    let branch = read(&["symbolic-ref", "-q", "HEAD"], true)?;
    if head.is_empty() && branch.is_empty() {
        return Err(RestoreError::Git(
            "cannot identify HEAD for restore plan".into(),
        ));
    }
    field(&mut hash, &head);
    field(&mut hash, &branch);
    if plan.mode != RestoreMode::Worktree {
        // Include logical entries, ignoring stat-cache refreshes by git status.
        field(
            &mut hash,
            &read(&["ls-files", "--stage", "-v", "--full-name", "-z"], false)?,
        );
    }
    let before = stamps(plan)?;
    for (name, stamp) in plan.paths.iter().zip(&before) {
        field(&mut hash, name);
        hash.update([u8::from(stamp.is_some())]);
        if let Some(stamp) = stamp {
            let path = as_path(name).map_err(RestoreError::Git)?;
            destination(&mut hash, &plan.repo.join(path), stamp)
                .map_err(|e| RestoreError::Git(format!("inspect {path:?}: {e}")))?;
        }
    }
    if before != stamps(plan)? {
        return Err(RestoreError::PlanChanged);
    }
    let mut id = String::with_capacity(64);
    for byte in hash.finalize() {
        write!(id, "{byte:02x}").expect("writing to String cannot fail");
    }
    Ok(id)
}
