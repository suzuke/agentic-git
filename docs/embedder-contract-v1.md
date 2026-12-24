# Embedder Contract v1

This document is the **versioned integration contract** between `agentic-git`
(the shim + the `agentic-git-core` contract crate) and any orchestrator that
embeds it — agend (the co-evolved reference deployment), the built-in
`agentic-git run` reference orchestrator, or a thin wrapper around any agent
CLI. It is enough to sign a binding, install hooks, put the shim on `PATH`,
and get the same seatbelt behavior agend gets — without reading `main.rs`.

Contract-testing: the binding schema is pinned by golden fixtures
(`crates/agentic-git/tests/fixtures/binding-*.json`) and the event table
below is asserted against the code's single-source `disposition_for` mapping
by `doc_event_disposition_table_matches_code_26`.

## Env

The nine variables in this table accept the listed legacy names. When
both names are set, the `AGENTIC_GIT_*` value takes precedence. Use the
documented primary names for other options.

| Primary | Legacy | Required when | Notes |
|---|---|---|---|
| `AGENTIC_GIT_HOME` | `AGEND_HOME` | shim + orchestrator | state root: `runtime/`, key, `fleet_events.jsonl` |
| `AGENTIC_GIT_AGENT` | `AGEND_INSTANCE_NAME` | agent execution path | agent identity; selects `runtime/<agent>/binding.json` |
| `AGENTIC_GIT_REAL_GIT` | `AGEND_REAL_GIT` | always recommended | absolute path to real `git`; the shim rejects a self-referencing value |
| `AGENTIC_GIT_BYPASS` | `AGEND_GIT_BYPASS` | optional, audited | `1` = pass mutating ops through (audited — see the Events table) |
| `AGENTIC_GIT_BYPASS_AGENT` | `AGEND_GIT_BYPASS_AGENT` | optional | scope a bypass to one agent |
| `AGENTIC_GIT_BYPASS_UNTIL` | `AGEND_GIT_BYPASS_UNTIL` | optional | unix-seconds expiry for a bypass window |
| `AGENTIC_GIT_ALLOW_CANONICAL_MUTATE` | `AGEND_GIT_ALLOW_CANONICAL_MUTATE` | optional, audited | permit mutating ops in the canonical checkout |
| `AGENTIC_GIT_SNAPSHOTS` | `AGEND_GIT_SNAPSHOTS` | optional | raw default off, standalone `run` default `strict` (failure emits `deny` and stops), explicit `1` warns and proceeds |
| `AGENTIC_GIT_SHIM_DEPTH` | `AGEND_GIT_SHIM_DEPTH` | internal | recursion guard — do not set manually |

## Diagnostics

`run` sets `AGENTIC_GIT_BIN` in the child to the absolute path of the
launching CLI. Use that path for snapshot commands. It also supplies
`AGENTIC_GIT_RUN_WORKTREE` as the expected worktree. This is an additional
check against accidental loss or replacement of session variables. It
cannot authorize any operation without the signed binding. Existing
embedders do not need either variable.

Within a session, snapshot saving, listing and recovery check both the signed
assignment and the resolved Git root. A child cannot select a peer with
`--repo`. Inventory entries may still identify foreign snapshots. Run
cross-worktree administration and explicit `snapshots prune` from the
orchestrator outside the session. Automatic retention stays repository-wide.

### Task checkpoints

| Request | When capture runs | How to identify the version |
| --- | --- | --- |
| `run --checkpoint` | After worktree setup, before starting the child | Child environment |
| `run --checkpoint-file <path>` | Same, and publishes a new JSON file before launch | Owner file and child environment |
| `run --protect-drafts` | Captures the working tree and index together before launch | Child environment and, with `--checkpoint-file`, an owner file |
| `snapshots save --json` | When explicitly invoked, e.g. before a patch | One JSON object on stdout |

The child gets `AGENTIC_GIT_CHECKPOINT_REF` and `AGENTIC_GIT_CHECKPOINT_OID`
only with a launch checkpoint. Ordinary launches remove inherited values.
Both JSON forms have the following fields.

| Field | Value |
| --- | --- |
| `repo` | Absolute worktree root, as a string or `{"bytes_hex":"..."}` for non-UTF-8 paths |
| `ref`, `oid` | Full ref and the full object ID at publication |
| `who` | Assigned agent, or `noagent` for an operator's explicit save |
| `op` | `checkpoint` at launch or `save` on request |
| `index_backup` | `present` for a `run --protect-drafts` launch checkpoint or when `AGENTIC_GIT_BACKUP_INDEX=1` is set. Otherwise `none`. |

Use a fresh owner-controlled path outside checkouts on a filesystem with
hard links. The launcher may fail after publication. The file identifies
the checkpoint only. Check the child exit code separately. Validate `repo`
against the assignment and pin both `ref` and `oid` during preview and apply.
Capture includes non-ignored untracked files. Keep other writers paused and
check `snapshots doctor --json` inside the actual tool shell before editing.
Explicit capture fails on a disabled mode, a held index lock, or a change
detected in the HEAD commit, branch or index between capture and publication.
The two checks allow concurrent readers and do not guarantee an atomic
view of files. Failure stops the requested launch even when automatic
snapshots use warning-only mode.

### Restore a task receipt

Pass the original six-field JSON from a save or launch as a regular file
of at most 64 KiB. Keep it outside the checkout. Symlinks, duplicate or
unknown keys, and malformed records are rejected. The JSON is unsigned.
Protect it and the reviewed plan ID in the task owner's storage.

1. Run `snapshots restore --receipt "$file" --dry-run --json` from the
   assigned checkout, or supply its path independently with `--repo`.
   Validate the returned version, destination, mode and paths.
2. Only after approval, pause other writers. Repeat the selection and mode
   with `--apply --json --expect-plan "$plan_id"` in place of `--dry-run --json`.

Receipt selection checks the worktree, original ref, full OID, operation,
agent and index backup. It cannot select a different directory or grant
access. The preview includes the same `plan_id` as an explicit ref and OID
with `--with-plan-id`. Never add a positional ref, `--expect-oid` or `--yes`.
When selection fails, stop and check the task record. A completed safety
backup can remain if a later check stops the restore.

### Diagnostics for managed Git

With piped stderr, a managed Git denial defaults to one English line with
the reason and a safe next step. `AGENTIC_GIT_OUTPUT=full` requests operator
diagnostics including override instructions. `compact` selects localized
terminal messages. Route on the process exit code and structured reports.
These preferences leave snapshot JSON, event dispositions and signed bindings unchanged.

## Binding

- Path: `$AGENTIC_GIT_HOME/runtime/<agent>/binding.json` + `binding.json.sig`
- Bound predicate: `task_id` present **and** the `worktree` path exists
- HMAC over the exact file bytes with the key at
  `$AGENTIC_GIT_HOME/.config-integrity-key` (`agentic_git_core::integrity_core`:
  `ensure_key` / `sign_binding` / `verify`). Bare-hex tags are the default;
  envelope-scheme tags are accepted (core P1a). Missing/invalid/foreign-scheme
  signatures all fail **closed** to unbound.
- Typed codec: `agentic_git_core::binding` — `BindingV1`, `decode`, `encode`.
  The reference `run` writer and the shim reader share this representation;
  a second orchestrator should too (or write byte-equivalent JSON).

### Schema (v1)

| Field | Type | Notes |
|---|---|---|
| `version` | int | `1`; **absent = legacy v1** (agend zero-daemon-change); any other value → decode fails closed (`UnsupportedVersion`) and the shim treats the agent as unbound, loudly |
| `agent` | string? | when present, the signed identity must match the runtime directory and caller |
| `task_id` | string? | the bound anchor — present ⇒ bound |
| `branch` | string? | the branch this binding authorizes work/push on |
| `worktree` | string? | absolute worktree path; must exist or the binding reads unbound (orphan guard) |
| `source_repo` | string? | canonical repository the worktree belongs to |
| `issued_at` | string? | RFC 3339 issue timestamp |
| *(unknown fields)* | any | bounded extension surface: preserved round-trip, ignored by readers; anything a reader must understand for safety belongs in v2 |

Golden fixtures: `crates/agentic-git/tests/fixtures/binding-agend-v1.json`
(agend daemon shape), `binding-run-v1.json` (reference `run` shape),
`binding-unsupported-v2.json` (must fail closed).

## Events

- Path: `$AGENTIC_GIT_HOME/fleet_events.jsonl` (the name is historical —
  treat it as the shim's append-only audit log)
- Every record carries: `kind` (`git_event`), `event`, `disposition`,
  `agent`, `subcommand`, `timestamp`, plus event-specific fields
  (`reason`, `target_branch`, `argv`, `cwd`, `ppid`, `process_ancestry`,
  `bypass_layer`, `allow_empty`, `git_user_email`, …)
- `disposition` is the agent's stop-vs-continue routing axis. An event type
  absent from this table fails **closed** to `deny` in code — treat unknown
  events as "stop and check".

| Event | Disposition | Meaning |
|---|---|---|
| `deny` | deny | mutating op refused (unbound / policy) |
| `deny_trust_root` | deny | write into the trust root refused |
| `deny_protected_ref` | deny | push/update of a protected ref refused |
| `deny_snapshot_ref_push` | deny | push of internal snapshot refs refused |
| `cwd_worktree_drift` | warn | op ran, but cwd disagreed with the bound worktree |
| `git_conflict` | warn | conflict state detected after a conflict-capable op |
| `snapshot_failed` | warn | pre-op snapshot failed; the op itself still ran (fail-open) |
| `post_merge_cleanup_exempt` | info | recognized `gh pr merge` cleanup checkout exempted |
| `bypass_mutating_op` | warn | audited bypassed mutating op (instrument-only) |
| `canonical_passthrough_checkout` | warn | unattributed canonical-cwd HEAD-touching checkout (instrument-only) |
| `init_heartbeat_forensics` | info | backend heartbeat `commit --allow-empty` forensics (instrument-only) |

## Hooks

Orchestrators must install (or let `agentic-git run` install) into the
**worktree-scoped** hooks dir and point `core.hooksPath` at it — never the
repository-global hooks, so an operator's own checkout is untouched:

- `prepare-commit-msg` (+ `prepare-commit-msg.ps1` on Windows): stamps the
  provenance trailers below onto every commit made in a bound worktree.
- `reference-transaction`: the ref-update seatbelt backstop.

## Trailers

Stable provenance surface stamped by the hooks — parse these, do not scrape
commit bodies:

- `Agentic-Agent`
- `Agentic-Task`
- `Agentic-Branch`
- `Agentic-Issued-At`

## Orchestrator responsibility checklist

| Responsibility | Owner |
|---|---|
| Provision the worktree (branch checkout) | orchestrator |
| Write + HMAC-sign `binding.json` (typed codec) | orchestrator (daemon or `run`) |
| Provision the integrity key (`ensure_key`) | orchestrator, once per home |
| Put the shim first on `PATH` as `git` | orchestrator |
| Set `AGENTIC_GIT_REAL_GIT` | orchestrator |
| Install hooks + worktree `core.hooksPath` | orchestrator (or `run`) |
| Grant/expire bypass windows | orchestrator/operator only |
| Enforce deny/warn routing from events | agent runtime / orchestrator |

`agentic-git run` is the reference implementation. In a shared home it
requires a compatible `bin/git` and standalone hooks in `hooks/agentic-git`.
Use a dedicated state directory if another program owns these paths.
Use distinct agent names for simultaneous assignments across repositories.

`run` holds an advisory lock on `locks/agent-<agent>.lock` from before
provisioning until its direct child exits. A competing launcher exits 75
and emits a best-effort `deny` event with subcommand `run`. The zero-byte
file remains for reuse. A custom launcher should serialize the lifetime
of each assignment as well. The lock only coordinates cooperating launchers.
It cannot account for surviving descendants if a launcher is forcibly killed.

## Core crate boundary

- **In `agentic-git-core`:** key provision + HMAC sign/verify
  (`integrity_core`), the typed binding codec (`binding`), and the
  protected-ref predicate (`protected_refs`).
- **Not in core (deliberately):** the full subcommand classification matrix
  and push denylist — policy stays in the shim so embedders are not forced
  onto one binary policy blob.

## Minimal generic embed recipe

```sh
AGENTIC_GIT_HOME="$HOME/.agentic-git" \
    agentic-git run --no-summary --agent my-agent --branch feat/x -- your-agent-command
```

For an independent orchestrator, provision the checkout, install the
shim and hooks, and sign the exact binding bytes before launching the
agent. Resolve the real Git executable before changing PATH. Start the
child in the signed checkout with the environment above and check
`snapshots doctor --json` inside the actual tool shell.

```sh
# The orchestrator has already signed the assignment and installed the shim.
real_git=$(command -v git) || exit 1
cd "$assigned_worktree" || exit 1
env AGENTIC_GIT_HOME="$state_dir" AGENTIC_GIT_AGENT="$agent_name" \
    AGENTIC_GIT_REAL_GIT="$real_git" AGENTIC_GIT_SNAPSHOTS=strict \
    PATH="$state_dir/bin:$PATH" your-agent-command
```

Version policy: this document freezes v1. Breaking changes to any surface
above (binding fields readers must understand, event record shape, hook or
trailer names, env semantics) require a v2 contract, a new doc, and an
explicit `version: 2` binding that v1 readers reject closed.
