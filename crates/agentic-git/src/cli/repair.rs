//! A repair is an owner operation. A preview ID is an optimistic check,
//! never permission to skip the receipt, binding, or content checks.
use super::triage;
use crate::output;
use crate::snapshot::drafts::{
    repair::{self, Action},
    REJECTED,
};
use serde_json::{json, Value};

const USAGE: &str = "Usage: agentic-git drafts repair --agent <name> --branch <branch> --retry-from <file> --expect-head <oid> [--expect-tree <oid>] (--dry-run | (--apply | --verify-backup | --rollback) --expect-plan <id>) [--json]";

fn parse(args: &[String]) -> Option<(Vec<String>, Action<'_>)> {
    let (mut verb, mut plan) = (None, None);
    let mut common = Vec::new();
    let mut it = args.iter();
    while let Some(key) = it.next() {
        match key.as_str() {
            "--dry-run" | "--apply" | "--verify-backup" | "--rollback" if verb.is_none() => {
                verb = Some(key.as_str());
            }
            "--expect-plan" if plan.is_none() => {
                let id = it.next()?;
                if id.len() != 64
                    || !id
                        .bytes()
                        .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
                {
                    return None;
                }
                plan = Some(id.as_str());
            }
            "--json" => common.push(key.clone()),
            "--agent" | "--branch" | "--expect-head" | "--expect-tree" | "--retry-from" => {
                common.push(key.clone());
                common.push(it.next()?.clone());
            }
            _ => return None,
        }
    }
    let operation = match (verb?, plan) {
        ("--dry-run", None) => Action::Preview,
        ("--apply", Some(id)) => Action::Apply(id),
        ("--verify-backup", Some(id)) => Action::Verify(id),
        ("--rollback", Some(id)) => Action::Rollback(id),
        _ => return None,
    };
    triage::parse(&common)?;
    Some((common, operation))
}

fn display(data: &Value) {
    let status = data["status"].as_str().unwrap_or_default();
    let next = match status {
        "preview" => output::text(
            "Preview only. Review these changes before approval.",
            "僅預覽。核准前請核對變更。",
        ),
        "applied" => output::text(
            "Repaired. Check the task before retrying.",
            "已修復。重試前請驗證任務。",
        ),
        "verified" => output::text("Backup verified.", "備份核對成功。"),
        "rolled_back" => output::text(
            "Restored the pre-repair versions. Hold dispatch.",
            "已復原至修復前。暫停派工。",
        ),
        "reverted" => output::text(
            "Repair failed and was rolled back. Hold dispatch.",
            "修復失敗，已復原。暫停派工。",
        ),
        "recovery_required" => output::text(
            "Repair incomplete. Preserve the backup and pause dispatch.",
            "修復未完成。保留備份，暫停派工。",
        ),
        _ => output::text(
            "Repair refused. Keep the worktree unchanged.",
            "拒絕修復。保留現場。",
        ),
    };
    if let Some(reason) = data["reason"].as_str() {
        println!("{next} [{reason}]");
    } else {
        println!("{next}");
    }
    if let Some(changes) = data["changes"].as_array() {
        for item in changes.iter().take(3) {
            println!(
                "  {}  {}",
                item["layer"].as_str().unwrap_or_default(),
                output::inline(&item["path"].to_string())
            );
        }
        if changes.len() > 3 {
            println!("  +{}  (--json)", changes.len() - 3);
        }
    }
    if let Some(id) = data["plan_id"].as_str() {
        println!("  plan_id  {id}");
    }
    if let Some(dir) = data["backup"]["directory"].as_str() {
        println!(
            "  {}  {:?}",
            output::text("Backup", "備份"),
            output::inline(dir)
        );
    }
}

pub(super) fn run(args: &[String]) -> i32 {
    let machine = args.iter().any(|v| v == "--json");
    let Some((common, action)) = parse(args) else {
        if machine {
            println!(
                "{}",
                json!({"ok":false,"status":"refused","reason":"invalid_request"})
            );
        } else {
            eprintln!("{USAGE}");
        }
        return 2;
    };
    triage::local_git();
    let request = triage::parse(&common).expect("validated request");
    let response = triage::with_owner(request, action.writes(), |context, verify| {
        repair::execute(context, action, verify)
    })
    .unwrap_or_else(|reason| json!({"ok":false,"status":"refused","reason":reason}));
    if machine {
        println!("{response}");
    } else {
        display(&response);
    }
    if response["ok"] == true {
        0
    } else {
        REJECTED
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn approval_is_explicit_and_single_use_in_the_request() {
        let base = format!(
            "--agent a --branch a/work --retry-from first --expect-head {} --json",
            "a".repeat(40)
        );
        let id = "1".repeat(64);
        let valid = |args: &str| {
            parse(
                &format!("{base} {args}")
                    .split_whitespace()
                    .map(str::to_owned)
                    .collect::<Vec<_>>(),
            )
            .is_some()
        };
        assert!(valid("--dry-run"));
        for verb in ["--apply", "--rollback", "--verify-backup"] {
            assert!(valid(&format!("{verb} --expect-plan {id}")));
            assert!(!valid(verb));
            assert!(!valid(&format!("--expect-plan {id} {verb} --dry-run")));
            assert!(!valid(&format!(
                "{verb} --expect-plan {id} --expect-plan {id}"
            )));
        }
        for bad in [
            "",
            "--",
            "--dry-run --dry-run",
            "--dry-run -- command",
            "--apply --expect-plan abc",
            "--dry-run --yes",
            "--dry-run --json",
        ] {
            assert!(!valid(bad));
        }
    }
}
