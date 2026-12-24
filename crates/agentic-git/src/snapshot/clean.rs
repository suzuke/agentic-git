//! Git clean can remove files without "-f" (interactive or configured), and
//! repeating force permits deletion of nested repositories. Only a real dry
//! run is unconditionally safe. Keep flags separate from patterns and paths.
use super::git_bypass;
use crate::subcommand_index;
use std::path::Path;

#[derive(Default)]
pub(super) struct Clean {
    pub(super) dry_run: bool,
    interactive: bool,
    force: usize,
    reset_force: bool,
    ignores: bool,
    only_ignored: bool,
    insert_at: Option<usize>,
}

impl Clean {
    pub(super) fn parse(rest: &[String]) -> Self {
        let mut flags = Self::default();
        let mut args = rest.iter().enumerate();
        while let Some((index, arg)) = args.next() {
            if arg == "--" {
                flags.insert_at = Some(index);
                return flags;
            }
            let mut pattern = None;
            if let Some(long) = arg.strip_prefix("--") {
                // Git's parse-options accepts unambiguous long abbreviations.
                let (name, value) = long
                    .split_once('=')
                    .map_or((long, None), |(k, v)| (k, Some(v)));
                if "exclude".starts_with(name) {
                    pattern = value.or_else(|| args.next().map(|(_, s)| s.as_str()));
                    if pattern.is_none() {
                        return flags; // Preserve Git's missing-value error.
                    }
                } else if "dry-run".starts_with(name) {
                    flags.dry_run = true;
                } else if "no-dry-run".starts_with(name) {
                    flags.dry_run = false;
                } else if "force".starts_with(name) {
                    flags.force += 1;
                } else if "no-force".starts_with(name) {
                    flags.force = 0;
                    flags.reset_force = true;
                } else if "interactive".starts_with(name) {
                    flags.interactive = true;
                } else if "no-interactive".starts_with(name) {
                    flags.interactive = false;
                }
            } else if let Some(short) = arg.strip_prefix('-') {
                let mut options = short.chars();
                while let Some(c) = options.next() {
                    match c {
                        'f' => flags.force += 1,
                        'i' => flags.interactive = true,
                        'n' => flags.dry_run = true,
                        'x' => flags.ignores = true,
                        'X' => flags.only_ignored = true,
                        'e' => {
                            pattern = if options.as_str().is_empty() {
                                args.next().map(|(_, s)| s.as_str())
                            } else {
                                Some(options.as_str())
                            };
                            if pattern.is_none() {
                                return flags;
                            }
                            break;
                        }
                        _ => {}
                    }
                }
            }
            // Negated command-line exclusions can re-include ignored files.
            flags.ignores |= pattern.is_some_and(|p| p.starts_with('!'));
        }
        flags.insert_at = Some(rest.len());
        flags
    }
}

// Apply only to commands routed into a managed worktree. Keep the exclusion
// last so a user-supplied pattern cannot undo it. -X selects ignored files,
// so the marker must instead be marked as *not* ignored in that mode.
pub(crate) fn protect_marker(args: &mut Vec<String>) {
    let Some(i) = subcommand_index(args) else {
        return;
    };
    let flags = Clean::parse(&args[i + 1..]);
    if let Some(at) = flags.insert_at {
        let exclude = if flags.only_ignored {
            "--exclude=!/.agend-managed"
        } else {
            "--exclude=/.agend-managed"
        };
        args.insert(i + 1 + at, exclude.into());
    }
}

fn implicit_force(git: &str, dir: &Path, globals: &[String]) -> Result<bool, String> {
    let mut cmd = git_bypass(git);
    cmd.arg("-C").arg(dir);
    // Reproduce command-line config without applying a target override twice.
    let mut it = globals.iter();
    while let Some(arg) = it.next() {
        match arg.as_str() {
            "-c" | "--config-env" => {
                cmd.arg(arg).args(it.next());
            }
            "-C" | "--git-dir" | "--work-tree" | "--namespace" | "--super-prefix"
            | "--exec-path" => {
                it.next();
            }
            _ if arg.starts_with("-c") || arg.starts_with("--config-env=") => {
                cmd.arg(arg);
            }
            _ => {}
        }
    }
    let result = cmd
        .args(["config", "--bool", "--get", "clean.requireForce"])
        .output()
        .map_err(|e| e.to_string())?;
    match (result.status.code(), result.stdout.as_slice()) {
        (Some(1), b"") | (Some(0), b"true\n") => Ok(false),
        (Some(0), b"false\n") => Ok(true),
        _ => Err("cannot determine clean.requireForce".into()),
    }
}

pub(super) fn needs_snapshot(
    git: &str,
    dir: &Path,
    args: &[String],
    strict: bool,
) -> Result<bool, String> {
    let i = subcommand_index(args).ok_or("missing clean command")?;
    let flags = Clean::parse(&args[i + 1..]);
    if flags.dry_run || flags.insert_at.is_none() {
        return Ok(false);
    }
    let implicit = !flags.reset_force && implicit_force(git, dir, &args[..i])?;
    let force = flags.force + usize::from(implicit);
    if force == 0 && !flags.interactive {
        return Ok(false); // Git itself refuses an unforced, noninteractive clean.
    }
    if strict && (flags.ignores || flags.only_ignored) {
        return Err("ignored files are outside snapshot coverage".into());
    }
    if strict && force > 1 {
        return Err("clean could remove nested Git repositories that snapshots cannot recover; use a single force level (clean.requireForce=false already supplies one)".into());
    }
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn parse(args: &[&str]) -> Clean {
        Clean::parse(&args.iter().map(|s| s.to_string()).collect::<Vec<_>>())
    }

    #[test]
    fn distinguish_clean_options_from_exclusions_and_pathspecs() {
        let f = parse(&[
            "-dfe",
            "--",
            "--exclude=fixX",
            "-efile",
            "--",
            "-nfX",
            "--force",
        ]);
        assert_eq!(f.force, 1);
        assert_eq!(f.insert_at, Some(4));
        assert!(!f.ignores && !f.only_ignored && !f.dry_run && !f.interactive);
        for args in [
            &["--ex", "!*.log"][..],
            &["-fe!*.log"],
            &["--exclude=!*.log"],
        ] {
            assert!(parse(args).ignores);
        }
        assert_eq!(parse(&["--exclude"]).insert_at, None);
        assert_eq!(parse(&["-fe"]).insert_at, None);
    }

    #[test]
    fn respect_dry_run_and_force_resets() {
        assert!(parse(&["-ffnX", "-e", "--no-dry-run"]).dry_run);
        assert!(parse(&["--fo", "--dr"]).dry_run);
        assert!(!parse(&["-n", "--no-dr", "-f"]).dry_run);
        let f = parse(&["-ff", "--no-force", "--for", "-i"]);
        assert_eq!(f.force, 1);
        assert!(f.reset_force && f.interactive);
    }

    #[test]
    fn marker_exclusion_is_last_option_and_keeps_all_paths() {
        for (flags, pattern) in [("-df", "/.agend-managed"), ("-fX", "!/.agend-managed")] {
            let mut args: Vec<String> = ["-C", "here", "clean", flags, "-e", "--", "--", "-X"]
                .into_iter()
                .map(String::from)
                .collect();
            let original = args.clone();
            protect_marker(&mut args);
            assert_eq!(args.remove(6), format!("--exclude={pattern}"));
            assert_eq!(args, original);
        }
    }
}
