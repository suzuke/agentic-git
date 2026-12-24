//! Compare trees and Git's actual candidate index. Never write to the real index.
use super::patch;
use crate::snapshot::{destination, git_path, object_reader, run_pathspec_stdin, scratch};
use std::collections::{BTreeMap, BTreeSet};
use std::path::Path;
use std::process::Command;

#[derive(Clone, Debug, PartialEq, Eq, serde::Serialize)]
pub(super) struct Entry {
    pub(super) mode: String,
    pub(super) oid: String,
}

impl Entry {
    pub(super) fn regular(&self) -> bool {
        matches!(self.mode.as_str(), "100644" | "100755")
    }
}

pub(super) struct Change {
    pub(super) base: Entry,
    pub(super) now: Entry,
}

pub(super) type Changes = BTreeMap<Vec<u8>, Change>;

pub(super) fn oid(s: &str) -> bool {
    matches!(s.len(), 40 | 64) && s.bytes().all(|b| b.is_ascii_hexdigit())
}

fn entries(raw: &[u8]) -> Result<Changes, String> {
    const ERROR: &str = "cannot read draft changes";
    let mut changes = Changes::new();
    let mut fields = raw.split(|b| *b == 0);
    loop {
        let meta = fields.next().ok_or(ERROR)?;
        if meta.is_empty() && fields.next().is_none() {
            return Ok(changes);
        }
        let name = fields.next().filter(|p| !p.is_empty()).ok_or(ERROR)?;
        let header = std::str::from_utf8(meta)
            .map_err(|_| ERROR)?
            .strip_prefix(':')
            .ok_or(ERROR)?;
        let parts: Vec<_> = header.split(' ').collect();
        let [before, after, a, b, kind] = parts.as_slice() else {
            return Err(ERROR.into());
        };
        if !matches!(*kind, "A" | "M" | "D" | "T") || !oid(a) || !oid(b) {
            return Err("unmerged or invalid draft changes".into());
        }
        let item = Change {
            base: Entry {
                mode: (*before).into(),
                oid: (*a).into(),
            },
            now: Entry {
                mode: (*after).into(),
                oid: (*b).into(),
            },
        };
        if changes.insert(name.to_vec(), item).is_some() {
            return Err(ERROR.into());
        }
    }
}

pub(super) struct Repo<'a> {
    pub(super) git: &'a str,
    pub(super) root: &'a Path,
}

fn output(cmd: &mut Command, what: &str) -> Result<Vec<u8>, String> {
    let result = cmd
        .output()
        .map_err(|e| format!("draft check {what}: {e}"))?;
    if result.status.success() {
        Ok(result.stdout)
    } else {
        Err(format!("draft check failed during {what}"))
    }
}

pub(super) const LINE_DIFF: &[&str] = &[
    "--no-ext-diff",
    "--no-textconv",
    "--no-color",
    "--diff-algorithm=myers",
    "--no-indent-heuristic",
    "--inter-hunk-context=0",
    "--unified=0",
];

impl Repo<'_> {
    pub(super) fn command(&self) -> Command {
        let mut cmd = object_reader(self.git, true);
        cmd.current_dir(self.root)
            .args(["-c", "core.fsmonitor=false"])
            .env("GIT_NO_LAZY_FETCH", "1")
            .env("GIT_OPTIONAL_LOCKS", "0")
            .env("LC_ALL", "C");
        cmd
    }

    pub(super) fn text(&self, args: &[&str]) -> Result<String, String> {
        let data = output(self.command().args(args), args[0])?;
        let text = std::str::from_utf8(&data).map_err(|_| "invalid Git metadata")?;
        Ok(text.trim_end_matches('\n').to_owned())
    }

    pub(super) fn descendant(&self, base: &str, tip: &str) -> Result<(), String> {
        let result = self
            .command()
            .args(["merge-base", "--is-ancestor", base, tip])
            .output()
            .map_err(|e| format!("check retry history: {e}"))?;
        match result.status.code() {
            Some(0) => Ok(()),
            Some(1) => Err("handoff commit missing from the current history".into()),
            _ => Err("cannot verify the handoff history".into()),
        }
    }

    pub(super) fn edits(
        &self,
        before: &Entry,
        after: &Entry,
    ) -> Result<Option<Vec<patch::Edit>>, String> {
        if before == after {
            return Ok(Some(vec![]));
        }
        if !before.regular() || before.mode != after.mode {
            return Ok(None);
        }
        let raw = output(
            self.command()
                .arg("diff")
                .args(LINE_DIFF)
                .args([&before.oid, &after.oid, "--"]),
            "line comparison",
        )?;
        Ok(patch::parse(&raw))
    }

    fn raw_diff(&self, cmd: &mut Command, base: &str, to: Option<&str>) -> Result<Changes, String> {
        cmd.args([
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-renames",
            "--raw",
            "-z",
            "--no-abbrev",
            "--ignore-submodules=none",
            "--no-relative",
        ]);
        match to {
            Some(id) => cmd.args([base, id]),
            None => cmd.args(["--cached", base]),
        };
        entries(&output(cmd.arg("--"), "tree comparison")?)
    }

    pub(super) fn diff(&self, base: &str, to: Option<&str>) -> Result<Changes, String> {
        self.raw_diff(&mut self.command(), base, to)
    }

    // Rehash only protected paths. Start at the saved working tree, so a
    // previously untracked file stays visible even if the ignore rules changed.
    // No checkout, stash, or ref update. Git sees literal NUL-delimited names.
    pub(super) fn working(
        &self,
        base: &str,
        saved: &str,
        files: &Changes,
        index_changes: &Changes,
        names: &BTreeSet<&[u8]>,
        retry: bool,
    ) -> Result<Changes, String> {
        let private = git_path(self.git, self.root, "--absolute-git-dir")?;
        let mut input = vec![];
        let mut coverage = vec![];
        for &name in names {
            let exists = destination::occupied(self.root, name)?;
            let was_absent = files.get(name).map_or_else(
                || {
                    index_changes
                        .get(name)
                        .is_some_and(|c| c.base.mode == "000000")
                },
                |c| c.now.mode == "000000",
            );
            if !exists && was_absent {
                continue;
            }
            // A retry will replace the last checkpoint. A previously saved
            // draft that now matches .gitignore would silently disappear
            // from `add -A`. Check only occupied protected paths against
            // the real index, leaving unrelated ignored files alone.
            if retry && exists {
                coverage.extend_from_slice(b"./");
                coverage.extend_from_slice(name);
                coverage.push(0);
            }
            input.extend_from_slice(name);
            input.push(0);
        }
        if let Some(path) = destination::first_ignored(self.git, self.root, &coverage)? {
            return Err(format!("next checkpoint would omit ignored draft {path:?}"));
        }
        if input.is_empty() {
            return self.diff(base, Some(saved));
        }
        scratch::with_index(&private, "drafts", |index| {
            let cmd = || {
                let mut cmd = self.command();
                cmd.env("GIT_INDEX_FILE", index).args([
                    "-c",
                    "core.splitIndex=false",
                    "-c",
                    "core.sparseCheckout=false",
                ]);
                cmd
            };
            output(cmd().args(["read-tree", saved]), "temporary index")?;
            run_pathspec_stdin(
                cmd().args([
                    "add",
                    "--force",
                    "-A",
                    "--pathspec-from-file=-",
                    "--pathspec-file-nul",
                ]),
                &input,
                "read protected files",
            )
            .map_err(|_| "cannot inspect protected files")?;
            self.raw_diff(&mut cmd(), base, None)
        })
    }
}
