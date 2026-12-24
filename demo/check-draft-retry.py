"""Offline Git checks for handing protected drafts to a second task."""

import json
from pathlib import Path
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, GIT, Lab

if not __debug__:
    raise SystemExit("Assertions required")

STAGED = b"owner staged\n"
WORKING = b"owner working\n"
PRIVATE = b"private\0draft\n"


def setup(lab):
    wt = lab.provision("alpha")
    (wt / "sample").write_bytes(STAGED)
    lab.git("add", "--", "sample", cwd=wt)
    (wt / "sample").write_bytes(WORKING)
    (wt / "notes").write_bytes(PRIVATE)
    return wt


def launch(lab, receipt, body, *options):
    args = [
        BIN,
        "run",
        "--agent",
        "alpha",
        "--branch",
        "alpha/work",
        "--protect-drafts",
        "--no-summary",
        *options,
        "--checkpoint-file",
        receipt,
        "--",
        "sh",
        "-ec",
        body,
    ]
    return sp.run(
        args,
        cwd=lab.repo,
        env=lab.env,
        capture_output=True,
        stdin=sp.DEVNULL,
        timeout=60,
    )


def blob(lab, wt, spec):
    return sp.check_output([GIT, "show", spec], cwd=wt, env=lab.env, timeout=20)


def check_receipt(lab, wt, record, parent):
    ref, oid = record["ref"], record["oid"]
    assert record["repo"] == str(wt) and record["who"] == "alpha"
    assert record["op"] == "checkpoint" and record["index_backup"] == "present"
    assert lab.git("rev-parse", ref) == oid
    assert lab.git("rev-parse", oid + "^1") == parent
    assert lab.saved_sample(oid + "^2") == STAGED
    assert lab.saved_sample(oid) == WORKING
    assert blob(lab, wt, oid + ":notes") == PRIVATE


def reject_retry(lab, wt, first, expected_head):
    retry = lab.root / "refused.json"
    index = Path(lab.git("rev-parse", "--absolute-git-dir", cwd=wt)) / "index"

    def state():
        return (
            first.read_bytes(),
            lab.state_of(lab.repo),
            lab.git("for-each-ref", "--format=%(refname) %(objectname)"),
            lab.git("symbolic-ref", "HEAD", cwd=wt),
            index.read_bytes(),
            {f.name: f.read_bytes() for f in wt.iterdir() if f.is_file()},
        )

    before = state()
    p = launch(
        lab,
        retry,
        'echo started >"$HOME/started"',
        "--retry-from",
        first,
        "--expect-head",
        expected_head,
    )
    assert p.returncode == 65 and b"draft_retry" in p.stderr, (p.returncode, p.stderr)
    assert not (lab.root / "started").exists() and not retry.exists()
    assert state() == before


def lost_draft(lab, loss):
    wt = setup(lab)
    approved = lab.git("rev-parse", "HEAD", cwd=wt)
    first = lab.root / "first.json"
    damage = {
        "index": "git reset -q HEAD -- sample",
        "sample": "rm sample",
        "notes": "rm notes",
    }
    p = launch(lab, first, damage[loss])
    assert p.returncode == 65 and b"draft_handoff" in p.stderr, (
        loss,
        p.returncode,
        p.stderr,
    )
    assert lab.git("rev-parse", "HEAD", cwd=wt) == approved
    expected = blob(lab, wt, "HEAD:sample") if loss == "index" else STAGED
    assert blob(lab, wt, ":sample") == expected
    for name, data in (("sample", WORKING), ("notes", PRIVATE)):
        path = wt / name
        if name == loss:
            assert not path.exists()
        else:
            assert path.read_bytes() == data
    check_receipt(lab, wt, json.loads(first.read_bytes()), approved)
    reject_retry(lab, wt, first, approved)


def handoff(lab):
    original = lab.state_of(lab.repo)
    wt = setup(lab)
    base = original[0]
    status = lab.git("status", "--porcelain", cwd=wt)
    assert {"MM sample", "?? notes"} <= set(status.splitlines())
    first, second = lab.root / "first.json", lab.root / "second.json"

    def deliver(receipt, parent, body, expected, *options):
        command = body + '\n"$AGENTIC_GIT_BIN" drafts check --json'
        p = launch(lab, receipt, command, *options)
        assert p.returncode == 0, (p.returncode, p.stderr)
        assert json.loads(p.stdout) == {"ok": True, "issues": []}
        assert lab.git("branch", "--show-current", cwd=wt) == "alpha/work"
        head = lab.git("rev-parse", "HEAD", cwd=wt)
        assert lab.git("show", "-s", "--format=%P", head) == parent
        assert lab.git("diff", "--name-only", parent, head) == "task"
        assert blob(lab, wt, head + ":task") == expected
        assert (wt / "task").read_bytes() == expected
        assert lab.git("status", "--porcelain", cwd=wt) == status
        assert blob(lab, wt, ":sample") == STAGED
        assert (wt / "sample").read_bytes() == WORKING
        assert (wt / "notes").read_bytes() == PRIVATE
        assert lab.state_of(lab.repo) == original
        assert lab.git("branch", "--show-current") == "main"
        assert not lab.git("status", "--porcelain")
        return head

    approved = deliver(
        first,
        base,
        "echo first >task\ngit add -- task\ngit commit --only -qm first -- task",
        b"first\n",
    )
    original_bytes = first.read_bytes()
    old = json.loads(original_bytes)
    check_receipt(lab, wt, old, base)

    # The previous HEAD is a real, full-length commit ID. Only the ID is wrong.
    reject_retry(lab, wt, first, base)

    # Approve the first task's full commit ID independently of its launch checkpoint.
    deliver(
        second,
        approved,
        "echo second >>task\ngit commit --only -qm second -- task",
        b"first\nsecond\n",
        "--retry-from",
        first,
        "--expect-head",
        approved,
    )
    assert first.read_bytes() == original_bytes
    check_receipt(lab, wt, old, base)
    new = json.loads(second.read_bytes())
    check_receipt(lab, wt, new, approved)
    assert old["ref"] != new["ref"] and old["oid"] != new["oid"]
    assert lab.refs() == {old["ref"], new["ref"]}
    assert blob(lab, wt, new["oid"] + ":task") == b"first\n"


def retry_lineage(lab):
    # Start without owner edits so draft loss cannot explain the rejection.
    original = lab.state_of(lab.repo)
    wt = lab.provision("alpha")
    first, retry = lab.root / "first.json", lab.root / "retry.json"
    p = launch(
        lab, first, "printf approved >sample\ngit commit --only -qm first -- sample"
    )
    assert p.returncode == 0, (p.returncode, p.stderr)
    approved, *layers = lab.state_of(wt)
    assert lab.git("show", "-s", "--format=%P", approved) == original[0]
    assert lab.saved_sample(approved) == b"approved"
    assert not lab.git("status", "--porcelain", "--", "sample", cwd=wt)
    saved = first.read_bytes()

    # Move only HEAD in this disposable Lab. The child deliberately exits
    # successfully, so the parent must independently enforce the approved tip.
    p = launch(
        lab,
        retry,
        r"""
        git rev-parse HEAD >"$HOME/started"
        git reset -q --soft HEAD^
        if "$AGENTIC_GIT_BIN" drafts check --json; then
            exit 80
        else
            test "$?" = 65
        fi
        echo checked >>"$HOME/started"
        exit 0
        """,
        "--retry-from",
        first,
        "--expect-head",
        approved,
    )
    marker = lab.root / "started"
    assert marker.exists(), (p.returncode, p.stderr)
    assert marker.read_text().splitlines() == [approved, "checked"], (
        p.stdout,
        p.stderr,
    )
    report = json.loads(p.stdout)
    assert report["ok"] is False, report
    assert isinstance(report["error"], str) and report["error"].strip(), report
    assert p.returncode == 65 and b"draft_handoff" in p.stderr, (p.returncode, p.stderr)
    assert lab.state_of(wt) == (original[0], *layers)
    assert first.read_bytes() == saved
    assert (
        lab.git("rev-parse", json.loads(retry.read_bytes())["oid"] + "^1") == approved
    )
    assert lab.state_of(lab.repo) == original


def retry_wrong_owner(lab):
    head = lab.git("rev-parse", "HEAD")

    def checkpoint(who):
        # Keep both the commit and drafts identical to isolate ownership.
        wt = lab.provision(who)
        (wt / "sample").write_bytes(STAGED)
        lab.git("add", "--", "sample", cwd=wt)
        (wt / "sample").write_bytes(WORKING)
        receipt = lab.root / (who + ".json")
        lab.run(
            BIN,
            "run",
            "--agent",
            who,
            "--branch",
            who + "/work",
            "--protect-drafts",
            "--no-summary",
            "--checkpoint-file",
            receipt,
            "--",
            "true",
        )
        record = json.loads(receipt.read_bytes())
        assert record["who"] == who and record["repo"] == str(wt)
        assert record["op"] == "checkpoint" and record["index_backup"] == "present"
        assert lab.git("rev-parse", record["ref"]) == record["oid"]
        assert lab.git("rev-parse", record["oid"] + "^1") == head
        assert lab.saved_sample(record["oid"] + "^2") == STAGED
        assert lab.saved_sample(record["oid"]) == WORKING
        return wt, receipt, record

    alpha, first, own = checkpoint("alpha")
    beta, other, peer = checkpoint("beta")
    assert alpha != beta

    def state():
        return (
            lab.state_of(alpha),
            lab.state_of(beta),
            first.read_bytes(),
            other.read_bytes(),
        )

    before = state()
    reject_retry(lab, alpha, other, head)
    assert state() == before
    for key in ("repo", "who"):
        forged = lab.root / (key + ".json")
        forged.write_text(json.dumps({**own, key: peer[key]}))
        reject_retry(lab, alpha, forged, head)
        assert state() == before

    p = launch(
        lab,
        lab.root / "retry.json",
        "echo accepted",
        "--retry-from",
        first,
        "--expect-head",
        head,
    )
    assert p.returncode == 0 and p.stdout == b"accepted\n", (p.returncode, p.stderr)
    assert state() == before


def retry_late_drafts(lab):
    wt = setup(lab)
    before = lab.state_of(wt)
    approved = before[0]
    first, retry = lab.root / "first.json", lab.root / "retry.json"
    p = launch(lab, first, "true")
    assert p.returncode == 0, (p.returncode, p.stderr)
    saved = first.read_bytes()
    old = json.loads(saved)
    assert not lab.git("ls-tree", "--name-only", old["oid"], "--", "late")

    # Only the retry checkpoint can protect this new, untracked file.
    late = wt / "late"
    content = b"late\0draft\n"
    late.write_bytes(content)
    assert lab.git("status", "--porcelain", "--", "late", cwd=wt) == "?? late"
    p = launch(
        lab,
        retry,
        "rm late\necho removed\nexit 0",
        "--retry-from",
        first,
        "--expect-head",
        approved,
    )
    assert p.stdout == b"removed\n" and not late.exists(), (p.stdout, p.stderr)
    assert p.returncode == 65 and b"draft_handoff" in p.stderr, (p.returncode, p.stderr)
    assert first.read_bytes() == saved
    new = json.loads(retry.read_bytes())
    check_receipt(lab, wt, old, approved)
    check_receipt(lab, wt, new, approved)
    assert old["ref"] != new["ref"] and lab.refs() == {old["ref"], new["ref"]}
    assert blob(lab, wt, new["oid"] + ":late") == content
    assert lab.state_of(wt) == before and (wt / "notes").read_bytes() == PRIVATE


def repeat_retry(lab):
    retry_late_drafts(lab)
    first, second = lab.root / "first.json", lab.root / "retry.json"
    record = json.loads(second.read_bytes())
    wt = Path(record["repo"])
    assert lab.root in wt.parents
    head = lab.git("rev-parse", "HEAD", cwd=wt)
    state = lab.state_of(wt)
    earlier = first.read_bytes(), second.read_bytes()
    # Even a fresh launch on the broken state cannot advance the original
    # sequence. Restoring the missing draft is an explicit owner action.
    unpinned = launch(lab, lab.root / "plain.json", "true")
    assert unpinned.returncode == 0
    reject_retry(lab, wt, first, head)
    assert lab.state_of(wt) == state
    assert not (wt / "late").exists()
    with (wt / "late").open("xb") as out:
        out.write(blob(lab, wt, record["oid"] + ":late"))
    for label in ("third", "fourth"):
        p = launch(
            lab,
            lab.root / (label + ".json"),
            "echo continued",
            "--retry-from",
            first,
            "--expect-head",
            head,
        )
        assert p.returncode == 0 and p.stdout == b"continued\n", p.stderr
        assert (wt / "late").read_bytes() == b"late\0draft\n"
    assert earlier == (first.read_bytes(), second.read_bytes())


def retry_ignored_draft(lab):
    wt = setup(lab)
    base = lab.git("rev-parse", "HEAD", cwd=wt)
    first, second = lab.root / "first.json", lab.root / "second.json"
    p = launch(lab, first, "true")
    assert p.returncode == 0, (p.returncode, p.stderr)
    original = first.read_bytes()

    # The new draft survives on disk but Git will omit it from the next capture.
    late = wt / "late"
    content = b"late\0draft\n"
    late.write_bytes(content)
    assert lab.git("status", "--porcelain", "--", "late", cwd=wt) == "?? late"
    p = launch(
        lab,
        second,
        """
        echo /late >.gitignore
        git add -- .gitignore
        git commit --only -qm ignore -- .gitignore
        """,
        "--retry-from",
        first,
        "--expect-head",
        base,
    )
    assert p.returncode == 0, (p.returncode, p.stderr)
    head = lab.git("rev-parse", "HEAD", cwd=wt)
    assert lab.git("show", "-s", "--format=%P", head) == base
    assert lab.git("diff", "--name-only", base, head) == ".gitignore"
    assert lab.git("check-ignore", "--", "late", cwd=wt) == "late"
    saved = second.read_bytes()
    old, new = json.loads(original), json.loads(saved)
    check_receipt(lab, wt, old, base)
    check_receipt(lab, wt, new, base)
    assert not lab.git("ls-tree", "--name-only", old["oid"], "--", "late")
    assert blob(lab, wt, new["oid"] + ":late") == late.read_bytes() == content

    reject_retry(lab, wt, first, head)
    assert first.read_bytes() == original and second.read_bytes() == saved
    assert late.read_bytes() == content


def retry_ignore_control(lab):
    wt = setup(lab)
    before = lab.state_of(wt)
    head = before[0]
    first, retry = lab.root / "first.json", lab.root / "retry.json"
    rules = b"/sample\n/cache\n/notes\n!/notes\n"
    (wt / ".gitignore").write_bytes(rules)
    (wt / "cache").write_bytes(b"ignored")
    assert lab.git("check-ignore", "--no-index", "--", "sample", cwd=wt) == "sample"
    status = lab.git(
        "status", "--porcelain", "--ignored", "--", "cache", "notes", cwd=wt
    )
    assert set(status.splitlines()) == {"!! cache", "?? notes"}

    for receipt, options in (
        (first, ()),
        (retry, ("--retry-from", first, "--expect-head", head)),
    ):
        p = launch(lab, receipt, "echo accepted", *options)
        assert p.returncode == 0 and p.stdout == b"accepted\n", (p.returncode, p.stderr)
        record = json.loads(receipt.read_bytes())
        check_receipt(lab, wt, record, head)
        assert blob(lab, wt, record["oid"] + ":.gitignore") == rules
        assert (wt / ".gitignore").read_bytes() == rules
        assert not lab.git("ls-tree", "--name-only", record["oid"], "--", "cache")
        assert lab.state_of(wt) == before and (wt / "notes").read_bytes() == PRIVATE
        assert (wt / "cache").read_bytes() == b"ignored"


def retry_missing_source(lab):
    wt = setup(lab)
    head = lab.git("rev-parse", "HEAD", cwd=wt)
    first, fresh = lab.root / "first.json", lab.root / "fresh.json"

    def checkpoint(receipt):
        p = launch(lab, receipt, "true")
        assert p.returncode == 0, (p.returncode, p.stderr)
        record = json.loads(receipt.read_bytes())
        check_receipt(lab, wt, record, head)
        return record

    old = checkpoint(first)
    (wt / "later").write_bytes(b"new draft")
    new = checkpoint(fresh)
    saved = fresh.read_bytes()
    assert old["ref"] != new["ref"] and old["oid"] != new["oid"]

    # A second valid checkpoint cannot replace a moved or deleted source.
    lab.git("update-ref", old["ref"], new["oid"], old["oid"])
    reject_retry(lab, wt, first, head)
    lab.git("update-ref", "-d", old["ref"], new["oid"])
    reject_retry(lab, wt, first, head)
    assert fresh.read_bytes() == saved and lab.refs() == {new["ref"]}


if __name__ == "__main__":
    for fmt in ("sha1", "sha256"):
        with TemporaryDirectory(prefix="draft retry ") as tmp:
            handoff(Lab(tmp, object_format=fmt))
        with TemporaryDirectory(prefix="retry lineage ") as tmp:
            retry_lineage(Lab(tmp, object_format=fmt))
        with TemporaryDirectory(prefix="retry owner ") as tmp:
            retry_wrong_owner(Lab(tmp, object_format=fmt))
        with TemporaryDirectory(prefix="retry late drafts ") as tmp:
            repeat_retry(Lab(tmp, object_format=fmt))
        with TemporaryDirectory(prefix="retry ignored draft ") as tmp:
            retry_ignored_draft(Lab(tmp, object_format=fmt))
        with TemporaryDirectory(prefix="retry ignore control ") as tmp:
            retry_ignore_control(Lab(tmp, object_format=fmt))
        with TemporaryDirectory(prefix="retry missing source ") as tmp:
            retry_missing_source(Lab(tmp, object_format=fmt))
        for loss in ("index", "sample", "notes"):
            with TemporaryDirectory(prefix="draft loss ") as tmp:
                lost_draft(Lab(tmp, object_format=fmt), loss)
        print(fmt, "protected handoff and retry refusals OK", flush=True)
