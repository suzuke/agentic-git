//! OpenCode keeps its own Git index outside the checkout. Stripping its
//! --git-dir for a batch add would stage the whole batch in the user's index.
//! Preserve the target only for the narrowly defined snapshot protocol.
use super::{is_bound, resolve_commondir, Action, Binding};
use sha1::{Digest, Sha1};
use std::env;
use std::fmt::Write;
use std::fs;
use std::path::{Path, PathBuf};

const SETTINGS: [&str; 6] = [
    "-c",
    "core.autocrlf=false",
    "-c",
    "core.longpaths=true",
    "-c",
    "core.symlinks=true",
];
const ADD: [&str; 5] = [
    "add",
    "--all",
    "--sparse",
    "--pathspec-from-file=-",
    "--pathspec-file-nul",
];
const BRANCH_SETTINGS: [&str; 11] = [
    "--no-optional-locks",
    "-c",
    "core.autocrlf=false",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.longpaths=true",
    "-c",
    "core.symlinks=true",
    "-c",
    "core.quotepath=false",
];

pub(super) fn classify_store(
    globals: &[String],
    command: &[String],
    binding: &Binding,
) -> Option<Action> {
    let sub = command.first()?.as_str();
    if sub == "for-each-ref"
        && globals == BRANCH_SETTINGS
        && command == ["for-each-ref", "--format=%(refname:short)", "refs/heads"]
    {
        // OpenCode's local branch inventory never targets another checkout.
        return bound_root(binding).map(|_| Action::Passthrough);
    }
    if !globals
        .iter()
        .any(|s| s == "--git-dir" || s.starts_with("--git-dir="))
    {
        return None;
    }
    // Recognize a possibly malformed request before validating it. In
    // particular a wrong store must never fall back to a normal ChdirPass add.
    let store_path = globals.iter().any(|s| s.contains("/opencode/snapshot/"));
    let batch_add = sub == "add"
        && command
            .iter()
            .any(|s| s.starts_with("--pathspec-from-file"));
    if !(batch_add
        || matches!(sub, "diff-files" | "write-tree" | "check-ignore")
        // These existing reads/config calls already keep the original git-dir.
        // In particular, never turn a private checkout or restore into one
        // targeting the bound worktree if the protocol changes.
        || (store_path && !matches!(sub, "config" | "diff" | "show")))
    {
        return None;
    }
    if valid_request(globals, command, binding) {
        Some(Action::Passthrough)
    } else {
        Some(Action::Deny("unverified external Git directory or unsupported snapshot operation; refusing to redirect it into the bound index".into()))
    }
}

fn bound_root(binding: &Binding) -> Option<PathBuf> {
    if !is_bound(binding)
        || [
            "GIT_DIR",
            "GIT_COMMON_DIR",
            "GIT_WORK_TREE",
            "GIT_INDEX_FILE",
            "GIT_OBJECT_DIRECTORY",
            "GIT_ALTERNATE_OBJECT_DIRECTORIES",
            "GIT_CONFIG_PARAMETERS",
            "GIT_CONFIG_COUNT",
        ]
        .iter()
        .any(|key| env::var_os(key).is_some())
    {
        return None;
    }
    let wt = fs::canonicalize(binding.worktree.as_deref()?).ok()?;
    (env::current_dir().ok()? == wt).then_some(wt)
}

fn valid_request(globals: &[String], command: &[String], binding: &Binding) -> bool {
    let [settings @ .., git_flag, git_dir, tree_flag, tree] = globals else {
        return false;
    };
    let Some(wt) = bound_root(binding) else {
        return false;
    };
    if git_flag != "--git-dir" || tree_flag != "--work-tree" || Path::new(tree) != wt {
        return false;
    }
    let git_dir = Path::new(git_dir);
    let read_settings = settings.len() == 8
        && settings[..6] == SETTINGS
        && settings[6..] == ["-c", "core.quotepath=false"];
    if command == ["check-ignore", "--no-index", "--stdin", "-z"] {
        // This read compares against the bound project's ignore rules.
        return read_settings && git_dir == wt.join(".git");
    }
    let supported = (read_settings
        && (command == ["diff-files", "--name-only", "-z", "--", "."]
            || command
                == [
                    "ls-files",
                    "--full-name",
                    "--others",
                    "--exclude-standard",
                    "-z",
                    "--",
                    ".",
                ]))
        || (settings.is_empty() && command == ["write-tree"])
        || (settings == SETTINGS && (command == ADD || command == ["cat-file", "--batch"]));
    supported && independent_store(git_dir, &wt)
}

fn independent_store(store: &Path, wt: &Path) -> bool {
    let Some(data) = env::var_os("XDG_DATA_HOME")
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
        .or_else(|| env::var_os("HOME").map(|h| PathBuf::from(h).join(".local/share")))
    else {
        return false;
    };
    if !data.is_absolute() {
        return false;
    }
    let Some(project) = store
        .parent()
        .and_then(Path::file_name)
        .and_then(|s| s.to_str())
    else {
        return false;
    };
    if !matches!(project.len(), 40 | 64)
        || !project
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
    {
        return false;
    }
    // OpenCode 1.19 names the leaf after the SHA-1 of the absolute worktree path.
    let digest = Sha1::digest(wt.as_os_str().as_encoded_bytes());
    let mut name = String::with_capacity(40);
    for byte in digest {
        write!(name, "{byte:02x}").expect("writing to String cannot fail");
    }
    let suffix = Path::new("opencode/snapshot").join(project).join(name);
    if store != data.join(&suffix) {
        return false;
    }
    let (Ok(base), Ok(actual), Some(common)) = (
        fs::canonicalize(data),
        fs::canonicalize(store),
        resolve_commondir(wt),
    ) else {
        return false;
    };
    if actual != base.join(suffix)
        || actual.starts_with(wt)
        || wt.starts_with(&actual)
        || actual.starts_with(&common)
        || common.starts_with(&actual)
    {
        return false;
    }
    // Never share an index or redirect writes via a linked Git directory.
    for file in ["commondir", "gitdir"] {
        if !matches!(fs::symlink_metadata(store.join(file)), Err(e) if e.kind() == std::io::ErrorKind::NotFound)
        {
            return false;
        }
    }
    for file in ["HEAD", "config", "index", "objects", "refs"] {
        match fs::symlink_metadata(store.join(file)) {
            Ok(m) if matches!(file, "objects" | "refs") && m.is_dir() => {}
            Ok(m) if !matches!(file, "objects" | "refs") && m.is_file() => {}
            Err(e) if file == "index" && e.kind() == std::io::ErrorKind::NotFound => {}
            _ => return false,
        }
    }
    // OpenCode seeds its private index from the bound repository and borrows
    // existing objects via a read-only alternate. Git writes new objects into
    // the store. Accept only this one literal path, never another repository.
    let info = store.join("objects/info");
    match fs::symlink_metadata(&info) {
        Ok(m) if m.is_dir() => {}
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return true,
        _ => return false,
    }
    let alternates = info.join("alternates");
    let objects = common.join("objects");
    match fs::symlink_metadata(&alternates) {
        Err(e) => e.kind() == std::io::ErrorKind::NotFound,
        Ok(m) if m.is_file() && m.len() < 8192 => {
            let mut expected = objects.as_os_str().as_encoded_bytes().to_vec();
            if expected.contains(&b'\n')
                || !fs::symlink_metadata(&objects).is_ok_and(|m| m.is_dir())
            {
                return false;
            }
            expected.push(b'\n');
            fs::read(alternates).is_ok_and(|contents| contents == expected)
        }
        _ => false,
    }
}
