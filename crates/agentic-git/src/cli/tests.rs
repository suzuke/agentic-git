use super::*;

// ── Δ3 v3: agent-name accept/reject matrix ──────────────────────────────

#[test]
fn agent_name_accepts_valid_names() {
    for v in [
        "a",
        "agent1",
        "run-ab12cd34ef56",
        "my.agent",
        "a-b_c.d",
        "z9",
        &"a".repeat(64),
    ] {
        assert!(validate_agent_name(v).is_ok(), "{v:?} should be accepted");
    }
}

#[test]
fn agent_name_rejects_v2_traversal_and_shape_cases() {
    // Original v2 test list: `../x`, `a/b`, `.hidden`, empty, >64 chars.
    for v in ["../x", "a/b", ".hidden", "", &"a".repeat(65)] {
        assert!(validate_agent_name(v).is_err(), "{v:?} must be rejected");
    }
}

#[test]
fn agent_name_rejects_v3_case_and_device_name_cases() {
    // Δ3 v3 round-2 additions: CON, con, Nul.log, Agent (uppercase), agent., com1.
    for v in ["CON", "con", "Nul.log", "Agent", "agent.", "com1"] {
        assert!(validate_agent_name(v).is_err(), "{v:?} must be rejected");
    }
}

#[test]
fn agent_name_rejects_leading_dot_or_dash() {
    for v in [".a", "-a"] {
        assert!(validate_agent_name(v).is_err(), "{v:?} must be rejected");
    }
}

#[test]
fn agent_name_reserved_device_name_check_is_stem_only() {
    // "console" is NOT "CON" — must not be over-blocked (full-stem match only).
    assert!(validate_agent_name("console").is_ok());
    assert!(validate_agent_name("commander").is_ok());
    // But "com1.log" IS blocked (stem before first '.' is "com1").
    assert!(validate_agent_name("com1.log").is_err());
}

#[test]
fn default_agent_name_is_always_valid() {
    for _ in 0..20 {
        let name = default_agent_name();
        assert!(
            validate_agent_name(&name).is_ok(),
            "generated default agent name {name:?} must itself be valid"
        );
        assert!(name.starts_with("run-"));
    }
}

// ── `run` argument parsing ───────────────────────────────────────────────

#[test]
fn parse_run_args_full_form() {
    let args: Vec<String> = [
        "--agent",
        "foo",
        "--branch",
        "feat/x",
        "--base",
        "origin/main",
        "--",
        "claude",
        "-x",
    ]
    .iter()
    .map(|s| s.to_string())
    .collect();
    let parsed = parse_run_args(&args).expect("should parse");
    assert_eq!(parsed.agent.as_deref(), Some("foo"));
    assert_eq!(parsed.branch.as_deref(), Some("feat/x"));
    assert_eq!(parsed.base.as_deref(), Some("origin/main"));
    assert_eq!(parsed.cmd, vec!["claude".to_string(), "-x".to_string()]);
}

#[test]
fn parse_run_args_minimal_form() {
    let args: Vec<String> = ["--branch", "feat/x", "--", "claude"]
        .iter()
        .map(|s| s.to_string())
        .collect();
    let parsed = parse_run_args(&args).expect("should parse");
    assert_eq!(parsed.agent, None);
    assert_eq!(parsed.branch.as_deref(), Some("feat/x"));
    assert_eq!(parsed.base, None);
    assert_eq!(parsed.cmd, vec!["claude".to_string()]);
}

#[test]
fn parse_run_checkpoint_is_explicit_and_precedes_separator() {
    let parse =
        |s: &str| parse_run_args(&s.split_whitespace().map(String::from).collect::<Vec<_>>());
    let run = parse("--no-summary --checkpoint -- task --flag").expect("checkpoint");
    assert!(run.checkpoint && run.no_summary);
    assert_eq!(run.cmd, ["task", "--flag"]);
    let plain = parse("-- task --checkpoint").expect("ordinary session");
    assert!(!plain.checkpoint);
    assert_eq!(plain.cmd, ["task", "--checkpoint"]);
    for flag in ["--agent", "--base", "--branch", "--checkpoint"] {
        assert!(parse(&format!("{flag} --checkpoint -- task")).is_err());
    }
}

#[test]
fn protect_drafts_is_opt_in_and_only_parsed_before_separator() {
    let parse =
        |s: &str| parse_run_args(&s.split_whitespace().map(String::from).collect::<Vec<_>>());
    let run = parse("--protect-drafts --checkpoint-file receipt -- task").unwrap();
    assert!(run.protect_drafts);
    assert_eq!(run.checkpoint_file.as_deref(), Some(Path::new("receipt")));
    assert!(parse("--protect-drafts --protect-drafts -- task").is_err());
    let plain = parse("-- task --protect-drafts").unwrap();
    assert!(!plain.protect_drafts);
    assert_eq!(plain.cmd, ["task", "--protect-drafts"]);
}

#[test]
fn retry_requires_both_the_receipt_and_the_reviewed_commit() {
    let parse =
        |s: &str| parse_run_args(&s.split_whitespace().map(String::from).collect::<Vec<_>>());
    for len in [40, 64] {
        let oid = "a".repeat(len);
        let flags = format!("--retry-from first.json --expect-head {oid}");
        let parsed = parse(&format!("--protect-drafts {flags} -- run-child")).unwrap();
        assert_eq!(parsed.retry_from.as_deref(), Some(Path::new("first.json")));
        assert_eq!(parsed.expect_head.as_deref(), Some(oid.as_str()));
        let plain = parse(&format!("-- run-child {flags}")).unwrap();
        assert!(plain.retry_from.is_none() && plain.expect_head.is_none());
        assert_eq!(plain.cmd.len(), 5);
        for invalid in [
            flags.clone(),
            "--protect-drafts --retry-from first.json".to_owned(),
            format!("--protect-drafts --expect-head {oid}"),
            format!("--protect-drafts --base main {flags}"),
            format!("--protect-drafts {flags} --retry-from second.json"),
            format!("--protect-drafts {flags} --expect-head {oid}"),
            format!("--protect-drafts --retry-from --expect-head {oid}"),
        ] {
            assert!(parse(&format!("{invalid} -- child")).is_err(), "{invalid}");
        }
    }
    for bad in ["HEAD", "main", "01234567", &"0".repeat(40), &"x".repeat(64)] {
        assert!(parse(&format!(
            "--protect-drafts --retry-from first --expect-head {bad} -- task"
        ))
        .is_err());
    }
}

#[test]
fn parse_checkpoint_file_keeps_child_arguments_separate() {
    let parse =
        |s: &str| parse_run_args(&s.split_whitespace().map(String::from).collect::<Vec<_>>());
    let run = parse("--checkpoint-file ../task.json -- task --checkpoint-file").expect("file");
    assert_eq!(
        run.checkpoint_file.as_deref(),
        Some(Path::new("../task.json"))
    );
    assert_eq!(run.cmd, ["task", "--checkpoint-file"]);
    for invalid in [
        "--checkpoint-file -- task",
        "--checkpoint-file --checkpoint -- task",
        "--checkpoint-file ../x --checkpoint-file ../y -- task",
    ] {
        assert!(parse(invalid).is_err(), "{invalid}");
    }
}

#[test]
fn parse_run_args_missing_separator_errors() {
    let args: Vec<String> = ["--branch", "feat/x"]
        .iter()
        .map(|s| s.to_string())
        .collect();
    assert!(parse_run_args(&args).is_err());
}

#[test]
fn parse_run_args_empty_command_after_separator_errors() {
    let args: Vec<String> = ["--branch", "feat/x", "--"]
        .iter()
        .map(|s| s.to_string())
        .collect();
    assert!(parse_run_args(&args).is_err());
}

#[test]
fn parse_run_args_missing_flag_value_errors() {
    let args: Vec<String> = ["--branch"].iter().map(|s| s.to_string()).collect();
    assert!(parse_run_args(&args).is_err());
}

#[test]
fn parse_run_args_unknown_flag_errors() {
    let args: Vec<String> = ["--nope", "x", "--", "claude"]
        .iter()
        .map(|s| s.to_string())
        .collect();
    assert!(parse_run_args(&args).is_err());
}

#[test]
fn parse_run_args_no_args_errors() {
    assert!(parse_run_args(&[]).is_err());
}

// ── default_branch ────────────────────────────────────────────────────────

#[test]
fn default_branch_embeds_agent_and_looks_like_a_timestamp() {
    let b = default_branch("my-agent");
    assert!(b.starts_with("agent/my-agent/"));
    let suffix = b.rsplit('/').next().unwrap();
    assert_eq!(suffix.len(), "yyyymmdd-hhmm".len());
    assert!(suffix.chars().all(|c| c.is_ascii_digit() || c == '-'));
}

// ── hex_lower ─────────────────────────────────────────────────────────────

#[test]
fn hex_lower_is_lowercase_and_correct_length() {
    let out = hex_lower(&[0xAB, 0x0F, 0x00]);
    assert_eq!(out, "ab0f00");
}

// ── Δ4 reuse predicate (unit-level, no real git — exercised via fixtures) ──

#[test]
fn check_reuse_none_when_no_binding_present() {
    let home = std::env::temp_dir().join(format!(
        "agentic-git-cli-reuse-none-{}-{}",
        std::process::id(),
        line!()
    ));
    let _ = std::fs::remove_dir_all(&home);
    std::fs::create_dir_all(home.join("runtime").join("agent-x")).unwrap();
    let result = check_reuse(
        &home,
        "agent-x",
        "feat/x",
        Path::new("/nonexistent/wt"),
        Path::new("/nonexistent/repo"),
        "git",
        marker::Mode::Reuse,
    );
    assert!(result.is_none(), "no binding.json → None (fresh path)");
    std::fs::remove_dir_all(&home).ok();
}

#[test]
fn check_reuse_branch_mismatch_is_hard_error() {
    let home = std::env::temp_dir().join(format!(
        "agentic-git-cli-reuse-mismatch-{}-{}",
        std::process::id(),
        line!()
    ));
    let _ = std::fs::remove_dir_all(&home);
    let dir = home.join("runtime").join("agent-x");
    std::fs::create_dir_all(&dir).unwrap();
    std::fs::write(
        dir.join("binding.json"),
        serde_json::json!({
            "version": 1,
            "agent": "agent-x",
            "task_id": "run-session-1",
            "branch": "old-branch",
            "issued_at": "2026-01-01T00:00:00Z",
            "worktree": "/some/wt",
            "source_repo": "/some/repo",
        })
        .to_string(),
    )
    .unwrap();
    let bytes = std::fs::read(dir.join("binding.json")).unwrap();
    let tag = integrity_core::sign_binding(&home, &bytes).unwrap();
    std::fs::write(dir.join("binding.json.sig"), tag).unwrap();
    let result = check_reuse(
        &home,
        "agent-x",
        "new-branch",
        Path::new("/some/wt"),
        Path::new("/some/repo"),
        "git",
        marker::Mode::Reuse,
    );
    match result {
        Some(Err(reason)) => assert!(
            reason.contains("branch"),
            "reason should mention branch mismatch: {reason}"
        ),
        other => panic!("expected Some(Err(..)) branch mismatch, got {other:?}"),
    }
    std::fs::remove_dir_all(&home).ok();
}

// (Δ2 `open_new_0600` 0600-at-birth test moved to agentic-git-core with the helper
// in P1a — see integrity_core::p1a_contract::key_tmp_file_is_0600_at_creation.)

#[test]
fn restore_accepts_full_oid_only_with_explicit_ref() {
    let reference = "refs/agentic-git/snapshots/a/sample";
    for len in [40, 64] {
        let oid = "A".repeat(len);
        let args = ["--expect-oid", &oid, "--index-only", reference, "--dry-run"].map(String::from);
        let (repo, opts) = parse_restore_args(&args).unwrap();
        assert_eq!(repo, Path::new("."));
        assert_eq!(opts.target_ref, Some(reference));
        assert_eq!(opts.expect_oid, Some(oid.as_str()));
        assert!(opts.mode == RestoreMode::IndexOnly && opts.preview == Some(Preview::Text));
    }
}

#[test]
fn receipt_pins_one_json_plan_and_requires_its_id_for_apply() {
    let id = "1a".repeat(32);
    let preview = ["--receipt", "task.json", "--dry-run", "--json"];
    let args = preview.map(String::from);
    let (repo, opts) = parse_restore_args(&args).unwrap();
    assert_eq!(repo, Path::new("."));
    assert_eq!(opts.receipt, Some(Path::new("task.json")));
    assert!(opts.with_plan_id && opts.preview == Some(Preview::Json));
    assert!(opts.expect_oid.is_none() && opts.target_ref.is_none());
    let apply = [
        "--json",
        "--apply",
        "--receipt",
        "a file",
        "--repo",
        "tree",
        "--expect-plan",
        &id,
    ]
    .map(String::from);
    let (repo, opts) = parse_restore_args(&apply).unwrap();
    assert_eq!(repo, Path::new("tree"));
    assert!(opts.apply_json && !opts.with_plan_id);
    assert_eq!(opts.expect_plan, Some(id.as_str()));
    assert_eq!(opts.receipt, Some(Path::new("a file")));
    for extra in [
        vec!["--receipt", "second"],
        vec!["--yes"],
        vec!["-y"],
        vec!["refs/agentic-git/snapshots/a/sample"],
        vec!["--expect-oid", &id],
        vec!["--apply", "--expect-plan", &id],
        vec!["--expect-plan", &id],
    ] {
        let args: Vec<_> = preview.into_iter().chain(extra).map(String::from).collect();
        assert!(parse_restore_args(&args).is_err(), "accepted {args:?}");
    }
    for bad in [
        "--receipt",
        "--receipt --dry-run --json",
        "--receipt - --dry-run --json",
        "--receipt file",
        "--receipt file --dry-run",
        "--receipt file --json",
        "--receipt file --apply --json",
        "--receipt file --apply --json --with-plan-id",
        "--receipt file --apply --expect-plan",
    ] {
        let args: Vec<_> = bad.split_whitespace().map(String::from).collect();
        assert!(parse_restore_args(&args).is_err(), "accepted {args:?}");
    }
}

#[test]
fn plan_id_is_opt_in_and_requires_the_correct_json_operation() {
    let preview = ["--dry-run", "--json", "--with-plan-id"].map(String::from);
    let (_, opts) = parse_restore_args(&preview).unwrap();
    assert!(opts.with_plan_id && opts.expect_plan.is_none());
    let id = "5f".repeat(32);
    let oid = "1".repeat(40);
    let reference = "refs/agentic-git/snapshots/a/test";
    let base = [reference, "--expect-oid", &oid, "--apply", "--json"];
    let mut args = base.map(String::from).to_vec();
    let (_, opts) = parse_restore_args(&args).unwrap();
    assert!(!opts.with_plan_id && opts.expect_plan.is_none());
    args.extend(["--expect-plan", &id].map(String::from));
    let (_, opts) = parse_restore_args(&args).unwrap();
    assert!(!opts.with_plan_id && opts.expect_plan == Some(id.as_str()));

    for extra in [
        vec!["--with-plan-id"],
        vec!["--expect-plan"],
        vec!["--expect-plan", &id, "--expect-plan", &id],
        vec!["--expect-plan", &id, "--dry-run"],
    ] {
        let args: Vec<_> = base.into_iter().chain(extra).map(String::from).collect();
        assert!(parse_restore_args(&args).is_err());
    }
    for invalid in [
        "f".repeat(63),
        "b".repeat(65),
        "z".repeat(64),
        id.to_uppercase(),
    ] {
        let mut args = base.map(String::from).to_vec();
        args.extend(["--expect-plan".to_owned(), invalid]);
        assert!(parse_restore_args(&args).is_err());
    }
    for invalid in [
        vec![reference, "--expect-plan", &id],
        vec![reference, "--with-plan-id", "--dry-run"],
        vec!["--dry-run", "--json", "--expect-plan", &id],
        vec!["--apply", "--json", "--expect-plan", &id],
        vec!["--dry-run", "--json", "--with-plan-id", "--with-plan-id"],
    ] {
        let args: Vec<_> = invalid.into_iter().map(String::from).collect();
        assert!(parse_restore_args(&args).is_err());
    }
}

#[test]
fn restore_rejects_implicit_or_malformed_oid_selection() {
    let reference = "refs/agentic-git/snapshots/a/sample";
    let valid = "1".repeat(40);
    let invalid = [
        "".to_owned(),
        "HEAD".to_owned(),
        "0".repeat(40),
        "0".repeat(64),
        "a".repeat(7),
        "a".repeat(39),
        "a".repeat(41),
        "a".repeat(63),
        "a".repeat(65),
        "g".repeat(40),
        "é".repeat(32),
        format!("{valid}^2"),
    ];
    for oid in invalid {
        let args = [reference, "--expect-oid", &oid].map(String::from);
        assert!(parse_restore_args(&args).is_err(), "accepted {oid:?}");
    }
    for args in [
        vec!["--expect-oid", &valid],
        vec!["--yes", "--expect-oid", &valid],
        vec![reference, "--expect-oid"],
        vec![reference, "--expect-oid", &valid, "--expect-oid", &valid],
    ] {
        let args: Vec<_> = args.into_iter().map(String::from).collect();
        assert!(parse_restore_args(&args).is_err(), "accepted {args:?}");
    }
}

#[test]
fn prune_duration_has_checked_units_and_no_duplicate_overrides() {
    assert_eq!(parse_older_than("0d").unwrap(), 0);
    assert_eq!(parse_older_than("7D").unwrap(), 604_800);
    let limit = u64::MAX / 86_400;
    assert_eq!(
        parse_older_than(&format!("{limit}d")).unwrap(),
        limit * 86_400
    );
    assert!(parse_older_than(&format!("{}d", limit + 1)).is_err());
    for invalid in [
        "",
        "1",
        "d",
        "2w",
        "0.1d",
        "-1d",
        "+2d",
        "18446744073709551615d",
    ] {
        assert!(parse_older_than(invalid).is_err(), "{invalid}");
    }
    for flags in [
        ["--repo", "/one", "--repo", "/other"],
        ["--older-than", "7d", "--older-than", "0d"],
    ] {
        assert!(parse_prune_args(&flags.map(String::from)).is_err());
    }
}

#[test]
fn json_apply_requires_an_explicit_version_and_an_unambiguous_write() {
    let reference = "refs/agentic-git/snapshots/example/20260101T000000Z-0-reset";
    let oid = "a".repeat(40);
    for flags in [
        vec![reference, "--json"],
        vec![reference, "--apply", "--json"],
        vec![reference, "--expect-oid", &oid, "--apply"],
        vec![
            reference,
            "--expect-oid",
            &oid,
            "--apply",
            "--json",
            "--dry-run",
        ],
        vec![reference, "--repo", "--dry-run"],
    ] {
        let args: Vec<_> = flags.into_iter().map(String::from).collect();
        assert!(parse_restore_args(&args).is_err());
    }
    let args = ["--json", "--apply", "--expect-oid", &oid, reference].map(String::from);
    let (_, opts) = parse_restore_args(&args).unwrap();
    assert!(opts.apply_json && opts.preview.is_none());
}
