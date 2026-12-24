use super::{files, hash, hex, preview, triage, Entry, Image, Repo, Result, Scope, CHANGED, IO};
use serde_json::{json, Value};
use std::{collections::BTreeMap, path::Path};

pub(super) type Entries = BTreeMap<Vec<u8>, Entry>;

pub(super) fn inventory(repo: &Repo<'_>, file: &Path) -> Result<Entries> {
    let out = repo
        .command()
        .env("GIT_INDEX_FILE", file)
        .args(["ls-files", "--stage", "--full-name", "-z"])
        .output()
        .map_err(|_| IO)?;
    if !out.status.success() || !out.stderr.is_empty() {
        return Err("unsupported_index");
    }
    let mut entries = Entries::new();
    for line in out.stdout.split(|b| *b == 0).filter(|v| !v.is_empty()) {
        let tab = line.iter().position(|b| *b == b'\t').ok_or(CHANGED)?;
        let parts: Vec<_> = std::str::from_utf8(&line[..tab])
            .map_err(|_| CHANGED)?
            .split(' ')
            .collect();
        let [mode, oid, "0"] = parts.as_slice() else {
            return Err("unsupported_index");
        };
        let path = &line[tab + 1..];
        if path.is_empty()
            || entries
                .insert(
                    path.to_vec(),
                    Entry {
                        mode: mode.to_string(),
                        oid: oid.to_string(),
                    },
                )
                .is_some()
        {
            return Err(CHANGED);
        }
    }
    Ok(entries)
}

pub(super) fn work_id(files: &Entries) -> Result<String> {
    // An ordered sequence supports arbitrary, non-UTF8 paths.
    hash(&files.iter().collect::<Vec<_>>())
}

pub(super) fn verify_files(scope: &Scope<'_>, expected: &Entries) -> Result<()> {
    for (name, entry) in expected {
        let now = super::super::live::working_entry(scope.h.root, name, scope.h.head.len())
            .map_err(|_| CHANGED)?;
        if now != *entry {
            return Err(CHANGED);
        }
    }
    Ok(())
}

pub(super) struct Plan {
    pub(super) id: String,
    pub(super) source: String,
    pub(super) generation: String,
    pub(super) tree: String,
    pub(super) index: Image,
    pub(super) staged: Entries,
    protected: Entries,
    pub(super) expected_work: String,
    pub(super) targets: Vec<triage::Target>,
    pub(super) changes: Vec<Value>,
    pub(super) current: BTreeMap<Vec<u8>, Option<Image>>,
}

impl Plan {
    pub(super) fn read(scope: &Scope<'_>, held: Option<&Path>) -> Result<Self> {
        let super::Source {
            digest: source,
            generation,
            ..
        } = scope.read_source()?;
        let h = scope.h;
        let report = triage::inspect(h, held)?;
        match report.decision {
            triage::Decision::Ready => return Err("already_ready"),
            triage::Decision::Review => return Err(report.reason),
            triage::Decision::Repair => (),
        }
        if report.targets.is_empty() {
            return Err(CHANGED);
        }
        let repo = h.repo();
        let tree = repo
            .text(&["rev-parse", "--verify", "HEAD^{tree}"])
            .map_err(|_| CHANGED)?;
        let path = scope.private.join("index");
        let index = Image::required(&path)?;
        let mut staged = inventory(&repo, &path)?;
        let mut work = report.files.clone();
        let initial_work = work_id(&work)?;
        let mut changes = Vec::new();
        let mut current = BTreeMap::new();
        for target in &report.targets {
            let name = &target.path;
            let prior = if target.layer == "index" {
                staged.insert(name.clone(), target.entry.clone())
            } else {
                let dest = scope.destination(name)?;
                let before = Image::at(&dest)?;
                current.insert(name.clone(), before);
                let item = work
                    .insert(name.clone(), target.entry.clone())
                    .ok_or(CHANGED)?;
                (item.mode != "000000").then_some(item)
            };
            changes.push(
                json!({"path":preview::path_value(name), "layer":target.layer,
                "before":prior, "after":target.entry}),
            );
        }
        // Re-check *all* protected paths, including healthy layers that the
        // approved write will leave alone. Read every byte for each layer.
        let expected_work = work_id(&work)?;
        if scope.source()? != source || Image::required(&path)? != index {
            return Err(CHANGED);
        }
        verify_files(scope, &report.files)?;
        let mut id = hash(&(
            "agentic-git/repair-plan/v1",
            &source,
            &tree,
            scope.latest()?,
            hex(&report.index),
            &index,
            initial_work,
            &changes,
            current.iter().collect::<Vec<_>>(),
        ))?;
        // An interruption while persisting the journal can leave a complete
        // backup, but no pending pointer. Never consume its old approval or
        // overwrite that backup. The pending transaction itself is excluded.
        while files::exists(&scope.store.join(&id))? {
            if held.is_some()
                && files::same_file(
                    &scope.store.join(&id).join("id"),
                    &scope.store.join("pending"),
                )
            {
                break;
            }
            id = hash(&("agentic-git/repair-replan/v1", id))?;
        }
        Ok(Plan {
            protected: report.files,
            id,
            source,
            generation,
            tree,
            index,
            staged,
            expected_work,
            targets: report.targets,
            changes,
            current,
        })
    }

    pub(super) fn writes_index(&self) -> bool {
        self.targets.iter().any(|t| t.layer == "index")
    }

    pub(super) fn check_inputs(&self, scope: &Scope<'_>) -> Result<()> {
        if scope.source()? != self.source
            || Image::required(&scope.private.join("index"))? != self.index
        {
            return Err(CHANGED);
        }
        verify_files(scope, &self.protected)?;
        for (path, before) in &self.current {
            if Image::at(&scope.destination(path)?)? != *before {
                return Err(CHANGED);
            }
        }
        Ok(())
    }
}
