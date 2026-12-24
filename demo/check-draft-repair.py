"""Exercise only disposable managed worktrees. No login, network or model."""

from hashlib import sha256
import json
import os
from pathlib import Path
import runpy
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, Lab

if not __debug__:
    raise SystemExit("Assertions required")

t = runpy.run_path(str(Path(__file__).with_name("check-draft-triage.py")))
fingerprint, triage, launch, checkpoint, oid = (
    t[name] for name in ("fingerprint", "triage", "launch", "checkpoint", "oid")
)


def args(first, head, *flags, tree=None):
    out = [
        BIN,
        "drafts",
        "repair",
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
        out.extend(["--expect-tree", tree])
    return out


def call(
    lab,
    first,
    head,
    *flags,
    tree=None,
    status="refused",
    reason=None,
    code=None,
    readonly=None,
    env=None,
):
    if readonly is None:
        readonly = status in ("preview", "refused", "verified")
    if readonly:
        before = fingerprint(lab.root)
    p = sp.run(
        args(first, head, *flags, tree=tree),
        cwd=lab.repo,
        env=env or lab.env,
        stdin=sp.DEVNULL,
        capture_output=True,
        timeout=60,
    )
    if readonly:
        after = fingerprint(lab.root)
        assert before == after, [
            str(k) for k in set(before) | set(after) if before.get(k) != after.get(k)
        ]
    success = status in ("preview", "applied", "verified", "rolled_back")
    if code is None:
        code = 0 if success else 65
    assert p.returncode == code and not p.stderr, (
        p.returncode,
        p.stderr[:280],
        p.stdout[:420],
    )
    data = json.loads(p.stdout)
    assert data["status"] == status and data["ok"] is success, (data, status)
    if reason is not None:
        assert data["reason"] == reason, data
    if "plan_id" in data:
        assert len(data["plan_id"]) == 64 and int(data["plan_id"], 16)
    return data


def preview(lab, first, head, tree=None):
    p = call(lab, first, head, "--dry-run", tree=tree, status="preview")
    assert p["head"] == head and p["changes"] and "backup" not in p
    if tree:
        assert p["tree"] == tree
    return p


def approved(lab, first, head, plan, tree=None, *, env=None):
    p = call(
        lab,
        first,
        head,
        "--apply",
        "--expect-plan",
        plan["plan_id"],
        tree=tree,
        status="applied",
        env=env,
    )
    assert p["changes"] == plan["changes"] and p["plan_id"] == plan["plan_id"]
    return p


def verify_backup(lab, wt, first, head, applied, original_index, work, tree=None):
    out = call(
        lab,
        first,
        head,
        "--verify-backup",
        "--expect-plan",
        applied["plan_id"],
        tree=tree,
        status="verified",
    )
    assert out["backup"] == applied["backup"] and out["changes"] == applied["changes"]
    directory = Path(applied["backup"]["directory"])
    private = Path(lab.git("rev-parse", "--absolute-git-dir", cwd=wt))
    assert directory == private / "agentic-git-repairs" / applied["plan_id"]
    assert directory.resolve() == directory and directory.stat().st_mode & 0o077 == 0
    raw = (directory / "manifest.json").read_bytes()
    assert sha256(raw).hexdigest() == applied["backup"]["manifest_sha256"]
    manifest = json.loads(raw)
    assert (
        manifest["id"] == applied["plan_id"]
        and manifest["changes"] == applied["changes"]
    )
    saved = {}
    for n, item in enumerate(manifest["steps"]):
        path = directory / f"{n}.before"
        name = None if item["name"] is None else os.fsdecode(bytes(item["name"]))
        expected = original_index if name is None else work[name]
        assert name not in saved
        if expected is None:
            assert not path.exists() and item["before"] is None
            saved[name] = None
        else:
            assert path.read_bytes() == expected and path.stat().st_mode & 0o077 == 0
            assert sha256(expected).hexdigest() == item["before"]["sha256"]
            saved[name] = item["before"]["sha256"]
    wanted = set(work)
    if any(c["layer"] == "index" for c in applied["changes"]):
        wanted.add(None)
    else:
        assert (private / "index").read_bytes() == original_index
    assert set(saved) == wanted
    assert (
        not (private / "index.lock").exists()
        and not (directory.parent / "pending").exists()
    )
    return directory


def private_dir(lab, wt):
    return Path(lab.git("rev-parse", "--absolute-git-dir", cwd=wt))


def both(lab):
    wt, first, head = checkpoint(lab)
    lab.git("reset", "-q", "HEAD", "--", "sample", cwd=wt)
    (wt / "sample").write_bytes(b"baseline")
    return wt, first, head


def test_owner(lab):
    wt, first, head = both(lab)
    base = (lab, first, head)
    pin = "7" * 64
    for flags in [
        (),
        ("--apply",),
        ("--rollback",),
        ("--verify-backup",),
        ("--dry-run", "--apply", "--expect-plan", pin),
        ("--dry-run", "--expect-plan", pin),
        ("--apply", "--expect-plan", "abcd"),
        ("--dry-run", "--", "sh", "-c", 'touch "$HOME/started"'),
        ("--apply", "--expect-plan", pin, "--branch", "other"),
    ]:
        call(*base, *flags, code=2, reason="invalid_request")
    assert not (lab.root / "started").exists()
    cmd = ("--apply", "--expect-plan", pin)
    call(*base, *cmd, env=lab.guarded(wt), reason="owner_required")
    call(
        *base,
        *cmd,
        env=dict(lab.env, GIT_INDEX_FILE=str(lab.root / "other")),
        reason="invalid_environment",
    )
    call(*base, *cmd, reason="plan_changed")
    call(lab, first, "1" * len(head), *cmd, reason="head_mismatch")
    call(lab, lab.root / "missing", head, *cmd, reason="checkpoint_unverified")
    call(*base, *cmd, tree=head, reason="tree_mismatch")
    marker = wt / ".agend-managed"
    saved = marker.read_bytes()
    marker.unlink()
    call(*base, *cmd, reason="invalid_assignment")
    assert not marker.exists()
    marker.write_bytes(saved)
    lock = private_dir(lab, wt) / "index.lock"
    lock.touch()
    call(*base, *cmd, reason="index_busy")
    lock.unlink()
    # Even the observed HEAD and tree cannot authorize a draft in the commit.
    (wt / "sample").write_bytes(b"owner staged\n")
    lab.git("commit", "--only", "-qm", "bad", "--", "sample", cwd=wt)
    wrong = lab.git("rev-parse", "HEAD", cwd=wt)
    bad_tree = lab.git("rev-parse", "HEAD^{tree}", cwd=wt)
    call(lab, first, wrong, *cmd, tree=bad_tree, reason="draft_in_commit")


def test_round_trip(lab):
    wt, first, head = both(lab)
    base = (lab, first, head)
    private = private_dir(lab, wt)
    index = (private / "index").read_bytes()
    initial_refs = lab.refs()
    tree = lab.git("rev-parse", "HEAD^{tree}", cwd=wt)
    plan = preview(*base, tree)
    assert plan == preview(*base, tree)
    token = ("--expect-plan", plan["plan_id"])
    assert [c["layer"] for c in plan["changes"]] == ["index", "worktree"]
    assert all(c["before"]["oid"] == oid(head, b"baseline") for c in plan["changes"])
    # Omitting a supplied tree pin invalidates even an otherwise matching plan.
    call(*base, "--apply", *token, reason="plan_changed")
    result = approved(*base, plan, tree)
    assert lab.git("rev-parse", ":sample", cwd=wt) == oid(head, b"owner staged\n")
    assert (wt / "sample").read_bytes() == b"private work\n"
    triage(*base, "ready", tree=tree)
    directory = verify_backup(
        lab, wt, first, head, result, index, {"sample": b"baseline"}, tree
    )
    call(*base, "--apply", *token, tree=tree, reason="already_ready")
    other = lab.root / "other.json"
    other.write_bytes(first.read_bytes())
    call(
        lab,
        other,
        head,
        "--verify-backup",
        *token,
        tree=tree,
        reason="backup_unverified",
    )
    for name in (
        "manifest.json",
        "manifest.sig",
        "0.before",
        "1.before",
        "0.slot",
        "1.slot",
        "guard",
    ):
        path = directory / name
        raw = path.read_bytes()
        path.write_bytes(raw + b"!")
        call(*base, "--verify-backup", *token, tree=tree, reason="backup_unverified")
        call(*base, "--rollback", *token, tree=tree, reason="backup_unverified")
        path.write_bytes(raw)
    guard = directory / "guard"
    held = directory / "held"
    guard.rename(held)
    guard.touch(mode=0o600)
    call(*base, "--rollback", *token, tree=tree, reason="backup_unverified")
    guard.unlink()
    guard.symlink_to(held)
    call(*base, "--rollback", *token, tree=tree, reason="backup_unverified")
    guard.unlink()
    held.rename(guard)
    operation = private / "MERGE_HEAD"
    operation.write_text(head + "\n")
    call(*base, "--rollback", *token, tree=tree, reason="git_in_progress")
    operation.unlink()
    # A subsequent edit may still be a valid protected draft. It is never
    # authorization to roll back an earlier version of that file.
    (wt / "sample").write_bytes(b"new editing session\n")
    call(*base, "--rollback", *token, tree=tree)
    (wt / "sample").write_bytes(b"private work\n")
    call(*base, "--rollback", *token, tree=tree, status="rolled_back")
    assert (private / "index").read_bytes() == index
    assert (wt / "sample").read_bytes() == b"baseline"
    assert lab.refs() == initial_refs and lab.git("rev-parse", "HEAD", cwd=wt) == head
    call(*base, "--apply", *token, tree=tree, reason="plan_changed")
    call(*base, "--rollback", *token, tree=tree)
    again = preview(*base, tree)
    assert again["plan_id"] != plan["plan_id"] and again["changes"] == plan["changes"]
    call(*base, "--verify-backup", *token, tree=tree, status="verified")


def test_drift(lab):
    (lab.repo / "sample").write_bytes(b"top\nmiddle\nbottom\n")
    lab.git("commit", "-qam", "base")
    wt = lab.provision("alpha")
    file = wt / "sample"
    file.write_bytes(b"staged\nmiddle\nbottom\n")
    lab.git("add", "--", "sample", cwd=wt)
    work = b"private\nmiddle\nbottom\n"
    file.write_bytes(work)
    first = lab.root / "first.json"
    assert launch(lab, first, "true").returncode == 0
    head = lab.git("rev-parse", "HEAD", cwd=wt)
    base = (lab, first, head)
    lab.git("reset", "-q", "HEAD", "--", "sample", cwd=wt)
    p = preview(*base)
    token = ("--apply", "--expect-plan", p["plan_id"])
    duplicate = lab.root / "copy.json"
    duplicate.write_bytes(first.read_bytes())
    call(lab, duplicate, head, *token, reason="plan_changed")
    raw = first.read_bytes()
    first.write_bytes(raw + b" ")
    call(*base, *token, reason="plan_changed")
    first.write_bytes(raw)
    assert preview(*base) == p
    lab.git("add", "sample", cwd=wt)
    q = preview(*base)
    assert q["plan_id"] != p["plan_id"]
    assert q["changes"][0]["after"] == p["changes"][0]["after"]
    call(*base, *token, reason="plan_changed")
    stat = file.stat()
    extra = b"private\nmiddle\nedited\n"
    file.write_bytes(extra)
    os.utime(file, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert (
        stat.st_size == file.stat().st_size
        and stat.st_mtime_ns == file.stat().st_mtime_ns
    )
    r = preview(*base)
    assert q["changes"] == r["changes"] and q["plan_id"] != r["plan_id"]
    call(*base, "--apply", "--expect-plan", q["plan_id"], reason="plan_changed")
    # A completely new conflicting edit is never replaced.
    file.write_bytes(b"unknown\nmiddle\nedited\n")
    call(*base, "--apply", "--expect-plan", r["plan_id"], reason="ambiguous_changes")
    file.write_bytes(extra)
    r = preview(*base)
    before = (file.stat().st_mtime_ns, file.stat().st_ino)
    index = (private_dir(lab, wt) / "index").read_bytes()
    applied = approved(*base, r)
    assert (
        file.read_bytes() == extra
        and (file.stat().st_mtime_ns, file.stat().st_ino) == before
    )
    verify_backup(lab, wt, first, head, applied, index, {})
    triage(*base, "ready")
    # Later work is no longer the postimage. An undo must hold as well.
    file.write_bytes(work)
    call(*base, "--rollback", "--expect-plan", r["plan_id"], reason="postcheck_failed")


def test_disjoint(lab):
    (lab.repo / "sample").write_bytes(b"top\nmiddle\nbottom\n")
    lab.git("commit", "-qam", "base")
    wt = lab.provision("alpha")
    sample = wt / "sample"
    sample.write_bytes(b"staged\nmiddle\nbottom\n")
    lab.git("add", "sample", cwd=wt)
    sample.write_bytes(b"draft\nmiddle\nbottom\n")
    first = lab.root / "first.json"
    assert launch(lab, first, "true").returncode == 0
    task = b"top\nmiddle\ntask\n"
    sample.write_bytes(task)
    lab.git("commit", "--only", "-qm", "task", "--", "sample", cwd=wt)
    head = lab.git("rev-parse", "HEAD", cwd=wt)
    base = (lab, first, head)
    private = private_dir(lab, wt)
    index = (private / "index").read_bytes()
    planned = preview(*base)
    assert [i["after"]["oid"] for i in planned["changes"]] == [
        oid(head, b"staged\nmiddle\ntask\n"),
        oid(head, b"draft\nmiddle\ntask\n"),
    ]
    result = approved(*base, planned)
    verify_backup(lab, wt, first, head, result, index, {"sample": task})
    assert lab.git("rev-parse", ":sample", cwd=wt) == oid(
        head, b"staged\nmiddle\ntask\n"
    )
    assert sample.read_bytes() == b"draft\nmiddle\ntask\n"
    assert lab.git("rev-parse", "HEAD", cwd=wt) == head
    triage(*base, "ready")
    p = launch(
        lab,
        lab.root / "next.json",
        ' "$AGENTIC_GIT_BIN" drafts check --json',
        "--retry-from",
        first,
        "--expect-head",
        head,
    )
    assert p.returncode == 0 and json.loads(p.stdout)["ok"], p.stderr
    call(
        *base, "--rollback", "--expect-plan", planned["plan_id"], reason="state_changed"
    )


def test_many(lab):
    wt = lab.provision("alpha")
    (wt / "nested").mkdir()
    names = ["-option", ":(glob)*", "nested/a\tb\nx", "腳本"]
    drafts = {x: b"draft\0" + x.encode() for x in names}
    for name, data in drafts.items():
        (wt / name).write_bytes(data)
    (wt / names[-1]).chmod(0o755)
    first = lab.root / "receipt.json"
    assert launch(lab, first, "true").returncode == 0
    head = lab.git("rev-parse", "HEAD", cwd=wt)
    base = (lab, first, head)
    for name in names:
        (wt / name).unlink()
    private = private_dir(lab, wt)
    index = (private / "index").read_bytes()
    ino = (private / "index").stat().st_ino
    p = preview(*base)
    assert [e["path"] for e in p["changes"]] == sorted(names)
    assert all(e["layer"] == "worktree" and e["before"] is None for e in p["changes"])
    cmd = ("--apply", "--expect-plan", p["plan_id"])
    external = lab.root / "untouched"
    external.write_bytes(b"outside")
    (wt / names[1]).symlink_to(external)
    call(*base, *cmd)
    (wt / names[1]).unlink()
    (wt / "nested").rmdir()
    call(*base, *cmd, reason="missing_parent")
    (wt / "nested").symlink_to(lab.root)
    call(*base, *cmd)
    assert external.read_bytes() == b"outside"
    (wt / "nested").unlink()
    (wt / "nested").mkdir()
    (wt / names[0]).write_bytes(b"unknown")
    call(*base, *cmd, reason="ambiguous_changes")
    (wt / names[0]).unlink()
    # Unrelated user files and the real staged index must stay intact.
    (wt / "unrelated").write_text("unrelated")
    p = preview(*base)
    result = approved(*base, p)
    verify_backup(lab, wt, first, head, result, index, dict.fromkeys(names))
    assert (private / "index").stat().st_ino == ino
    assert all((wt / name).read_bytes() == data for name, data in drafts.items())
    assert os.access(wt / names[-1], os.X_OK)
    triage(*base, "ready")
    call(*base, "--rollback", "--expect-plan", p["plan_id"], status="rolled_back")
    assert all(not (wt / name).exists() for name in names)
    assert (wt / "unrelated").read_text() == "unrelated"
    assert (private / "index").read_bytes() == index and (
        private / "index"
    ).stat().st_ino == ino


def test_rolling(lab):
    wt, first, head = checkpoint(lab)
    base = (lab, first, head)
    data = b"untracked on retry\0"
    (wt / "late").write_bytes(data)
    second = lab.root / "retry.json"
    r = launch(
        lab, second, "rm late; exit 29", "--retry-from", first, "--expect-head", head
    )
    assert r.returncode == 29 and b"draft_handoff" in r.stderr
    p = preview(*base)
    assert [c["path"] for c in p["changes"]] == ["late"]
    private = private_dir(lab, wt)
    index = (private / "index").read_bytes()
    (record,) = private.glob("agentic-git-retry-*.json")
    saved = record.read_bytes()
    record.write_bytes(saved + b"\n")
    call(*base, "--apply", "--expect-plan", p["plan_id"], reason="plan_changed")
    record.write_text("bad")
    call(
        *base, "--apply", "--expect-plan", p["plan_id"], reason="checkpoint_unverified"
    )
    record.write_bytes(saved)
    (wt / ".gitignore").write_text("/late\n")
    call(*base, "--apply", "--expect-plan", p["plan_id"], reason="ignored_draft")
    (wt / ".gitignore").unlink()
    p = preview(*base)
    applied = approved(*base, p)
    verify_backup(lab, wt, first, head, applied, index, {"late": None})
    assert (wt / "late").read_bytes() == data and record.read_bytes() == saved
    triage(*base, "ready")


def test_index_only(lab):
    wt = lab.provision("alpha")
    items = ["-leading", ":(glob)*", "x\ty\nz", "sample"]
    for name in items:
        (wt / name).write_bytes(b"stage\0" + name.encode())
    lab.git("add", "--all", "--", ":(exclude).agend-managed", cwd=wt)
    for name in items:
        (wt / name).write_bytes(b"work\0" + name.encode())
    first = lab.root / "check.json"
    r = launch(lab, first, "true")
    assert r.returncode == 0, r.stderr
    head = lab.git("rev-parse", "HEAD", cwd=wt)
    base = (lab, first, head)
    lab.git("reset", "-q", "HEAD", "--", ":/", cwd=wt)
    (wt / "unrelated").write_bytes(b"unrelated staged")
    lab.git("add", "unrelated", cwd=wt)
    (wt / "unrelated").write_bytes(b"unrelated draft")
    index = (private_dir(lab, wt) / "index").read_bytes()
    work = fingerprint(wt)
    p = preview(*base)
    assert [c["path"] for c in p["changes"]] == sorted(items)
    assert all(c["layer"] == "index" for c in p["changes"])
    r = approved(*base, p)
    verify_backup(lab, wt, first, head, r, index, {})
    assert work == fingerprint(wt)
    assert lab.git("rev-parse", ":unrelated", cwd=wt) == oid(head, b"unrelated staged")
    for name in items:
        assert lab.git("rev-parse", ":" + name, cwd=wt) == oid(
            head, b"stage\0" + name.encode()
        )
    triage(*base, "ready")


if __name__ == "__main__":
    checks = (
        test_owner,
        test_round_trip,
        test_drift,
        test_disjoint,
        test_many,
        test_rolling,
        test_index_only,
    )
    for fmt in ("sha1", "sha256"):
        for check in checks:
            with TemporaryDirectory(prefix="repair-") as tmp:
                check(Lab(tmp, object_format=fmt))
        print(f"draft repair {fmt} {len(checks)} scenarios OK", flush=True)
