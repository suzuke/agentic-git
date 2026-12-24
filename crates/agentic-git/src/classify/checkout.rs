//! Bound checkout/switch policy. The command name is the first argument.
//! Never infer a path restore from a leading flag or a trailing delimiter.
use super::{deny_unbound_else_chdir, is_gh_post_merge_cleanup_checkout, Action, Binding};

const CREATE: &str = "creating or resetting a branch requires the session owner";
const DETACH: &str = "detaching HEAD would leave the assigned branch";
const UNSUPPORTED: &str = "unrecognized option, use a supported full option name";
const AMBIGUOUS: &str = "ambiguous target, use git restore with explicit paths for files";

/// Return a possible branch name, None for an operation that stays here, or
/// an error for forms that can change HEAD independently of a positional name.
/// Only known options may precede a target. Git accepts abbreviated long options
/// (including --det), so skipping unknown flags is unsafe.
pub(crate) fn checkout_target(args: &[String]) -> Result<Option<&str>, &'static str> {
    let checkout = args.first().is_some_and(|s| s == "checkout");
    let mut tokens = args.iter().skip(1).map(String::as_str).peekable();
    let mut target = None;
    let mut options = true;
    while let Some(arg) = tokens.next() {
        if options && arg == "--" {
            // "checkout other --" changes branches. "switch -- other" does
            // too. Only checkout with an actual path after -- is unambiguous.
            if checkout && tokens.peek().is_some_and(|p| !p.is_empty()) {
                return Ok(None);
            }
            options = false;
            continue;
        }
        if !options || !arg.starts_with('-') || arg == "-" {
            if arg.is_empty() || target.replace(arg).is_some() {
                return Err(AMBIGUOUS);
            }
            continue;
        }
        match arg {
            "--quiet"
            | "--no-quiet"
            | "--force"
            | "--no-force"
            | "--merge"
            | "--no-merge"
            | "--progress"
            | "--no-progress"
            | "--recurse-submodules"
            | "--no-recurse-submodules"
            | "--guess"
            | "--no-guess"
            | "--overwrite-ignore"
            | "--no-overwrite-ignore"
            | "--ignore-other-worktrees"
            | "--no-ignore-other-worktrees"
            | "--no-track"
            | "--no-detach"
            | "--help" => {}
            "--discard-changes" | "--no-discard-changes" if !checkout => {}
            "--ours"
            | "--theirs"
            | "--patch"
            | "--overlay"
            | "--no-overlay"
            | "--ignore-skip-worktree-bits"
            | "--pathspec-file-nul"
                if checkout => {}
            "--pathspec-from-file" if !checkout => return Err(UNSUPPORTED),
            "--conflict" | "--pathspec-from-file" => {
                // Consume even a value named "--". A pathspec file can be
                // empty, so it does not make a separate branch target safe.
                tokens.next().ok_or(AMBIGUOUS)?;
            }
            "--detach" => return Err(DETACH),
            "--orphan" | "--create" | "--force-create" | "--track" => return Err(CREATE),
            s if s.starts_with("--") => match s.split_once('=').map(|(key, _)| key) {
                Some("--conflict" | "--recurse-submodules") => {}
                Some("--pathspec-from-file") if checkout => {}
                Some("--orphan" | "--create" | "--force-create" | "--track") => return Err(CREATE),
                _ => return Err(UNSUPPORTED),
            },
            group => {
                for flag in group[1..].chars() {
                    match flag {
                        'q' | 'f' | 'm' | 'h' => {}
                        '2' | '3' | 'l' | 'p' if checkout => {}
                        'd' => return Err(DETACH),
                        'b' | 'B' | 'c' | 'C' | 't' => return Err(CREATE),
                        _ => return Err(UNSUPPORTED),
                    }
                }
            }
        }
    }
    Ok(target)
}

pub(super) fn classify_bound(args: &[String], binding: &Binding, parent_is_gh: bool) -> Action {
    let assigned = binding.branch.as_deref().filter(|b| !b.is_empty());
    let target = match checkout_target(args) {
        Ok(None) => return deny_unbound_else_chdir(true, binding),
        Ok(Some(target)) => target,
        Err(why) => {
            return Action::Deny(format!(
                "cross-branch policy — {why}. Stay on {:?}.",
                assigned.unwrap_or("<assigned branch>")
            ));
        }
    };
    let Some(assigned) = assigned else {
        return Action::Deny(
            "cross-branch policy — no assigned branch. Check the session binding.".into(),
        );
    };
    if target == assigned {
        return deny_unbound_else_chdir(true, binding);
    }
    // Existing gh post-merge cleanup is a silent NO-OP, never a real switch.
    if args.len() == 2 && is_gh_post_merge_cleanup_checkout(target, parent_is_gh) {
        return Action::SilentExempt {
            target_branch: target.to_string(),
            reason: format!(
                "gh post-merge cleanup checkout to '{target}' \
                 from binding-branch '{assigned}' \
                 (parent process detected as `gh`); \
                 PR merge already succeeded — silent exit avoids \
                 noisy false-positive deny on the operator's terminal"
            ),
        };
    }
    // #3479: an unqualified file name can also be a branch.
    Action::Deny(format!(
        "cross-branch — assigned to '{assigned}', cannot switch to '{target}'. \
         If '{target}' is a file you meant to restore on the current branch, \
         use `git restore {target}` or `git checkout -- {target}` — \
         both pass; a bare `git checkout <path>` reads as a branch switch."
    ))
}
