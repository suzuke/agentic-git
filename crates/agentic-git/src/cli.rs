//! agentic-git session mode — the CLI surface reached when argv[0] does NOT
//! look like `git` (see `is_git_invocation` in `main.rs`). This absorbs the
//! **minimal** orchestrator role for a standalone user: provisioning a
//! worktree, a signed binding, and hooks, then launching the agent inside the
//! guarded session (see `agentic-git` issue #1 — this module implements that
//! design literally; do not re-derive it from first principles here).
//!
//! Subcommands: `run`, `recover`, `snapshots`, `version`. Anything else — including no subcommand —
//! is a hard `exit(2)` with usage (Δ1): CLI mode never silently falls back to
//! shim behavior.

mod checkpoint;
mod compact;
mod dispatch;
mod install;
pub(crate) use install::protect_commit;
mod marker;
mod recover;
mod repair;
mod save;
mod session;
mod triage;

use crate::{output, snapshot::drafts};

use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::process::Command;

use super::snapshot::{Preview, RestoreMode, RestoreOpts};
use agentic_git_core::{binding, integrity_core};

pub fn cli_main() -> ! {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("run") => run_cmd(&args[1..]),
        Some("drafts") if args.get(1).is_some_and(|s| s == "triage") => {
            std::process::exit(triage::run(&args[2..]))
        }
        Some("drafts") if args.get(1).is_some_and(|s| s == "repair") => {
            std::process::exit(repair::run(&args[2..]))
        }
        Some("drafts") if args.get(1).is_some_and(|s| s == "status") => {
            std::process::exit(dispatch::status(&args[2..]))
        }
        Some("drafts") => std::process::exit(drafts::command(&args[1..])),
        Some("__draft-commit") if args.len() == 1 => std::process::exit(drafts::commit_hook()),
        Some("recover") => std::process::exit(recover::run(&args[1..])),
        Some("snapshots") => snapshots_cmd(&args[1..]),
        Some("version") => {
            println!("agentic-git {} (cli)", env!("CARGO_PKG_VERSION"));
            std::process::exit(0);
        }
        Some(other) => {
            print_usage(Some(other));
            std::process::exit(2);
        }
        None => {
            print_usage(None);
            std::process::exit(2);
        }
    }
}

fn print_usage(bad: Option<&str>) {
    match bad {
        Some(cmd) => eprintln!("agentic-git: unknown subcommand `{cmd}`"),
        None => eprintln!("agentic-git: no subcommand given"),
    }
    eprintln!(
        "Usage:\n  \
         agentic-git run [--agent <name>] [--branch <branch>] [--base <ref>] [--protect-drafts [--retry-from <file> --expect-head <oid>]] [--checkpoint] [--checkpoint-file <path>] [--no-summary] -- <cmd...>\n  \
         agentic-git run --agent <name> --branch <branch> --protect-drafts --retry-from <file> --expect-head <oid> --retry-once <job> --expect-tree <oid> [--after-repair <id>] --checkpoint-file <new> [--no-summary] -- <cmd...>\n  \
         agentic-git drafts status --job <job> [--json]\n  \
         agentic-git drafts check [--json]\n  \
         agentic-git drafts triage --agent <name> --branch <branch> --retry-from <file> --expect-head <oid> [--expect-tree <oid>] [--json]\n  \
         agentic-git drafts repair --agent <name> --branch <branch> --retry-from <file> --expect-head <oid> [--expect-tree <oid>] (--dry-run | (--apply | --verify-backup | --rollback) --expect-plan <id>) [--json]\n  \
         agentic-git recover [--repo <path>]\n  \
         agentic-git snapshots doctor [--verbose | --json]\n  \
         agentic-git snapshots save [--repo <path>] [--json]\n  \
         agentic-git snapshots list [--repo <path>] [--verbose | --json]\n  \
         agentic-git snapshots restore [<snapshot-ref> [--expect-oid <oid>]] [--repo <path>] [--yes] [--staged | --index-only] [--dry-run [--json [--with-plan-id]] | --apply --json [--expect-plan <id>]] [--verbose]\n  \
         agentic-git snapshots restore --receipt <file> [--repo <path>] [--staged | --index-only] --json (--dry-run | --apply --expect-plan <id>)\n  \
         agentic-git snapshots prune [--older-than <N>d] [--repo <path>]\n  \
         agentic-git version\n\n\
         To use the shim, invoke via <home>/bin/git (see README)."
    );
}

// ── `snapshots` (issue #4 P2 recovery layer) ────────────────────────────

fn print_snapshots_usage() {
    eprintln!(
        "Usage:\n  \
         agentic-git snapshots doctor [--verbose | --json]\n  \
         agentic-git snapshots save [--repo <path>] [--json]\n  \
         agentic-git snapshots list [--repo <path>] [--verbose | --json]\n  \
         agentic-git snapshots restore [<snapshot-ref> [--expect-oid <oid>]] [--repo <path>] [--yes] [--staged | --index-only] [--dry-run [--json [--with-plan-id]] | --apply --json [--expect-plan <id>]] [--verbose]\n  \
         agentic-git snapshots restore --receipt <file> [--repo <path>] [--staged | --index-only] --json (--dry-run | --apply --expect-plan <id>)\n  \
         agentic-git snapshots prune [--older-than <N>d] [--repo <path>]\n\n\
         Only snapshots from this worktree can be restored. Use --dry-run to preview or --dry-run --json for a JSON plan.\n  \
         --expect-oid requires an explicit ref and the full object ID from snapshots list --json.\n  \
         --receipt selects the saved ref and OID. Preview returns a plan ID required for apply.\n  \
         Use --with-plan-id on a JSON preview, then --expect-plan <id> on apply to reject changes.\n  \
         --yes selects the newest matching snapshot. --staged also updates the index.\n  \
         --index-only restores a saved index without changing files."
    );
}

fn snapshots_cmd(args: &[String]) -> ! {
    match args.first().map(String::as_str) {
        Some("doctor") => {
            let (json, verbose) = match &args[1..] {
                [] => (false, false),
                [arg] if arg == "--json" => (true, false),
                [arg] if arg == "--verbose" => (false, true),
                _ => {
                    print_snapshots_usage();
                    std::process::exit(2);
                }
            };
            std::process::exit(i32::from(!super::snapshot::doctor::run(json, verbose)));
        }
        Some("save") => std::process::exit(save::run(&args[1..])),
        Some("list") => snapshots_list_cmd(&args[1..]),
        Some("prune") => snapshots_prune_cmd(&args[1..]),
        Some("restore") => snapshots_restore_cmd(&args[1..]),
        Some(other) => {
            eprintln!("agentic-git: snapshots: unknown subcommand `{other}`");
            print_snapshots_usage();
            std::process::exit(2);
        }
        None => {
            eprintln!("agentic-git: snapshots: no subcommand given");
            print_snapshots_usage();
            std::process::exit(2);
        }
    }
}

fn parse_list_args(args: &[String]) -> Result<(PathBuf, bool, bool), String> {
    let mut args = args.iter();
    let mut repo = PathBuf::from(".");
    let mut json = false;
    let mut verbose = false;
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--repo" => repo = PathBuf::from(args.next().ok_or("`--repo` requires a value")?),
            "--json" if !verbose => json = true,
            "--verbose" if !json => verbose = true,
            other => return Err(format!("unknown flag `{other}` for `snapshots list`")),
        }
    }
    Ok((repo, json, verbose))
}

fn parse_prune_args(args: &[String]) -> Result<(PathBuf, u64), String> {
    let mut i = 0;
    let mut repo: Option<PathBuf> = None;
    let mut ttl_secs = None;
    while i < args.len() {
        match args[i].as_str() {
            "--repo" if repo.is_some() => return Err("duplicate `--repo`".into()),
            "--older-than" if ttl_secs.is_some() => return Err("duplicate `--older-than`".into()),
            "--repo" => {
                i += 1;
                let v = args.get(i).ok_or("`--repo` requires a value")?;
                repo = Some(PathBuf::from(v));
            }
            "--older-than" => {
                i += 1;
                let v = args.get(i).ok_or("`--older-than` requires a value")?;
                ttl_secs = Some(parse_older_than(v)?);
            }
            other => return Err(format!("unknown flag `{other}` for `snapshots prune`")),
        }
        i += 1;
    }
    Ok((
        repo.unwrap_or_else(|| PathBuf::from(".")),
        ttl_secs.unwrap_or(super::snapshot::DEFAULT_TTL_SECS),
    ))
}

/// `<N>d` (days) — the only unit the issue's CLI surface specifies.
fn parse_older_than(s: &str) -> Result<u64, String> {
    let days_str = s
        .strip_suffix(['d', 'D'])
        .filter(|n| n.bytes().all(|b| b.is_ascii_digit()))
        .ok_or_else(|| format!("`--older-than` value {s:?} must look like `<N>d`"))?;
    let days: u64 = days_str
        .parse()
        .map_err(|_| format!("`--older-than` value {s:?} must look like `<N>d`"))?;
    days.checked_mul(86_400)
        .ok_or_else(|| format!("`--older-than` value {s:?} is too large"))
}

fn snapshots_list_cmd(args: &[String]) -> ! {
    let (repo, json, verbose) = match parse_list_args(args) {
        Ok(p) => p,
        Err(e) => {
            eprintln!("agentic-git: snapshots list: {e}");
            print_snapshots_usage();
            std::process::exit(2);
        }
    };
    let git = super::resolve_real_git();
    let repo = match super::snapshot::access::target(&git, &repo, "snapshots list") {
        Ok(Some(target)) => target.root,
        Ok(None) => repo,
        Err(e) => {
            eprintln!("agentic-git: snapshots list: {e}");
            std::process::exit(1);
        }
    };
    if json {
        match super::snapshot::inventory::list_json(&git, &repo) {
            Ok(value) => {
                println!("{value}");
                std::process::exit(0);
            }
            Err(e) => {
                eprintln!("agentic-git: snapshots list: {e}");
                std::process::exit(1);
            }
        }
    }
    match super::snapshot::list_snapshots(&git, &repo) {
        Ok(rows) if !verbose && output::stdout() => {
            if let Err(e) = compact::list(&git, &repo, rows) {
                eprintln!("agentic-git: snapshots list: {e}");
                std::process::exit(1);
            }
            std::process::exit(0);
        }
        Ok(rows) => {
            if rows.is_empty() {
                println!("(no snapshots)");
            } else {
                println!(
                    "{:<58} {:<21} {:<12} {:<12} SUBJECT",
                    "REF", "WHEN", "OP", "WHO"
                );
                for r in rows {
                    println!(
                        "{:<58} {:<21} {:<12} {:<12} {}",
                        r.refname, r.when, r.op, r.who, r.subject
                    );
                }
            }
            std::process::exit(0);
        }
        Err(e) => {
            eprintln!("agentic-git: snapshots list: {e}");
            std::process::exit(1);
        }
    }
}

fn snapshots_prune_cmd(args: &[String]) -> ! {
    let (repo, ttl_secs) = match parse_prune_args(args) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("agentic-git: snapshots prune: {e}");
            print_snapshots_usage();
            std::process::exit(2);
        }
    };
    let git = super::resolve_real_git();
    if let Err(e) = super::snapshot::access::manual_prune() {
        eprintln!("agentic-git: snapshots prune: {e}");
        std::process::exit(1);
    }
    match super::snapshot::prune_refs(&git, &repo, ttl_secs, None) {
        Ok(pruned) => {
            for r in &pruned {
                println!("pruned {r}");
            }
            println!("{} snapshot ref(s) pruned", pruned.len());
            std::process::exit(0);
        }
        Err(e) => {
            eprintln!("agentic-git: snapshots prune: {e}");
            std::process::exit(1);
        }
    }
}

/// Only an explicit snapshot ref may be paired with an expected object ID.
/// The caller's ID is a comparison value, never a revision passed to Git.
fn parse_restore_args(args: &[String]) -> Result<(&Path, RestoreOpts<'_>), String> {
    let mut repo = None;
    let mut opts = RestoreOpts::default();
    let mut dry_run = false;
    let mut json = false;
    let mut args = args.iter().map(String::as_str);
    while let Some(arg) = args.next() {
        match arg {
            "--repo" => {
                let path = args
                    .next()
                    .filter(|p| !p.is_empty() && !p.starts_with('-'))
                    .ok_or("`--repo` requires a path (prefix a leading dash with ./)")?;
                if repo.replace(Path::new(path)).is_some() {
                    return Err("specify `--repo` only once".into());
                }
            }
            "--receipt" => {
                let file = args
                    .next()
                    .filter(|p| !p.is_empty() && !p.starts_with('-'))
                    .ok_or("`--receipt` requires a file (prefix a leading dash with ./)")?;
                if opts.receipt.replace(Path::new(file)).is_some() {
                    return Err("specify `--receipt` only once".into());
                }
            }
            "--apply" if !opts.apply_json => opts.apply_json = true,
            "--with-plan-id" if !opts.with_plan_id => opts.with_plan_id = true,
            "--expect-plan" => {
                if opts.expect_plan.is_some() {
                    return Err("specify `--expect-plan` only once".into());
                }
                let id = args.next().ok_or("`--expect-plan` requires a plan ID")?;
                if id.len() != 64
                    || !id
                        .bytes()
                        .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
                {
                    return Err("`--expect-plan` requires a lowercase 64-digit hex plan ID".into());
                }
                opts.expect_plan = Some(id);
            }
            "--expect-oid" => {
                if opts.expect_oid.is_some() {
                    return Err("specify `--expect-oid` only once".into());
                }
                let oid = args.next().ok_or("`--expect-oid` requires a value")?;
                if !matches!(oid.len(), 40 | 64)
                    || !oid.bytes().all(|b| b.is_ascii_hexdigit())
                    || oid.bytes().all(|b| b == b'0')
                {
                    return Err(
                        "`--expect-oid` requires a full nonzero SHA-1 or SHA-256 object ID".into(),
                    );
                }
                opts.expect_oid = Some(oid);
            }
            "--yes" | "-y" => opts.assume_yes = true,
            "--staged" if opts.mode != RestoreMode::IndexOnly => opts.mode = RestoreMode::Staged,
            "--index-only" if opts.mode != RestoreMode::Staged => {
                opts.mode = RestoreMode::IndexOnly
            }
            "--staged" | "--index-only" => return Err("incompatible restore modes".into()),
            "--dry-run" => dry_run = true,
            "--verbose" if !opts.verbose => opts.verbose = true,
            "--json" => json = true,
            flag if flag.starts_with('-') && flag != "-" => {
                return Err(format!("unknown flag `{flag}` for `snapshots restore`"));
            }
            other => {
                if opts.target_ref.replace(other).is_some() {
                    return Err(format!(
                        "unexpected extra argument `{other}` (at most one snapshot ref)"
                    ));
                }
            }
        }
    }
    if opts.receipt.is_some() {
        if opts.target_ref.is_some() || opts.expect_oid.is_some() || opts.assume_yes {
            return Err("`--receipt` cannot be combined with a ref, --expect-oid or --yes".into());
        }
        if !json || dry_run == opts.apply_json || (opts.apply_json && opts.expect_plan.is_none()) {
            return Err(
                "`--receipt` requires --dry-run --json or --apply --json --expect-plan <id>".into(),
            );
        }
        opts.with_plan_id |= dry_run;
    }
    if opts.expect_oid.is_some() && opts.target_ref.is_none() {
        return Err("`--expect-oid` requires an explicit snapshot ref".into());
    }
    if opts.with_plan_id && !(dry_run && json) {
        return Err("`--with-plan-id` requires --dry-run --json".into());
    }
    if opts.expect_plan.is_some() && !opts.apply_json {
        return Err("`--expect-plan` requires --apply --json".into());
    }
    if opts.verbose && json {
        return Err("choose either --verbose or --json".into());
    }
    if opts.apply_json {
        if dry_run || !json || (opts.expect_oid.is_none() && opts.receipt.is_none()) {
            return Err(
                "`--apply` requires --json, a ref and --expect-oid, without --dry-run".into(),
            );
        }
    } else {
        opts.preview = match (dry_run, json) {
            (true, true) => Some(Preview::Json),
            (true, false) => Some(Preview::Text),
            (false, false) => None,
            (false, true) => {
                return Err("`--json` requires `--dry-run` or a pinned `--apply`".into())
            }
        };
    }
    Ok((repo.unwrap_or(Path::new(".")), opts))
}

fn snapshots_restore_cmd(args: &[String]) -> ! {
    let (repo, opts) = match parse_restore_args(args) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("agentic-git: snapshots restore: {e}");
            print_snapshots_usage();
            std::process::exit(2);
        }
    };
    let git = super::resolve_real_git();
    match super::snapshot::restore_snapshot(&git, repo, &opts) {
        Ok(o) => {
            let brief = !opts.verbose && output::stdout();
            match opts.preview {
                Some(Preview::Text) if brief => compact::restore(&o, true),
                Some(Preview::Text) => o.print_preview(),
                Some(Preview::Json) => println!("{}", o.json(true)),
                None if opts.apply_json => println!("{}", o.json(false)),
                None if brief => compact::restore(&o, false),
                None => print_restore_outcome(&o),
            }
            std::process::exit(0);
        }
        Err(super::snapshot::RestoreError::PlanChanged)
            if opts.expect_plan.is_some() || opts.with_plan_id =>
        {
            eprintln!("Restore plan changed. Preview again with --dry-run --json --with-plan-id.");
            std::process::exit(1);
        }
        Err(e) => {
            if !opts.verbose
                && !opts.apply_json
                && opts.preview != Some(Preview::Json)
                && output::stderr()
            {
                if let Some(code) = compact::restore_error(&e) {
                    std::process::exit(code);
                }
            }
            std::process::exit(print_restore_error(&e))
        }
    }
}

fn print_restore_outcome(o: &super::snapshot::RestoreOutcome) {
    if o.mode == RestoreMode::IndexOnly {
        println!(
            "Restored index only ({} paths). Working tree unchanged.",
            o.paths.len()
        );
        return;
    }
    if o.paths.is_empty() {
        println!(
            "Working tree already matches {} \u{2014} nothing to restore.",
            o.row.refname
        );
        return;
    }
    let staging = if o.mode == RestoreMode::Staged {
        "left staged in the index"
    } else {
        "restored to working tree only (index unchanged)"
    };
    println!("Restored {} path(s) from {}", o.paths.len(), o.row.refname);
    if !o.row.when.is_empty() {
        println!(
            "  snapshot taken {} (before a `{}` operation)",
            o.row.when, o.row.op
        );
    }
    println!("  files created after the snapshot were left untouched; changes {staging}");
    if let Some(saved) = &o.pre_restore {
        let pre = &saved.refname;
        println!("  \u{21a9} your pre-restore state was saved \u{2014} undo with:");
        println!("      agentic-git snapshots restore {pre}");
    }
}

/// Map a restore failure to its user message + process exit code. Arg/usage
/// problems exit 2 (mirrors the parse layer); operational failures exit 1.
fn print_restore_error(e: &super::snapshot::RestoreError) -> i32 {
    use super::snapshot::RestoreError::*;
    match e {
        NoSnapshots => {
            eprintln!("agentic-git: snapshots restore: no snapshots to restore from");
            1
        }
        NotOurRef(r) => {
            eprintln!(
                "agentic-git: snapshots restore: `{r}` is not an agentic-git snapshot ref \
                 (must start with refs/agentic-git/snapshots/); see `snapshots list`"
            );
            2
        }
        NoSuchSnapshot(r) => {
            eprintln!("agentic-git: snapshots restore: no such snapshot `{r}`");
            1
        }
        PlanChanged => {
            eprintln!("Worktree changed since preview. Run agentic-git recover again.");
            1
        }
        OidMismatch { expected, actual } => {
            eprintln!(
                "agentic-git: snapshots restore: snapshot OID mismatch (expected {expected}, found {actual}). \
                 Run `agentic-git snapshots list --json` and review the snapshot again."
            );
            1
        }
        Ambiguous(rows) => {
            eprintln!(
                "agentic-git: snapshots restore: {} snapshots exist \u{2014} refusing to guess.",
                rows.len()
            );
            eprintln!("Pass an explicit ref (newest first):");
            for r in rows.iter().take(3) {
                eprintln!("  {}   ({}, before `{}`)", r.refname, r.when, r.op);
            }
            eprintln!("\u{2026}or re-run with --yes to restore the newest.");
            2
        }
        PreRestoreFailed(msg) => {
            eprintln!(
                "agentic-git: snapshots restore: could not save current state before restoring \
                 ({msg}); aborted to avoid overwriting unsaved work. Commit or stash, then retry."
            );
            1
        }
        Git(msg) => {
            eprintln!("agentic-git: snapshots restore: {msg}");
            1
        }
    }
}

// ── `run` argument parsing (hand-rolled — no clap, dependency discipline) ──

#[derive(Debug, Default, PartialEq, Eq)]
struct RunArgs {
    agent: Option<String>,
    branch: Option<String>,
    base: Option<String>,
    cmd: Vec<String>,
    protect_drafts: bool,
    retry_from: Option<PathBuf>,
    expect_head: Option<String>,
    retry_once: Option<String>,
    expect_tree: Option<String>,
    after_repair: Option<String>,
    checkpoint: bool,
    checkpoint_file: Option<PathBuf>,
    no_summary: bool,
}

fn parse_run_args(args: &[String]) -> Result<RunArgs, String> {
    let mut out = RunArgs::default();
    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--" => {
                out.cmd = args[i + 1..].to_vec();
                if out.cmd.is_empty() {
                    return Err("`run` requires a command after `--`".to_string());
                }
                if out.retry_from.is_some() || out.expect_head.is_some() {
                    if !out.protect_drafts || out.retry_from.is_none() || out.expect_head.is_none()
                    {
                        return Err("retry requires --protect-drafts --retry-from <file> --expect-head <oid>".into());
                    }
                    if out.base.is_some() {
                        return Err("--base cannot be used on a retry".into());
                    }
                }
                dispatch::validate(&out, &args[..i])?;
                return Ok(out);
            }
            "--retry-once" | "--expect-tree" | "--after-repair" => {
                let key = args[i].as_str();
                i += 1;
                dispatch::option(&mut out, key, args.get(i))?;
            }
            "--no-summary" => out.no_summary = true,
            "--protect-drafts" if !out.protect_drafts => out.protect_drafts = true,
            "--protect-drafts" => return Err("duplicate --protect-drafts".into()),
            "--retry-from" if out.retry_from.is_none() => {
                i += 1;
                let file = args
                    .get(i)
                    .filter(|s| !s.is_empty() && !s.starts_with('-'))
                    .ok_or("--retry-from requires the original checkpoint file")?;
                out.retry_from = Some(PathBuf::from(file));
            }
            "--retry-from" => return Err("duplicate --retry-from".into()),
            "--expect-head" if out.expect_head.is_none() => {
                i += 1;
                let head = args
                    .get(i)
                    .filter(|s| drafts::Retry::valid_head(s))
                    .ok_or("--expect-head requires a full commit ID")?;
                out.expect_head = Some(head.to_ascii_lowercase());
            }
            "--expect-head" => return Err("duplicate --expect-head".into()),
            "--checkpoint" if !out.checkpoint => out.checkpoint = true,
            "--checkpoint" => return Err("duplicate --checkpoint".into()),
            "--checkpoint-file" if out.checkpoint_file.is_none() => {
                i += 1;
                let file = args
                    .get(i)
                    .filter(|v| !v.is_empty() && !v.starts_with('-'))
                    .ok_or("--checkpoint-file requires a new path")?;
                out.checkpoint_file = Some(PathBuf::from(file));
            }
            "--checkpoint-file" => return Err("duplicate --checkpoint-file".into()),
            "--agent" => {
                i += 1;
                out.agent = Some(
                    args.get(i)
                        .filter(|v| !v.starts_with("--"))
                        .ok_or("`--agent` requires a value")?
                        .to_string(),
                );
            }
            "--branch" => {
                i += 1;
                out.branch = Some(
                    args.get(i)
                        .filter(|v| !v.starts_with("--"))
                        .ok_or("`--branch` requires a value")?
                        .to_string(),
                );
            }
            "--base" => {
                i += 1;
                out.base = Some(
                    args.get(i)
                        .filter(|v| !v.starts_with("--"))
                        .ok_or("`--base` requires a value")?
                        .to_string(),
                );
            }
            other => return Err(format!("unknown flag `{other}` for `run`")),
        }
        i += 1;
    }
    Err("`run` requires `-- <cmd...>`".to_string())
}

// ── Δ3 v3: `--agent` validation — pure fn, Windows/case-insensitive-safe ──

const RESERVED_WINDOWS_DEVICE_NAMES: &[&str] = &[
    "CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8",
    "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
];

const AGENT_NAME_RULE: &str = "--agent must match ^[a-z0-9][a-z0-9._-]{0,63}$ (lowercase only), \
     must not end with '.', and its stem before the first '.' (uppercased) must not be a \
     reserved Windows device name (CON, PRN, AUX, NUL, COM1-9, LPT1-9)";

/// Δ3 v3 agent-name contract. Pure function — no filesystem access — so it is
/// unit-testable in isolation. `Err` carries the rule text verbatim (the CLI
/// quotes it back to the user on violation).
fn validate_agent_name(name: &str) -> Result<(), &'static str> {
    if name.is_empty() || name.len() > 64 {
        return Err(AGENT_NAME_RULE);
    }
    let bytes = name.as_bytes();
    let is_lower_alnum = |b: u8| b.is_ascii_digit() || b.is_ascii_lowercase();
    let is_allowed = |b: u8| is_lower_alnum(b) || matches!(b, b'.' | b'_' | b'-');
    if !is_lower_alnum(bytes[0]) {
        return Err(AGENT_NAME_RULE);
    }
    if !bytes.iter().all(|&b| is_allowed(b)) {
        return Err(AGENT_NAME_RULE);
    }
    if name.ends_with('.') {
        return Err(AGENT_NAME_RULE);
    }
    let stem = name.split('.').next().unwrap_or(name);
    if RESERVED_WINDOWS_DEVICE_NAMES.contains(&stem.to_ascii_uppercase().as_str()) {
        return Err(AGENT_NAME_RULE);
    }
    Ok(())
}

fn default_agent_name() -> String {
    let mut buf = [0u8; 6];
    match getrandom::fill(&mut buf) {
        Ok(()) => format!("run-{}", hex_lower(&buf)),
        Err(_) => {
            // Extremely unlikely (OS RNG unavailable); fall back to a
            // monotonic-ish, still lowercase-alnum, still-valid identity
            // rather than hard-failing session start over cosmetic naming.
            let nanos = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0);
            format!("run-{:x}", nanos as u64)
        }
    }
}

fn hex_lower(bytes: &[u8]) -> String {
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        s.push_str(&format!("{b:02x}"));
    }
    s
}

fn valid_branch_path(branch: &str) -> bool {
    // A branch becomes a relative filesystem path before Git validates the
    // ref. Reject path traversal before creating any of its parent directories.
    !(branch.is_empty()
        || branch
            .split('/')
            .any(|part| matches!(part, "" | "." | ".."))
        || branch.contains(['\\', ':']))
}

fn default_branch(agent: &str) -> String {
    format!("agent/{agent}/{}", chrono::Utc::now().format("%Y%m%d-%H%M"))
}

// ── Home provisioning ───────────────────────────────────────────────────

fn resolve_home() -> PathBuf {
    if let Ok(h) = super::env_compat("AGENTIC_GIT_HOME") {
        if !h.is_empty() {
            return PathBuf::from(h);
        }
    }
    let home_dir = std::env::var_os("HOME")
        .or_else(|| std::env::var_os("USERPROFILE"))
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from("."));
    home_dir.join(".agentic-git")
}

/// Provision `bin/`, `runtime/`, `worktrees/`, `hooks/`, and the integrity
/// key (iff missing). A key that can't be written is a hard error — a
/// guarded session without a signable binding must not silently degrade.
fn provision_home(home: &Path) -> Result<(), String> {
    std::fs::create_dir_all(home).map_err(|e| format!("create {home:?}: {e}"))?;
    for d in ["bin", "runtime", "worktrees", "hooks", "locks"] {
        install::directory(&home.join(d))?;
    }
    integrity_core::ensure_key(home)
}

// ── Preconditions (step 1) ─────────────────────────────────────────────

fn git_bypass_cmd(git: &str) -> Command {
    let mut cmd = Command::new(git);
    cmd.env("AGENTIC_GIT_BYPASS", "1")
        .env("AGEND_GIT_BYPASS", "1");
    cmd
}

/// A filename-safe, cross-process-stable key for a source repo (FNV-1a over the
/// path bytes — deterministic across processes/Rust versions, unlike
/// `DefaultHasher`, so two racing `run`s pick the SAME lock file).
fn provision_lock_key(source_repo: &Path) -> String {
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    for b in source_repo.as_os_str().as_encoded_bytes() {
        h ^= *b as u64;
        h = h.wrapping_mul(0x0000_0100_0000_01b3);
    }
    format!("{h:016x}")
}

/// Acquire the per-source-repo provisioning lock, returning a guard held until
/// dropped. The whole provisioning critical section — `git worktree add` AND the
/// `git config --worktree` hooks wiring — is NOT concurrency-safe: each reads the
/// shared worktree list and can fatal on a sibling's half-written admin metadata
/// (`failed to read .git/worktrees/<other>/commondir`). An advisory `flock`,
/// keyed by the source repo and kept under the home (never inside `.git`), makes
/// two racing `run`s take turns; it auto-releases when the fd closes (process
/// exit included), so a crashed holder never wedges it. Best-effort: any setup
/// failure returns `None` and provisioning proceeds unserialized (the
/// pre-existing behavior) rather than blocking a session start. MUST be dropped
/// before the agent spawns, or the whole SESSION would serialize.
#[cfg(unix)]
fn acquire_provision_lock(home: &Path, source_repo: &Path) -> Option<std::fs::File> {
    use std::os::unix::io::AsRawFd;
    let dir = home.join("locks");
    std::fs::create_dir_all(&dir).ok()?;
    let path = dir.join(format!("wt-{}.lock", provision_lock_key(source_repo)));
    let file = std::fs::OpenOptions::new()
        .create(true)
        .write(true)
        .truncate(false)
        .open(path)
        .ok()?;
    // Blocking exclusive advisory lock; released when the returned File drops.
    if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX) } != 0 {
        return None;
    }
    Some(file)
}

#[cfg(not(unix))]
fn acquire_provision_lock(_home: &Path, _source_repo: &Path) -> Option<std::fs::File> {
    // v1: no cross-process advisory lock on Windows (already an unverified
    // platform); provisioning there proceeds unserialized.
    None
}

fn resolve_source_repo(git: &str) -> Result<PathBuf, String> {
    let out = git_bypass_cmd(git)
        .args(["rev-parse", "--show-toplevel"])
        .output()
        .map_err(|e| format!("failed to run git: {e}"))?;
    if !out.status.success() {
        return Err(
            "cwd is not inside a git repository — `run` requires a non-bare git repo".to_string(),
        );
    }
    let top = String::from_utf8_lossy(&out.stdout).trim().to_string();
    if top.is_empty() {
        return Err("git rev-parse --show-toplevel returned no path".to_string());
    }

    let bare_out = git_bypass_cmd(git)
        .args(["rev-parse", "--is-bare-repository"])
        .output()
        .map_err(|e| format!("failed to run git: {e}"))?;
    let is_bare = String::from_utf8_lossy(&bare_out.stdout).trim() == "true";
    if is_bare {
        return Err("cwd is inside a bare git repository — `run` requires a non-bare repo".into());
    }
    Ok(PathBuf::from(top))
}

// ── Δ4: binding reuse predicate ─────────────────────────────────────────

fn canonical_or_lexical(p: &Path) -> PathBuf {
    std::fs::canonicalize(p).unwrap_or_else(|_| p.to_path_buf())
}

/// `git rev-parse --git-common-dir` run inside `dir`, canonicalized. Used to
/// prove a worktree actually belongs to the repo we think it does (Δ4).
fn git_common_dir(git: &str, dir: &Path) -> Option<PathBuf> {
    let out = git_bypass_cmd(git)
        .args(["rev-parse", "--git-common-dir"])
        .current_dir(dir)
        .output()
        .ok()?;
    if !out.status.success() {
        return None;
    }
    let raw = String::from_utf8_lossy(&out.stdout).trim().to_string();
    if raw.is_empty() {
        return None;
    }
    let p = PathBuf::from(&raw);
    let abs = if p.is_absolute() { p } else { dir.join(p) };
    Some(canonical_or_lexical(&abs))
}

/// `None` → no existing binding, proceed with fresh provisioning.
/// `Some(Ok(()))` → reuse the existing worktree/binding as-is.
/// `Some(Err(reason))` → hard error; caller must NOT provision anything.
#[allow(clippy::too_many_arguments)]
fn check_reuse(
    home: &Path,
    agent: &str,
    requested_branch: &str,
    requested_worktree: &Path,
    source_repo: &Path,
    git: &str,
    mode: marker::Mode,
) -> Option<Result<(), String>> {
    let dir = home.join("runtime").join(agent);
    let existing = match marker::signed_binding(home, agent) {
        Ok(doc) => doc?,
        Err(reason) => return Some(Err(reason)),
    };

    let eb_branch = existing.branch.as_deref().unwrap_or_default();
    let eb_worktree = existing.worktree.as_deref().unwrap_or_default();
    let eb_source = existing.source_repo.as_deref().unwrap_or_default();

    if eb_branch != requested_branch {
        return Some(Err(format!(
            "{agent} is assigned to branch {eb_branch:?}. Use a different --agent for a new branch."
        )));
    }
    let requested_worktree_str = requested_worktree.to_string_lossy();
    if eb_worktree != requested_worktree_str {
        return Some(Err(format!(
            "{agent} is assigned to another worktree. Use a different --agent."
        )));
    }
    if canonical_or_lexical(Path::new(eb_source)) != canonical_or_lexical(source_repo) {
        return Some(Err(format!(
            "{agent} belongs to another source_repo. Use a different --agent."
        )));
    }
    if !requested_worktree.exists() {
        return Some(Err(format!(
            "{agent} worktree missing. Ask the session owner to check {dir:?}."
        )));
    }
    // A stopped repair may have published just one of several files. Never
    // launch a new task into an unfinished transaction, even via plain run.
    if matches!(mode, marker::Mode::Reuse) {
        if let Err(reason) = drafts::repair::idle(git, requested_worktree) {
            return Some(Err(format!(
                "{reason}. Resolve the pending draft repair before launch."
            )));
        }
    }
    let wt_common = git_common_dir(git, requested_worktree);
    let repo_common = git_common_dir(git, source_repo);
    match (wt_common, repo_common) {
        (Some(a), Some(b)) if a == b => Some(marker::ensure(
            git,
            requested_worktree,
            requested_branch,
            agent,
            existing.issued_at.as_deref().unwrap_or_default(),
            mode,
        )),
        _ => Some(Err(format!(
            "Cannot verify {agent} worktree ownership. Ask the session owner to check {dir:?}."
        ))),
    }
}

// ── Hooks (step 6) ───────────────────────────────────────────────────────

const HOOK_PREPARE_COMMIT_MSG: &str = include_str!("../assets/hooks/prepare-commit-msg");
const HOOK_REFERENCE_TRANSACTION: &str = include_str!("../assets/hooks/reference-transaction");
#[cfg(windows)]
const HOOK_PREPARE_COMMIT_MSG_PS1: &str = include_str!("../assets/hooks/prepare-commit-msg.ps1");

/// Amended step 6: `extensions.worktreeConfig` is a repo-wide switch (must
/// land in the SHARED config), `core.hooksPath` is set `--worktree`-scoped so
/// only THIS worktree gets it — the user's own checkout keeps its hooks
/// (Δ5 hook noninterference).
///
/// `extensions.worktreeConfig` writes the SHARED `$GIT_DIR/config` (it isn't
/// per-worktree until it's set), so two `run`s racing against the SAME source
/// repo (different agents/branches, same first-use) can collide on git's own
/// `config.lock`. That's a plain transient lock, not a correctness issue —
/// retry briefly instead of hard-failing session start over it.
fn configure_worktree_hooks(git: &str, worktree: &Path, hooks_dir: &Path) -> Result<(), String> {
    let run = |args: &[&str]| -> Result<(), String> {
        let mut last_err = String::new();
        for attempt in 0..20 {
            if attempt > 0 {
                std::thread::sleep(std::time::Duration::from_millis(50));
            }
            let out = git_bypass_cmd(git)
                .args(args)
                .current_dir(worktree)
                .output()
                .map_err(|e| e.to_string())?;
            if out.status.success() {
                return Ok(());
            }
            last_err = String::from_utf8_lossy(&out.stderr).trim().to_string();
            if !last_err.contains("could not lock config file") {
                break;
            }
        }
        Err(format!("git {} failed: {last_err}", args.join(" ")))
    };
    run(&["config", "extensions.worktreeConfig", "true"])?;
    run(&[
        "config",
        "--worktree",
        "core.hooksPath",
        &hooks_dir.to_string_lossy(),
    ])?;
    Ok(())
}

// ── Signal passthrough (best-effort; step 9 "signals forwarded") ───────

/// The terminal delivers SIGINT/SIGTERM to the whole foreground process
/// group already (parent AND child, since we don't put the child in its own
/// group) — so the child sees the signal without us doing anything. What we
/// DO need is for the PARENT to survive it long enough to `wait()` the child
/// and print the summary, instead of dying immediately under the default
/// disposition. A real (non-`SIG_IGN`) handler achieves that: it interrupts
/// the blocking `waitpid` with `EINTR` (which `Child::wait` retries) without
/// terminating us, and — unlike `SIG_IGN` — does NOT propagate across the
/// child's `exec` (so the child keeps normal default signal behavior).
#[cfg(unix)]
fn install_signal_passthrough() {
    extern "C" fn noop_handler(_: i32) {}
    unsafe {
        libc::signal(libc::SIGINT, noop_handler as *const () as usize);
        libc::signal(libc::SIGTERM, noop_handler as *const () as usize);
    }
}
#[cfg(not(unix))]
fn install_signal_passthrough() {
    // v1 known limitation: Windows Ctrl+C handling is left to the platform
    // default (the parent may exit before printing the summary).
}

// ── Spawn (step 8) ───────────────────────────────────────────────────────

// Check the actual PATH before any worktree or binding is created. Failure
// must never fall back to the original PATH and an unguarded native Git.
fn guarded_path(home: &Path) -> OsString {
    let inherited = std::env::var_os("PATH").unwrap_or_default();
    let entries = std::iter::once(home.join("bin")).chain(std::env::split_paths(&inherited));
    std::env::join_paths(entries).unwrap_or_else(|_| {
        eprintln!("agentic-git: cannot build a guarded PATH. Choose a different AGENTIC_GIT_HOME.");
        std::process::exit(78);
    })
}

fn agent_command(
    cmd: &[String],
    worktree: &Path,
    home: &Path,
    agent: &str,
    real_git: &str,
    cli: &Path,
    new_path: OsString,
) -> Command {
    // parse_run_args requires a nonempty command after the separator.
    let mut child = Command::new(&cmd[0]);
    child
        .args(&cmd[1..])
        .current_dir(worktree)
        .env_remove(drafts::ENABLED)
        .env_remove("AGENTIC_GIT_CHECKPOINT_REF")
        .env_remove("AGENTIC_GIT_CHECKPOINT_OID")
        .env("PATH", new_path)
        .env("AGENTIC_GIT_HOME", home)
        .env("AGENTIC_GIT_AGENT", agent)
        .env(super::RUN_WORKTREE, worktree)
        .env("AGENTIC_GIT_BIN", cli)
        .env("AGENTIC_GIT_REAL_GIT", real_git);

    // #4 Δc: `run` opts standalone sessions INTO the recovery-layer snapshot
    // net by default — but never override an explicit user setting (either
    // env name): `AGENTIC_GIT_SNAPSHOTS=0|off` must still force-disable
    // inside a run session. `env_compat` checks both the primary AND legacy
    // name in THIS process's own (inherited) environment, so injecting `strict`
    // only when it's unset can never clobber a user's `=0`.
    if super::env_compat("AGENTIC_GIT_SNAPSHOTS").is_err() {
        child.env("AGENTIC_GIT_SNAPSHOTS", "strict");
    }
    child
}

fn spawn_agent(mut child: Command) -> Option<i32> {
    install_signal_passthrough();
    match child.spawn() {
        Ok(mut running) => {
            // A wait error is not proof of a failed spawn. Leave any bounded
            // request pending instead of issuing a misleading final result.
            let status = running.wait().unwrap_or_else(|e| {
                eprintln!("agentic-git: run: cannot confirm agent exit: {e}");
                std::process::exit(127)
            });
            #[cfg(unix)]
            {
                use std::os::unix::process::ExitStatusExt;
                if let Some(sig) = status.signal() {
                    return Some(128 + sig);
                }
            }
            Some(status.code().unwrap_or(1))
        }
        Err(e) => {
            let prog = child.get_program();
            eprintln!("agentic-git: run: failed to spawn agent command {prog:?}: {e}");
            None
        }
    }
}

// ── `run` orchestration ──────────────────────────────────────────────────

fn run_cmd(raw_args: &[String]) -> ! {
    let parsed = match parse_run_args(raw_args) {
        Ok(p) => p,
        Err(e) => {
            eprintln!("agentic-git: run: {e}");
            print_usage(Some("run"));
            std::process::exit(2);
        }
    };

    let job = dispatch::prepare(&parsed).unwrap_or_else(|reason| dispatch::denied(reason));
    let checkpoint = checkpoint::prepare(&parsed).unwrap_or_else(|reason| {
        eprintln!("agentic-git: run --checkpoint: {}", output::inline(&reason));
        std::process::exit(1);
    });
    let real_git = super::resolve_real_git();

    // Step 1: preconditions.
    let source_repo = match resolve_source_repo(&real_git) {
        Ok(p) => p,
        Err(e) => {
            eprintln!("agentic-git: run: {e}");
            std::process::exit(1);
        }
    };

    // Step 2: home.
    let home = resolve_home();
    if let Err(e) = provision_home(&home) {
        eprintln!("agentic-git: run: {e}");
        std::process::exit(1);
    }
    // Both PATH and the signed worktree path must remain valid after the
    // child changes directory. Keep existing absolute binding names intact.
    let home = if home.is_absolute() {
        home
    } else {
        std::fs::canonicalize(&home).unwrap_or_else(|e| {
            eprintln!("agentic-git: run: cannot resolve session home: {e}");
            std::process::exit(1);
        })
    };

    let new_path = guarded_path(&home);

    // Step 3: identity.
    let agent = parsed.agent.clone().unwrap_or_else(default_agent_name);
    if let Err(rule) = validate_agent_name(&agent) {
        eprintln!("agentic-git: run: invalid --agent {agent:?}: {rule}");
        std::process::exit(2);
    }

    // Step 4: worktree (branch/base defaults + Δ4 reuse-or-fresh decision).
    let branch = parsed
        .branch
        .clone()
        .unwrap_or_else(|| default_branch(&agent));
    let base = parsed.base.clone().unwrap_or_else(|| "HEAD".to_string());
    if !valid_branch_path(&branch) {
        eprintln!("agentic-git: run: invalid --branch path");
        std::process::exit(2);
    }
    // A runtime binding belongs to this name across every source repository
    // in the same home. Hold the claim through the entire child lifetime.
    let claim = session::claim(&home, &agent).unwrap_or_else(|(code, reason)| {
        super::write_git_event_typed(
            &home.to_string_lossy(),
            &agent,
            "run",
            "deny",
            Some(&branch),
            Some(&reason),
        );
        eprintln!("agentic-git: run: {reason}");
        std::process::exit(code);
    });
    // Detect tool and directory collisions before adding a branch, signing a
    // binding or modifying Git configuration. Tools are shared across repos.
    let (cli, hooks_dir) = install::prepare(&home, &agent, &branch, parsed.protect_drafts)
        .unwrap_or_else(|e| {
            eprintln!("agentic-git: run: {e}");
            std::process::exit(1);
        });
    let wt_path = home.join("worktrees").join(&agent).join(&branch);

    // Serialize the whole worktree-metadata-touching critical section — the
    // `worktree add` (fresh) AND the `git config --worktree` hooks wiring
    // (Step 6, fresh or reused) — per source repo. Both read the shared worktree
    // list and race a sibling mid-provision (git reports `failed to read
    // .git/worktrees/<other>/commondir`). Held until dropped just before spawn.
    let provision_lock = acquire_provision_lock(&home, &source_repo);

    let reused = match check_reuse(
        &home,
        &agent,
        &branch,
        &wt_path,
        &source_repo,
        &real_git,
        if job.is_some() {
            marker::Mode::Inspect
        } else {
            marker::Mode::Reuse
        },
    ) {
        Some(Ok(())) => true,
        Some(Err(reason)) => {
            eprintln!("agentic-git: run: {reason}");
            std::process::exit(1);
        }
        None => false,
    };

    // A retry cannot create a new assignment or learn a new baseline from a
    // damaged worktree. Verify the owner's record while holding the claim.
    let retry_request = parsed
        .retry_from
        .as_deref()
        .zip(parsed.expect_head.as_deref());
    let deny_retry = |reason: String| -> ! {
        super::write_git_event_typed(
            &home.to_string_lossy(),
            &agent,
            "run",
            "deny",
            Some(&branch),
            Some("draft_retry"),
        );
        eprintln!(
            "agentic-git: draft_retry {}. {}",
            output::inline(&reason),
            output::text(
                "Agent not started. Keep the original checkpoint.",
                "未啟動 Agent。請保留第一次的快照。"
            )
        );
        std::process::exit(drafts::REJECTED);
    };
    if retry_request.is_some() && !reused {
        deny_retry("retry requires an existing assignment".into());
    }
    let issued_at = chrono::Utc::now().to_rfc3339();

    if !reused {
        if let Err(e) = marker::check_tree(&real_git, &source_repo, &base)
            .and_then(|()| install::checkout_parents(&home, &agent, &branch))
        {
            eprintln!("agentic-git: run: {e}");
            std::process::exit(1);
        }
        let wt_path_str = wt_path.to_string_lossy().into_owned();
        let wt_out = git_bypass_cmd(&real_git)
            .args(["worktree", "add", &wt_path_str, "-b", &branch, &base])
            .current_dir(&source_repo)
            .output();
        match wt_out {
            Ok(out) if out.status.success() => {}
            Ok(out) => {
                // Surface git's own refusal verbatim (e.g. a second `run` on the
                // same branch — natural mutual exclusion, no lease machinery).
                eprint!("{}", String::from_utf8_lossy(&out.stderr));
                std::process::exit(out.status.code().unwrap_or(1));
            }
            Err(e) => {
                eprintln!("agentic-git: run: failed to spawn git worktree add: {e}");
                std::process::exit(1);
            }
        }

        if let Err(e) = marker::ensure(
            &real_git,
            &wt_path,
            &branch,
            &agent,
            &issued_at,
            marker::Mode::Create,
        ) {
            eprintln!(
                "agentic-git: run: {e}. Worktree kept at {}",
                wt_path.display()
            );
            std::process::exit(1);
        }

        // Step 5: binding (schema v1) + HMAC sidecar — built through the
        // core-owned typed codec (#26), so the reference writer and the shim
        // reader share one representation by construction.
        let binding_doc = binding::BindingV1 {
            agent: Some(agent.clone()),
            task_id: Some(format!(
                "run-session-{}",
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .map(|d| d.as_secs())
                    .unwrap_or(0)
            )),
            branch: Some(branch.clone()),
            issued_at: Some(issued_at.clone()),
            worktree: Some(wt_path.to_string_lossy().into_owned()),
            source_repo: Some(source_repo.to_string_lossy().into_owned()),
            ..Default::default()
        };
        let content = match binding::encode(&binding_doc) {
            Ok(c) => c,
            Err(e) => {
                eprintln!("agentic-git: run: serialize binding: {e}");
                std::process::exit(1);
            }
        };
        let runtime_dir = home.join("runtime").join(&agent);
        if let Err(e) = marker::create(&runtime_dir.join("binding.json"), content.as_bytes()) {
            eprintln!("agentic-git: run: write binding.json: {e}");
            std::process::exit(1);
        }
        let sig = match integrity_core::sign_binding(&home, content.as_bytes()) {
            Ok(s) => s,
            Err(e) => {
                eprintln!("agentic-git: run: sign binding: {e}");
                std::process::exit(1);
            }
        };
        if let Err(e) = marker::create(&runtime_dir.join("binding.json.sig"), sig.as_bytes()) {
            eprintln!("agentic-git: run: write binding.json.sig: {e}");
            std::process::exit(1);
        }
    }

    // Wire only this worktree to the already verified standalone hooks.
    if let Err(e) = configure_worktree_hooks(&real_git, &wt_path, &hooks_dir) {
        eprintln!("agentic-git: run: {e}");
        std::process::exit(1);
    }

    // Provisioning is done — release the lock BEFORE the (long-lived) agent
    // spawns, so concurrent sessions serialize only their provisioning, not
    // their whole run.
    drop(provision_lock);

    let retry = retry_request.map(|(file, head)| {
        drafts::Retry::prepare(&real_git, &wt_path, &branch, &agent, file, head)
            .unwrap_or_else(|reason| deny_retry(reason))
    });

    // Child shells may reset PATH and sandbox policies may protect Git metadata.
    // Do not claim a successful launch proves that Git writes are guarded.
    if Path::new(&parsed.cmd[0])
        .file_stem()
        .is_some_and(|name| name == "codex")
    {
        eprintln!(
            r#"agentic-git: Codex may reset PATH or block Git writes. Run "$AGENTIC_GIT_BIN" snapshots doctor --json in the tool shell before editing."#
        );
    }
    let mode = match super::env_compat("AGENTIC_GIT_SNAPSHOTS")
        .as_deref()
        .map(str::trim)
    {
        Err(_) | Ok("strict") => "strict",
        Ok("1") => "best effort",
        _ => "off",
    };

    // Step 8: spawn.
    let mut child = agent_command(
        &parsed.cmd,
        &wt_path,
        &home,
        &agent,
        &real_git,
        &cli,
        new_path,
    );
    // Persist one claim per job before creating any retry receipt. If the
    // launcher dies, the owner must inspect this attempt, never recycle it.
    if let Some(job) = &job {
        job.reserve(&home, &mut child)
            .unwrap_or_else(|reason| dispatch::denied(reason));
    }
    let protected = checkpoint.and_then(|checkpoint| {
        // The session claim is held, the assignment is signed and hooks are
        // installed. Never let the child start without its requested baseline.
        checkpoint
            .capture(&real_git, &wt_path, &agent, &mut child)
            .unwrap_or_else(|reason| {
                super::write_git_event_typed(
                    &home.to_string_lossy(),
                    &agent,
                    "run --checkpoint",
                    "deny",
                    Some(&branch),
                    Some("checkpoint failed before launch"),
                );
                let reason = output::inline(reason.trim());
                eprintln!("agentic-git: run --checkpoint: agent not started. {reason}");
                std::process::exit(1);
            })
    });
    drafts::Retry::configure(&mut child, retry.as_ref());
    if let Some(previous) = &retry {
        let saved = protected
            .as_ref()
            .unwrap_or_else(|| deny_retry("missing retry checkpoint".into()));
        previous
            .confirm(&real_git, &wt_path, &branch, &agent, &saved.snapshot)
            .and_then(|path| {
                if let Some(job) = &job {
                    job.confirm(&home, &wt_path, &real_git, &source_repo)
                        .map_err(str::to_owned)?;
                }
                checkpoint::remember(&path, saved)
            })
            .unwrap_or_else(|reason| deny_retry(reason));
    }
    let guard = protected.map(|saved| drafts::Guard::new(saved.snapshot));
    let child_exit = spawn_agent(child);
    let mut code = child_exit.unwrap_or(127);
    // Keep the session claim through verification. Preserve failures from
    // the child, and never offer a worktree removal hint on a failed handoff.
    let rejected = guard
        .is_some_and(|g| !g.handoff(&real_git, &wt_path, &branch, &home, &agent, retry.as_ref()));
    if rejected && code == 0 {
        code = drafts::REJECTED;
    }
    if let Some(job) = &job {
        if let Err(reason) = job.finish(&home, child_exit, !rejected, code) {
            eprintln!(
                "agentic-git: {} [{reason}]",
                output::text(
                    "Dispatch result unavailable. Hold further attempts.",
                    "派工結果無法確認。請暫停重試。",
                )
            );
            if code == 0 {
                code = drafts::REJECTED;
            }
        }
    }
    drop(claim);

    // The playground owns its temporary worktree and provides its own exit message.
    if parsed.no_summary || rejected {
        std::process::exit(code);
    }
    if output::stderr() {
        let branch = output::inline(&branch);
        let dir = output::inline(&wt_path.to_string_lossy());
        if output::chinese() {
            eprintln!("工作階段結束（{code}） · {branch}\n保留工作區  {dir}");
        } else {
            eprintln!("Session ended (exit {code}) · {branch}\nWorktree kept  {dir}");
        }
        std::process::exit(code);
    }
    // Keep the full legacy summary for scripts and explicit full output.
    eprintln!(
        "\nagentic-git: session ended (exit {code}).\n  \
         worktree:  {}\n  \
         branch:    {branch}\n  \
         snapshots: configured {mode} for commands reaching the shim (inspect with agentic-git snapshots list)\n  \
         re-enter:  cd {} && git status\n  \
         remove:    git -C {} worktree remove {} && rm -rf {}",
        wt_path.display(),
        wt_path.display(),
        source_repo.display(),
        wt_path.display(),
        home.join("runtime").join(&agent).display(),
    );
    std::process::exit(code);
}

#[cfg(test)]
mod tests;
