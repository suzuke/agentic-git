//! Read a live draft without staging it, creating a blob, or running a
//! clean filter. Only compare raw files whose Git representation we know.
use super::{git::LINE_DIFF, patch, Entry, Repo};
use crate::snapshot::{destination, run_with_input};
use sha2::Digest;
use std::{fs, io::Read, path::Path};

fn digest<D: Digest>(len: u64, mut data: impl Read) -> Result<String, String> {
    let mut hash = D::new();
    hash.update(format!("blob {len}\0"));
    let mut left = len;
    let mut buf = [0u8; 32768];
    while left > 0 {
        let n = left.min(buf.len() as u64) as usize;
        data.read_exact(&mut buf[..n])
            .map_err(|_| "cannot read draft")?;
        hash.update(&buf[..n]);
        left -= n as u64;
    }
    if data.read(&mut buf[..1]).map_err(|_| "cannot read draft")? != 0 {
        return Err("draft grew during inspection".into());
    }
    use std::fmt::Write;
    let mut hex = String::with_capacity(2 * <D as Digest>::output_size());
    for byte in hash.finalize() {
        write!(&mut hex, "{byte:02x}").expect("writing to a string");
    }
    Ok(hex)
}

fn blob_id(width: usize, len: u64, reader: impl Read) -> Result<String, String> {
    match width {
        40 => digest::<sha1::Sha1>(len, reader),
        64 => digest::<sha2::Sha256>(len, reader),
        _ => Err("unknown object format".into()),
    }
}

pub(super) fn working_entry(root: &Path, name: &[u8], width: usize) -> Result<Entry, String> {
    if !destination::occupied(root, name)? {
        return Ok(Entry {
            mode: "000000".into(),
            oid: "0".repeat(width),
        });
    }
    let path = root.join(destination::as_path(name)?);
    let meta = fs::symlink_metadata(&path).map_err(|_| "cannot inspect draft")?;
    if meta.file_type().is_symlink() {
        let link = fs::read_link(&path).map_err(|_| "cannot read link")?;
        let data = link.as_os_str().as_encoded_bytes();
        return Ok(Entry {
            mode: "120000".into(),
            oid: blob_id(width, data.len() as u64, data)?,
        });
    }
    let mut options = fs::File::options();
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        options.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    let file = options
        .read(true)
        .open(&path)
        .map_err(|_| "cannot open draft")?;
    let meta = file.metadata().map_err(|_| "cannot inspect open draft")?;
    if !meta.is_file() {
        return Err("not a regular draft".into());
    }
    #[cfg(unix)]
    let executable = {
        use std::os::unix::fs::PermissionsExt;
        meta.permissions().mode() & 0o100 != 0
    };
    #[cfg(not(unix))]
    let executable = false;
    let mode = if executable { "100755" } else { "100644" };
    Ok(Entry {
        mode: mode.into(),
        oid: blob_id(width, meta.len(), file)?,
    })
}

fn verify_response(reader: &mut impl std::io::BufRead, id: &str) -> Result<(), String> {
    const BAD: &str = "invalid draft source";
    let mut header = String::new();
    reader.read_line(&mut header).map_err(|_| BAD)?;
    let size = header
        .strip_prefix(id)
        .and_then(|v| v.strip_prefix(" blob "))
        .and_then(|v| v.strip_suffix('\n'))
        .and_then(|v| v.parse::<u64>().ok())
        .ok_or(BAD)?;
    if blob_id(id.len(), size, reader.by_ref().take(size))? != id {
        return Err(BAD.into());
    }
    let mut end = [0u8; 1];
    reader.read_exact(&mut end).map_err(|_| BAD)?;
    (end[0] == b'\n').then_some(()).ok_or_else(|| BAD.into())
}

impl Entry {
    pub(super) fn with_content(&self, content: &[u8]) -> Result<Self, String> {
        Ok(Self {
            mode: self.mode.clone(),
            oid: blob_id(self.oid.len(), content.len() as u64, content)?,
        })
    }
}

impl Repo<'_> {
    pub(super) fn file_mode(&self) -> Result<bool, String> {
        let out = self
            .command()
            .args(["config", "--bool", "--get", "core.filemode"])
            .output()
            .map_err(|_| "cannot read file mode policy")?;
        match (out.status.code(), out.stdout.as_slice()) {
            (Some(0), b"true\n") | (Some(1), b"") => Ok(true),
            (Some(0), b"false\n") => Ok(false),
            _ => Err("unknown file mode policy".into()),
        }
    }

    pub(super) fn blob(&self, entry: &Entry) -> Result<Vec<u8>, String> {
        let out = self
            .command()
            .args(["cat-file", "blob", &entry.oid])
            .output()
            .map_err(|_| "cannot read blob")?;
        if !out.status.success() || entry.with_content(&out.stdout)? != *entry {
            return Err("missing or inconsistent draft object".into());
        }
        Ok(out.stdout)
    }

    // The usual session check can hash into a temporary index. A diagnostic
    // must also leave the object database unchanged, even for a novel edit.
    pub(super) fn live_edits(
        &self,
        base: &Entry,
        now: &Entry,
        name: &[u8],
    ) -> Result<Option<Vec<patch::Edit>>, String> {
        if base == now {
            return Ok(Some(vec![]));
        }
        if !base.regular() || base.mode != now.mode {
            return Ok(None);
        }
        let original = self.blob(base)?;
        let mut cmd = self.command();
        cmd.args(["diff", "--no-index"])
            .args(LINE_DIFF)
            .args(["--", "-"])
            .arg(Path::new(".").join(destination::as_path(name)?));
        let out = run_with_input(&mut cmd, &original, "compare live draft")?;
        if out.status.code() != Some(1) || !out.stderr.is_empty() {
            return Err("cannot compare live draft".into());
        }
        let Some(edits) = patch::parse(&out.stdout) else {
            return Ok(None);
        };
        let bytes = patch::project(&original, &edits, &[]).ok_or("invalid live draft diff")?;
        if base.with_content(&bytes)? != *now {
            return Err("live draft changed during inspection".into());
        }
        Ok(Some(edits))
    }

    pub(super) fn check_sources<'a>(
        &self,
        versions: impl Iterator<Item = &'a Entry>,
    ) -> Result<(), String> {
        let mut ids = std::collections::BTreeSet::new();
        for entry in versions {
            match entry.mode.as_str() {
                "000000" => continue,
                "100644" | "100755" | "120000" => {
                    ids.insert(entry.oid.as_str());
                }
                _ => return Err("unsupported draft type".into()),
            }
        }
        // A tree entry or `--batch-check` can name a corrupt object. Read
        // and hash every unique protected version. One request at a time
        // keeps memory bounded and avoids filling either side of the pipe.
        use std::io::{BufReader, Write};
        use std::process::Stdio;
        let mut child = self
            .command()
            .args(["cat-file", "--batch"])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|_| "cannot check draft sources")?;
        let result = (|| {
            let mut input = child.stdin.take().expect("piped");
            let mut output = BufReader::new(child.stdout.take().expect("piped"));
            for id in ids {
                writeln!(input, "{id}").map_err(|_| "cannot request draft version")?;
                verify_response(&mut output, id)?;
            }
            Ok::<_, String>(())
        })();
        let status = child
            .wait()
            .map_err(|_| "cannot finish checking draft sources")?;
        if !status.success() {
            return Err("unavailable draft source".into());
        }
        result
    }

    pub(super) fn check_draft_paths(&self, input: &[u8]) -> Result<(), &'static str> {
        if input.is_empty() {
            return Ok(());
        }
        let mut cmd = self.command();
        cmd.args([
            "check-attr",
            "-z",
            "--stdin",
            "filter",
            "working-tree-encoding",
            "ident",
        ]);
        let out = run_with_input(&mut cmd, input, "inspect attributes")
            .map_err(|_| "unsupported_attributes")?;
        if !out.status.success() || !out.stdout.ends_with(&[0]) {
            return Err("unsupported_attributes");
        }
        let fields: Vec<_> = out.stdout[..out.stdout.len() - 1]
            .split(|&b| b == 0)
            .collect();
        if fields.len() != input.iter().filter(|&&b| b == 0).count() * 9
            || fields
                .as_chunks::<3>()
                .0
                .iter()
                .any(|parts| !matches!(parts[2], b"unspecified" | b"unset"))
        {
            return Err("unsupported_attributes");
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn verify_whole_objects_in_a_framed_stream() {
        for width in [40, 64] {
            let data = vec![0u8; 65_539];
            let id = blob_id(width, data.len() as u64, &data[..]).unwrap();
            let empty = blob_id(width, 0, &b""[..]).unwrap();
            let mut wire = format!("{id} blob {}\n", data.len()).into_bytes();
            wire.extend_from_slice(&data);
            wire.extend_from_slice(format!("\n{empty} blob 0\n\n").as_bytes());
            let mut stream = &wire[..];
            verify_response(&mut stream, &id).unwrap();
            verify_response(&mut stream, &empty).unwrap();
            assert!(stream.is_empty());
            wire[width + 100] ^= 1;
            assert!(verify_response(&mut &wire[..], &id).is_err());
            for bad in [
                format!("{id} missing\n"),
                format!("{empty} tree 0\n\n"),
                format!("{empty} blob 0\n"),
                format!("{empty} blob 0\n!"),
                format!("{empty} blob 8\na"),
                format!("{id} blob 0\n\n"),
            ] {
                assert!(verify_response(&mut bad.as_bytes(), &empty).is_err());
            }
        }
    }
}
