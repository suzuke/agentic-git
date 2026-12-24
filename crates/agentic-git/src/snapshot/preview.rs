//! Render restore plans and completed writes without re-reading movable refs.
use super::{RestoreMode, RestoreOutcome};
use serde_json::{json, Value};

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum Preview {
    Text,
    Json,
}

// Git paths need not be UTF-8. Distinguish invalid bytes from a real filename
// containing the replacement character, without escaping ordinary paths.
pub(super) fn path_value(bytes: &[u8]) -> Value {
    match std::str::from_utf8(bytes) {
        Ok(path) => json!(path),
        Err(_) => {
            use std::fmt::Write;
            let mut hex = String::with_capacity(bytes.len() * 2);
            for b in bytes {
                write!(hex, "{b:02x}").expect("writing to String");
            }
            json!({ "bytes_hex": hex })
        }
    }
}

impl RestoreOutcome {
    pub(crate) fn json(&self, dry_run: bool) -> Value {
        let mode = match self.mode {
            RestoreMode::Worktree => "worktree",
            RestoreMode::Staged => "staged",
            RestoreMode::IndexOnly => "index-only",
        };
        let paths: Vec<_> = self.paths.iter().map(|p| path_value(p)).collect();
        let mut value = json!({
            "dry_run": dry_run,
            "ref": self.row.refname,
            "oid": self.row.oid,
            "repo": path_value(self.repo.as_os_str().as_encoded_bytes()),
            "mode": mode,
            "path_count": paths.len(),
            "paths": paths,
        });
        if let Some(id) = &self.plan_id {
            value["plan_id"] = json!(id);
        }
        if !dry_run {
            value["already_current"] = json!(self.paths.is_empty());
            value["pre_restore"] = self.pre_restore.as_ref().map_or(
                Value::Null,
                |saved| json!({"ref": saved.refname, "oid": saved.oid}),
            );
        }
        value
    }

    pub(crate) fn print_preview(&self) {
        if self.mode == RestoreMode::IndexOnly {
            println!("Preview index only ({} paths)", self.paths.len());
        } else {
            println!(
                "Preview {} ({}) -> {} ({} paths)",
                self.row.refname,
                self.row.oid,
                self.repo.display(),
                self.paths.len()
            );
        }
        for path in &self.paths {
            println!("  {:?}", String::from_utf8_lossy(path));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paths_are_lossless_even_if_they_have_identical_lossy_display() {
        assert_eq!(path_value("a/�".as_bytes()), json!("a/�"));
        assert_eq!(path_value(b"a/\xff"), json!({"bytes_hex":"612fff"}));
        assert_eq!(path_value(b"a/\xfe"), json!({"bytes_hex":"612ffe"}));
        assert_eq!(path_value(b"\t\n\x01"), json!("\t\n\u{1}"));
    }
}
