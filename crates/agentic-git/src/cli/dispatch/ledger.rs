//! A directory is the durable, single-use claim. A process dying during
//! creation may leave it incomplete. Never reclaim it or infer non-execution.
use super::{digest, Result};
use agentic_git_core::integrity_core;
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use std::{
    fs,
    io::{ErrorKind, Read, Write},
    path::{Path, PathBuf},
};

const IO: &str = "dispatch_store_unavailable";
const INVALID: &str = "dispatch_unverified";
const USED: &str = "dispatch_reserved";
const LIMIT: u64 = 32 * 1024;

#[derive(Serialize, Deserialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
pub(super) struct Request {
    pub job: String,
    pub agent: String,
    pub branch: String,
    pub head: String,
    pub tree: String,
    pub after_repair: Option<String>,
    pub handoff_sha256: String,
    pub argv_sha256: String,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct ResultRecord {
    pub request_sha256: String,
    pub child_exit: Option<i32>,
    pub handoff_ok: bool,
    pub exit_code: i32,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct Envelope<T> {
    data: T,
    signature: String,
}

fn payload(name: &str, data: &impl Serialize) -> Result<Vec<u8>> {
    serde_json::to_vec(&("agentic-git/dispatch/v1", name, data)).map_err(|_| INVALID)
}

fn exists(path: &Path) -> Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(_) => Ok(true),
        Err(e) if e.kind() == ErrorKind::NotFound => Ok(false),
        Err(_) => Err(IO),
    }
}

fn directory(path: &Path) -> Result<()> {
    let meta = fs::symlink_metadata(path).map_err(|_| IO)?;
    if !meta.is_dir() {
        return Err(INVALID);
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if meta.mode() & 0o077 != 0 {
            return Err(INVALID);
        }
    }
    Ok(())
}

fn sync(path: &Path) -> Result<()> {
    fs::File::open(path)
        .and_then(|f| f.sync_all())
        .map_err(|_| IO)
}

fn make(path: &Path, exclusive: bool) -> Result<()> {
    let mut builder = fs::DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        builder.mode(0o700);
    }
    match builder.create(path) {
        Ok(()) => (),
        Err(e) if e.kind() == ErrorKind::AlreadyExists => {
            if exclusive {
                return Err(USED);
            }
        }
        Err(_) => return Err(IO),
    }
    directory(path)?;
    sync(path.parent().ok_or(IO)?)
}

fn seal(home: &Path, dir: &Path, name: &str, data: &impl Serialize) -> Result<()> {
    let signature = integrity_core::sign_binding(home, &payload(name, data)?).map_err(|_| IO)?;
    let bytes = serde_json::to_vec(&Envelope { data, signature }).map_err(|_| IO)?;
    if bytes.len() as u64 > LIMIT {
        return Err(IO);
    }
    let mut opts = fs::File::options();
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.mode(0o600);
    }
    let mut file = opts
        .create_new(true)
        .write(true)
        .open(dir.join(name))
        .map_err(|_| IO)?;
    file.write_all(&bytes)
        .and_then(|_| file.sync_all())
        .map_err(|_| IO)?;
    sync(dir)
}

fn read<T: DeserializeOwned + Serialize>(home: &Path, dir: &Path, name: &str) -> Result<T> {
    let path = dir.join(name);
    let meta = fs::symlink_metadata(&path).map_err(|_| INVALID)?;
    if !meta.is_file() || meta.len() > LIMIT {
        return Err(INVALID);
    }
    let mut opts = fs::File::options();
    #[cfg(unix)]
    {
        use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
        if meta.nlink() != 1 || meta.mode() & 0o077 != 0 {
            return Err(INVALID);
        }
        opts.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let f = opts.read(true).open(path).map_err(|_| INVALID)?;
    if !f.metadata().is_ok_and(|m| m.is_file()) {
        return Err(INVALID);
    }
    let mut bytes = Vec::new();
    f.take(LIMIT + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| INVALID)?;
    if bytes.len() as u64 != meta.len() {
        return Err(INVALID);
    }
    let record: Envelope<T> = serde_json::from_slice(&bytes).map_err(|_| INVALID)?;
    integrity_core::verify(home, &payload(name, &record.data)?, &record.signature)
        .map_err(|_| INVALID)?;
    Ok(record.data)
}

const INTENT: &str = "request.json";
const RESULT: &str = "result.json";

fn location(home: &Path, job: &str) -> PathBuf {
    home.join("dispatch").join(digest(job.as_bytes()))
}

pub(super) fn available(home: &Path, job: &str) -> Result<()> {
    let dir = location(home, job);
    let parent = dir.parent().ok_or(IO)?;
    if exists(parent)? {
        directory(parent)?;
        if exists(&dir)? {
            return Err(USED);
        }
    }
    Ok(())
}

pub(super) fn lookup(home: &Path, job: &str) -> Result<(Request, Option<ResultRecord>)> {
    let dir = location(home, job);
    let parent = dir.parent().ok_or(IO)?;
    if !exists(parent)? {
        return Err("dispatch_unknown");
    }
    directory(parent)?;
    if !exists(&dir)? {
        return Err("dispatch_unknown");
    }
    directory(&dir)?;
    let request: Request = read(home, &dir, INTENT)?;
    if request.job != job {
        return Err(INVALID);
    }
    let result = if exists(&dir.join(RESULT))? {
        let entry: ResultRecord = read(home, &dir, RESULT)?;
        if entry.request_sha256 != request.id()? {
            return Err(INVALID);
        }
        Some(entry)
    } else {
        None
    };
    Ok((request, result))
}

impl Request {
    pub(super) fn id(&self) -> Result<String> {
        Ok(digest(&payload(INTENT, self)?))
    }

    pub(super) fn reserve(&self, home: &Path) -> Result<()> {
        let dir = location(home, &self.job);
        make(dir.parent().ok_or(IO)?, false)?;
        make(&dir, true)?;
        seal(home, &dir, INTENT, self)?;
        self.confirm(home)
    }

    pub(super) fn confirm(&self, home: &Path) -> Result<()> {
        let (record, result) = lookup(home, &self.job)?;
        if record != *self || result.is_some() {
            return Err(INVALID);
        }
        Ok(())
    }

    pub(super) fn finish(
        &self,
        home: &Path,
        child_exit: Option<i32>,
        handoff_ok: bool,
        exit_code: i32,
    ) -> Result<()> {
        self.confirm(home)?;
        let result = ResultRecord {
            request_sha256: self.id()?,
            child_exit,
            handoff_ok,
            exit_code,
        };
        seal(home, &location(home, &self.job), RESULT, &result)?;
        let (req, stored) = lookup(home, &self.job)?;
        if req != *self || stored.is_none() {
            return Err(INVALID);
        }
        Ok(())
    }
}
