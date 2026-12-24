//! A point-in-time prerequisite check in the actual child shell. Temporary
//! files test write access without changing any index, identity, ref or object.
use super::{check_worktree_env, git_path, identity, index_entries};
use crate::{
    env_compat, find_git_dir, is_bound, read_binding, resolve_commondir, resolve_real_git,
    should_bypass,
};
use serde_json::json;
use std::env;
use std::fs::{self, File};
use std::io::ErrorKind;
use std::path::{Path, PathBuf};

fn shim_on_path(home: &str) -> bool {
    let (Ok(bin), Ok(git), Ok(exe)) = (
        fs::canonicalize(Path::new(home).join("bin")),
        which::which("git"),
        env::current_exe().and_then(fs::canonicalize),
    ) else {
        return false;
    };
    if home.is_empty() || git.parent().and_then(|p| fs::canonicalize(p).ok()).as_ref() != Some(&bin)
    {
        return false;
    }
    // Session mode copies the shim on Windows and symlinks it on Unix.
    #[cfg(windows)]
    {
        fs::read(git).is_ok_and(|b| fs::read(exe).is_ok_and(|e| e == b))
    }
    #[cfg(not(windows))]
    {
        fs::canonicalize(git).is_ok_and(|p| p == exe)
    }
}

fn missing(path: &Path) -> bool {
    matches!(fs::symlink_metadata(path), Err(e) if e.kind() == ErrorKind::NotFound)
}

fn probe(dir: &Path, need_link: bool) -> bool {
    if !fs::symlink_metadata(dir).is_ok_and(|m| m.is_dir()) {
        return false;
    }
    let mut random = [0; 16];
    if getrandom::fill(&mut random).is_err() {
        return false;
    }
    let path = dir.join(format!(
        ".agentic-git-probe-{:032x}",
        u128::from_le_bytes(random)
    ));
    if File::create_new(&path).is_err() {
        return false;
    }
    // First-time worktree ID publication needs a hard link in this directory.
    let link = path.with_extension("link");
    let linked =
        !need_link || (fs::hard_link(&path, &link).is_ok() && fs::remove_file(link).is_ok());
    fs::remove_file(path).is_ok() && linked
}

fn ref_parent(git: &str, target: &Target, agent: &str) -> Option<PathBuf> {
    let common = &target.common;
    let mut parent = common.to_path_buf();
    for part in ["refs", "agentic-git", "snapshots", agent] {
        let next = parent.join(part);
        if missing(&next) {
            break;
        }
        if !fs::symlink_metadata(&next).ok()?.is_dir() {
            return None;
        }
        parent = next;
    }
    // A packed ref can still block creation of the namespace, even when
    // nothing at that path exists on the filesystem.
    let out = super::git_bypass(git)
        .arg("-C")
        .arg(&target.root)
        .args(["for-each-ref", "--format=%(refname)", "refs/agentic-git"])
        .output()
        .ok()?;
    let prefix = format!("{}{agent}/", super::SNAPSHOT_REF_PREFIX);
    if !out.status.success()
        || out.stdout.split(|b| *b == b'\n').any(|name| {
            prefix
                .as_bytes()
                .strip_prefix(name)
                .is_some_and(|tail| tail.starts_with(b"/"))
        })
    {
        return None;
    }
    Some(parent)
}

fn readable_index(git: &str, target: &Target) -> bool {
    let private = &target.private;
    if !missing(&private.join("index.lock")) {
        return false;
    }
    if env::var("AGENTIC_GIT_BACKUP_INDEX").as_deref() == Ok("1") {
        return super::index::validate(git, &target.root, &private.join("index")).is_ok();
    }
    index_entries(git, &target.root).is_ok()
}

struct Target {
    root: PathBuf,
    private: PathBuf,
    common: PathBuf,
}

// Only probe a linked checkout registered back to this exact directory.
fn target(git: &str, root: &Path) -> Option<Target> {
    let private = find_git_dir(root)?;
    let common = resolve_commondir(root)?;
    let reciprocal = fs::read_to_string(private.join("gitdir")).ok()?;
    let backlink =
        fs::canonicalize(private.join(reciprocal.trim_end_matches(['\n', '\r']))).ok()?;
    if backlink != root.join(".git")
        || private.parent()? != common.join("worktrees")
        || fs::canonicalize(git_path(git, root, "--absolute-git-dir").ok()?).ok()? != private
    {
        return None;
    }
    Some(Target {
        root: root.to_owned(),
        private,
        common,
    })
}

/// Print only fixed labels, never paths, binding data, Git output or environment values.
pub(crate) fn run(as_json: bool, verbose: bool) -> bool {
    let home = env_compat("AGENTIC_GIT_HOME").unwrap_or_default();
    let agent = env_compat("AGENTIC_GIT_AGENT").unwrap_or_default();
    let mode = match env_compat("AGENTIC_GIT_SNAPSHOTS")
        .as_deref()
        .map(str::trim)
    {
        Ok("strict") => "strict",
        Ok("1") => "best_effort",
        _ => "off",
    };
    let shim = shim_on_path(&home);
    let guarded = !should_bypass();
    let clean_env = check_worktree_env("checking the session").is_ok();
    let bound = (!home.is_empty()
        && !agent.is_empty()
        && agent != "."
        && agent != ".."
        && !agent.contains(['/', '\\']))
    .then(|| read_binding(&home, &agent))
    .filter(is_bound)
    .and_then(|b| fs::canonicalize(b.worktree?).ok());
    let signed = bound.is_some();
    let git = resolve_real_git();
    let current = bound.as_ref().filter(|_| clean_env).map(|root| {
        git_path(&git, Path::new("."), "--show-toplevel")
            .ok()
            .and_then(|p| fs::canonicalize(p).ok())
            .as_ref()
            == Some(root)
    });
    let root = bound.filter(|_| current == Some(true) && shim && guarded && mode == "strict");
    let layout = root.as_deref().and_then(|wt| target(&git, wt));
    let target = layout.as_ref();
    let checks = [
        (
            "shim_path",
            Some(shim),
            "Run in the agent shell and check the session bin directory comes first on PATH.",
        ),
        (
            "strict_mode",
            Some(mode == "strict"),
            "Use strict snapshots for operations that must stop on capture failure.",
        ),
        (
            "no_bypass",
            Some(guarded),
            "A Git bypass is active in this shell.",
        ),
        (
            "git_environment",
            Some(clean_env),
            "Clear Git directory, index and object store overrides in this shell.",
        ),
        (
            "binding",
            Some(signed),
            "Re-enter the session with a valid signed binding.",
        ),
        (
            "bound_worktree",
            current,
            "Run in the assigned checkout using a working Git executable.",
        ),
        (
            "git_metadata",
            root.as_ref().map(|_| target.is_some()),
            "Verify the linked checkout and its Git metadata.",
        ),
        (
            "worktree_id",
            target.map(|t| {
                let path = t.private.join("agentic-git-worktree-id");
                missing(&path)
                    || (fs::symlink_metadata(path).is_ok_and(|m| m.is_file() && m.len() == 32)
                        && identity::id_in(&t.private, false).is_ok())
            }),
            "The existing worktree ID could not be read or validated.",
        ),
        (
            "index",
            target.map(|t| readable_index(&git, t)),
            "Check for an index lock, unreadable index or unsupported staged backup entries.",
        ),
        (
            "temporary_files",
            target.map(|t| super::scratch::parent(&t.private).is_ok_and(|dir| probe(&dir, false))),
            "The temporary directory did not allow a probe file.",
        ),
        (
            "worktree_metadata",
            target.map(|t| {
                probe(
                    &t.private,
                    missing(&t.private.join("agentic-git-worktree-id")),
                )
            }),
            "Cannot write private worktree metadata. Check filesystem or sandbox permissions.",
        ),
        (
            "objects",
            target.map(|t| probe(&t.common.join("objects"), false)),
            "Cannot write to the Git object directory.",
        ),
        (
            "refs",
            target.map(|t| ref_parent(&git, t, &agent).is_some_and(|p| probe(&p, false))),
            "The snapshot ref prefix is obstructed or inaccessible.",
        ),
    ];
    let ok = checks.iter().all(|(_, value, _)| *value == Some(true));
    if as_json {
        let fields: serde_json::Map<_, _> = checks
            .iter()
            .map(|(name, value, _)| ((*name).to_owned(), json!(value)))
            .collect();
        println!("{}", json!({"ok":ok,"mode":mode,"checks":fields}));
    } else if !verbose && crate::output::stdout() {
        use crate::output::text;
        if ok {
            println!(
                "{}",
                text(
                    "Snapshot checks passed · strict mode",
                    "快照檢查通過 · 嚴格模式"
                )
            );
        } else if let Some((name, _, message)) = checks.iter().find(|(_, v, _)| *v == Some(false)) {
            if crate::output::chinese() {
                let hint = match *name {
                    "shim_path" => "請在受管工作階段中執行 Git。",
                    "strict_mode" => "請啟用嚴格快照模式。",
                    "no_bypass" => "請關閉 Git 略過保護的設定。",
                    "git_environment" => "請移除 Git 目錄或索引的覆寫設定。",
                    "binding" => "請重新啟動受管工作階段。",
                    "bound_worktree" => "請切到指定工作區。",
                    "git_metadata" => "請檢查工作區的 Git 管理資料。",
                    "worktree_id" => "工作區識別碼無法讀取或驗證。",
                    "index" => "請檢查索引鎖定和暫存內容。",
                    "temporary_files" => "無法寫入暫存目錄。",
                    "worktree_metadata" => "無法寫入工作區管理資料。請檢查權限。",
                    "objects" => "無法寫入 Git 物件目錄。",
                    "refs" => "無法寫入快照參照。",
                    _ => message,
                };
                println!("檢查未通過  {hint}");
            } else {
                println!("Check failed  [{name}] {message}");
            }
            println!(
                "{}",
                text(
                    "All checks · agentic-git snapshots doctor --verbose",
                    "完整檢查  agentic-git snapshots doctor --verbose"
                )
            );
        } else {
            println!(
                "{}",
                text(
                    "Incomplete checks. Run agentic-git snapshots doctor --verbose.",
                    "檢查未完成。請執行 agentic-git snapshots doctor --verbose。"
                )
            );
        }
    } else {
        for (name, value, message) in checks {
            if value == Some(false) {
                println!("[{name}] {message}");
            }
        }
        let status = if ok { "passed" } else { "failed" };
        println!(
            "Snapshot prerequisites {status} (mode {mode}). No snapshot or restore was performed."
        );
    }
    ok
}
