"""Opt-in at-most-once retries. The only children are local fixture commands."""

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

r = runpy.run_path(str(Path(__file__).with_name("check-draft-repair.py")))
fingerprint = r["fingerprint"]
WORKER = 'printf X >> "$HOME/starts"; "$AGENTIC_GIT_BIN" drafts check --json'
JOB = "owner-p1.01"


def argv(first, head, tree, receipt, *, job=JOB, plan=None, body=WORKER, agent="alpha"):
    args = [
        BIN,
        "run",
        "--agent",
        agent,
        "--branch",
        agent + "/work",
        "--protect-drafts",
        "--retry-from",
        first,
        "--expect-head",
        head,
        "--expect-tree",
        tree,
        "--retry-once",
        job,
        "--checkpoint-file",
        receipt,
        "--no-summary",
    ]
    if plan is not None:
        args.extend(["--after-repair", plan])
    return [*args, "--", "sh", "-ec", body]


def directory(lab, job=JOB):
    return lab.state / "dispatch" / sha256(job.encode()).hexdigest()


def invoke(lab, cmd, *, code=0, reason=None, readonly=False, env=None):
    if readonly:
        before = fingerprint(lab.root)
    p = sp.run(
        cmd,
        cwd=lab.repo,
        env=env or lab.env,
        capture_output=True,
        stdin=sp.DEVNULL,
        timeout=65,
    )
    assert p.returncode == code, (p.returncode, code, p.stdout[:250], p.stderr[:400])
    if reason:
        assert reason.encode() in p.stderr and not p.stdout, (p.stdout, p.stderr[:370])
    if readonly:
        after = fingerprint(lab.root)
        assert after == before, [
            str(k) for k in set(after) | set(before) if before.get(k) != after.get(k)
        ]
    return p


def status(lab, expected, job=JOB, *, reason=None, env=None, code=None):
    if code is None:
        code = 0 if expected == "completed" else 65
    p = invoke(
        lab,
        [BIN, "drafts", "status", "--job", job, "--json"],
        code=code,
        readonly=True,
        env=env,
    )
    assert not p.stderr
    data = json.loads(p.stdout)
    assert data["status"] == expected and data["ok"] == (code == 0), data
    if reason:
        assert data["reason"] == reason, data
    if expected != "unavailable":
        assert data["request"]["job"] == job and len(data["request_sha256"]) == 64
    return data


def digest_command(cmd):
    args = cmd[cmd.index("--") + 1 :]
    return sha256(
        json.dumps(args, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def once(lab, first, head, tree, *, plan=None, job=JOB, body=WORKER):
    next_file = lab.root / (job + ".json")
    cmd = argv(first, head, tree, next_file, plan=plan, job=job, body=body)
    p = invoke(lab, cmd)
    assert (
        next_file.is_file()
        and json.loads(p.stdout) == dict(ok=True, issues=[])
        and not p.stderr
    )
    data = status(lab, "completed", job)
    assert data["started"] is True
    request = data["request"]
    assert (
        request["head"] == head
        and request["tree"] == tree
        and request["after_repair"] == plan
    )
    assert request["argv_sha256"] == digest_command(cmd)
    assert data["child_exit"] == data["exit_code"] == 0 and data["handoff_ok"] is True
    duplicate = lab.root / (job + "-again.json")
    invoke(
        lab,
        argv(first, head, tree, duplicate, plan=plan, job=job),
        code=65,
        reason="dispatch_reserved",
        readonly=True,
    )
    assert not duplicate.exists()
    return data


def test_handoff(lab):
    wt, first, head = r["checkpoint"](lab)
    tree = lab.git("rev-parse", "HEAD^{tree}")
    base = (first, head, tree)
    check = lab.root / "try.json"
    cmd = argv(*base, check)
    status(lab, "unavailable", reason="dispatch_unknown")
    status(lab, "unavailable", job="../bad", reason="invalid_request", code=2)
    for flag in (
        "--agent",
        "--branch",
        "--retry-from",
        "--checkpoint-file",
        "--expect-head",
        "--expect-tree",
        "--retry-once",
        "--protect-drafts",
    ):
        i = cmd.index(flag)
        invoke(
            lab,
            cmd[:i] + cmd[i + (1 if flag == "--protect-drafts" else 2) :],
            code=2,
            readonly=True,
        )
    invoke(
        lab, cmd, env=lab.guarded(wt), code=65, reason="owner_required", readonly=True
    )
    invoke(
        lab,
        argv(first, "1" * len(head), tree, check),
        code=65,
        reason="head_mismatch",
        readonly=True,
    )
    invoke(
        lab,
        argv(first, head, "2" * len(head), check),
        code=65,
        reason="tree_mismatch",
        readonly=True,
    )
    invoke(
        lab,
        argv(*base, check, plan="8" * 64),
        code=65,
        reason="repair_not_latest",
        readonly=True,
    )
    assert not directory(lab).exists() and not check.exists()
    marker = wt / ".agend-managed"
    original = marker.read_bytes()
    marker.unlink()
    invoke(lab, cmd, code=65, reason="invalid_assignment", readonly=True)
    assert not marker.exists()
    marker.write_bytes(original)
    # Child inherits the original Git environment, not the launcher's local-only
    # settings. A sensitive command argument must never enter either record.
    body = (
        """test "${GIT_ALLOW_PROTOCOL-absent}" = absent
test "${GIT_OPTIONAL_LOCKS-absent}" = absent
: "private command 密碼"
"""
        + WORKER
    )
    first_result = once(lab, *base, body=body)
    for path in directory(lab).iterdir():
        assert path.is_file() and path.stat().st_mode & 0o077 == 0
        assert b"private command" not in path.read_bytes()
    assert directory(lab).stat().st_mode & 0o077 == 0
    assert first_result["request"]["argv_sha256"] != digest_command(cmd)
    invoke(
        lab,
        argv(*base, check, body="touch wrong"),
        code=65,
        reason="dispatch_reserved",
        readonly=True,
    )
    status(lab, "unavailable", reason="owner_required", env=lab.guarded(wt))
    assert (lab.root / "starts").read_bytes() == b"X"
    # Different explicitly approved jobs, then ordinary retries, are allowed.
    assert (
        once(lab, *base, job="job-02")["request_sha256"]
        != first_result["request_sha256"]
    )
    assert (lab.root / "starts").read_bytes() == b"XX"
    for n in range(2):
        p = r["launch"](
            lab,
            lab.root / f"ordinary-{n}.json",
            "true",
            "--retry-from",
            first,
            "--expect-head",
            head,
        )
        assert p.returncode == 0, p.stderr
    assert status(lab, "completed") == first_result


def test_repaired(lab):
    wt, first, head = r["both"](lab)
    tree = lab.git("rev-parse", "HEAD^{tree}")
    base = first, head, tree
    new = lab.root / "try.json"
    cmd = argv(*base, new)
    invoke(lab, cmd, code=65, reason="draft_mismatch", readonly=True)
    # The repair did not pin a separate tree. The launch still requires it.
    plan = r["preview"](lab, first, head)
    applied = r["approved"](lab, first, head, plan)
    token = plan["plan_id"]
    invoke(lab, cmd, code=65, reason="repair_approval_required", readonly=True)
    alias = lab.root / "first-copy.json"
    alias.write_bytes(first.read_bytes())
    invoke(
        lab,
        argv(alias, head, tree, new),
        code=65,
        reason="repair_approval_required",
        readonly=True,
    )
    invoke(
        lab,
        argv(*base, new, plan="7" * 64),
        code=65,
        reason="repair_not_latest",
        readonly=True,
    )
    cmd = argv(*base, new, plan=token)
    saved = Path(applied["backup"]["directory"]) / "0.before"
    original = saved.read_bytes()
    saved.write_bytes(original + b"!")
    invoke(lab, cmd, code=65, reason="backup_unverified", readonly=True)
    saved.write_bytes(original)
    sample = wt / "sample"
    before = sample.read_bytes()
    sample.write_bytes(b"new draft\n")
    invoke(lab, cmd, code=65, readonly=True)
    assert not directory(lab).exists() and not new.exists()
    sample.write_bytes(before)
    once(lab, *base, plan=token)
    fresh = "new-job"
    # Old approvals no longer match the rolling receipt after a launch.
    invoke(
        lab,
        argv(*base, new, plan=token, job=fresh),
        code=65,
        reason="repair_changed",
        readonly=True,
    )
    once(lab, *base, job=fresh)
    assert sample.read_bytes() == before and (lab.root / "starts").read_bytes() == b"XX"


def test_status(lab):
    _, first, head = r["checkpoint"](lab)
    tree = lab.git("rev-parse", "HEAD^{tree}")
    base = first, head, tree
    data = once(lab, *base)
    directory_path = directory(lab)
    p = directory_path / "result.json"
    for path in (directory_path / "request.json", p):
        original = path.read_bytes()
        d = json.loads(original)
        d["data"]["job" if path != p else "exit_code"] = "fake" if path != p else 99
        path.write_text(json.dumps(d))
        status(lab, "unavailable", reason="dispatch_unverified")
        invoke(
            lab,
            argv(*base, lab.root / "other.json"),
            code=65,
            reason="dispatch_reserved",
            readonly=True,
        )
        path.write_bytes(original)
        elsewhere = lab.root / "held"
        path.rename(elsewhere)
        path.symlink_to(elsewhere)
        status(lab, "unavailable", reason="dispatch_unverified")
        path.unlink()
        os.mkfifo(path)
        status(lab, "unavailable", reason="dispatch_unverified")
        path.unlink()
        elsewhere.rename(path)
    assert status(lab, "completed") == data
    # Valid signed results are bound to the exact request.
    once(lab, *base, job="another")
    original = p.read_bytes()
    p.write_bytes((directory(lab, "another") / "result.json").read_bytes())
    status(lab, "unavailable", reason="dispatch_unverified")
    p.write_bytes(original)
    assert status(lab, "completed") == data
    p.unlink()
    pending = status(lab, "pending")
    assert pending["started"] is None
    assert (
        pending["child_exit"] is pending["handoff_ok"] is pending["exit_code"] is None
    )
    invoke(
        lab,
        argv(*base, lab.root / "third.json"),
        code=65,
        reason="dispatch_reserved",
        readonly=True,
    )
    assert (lab.root / "starts").read_bytes() == b"XX"


def test_outcomes(lab):
    wt, first, head = r["checkpoint"](lab)
    tree = lab.git("rev-parse", "HEAD^{tree}")
    for name, body, child, code, expected in (
        ("failure", "exit 42", 42, 42, "child_failed"),
        ("exit127", "exit 127", 127, 127, "child_failed"),
        ("signal", "kill -TERM $$", 143, 143, "child_failed"),
        ("missing", "true", None, 127, "spawn_failed"),
        ("damaged", "printf baseline > sample; exit 42", 42, 42, "handoff_failed"),
    ):
        cmd = argv(first, head, tree, lab.root / (name + ".json"), job=name, body=body)
        if child is None:
            cmd = cmd[: cmd.index("--") + 1] + [str(lab.root / "no-such-command")]
        p = invoke(lab, cmd, code=code)
        data = status(lab, expected, name)
        assert data["child_exit"] == child and data["exit_code"] == code
        assert data["started"] is (child is not None)
        assert data["handoff_ok"] == (name != "damaged")
        if name == "damaged":
            assert (
                b"draft_handoff" in p.stderr
                and (wt / "sample").read_bytes() == b"baseline"
            )
        invoke(lab, cmd, code=65, reason="dispatch_reserved", readonly=True)
    r["triage"](lab, first, head, "repair", tree=tree)
    invoke(
        lab,
        argv(first, head, tree, lab.root / "blocked.json", job="new-1"),
        code=65,
        reason="draft_mismatch",
        readonly=True,
    )
    assert not (lab.root / "starts").exists()


def test_zero_damage(lab):
    wt, first, head = r["checkpoint"](lab)
    tree = lab.git("rev-parse", "HEAD^{tree}")
    receipt = lab.root / "second.json"
    p = invoke(
        lab,
        argv(
            first,
            head,
            tree,
            receipt,
            body='printf X >> "$HOME/starts"; printf baseline > sample',
        ),
        code=65,
    )
    assert b"draft_handoff" in p.stderr and (wt / "sample").read_bytes() == b"baseline"
    d = status(lab, "handoff_failed")
    assert (d["child_exit"], d["exit_code"], d["handoff_ok"]) == (0, 65, False)
    invoke(
        lab,
        argv(first, head, tree, lab.root / "again.json"),
        code=65,
        reason="dispatch_reserved",
        readonly=True,
    )
    assert (lab.root / "starts").read_bytes() == b"X"


if __name__ == "__main__":
    checks = (test_handoff, test_repaired, test_status, test_outcomes, test_zero_damage)
    for fmt in ("sha1", "sha256"):
        for check in checks:
            with TemporaryDirectory(prefix="once-") as tmp:
                check(Lab(tmp, object_format=fmt))
        print(f"dispatch {fmt} {len(checks)} scenarios OK", flush=True)
