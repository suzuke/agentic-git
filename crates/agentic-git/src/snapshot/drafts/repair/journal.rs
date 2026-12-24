//! A sealed, private backup of only the layers the operation will replace.
//! A slot contains the proposed file before publication and the displaced
//! file afterwards. Indices use the same protocol as regular files.
use super::{
    digest, files,
    plan::{self, Plan},
    preview, Image, Result, Scope, CHANGED, IO, UNVERIFIED,
};
use crate::snapshot::{index, run_with_input};
use agentic_git_core::integrity_core;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    fs,
    path::{Path, PathBuf},
};

const MANIFEST_LIMIT: u64 = 64 * 1024 * 1024;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Step {
    // Only the final optional step represents the index.
    pub(super) name: Option<Vec<u8>>,
    pub(super) before: Option<Image>,
    pub(super) after: Image,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Record {
    pub(super) id: String,
    pub(super) owner: String,
    pub(super) source: String,
    // Old signed backups did not yet have a separate handoff ID.
    #[serde(default)]
    pub(super) generation: Option<String>,
    pub(super) expected_work: String,
    pub(super) index_after: Image,
    pub(super) guard: Image,
    pub(super) steps: Vec<Step>,
    changes: Vec<Value>,
}

pub(super) struct Journal {
    pub(super) dir: PathBuf,
    pub(super) record: Record,
    pub(super) checksum: String,
}

struct Preparation(PathBuf);

impl Drop for Preparation {
    fn drop(&mut self) {
        if !self.0.as_os_str().is_empty() {
            let _ = fs::remove_dir_all(&self.0);
        }
    }
}

fn signed(bytes: &[u8]) -> Vec<u8> {
    [b"agentic-git/repair-backup/v1\0".as_slice(), bytes].concat()
}

fn work_mode(before: &Option<Image>, executable: bool) -> u32 {
    let mode = before.as_ref().map_or(0o600, |i| i.mode);
    match (mode & 0o100 != 0, executable) {
        (false, true) => mode | ((mode & 0o444) >> 2) | 0o100,
        (true, false) => mode & !0o111,
        _ => mode,
    }
}

fn stage_index(
    scope: &Scope<'_>,
    plan: &Plan,
    dir: &Path,
    n: usize,
    updates: &[u8],
) -> Result<Step> {
    let before = dir.join(format!("{n}.before"));
    let slot = dir.join(format!("{n}.slot"));
    plan.index.save(&scope.private.join("index"), &before)?;
    plan.index.save(&scope.private.join("index"), &slot)?;
    let repo = scope.h.repo();
    let out = run_with_input(
        repo.command().env("GIT_INDEX_FILE", &slot).args([
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.splitIndex=false",
            "-c",
            "core.sparseCheckout=false",
            "update-index",
            "-z",
            "--index-info",
        ]),
        updates,
        "prepare draft index",
    )
    .map_err(|_| "cannot_prepare_index")?;
    if !out.status.success() || !out.stderr.is_empty() {
        return Err("cannot_prepare_index");
    }
    index::validate(repo.git, repo.root, &slot).map_err(|_| "unsupported_index")?;
    if plan::inventory(&repo, &slot)? != plan.staged {
        return Err("index_scope_mismatch");
    }
    files::set_mode(&slot, plan.index.mode)?;
    Ok(Step {
        name: None,
        before: Some(plan.index.clone()),
        after: Image::required(&slot)?,
    })
}

fn prepare_layers(scope: &Scope<'_>, plan: &Plan, dir: &Path) -> Result<Vec<Step>> {
    let repo = scope.h.repo();
    let mut steps = Vec::new();
    let mut updates = Vec::new();
    for target in &plan.targets {
        let entry = &target.entry;
        let stored;
        let bytes = if let Some(content) = target.content.as_deref() {
            content
        } else {
            stored = repo.blob(entry).map_err(|_| CHANGED)?;
            &stored
        };
        if entry.with_content(bytes).map_err(|_| CHANGED)? != *entry {
            return Err(CHANGED);
        }
        if target.layer == "index" {
            if target.content.is_some() {
                let out = run_with_input(
                    repo.command().args([
                        "-c",
                        "core.hooksPath=/dev/null",
                        "hash-object",
                        "-w",
                        "--no-filters",
                        "--stdin",
                    ]),
                    bytes,
                    "materialize approved blob",
                )
                .map_err(|_| IO)?;
                if !out.status.success() || out.stdout != format!("{}\n", entry.oid).as_bytes() {
                    return Err("cannot_store_blob");
                }
                repo.blob(entry).map_err(|_| "cannot_store_blob")?;
            }
            updates.extend_from_slice(format!("{} {}\t", entry.mode, entry.oid).as_bytes());
            updates.extend_from_slice(&target.path);
            updates.push(0);
            continue;
        }
        let n = steps.len();
        let dest = scope.destination(&target.path)?;
        let before = plan.current.get(&target.path).ok_or(CHANGED)?.clone();
        if let Some(old) = &before {
            old.save(&dest, &dir.join(format!("{n}.before")))?;
        } else if files::exists(&dest)? {
            return Err(CHANGED);
        }
        let slot = dir.join(format!("{n}.slot"));
        files::write(&slot, bytes)?;
        files::set_mode(&slot, work_mode(&before, entry.mode == "100755"))?;
        let after = Image::required(&slot)?;
        if after.sha256 != digest(bytes) {
            return Err(IO);
        }
        steps.push(Step {
            name: Some(target.path.clone()),
            before,
            after,
        });
    }
    if plan.writes_index() {
        steps.push(stage_index(scope, plan, dir, steps.len(), &updates)?)
    }
    Ok(steps)
}

impl Journal {
    pub(super) fn prepare(scope: &Scope<'_>, plan: &Plan) -> Result<Self> {
        if !files::exists(&scope.store)? {
            files::mkdir(&scope.store)?;
            files::sync_dir(&scope.private)?;
        }
        files::directory(&scope.store)?;
        let nonce = getrandom::u64().map_err(|_| IO)?;
        let mut tmp = Preparation(scope.store.join(format!(".preparing-{nonce:016x}")));
        files::mkdir(&tmp.0)?;
        let steps = prepare_layers(scope, plan, &tmp.0)?;
        let index_after = steps
            .iter()
            .find(|s| s.name.is_none())
            .map_or_else(|| plan.index.clone(), |s| s.after.clone());
        let guard = tmp.0.join("guard");
        files::write(&guard, b"")?;
        let record = Record {
            guard: Image::required(&guard)?,
            id: plan.id.clone(),
            owner: scope.owner()?,
            source: plan.source.clone(),
            generation: Some(plan.generation.clone()),
            expected_work: plan.expected_work.clone(),
            index_after,
            steps,
            changes: plan.changes.clone(),
        };
        let bytes = serde_json::to_vec(&record).map_err(|_| IO)?;
        if bytes.len() as u64 > MANIFEST_LIMIT {
            return Err("backup_too_large");
        }
        plan.check_inputs(scope)?;
        let tag = integrity_core::sign_binding(scope.h.home, &signed(&bytes)).map_err(|_| IO)?;
        files::write(&tmp.0.join("manifest.json"), &bytes)?;
        files::write(&tmp.0.join("manifest.sig"), tag.as_bytes())?;
        files::write(&tmp.0.join("id"), plan.id.as_bytes())?;
        files::sync_dir(&tmp.0)?;
        let name = tmp.0.file_name().ok_or(IO)?;
        files::publish(
            (&scope.store, Path::new(name)),
            (&scope.store, Path::new(&plan.id)),
            false,
        )?;
        tmp.0.clear();
        Self::load(scope, &plan.id)
    }

    pub(super) fn load(scope: &Scope<'_>, id: &str) -> Result<Self> {
        Self::read_checked(scope, id).map_err(|_| UNVERIFIED)
    }

    pub(super) fn manifest(scope: &Scope<'_>, id: &str) -> Result<Self> {
        files::directory(&scope.store)?;
        let dir = scope.store.join(id);
        files::directory(&dir)?;
        let raw = files::read(&dir.join("manifest.json"), MANIFEST_LIMIT)?;
        let tag = files::read(&dir.join("manifest.sig"), 256)?;
        integrity_core::verify(
            scope.h.home,
            &signed(&raw),
            std::str::from_utf8(&tag).map_err(|_| UNVERIFIED)?,
        )
        .map_err(|_| UNVERIFIED)?;
        let record: Record = serde_json::from_slice(&raw).map_err(|_| UNVERIFIED)?;
        if record.id != id
            || record.steps.is_empty()
            || files::read(&dir.join("id"), 64)? != id.as_bytes()
        {
            return Err(UNVERIFIED);
        }
        Ok(Self {
            dir,
            record,
            checksum: digest(&raw),
        })
    }

    fn read_checked(scope: &Scope<'_>, id: &str) -> Result<Self> {
        let journal = Self::manifest(scope, id)?;
        let Self { record, dir, .. } = &journal;
        if record.owner != scope.owner()?
            || Image::guard(&dir.join("guard"), &scope.private.join("index.lock"))? != record.guard
        {
            return Err(UNVERIFIED);
        }
        for (i, item) in record.steps.iter().enumerate() {
            let saved = Image::at(&dir.join(format!("{i}.before")))?;
            if saved.as_ref().map(|s| &s.sha256) != item.before.as_ref().map(|s| &s.sha256) {
                return Err(UNVERIFIED);
            }
        }
        Ok(journal)
    }

    // A slot may hold the approved candidate or the displaced original.
    // Missing slots are valid only when the path was originally absent.
    pub(super) fn verify_slots(&self) -> Result<()> {
        for (i, item) in self.record.steps.iter().enumerate() {
            let slot = Image::at(&self.dir.join(format!("{i}.slot"))).map_err(|_| UNVERIFIED)?;
            if slot != item.before && slot.as_ref() != Some(&item.after) {
                return Err(UNVERIFIED);
            }
        }
        Ok(())
    }

    pub(super) fn reply(&self, status: &str, reason: Option<&str>) -> Value {
        let mut reply = json!({
            "status":status, "ok":matches!(status,"applied"|"verified"|"rolled_back"),
            "plan_id":self.record.id, "changes":self.record.changes,
            "backup":{"directory":preview::path_value(self.dir.as_os_str().as_encoded_bytes()),
                      "manifest_sha256":self.checksum},
        });
        if let Some(reason) = reason {
            reply["reason"] = json!(reason);
        }
        reply
    }
}
