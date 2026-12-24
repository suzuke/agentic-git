# agentic-git · macOS ARM64

Run `./verify` from this extracted folder with Git and Python 3.9+ installed.
Read its single JSON object and check the exit status. No login, model,
Rust build or terminal input is required.

| Command | Required result |
| --- | --- |
| `./verify` | Exit 0 and `ok: true` for the bundled CLI and disposable Agent session. |
| `./verify --require-codex-native` | Also require a working local Codex `workspace-write` sandbox on this Mac. |

The verification checks file integrity against the bundled checksums. Verify
the downloaded ZIP separately against the checksum from its distributor.
The report includes `binary_sha256` because different alpha builds can
share a version string. Its `agent-session` scope covers SHA-1 and SHA-256
repositories, a launch checkpoint, a refused branch switch, another worktree's
snapshot, and recovery after both Git and direct file changes with a full
OID and a reviewed plan. It does not run a model or the
full regression suite. Treat any failed check as a stop for that capability.

With the Codex check, `codex_native.checkpoint_preview: verified` means the
tool shell could inspect a launch checkpoint and a changed worktree using
fixed OIDs. `codex_native.receipt_preview: verified` means that a new tool
process could reproduce both plans from the fixture's JSON files. Verify
that your actual receipt path is readable too. A missing field gives no
evidence of that capability.

If `codex_native.status` is `native_unavailable`, stop before
editing even when preview works. Only `native_ready` and an overall `ok: true`
pass the local prerequisites for a separate model trial.

## Start a session

Use the absolute CLI path in the project you want the agent to work on.
Choose a dedicated state directory outside the repository. The following
command creates a worktree and branch on first use. Reuse the same assignment
for the actual agent process, replacing the final `sh -ec` command.

```sh
export AGENTIC_GIT_HOME="$HOME/.agentic-git-local"
/absolute/path/to/bin/agentic-git run --no-summary --agent alpha --branch alpha/work -- \
  sh -ec '"$AGENTIC_GIT_BIN" snapshots doctor --json'
```

Run that doctor check inside the agent's actual tool shell before editing.
Stop on a nonzero exit. A host check cannot establish the permissions of an
inner sandbox. A second launcher holding the same name exits 75.

## Save before a direct edit

To retain a version even if the child never starts, give each task a new
JSON path outside all checkouts. The directory must exist and support hard
links. The launcher publishes the complete receipt before the child starts.

```sh
/absolute/path/to/bin/agentic-git run --no-summary --agent alpha --branch alpha/work \
  --checkpoint-file "$HOME/alpha-task-001.json" -- \
  sh -ec '"$AGENTIC_GIT_BIN" snapshots doctor --json'
```

Keep the complete receipt with the task. Existing names stop launch.
Use `--checkpoint` alone if only the child needs the version. Both forms set
`AGENTIC_GIT_CHECKPOINT_REF` and `AGENTIC_GIT_CHECKPOINT_OID` for the child.
The doctor check still belongs in the tool shell.

After doctor succeeds, pause other writers and run
`"$AGENTIC_GIT_BIN" snapshots save --json` before using a patch tool or formatter.
Stop on failure. Keep the complete JSON with the task, outside the worktree.
The snapshot covers the whole worktree, including non-ignored untracked files.
Keep secrets out of it. Ignored untracked files and the management marker
are excluded. The default retention period is seven days.

## Recover from the same worktree

For a saved receipt, set `$file` to the trusted JSON path. Preview first.

```sh
"$AGENTIC_GIT_BIN" snapshots restore --receipt "$file" --dry-run --json
```

Check the version, `repo`, `mode` and `paths`. After approval, pause other
writers and supply the returned `plan_id` as `$plan_id`.

```sh
"$AGENTIC_GIT_BIN" snapshots restore --receipt "$file" --apply --json --expect-plan "$plan_id"
```

Outside a session, use the absolute CLI path and add `--repo "$worktree"`
to both commands. Select the worktree from your assignment. A receipt is
unsigned and cannot redirect the command. On failure, verify the assignment
and version before previewing again.

### When you only have a ref and OID

1. Use the saved `ref` and `oid`. For an automatic snapshot, select the intended
   `current` entry from `"$AGENTIC_GIT_BIN" snapshots list --json`.
2. Run `"$AGENTIC_GIT_BIN" snapshots restore "$ref" --expect-oid "$oid" --dry-run --json --with-plan-id`.
   Check `repo`, `mode` and `paths`. Keep the returned `plan_id`.
3. Pause other writers. Only for an approved plan, run
   `"$AGENTIC_GIT_BIN" snapshots restore "$ref" --expect-oid "$oid" --apply --json --expect-plan "$plan_id"`.
   A stale plan requires a new review. Concurrent writes after the final
   check can still race Git.

The default restore leaves the index and files created later alone.
Automatic snapshots cover supported Git operations that reach the shim.
Direct file changes and other Git executables do not trigger them.
