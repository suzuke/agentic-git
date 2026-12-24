//! P2 recovery layer (agentic-git issue #4): a pre-destructive-op safety
//! net, rebuilt on plain git plumbing (jj's auto-snapshot idea, without
//! leaving git). Implements the issue's FINAL contract literally — base
//! design + Δa **v5** (push guard, re-scoped to two cheap layers + an
//! honest boundary) + Δb (HEAD-less commit-tree) + Δc (default-off
//! activation, `run` opts in) + Δd (forced snapshot dates, self-prune
//! immunity) + Δe (content-level semantics) — where later review rounds
//! superseded earlier ones, only the final spelling is implemented here.
//!
//! Standalone run sessions default to strict snapshots. Explicit mode 1
//! preserves the original best-effort policy for existing embedders.

pub(crate) mod access;
pub(crate) mod clean;
mod destination;
pub(crate) mod doctor;
pub(crate) mod drafts;
mod identity;
mod index;
pub(crate) mod inventory;
mod preview;
mod prune;
mod receipt;
pub(crate) mod review;
pub(crate) mod save;
mod scratch;
mod stat;
use identity::{git_path, worktree_id};
pub(crate) use preview::Preview;
pub(crate) use prune::prune_refs;
pub(crate) use scratch::in_checkout;
use std::collections::HashSet;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

use super::{
    env_compat, resolve_real_git, subcommand_index, submodule_op_is_write, write_git_event_typed,
};

/// Amortized + manual prune default TTL (Δd: committer-date based).
pub(crate) const DEFAULT_TTL_SECS: u64 = 7 * 24 * 60 * 60;

const SNAPSHOT_REF_PREFIX: &str = "refs/agentic-git/snapshots/";

fn git_bypass(git: &str) -> Command {
    let mut cmd = Command::new(git);
    // Mirrors the existing pattern (`cleanup_init_pile_pre_push` et al.): all
    // child git calls use the resolved real git + BOTH bypass env twins so
    // they never re-enter this shim.
    cmd.env("AGENTIC_GIT_BYPASS", "1")
        .env("AGEND_GIT_BYPASS", "1");
    cmd
}

// ── Destructive-op classification (v1 list) ─────────────────────────────

/// Resolve the destructive-op slug for a raw shim `args` vector, or `None`
/// if this invocation is not in the v1 destructive set. Reuses
/// `subcommand_index` (main.rs) to find the real subcommand past any
/// leading global options — the same approach `strip_target_overrides`
/// takes — so e.g. `-C <dir> reset --hard` classifies correctly, not just
/// the bare form.
pub(crate) fn destructive_op_slug(args: &[String]) -> Option<&'static str> {
    let idx = subcommand_index(args)?;
    let subcmd = args[idx].as_str();
    let rest = &args[idx + 1..];
    match subcmd {
        // Mid-op manglers — the v1 table's set (unconditional; these can
        // leave half-applied state regardless of flags).
        "merge" => Some("merge"),
        "rebase" => Some("rebase"),
        "pull" => Some("pull"),
        "cherry-pick" => Some("cherry-pick"),
        "revert" => Some("revert"),
        "am" => Some("am"),
        // Working-tree discard forms.
        "reset" if reset_is_destructive(rest) => Some("reset"),
        "clean" if !clean::Clean::parse(rest).dry_run => Some("clean"),
        "stash" if stash_is_destructive(rest) => Some("stash"),
        "checkout" if checkout_is_destructive(rest) => Some("checkout"),
        "restore" if crate::restore_targets(rest).worktree => Some("restore"),
        "switch" if switch_is_destructive(rest) => Some("switch"),
        "submodule" if submodule_op_is_write(rest) => Some("submodule"),
        _ => None,
    }
}

fn reset_is_destructive(rest: &[String]) -> bool {
    rest.iter().take_while(|a| *a != "--").any(|a| {
        a.len() > 2
            && ["--hard", "--merge", "--keep"]
                .iter()
                .any(|name| name.starts_with(a))
    })
}

/// `stash drop|clear` — the destructive stash forms (drops working-tree-
/// recoverable state); `push`/`pop`/`list`/`show`/apply are not.
fn stash_is_destructive(rest: &[String]) -> bool {
    matches!(
        rest.first().map(String::as_str),
        Some("drop") | Some("clear")
    )
}

/// `checkout` has a large worktree-overwriting surface (`-- <paths>`, `-f`,
/// `<path>`, `<tree-ish> <path>`, `-p`, `--ours`/`--theirs <path>`,
/// `--pathspec-from-file=<f>`, …). Two rounds of impl review showed that
/// enumerating the *destructive* flag set is a losing game (each round found
/// another spelling: `checkout HEAD f.txt`, then `--pathspec-from-file`). So —
/// exactly as the push guard was re-scoped — checkout uses the **fail-safe
/// default**: a checkout that reaches this hook is treated as destructive
/// UNLESS it is a pure branch-creation (`-b`/`-B`/`--orphan`, no force). For a
/// recovery net the asymmetry is deliberate: an over-snapshot is a wasted ref
/// (pruned in 7d, and only ever taken on a DIRTY tree via skip-when-clean),
/// whereas an under-snapshot is lost work. Cross-branch `checkout <branch>` is
/// denied upstream and never reaches here; same-branch is a harmless no-op.
fn checkout_is_destructive(rest: &[String]) -> bool {
    // `git checkout` with no arguments errors — nothing runs, nothing to save.
    if rest.is_empty() {
        return false;
    }
    // Only exempt a simple creation. "-b" can itself be a pathspec file
    // supplied as a value, and combined force flags can discard work.
    !matches!(rest, [flag, name]
        if matches!(flag.as_str(), "-b" | "-B" | "--orphan") && !name.starts_with('-'))
}

/// `switch -f`/`--force`/`--discard-changes` discards uncommitted worktree
/// changes. Verified empirically: `git switch --discard-changes <current>`
/// resets the tree to the branch tip even when already on that branch — a
/// reachable working-tree-discard that a cross-branch deny does NOT catch (a
/// bound agent may run it against its OWN branch). Plain `switch <branch>`
/// that would clobber changes is refused by git (not destructive), so only
/// the force/discard forms qualify. (Self-review addendum: the v1 op table
/// said "checkout/restore" but switch's discard form is the same worktree
/// hazard.)
fn switch_is_destructive(rest: &[String]) -> bool {
    rest.iter().take_while(|arg| *arg != "--").any(|arg| {
        (arg.len() > 2 && ("--force".starts_with(arg) || "--discard-changes".starts_with(arg)))
            || (arg.starts_with('-') && !arg.starts_with("--") && arg.contains('f'))
    })
}

// ── Activation (Δc) ─────────────────────────────────────────────────────

/// Δc: default OFF in raw shim mode; `run` (cli.rs) injects `strict` into its
/// child's env unless the user already set either env name, so `=0|off`
/// still force-disables inside a run session. Legacy twin
/// `AGEND_GIT_SNAPSHOTS` resolved automatically via `env_compat`.
fn snapshots_enabled() -> bool {
    env_compat("AGENTIC_GIT_SNAPSHOTS")
        .map(|v| matches!(v.trim(), "1" | "strict"))
        .unwrap_or(false)
}

/// Invoked before dispatch. A strict session must stop before exec on error.
pub(crate) fn maybe_snapshot(args: &[String], target_dir: &Path, home: &str, agent: &str) {
    // Keep documented checkout of a local snapshot working. Only accept a
    // fully qualified ref whose origin matches this worktree.
    if let Some(i) = subcommand_index(args) {
        let sub = &args[i];
        let rest = &args[i + 1..];
        let unverified = |source: &str| {
            if source.starts_with("agentic-git/snapshots/") {
                return true; // ambiguous short ref
            }
            source.starts_with(SNAPSHOT_REF_PREFIX)
                && resolve_restore_target(
                    &resolve_real_git(),
                    target_dir,
                    &RestoreOpts {
                        target_ref: Some(source),
                        agent,
                        preview: Some(Preview::Text),
                        ..RestoreOpts::default()
                    },
                )
                .is_err()
        };
        let refused = match sub.as_str() {
            // The same parser also decides which files to protect. In
            // particular, `-WqsREF` and `-s REF` name the same source.
            "restore" => crate::restore_targets(rest)
                .sources
                .into_iter()
                .any(unverified),
            "checkout" | "reset" | "switch" | "read-tree" => {
                rest.iter().take_while(|arg| *arg != "--").any(|arg| {
                    unverified(arg) || arg.split_once('=').is_some_and(|(_, v)| unverified(v))
                })
            }
            _ => false,
        };
        if refused {
            let reason = "use agentic-git snapshots restore to verify the source worktree";
            if !home.is_empty() {
                write_git_event_typed(home, agent, sub, "deny", None, Some(reason));
            }
            eprintln!("agentic-git: refusing unverified snapshot ref in git {sub}: {reason}");
            std::process::exit(1);
        }
    }
    // Cheap check FIRST — a non-destructive op costs nothing beyond a pure
    // argv scan (perf note in the issue).
    let Some(op_slug) = destructive_op_slug(args) else {
        return;
    };
    if !snapshots_enabled() {
        return;
    }
    let git = resolve_real_git();
    let strict = env_compat("AGENTIC_GIT_SNAPSHOTS").is_ok_and(|v| v.trim() == "strict");
    let needed = if op_slug == "clean" {
        clean::needs_snapshot(&git, target_dir, args, strict)
    } else {
        Ok(true)
    };
    let saved = match needed {
        Err(reason) => Err(reason),
        Ok(false) => return,
        Ok(true) if is_clean(&git, target_dir) => return,
        Ok(true) => create_snapshot(&git, target_dir, agent, op_slug),
    };
    match saved {
        Ok(refname) => {
            // Amortized prune (Δd): piggyback on this rare event, exclude
            // the ref just created.
            let _ = prune_refs(&git, target_dir, DEFAULT_TTL_SECS, Some(refname.as_str()));
        }
        Err(reason) => {
            if strict {
                if !home.is_empty() {
                    write_git_event_typed(home, agent, op_slug, "deny", None, Some(&reason));
                }
                eprintln!("agentic-git: pre-op snapshot FAILED ({reason}); refusing {op_slug}");
                std::process::exit(1);
            }
            eprintln!(
                "agentic-git: warning \u{2014} pre-op snapshot FAILED ({reason}); proceeding \
                 without a safety net"
            );
            // Best-effort telemetry: only when we have a home to write it to.
            // The solo-opt-in path (no AGENTIC_GIT_HOME) still snapshots — it
            // just can't journal a failure. An empty home would otherwise
            // land `fleet_events.jsonl` in the user's cwd.
            if !home.is_empty() {
                write_git_event_typed(home, agent, op_slug, "snapshot_failed", None, Some(&reason));
            }
        }
    }
}

fn is_clean(git: &str, dir: &Path) -> bool {
    let Ok(o) = git_bypass(git)
        .arg("-C")
        .arg(dir)
        .env("GIT_OPTIONAL_LOCKS", "0")
        .args(["status", "--porcelain", "--untracked-files=normal"])
        .output()
    else {
        return false;
    };
    if !o.status.success() {
        return false;
    }
    // Review finding: a `run`-provisioned worktree carries an untracked
    // `.agend-managed` marker (disk contract). Left counted, it makes EVERY
    // fresh session's tree look dirty, so skip-when-clean never fires and a
    // clean-tree destructive op still snapshots. Treat a tree whose ONLY
    // untracked entry is that marker as clean — any real change still snapshots.
    let visible_clean = String::from_utf8_lossy(&o.stdout)
        .lines()
        .all(|l| l.trim().is_empty() || l == "?? .agend-managed");
    // A hidden local edit can survive status but be lost to reset --hard.
    visible_clean && clean_index(git, dir).unwrap_or(false)
}

fn clean_index(git: &str, dir: &Path) -> Result<bool, String> {
    let root = git_path(git, dir, "--show-toplevel")?;
    stat::view(git, &root, |index, scan| {
        if scan.special || !scan.needs_reset() {
            return Ok(!scan.special);
        }
        let check = git_bypass(git)
            .arg("-C")
            .arg(&root)
            .env("GIT_OPTIONAL_LOCKS", "0")
            .env("GIT_INDEX_FILE", index)
            .args([
                "-c",
                "diff.autoRefreshIndex=true",
                "diff",
                "--quiet",
                "--no-ext-diff",
                "--",
            ])
            .output()
            .map_err(|e| e.to_string())?;
        Ok(check.status.success())
    })
}

fn is_management_path(path: &[u8]) -> bool {
    path.split(|b| *b == b'/')
        .next()
        .is_some_and(|root| root.eq_ignore_ascii_case(b".agend-managed"))
}

fn index_entries(git: &str, dir: &Path) -> Result<Vec<u8>, String> {
    let out = git_bypass(git)
        .arg("-C")
        .arg(dir)
        .env("GIT_OPTIONAL_LOCKS", "0")
        .args(["ls-files", "--full-name", "-v", "-z", "--", ":/"])
        .output()
        .map_err(|e| e.to_string())?;
    if !out.status.success() {
        return Err(format!(
            "read index entries: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        ));
    }
    Ok(out.stdout)
}

fn who_for(agent: &str) -> &str {
    if agent.is_empty() {
        "noagent"
    } else {
        agent
    }
}

#[cfg(test)]
fn nanos_now() -> u128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0)
}

/// The current time in git's "ident date" grammar (`@<unix-epoch> <tz>`),
/// the format `GIT_AUTHOR_DATE`/`GIT_COMMITTER_DATE` require — NOT the
/// free-form `--date` approxidate parser, which is the only place the
/// literal `now` is special-cased. Always UTC (`+0000`) — the snapshot's
/// displayed tz doesn't matter, only that its instant is genuinely now.
fn now_ident_date() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    format!("@{secs} +0000")
}

pub(crate) struct PublishedSnapshot {
    pub(crate) refname: String,
    pub(crate) oid: String,
    paired: bool,
}

fn create_snapshot(git: &str, dir: &Path, agent: &str, op_slug: &str) -> Result<String, String> {
    publish_snapshot(git, dir, agent, op_slug).map(|s| s.refname)
}

/// A fresh index would omit tracked paths that now match ignore rules.
/// Seed our private index with the tracked files and stat cache, then run
/// the same add -A. Only read the real index. Preserve its mtime so that
/// Git still detects racy-clean entries. Never reuse sparse/assume-unchanged
/// or unmerged entries, or carry the reserved marker over from the index.
fn seed_index(git: &str, dir: &Path, path: &Path, tmp: &Path) -> Result<(), String> {
    if !stat::copy_index(path, tmp)? {
        return Ok(());
    }
    let root = git_path(git, dir, "--show-toplevel")?;
    let scan = stat::Scan::read(git, &root, tmp, None)?;
    if scan.special {
        std::fs::remove_file(tmp).map_err(|e| e.to_string())?;
        let ignored = git_bypass(git)
            .arg("-C")
            .arg(dir)
            .args([
                "ls-files",
                "--cached",
                "--ignored",
                "--exclude-standard",
                "-z",
                "--",
                ":/",
            ])
            .output()
            .map_err(|e| e.to_string())?;
        if !ignored.status.success() || !ignored.stdout.is_empty() {
            return Err(
                "cannot safely capture tracked files with ignore rules and special index entries"
                    .into(),
            );
        }
    } else {
        scan.reset(git, &root, tmp)?;
    }
    Ok(())
}

fn worktree_tree(
    git: &str,
    dir: &Path,
    private: &Path,
    tmp_index: &Path,
) -> Result<String, String> {
    seed_index(git, dir, &private.join("index"), tmp_index)?;
    // 1. `add -A` into a private temp index — never touches the real index.
    let add = git_bypass(git)
        .arg("-C")
        .arg(dir)
        .env("GIT_INDEX_FILE", tmp_index)
        .args([
            "add",
            "-A",
            "--",
            ":/",
            // An exact literal exclusion can make Git reject the *excluded*
            // marker if a user ignores it. A one-character class matches the
            // same name without requesting an explicitly ignored path.
            ":(top,exclude,glob).agend-manage[d]",
        ])
        .output()
        .map_err(|e| format!("spawn `add -A`: {e}"))?;
    if !add.status.success() {
        return Err(format!(
            "`add -A` failed: {}",
            String::from_utf8_lossy(&add.stderr).trim()
        ));
    }

    // 2. `write-tree` from that same temp index.
    let wt = git_bypass(git)
        .arg("-C")
        .arg(dir)
        .env("GIT_INDEX_FILE", tmp_index)
        .args(["write-tree"])
        .output()
        .map_err(|e| format!("spawn `write-tree`: {e}"))?;
    if !wt.status.success() {
        return Err(format!(
            "`write-tree` failed: {}",
            String::from_utf8_lossy(&wt.stderr).trim()
        ));
    }
    let tree = String::from_utf8_lossy(&wt.stdout).trim().to_string();
    if tree.is_empty() {
        return Err("`write-tree` produced no tree SHA".to_string());
    }

    Ok(tree)
}

fn publish_snapshot(
    git: &str,
    dir: &Path,
    agent: &str,
    op_slug: &str,
) -> Result<PublishedSnapshot, String> {
    publish_with_index(git, dir, agent, op_slug, false)
}

fn publish_with_index(
    git: &str,
    dir: &Path,
    agent: &str,
    op_slug: &str,
    require_index: bool,
) -> Result<PublishedSnapshot, String> {
    let who = who_for(agent);
    let private = git_path(git, dir, "--absolute-git-dir")?;
    let id = identity::id_in(&private, true)?.ok_or("missing worktree identity")?;
    // Drop the scratch directory before commit-tree or ref publication.
    let capture = || {
        scratch::with_index(&private, "snapshot-index", |index| {
            worktree_tree(git, dir, &private, index)
        })
    };
    let paired = require_index || std::env::var("AGENTIC_GIT_BACKUP_INDEX").as_deref() == Ok("1");
    // 3. Δb: omit `-p HEAD` when HEAD is unborn (parented form fatals on a
    //    first-commit repo — exactly when the net matters most).
    let read_head = |args: &[&str]| {
        let out = git_bypass(git)
            .arg("-C")
            .arg(dir)
            .args(args)
            .output()
            .map_err(|e| format!("read HEAD: {e}"))?;
        match (out.status.code(), out.stdout.is_empty()) {
            (Some(0), false) => Ok(Some(out.stdout)),
            (Some(1), true) => Ok(None),
            _ => Err("cannot verify HEAD before saving".to_string()),
        }
    };
    let head_commit = || {
        read_head(&["rev-parse", "--verify", "-q", "HEAD"])
            .map(|raw| raw.map(|v| String::from_utf8_lossy(&v).trim().to_owned()))
    };
    let head_sha = head_commit()?;
    // A branch change need not move the commit. Keep raw branch bytes so
    // names that aren't UTF-8 remain distinct. No real index lock for reads.
    let observe = || {
        let branch = read_head(&["symbolic-ref", "-q", "HEAD"])?;
        if head_sha.is_none() && branch.is_none() {
            return Err("cannot identify HEAD before saving".to_owned());
        }
        Ok((branch, index::observe(&private)?))
    };
    let observed = matches!(op_slug, "save" | "checkpoint")
        .then(observe)
        .transpose()?;

    // The two Git pipelines use distinct private indexes. Join both before
    // publishing a ref, even if one fails. Never spawn for ordinary snapshots.
    let (tree, backup) = if paired {
        let head = head_sha.as_deref().ok_or("index backup requires HEAD")?;
        std::thread::scope(|scope| -> Result<_, String> {
            let worker = std::thread::Builder::new()
                .spawn_scoped(scope, || index::backup(git, dir, &private, head, &id))
                .map_err(|e| format!("start index backup: {e}"))?;
            let tree = capture();
            let staged = worker.join().map_err(|_| "index backup worker failed")??;
            Ok((tree?, Some(staged)))
        })?
    } else {
        (capture()?, None)
    };

    // Δd: force author/committer date to NOW, overriding any ambient
    // GIT_AUTHOR_DATE/GIT_COMMITTER_DATE (our OWN test fixtures set such
    // vars) so a brand-new snapshot never looks pre-expired to the
    // amortized prune below. `GIT_AUTHOR_DATE`/`GIT_COMMITTER_DATE` use
    // git's strict "ident date" grammar, NOT the free-form `--date`
    // approxidate parser — the literal `now` is rejected there
    // (`fatal: invalid date format: now`), so this spells it out as
    // `@<unix-epoch> +0000` (UTC), which that grammar does accept.
    let mut commit_cmd = git_bypass(git);
    commit_cmd
        .arg("-C")
        .arg(dir)
        // Force a self-contained identity: `commit-tree` REQUIRES an
        // author+committer, and a fresh CI runner / container / un-configured
        // machine has no git `user.name`/`user.email` — there, the snapshot's
        // commit-tree would silently fail (fail-open → NO safety net) exactly
        // where the recovery layer is supposed to work. A fixed identity makes
        // snapshots environment-independent. (Dates are forced below.)
        .env("GIT_AUTHOR_NAME", "agentic-git")
        .env("GIT_AUTHOR_EMAIL", "agentic-git@localhost")
        .env("GIT_COMMITTER_NAME", "agentic-git")
        .env("GIT_COMMITTER_EMAIL", "agentic-git@localhost")
        .env("GIT_AUTHOR_DATE", now_ident_date())
        .env("GIT_COMMITTER_DATE", now_ident_date())
        .arg("commit-tree")
        .arg(&tree);
    if let Some(ref parent) = head_sha {
        commit_cmd.arg("-p").arg(parent);
    }
    if let Some(backup) = backup {
        commit_cmd.arg("-p").arg(backup);
    }
    commit_cmd.args([
        "-m",
        &format!("{op_slug} snapshot\n\nAgentic-Worktree: {id}"),
    ]);
    let commit_out = commit_cmd
        .output()
        .map_err(|e| format!("spawn `commit-tree`: {e}"))?;
    if !commit_out.status.success() {
        return Err(format!(
            "`commit-tree` failed: {}",
            String::from_utf8_lossy(&commit_out.stderr).trim()
        ));
    }
    let commit_sha = String::from_utf8_lossy(&commit_out.stdout)
        .trim()
        .to_string();
    if commit_sha.is_empty() {
        return Err("`commit-tree` produced no commit SHA".to_string());
    }

    // 4. `update-ref` into a unique, ref-name-safe slot.
    let utc_ts = chrono::Utc::now().format("%Y%m%dT%H%M%SZ").to_string();
    // Compare-and-create. A concurrent writer can win after the listing.
    for _ in 0..32 {
        let refname =
            unique_ref_name(git, dir, who, &utc_ts, op_slug).ok_or("no free snapshot ref slot")?;
        if let Some(before) = &observed {
            if head_commit()? != head_sha || &observe()? != before {
                return Err(
                    "HEAD or index changed during capture. Pause other writers and retry.".into(),
                );
            }
        }
        let update = git_bypass(git)
            .arg("-C")
            .arg(dir)
            .args(["update-ref", "--no-deref", &refname, &commit_sha, ""])
            .output()
            .map_err(|e| format!("spawn update-ref: {e}"))?;
        if update.status.success() {
            // Keep the OID we actually published. A later ref lookup could
            // see a concurrent update instead of this restore's backup.
            return Ok(PublishedSnapshot {
                refname,
                oid: commit_sha,
                paired,
            });
        }
        if !ref_exists(git, dir, &refname) {
            return Err(format!(
                "update-ref failed: {}",
                String::from_utf8_lossy(&update.stderr)
            ));
        }
    }
    Err("snapshot ref allocation contention".into())
}

/// `<who>` is ref-name-safe by construction (agent name already
/// charset-validated, or the literal `noagent`); `<seq>` disambiguates the
/// rare same-second collision.
fn snapshot_ref_name(who: &str, utc_ts: &str, seq: u64, op_slug: &str) -> String {
    format!("{SNAPSHOT_REF_PREFIX}{who}/{utc_ts}-{seq}-{op_slug}")
}

fn ref_exists(git: &str, dir: &Path, refname: &str) -> bool {
    git_bypass(git)
        .arg("-C")
        .arg(dir)
        .args(["rev-parse", "--verify", "--quiet", refname])
        .output()
        .map(|o| o.status.success())
        .unwrap_or(false)
}

/// Allocate the first free `<seq>` in the `(who, <utc-ts>)` bucket. A seq is
/// taken by ANY op slug there, not just by `op_slug`: `resolve_restore_target`
/// orders on `(<utc-ts>, <seq>)`, so two ops that share a seq in one bucket tie
/// and the winner falls out of `for-each-ref` order instead of creation order.
/// One listing of the bucket answers every seq; an unreadable listing yields an
/// empty set, degrading to the previous first-free-for-this-slug behaviour.
///
/// List-then-`update-ref`, with no global lock: two allocations that genuinely
/// overlap in time can both see the same seq free and both take it, whatever
/// `who` they run as. That is unchanged from the probe-then-write it replaces,
/// and serialising allocation is deliberately out of scope here.
fn unique_ref_name(
    git: &str,
    dir: &Path,
    who: &str,
    utc_ts: &str,
    op_slug: &str,
) -> Option<String> {
    let listed = git_bypass(git)
        .arg("-C")
        .arg(dir)
        .args([
            "for-each-ref",
            "--format=%(refname)",
            &format!("{SNAPSHOT_REF_PREFIX}{who}/{utc_ts}-*"),
        ])
        .output()
        .ok()
        .filter(|o| o.status.success())
        .map(|o| String::from_utf8_lossy(&o.stdout).into_owned())
        .unwrap_or_default();
    let taken: HashSet<u64> = listed
        .lines()
        .map(|refname| snapshot_order_key(refname).1)
        .collect();
    (0..1000u64)
        .find(|seq| !taken.contains(seq))
        .map(|seq| snapshot_ref_name(who, utc_ts, seq, op_slug))
}

/// Parse `who`/`op` back out of a snapshot ref's own name (authoritative —
/// we control the format). `None` if `refname` isn't one of ours.
fn parse_snapshot_ref(refname: &str) -> Option<(String, String)> {
    let rest = refname.strip_prefix(SNAPSHOT_REF_PREFIX)?;
    let (who, tail) = rest.split_once('/')?;
    // tail = "<utc-ts>-<seq>-<op-slug>"; op-slug may itself contain dashes
    // (`cherry-pick`), so split only the first two.
    let mut parts = tail.splitn(3, '-');
    let _ts = parts.next()?;
    let _seq = parts.next()?;
    let op = parts.next()?;
    Some((who.to_string(), op.to_string()))
}

/// The `<utc-ts>` and `<seq>` fields of a snapshot ref, compared as a pair to
/// break a same-second committer-date tie.
///
/// Contract for the ref names we create: `<utc-ts>` is a fixed-width
/// `%Y%m%dT%H%M%SZ` UTC stamp, so comparing it as a string is chronological,
/// and `<seq>` is allocated across the whole `(who, <utc-ts>)` bucket by
/// `unique_ref_name`, whatever the op slug. For allocations that happen one
/// after another, `(ts, seq)` is therefore creation order within a bucket, and
/// orders exactly as `<seq>` alone did; across buckets `<seq>` alone is not,
/// because it restarts at 0 in each new one. Allocations that genuinely overlap
/// can still land on the same seq (`unique_ref_name` takes no lock), and such a
/// pair ties here.
fn snapshot_order_key(refname: &str) -> (&str, u64) {
    let Some(rest) = refname.strip_prefix(SNAPSHOT_REF_PREFIX) else {
        return ("", 0);
    };
    let Some((_who, tail)) = rest.split_once('/') else {
        return ("", 0);
    };
    let mut parts = tail.splitn(3, '-');
    let ts = parts.next().unwrap_or("");
    let seq = parts.next().and_then(|s| s.parse().ok()).unwrap_or(0);
    (ts, seq)
}

// ── CLI surface (list / prune) ──────────────────────────────────────────

pub(crate) struct SnapshotRow {
    pub(crate) refname: String,
    pub(crate) when: String,
    pub(crate) op: String,
    pub(crate) who: String,
    pub(crate) subject: String,
    pub(crate) oid: String,
    pub(crate) parents: String,
    pub(crate) origin: String,
}

pub(crate) fn list_snapshots(git: &str, dir: &Path) -> Result<Vec<SnapshotRow>, String> {
    read_snapshots(git, dir, false)
}

// The short list and an unqualified restore must agree on membership and order.
pub(crate) fn keep_current(
    git: &str,
    dir: &Path,
    rows: &mut Vec<SnapshotRow>,
) -> Result<(), String> {
    let id = worktree_id(git, dir, false)?;
    rows.retain(|row| id.as_ref() == Some(&row.origin));
    rows.sort_by(|a, b| {
        b.when
            .cmp(&a.when)
            .then_with(|| snapshot_order_key(&b.refname).cmp(&snapshot_order_key(&a.refname)))
    });
    Ok(())
}

// Pinned previews and restore must agree on the original objects.
fn object_reader(git: &str, original: bool) -> Command {
    let mut cmd = git_bypass(git);
    if original {
        cmd.env("GIT_NO_REPLACE_OBJECTS", "1");
    }
    cmd
}

fn read_snapshots(git: &str, dir: &Path, original: bool) -> Result<Vec<SnapshotRow>, String> {
    snapshot_rows(git, dir, original, SNAPSHOT_REF_PREFIX)
}

fn snapshot_rows(
    git: &str,
    dir: &Path,
    original: bool,
    prefix: &str,
) -> Result<Vec<SnapshotRow>, String> {
    let out = object_reader(git, original)
        .arg("-C")
        .arg(dir)
        .args([
            "for-each-ref",
            "--format=%(refname)%09%(committerdate:iso-strict)%09%(objectname)%09%(parent)%09%(trailers:key=Agentic-Worktree,valueonly,separator=%x2C)%09%(subject)",
            prefix,
        ])
        .output()
        .map_err(|e| format!("spawn `for-each-ref`: {e}"))?;
    if !out.status.success() {
        return Err(format!(
            "`for-each-ref` failed: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        ));
    }
    let mut rows = Vec::new();
    for line in String::from_utf8_lossy(&out.stdout).lines() {
        let mut parts = line.splitn(6, '\t');
        let refname = parts.next().unwrap_or_default().to_string();
        let when = parts.next().unwrap_or_default().to_string();
        let oid = parts.next().unwrap_or_default().to_string();
        let parents = parts.next().unwrap_or_default().to_string();
        let origin = parts.next().unwrap_or_default().to_string();
        let subject = parts.next().unwrap_or_default().to_string();
        let (who, op) = parse_snapshot_ref(&refname).unwrap_or_default();
        rows.push(SnapshotRow {
            refname,
            when,
            op,
            who,
            subject,
            oid,
            parents,
            origin,
        });
    }
    Ok(rows)
}

// ── Restore (one-command recovery — issue #4 P2 follow-up) ───────────────

#[derive(Clone, Copy, Default, PartialEq, Eq)]
pub(crate) enum RestoreMode {
    #[default]
    Worktree,
    Staged,
    IndexOnly,
}

/// Options for [`restore_snapshot`]. Hand-built (no clap) — mirrors the rest
/// of this crate's dependency discipline.
#[derive(Default)]
pub(crate) struct RestoreOpts<'a> {
    /// Explicit snapshot ref, or `None` to auto-resolve (the only one / the
    /// newest with `--yes`).
    pub(crate) target_ref: Option<&'a str>,
    /// Proceed with the newest when several snapshots exist (else the caller
    /// gets [`RestoreError::Ambiguous`] and must choose — we never guess).
    pub(crate) assume_yes: bool,
    /// The full snapshot OID reported by a previous inventory.
    pub(crate) expect_oid: Option<&'a str>,
    /// Pins a saved task, never the destination. Rechecked before writes.
    pub(crate) receipt: Option<&'a Path>,
    pub(crate) mode: RestoreMode,
    /// Agent name for the pre-restore safety snapshot's `who` slot.
    pub(crate) agent: &'a str,
    pub(crate) preview: Option<Preview>,
    pub(crate) apply_json: bool,
    pub(crate) with_plan_id: bool,
    pub(crate) expect_plan: Option<&'a str>,
    pub(crate) verbose: bool,
}

impl RestoreOpts<'_> {
    // JSON plans are consumed by --expect-oid, so both read original objects.
    fn original_objects(&self) -> bool {
        self.expect_oid.is_some() || self.receipt.is_some() || self.preview == Some(Preview::Json)
    }
}

pub(crate) struct RestoreOutcome {
    pub(crate) row: SnapshotRow,
    pub(crate) repo: PathBuf,
    pub(crate) mode: RestoreMode,
    pub(crate) paths: Vec<Vec<u8>>,
    pub(crate) pre_restore: Option<PublishedSnapshot>,
    pub(crate) plan_id: Option<String>,
}

pub(crate) enum RestoreError {
    /// No snapshot refs exist at all.
    NoSnapshots,
    /// The ref is not under `refs/agentic-git/snapshots/` — restore only ever
    /// reads from our own snapshots, never an arbitrary branch/tag.
    NotOurRef(String),
    /// A well-formed snapshot ref that doesn't resolve.
    NoSuchSnapshot(String),
    /// Ref still exists, but no longer refers to the object the caller reviewed.
    OidMismatch { expected: String, actual: String },
    /// The destination no longer matches the reviewed plan.
    PlanChanged,
    /// Several snapshots and no explicit ref / `--yes`: refuse to guess.
    /// Carries the candidates (newest first) for the caller to display.
    Ambiguous(Vec<SnapshotRow>),
    /// Always refuse a restore that could not first preserve local work.
    PreRestoreFailed(String),
    /// A git plumbing step failed.
    Git(String),
}

fn check_restore_env() -> Result<(), RestoreError> {
    check_worktree_env("restoring a worktree").map_err(RestoreError::Git)
}

pub(crate) fn check_worktree_env(operation: &str) -> Result<(), String> {
    // A surrounding hook can point Git elsewhere even with an explicit -C.
    for name in [
        "GIT_DIR",
        "GIT_COMMON_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
    ] {
        if std::env::var_os(name).is_some() {
            return Err(format!("unset {name} before {operation}"));
        }
    }
    Ok(())
}

/// Restore the working tree from a snapshot — the one-command form of the
/// documented `git checkout <snapshot-ref> -- .`. **Non-destructive**: writes
/// the snapshot's paths back, but never deletes files created after it. Takes
/// a pre-restore safety snapshot first (so the restore itself is undoable).
pub(crate) fn restore_snapshot(
    git: &str,
    dir: &Path,
    opts: &RestoreOpts,
) -> Result<RestoreOutcome, RestoreError> {
    checked_restore(git, dir, opts, None)
}

fn prepare_restore(
    git: &str,
    dir: &Path,
    opts: &RestoreOpts,
    review: Option<&review::Review>,
) -> Result<(RestoreOutcome, String), RestoreError> {
    check_restore_env()?;
    let caller = access::target(git, dir, "snapshots restore").map_err(RestoreError::Git)?;
    let (root, actor) = match caller {
        Some(target) => (target.root, target.agent),
        None => (
            git_path(git, dir, "--show-toplevel").map_err(RestoreError::Git)?,
            opts.agent.to_owned(),
        ),
    };
    let row = resolve_restore_target(git, &root, opts)?;
    // Use the resolved object and worktree throughout, including the report.
    let mut result = RestoreOutcome {
        row,
        repo: root,
        mode: opts.mode,
        paths: Vec::new(),
        pre_restore: None,
        plan_id: None,
    };
    let dir = &result.repo;
    let original = opts.original_objects();
    let staged = opts.mode == RestoreMode::Staged;
    if opts.mode != RestoreMode::IndexOnly {
        result.paths = restore_changed_paths(git, dir, &result.row.oid, original, staged)
            .map_err(RestoreError::Git)?;
    }
    if let Some(review) = review {
        review.check(&result)?;
    }
    // Reject stale plans before a safety snapshot, index.lock, or even a
    // no-op. Index-only paths are a pure diff of the pinned parents and HEAD.
    if opts.with_plan_id || opts.expect_plan.is_some() {
        let id = review::plan_id(git, &result)?;
        if opts.expect_plan.is_some_and(|expected| expected != id) {
            return Err(RestoreError::PlanChanged);
        }
        result.plan_id = Some(id);
    }
    Ok((result, actor))
}

fn checked_restore(
    git: &str,
    dir: &Path,
    opts: &RestoreOpts,
    review: Option<&review::Review>,
) -> Result<RestoreOutcome, RestoreError> {
    let (mut result, actor) = prepare_restore(git, dir, opts, review)?;
    let dir = &result.repo;
    if opts.mode == RestoreMode::IndexOnly {
        result.paths = index::apply(git, dir, &result.row, opts.preview.is_some())
            .map_err(RestoreError::Git)?;
        return Ok(result);
    }

    if opts.preview.is_some() || result.paths.is_empty() {
        return Ok(result);
    }

    // Preserve local edits before overwriting files. A failed capture must
    // stop the restore before running the first Git write.
    if !is_clean(git, dir) {
        result.pre_restore = Some(
            publish_snapshot(git, dir, &actor, "restore")
                .map_err(RestoreError::PreRestoreFailed)?,
        );
    }

    // Git status and a large safety capture may both take time. Check the
    // reviewed destination again after that gap, including a change in the
    // set of paths. Keep any completed backup if this second check fails.
    if opts.expect_plan.is_some() || review.is_some() {
        prepare_restore(git, dir, opts, review)?;
    }
    let pathspec = join_nul(&result.paths);
    let mut restore = object_reader(git, opts.original_objects());
    restore
        .arg("-C")
        .arg(dir)
        .args(["restore", "--source", &result.row.oid, "--worktree"]);
    if opts.mode == RestoreMode::Staged {
        restore.arg("--staged");
    }
    restore.args(["--pathspec-from-file=-", "--pathspec-file-nul"]);
    stat::restore(
        git,
        dir,
        &result.paths,
        opts.mode == RestoreMode::Staged,
        |index| {
            if let Some(index) = index {
                restore.env("GIT_INDEX_FILE", index);
            }
            run_pathspec_stdin(&mut restore, &pathspec, "restore")
        },
    )
    .map_err(RestoreError::Git)?;
    Ok(result)
}

fn resolve_restore_target(
    git: &str,
    dir: &Path,
    opts: &RestoreOpts,
) -> Result<SnapshotRow, RestoreError> {
    let saved = opts
        .receipt
        .map(|file| receipt::Receipt::read(file, dir))
        .transpose()
        .map_err(RestoreError::Git)?;
    let target = saved
        .as_ref()
        .map(|r| r.refname.as_str())
        .or(opts.target_ref);
    let mut rows = match restore_candidates(git, dir, target, opts.original_objects()) {
        // An unsigned record can contain arbitrary text. Don't echo its
        // missing ref into the child's stderr or the owner's task log.
        Err(RestoreError::NoSuchSnapshot(_)) if saved.is_some() => {
            return Err(RestoreError::Git(
                "receipt snapshot not found. Check the task record and snapshot list.".into(),
            ));
        }
        found => found?,
    };
    if rows.len() > 1 && !opts.assume_yes {
        return Err(RestoreError::Ambiguous(rows));
    }
    let row = rows.remove(0);
    // Compare once, after enforcing worktree ownership and before diff, safety
    // snapshot, or index.lock. Both restore paths use only this resolved OID.
    if let Some(expected) = saved.as_ref().map(|r| r.oid.as_str()).or(opts.expect_oid) {
        if !row.oid.eq_ignore_ascii_case(expected) {
            return Err(RestoreError::OidMismatch {
                expected: expected.to_owned(),
                actual: row.oid,
            });
        }
    }
    if let Some(receipt) = saved {
        receipt.check(git, dir, &row).map_err(RestoreError::Git)?;
    }
    Ok(row)
}

fn restore_candidates(
    git: &str,
    dir: &Path,
    target_ref: Option<&str>,
    original: bool,
) -> Result<Vec<SnapshotRow>, RestoreError> {
    if let Some(r) = target_ref {
        if !r.starts_with(SNAPSHOT_REF_PREFIX) {
            return Err(RestoreError::NotOurRef(r.to_string()));
        }
    }
    let mut rows = read_snapshots(git, dir, original).map_err(RestoreError::Git)?;
    if let Some(r) = target_ref {
        rows.retain(|row| row.refname == r);
        if rows.is_empty() {
            return Err(RestoreError::NoSuchSnapshot(r.to_string()));
        }
    }
    if rows.is_empty() {
        return Err(RestoreError::NoSnapshots);
    }
    keep_current(git, dir, &mut rows).map_err(RestoreError::Git)?;
    if rows.is_empty() {
        return Err(RestoreError::Git(
            "no matching worktree snapshot; foreign or legacy snapshots require manual inspection with git show".into(),
        ));
    }
    Ok(rows)
}

/// Paths the restore will write: everything in the snapshot that differs from
/// the current working tree, EXCLUDING paths added since the snapshot (`A` —
/// newer files we must never delete). Because the snapshot committed untracked
/// files into its tree (`add -A`), a file lost from the working tree shows up
/// here as `D` and is recovered. `-z` keeps paths with spaces/newlines intact;
/// each path is kept as RAW BYTES (never lossily decoded) so a non-UTF-8
/// filename round-trips unchanged into the pathspec fed back to git.
fn restore_changed_paths(
    git: &str,
    dir: &Path,
    oid: &str,
    original: bool,
    staged: bool,
) -> Result<Vec<Vec<u8>>, String> {
    let command = || {
        let mut c = object_reader(git, original);
        c.env("GIT_OPTIONAL_LOCKS", "0")
            .arg("-C")
            .arg(dir)
            .args(["-c", "diff.autoRefreshIndex=true"]);
        c
    };
    let mut paths = stat::view(git, dir, |index, _| {
        diff_paths(command().env("GIT_INDEX_FILE", index), oid, false)
    })?;
    if staged {
        // The worktree may already match when the real index still differs.
        paths.extend(diff_paths(&mut command(), oid, true)?);
        paths.sort_unstable();
        paths.dedup();
    }
    if destination::check(git, dir, &paths, staged)? {
        // Git reports files missing from the real index as deleted even if
        // a prior worktree-only restore put them back. Compare with a private
        // source index so Git itself handles modes, filters and symlinks.
        let private = git_path(git, dir, "--absolute-git-dir")?;
        let actual = scratch::with_index(&private, "compare", |index| {
            compare_source_index(command, oid, index)
        })?;
        paths.retain(|p| actual.contains(p));
    }
    Ok(paths)
}

fn compare_source_index(
    command: impl Fn() -> Command,
    oid: &str,
    index: &Path,
) -> Result<HashSet<Vec<u8>>, String> {
    let compare = || {
        let mut cmd = command();
        cmd.env("GIT_INDEX_FILE", index).args([
            "-c",
            "core.splitIndex=false",
            "-c",
            "core.sparseCheckout=false",
        ]);
        cmd
    };
    let out = compare()
        .args(["read-tree", oid])
        .output()
        .map_err(|e| e.to_string())?;
    if !out.status.success() {
        return Err(format!(
            "compare snapshot: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        ));
    }
    Ok(diff_paths(&mut compare(), oid, false)?
        .into_iter()
        .collect())
}

fn diff_paths(cmd: &mut Command, oid: &str, cached: bool) -> Result<Vec<Vec<u8>>, String> {
    cmd.arg("diff");
    if cached {
        cmd.arg("--cached");
    }
    let out = cmd
        // A gitlink stores only a nested commit ID. A worktree restore must
        // leave the nested checkout alone, even when it is untracked here.
        .args([
            "--name-status",
            "--no-renames",
            "--ignore-submodules=all",
            "-z",
            oid,
            "--",
            ".",
        ])
        .output()
        .map_err(|e| format!("spawn `diff`: {e}"))?;
    if !out.status.success() {
        return Err(format!(
            "`diff` failed: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        ));
    }
    // `-z --name-status --no-renames` emits `<status>\0<path>\0` per entry.
    let mut tokens = out.stdout.split(|&b| b == 0).filter(|t| !t.is_empty());
    let mut paths = Vec::new();
    while let (Some(status), Some(path)) = (tokens.next(), tokens.next()) {
        if status.first() == Some(&b'A') {
            continue;
        }
        if !is_management_path(path) {
            paths.push(path.to_vec());
        }
    }
    Ok(paths)
}

/// NUL-join pathspecs for `--pathspec-file-nul` (each entry terminated by NUL).
fn join_nul(paths: &[Vec<u8>]) -> Vec<u8> {
    let mut buf = Vec::new();
    for p in paths {
        buf.extend_from_slice(p);
        buf.push(0);
    }
    buf
}

/// Feed `pathspec_nul` (NUL-separated raw path bytes) to a git command on
/// stdin via `--pathspec-from-file=- --pathspec-file-nul`. This is the whole
/// reason restore does NOT pass paths as argv: a large snapshot (a generated
/// tree, a vendored dir — 10k+ files) would blow `ARG_MAX` (`E2BIG`) and
/// restore ZERO files, exactly when recovery matters most. stdin has no such
/// limit and one invocation handles any count. (fugu PR #10 review: repro'd
/// with 60k paths.)
fn run_pathspec_stdin(cmd: &mut Command, pathspec_nul: &[u8], label: &str) -> Result<(), String> {
    cmd.env("GIT_LITERAL_PATHSPECS", "1");
    let out = run_with_input(cmd, pathspec_nul, label)?;
    if !out.status.success() {
        return Err(format!(
            "`{label}` failed: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        ));
    }
    Ok(())
}

/// Drain Git's output while streaming paths, including for large batches of
/// ignored files where both pipe buffers can fill before the input is consumed.
fn run_with_input(
    cmd: &mut Command,
    input: &[u8],
    label: &str,
) -> Result<std::process::Output, String> {
    use std::io::Write;
    use std::process::Stdio;
    let mut child = cmd
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|e| format!("spawn `{label}`: {e}"))?;
    let mut stdin = child
        .stdin
        .take()
        .ok_or_else(|| format!("`{label}`: no stdin pipe"))?;
    std::thread::scope(|scope| {
        let writer = scope.spawn(move || stdin.write_all(input));
        let output = child
            .wait_with_output()
            .map_err(|e| format!("`{label}` wait: {e}"))?;
        let write = writer
            .join()
            .map_err(|_| format!("`{label}` input worker failed"))?;
        write.map_err(|e| {
            format!(
                "`{label}` write stdin: {e} {}",
                String::from_utf8_lossy(&output.stderr).trim()
            )
        })?;
        Ok(output)
    })
}

// ── Push guard (Δa v5) ──────────────────────────────────────────────────

/// Δa v5 — two cheap layers, re-scoped after 4 rounds of "another refspec
/// spelling evades the parser" (see the issue's Design v5 for the full
/// rationale on why this does NOT attempt to be an exfiltration boundary —
/// it stops accidental/casual-explicit leaks, which is all a same-uid,
/// bypassable-by-construction shim can honestly claim). Returns an
/// actionable deny reason (tagged `SNAPSHOT_REF_PUSH`), or `None` to allow.
pub(crate) fn snapshot_push_violation(args: &[String], worktree: &str) -> Option<String> {
    // Layer 1 — text: any refspec side containing the substring
    // `agentic-git/` (after stripping a leading `+`), or `--mirror`.
    if push_carries_mirror(args) {
        return Some(
            "SNAPSHOT_REF_PUSH: `--mirror` pushes EVERY ref, including the agentic-git \
             snapshot namespace — push an explicit refspec of your own branch instead."
                .to_string(),
        );
    }
    for side in push_refspec_sides(args) {
        if side.contains("agentic-git/") {
            return Some(format!(
                "SNAPSHOT_REF_PUSH: refspec `{side}` references the agentic-git snapshot \
                 namespace (refs/agentic-git/…) — snapshot refs are a local safety net, not \
                 for a shared remote. Drop it from the refspec and retry."
            ));
        }
    }

    // Layer 2 — commit: any resolvable src whose commit tip IS a snapshot
    // (launder-into-branch, `^{}`/`~0` peels, a raw snapshot SHA typed
    // directly). Skipped entirely (never a false negative vs. layer 1) when
    // real git can't run at all, or when there are no snapshot refs yet.
    let git = resolve_real_git();
    let snapshot_tips = snapshot_tip_shas(&git, worktree);
    if snapshot_tips.is_empty() {
        return None;
    }
    for src in push_refspec_srcs(args) {
        if let Some(sha) = resolve_commit(&git, worktree, &src) {
            if snapshot_tips.contains(&sha) {
                return Some(format!(
                    "SNAPSHOT_REF_PUSH: push source `{src}` resolves to a snapshot commit \
                     ({sha}) — snapshot content is a local safety net, not for a shared \
                     remote. Push your own branch content instead."
                ));
            }
        }
    }
    None
}

fn push_carries_mirror(args: &[String]) -> bool {
    args.iter().skip(1).any(|a| match a.strip_prefix("--") {
        Some(name) if !name.is_empty() => "mirror".starts_with(name),
        _ => false,
    })
}

/// Every refspec SIDE (both halves of a `src:dst` positional, or the bare
/// token when there is no `:`), leading `+` stripped. Flags are skipped.
fn push_refspec_sides(args: &[String]) -> Vec<String> {
    args.iter()
        .skip(1)
        .filter(|a| !a.starts_with('-'))
        .flat_map(|a| {
            let a = a.strip_prefix('+').unwrap_or(a);
            a.split(':').map(str::to_string).collect::<Vec<_>>()
        })
        .collect()
}

/// The SRC half of every positional refspec (before the first `:`, or the
/// whole token when there is no `:`), leading `+` stripped, empty (a
/// delete-form `:dst`) skipped.
fn push_refspec_srcs(args: &[String]) -> Vec<String> {
    args.iter()
        .skip(1)
        .filter(|a| !a.starts_with('-'))
        .filter_map(|a| {
            let a = a.strip_prefix('+').unwrap_or(a);
            let src = a.split(':').next().unwrap_or(a);
            if src.is_empty() {
                None
            } else {
                Some(src.to_string())
            }
        })
        .collect()
}

fn resolve_commit(git: &str, worktree: &str, src: &str) -> Option<String> {
    let spec = format!("{src}^{{commit}}");
    let out = git_bypass(git)
        .args(["-C", worktree, "rev-parse", "--verify", &spec])
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let sha = String::from_utf8_lossy(&out.stdout).trim().to_string();
    if sha.is_empty() {
        None
    } else {
        Some(sha)
    }
}

fn snapshot_tip_shas(git: &str, worktree: &str) -> HashSet<String> {
    let out = git_bypass(git)
        .args([
            "-C",
            worktree,
            "for-each-ref",
            "--format=%(objectname)",
            "refs/agentic-git/",
        ])
        .output();
    match out {
        Ok(o) if o.status.success() => String::from_utf8_lossy(&o.stdout)
            .lines()
            .map(str::trim)
            .filter(|l| !l.is_empty())
            .map(str::to_string)
            .collect(),
        _ => HashSet::new(),
    }
}

#[cfg(test)]
#[allow(clippy::unwrap_used, clippy::expect_used)]
mod tests;
