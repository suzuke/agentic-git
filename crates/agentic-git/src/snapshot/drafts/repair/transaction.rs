//! Only the owner with the exclusive session claim can enter this module.
//! The pending pointer is durable before the first installation. A process
//! that dies even between two swaps leaves enough information to reverse them.
use super::{
    destination, files,
    journal::{Journal, Step},
    plan::{self, Plan},
    triage, Image, Result, Scope, CHANGED, IO, PENDING, UNVERIFIED,
};
use serde_json::Value;
use std::{
    fs,
    path::{Path, PathBuf},
};

struct Transaction<'a> {
    scope: &'a Scope<'a>,
    journal: &'a Journal,
    pending: PathBuf,
    lock: PathBuf,
    guard: PathBuf,
}

impl<'a> Transaction<'a> {
    fn new(scope: &'a Scope<'a>, journal: &'a Journal) -> Self {
        Self {
            scope,
            journal,
            pending: scope.store.join("pending"),
            lock: scope.private.join("index.lock"),
            guard: journal.dir.join("guard"),
        }
    }

    fn owns_pointer(&self) -> bool {
        files::same_file(&self.journal.dir.join("id"), &self.pending)
            && files::read(&self.pending, 64).is_ok_and(|b| b == self.journal.record.id.as_bytes())
    }

    fn owns_lock(&self) -> bool {
        files::same_file(&self.guard, &self.lock)
            && Image::guard(&self.guard, &self.lock)
                .is_ok_and(|guard| guard == self.journal.record.guard)
    }

    fn exclusive(&self) -> Result<()> {
        if !self.owns_pointer() || !self.owns_lock() {
            return Err("lock_changed");
        }
        Ok(())
    }

    fn begin(&self, resume: bool) -> Result<()> {
        if resume {
            if !self.owns_pointer() {
                return Err(PENDING);
            }
        } else {
            fs::hard_link(self.journal.dir.join("id"), &self.pending).map_err(|_| PENDING)?;
            files::sync_dir(&self.scope.store)?;
        }
        if !(resume && self.owns_lock()) && fs::hard_link(&self.guard, &self.lock).is_err() {
            if !resume && self.owns_pointer() {
                fs::remove_file(&self.pending).map_err(|_| PENDING)?;
            }
            return Err("index_busy");
        }
        self.exclusive()?;
        files::sync_dir(&self.scope.private)
    }

    fn finish(&self) -> Result<()> {
        self.exclusive()?;
        fs::remove_file(&self.lock).map_err(|_| IO)?;
        files::sync_dir(&self.scope.private)?;
        if !self.owns_pointer() {
            return Err(PENDING);
        }
        let latest = self.scope.store.join("latest");
        if files::same_file(&latest, &self.pending) {
            fs::remove_file(&self.pending).map_err(|_| IO)?;
        } else {
            fs::rename(&self.pending, latest).map_err(|_| IO)?;
        }
        files::sync_dir(&self.scope.store)
    }

    fn check_backup(&self) -> Result<()> {
        let current = Journal::load(self.scope, &self.journal.record.id)?;
        if current.checksum != self.journal.checksum {
            return Err(UNVERIFIED);
        }
        self.exclusive()
    }

    fn path<'b>(&'b self, item: &'b Step) -> Result<(&'b Path, &'b Path)> {
        if let Some(bytes) = &item.name {
            self.scope.destination(bytes)?;
            Ok((
                self.scope.h.root,
                destination::as_path(bytes).map_err(|_| CHANGED)?,
            ))
        } else {
            Ok((self.scope.private.as_path(), Path::new("index")))
        }
    }

    fn state(&self, i: usize, item: &Step) -> Result<(Option<Image>, Option<Image>)> {
        let (parent, path) = self.path(item)?;
        Ok((
            Image::at(&parent.join(path))?,
            Image::at(&self.journal.dir.join(format!("{i}.slot")))?,
        ))
    }

    fn install(&self, i: usize, item: &Step) -> Result<()> {
        self.exclusive()?;
        let (live, slot) = self.state(i, item)?;
        if live != item.before || slot.as_ref() != Some(&item.after) {
            return Err(CHANGED);
        }
        let name = format!("{i}.slot");
        let source = (self.journal.dir.as_path(), Path::new(&name));
        let target = self.path(item)?;
        files::publish(source, target, item.before.is_some())?;
        let (live, displaced) = self.state(i, item)?;
        if live.as_ref() != Some(&item.after) {
            return Err(CHANGED);
        }
        if displaced != item.before {
            // A writer reached the original after the last preflight.
            // Return its actual version, never substitute our older copy.
            if item.before.is_some() && displaced.is_some() {
                files::publish(source, target, true)?;
            }
            return Err(CHANGED);
        }
        Ok(())
    }

    fn installed(&self) -> Result<()> {
        for (i, item) in self.journal.record.steps.iter().enumerate() {
            let (live, slot) = self.state(i, item)?;
            if live.as_ref() != Some(&item.after) || slot != item.before {
                return Err(CHANGED);
            }
        }
        Ok(())
    }

    fn postcondition(&self, held: Option<&Path>) -> Result<()> {
        let now = triage::inspect(self.scope.h, held)?;
        self.confirm(&now)
    }

    fn confirm(&self, now: &triage::Outcome) -> Result<()> {
        let record = &self.journal.record;
        if now.decision != triage::Decision::Ready
            || plan::work_id(&now.files)? != record.expected_work
            || self.scope.source()? != record.source
            || Image::required(&self.scope.private.join("index"))? != record.index_after
        {
            return Err("postcheck_failed");
        }
        plan::verify_files(self.scope, &now.files)?;
        self.installed()
    }

    fn apply(&self, original: &Plan) -> Result<()> {
        self.check_backup()?;
        // Rebuild from the trusted sources under both locks. A target digest
        // by itself is never sufficient authorization.
        let pinned = Plan::read(self.scope, Some(&self.guard))?;
        if pinned.id != original.id {
            return Err("plan_changed");
        }
        self.check_backup()?;
        original.check_inputs(self.scope)?;
        for (i, item) in self.journal.record.steps.iter().enumerate() {
            // Reconfirm the assignment and prior file publications before
            // releasing the staged version. No Git hook is used to do this.
            if i > 0 && item.name.is_none() {
                if self.scope.source()? != original.source {
                    return Err(CHANGED);
                }
                for (j, published) in self.journal.record.steps[..i].iter().enumerate() {
                    let (live, slot) = self.state(j, published)?;
                    if live.as_ref() != Some(&published.after) || slot != published.before {
                        return Err(CHANGED);
                    }
                }
            }
            self.install(i, item)?;
        }
        self.postcondition(Some(&self.guard))?;
        self.check_backup()
    }

    fn reverse(&self) -> Result<()> {
        self.check_backup()?;
        if self.scope.source()? != self.journal.record.source {
            return Err(CHANGED);
        }
        // Files still in their slot were never installed or were already
        // rolled back. External changes there must be left alone.
        for (i, item) in self.journal.record.steps.iter().enumerate().rev() {
            self.exclusive()?;
            let (live, slot) = self.state(i, item)?;
            if slot.as_ref() == Some(&item.after) {
                continue;
            }
            // The owner may have reconciled the file independently. Verify
            // its original bytes and permissions without replacing it again.
            if matches!((&live, &item.before), (None, None))
                || matches!((&live,&item.before),(Some(a),Some(b)) if a.sha256==b.sha256 && a.mode==b.mode)
            {
                continue;
            }
            if live.as_ref() != Some(&item.after) || slot != item.before {
                return Err("rollback_conflict");
            }
            let name = format!("{i}.slot");
            let parked = (self.journal.dir.as_path(), Path::new(&name));
            let target = self.path(item)?;
            files::publish(target, parked, item.before.is_some())?;
            let (restored, removed) = self.state(i, item)?;
            if restored != item.before || removed.as_ref() != Some(&item.after) {
                if restored == item.before && removed.is_some() {
                    files::publish(parked, target, item.before.is_some())?;
                }
                return Err("rollback_conflict");
            }
        }
        self.check_backup()
    }

    fn incomplete(&self, reason: &'static str) -> Value {
        self.journal.reply("recovery_required", Some(reason))
    }
}

pub(super) fn apply(scope: &Scope<'_>, plan: Plan) -> Result<Value> {
    let journal = Journal::prepare(scope, &plan)?;
    let tx = Transaction::new(scope, &journal);
    if let Err(reason) = tx.begin(false) {
        if tx.owns_pointer() {
            return Ok(tx.incomplete(reason));
        }
        return Ok(journal.reply("refused", Some(reason)));
    }
    match tx.apply(&plan) {
        Ok(()) => match tx.finish() {
            Ok(()) => Ok(journal.reply("applied", None)),
            Err(e) => Ok(tx.incomplete(e)),
        },
        Err(why) => match tx.reverse().and_then(|_| tx.finish()) {
            Ok(()) => Ok(journal.reply("reverted", Some(why))),
            Err(e) => Ok(tx.incomplete(e)),
        },
    }
}

pub(super) fn confirm_applied(
    scope: &Scope<'_>,
    journal: &Journal,
    now: &triage::Outcome,
) -> Result<()> {
    journal.verify_slots()?;
    Transaction::new(scope, journal).confirm(now)
}

pub(super) fn rollback(scope: &Scope<'_>, journal: &Journal) -> Result<Value> {
    let tx = Transaction::new(scope, journal);
    let resume = files::exists(&tx.pending)?;
    if scope.source()? != journal.record.source {
        return Err(CHANGED);
    }
    if !resume {
        if scope.latest()?.as_ref() != Some(&journal.record.id) {
            return Err("not_latest");
        }
        tx.postcondition(None)?;
    }
    if let Err(e) = tx.begin(resume) {
        if tx.owns_pointer() {
            return Ok(tx.incomplete(e));
        }
        return Err(e);
    }
    if !resume {
        if let Err(e) = tx.postcondition(Some(&tx.guard)) {
            return Ok(match tx.finish() {
                Ok(()) => journal.reply("refused", Some(e)),
                Err(err) => tx.incomplete(err),
            });
        }
    }
    Ok(match tx.reverse().and_then(|_| tx.finish()) {
        Ok(()) => journal.reply("rolled_back", None),
        Err(e) => tx.incomplete(e),
    })
}
