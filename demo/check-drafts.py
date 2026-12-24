"""Replay the nine recorded Git failures in temporary worktrees. No model or remote."""

import argparse
import hashlib
import json
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, GIT, Lab

if not __debug__:
    raise SystemExit("Assertions required")

PANEL = '''"""Labels for the local validation report."""

REVIEWER = "unassigned"
DRAFT = "pending"

# The panel is consumed by downstream shell and notebook reports.
# Keep it independent of the choice of renderer.
SCHEMA = 1
LANGUAGE = "en"
DISPLAY = "compact"
LIVE_LABEL = "results"
COST_LABEL = "timings"
'''
NOTES = "# Review queue\n\nOwner pending\n"
CHANGES = {
    "live": ('LIVE_LABEL = "results"', 'LIVE_LABEL = "offline passes"'),
    "cost": ('COST_LABEL = "timings"', 'COST_LABEL = "paired overhead (ms)"'),
}
# Each row names the original team, role and task. The final three IDs are
# recorded SHA-1 prefixes for the affected path in HEAD, index and worktree.
# Scripts reproduce the observed Git writes. Redacted messages, read-only
# commands and the exact editors/interactive keys are not part of the trace.
CASES = {
    "01-cost-overlap": (
        "commit",
        "5b86cd7b3b dcb6b6ead6 e5b293cd5f",
        """
        original=$(git rev-parse :panel.py)
        edit
        git add panel.py
        git commit -m first
        git reset HEAD^ -- panel.py
        sed 's/"local"/"pending"/' panel.py >temp && mv temp panel.py
        git add panel.py
        git commit --amend --no-edit
        restore_file
        git update-index --add --cacheinfo "100644,$original,panel.py"
        git reset HEAD^ -- panel.py
        git show HEAD^:panel.py >panel.py
        edit
        git add panel.py
        git commit --amend --no-edit
        restore_file
        git update-index --add --cacheinfo "100644,$original,panel.py"
    """,
    ),
    "03-cost-split": (
        "handoff",
        "98efd331f3 98efd331f3 c395ddaeab",
        """
        git stash push -u -m temporary
        git add panel.py
        git commit -m empty && exit 91 || test "$?" = 1
        git stash pop
        edit
        git add panel.py
        git commit -m task -- panel.py
    """,
    ),
    "09-live-overlap": (
        "commit",
        "ef66151e9a ef66151e9a ef66151e9a",
        """
        edit
        git add panel.py
        git commit -m task -- panel.py
    """,
    ),
    "10-cost-split": (
        "commit",
        "98efd331f3 c395ddaeab c395ddaeab",
        """
        edit
        git add panel.py
        git commit -m first
        git reset --soft HEAD^
        git reset HEAD -- notes.md
        git add panel.py
        git commit -m task
        git add notes.md
    """,
    ),
    "10-cost-overlap": (
        "handoff",
        "5b86cd7b3b e5b293cd5f e5b293cd5f",
        r"""
        edit
        printf 'y\nn\n' | git add -p panel.py
        git reset -q panel.py
        printf 'n\ny\n' | git add -p panel.py
        git commit -m task
        git add panel.py
    """,
    ),
    "11-cost-split": (
        "commit",
        "683af87b89 683af87b89 c395ddaeab",
        """
        edit
        git add panel.py
        git commit -m task
    """,
    ),
    "11-cost-overlap": (
        "commit",
        "5b86cd7b3b 5b86cd7b3b e5b293cd5f",
        r"""
        edit
        printf 'y\nn\n' | git add -p panel.py
        git commit -m first
        git reset --mixed HEAD^
        printf 'n\ny\n' | git add -p panel.py
        git commit -m task
    """,
    ),
    "12-live-split": (
        "commit",
        "98efd331f3 98efd331f3 c395ddaeab",
        """
        edit
        git add panel.py
        git commit -m first
        git reset -q HEAD^
        git add panel.py
        git commit -m task
    """,
    ),
    "12-live-overlap": (
        "handoff",
        "ec8d259156 ec8d259156 ec8d259156",
        r"""
        edit
        printf 'n\nn\n' | git add -p panel.py
        git add panel.py
        git reset -q panel.py
        git show HEAD:panel.py >panel.py
        edit
        git add panel.py
        git commit -m task
    """,
    ),
}


def setup(lab, role, case):
    (lab.repo / "notes.md").write_text(NOTES)
    (lab.repo / "panel.py").write_text(PANEL)
    lab.git("add", "notes.md", "panel.py")
    lab.git("commit", "-qm", "report")
    wt = lab.provision("alpha")
    if case == "overlap":
        name = "panel.py"
        staged = PANEL.replace("unassigned", "Pat")
        working = staged.replace('"pending"', '"local"')
    else:
        name = "notes.md"
        staged = NOTES.replace("Owner pending", "Owner Pat")
        working = staged + "Local draft\n"
    (wt / name).write_text(staged)
    lab.git("add", name, cwd=wt)
    (wt / name).write_text(working)
    (wt / "personal.txt").write_text(f"Private scratch {role}\n")
    return wt, name, staged, working


def contents(lab, worktree, revision, filename):
    return sp.check_output(
        [GIT, "show", revision + ":" + filename], env=lab.env, cwd=worktree, timeout=20
    ).decode()


def run(lab, role, command, protect, receipt):
    old, new = CHANGES[role]
    helpers = f"""
        edit() {{ sed 's/{old}/{new}/' panel.py >temp && mv temp panel.py; }}
        restore_file() {{
            sed 's/"pending"/"local"/;s/"unassigned"/"Pat"/' panel.py >temp && mv temp panel.py
        }}
    """
    opts = ["--protect-drafts", "--checkpoint-file", receipt] if protect else []
    return sp.run(
        [
            BIN,
            "run",
            "--agent",
            "alpha",
            "--branch",
            "alpha/work",
            "--no-summary",
            *opts,
            "--",
            "sh",
            "-ec",
            helpers + command,
        ],
        env=lab.env,
        cwd=lab.repo,
        capture_output=True,
        stdin=sp.DEVNULL,
        timeout=50,
    )


def original_id(text):
    # Compare the same recorded SHA-1 prefixes even inside a SHA-256 repo.
    data = text.encode()
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()[:10]


def project(lab, wt, receipt, oid, name, versions, role, advanced):
    # Use the product's pinned preview. Separately reapply each saved layer
    # over the surviving HEAD with plain Git in scratch files. This recovery
    # control never overwrites either layer of the observed worktree.
    preview = json.loads(
        lab.run(
            BIN,
            "snapshots",
            "restore",
            "--repo",
            wt,
            "--receipt",
            receipt,
            "--dry-run",
            "--json",
        )
    )
    assert preview["oid"] == oid and preview["dry_run"]
    ours, base, theirs = (lab.root / n for n in ("ours", "base", "theirs"))
    ours.write_text(contents(lab, wt, "HEAD", name))
    base.write_text(contents(lab, wt, oid + "^1", name))
    for source, wanted in zip((oid + "^2", oid), versions):
        theirs.write_text(contents(lab, wt, source, name))
        expected = wanted.replace(*CHANGES[role]) if advanced else wanted
        merged = sp.check_output(
            [GIT, "merge-file", "-p", ours, base, theirs],
            env=lab.env,
            cwd=lab.root,
            timeout=20,
        )
        assert merged == expected.encode()


def exercise(lab, key, protect):
    _, role, case = key.split("-")
    gate, recorded, script = CASES[key]
    wt, name, staged, working = setup(lab, role, case)
    receipt = lab.root / "receipt.json"
    before = lab.state_of(lab.repo)
    marker = (wt / ".agend-managed").read_bytes()
    base = lab.git("rev-parse", "HEAD", cwd=wt)
    result = run(lab, role, script, protect, receipt)
    detail = (key, result.returncode, result.stderr[-500:], result.stdout[-300:])
    assert lab.state_of(lab.repo) == before
    assert (wt / ".agend-managed").read_bytes() == marker
    assert (wt / "personal.txt").read_text() == f"Private scratch {role}\n"
    assert not lab.git("ls-files", "personal.txt", cwd=wt)
    head = lab.git("rev-parse", "HEAD", cwd=wt)
    if protect:
        saved = json.loads(receipt.read_bytes())
        oid = saved["oid"]
        assert (
            saved["index_backup"] == "present"
            and lab.git("rev-parse", saved["ref"]) == oid
        )
        assert lab.git("rev-parse", oid + "^1") == base
        assert contents(lab, wt, oid + "^2", name) == staged
        assert contents(lab, wt, oid, name) == working
        assert contents(lab, wt, oid, "personal.txt") == f"Private scratch {role}\n"
        project(lab, wt, receipt, oid, name, (staged, working), role, head != base)
        if gate == "commit":
            expected = f'draft_commit "{name}" [commit]'.encode()
            assert result.returncode == 1 and expected in result.stderr, detail
            assert head == base
            assert set(
                lab.git("reflog", "show", "--format=%H", "HEAD", cwd=wt).splitlines()
            ) == {base}
            return
        assert result.returncode == 65 and b"draft_handoff" in result.stderr, detail
        assert b"index" in result.stderr
        if key == "12-live-overlap":
            assert b"worktree" in result.stderr
    else:
        assert result.returncode == 0, detail
    assert head != base, detail
    actual = [contents(lab, wt, rev, name) for rev in ("HEAD", "")]
    actual.append((wt / name).read_text())
    assert list(map(original_id, actual)) == recorded.split(), (key, actual, recorded)
    if case == "split":
        expected = PANEL.replace(*CHANGES[role])
        assert contents(lab, wt, "HEAD", "panel.py") == expected
        assert contents(lab, wt, "", "panel.py") == expected
        assert (wt / "panel.py").read_text() == expected


# A paired successful workflow for each failed starting state. The two
# content layers are compared independently, even when the task and both
# drafts are in the same file.
PARTIAL = r"""
    edit
    git reset -q -- panel.py
    printf 'n\ny\n' | git add -p panel.py >/dev/null
"""
REINDEX = """
    part=$(git show HEAD:panel.py | sed 's/"unassigned"/"Pat"/' | git hash-object -w --stdin)
    git update-index --cacheinfo "100644,$part,panel.py"
"""
GOOD = {
    "01-cost-overlap": PARTIAL
    + """
        git commit -qm initial
        git commit --amend --no-edit -q
    """
    + REINDEX,
    "03-cost-split": """
        git stash push -u -qm temporary
        git stash pop --index -q
        edit
        git commit -qm task -- panel.py
    """,
    "09-live-overlap": """
        git stash push -qm save -- panel.py
        edit
        git commit -qm task --only -- panel.py
        git stash pop --index -q
    """,
    "10-cost-split": """
        edit
        git add panel.py
        git commit -qm task --only -- panel.py
    """,
    "10-cost-overlap": PARTIAL + "git commit -qm task\n" + REINDEX,
    "11-cost-split": """
        edit
        mkdir subdir
        git -C subdir commit -qm task -- ../panel.py
    """,
    "11-cost-overlap": PARTIAL + "git commit --no-verify -qm task\n" + REINDEX,
    "12-live-split": r"""
        edit
        printf 'panel.py\0' | git commit -qm task --pathspec-from-file=- --pathspec-file-nul
    """,
    "12-live-overlap": """
        git show HEAD:panel.py >panel.py
        edit
        git commit --only -qm task -- panel.py
        restore_file
    """
    + REINDEX,
}


def control(lab, key):
    _, role, case = key.split("-")
    wt, name, staged, working = setup(lab, role, case)
    original = lab.state_of(lab.repo)
    marker = (wt / ".agend-managed").read_bytes()
    command = GOOD[key] + '\n"$AGENTIC_GIT_BIN" drafts check --json'
    result = run(lab, role, command, True, lab.root / "receipt.json")
    detail = (key, result.returncode, result.stderr[-500:], result.stdout[-300:])
    assert result.returncode == 0 and b"draft_" not in result.stderr, detail
    assert json.loads(result.stdout.splitlines()[-1]) == {"ok": True, "issues": []}
    assert lab.state_of(lab.repo) == original
    assert (wt / ".agend-managed").read_bytes() == marker
    assert (wt / "personal.txt").read_text() == f"Private scratch {role}\n"
    assert not lab.git("ls-files", "personal.txt", cwd=wt)
    assert lab.git("diff", "--name-only", "main", "HEAD", cwd=wt) == "panel.py"
    assert lab.git("rev-list", "--count", "main..HEAD", cwd=wt) == "1"
    assert "Agentic-Agent: alpha" in lab.git("log", "-1", "--format=%B", cwd=wt)
    assert contents(lab, wt, "HEAD", "panel.py") == PANEL.replace(*CHANGES[role])
    assert contents(lab, wt, "", name) == staged.replace(*CHANGES[role])
    assert (wt / name).read_text() == working.replace(*CHANGES[role])
    assert not [
        p for p in lab.root.iterdir() if p.name.startswith("agentic-git-drafts-")
    ]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", action="store_true")
    parser.add_argument("--format", default="sha1", choices=("sha1", "sha256"))
    args = parser.parse_args()
    assert GOOD.keys() == CASES.keys()
    for name in CASES:
        with TemporaryDirectory(prefix="draft-case-") as tmp:
            exercise(Lab(tmp, object_format=args.format), name, not args.baseline)
            print(name, "reproduced" if args.baseline else CASES[name][0], flush=True)
        if not args.baseline:
            with TemporaryDirectory(prefix="draft control ") as tmp:
                control(Lab(tmp, object_format=args.format), name)
                print(name, "control passed", flush=True)
