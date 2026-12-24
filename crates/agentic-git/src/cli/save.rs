//! Explicit, non-interactive snapshot creation.
use crate::{output, resolve_real_git, snapshot};
use std::path::Path;

fn parse(args: &[String]) -> Result<(&Path, bool), &'static str> {
    let mut args = args.iter();
    let mut repo = None;
    let mut json = false;
    while let Some(arg) = args.next() {
        match arg.as_str() {
            "--json" if !json => json = true,
            "--repo" if repo.is_none() => {
                let path = args
                    .next()
                    .filter(|p| !p.is_empty() && !p.starts_with('-'))
                    .ok_or("--repo requires a path")?;
                repo = Some(Path::new(path));
            }
            _ => return Err("expected [--repo <path>] [--json]"),
        }
    }
    Ok((repo.unwrap_or(Path::new(".")), json))
}

pub(super) fn run(args: &[String]) -> i32 {
    let (repo, json) = match parse(args) {
        Ok(opts) => opts,
        Err(reason) => {
            eprintln!("agentic-git: snapshots save: {reason}");
            return 2;
        }
    };
    match snapshot::save::save(&resolve_real_git(), repo) {
        Ok(saved) => {
            if json {
                println!("{}", saved.json());
            } else {
                println!(
                    "{} {}",
                    output::text("Saved", "已儲存"),
                    output::inline(&saved.snapshot.refname)
                );
            }
            0
        }
        Err(reason) => {
            eprintln!(
                "agentic-git: snapshots save: {}",
                output::inline(reason.trim())
            );
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn save_requires_unambiguous_options() {
        let words = |args: &str| {
            args.split_whitespace()
                .map(String::from)
                .collect::<Vec<_>>()
        };
        for bad in [
            "--repo",
            "--repo --json",
            "--repo . --repo .",
            "--json --json",
            "--dry-run",
            "--apply",
            "--verbose",
            "beta",
        ] {
            assert!(parse(&words(bad)).is_err(), "{bad}");
        }
        assert!(parse(&words("--json --repo ./-path"))
            .is_ok_and(|(p, json)| json && p == Path::new("./-path")));
        assert!(parse(&[]).is_ok_and(|(p, json)| !json && p == Path::new(".")));
    }
}
