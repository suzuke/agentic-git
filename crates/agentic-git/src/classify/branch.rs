//! Branch refs and configuration are shared even across linked worktrees.
//! Classify Git's branch porcelain separately from checkout/switch.
use super::{find_git_dir, is_bound, Action, Binding, Path};

#[derive(Debug, PartialEq, Eq)]
enum Intent<'a> {
    Inspect,
    Create,
    Configure(Option<&'a str>),
    Restricted(&'static str),
}

const CHANGE: &str =
    "deleting, renaming or force-writing shared branches requires the session owner";
const OTHER: &str = "only configure your assigned branch";
const UNKNOWN: &str = "unrecognized branch option, use supported full option names";
const TARGET: &str = "use the assigned worktree without Git directory overrides";

// Unknown abbreviations such as --mov can mutate a ref. Accept the known
// query, non-overwriting creation and tracking forms, including short groups.
fn intent(args: &[String]) -> Intent<'_> {
    use Intent::*;
    let mut list = false;
    let mut create = false;
    let mut configure = false;
    let mut positional = None;
    let mut multiple = false;
    let mut options = true;
    let mut tokens = args.iter().skip(1).map(String::as_str);
    while let Some(arg) = tokens.next() {
        if !options || !arg.starts_with('-') || arg == "-" {
            multiple |= positional.replace(arg).is_some();
            continue;
        }
        match arg {
            "--" => options = false,
            "--move" | "--delete" | "--force" => return Restricted(CHANGE),
            "--copy" | "--create-reflog" | "--recurse-submodules" => create = true,
            "--unset-upstream" | "--edit-description" => configure = true,
            "--set-upstream-to" | "--format" | "--sort" => {
                if tokens.next().is_none_or(|v| v.starts_with('-')) {
                    return Restricted(UNKNOWN);
                }
                configure |= arg == "--set-upstream-to";
            }
            "--show-current" | "--list" | "--all" | "--remotes" | "--merged" | "--no-merged"
            | "--contains" | "--no-contains" | "--points-at" => list = true,
            "--help" | "--verbose" | "--quiet" | "--no-verbose" | "--no-quiet" | "--color"
            | "--no-color" | "--column" | "--no-column" | "--abbrev" | "--no-abbrev"
            | "--ignore-case" | "--omit-empty" | "--track" | "--no-track" => {}
            arg if arg.starts_with("--") => match arg.split_once('=').map(|(key, _)| key) {
                Some("--color" | "--format" | "--column" | "--sort" | "--track" | "--abbrev") => {}
                Some(
                    "--merged" | "--no-merged" | "--contains" | "--no-contains" | "--points-at",
                ) => list = true,
                Some("--set-upstream-to") => configure = true,
                _ => return Restricted(UNKNOWN),
            },
            group => {
                let mut flags = group[1..].chars();
                while let Some(flag) = flags.next() {
                    match flag {
                        'd' | 'D' | 'm' | 'M' | 'C' | 'f' => return Restricted(CHANGE),
                        'a' | 'r' | 'l' => list = true,
                        'v' | 'q' | 'i' | 'h' | 't' => {}
                        'c' => create = true,
                        'u' => {
                            // -u takes the rest of this group or the next token.
                            if flags.as_str().is_empty()
                                && tokens.next().is_none_or(|v| v.starts_with('-'))
                            {
                                return Restricted(UNKNOWN);
                            }
                            configure = true;
                            break;
                        }
                        _ => return Restricted(UNKNOWN),
                    }
                }
            }
        }
    }
    if configure {
        if multiple || create || list {
            return Restricted(OTHER);
        }
        return Configure(positional);
    }
    if create || (!list && positional.is_some()) {
        Create
    } else {
        Inspect
    }
}

pub(super) fn may_write(args: &[String]) -> bool {
    intent(args) != Intent::Inspect
}

/// Apply after confirmed independent-repo routing, before the non-repo
/// read exception. Never turn an existing denial into a pass.
pub(crate) fn guard_shared_branch(
    action: Action,
    globals: &[String],
    args: &[String],
    binding: &Binding,
    effective_target: &Path,
) -> Action {
    if !args.first().is_some_and(|s| s == "branch")
        || !matches!(action, Action::ChdirPass(_) | Action::Passthrough)
    {
        return action;
    }
    let op = intent(args);
    if op == Intent::Inspect {
        return action;
    }
    let Some(wt) = binding.worktree.as_deref().filter(|_| is_bound(binding)) else {
        return Action::Deny("unbound — no active task assignment".into());
    };
    let deny = |why| {
        Action::Deny(format!(
            "cross-branch policy — {why}. Use git branch --list to inspect."
        ))
    };
    // A foreign -C directory proves nothing about an explicit --git-dir.
    if globals.iter().any(|g| {
        matches!(
            g.split('=').next(),
            Some("--git-dir" | "--work-tree" | "--bare")
        )
    }) || ["GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"]
        .iter()
        .any(|k| std::env::var_os(k).is_some())
    {
        return deny(TARGET);
    }
    if matches!(action, Action::Passthrough) {
        return action;
    }
    match op {
        Intent::Restricted(why) => deny(why),
        Intent::Configure(target) => {
            let Some(assigned) = binding.branch.as_deref().filter(|b| !b.is_empty()) else {
                return deny(OTHER);
            };
            if let Some(name) = target {
                if name != assigned {
                    return deny(OTHER);
                }
            } else {
                // An implicit target depends on the actual checkout. A leading
                // -C can otherwise change the canonical branch's configuration.
                let Some(private) = find_git_dir(Path::new(wt)) else {
                    return deny(TARGET);
                };
                if find_git_dir(effective_target).as_ref() != Some(&private)
                    || !std::fs::read_to_string(private.join("HEAD"))
                        .is_ok_and(|s| s.trim_end() == format!("ref: refs/heads/{assigned}"))
                {
                    return deny(TARGET);
                }
            }
            action
        }
        Intent::Create | Intent::Inspect => action,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(case: &str) -> Vec<String> {
        std::iter::once("branch")
            .chain(case.split_whitespace())
            .map(String::from)
            .collect()
    }

    #[test]
    fn distinguish_patterns_from_non_overwriting_creates() {
        for flags in [
            "",
            "-avv",
            "--show-current",
            "--no-color --list beta/*",
            "--contains HEAD",
            "--no-merged=main",
            "--points-at HEAD",
            "--format %(refname) -l -- -D",
            "--sort=-committerdate --list",
            "-r --list origin/*",
        ] {
            assert_eq!(intent(&parse(flags)), Intent::Inspect, "{flags}");
        }
        for flags in [
            "backup",
            "-c copy",
            "--copy old new",
            "-v other",
            "--format=%(refname) ref",
            "-- ref",
        ] {
            assert_eq!(intent(&parse(flags)), Intent::Create, "{flags}");
        }
    }

    #[test]
    fn refuse_destructive_and_ambiguous_forms() {
        for flags in [
            "-D other",
            "-qd other",
            "--del other",
            "--move old new",
            "--mov old new",
            "-qM old new",
            "--copy --force other",
            "-f other",
            "-rD origin/other",
            "--set-upstream-to -- beta/work",
            "--format -- -D other",
            "-uother b c",
        ] {
            assert!(
                matches!(intent(&parse(flags)), Intent::Restricted(_)),
                "{flags}"
            );
        }
    }

    #[test]
    fn tracking_values_are_not_the_branch_being_configured() {
        for flags in [
            "-umain",
            "-quorigin/main",
            "--set-upstream-to other",
            "--unset-upstream",
        ] {
            assert_eq!(intent(&parse(flags)), Intent::Configure(None), "{flags}");
        }
        for flags in [
            "-u main beta",
            "-qumain beta",
            "--set-upstream-to=main beta",
            "--unset-upstream -- beta",
        ] {
            assert_eq!(
                intent(&parse(flags)),
                Intent::Configure(Some("beta")),
                "{flags}"
            );
        }
    }
}
