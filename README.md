# agentic-git

**0.3.0-alpha.1 · source preview** · [繁體中文](README.zh-TW.md) · [Agent quick start](demo/README.md#agent-workflow-without-a-model) · [Embedder contract](docs/embedder-contract-v1.md)

Development has returned to this standalone repository. The 0.3 preview builds on
[the AgEnD Terminal snapshot](https://github.com/suzuke/agend-terminal/tree/184a5feff9d530834e44c4324118e0966675494f/vendor/agentic-git).
Build from source to try it. The published 0.2.5 package lacks these recovery changes.

```sh
cargo build --release --locked -p agentic-git
python3 -B demo/verify-recovery.py --agent-only --json
```

The offline check uses disposable Git worktrees. See the [verification scope](GOALS.md)
before relying on unattended handoffs.

**A guarded, transparent `git` for AI coding agents.**

`agentic-git` is a small Rust binary that masquerades as `git` on an agent's
`PATH`. The agent keeps speaking the git it already knows — the shim is
invisible until the moment it matters:

- **routes** every mutating command into the worktree the agent is *bound* to,
- **denies** the operations that wreck multi-agent setups (with an actionable,
  LLM-readable explanation of what to do instead),
- **recovers** — snapshots the worktree before supported destructive Git operations, so *one*
  command (`agentic-git snapshots restore`) puts back what a `reset --hard`
  or `clean -fd` just erased. Plain git has no undo for that,
- **attributes** every commit to the agent that made it, and
- lets the operator **bypass** any of it, deliberately and audited.

> **Honest positioning:** this is a seatbelt, not a cage. It is a same-uid
> userspace shim aimed at *semi-trusted, accident-prone* agents — a
> prompt-injected or buggy agent is stopped from trashing your checkout by
> habit or mistake; a determined adversary calling `/usr/bin/git` directly is
> not. For a hard boundary you want kernel-level isolation (containers,
> Landlock, sandbox-exec) *underneath* this.

## Why

Coding agents make mistakes at machine speed, and stock git amplifies them:

| Agent habit | Blast radius without a guard |
|---|---|
| `git reset --hard` / `clean -fd` with uncommitted work | the work is gone — plain git keeps no copy to restore from |
| `git checkout main` / `git switch <other-branch>` | tramples the branch another agent (or you) is working on |
| `git worktree add/remove` on its own | corrupts the worktree layout your orchestrator manages |
| running git *in your canonical checkout* | detaches or moves **your** HEAD (this really happened; it is why this tool exists) |
| `git push` with a force-added secret | your HMAC key / audit logs leave the machine, irreversibly |
| commits from six agents on one repo | no way to tell who did what |

`agentic-git` enforces the answers at the git layer, instead of hoping every
agent's system prompt says "please be careful".

## How it works

```
agent runs `git <args>`
        │  (PATH: <home>/bin/git → agentic-git)
        ▼
classify(argv, cwd, binding)          binding = HMAC-signed
        │                             agent → branch → worktree
        ├─ passthrough      read-only / safe → exec real git as-is
        ├─ chdir-pass       mutating + bound → exec real git -C <bound worktree>
        ├─ silent-exempt    known tool noise (e.g. gh post-merge) → exit 0
        └─ deny             exit 1 + reason + literal next step for the agent
```

- **Binding:** the orchestrator writes `runtime/<agent>/binding.json`
  (+ `.sig`, HMAC-SHA256 over an operator-owned key). Signature invalid or
  missing → the agent is *unbound* and every mutating command is denied,
  with guidance on how to get a worktree. Fail-closed.
- **Deny matrix** (the interesting cases): worktree lifecycle changes
  (bound agents may run read-only `git worktree list`) · `checkout`/`switch` to a different
  or protected branch (`main`/`master` by default, extendable via
  `policy.toml`) · any mutation while unbound (including plumbing:
  `read-tree`, `update-index`, `apply`) · agent git in a canonical-rooted
  repo (protects *your* checkout) · **push ranges carrying trust-root files**
  (`.config-integrity-key`, `policy.toml`, `fleet.yaml`, audit `*.jsonl`) —
  the one place the shim blocks on *content*, because that mistake is
  irreversible.
- **Provenance:** a `prepare-commit-msg` hook (installed per-worktree by the
  orchestrator) appends `Agentic-Agent`, `Agentic-Branch`, `Agentic-Task`,
  `Agentic-Issued-At` trailers, idempotently. A `reference-transaction` hook
  journals every ref move with the agent's identity.
- **Bypass, audited:** `AGENTIC_GIT_BYPASS=1` (one-shot) ·
  `AGENTIC_GIT_BYPASS_AGENT=<name>` (per-agent) ·
  `AGENTIC_GIT_BYPASS_UNTIL=<epoch>` (time-boxed). Bypassed mutations are
  logged to the fleet event log. Full diagnostics include override details.
- **Robustness:** recursion guard (a mis-resolved `git` can't spawn-storm
  itself), target-override stripping (a caller's own `-C`/`--git-dir` can't
  out-vote the binding), Unix `exec()` process replacement, Windows
  `status()`+exit.

## Agent sessions

On Apple Silicon macOS, extract the [local agent bundle](demo/AGENT.md) and
run `./verify`. Check its exit code and one JSON result. To require native
Git recovery under the local Codex sandbox, use `./verify --require-codex-native`.
The optional `codex_native.receipt_preview` result covers reading two local
task receipts. Native writes still require `native_ready` and overall success.
Use `bin/agentic-git` from the same bundle. The optional
[guided exercise](demo/TRIAL.zh-TW.md) ships separately.

Launch the child with `agentic-git run --no-summary --agent alpha --branch alpha/work -- <command>`.
Inside the actual tool shell, check `"$AGENTIC_GIT_BIN" snapshots doctor --json` before relying
on recovery. Stop before editing on any nonzero exit. A launcher outside a
sandbox cannot check permissions on behalf of the tool inside it. See the
[first-edit control](demo/codex-sandbox.py) for an example.

Keep using ordinary Git commands. A guarded denial returns nonzero
with a short English reason and next step on piped stderr. Stop the rejected
operation and stay on the assigned branch. The audit event keeps the full reason.
The child gets the launching CLI's absolute path in `AGENTIC_GIT_BIN`.
If the shell drops the session identity while retaining the expected
worktree, managed restores and other guarded writes stop.

Use a dedicated `AGENTIC_GIT_HOME`. Multiple projects can share it when
running the same CLI with distinct agent names. On Unix, `run` reuses a
`bin/git` link to that executable and matching executable hooks. If a path
is occupied by a different installation, choose another state directory.
Setup stops before creating a branch. Keep the original directory for
existing sessions.

Only one standalone `run` can hold a given agent name in a state directory.
If another launcher holds it, startup exits **75** before creating a worktree.
Wait for that session to finish or use a distinct agent name and branch.
After the launcher exits, the same assignment can be reused. Leave the
empty lock file in place. The operating system releases the lock.

Bound `checkout` and `switch` commands cannot move to another branch, detach
HEAD, or create and switch to a new branch. Use full option names. To restore
files from another commit use `git restore --source=REF -- PATH` or
`git checkout REF -- PATH`. A trailing `--` with no paths can still switch
branches. A pathspec file can be empty, so use `git restore` with a source
when reading paths from a file.

In a shared repository, use `git branch --list` for queries and
`git branch backup HEAD` for a new, non-overwriting backup. Deletion,
renaming, force writes, and configuring another branch through `git branch`
are reserved for the session owner. A separate repository with a verified
independent Git directory keeps its own branch operations. Raw ref plumbing
and direct Git invocations remain outside this porcelain guard.

Keep `checkout`, `switch` and `restore` in the assigned checkout. With `-C`,
use that root or a subdirectory. A different target or conflicting Git
directory, index or worktree setting can cause a refusal before capture.
Pathspecs in subdirectories are relative to the resolved directory.
The snapshot still covers the worktree root.

Before a patch, formatter or other direct file edit, run
`"$AGENTIC_GIT_BIN" snapshots save --json` and keep the whole JSON receipt.
Stop if saving fails. For recovery, [use the receipt](#recover-with-a-task-receipt).
For automatic snapshots, select a `current` entry from `snapshots list --json`.
Use the exact ref and full OID to [preview the destination](#detect-changes-after-preview).
Check the worktree, mode and paths. Pass the returned `plan_id` to
`--expect-plan` while other writers are paused. Re-evaluate on failure. See the
[noninteractive client](demo/check-agent-session.py) for both Git object formats.

For a checkpoint **before the child starts**, add `--checkpoint` to `run`
before the separator. The launcher saves the assigned worktree, including
drafts left by a previous session. On first use this is a fresh checkout
from the base commit. Changes in the source checkout stay there.
The child receives `AGENTIC_GIT_CHECKPOINT_REF` and
`AGENTIC_GIT_CHECKPOINT_OID`. Keep both with the task. No extra output is
added. Without a checkpoint the child receives neither variable. If capture
fails the command never starts. A provisioned worktree can be reused.
After an interruption look for `op: checkpoint` in the inventory.
Recovery still needs the intended worktree and an approved plan.
The same [capture limits](#save-before-a-direct-edit) apply. Always run
doctor inside the actual tool shell.

Use `--checkpoint-file <path>` when the owner must know the exact version
even after a failed launch. This implies `--checkpoint`. Choose a new name
in an existing directory outside all checkouts. The path is relative to the
launcher's starting directory. The filesystem must support hard links.
The file has the same fields as [an explicit save](#save-before-a-direct-edit)
with `op` set to `checkpoint`. It can exist even if the child failed to start.
An occupied name stops launch. If publication fails after capture, the snapshot
stays in the inventory. Keep the receipt in trusted storage. Treat it as a
version selection and check the assignment and plan before writing.

In a managed session, `snapshots save`, `snapshots list`, `snapshots restore` and `recover`
check the target against the caller's signed worktree. A matching ref and
OID from another worktree do not authorize it, even with `--repo`. The
inventory still shows foreign entries for inspection. Each safety snapshot
created by a managed restore records the caller.

### Protect existing drafts on handoff

Add `--protect-drafts` to `run` when reusing an assigned worktree. This is
opt-in and requires a build from this workspace. A fresh worktree starts at
the base commit. It does not inherit uncommitted changes in the source checkout.

```sh
cargo build --release --locked -p agentic-git
target/release/agentic-git run --agent alpha --branch alpha/work \
  --protect-drafts --no-summary -- sh -ec '"$AGENTIC_GIT_BIN" drafts check --json'
```

Replace the command after `--` with the agent. A paired launch checkpoint
saves the original index and working tree, including non-ignored untracked
files, to local Git objects. Exclude secrets first. Use `--checkpoint-file`
for a durable receipt. A protected `git commit` checks Git's actual candidate
index, even with `--only` or `--no-verify`. A `draft_commit` rejection leaves
the branch unchanged. Temporary staging is allowed.

Check `"$AGENTIC_GIT_BIN" drafts check --json` in the session before
handoff. The launcher also checks the result after the child exits.
A `draft_handoff` refusal turns a successful exit into 65 and preserves
a failing child's status. Keep the worktree and the original receipt for
review. Direct file writes may already have changed local data. No automatic
rollback occurs. See [the scope and replay notes](docs/milestone-1.64.md).

### Retry the same assignment

**Keep the first receipt.** Add `--checkpoint-file "$first"` to the first
protected launch above. Set `first` and `next` to distinct, unused absolute
paths in a trusted directory outside any checkout.

For each retry, keep the same home, agent name, branch and worktree. Set
`approved_head` to the full commit ID independently approved for this handoff.
The receipt identifies a snapshot. Never take the approved commit from its
`oid` or blindly trust the current branch tip.

Run this from the source repository. Only `ready` lets `&&` proceed.
`repair` identifies draft layers to check first. `review` holds the assignment
for investigation. Triage never starts an agent or applies a repair.
Add `--expect-tree "$approved_tree"` to `triage` for an independent full-tree
constraint. [Decision fields and scope](docs/milestone-1.66.md)

```sh
target/release/agentic-git drafts triage --agent alpha --branch alpha/work \
  --retry-from "$first" --expect-head "$approved_head" --json &&
target/release/agentic-git run --agent alpha --branch alpha/work \
  --protect-drafts --retry-from "$first" --expect-head "$approved_head" \
  --checkpoint-file "$next" --no-summary -- sh -ec '"$AGENTIC_GIT_BIN" drafts check --json'
```

A `draft_retry` refusal exits 65 before the child starts. Preserve the worktree
and review the discrepancy. A plain `run` creates a new baseline even if earlier
drafts are missing. Keep using the first receipt and a fresh output path for
each attempt. [Handoff tests and limits](docs/milestone-1.65.md)

### Repair a draft before dispatch

When triage returns `repair`, preview the exact paths and layers from the
source repository. Use the same `--expect-tree` throughout if you pin a tree.

```sh
target/release/agentic-git drafts repair --agent alpha --branch alpha/work \
  --retry-from "$first" --expect-head "$approved_head" --dry-run --json
```

After independent approval of **all** `changes`, replace `--dry-run` with
`--apply --expect-plan "$approved_plan"` using the reviewed `plan_id`.
Check the backup, the task and a fresh `ready` result before retrying.
`recovery_required` means stop dispatch and keep the worktree and backup.
[Backup verification, rollback and limits](docs/milestone-1.67.md)

### Limit a queued retry to one start

Keep one stable job ID across deliveries in the same trusted `AGENTIC_GIT_HOME`.
After checking the task and the expected tree, add
`--retry-once "$job" --expect-tree "$approved_tree"` to the protected `run` above.
For a repaired handoff, also pass `--after-repair "$approved_plan"`.
The task owns stdout. Read its outcome separately.

```sh
target/release/agentic-git drafts status --job "$job" --json
```

**Match the request first.** Reusing a job ID with a different command can
still return `completed` for the original command. Check `request_sha256`,
the full `request` and the intended command against the dispatcher's saved
record before reviewing the output. If the record is missing or the status
is `pending` or `unavailable`, hold the job. Keep the same ID.

[At-most-once dispatch](docs/milestone-1.68.md) · [Retry cost and restart checks](docs/milestone-1.69.md)

## Terminal output

In the worktree where you lost an edit, run `agentic-git recover`.
With one snapshot it opens the preview directly. With several, choose a
number. The filename beside each version is a hint from the time of capture.
The preview shows what would change **now**.

- `v` shows short saved text excerpts on demand. `b` returns to the list.
- `y` writes the previewed paths to the working tree, leaving the index alone.
- `q` or Enter cancels. Nothing is written on cancellation.

Outside an agent session, use `--repo <path>` to target a different checkout. Both input and output must
be terminals. For scripts keep using `snapshots restore`. The picker checks the
full snapshot ID, destination, paths and file metadata again at confirmation.
Keep other writers paused during the Git operation. No lock is held while you decide.

The terminal shows short messages and at most three current-worktree snapshots
or preview paths. Hidden entries are counted. Use `snapshots list --verbose`
for full refs from every worktree, or `snapshots restore --dry-run --verbose`
for a complete read-only preview. Add `--verbose` to `snapshots doctor` to see
all failed checks. JSON and audit events retain their existing schemas.

Piped snapshot reports keep their full text format. Set `AGENTIC_GIT_OUTPUT=full`
for operator diagnostics including override instructions. Use
`AGENTIC_GIT_OUTPUT=compact` for localized short messages. These use
the locale or `AGENTIC_GIT_LANG=zh-TW` / `en`. The playground supplies its own
exit message using `run --no-summary`. That option only suppresses the session
summary. It never removes a worktree.

## CLI compatibility

The [1.1 trial](docs/milestone-1.1.md) verified one Claude Code fixture. Codex shells may reset PATH, and workspace sandboxes may refuse snapshot writes. OpenCode 1.19.4 passed [local recovery and private index checks](docs/milestone-1.12.md) when the model invoked the tool. Four of nine trials stopped before invoking it. Check Git resolution in the actual child shell before relying on the shim.

## Quickstart

To test recovery in disposable repositories before launching an agent, run
these commands from this workspace on macOS or Linux with Git, Bash and Python 3.9+.

```sh
cargo build --release --locked -p agentic-git
python3 -B demo/verify-recovery.py
```

Use `--binary /absolute/path/to/agentic-git` to check a particular install.
For a quick check of the noninteractive session only, use `--agent-only --json`.
This reports `scope: "agent-session"` and the tested binary's SHA-256.
The default checks include two simultaneous scripted agents.
Add `--extended --json` for the [scripted playground and reliability checks](demo/README.md)
and a single report. The offline checks use no model or sign-in.

For Codex on macOS, add `--require-codex-native` to require the local
`workspace-write` sandbox probe too. Read `offline_ok`, `codex_native.status`
and the combined `ok`. Even a passing sandbox check still needs a separate
live agent trial. [Report and exit codes](demo/README.md#codex-sandbox-gate).

Try the [guided exercise in Traditional Chinese](demo/TRIAL.zh-TW.md)
with `python3 -B demo/recovery-trial.py`. For a direct comparison with manual
Git backups, run `python3 -B demo/trial-baseline.py`. In the [local comparison](docs/milestone-1.25.md),
both an advance stash with `-u` and managed snapshots recovered both files.
A second clean worktree accepted the stash. The managed restore refused to
apply a snapshot belonging to the first worktree.

Install, then launch your agent inside a guarded session. **One command**
provisions a worktree, a signed binding, and the hooks — the agent just runs
the `git` it already knows:

```sh
cargo install --locked --path crates/agentic-git --root "$PWD/target/local"
export PATH="$PWD/target/local/bin:$PATH"

# Launch an agent command in a guarded session on its own branch:
agentic-git run --agent my-agent --branch my-agent/work -- \
    claude     # …or codex, or a shell, or make
```

The root `.agend-managed` path is reserved. A tracked file, directory or link
at that path in the base commit stops provisioning. If a checkout hook creates
the path, `run` keeps the checkout for inspection and stops before launching
the agent. On reuse, the signed binding, repository, branch and worktree must
match. A missing marker can be reconstructed from the signed values when
neither HEAD nor the index claims the path. Conflicting entries stay untouched.
See [the session checks](demo/check-session-marker.py).

Run the check **in the agent's actual shell**. Child processes can have a different PATH or sandbox from the terminal that launched them.

```sh
agentic-git snapshots doctor
agentic-git snapshots doctor --json
```

The check expects a strict session, the signed binding and the matching linked worktree. After verifying the target, it creates and removes randomly named probe files in temporary storage, the private Git directory, the object directory and the nearest existing snapshot ref parent. It checks hard links for first use. It leaves the index, identity, refs and worktree files alone. JSON fields in `checks` are true on success, false on failure and null for skipped checks. Exit codes are 0 for passing prerequisites, 1 for a failed check and 2 for invalid arguments.

The result describes this process at check time. A shell alias, an absolute path to another Git executable, a later lock or a different sandbox can change the outcome. A passing check does not exercise a full capture and restore. [Codex sandbox results](docs/milestone-1.15.md).

When the child shell preserves the session PATH, its `git` is the shim:

```
git status          → passthrough
git checkout main   → denied, with the reason and the way out
git reset --hard    → runs, but the worktree is snapshotted first
```

If the agent erases uncommitted work, put it back with **one command** — no
snapshot ref, no git internals (set `worktree` to the session path printed on exit):

```sh
agentic-git snapshots restore --repo "$worktree" --dry-run
agentic-git snapshots restore --repo "$worktree"
```

See the whole thing end-to-end — an agent wipes real work, one command brings
it back — in **[`demo/recovery-demo.sh`](demo/recovery-demo.sh)**. It asserts
every step, so it also doubles as a cold-start acceptance check on your machine.

### Embedding it in your own orchestrator

Already running a fleet and want the shim *without* `run`'s provisioning? Put
the binary on the agent's `PATH` as `git` and write the binding yourself:

```sh
# One-time setup in a dedicated directory, from the orchestrator script.
export AGENTIC_GIT_HOME="$HOME/.agentic-git-embedder"
cli=$(command -v agentic-git) || exit 1
mkdir -p "$AGENTIC_GIT_HOME/bin" || exit 1
ln -s "$cli" "$AGENTIC_GIT_HOME/bin/git" || exit 1

# In the agent's environment (NOT your own shell):
export AGENTIC_GIT_REAL_GIT="$(command -v git)"   # resolve BEFORE touching PATH
export PATH="$AGENTIC_GIT_HOME/bin:$PATH"
export AGENTIC_GIT_AGENT=my-agent
# (Order matters: `command -v git` after the PATH prepend would capture the
# shim itself. The shim detects and ignores a self-referential REAL_GIT and
# falls back to a self-excluding PATH search, but don't rely on it.)
```

agend-terminal plays this orchestrator role in the original fleet; the
`agentic-git-core` crate is the contract surface for doing the same in yours.

## Environment contract

Each variable in this table accepts its legacy `agend-terminal` name as a fallback,
so an existing agend fleet can adopt this binary with **zero daemon-side
changes**:

| Primary | Legacy fallback | Meaning |
|---|---|---|
| `AGENTIC_GIT_HOME` | `AGEND_HOME` | state root (bindings, hooks, event log) |
| `AGENTIC_GIT_AGENT` | `AGEND_INSTANCE_NAME` | the calling agent's identity |
| `AGENTIC_GIT_REAL_GIT` | `AGEND_REAL_GIT` | path to the real git binary |
| `AGENTIC_GIT_BYPASS` | `AGEND_GIT_BYPASS` | one-shot bypass |
| `AGENTIC_GIT_BYPASS_AGENT` | `AGEND_GIT_BYPASS_AGENT` | per-agent bypass |
| `AGENTIC_GIT_BYPASS_UNTIL` | `AGEND_GIT_BYPASS_UNTIL` | time-boxed bypass (unix epoch) |
| `AGENTIC_GIT_SHIM_DEPTH` | `AGEND_GIT_SHIM_DEPTH` | recursion-guard sentinel (internal) |
| `AGENTIC_GIT_ALLOW_CANONICAL_MUTATE` | `AGEND_GIT_ALLOW_CANONICAL_MUTATE` | canonical-repo escape hatch |
| `AGENTIC_GIT_SNAPSHOTS` | `AGEND_GIT_SNAPSHOTS` | `strict` by default in `run`, `1` best effort, `0` off (raw default) |

On-disk contract (also unchanged from upstream): `runtime/<agent>/binding.json`
+ `.sig` · `.config-integrity-key` (32-byte HMAC key, 0600) ·
`fleet_events.jsonl` (append-only audit) · `policy.toml` (optional
protected-ref override, fail-closed) · `.agend-managed` worktree marker.

## Workspace layout

| Crate | What it is |
|---|---|
| [`agentic-git`](crates/agentic-git) | Git shim, session launcher, and recovery CLI |
| [`agentic-git-core`](crates/agentic-git-core) | Typed bindings, integrity checks, and protected refs for embedders |
| [`agentic-audit-append`](crates/agentic-audit-append) | Serialized writes to the shared audit log |

## Status & roadmap

This preview builds all three crates together. Cargo can verify the archives
using the local workspace. The [release workflow](.github/workflows/release.yml)
only handles the core and CLI. Before a registry release, maintainers must
also arrange for the matching audit crate to be available. See the
[verification scope](GOALS.md) for open handoff checks.

### Recovery in 0.3.0-alpha.1

- `run` defaults to `strict`. When a supported operation needs a snapshot and saving fails, Git stops. Forced clean with -x or -X is refused in strict mode. Explicit `AGENTIC_GIT_SNAPSHOTS=1` retains warning-only behavior. Raw shim sessions must opt in.
- Each worktree gets a random ID in its private Git directory at first capture. Snapshot commit trailers record that ID. It follows a moved worktree, and expires when Git removes that administrative directory. Sessions sharing the same worktree share its history. The ID is an accident guard, not authentication.
- `snapshots list --verbose` shows repository-wide refs. Restore checks origin before selection, including with an explicit ref or `--yes`. Preview the exact ref with `--dry-run`. A preview reserves nothing. A later automatic selection may differ.
- Legacy and foreign snapshots remain inspectable. Use `git show "$ref:path/to/file"` to inspect a file or export to a fresh path outside the checkout. Existing retention still applies (default seven days, cleanup on new snapshots or explicit prune).
- Recovery writes only selected paths and leaves the index unchanged unless `--staged` is specified. Local worktree changes are snapshotted before recovery. Staged content needs explicit opt-in. Automatic capture excludes arbitrary shell edits. Save explicitly before those edits. Ignored untracked files, nested repositories' file contents, stash entries and the root .agend-managed marker are excluded.
- Test the installed binary in a disposable repository with `bash demo/worktree-isolation.sh "$(command -v agentic-git)"`.

### Platform and configuration limits

- **Windows coverage is partial.** The advisory CI job builds the workspace
  and tests the core crate. Full recovery checks run on macOS and Linux.
- `policy.toml` covers protected-ref overrides; snapshot TTL / destructive-op
  list are hardcoded defaults + flags — richer config is planned.

### Cleaning untracked files

Preview with `git clean -nd`. A dry run creates no snapshot. A clean in a bound
worktree keeps its root `.agend-managed` marker and respects the current
subdirectory. A separate Git repository has its own clean target and snapshots.
Change to the intended directory first. Managed clean still refuses leading
global options such as `-C`.

Strict snapshots reject `-x`, `-X`, negated excludes and double force, which
could delete ignored files or entire nested repositories. With
`clean.requireForce=false`, Git supplies one force level already. Preview
first and use `git clean -d` to avoid adding another. Interactive clean also
checks for changes before running.

An outer snapshot stores only the commit ID of a nested Git checkout.
Worktree recovery skips gitlinks and refuses to write older files into a
directory that has since become a repository. Save uncommitted changes
inside each repository. See [the clean checks](demo/check-clean.py).

### Restore destination checks

Both preview and execution stop if a write would replace an ignored untracked file, a directory, a special file, an unmerged entry or a path flagged as assume-unchanged or skip-worktree. A file or symlink blocking a parent directory also stops recovery. Save the existing content, resolve the conflict and preview again.

When `--staged` would overwrite existing staged changes, omit it to recover the working tree alone. Unrelated staged paths are preserved. Ordinary tracked files remain in snapshots even after ignore rules change. Ignored untracked files stay out. A custom `GIT_INDEX_FILE` or special index state that prevents safe capture stops a required strict snapshot.

### Temporary index placement

Capture and comparisons of untracked files each use a private scratch index. If the system temporary directory points inside a Git checkout, the scratch directory moves to the worktree's private Git metadata so the index and its lock cannot enter the snapshot. User files in the configured temporary directory still follow normal Git ignore rules. Normal success and failure paths clean up temporary indexes. Abrupt termination can interrupt cleanup.

### Optional staged content backup

Set `AGENTIC_GIT_BACKUP_INDEX=1` before starting a protected session. Each new snapshot then keeps the staged tree in a second parent. This preserves staged content even if the same file has further edits. It does not preserve index metadata. Use an ordinary, fully populated index with an existing HEAD. Conflicts, intent-to-add, flagged paths and the root management marker in the index can prevent strict snapshots.

To recover both versions, first restore the worktree as usual, then use the **same explicit ref** for the index. Review the preview before applying.

```sh
agentic-git snapshots restore "$ref" --repo "$worktree" --index-only --dry-run
agentic-git snapshots restore "$ref" --repo "$worktree" --index-only
```

This requires the original worktree, unchanged HEAD and no staged changes. It updates only the index. Older snapshots still support worktree recovery. The separate `--staged` option stages recovered worktree contents and cannot be combined with `--index-only`.

### Save before a direct edit

```sh
agentic-git snapshots save --repo "$worktree" --json
```

Pause other writers during capture. This command saves the **whole worktree**,
even from a subdirectory or on a clean checkout. It leaves HEAD and the index
alone. The JSON result contains `repo`, `who`, `op` (`save`), `ref`, `oid` and
`index_backup` (`none` or `present`). Keep this result with the task. A later
save may become the newest entry in the inventory. A failed save exits nonzero
even in best-effort mode. Explicitly disabling snapshots also disables this command.
Both explicit saves and launch checkpoints check the index, branch and HEAD
commit before capture and again before publishing. A held index lock or a
detected change stops the operation. Wait for the other writer and retry.
These checks do not lock the worktree or exclude writes after the last check.

The same exclusions and seven-day retention policy apply to these refs. A save
does not itself prune. Untracked, non-ignored files can become Git objects,
including sensitive files. Exclude secrets before saving. Direct edits do not
trigger another automatic snapshot. Recovery leaves later files in place.

### Recover with a task receipt

Keep the JSON from `run --checkpoint-file` or `snapshots save --json` in a
trusted file outside the checkout. Select the assigned worktree independently.
From inside that worktree, preview the saved task with

```sh
"$AGENTIC_GIT_BIN" snapshots restore --receipt "$file" --dry-run --json
```

Check `repo`, `mode`, `paths` and the selected version. After approval, pause
other writers and pass the returned `plan_id` as `$plan_id`.

```sh
"$AGENTIC_GIT_BIN" snapshots restore --receipt "$file" --apply --json --expect-plan "$plan_id"
```

An owner outside the session can use the absolute CLI path and pass
`--repo "$worktree"` to both commands. The receipt never picks a destination.
A missing or edited record, moved ref or stale plan can stop recovery. Check
the task record and preview again. Keep the receipt and accepted plan ID
under the owner's control. The JSON itself is unsigned.

### Machine-readable snapshot inventory

```sh
agentic-git snapshots list --repo "$worktree" --json
```

Returns a repository-wide array, or `[]` when empty. Replace `--json` with `--verbose` for the original text table. Each row includes `ref`, `oid`, `when`, `op`, `who`, `subject`, `base` (first parent or `null`), and two classifications.

| Field | Values |
| --- | --- |
| `worktree` | `current` for matching identity, `foreign` for another checkout, `legacy` for missing identity, `invalid` for malformed identity |
| `index_backup` | `present` for matching second-parent identity and base commit, `none` for no second parent, `invalid` for inconsistent metadata or structure |

Listing does not create a worktree identity or reserve a ref. Even for a `current` snapshot with a `present` backup, preview with `snapshots restore "$ref" --repo "$worktree" --index-only --dry-run` to check the current HEAD and index. Restore revalidates the chosen snapshot.

### Restore a reviewed snapshot

Select a `current` row from `snapshots list --json`. Use the same `ref` and `oid` from that row for preview and execution.

```sh
agentic-git snapshots restore "$ref" --repo "$worktree" --expect-oid "$oid" --dry-run
agentic-git snapshots restore "$ref" --repo "$worktree" --expect-oid "$oid"
```

The optional `--expect-oid` also works with `--staged` or `--index-only`. Supply the snapshot's full SHA-1 (40 hex digits) or SHA-256 (64 hex digits). Invalid syntax or a missing explicit ref exits 2. A moved or missing ref exits 1 before writing any files, index or refs. Review a fresh inventory before retrying.

After verification, the command reads the original object, ignoring local Git replace rules. This pins the source only. Use a plan ID to detect changes at the destination. Without the flag, selection works as before.

### Detect changes after preview

For agents, use these two calls in the same worktree. Check the first
JSON object before authorizing the second. Set `plan_id` from that object.

```sh
"$AGENTIC_GIT_BIN" snapshots restore "$ref" --expect-oid "$oid" --dry-run --json --with-plan-id
"$AGENTIC_GIT_BIN" snapshots restore "$ref" --expect-oid "$oid" --apply --json --expect-plan "$plan_id"
```

Use the same mode on both calls. The optional flags add `plan_id` to each
result. The value in a successful apply refers to the state **before**
the write. A changed plan exits 1 with no success object. Preview again
and review the new state before retrying, even if the prior write may have
already succeeded. Omitting both flags preserves the original JSON schema.

The ID covers the resolved worktree and identity, ref, source OID, mode,
HEAD and branch. For file writes it includes the planned paths, file
metadata, bytes and symlink targets. Unrelated working files can change.
Modes that update the index also check its tracked entries. An index-only
restore leaves working files alone. The ID has no authorization value.
All original binding, ownership and backup checks still apply.

The optional check reads each affected file and writes no plan file.
Before writing files, it checks again after Git status and any safety
backup. A completed backup stays available if this second check fails.
Keep other writers paused through execution. An edit after the final check
can still race Git. This is an optimistic check without a destination lock.

### Preview a restore as JSON

```sh
agentic-git snapshots restore "$ref" --repo "$worktree" --expect-oid "$oid" --dry-run --json
```

Optionally add `--staged` or `--index-only`. The result contains `dry_run`, `ref`, `oid`, `repo` (resolved worktree root), `mode` (`worktree`, `staged` or `index-only`), `path_count` and `paths` (relative to the root, empty for a no-op). Paths are UTF-8 strings or an object like `{"bytes_hex":"612fff"}` for undecodable bytes.

If preview used automatic selection, pass its exact ref and oid when applying in the same worktree and mode.

### Apply a pinned restore with a JSON result

```sh
agentic-git snapshots restore "$ref" --repo "$worktree" --expect-oid "$oid" --apply --json
```

This command writes files. For JSON execution, provide the ref and full OID directly or [use a task receipt](#recover-with-a-task-receipt) with the approved plan ID. The CLI rejects `--apply` alone, `--json` alone and `--apply` together with `--dry-run`. Text output keeps the existing syntax.

Success returns one object with the preview fields and `dry_run: false`. The reported paths and count come from this execution. An empty list has `already_current: true`. When a safety snapshot was created, `pre_restore` contains the backup's original `ref` and `oid`. Otherwise it is null. Use those two values for a new preview and pinned recovery. Recovery leaves newer files in place and does not restore the index by default. Index-only recovery still requires a clean index.

A nonzero exit has diagnostics on stderr and no success object. Recheck files and inventory after a Git failure during execution. See [the end-to-end example](demo/check-restore-result.py) for all three modes and backup recovery.

### Snapshot retention

After a successful pre-operation snapshot, cleanup considers snapshots more than seven days old across the whole repository, including linked worktrees. Inspect the dates and origins with `snapshots list --json` before manual cleanup.

Run manual cleanup as the session owner outside a managed session.

```sh
agentic-git snapshots prune --repo "$worktree" --older-than 7d
```

Age uses the original commit time. A cutoff of `0d` can remove nearly all previous snapshots. Only direct commit refs matching the writer's naming format under `refs/agentic-git/snapshots/` qualify. Git checks the expected OID and holds a ref lock during the final type check. Cleanup skips changed, locked and unverifiable refs. Deleting a ref may leave objects on disk until Git collects them.

## License

Apache-2.0. See [NOTICE](NOTICE) for provenance.

*讀中文?* 見 [README.zh-TW.md](README.zh-TW.md)。
