"""Owner-side handoff diagnostics with disposable Git repos and no model calls."""

import hashlib
import json
import os
from pathlib import Path
import select
import stat
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, Lab

if not __debug__:
    raise SystemExit("Assertions required")


def fingerprint(root):
    # Include hidden worktrees, private files, refs, reflogs, loose objects,
    # lock files, receipts and the original repository. Ignore access times.
    found = {}
    for path in root.rglob("*"):
        st = path.lstat()
        if stat.S_ISREG(st.st_mode):
            data = hashlib.sha256(path.read_bytes()).digest()
        elif stat.S_ISLNK(st.st_mode):
            data = os.readlink(path)
        else:
            data = None
        found[path.relative_to(root)] = st.st_mode, st.st_ino, st.st_mtime_ns, data
    return found


def triage(
    lab, first, head, decision, *, reason=None, tree=None, flags=(), env=None, code=None
):
    args = [
        BIN,
        "drafts",
        "triage",
        "--agent",
        "alpha",
        "--branch",
        "alpha/work",
        "--retry-from",
        first,
        "--expect-head",
        head,
        "--json",
        *flags,
    ]
    if tree is not None:
        args.extend(["--expect-tree", tree])
    before = fingerprint(lab.root)
    p = sp.run(
        args,
        cwd=lab.repo,
        env=env or lab.env,
        stdin=sp.DEVNULL,
        capture_output=True,
        timeout=40,
    )
    after = fingerprint(lab.root)
    assert before == after, [
        str(k) for k in set(before) | set(after) if before.get(k) != after.get(k)
    ]
    if code is None:
        code = 0 if decision == "ready" else 65
    assert p.returncode == code and not p.stderr, (
        p.returncode,
        p.stderr[:180],
        p.stdout[:400],
    )
    reply = json.loads(p.stdout)
    assert reply["decision"] == decision and reply["ok"] == (decision == "ready"), (
        decision,
        reply,
    )
    assert isinstance(reply["issues"], list)
    assert bool(reply["targets"]) == (decision == "repair")
    if decision == "repair":
        layers = [(i["path"], layer) for i in reply["issues"] for layer in i["layers"]]
        assert [(t["path"], t["layer"]) for t in reply["targets"]] == layers
        for t in reply["targets"]:
            assert t["mode"] in ("100644", "100755")
            assert len(t["oid"]) == len(head) and int(t["oid"], 16) != 0
    if reason:
        assert reply["reason"] == reason, reply
    return reply


def launch(lab, receipt, script, *options):
    return sp.run(
        [
            BIN,
            "run",
            "--agent",
            "alpha",
            "--branch",
            "alpha/work",
            "--no-summary",
            "--protect-drafts",
            "--checkpoint-file",
            receipt,
            *options,
            "--",
            "sh",
            "-ec",
            script,
        ],
        cwd=lab.repo,
        env=lab.env,
        stdin=sp.DEVNULL,
        capture_output=True,
        timeout=60,
    )


def oid(head, data):
    algo = {40: hashlib.sha1, 64: hashlib.sha256}[len(head)]
    return algo(f"blob {len(data)}\0".encode() + data).hexdigest()


def checkpoint(lab):
    wt = lab.provision("alpha")
    (wt / "sample").write_bytes(b"owner staged\n")
    lab.git("add", "--", "sample", cwd=wt)
    (wt / "sample").write_bytes(b"private work\n")
    first = lab.root / "first receipt.json"
    p = launch(lab, first, "true")
    assert p.returncode == 0, p.stderr
    return wt, first, lab.git("rev-parse", "HEAD", cwd=wt)


def missing_or_wrong(lab):
    wt, first, head = checkpoint(lab)
    tree = lab.git("rev-parse", "HEAD^{tree}", cwd=wt)
    triage(lab, first, head, "ready", tree=tree, reason="verified")
    triage(lab, first, "c" * len(head), "review", reason="head_mismatch")
    triage(lab, first, head, "review", tree=head, reason="tree_mismatch")
    triage(
        lab, lab.root / "absent.json", head, "review", reason="checkpoint_unverified"
    )
    triage(lab, first, head, "review", env=lab.guarded(wt), reason="owner_required")
    triage(
        lab,
        first,
        head,
        "review",
        env=dict(lab.env, GIT_INDEX_FILE=str(lab.root / "overlay")),
        reason="invalid_environment",
    )
    # Even if an operator appends a child command, no such command may run.
    triage(
        lab,
        first,
        head,
        "review",
        flags=("--", "sh", "-ec", 'echo unexpected > "$HOME/started"'),
        reason="invalid_request",
        code=2,
    )
    assert not (lab.root / "started").exists()
    tmp = lab.root / "bad.json"
    old = json.loads(first.read_bytes())
    for changes in [
        {"who": "beta"},
        {"repo": str(lab.repo)},
        {"op": "save"},
        {"oid": head},
        {"index_backup": "none"},
    ]:
        tmp.write_text(json.dumps(dict(old, **changes)))
        triage(lab, tmp, head, "review", reason="checkpoint_unverified")
    # A different valid worktree and a new receipt are not substitutes.
    other = lab.provision("beta")
    fake = lab.root / "other.json"
    lab.run(
        BIN,
        "run",
        "--agent",
        "beta",
        "--branch",
        "beta/work",
        "--protect-drafts",
        "--checkpoint-file",
        fake,
        "--no-summary",
        "--",
        "true",
    )
    assert other != wt
    triage(lab, fake, head, "review", reason="checkpoint_unverified")
    tmp.write_text(
        json.dumps(dict(json.loads(fake.read_bytes()), who="alpha", repo=str(wt)))
    )
    triage(lab, tmp, head, "review", reason="checkpoint_unverified")
    private = Path(lab.git("rev-parse", "--absolute-git-dir", cwd=wt))
    identity = private / "agentic-git-worktree-id"
    kept = lab.root / "identity.saved"
    identity.rename(kept)
    triage(lab, first, head, "review", reason="checkpoint_unverified")
    identity.symlink_to(kept)
    triage(lab, first, head, "review", reason="checkpoint_unverified")
    identity.unlink()
    os.mkfifo(identity)
    triage(lab, first, head, "review", reason="checkpoint_unverified")
    identity.unlink()
    kept.rename(identity)
    marker = wt / ".agend-managed"
    original = marker.read_bytes()
    marker.unlink()
    triage(lab, first, head, "review", reason="invalid_assignment")
    assert not marker.exists()
    marker.write_bytes(original)
    triage(lab, first, head, "ready")
    lab.git("update-ref", "-d", old["ref"], old["oid"])
    triage(lab, first, head, "review", reason="checkpoint_unverified")


def same_file(lab):
    base = b"top\nmiddle\nbottom\n"
    (lab.repo / "sample").write_bytes(base)
    lab.git("commit", "-qam", "setup")
    wt = lab.provision("alpha")
    sample = wt / "sample"
    sample.write_bytes(b"staged\nmiddle\nbottom\n")
    lab.git("add", "--", "sample", cwd=wt)
    sample.write_bytes(b"draft\nmiddle\nbottom\n")
    first = lab.root / "first.json"
    # Retain both owner layers while the task edits the last line.
    p = launch(
        lab,
        first,
        r"""
        printf 'top\nmiddle\ntask\n' >sample
        git commit --only -qm task -- sample
        printf 'staged\nmiddle\ntask\n' >sample
        git add -- sample
        printf 'draft\nmiddle\ntask\n' >sample
    """,
    )
    assert p.returncode == 0, p.stderr
    head = lab.git("rev-parse", "HEAD", cwd=wt)
    tree = lab.git("rev-parse", "HEAD^{tree}", cwd=wt)
    triage(lab, first, head, "ready", tree=tree)
    # The target must combine the task and the appropriate owner version.
    sample.write_bytes(b"top\nmiddle\ntask\n")
    proposed = triage(lab, first, head, "repair", tree=tree)
    assert proposed["targets"] == [
        dict(
            path="sample",
            layer="worktree",
            mode="100644",
            oid=oid(head, b"draft\nmiddle\ntask\n"),
        )
    ]
    # This uncommitted edit is genuinely new and adjacent to the owner's.
    sample.write_bytes(b"draft\nextra\ntask\n")
    triage(lab, first, head, "ready", tree=tree)
    sample.write_bytes(b"third version\nmiddle\ntask\n")
    outcome = triage(lab, first, head, "review", reason="ambiguous_changes")
    assert outcome["issues"] == [{"path": "sample", "layers": ["worktree"]}]
    # Full HEAD equality alone cannot express an independent task constraint.
    (wt / "extra").write_bytes(b"outside task\n")
    lab.git("add", "extra", cwd=wt)
    lab.git("commit", "--only", "-qm", "extra", "--", "extra", cwd=wt)
    other = lab.git("rev-parse", "HEAD", cwd=wt)
    sample.write_bytes(b"draft\nmiddle\ntask\n")
    triage(lab, first, other, "review", tree=tree, reason="tree_mismatch")
    triage(lab, first, head, "review", tree=tree, reason="head_mismatch")


def lost_and_novel(lab):
    wt, first, head = checkpoint(lab)
    lab.git("config", "core.filemode", "false")
    (wt / "sample").chmod(0o755)
    triage(lab, first, head, "ready")
    (wt / "sample").chmod(0o644)
    lab.git("config", "core.filemode", "true")
    lab.git("reset", "-q", "HEAD", "--", "sample", cwd=wt)
    result = triage(lab, first, head, "repair", reason="draft_mismatch")
    assert result["issues"] == [{"path": "sample", "layers": ["index"]}]
    (wt / "sample").write_bytes(b"owner staged\n")
    lab.git("add", "--", "sample", cwd=wt)
    r = triage(lab, first, head, "repair")
    assert r["issues"] == [{"path": "sample", "layers": ["worktree"]}]
    (wt / "sample").write_bytes(b"owner new and unknown\0")
    result = triage(lab, first, head, "review", reason="ambiguous_changes")
    assert result["issues"] == [{"path": "sample", "layers": ["worktree"]}]


def rolling(lab):
    wt, first, head = checkpoint(lab)
    early = first.read_bytes()
    data = b"another draft\0"
    (wt / "late").write_bytes(data)
    second = lab.root / "second.json"
    p = launch(
        lab, second, "rm late\nexit 29", "--retry-from", first, "--expect-head", head
    )
    assert p.returncode == 29 and b"draft_handoff" in p.stderr
    assert launch(lab, lab.root / "plain.json", "true").returncode == 0
    outcome = triage(lab, first, head, "repair")
    assert outcome["issues"] == [{"path": "late", "layers": ["worktree"]}]
    (wt / ".gitignore").write_text("/late\n")
    triage(lab, first, head, "review", reason="ignored_draft")
    (wt / ".gitignore").unlink()
    (wt / "late").write_bytes(data)
    triage(lab, first, head, "ready")
    (wt / ".gitignore").write_text("/late\n")
    triage(lab, first, head, "review", reason="ignored_draft")
    (wt / ".gitignore").unlink()
    record = json.loads(second.read_bytes())
    lab.git("update-ref", "-d", record["ref"], record["oid"])
    triage(lab, first, head, "review", reason="checkpoint_unverified")
    assert first.read_bytes() == early


def occupied(lab):
    wt, first, head = checkpoint(lab)
    owner = sp.Popen(
        lab.session("alpha", "sh", "-ec", "echo active; read -r release"),
        cwd=lab.repo,
        env=lab.env,
        stdin=sp.PIPE,
        stdout=sp.PIPE,
        stderr=sp.PIPE,
    )
    try:
        assert select.select([owner.stdout], [], [], 20)[0]
        assert owner.stdout.readline() == b"active\n"
        triage(lab, first, head, "review", reason="active_session")
    finally:
        try:
            out, err = owner.communicate(b"release\n", timeout=25)
        except sp.TimeoutExpired:
            owner.kill()
            owner.communicate()
            raise
    assert owner.returncode == 0, (out, err)
    triage(lab, first, head, "ready")
    signature = lab.state / "runtime/alpha/binding.json.sig"
    saved = signature.read_bytes()
    signature.write_bytes(b"corrupt")
    triage(lab, first, head, "review", reason="invalid_assignment")
    signature.write_bytes(saved)
    private = Path(lab.git("rev-parse", "--absolute-git-dir", cwd=wt))
    lock = private / "index.lock"
    lock.touch()
    triage(lab, first, head, "review", reason="index_busy")
    lock.unlink()
    for step in (
        "MERGE_HEAD",
        "CHERRY_PICK_HEAD",
        "REVERT_HEAD",
        "rebase-apply",
        "rebase-merge",
        "sequencer",
    ):
        marker = private / step
        assert not marker.exists()
        if step.endswith("_HEAD"):
            marker.write_text(head + "\n")
            triage(lab, first, head, "review", reason="git_in_progress")
            marker.unlink()
        else:
            marker.mkdir()
            triage(lab, first, head, "review", reason="git_in_progress")
            marker.rmdir()
    lab.git("update-index", "--split-index", cwd=wt)
    triage(lab, first, head, "review", reason="split_index")
    lab.git("update-index", "--no-split-index", cwd=wt)
    triage(lab, first, head, "ready")
    lab.git("update-index", "--assume-unchanged", "sample", cwd=wt)
    triage(lab, first, head, "review", reason="unsupported_index")
    lab.git("update-index", "--no-assume-unchanged", "sample", cwd=wt)
    triage(lab, first, head, "ready")
    # Real unmerged index stages, even without a MERGE_HEAD.
    a = lab.git("rev-parse", "HEAD:sample", cwd=wt)
    b = lab.git("rev-parse", ":sample", cwd=wt)
    c = lab.git("hash-object", "-w", "sample", cwd=wt)
    records = f"0 {'0' * len(head)}\tsample\n"
    for i, obj in enumerate((a, b, c), 1):
        records += f"100644 {obj} {i}\tsample\n"
    sp.run(
        ["git", "update-index", "--index-info"],
        env=lab.env,
        cwd=wt,
        input=records.encode(),
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert len(lab.git("ls-files", "-u", cwd=wt).splitlines()) == 3
    triage(lab, first, head, "review", reason="unsupported_index")


def shared_path(lab):
    wt, first, head = checkpoint(lab)
    later = lab.root / "later.json"
    p = launch(
        lab,
        later,
        "git reset -q HEAD -- sample",
        "--retry-from",
        first,
        "--expect-head",
        head,
    )
    assert p.returncode == 65, p.stderr
    result = triage(lab, first, head, "repair")
    assert result["targets"] == [
        dict(
            path="sample",
            layer="index",
            mode="100644",
            oid=oid(head, b"owner staged\n"),
        )
    ]
    (wt / "sample").write_bytes(b"owner staged\n")
    lab.git("add", "sample", cwd=wt)
    (wt / "sample").write_bytes(b"private work\n")
    triage(lab, first, head, "ready")


def attributes_and_sources(lab):
    wt, first, head = checkpoint(lab)
    trip = lab.root / "trip"
    hook = lab.root / "tripwire"
    hook.write_text('#!/bin/sh\ntouch "$HOME/trip"\nexit 55\n')
    hook.chmod(0o700)
    lab.git("config", "core.fsmonitor", str(hook))
    lab.git("config", "filter.trip.clean", str(hook))
    lab.git("config", "diff.external", str(hook))
    lab.git("config", "diff.trip.textconv", str(hook))
    attrs = wt / ".gitattributes"
    for attr in ("filter=trip", "working-tree-encoding=UTF-16", "ident"):
        attrs.write_text(f"sample {attr}\n")
        triage(lab, first, head, "review", reason="unsupported_attributes")
    attrs.write_text("sample diff=trip\n")
    triage(lab, first, head, "ready")
    (wt / "sample").write_bytes(b"owner staged\n")
    triage(lab, first, head, "repair")
    assert not trip.exists()
    lab.git("config", "--unset", "core.fsmonitor")
    attrs.unlink()
    # A missing protected source can still appear by ID in a raw tree diff.
    h = oid(head, b"private work\n")
    loose = lab.repo / ".git/objects" / h[:2] / h[2:]
    assert loose.is_file()
    backup = lab.root / "object"
    loose.rename(backup)
    triage(lab, first, head, "review", reason="checkpoint_unverified")
    assert not loose.exists()
    # A blob stored under the right filename can still have the wrong bytes.
    wrong = lab.git("rev-parse", ":sample", cwd=wt)
    other = lab.repo / ".git/objects" / wrong[:2] / wrong[2:]
    loose.write_bytes(other.read_bytes())
    triage(lab, first, head, "review", reason="checkpoint_unverified")
    loose.unlink()
    backup.rename(loose)
    triage(lab, first, head, "repair")


def different_versions(lab):
    (lab.repo / "sample").write_bytes(b"top\nmiddle\nbottom\n")
    lab.git("commit", "-qam", "setup")
    wt = lab.provision("alpha")
    sample = wt / "sample"
    sample.write_bytes(b"draft\nmiddle\nbottom\n")
    first = lab.root / "first.json"
    assert launch(lab, first, "true").returncode == 0
    head = lab.git("rev-parse", "HEAD", cwd=wt)
    sample.write_bytes(b"draft\nmiddle\nlate\n")
    triage(lab, first, head, "ready")
    p = launch(
        lab,
        lab.root / "again.json",
        "git restore --worktree -- sample",
        "--retry-from",
        first,
        "--expect-head",
        head,
    )
    assert p.returncode == 65 and b"draft_handoff" in p.stderr, p.stderr
    triage(lab, first, head, "review", reason="ambiguous_changes")
    sample.write_bytes(b"draft\nmiddle\nbottom\n")
    triage(lab, first, head, "review", reason="ambiguous_changes")
    sample.write_bytes(b"draft\nmiddle\nlate\n")
    triage(lab, first, head, "ready")


def multiple_paths(lab):
    wt = lab.provision("alpha")
    names = ["-n", ":(glob)*", "alpha\nfile.md", "腳本"]
    raw = b"original\0bytes"
    for name in names:
        (wt / name).write_bytes(raw)
    (wt / names[-1]).chmod(0o755)
    first = lab.root / "first.json"
    p = launch(lab, first, "true")
    assert p.returncode == 0, p.stderr
    head = lab.git("rev-parse", "HEAD", cwd=wt)
    triage(lab, first, head, "ready")
    for name in names:
        (wt / name).unlink()
    result = triage(lab, first, head, "repair")
    assert result["targets"] == [
        dict(
            path=name,
            layer="worktree",
            mode="100755" if name == names[-1] else "100644",
            oid=oid(head, raw),
        )
        for name in sorted(names)
    ]
    # No partial suggestions when one damaged layer contains new data.
    (wt / names[0]).write_bytes(b"different")
    r = triage(lab, first, head, "review", reason="ambiguous_changes")
    assert len(r["issues"]) == len(names) and not r["targets"]


def clean_start(lab):
    wt = lab.provision("alpha")
    first = lab.root / "clean.json"
    p = launch(lab, first, "echo changed >>sample && git commit -aqm task")
    assert p.returncode == 0, p.stderr
    head = lab.git("rev-parse", "HEAD", cwd=wt)
    tree = lab.git("rev-parse", "HEAD^{tree}", cwd=wt)
    triage(lab, first, head, "ready", tree=tree)
    triage(
        lab,
        first,
        head,
        "review",
        tree=lab.git("rev-parse", "HEAD^{tree}"),
        reason="tree_mismatch",
    )
    # An unrelated root commit has the approved content but drops the prior history.
    other = lab.git("commit-tree", tree, "-m", "other root", cwd=wt)
    lab.git("update-ref", "refs/heads/alpha/work", other, head, cwd=wt)
    triage(lab, first, other, "review", tree=tree, reason="history_mismatch")


if __name__ == "__main__":
    checks = (
        clean_start,
        missing_or_wrong,
        same_file,
        lost_and_novel,
        rolling,
        occupied,
        shared_path,
        different_versions,
        multiple_paths,
        attributes_and_sources,
    )
    for fmt in ("sha1", "sha256"):
        for check in checks:
            with TemporaryDirectory(prefix="draft-triage-") as tmp:
                check(Lab(tmp, object_format=fmt))
        print(f"draft triage {fmt} {len(checks)} read-only scenarios OK", flush=True)
