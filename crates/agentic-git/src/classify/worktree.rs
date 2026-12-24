//! Resolve the execution directory once. A snapshot always belongs to the
//! signed worktree root, while a pathspec may be relative to a subdirectory.
use super::{find_git_dir, is_mutating_local, submodule_op_is_write, Action};
use std::env;
use std::fs;
use std::path::Path;

const WRONG_TARGET: &str =
    "worktree mismatch. Run in the assigned worktree without Git directory overrides.";

pub(super) fn routed_paths(command: &str) -> bool {
    matches!(command, "checkout" | "switch" | "restore")
}

#[derive(Debug, Default)]
pub(crate) struct RestoreTargets<'a> {
    pub(crate) index: bool,
    pub(crate) worktree: bool,
    pub(crate) sources: Vec<&'a str>,
}

/// Use one parse for the index policy and the pre-discard snapshot. A
/// path named -S, or an argument to -s, is never a destination option.
pub(crate) fn restore_targets(rest: &[String]) -> RestoreTargets<'_> {
    let mut result = RestoreTargets::default();
    let mut tokens = rest.iter().map(String::as_str);
    while let Some(arg) = tokens.next() {
        match arg {
            "--" => break,
            "--staged" => result.index = true,
            "--worktree" => result.worktree = true,
            "--no-staged" => result.index = false,
            "--no-worktree" => result.worktree = false,
            s if s.starts_with("--so") => {
                let (name, value) = s.split_once('=').map_or((s, None), |(k, v)| (k, Some(v)));
                if "--source".starts_with(name) {
                    result.sources.extend(value.or_else(|| tokens.next()));
                }
            }
            s if (s.starts_with("--c") && "--conflict".starts_with(s))
                || (s.starts_with("--pathspec-fr") && "--pathspec-from-file".starts_with(s)) =>
            {
                tokens.next();
            }
            s if s.starts_with("--") => {
                // Git accepts long option abbreviations. An ambiguous
                // spelling must never suppress a worktree snapshot.
                if "--staged".starts_with(s) {
                    result.index = true;
                    result.worktree = true;
                }
                if "--worktree".starts_with(s) || "--no-staged".starts_with(s) {
                    result.worktree = true;
                }
            }
            s if s.starts_with('-') => {
                let mut flags = s[1..].chars();
                while let Some(flag) = flags.next() {
                    match flag {
                        'S' => result.index = true,
                        'W' => result.worktree = true,
                        's' => {
                            if flags.as_str().is_empty() {
                                result.sources.extend(tokens.next());
                            } else {
                                result.sources.push(flags.as_str());
                            }
                            break;
                        }
                        _ => {}
                    }
                }
            }
            _ => {}
        }
    }
    result.worktree |= !result.index;
    result
}

fn retargets_config(setting: &str) -> bool {
    let key = setting
        .split('=')
        .next()
        .unwrap_or_default()
        .to_ascii_lowercase();
    matches!(key.as_str(), "core.worktree" | "core.bare" | "include.path")
        || key.starts_with("includeif.")
}

fn config_environment_redirected() -> bool {
    if env::var_os("GIT_CONFIG_COUNT").is_some()
        && env::vars_os().any(|(name, value)| {
            name.to_string_lossy().starts_with("GIT_CONFIG_KEY_")
                && retargets_config(&value.to_string_lossy())
        })
    {
        return true;
    }
    // Parent git processes may forward -c settings through this shell-quoted
    // variable. Don't interpret the quoting or execute any of its contents.
    env::var_os("GIT_CONFIG_PARAMETERS").is_some_and(|params| {
        let lower = params.to_string_lossy().to_ascii_lowercase();
        ["core.worktree", "core.bare", "include.path", "includeif."]
            .iter()
            .any(|s| lower.contains(s))
    })
}

/// Validate the global options and distinguish explicit -C requests from
/// cwd-based routing. Only the global prefix is examined, never a filename.
fn explicit_directory(globals: &[String]) -> Result<bool, &'static str> {
    let mut tokens = globals.iter().map(String::as_str);
    let mut directory = None;
    while let Some(arg) = tokens.next() {
        match arg {
            "-C" => {
                let path = tokens.next().ok_or(WRONG_TARGET)?;
                let base = directory.get_or_insert(env::current_dir().map_err(|_| WRONG_TARGET)?);
                if !path.is_empty() {
                    base.push(path);
                }
                // Removing an invalid intermediate -C must never turn an
                // otherwise failing command into a successful discard.
                if !base.is_dir() {
                    return Err(WRONG_TARGET);
                }
            }
            "--git-dir" | "--work-tree" | "--bare" | "--namespace" => return Err(WRONG_TARGET),
            "-c" | "--config-env" => {
                if retargets_config(tokens.next().ok_or(WRONG_TARGET)?) {
                    return Err(WRONG_TARGET);
                }
            }
            "--exec-path" | "--super-prefix" => {
                tokens.next().ok_or(WRONG_TARGET)?;
            }
            _ if arg.starts_with("-C")
                || arg.starts_with("--git-dir=")
                || arg.starts_with("--work-tree=")
                || arg.starts_with("--namespace=") =>
            {
                return Err(WRONG_TARGET);
            }
            _ => {
                if arg
                    .strip_prefix("-c")
                    .or_else(|| arg.strip_prefix("--config-env="))
                    .is_some_and(retargets_config)
                {
                    return Err(WRONG_TARGET);
                }
            }
        }
    }
    Ok(directory.is_some())
}

pub(crate) fn bound_path_directory(
    action: &Action,
    args: &[String],
    globals: &[String],
    effective: &Path,
    foreign: bool,
) -> Result<Option<String>, String> {
    let (Action::ChdirPass(wt) | Action::CleanupAndChdirPushPass(wt)) = action else {
        return Ok(None);
    };
    let Some(command) = args.first().map(String::as_str) else {
        return Ok(None);
    };
    let local =
        is_mutating_local(command) && (command != "submodule" || submodule_op_is_write(&args[1..]));
    if !(local
        || routed_paths(command)
        || matches!(command, "push" | "update-ref" | "sparse-checkout"))
    {
        return Ok(None);
    }
    crate::snapshot::check_worktree_env("using the assigned worktree")?;
    if config_environment_redirected() {
        return Err(WRONG_TARGET.into());
    }
    let explicit = explicit_directory(globals)?;
    if local && foreign {
        // The foreign-repo policy will run Git with its original arguments.
        return Ok(None);
    }
    let relative = routed_paths(command)
        || matches!(
            command,
            "reset" | "add" | "rm" | "mv" | "commit" | "apply" | "update-index"
        );
    if !relative && !explicit {
        return Ok(None);
    }
    let root = fs::canonicalize(wt).map_err(|_| WRONG_TARGET)?;
    let target = fs::canonicalize(effective).map_err(|_| WRONG_TARGET)?;
    if !target.starts_with(&root) {
        if explicit {
            return Err(WRONG_TARGET.into());
        }
        // Preserve normal session routing from outside the assigned checkout.
        return Ok(None);
    }
    // An inner repo or a copied .git file must not claim a subdirectory.
    let private = find_git_dir(&root).ok_or(WRONG_TARGET)?;
    if !root.join(".git").exists()
        || target
            .ancestors()
            .take_while(|d| *d != root)
            .any(|d| d.join(".git").try_exists().unwrap_or(true))
        || target.starts_with(&private)
    {
        return Err(WRONG_TARGET.into());
    }
    if !relative {
        return Ok(None);
    }
    let dir = target
        .into_os_string()
        .into_string()
        .map_err(|_| WRONG_TARGET)?;
    Ok(Some(dir))
}
