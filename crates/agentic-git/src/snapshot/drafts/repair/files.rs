//! Files in the private journal are never followed through links.
//! Installation uses an exchange for existing files, exclusive creation
//! for absent ones. The displaced inode stays available for rollback.
use super::{hex, Result, CHANGED, IO};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File},
    io::{self, Read, Write},
    path::Path,
};

pub(super) fn exists(path: &Path) -> Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(_) => Ok(true),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(false),
        Err(_) => Err(IO),
    }
}

pub(super) fn directory(path: &Path) -> Result<()> {
    if !fs::symlink_metadata(path).is_ok_and(|m| m.is_dir()) {
        return Err(IO);
    }
    Ok(())
}

pub(super) fn mkdir(path: &Path) -> Result<()> {
    let mut dir = fs::DirBuilder::new();
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        dir.mode(0o700);
    }
    dir.create(path).map_err(|_| IO)
}

pub(super) fn sync_dir(path: &Path) -> Result<()> {
    File::open(path).and_then(|f| f.sync_all()).map_err(|_| IO)
}

fn reader(path: &Path) -> Result<File> {
    if !fs::symlink_metadata(path).is_ok_and(|m| m.is_file()) {
        return Err(IO);
    }
    let mut opts = File::options();
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let file = opts.read(true).open(path).map_err(|_| IO)?;
    if !file.metadata().is_ok_and(|m| m.is_file()) {
        return Err(IO);
    }
    Ok(file)
}

pub(super) fn read(path: &Path, limit: u64) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    reader(path)?
        .take(limit + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| IO)?;
    if bytes.len() as u64 > limit {
        return Err(IO);
    }
    Ok(bytes)
}

pub(super) fn create(path: &Path) -> Result<File> {
    let mut opts = File::options();
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.mode(0o600);
    }
    opts.create_new(true).write(true).open(path).map_err(|_| IO)
}

pub(super) fn write(path: &Path, bytes: &[u8]) -> Result<()> {
    let mut f = create(path)?;
    f.write_all(bytes)
        .and_then(|_| f.sync_all())
        .map_err(|_| IO)
}

pub(super) fn set_mode(path: &Path, mode: u32) -> Result<()> {
    let f = reader(path)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        f.set_permissions(fs::Permissions::from_mode(mode & 0o777))
            .map_err(|_| IO)?;
    }
    #[cfg(not(unix))]
    let _ = mode;
    f.sync_all().map_err(|_| IO)
}

#[derive(Serialize, Deserialize, Debug, Eq, PartialEq, Clone)]
#[serde(deny_unknown_fields)]
pub(super) struct Image {
    pub(super) sha256: String,
    pub(super) mode: u32,
    device: u64,
    inode: u64,
}

impl Image {
    pub(super) fn at(path: &Path) -> Result<Option<Image>> {
        if !exists(path)? {
            return Ok(None);
        }
        Self::from_file(reader(path)?, false).map(Some)
    }

    // The only allowed additional hard link is the live index.lock.
    pub(super) fn guard(path: &Path, lock: &Path) -> Result<Image> {
        let file = reader(path)?;
        if file.metadata().map_err(|_| IO)?.len() != 0 {
            return Err(CHANGED);
        }
        Self::from_file(file, same_file(path, lock))
    }

    fn from_file(mut file: File, linked: bool) -> Result<Image> {
        let meta = file.metadata().map_err(|_| IO)?;
        #[cfg(unix)]
        let (mode, device, inode) = {
            use std::os::unix::fs::MetadataExt;
            let expected_links = if linked { 2 } else { 1 };
            if meta.nlink() != expected_links || meta.mode() & 0o7000 != 0 {
                return Err("unsupported_link_or_mode");
            }
            (meta.mode() & 0o777, meta.dev(), meta.ino())
        };
        #[cfg(not(unix))]
        let (mode, device, inode) = (0, 0, 0);
        let mut hash = Sha256::new();
        let mut left = meta.len();
        let mut buf = [0u8; 32768];
        while left > 0 {
            let len = left.min(buf.len() as u64) as usize;
            file.read_exact(&mut buf[..len]).map_err(|_| CHANGED)?;
            hash.update(&buf[..len]);
            left -= len as u64;
        }
        if file.read(&mut buf[..1]).map_err(|_| IO)? != 0 {
            return Err(CHANGED);
        }
        Ok(Self {
            sha256: hex(&hash.finalize()),
            mode,
            device,
            inode,
        })
    }

    pub(super) fn required(path: &Path) -> Result<Self> {
        Self::at(path)?.ok_or(CHANGED)
    }

    pub(super) fn save(&self, src: &Path, out: &Path) -> Result<()> {
        let mut from = reader(src)?;
        let length = from.metadata().map_err(|_| IO)?.len();
        let mut file = create(out)?;
        if io::copy(&mut Read::by_ref(&mut from).take(length), &mut file).map_err(|_| IO)? != length
        {
            return Err(CHANGED);
        }
        file.sync_all().map_err(|_| IO)?;
        if Image::required(out)?.sha256 != self.sha256 || Image::required(src)? != *self {
            return Err(CHANGED);
        }
        Ok(())
    }
}

pub(super) fn same_file(a: &Path, b: &Path) -> bool {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        if let (Ok(x), Ok(y)) = (fs::symlink_metadata(a), fs::symlink_metadata(b)) {
            return x.is_file() && y.is_file() && x.dev() == y.dev() && x.ino() == y.ino();
        }
    }
    #[cfg(not(unix))]
    let _ = (a, b);
    false
}

#[cfg(any(target_os = "macos", target_os = "linux"))]
mod atomic {
    use super::*;
    use std::ffi::CString;
    use std::os::unix::{
        ffi::OsStrExt,
        fs::OpenOptionsExt,
        io::{AsRawFd, FromRawFd},
    };
    use std::path::Component;

    // Pin each ancestor. A simultaneous directory-to-symlink swap must
    // never redirect an installation through a newly created link.
    fn parent(root: &Path, relative: &Path) -> Result<(File, CString)> {
        let flags = libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC;
        let mut dir = File::options()
            .read(true)
            .custom_flags(flags)
            .open(root)
            .map_err(|_| IO)?;
        let mut parts = relative.components().peekable();
        while let Some(part) = parts.next() {
            let Component::Normal(name) = part else {
                return Err(CHANGED);
            };
            let name = CString::new(name.as_bytes()).map_err(|_| CHANGED)?;
            if parts.peek().is_none() {
                return Ok((dir, name));
            }
            // SAFETY: dir owns a live descriptor, name is NUL-terminated.
            let fd =
                unsafe { libc::openat(dir.as_raw_fd(), name.as_ptr(), libc::O_RDONLY | flags) };
            if fd < 0 {
                return Err(CHANGED);
            }
            // SAFETY: successful openat returned a fresh owned descriptor.
            dir = unsafe { File::from_raw_fd(fd) };
        }
        Err(CHANGED)
    }

    pub(super) fn publish(src: (&Path, &Path), dst: (&Path, &Path), exchange: bool) -> Result<()> {
        let (a, from) = parent(src.0, src.1)?;
        let (b, to) = parent(dst.0, dst.1)?;
        // SAFETY: the directory handles and both strings outlive this syscall.
        // No fallback to an overwriting rename on unsupported filesystems.
        #[cfg(target_os = "macos")]
        let rc = unsafe {
            libc::renameatx_np(
                a.as_raw_fd(),
                from.as_ptr(),
                b.as_raw_fd(),
                to.as_ptr(),
                if exchange {
                    libc::RENAME_SWAP
                } else {
                    libc::RENAME_EXCL
                },
            )
        };
        #[cfg(target_os = "linux")]
        let rc = unsafe {
            libc::syscall(
                libc::SYS_renameat2,
                a.as_raw_fd(),
                from.as_ptr(),
                b.as_raw_fd(),
                to.as_ptr(),
                if exchange {
                    libc::RENAME_EXCHANGE
                } else {
                    libc::RENAME_NOREPLACE
                },
            )
        };
        if rc != 0 {
            return Err("cannot_install");
        }
        a.sync_all().and_then(|_| b.sync_all()).map_err(|_| IO)
    }
}

pub(super) fn publish(src: (&Path, &Path), dst: (&Path, &Path), exchange: bool) -> Result<()> {
    #[cfg(any(target_os = "macos", target_os = "linux"))]
    return atomic::publish(src, dst, exchange);
    #[cfg(not(any(target_os = "macos", target_os = "linux")))]
    {
        let _ = (src, dst, exchange);
        Err("unsupported_platform")
    }
}
