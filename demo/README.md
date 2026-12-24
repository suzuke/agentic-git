# demo

## Agent workflow without a model

On Apple Silicon macOS, build with `cargo build --release --locked -p agentic-git`,
then run `python3 -B demo/pack-agent.py`. This creates
`target/agentic-git-macos-arm64.zip`. It contains the CLI, the
[noninteractive verifier](AGENT.md) and local checks. The packer tests an
extracted copy, including corrupted files and rejected argument overrides.
Use `--output-dir DIR` to keep a different build. Nothing is installed globally.

In the bundle, `./verify` checks the included SHA-256 manifest before running
the client. From source, run `python3 -B demo/verify-recovery.py --agent-only --json`.
Both report one `agent-session` check for SHA-1 and SHA-256 and identify
the tested executable by its SHA-256. Add `--require-codex-native` for the
[local sandbox gate](#codex-sandbox-gate). Use the source distribution
for the full default and extended suites.

After a release build, run `python3 -B demo/check-agent-session.py` for the
noninteractive child. It checks exit codes, separate output streams, signed
worktree identity, denial records, automatic snapshots and JSON recovery
with full OIDs and plan IDs. It also tries a sibling snapshot, a mismatched
OID and a repeat of the old plan after a successful apply. It verifies a launch
checkpoint and recovery of a direct file edit using a saved receipt.
For focused checks, run `python3 -B demo/check-save.py`,
`python3 -B demo/check-checkpoint.py`, `python3 -B demo/check-receipt.py`
and `python3 -B demo/check-stat.py`. Use `python3 -B demo/check-receipt-restore.py`
to compare receipt and explicit previews, check rejected inputs and recover an
interrupted task while a second agent keeps working.
Run `bash demo/multi-agent/verify.sh` for two simultaneous scripted clients.
Both tests use disposable repositories and require no provider credentials.

`python3 -B demo/check-restore-plan.py` exercises worktree, staged and
index-only restores with SHA-1 and SHA-256. It checks same-length edits,
links, missing files, index drift, ref changes and incorrect destinations.
Every refusal must leave the files, index, locks, refs and sibling worktree
unchanged. An unrelated draft must survive a newly reviewed apply.

`python3 -B demo/check-branch-isolation.py` creates a third branch that
native Git can switch to. It verifies that the shim rejects unauthorized
changes before taking any snapshot, then checks that permitted restores
and same-branch discards preserve the original bytes in snapshots.

`python3 -B demo/check-shared-branches.py` tests shared refs, each worktree's
HEAD, index, files, tracking configuration and a separate clone. The fixtures
cover both the standalone and legacy AgEnD environment variables.

`python3 -B demo/check-write-target.py` distinguishes the assigned root,
its subdirectory, another linked worktree, and an independent clone.
It checks recorded file contents as well as refusal before capture.

`python3 -B demo/check-session-context.py` exercises missing settings,
invalid signatures, a valid but different assignment, legacy settings,
and a child launched without a globally installed CLI.

`python3 -B demo/check-managed-recovery.py` tries matched peer refs, OIDs and
destinations, including symlinks, grouped Git options and a copied signed
binding. It verifies refusals, audit records, the caller's safety snapshot
and operator recovery in both Git object formats.

`python3 -B demo/check-session-setup.py` checks for collisions in the
shared state directory. Four concurrent projects each create and reuse a
session, verify the shim, run the doctor and record commit provenance.

`python3 -B demo/check-session-lock.py` keeps a live draft open, verifies
that another launcher cannot share the name, and races four repositories
with independent branches. It checks clean reuse after normal and abnormal
child exits and checks that existing files in the lock directory survive.

## Guided recovery exercise in Traditional Chinese

After a release build, run `python3 -B demo/recovery-trial.py` to choose a
worktree and recover two lost files. It uses disposable local data. Pass
`--self-test` to run the three automated scenarios. On Apple Silicon macOS,
`python3 -B demo/pack-trial.py` produces a local ZIP under `target` and runs
the checks from a fresh extraction with the system Git and Python 3.
[Participant guide](TRIAL.zh-TW.md).

To opt in to a local result, pass `--save FILE` to the exercise. Summarize
explicit files with `python3 -IB demo/trial-results.py --json FILE...`.
Repeated copies of a saved attempt count once. A terminal can also be driven
by software, so the tool never estimates unique people. Exit codes are 0
for a summary, 1 for a recorded failure, 2 for invalid input and 3 for no
interactive results. Run `python3 -B demo/test-trial-results.py` to test
the reader and its error handling offline.

## Offline recovery checks

Run from the workspace root with Git, Bash and Python 3.9+ on macOS or Linux.
The first invocation checks a release build. The second checks an installed CLI
in a separate temporary home.

```sh
cargo build --release --locked -p agentic-git
python3 -B demo/verify-recovery.py
cargo install --locked --path crates/agentic-git --root "$PWD/target/local"
python3 -B demo/verify-recovery.py --binary "$PWD/target/local/bin/agentic-git" --extended --json
```

The default suite runs the fixture checks, two concurrent agent sessions,
worktree isolation and the recovery demo. `--extended` adds eight scripted playground scenes and the reliability
suite, including concurrent resets, interruption, and 100- and 10,000-file repos.
Each group has a five-minute timeout. A missing or invalid binary fails setup.
Failures during the suite go to stderr and the remaining groups still run.

`--json` emits one object with `ok`, the CLI `version` and a `checks` array
of names, exit codes and elapsed seconds. Setup errors return `error: "setup"`
and an empty array. A nonzero exit indicates failure. `live_cli_tested` is
always false. The default and extended offline suites invoke neither a
provider CLI nor a model.

## Codex sandbox gate

On macOS, request the local `codex sandbox` control explicitly. This uses
the selected binary, a temporary HOME and the existing `workspace-write`
policy. It does not use model credentials or run a model.

```sh
python3 -B demo/verify-recovery.py --extended --require-codex-native --json
```

The process exits 0 only if `offline_ok` is true and `codex_native.status`
is `native_ready`. Otherwise it exits 1. The top-level `ok` is the combined
result. Without the flag the original offline output stays unchanged.

| `codex_native.status` | Meaning |
| --- | --- |
| `native_ready` | The first edit, native Git control, managed Git, pinned previews and recovery succeeded. |
| `native_unavailable` | Inspect `failed_checks` and `failed_operations`. Stop tasks that depend on native recovery. |
| `diagnostic_error` | The probe failed to run, timed out or returned incomplete, duplicate or contradictory evidence. |
| `not_run` | The selected binary failed setup. |

`codex_native.exit_code` comes from the probe. `edit_started` records whether
the first test edit passed the gate. It is null when no reliable report is
available. The verifier checks the individual doctor results, first edit,
exit codes, file preservation, snapshot counts and recovery against the
summary. The other destructive controls run in disposable fixtures only.
Use `python3 -B demo/codex-sandbox.py --require-native` for the detailed
observations. This test cannot verify a model-driven session.

`codex_native.checkpoint_preview` reports `verified` or `unavailable` for a
separate inspection fixture. The launcher captures a baseline. The tool shell
lists the two known snapshots, previews the baseline and an older two-file
change, then rejects a mismatched OID. A new process compares the same plans
using the two receipt files and rejects a record with the wrong OID. Look
for `codex_native.receipt_preview` after the fixed-OID preview passes. A
missing field means the capability is unverified. Neither result satisfies
any native write requirement.

Run `python3 -B demo/test-codex-sandbox.py` to check a successful local
Git recovery and variations that retain a success summary while corrupting
one observation. `python3 -B demo/test-verify-recovery.py` covers the
combined result, invalid input, timeouts and environment isolation.

## Two-worktree restore contract

Run the standalone checks with the release binary, or set `AGENTIC_GIT_TEST_BIN`
to an absolute installed path. Add the path to an existing AgEnD v2 debug
build to run the identical cases there too. The comparison requires the
matching `agend-shim` rlib under `deps` and Rust for the temporary hook installer.

```sh
python3 -B demo/v2-comparison.py
python3 -B demo/v2-comparison.py --extended ../AgEnD-v2/target/debug/agend --json
```

The default checks cover four ways to supply a source. `--extended` adds
`-qsREF`, `-qs REF`, `-WqsREF` and `-Wqs REF` for a total of 16 cases per
implementation. Each uses a fresh temporary repository. The same explicit
source must succeed in Alpha and fail without changing Beta. The script
returns 0 when every requested implementation passes, 1 for a behavioral
difference and 2 for an incomplete fixture. [Recorded comparison](../docs/milestone-1.42.md).

## `playground.sh` — verify every capability by hand

Run `bash demo/playground.sh` from the source root, or
`./start.command --playground` in an extracted Mac kit. It opens a shell in
a disposable repository with an isolated Git configuration. Only local file
remotes are allowed. Stay inside the temporary worktree and type `exit` to
remove the fixtures.

The Traditional Chinese guide shows the next command automatically after
each step. `ag-next` repeats the current hint or resumes the guide. `ag-help`
pauses it to explore the examples. `ag-help 6` goes straight to recovery.

The temporary Bash prompt uses Python 3.9+ to check the demo's own denial
event, file, index, branch and snapshots. Before suggesting the discard it
checks strict prerequisites. Before suggesting `agentic-git recover` it
checks a pinned dry run. The guide never executes the suggested commands,
reads shell history or records participants.

`bash demo/playground.sh --scripted` tests isolation, branch restrictions,
worktree management, provenance, push protection, recovery, the main checkout
and audit logging. Run `python3 -B demo/test-terminal.py` for the interactive
terminal, output limits and JSON compatibility checks.

## `recovery-demo.sh` — an agent erased my work; one command put it back

The 60-second story the tool exists for, as a **real guarded session** you can
run or screen-record:

1. A throwaway project with one committed file.
2. An agent is launched in a guarded session with a single `agentic-git run`.
3. The agent does valuable but **uncommitted** work — then makes a machine-speed
   mistake (`git reset --hard`) that erases it. In plain git it is simply gone.
4. `agentic-git snapshots restore` brings it back in **one command** — no
   snapshot ref, no git internals — landing the recovery *unstaged*.

```sh
./demo/recovery-demo.sh
# or test an installed binary instead of building from source:
AGENTIC_GIT_BIN=$(command -v agentic-git) ./demo/recovery-demo.sh
```

**It doubles as a cold-start acceptance check.** Every step is asserted; it
exits non-zero with a clear `FAIL` if the shipped binary does not actually
recover the work on your machine, and prints `DEMO PASSED` when it does — so a
first-time user can confirm the tool delivers on its promise without reading
past the top of the README.

The framing while you watch: a worktree isolates *where* damage can happen;
agentic-git records *what was about to be lost*, so a destructive op is
undoable — which plain git cannot offer.

### Recording it

```sh
# needs `asciinema` (not bundled)
asciinema rec -c './demo/recovery-demo.sh' recovery.cast
```
