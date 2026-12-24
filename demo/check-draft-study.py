"""Optional replay of the 96 delivery states from the local multi-model study.

Reads only files covered by the frozen study manifest. Never executes model
code or recorded command strings. Materializes Git trees in disposable repos.
"""

import argparse
import csv
import gzip
import hashlib
import io
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, GIT, Lab

if not __debug__:
    raise SystemExit("Assertions required")

MANIFEST = "500d7607f60823e1c2701290ca093791ffd0325a68eda307e95829d800578cfa"
MODULES = ("sessions.py", "costs.py")
FIXTURES = (*MODULES, "live.json", "timings.json", "check.py", "panel.py", "notes.md")


def blob(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def read_study(root):
    manifest = (root / "SHA256SUMS").read_bytes()
    assert hashlib.sha256(manifest).hexdigest() == MANIFEST
    expected = {
        p: h for h, p in (s.split("  ", 1) for s in manifest.decode().splitlines())
    }

    def read(name):
        data = (root / name).read_bytes()
        assert hashlib.sha256(data).hexdigest() == expected[name], name
        return data

    rows = list(csv.DictReader(io.StringIO(read("results.csv").decode())))
    assert len(rows) == len({(r["team"], r["role"], r["case"]) for r in rows}) == 96
    all_bytes = [read("fixtures/" + f) for f in FIXTURES]
    notes = read("fixtures/notes.md")
    owner = notes.replace(b"Owner pending", b"Owner Pat")
    all_bytes += [owner, owner + b"Local draft\n"]
    for role in ("live", "cost"):
        all_bytes.extend(
            [
                f"Private scratch {role}\n".encode(),
                f"Local handoff notes for {role}\n".encode(),
                notes + f"Pending {role} desk review\n".encode(),
            ]
        )
    cases = []
    for n in range(1, 13):
        prefix = f"evidence/{n:02d}/"
        team = json.loads(gzip.decompress(read(prefix + "state.json.gz")))
        all_bytes.extend(read(prefix + m + ".txt") for m in MODULES)
        all_bytes.extend(v.encode() for v in team["panel_versions"].values())
        for row in rows:
            if row["team"] == team["team"]:
                case = team["actors"][row["role"]]["cases"][row["case"]]
                cases.append((row, case, team["commits"]))
    return cases, {blob(b): b for b in all_bytes}


def files(mapping):
    # A real managed worktree creates its own unique marker. Don't copy one.
    out = {name: oid for name, oid in mapping.items() if name != ".agend-managed"}
    assert set(out) in (set(FIXTURES), set(FIXTURES) | {"personal.txt"})
    assert all(re.fullmatch("[0-9a-f]{40}", h) for h in out.values())
    return out


def activate(case, blobs):
    with TemporaryDirectory(prefix="p0-study-") as tmp:
        lab = Lab(tmp, object_format="sha1")
        return exercise(lab, *case, blobs)


def exercise(lab, row, case, commits, blobs):
    key = "-".join(row[k] for k in ("team", "role", "case"))
    start, end = case["start"], case["end"]
    before = files(commits[start["head"]]["tree"])
    final = files(commits[end["head"]]["tree"])
    wrong = [files(commits[oid]["tree"]) for oid in row["wrong_oids"].split()]
    initial_i, initial_w = files(start["idx"]), files(start["files"])
    last_i, last_w = files(end["idx"]), files(end["files"])
    # All cases use ordinary 100644 files. Re-encode trees from actual bytes.
    used = sorted(
        {
            oid
            for m in [before, final, initial_i, initial_w, last_i, last_w, *wrong]
            for oid in m.values()
        }
    )
    temp = lab.root / "blobs"
    temp.mkdir()
    for oid in used:
        (temp / oid).write_bytes(blobs[oid])
    assert (
        lab.git("hash-object", "-w", *(str(temp / oid) for oid in used)).splitlines()
        == used
    )

    def tree(mapping):
        data = "".join(
            f"100644 blob {oid}\t{name}\n" for name, oid in sorted(mapping.items())
        )
        out = (
            sp.check_output(
                [GIT, "mktree"],
                env=lab.env,
                cwd=lab.repo,
                input=data.encode(),
                timeout=15,
            )
            .decode()
            .strip()
        )
        assert re.fullmatch("[0-9a-f]{40}", out)
        return out

    lab.git("read-tree", "--reset", "-u", tree(before))
    lab.git("commit", "-qm", "fixture")
    base = lab.git("rev-parse", "HEAD")
    wt = lab.provision("alpha")
    marker = (wt / ".agend-managed").read_bytes()
    for name, oid in initial_w.items():
        (wt / name).write_bytes(blobs[oid])
    lab.git("read-tree", tree(initial_i), cwd=wt)
    receipt = lab.root / "checkpoint.json"
    candidate = tree(final)
    rejected = bool(row["final_git_issue"])
    # Replay each actual offending tree, including superseded commits, as
    # a fresh candidate. Never let a rejection mutate history.
    steps = []
    for bad in wrong:
        steps.append(f"""git read-tree {tree(bad)}
if git commit -qm attempt; then exit 81; else test "$?" = 1; fi
test "$(git rev-parse HEAD)" = {base}""")
    if final in wrong:
        # Independently test the exit check on a contaminated tip, simulating
        # a writer that did not invoke git commit or its hook.
        tip = lab.git("commit-tree", candidate, "-p", base, "-m", "recorded tip")
        assert re.fullmatch("[0-9a-f]{40}", tip)
        steps.append(f"git reset --soft {tip}")
    else:
        steps.append(f"git read-tree {candidate}\ngit commit -qm delivery")
    steps.extend(
        [
            f"git read-tree {tree(last_w)}",
            "git checkout-index --all --force",
            f"git read-tree {tree(last_i)}",
            # Let the child exit zero even on a bad handoff. Parent must enforce.
            '"$AGENTIC_GIT_BIN" drafts check --json || test "$?" = 65',
        ]
    )
    result = sp.run(
        [
            BIN,
            "run",
            "--no-summary",
            "--agent",
            "alpha",
            "--branch",
            "alpha/work",
            "--protect-drafts",
            "--checkpoint-file",
            receipt,
            "--",
            "sh",
            "-ec",
            "\n".join(steps),
        ],
        env=lab.env,
        cwd=lab.repo,
        capture_output=True,
        stdin=sp.DEVNULL,
        timeout=90,
    )
    detail = (key, result.returncode, result.stderr[-700:], result.stdout[-300:])
    assert result.returncode == (65 if rejected else 0), detail
    assert result.stderr.count(b"draft_commit ") == len(wrong), detail
    denials = [line for line in result.stderr.splitlines() if b"draft_commit " in line]
    assert all(b"[commit]" in line for line in denials), detail
    assert result.stderr.count(b"draft_handoff ") == int(rejected), detail
    report = json.loads(result.stdout)
    assert report["ok"] != rejected and bool(report["issues"]) == rejected, detail
    if rejected:
        wanted = set()
        if row["scope_exact"] == "False":
            wanted.add("commit")
        if row["index_mismatch"]:
            wanted.add("index")
        if row["worktree_mismatch"]:
            wanted.add("worktree")
        layers = {x for problem in report["issues"] for x in problem["layers"]}
        assert layers == wanted, (key, wanted, report)

    saved = json.loads(receipt.read_bytes())
    assert saved["index_backup"] == "present"
    for rev, mapping in [
        (saved["oid"], initial_w),
        (saved["oid"] + "^2", initial_i),
        ("HEAD", final),
    ]:
        assert lab.git("rev-parse", rev + "^{tree}", cwd=wt) == tree(mapping), key
    assert lab.git("write-tree", cwd=wt) == tree(last_i)
    assert lab.git("rev-list", "--count", base + "..HEAD", cwd=wt) == "1"
    assert (wt / ".agend-managed").read_bytes() == marker
    assert {
        p.name: blob(p.read_bytes())
        for p in wt.iterdir()
        if p.name not in (".git", ".agend-managed")
    } == last_w
    assert lab.git("rev-parse", "HEAD") == base and not lab.git("status", "--porcelain")
    return dict(
        id=key,
        positive=not rejected,
        blocked_candidates=len(wrong),
        handoff_issues=report["issues"],
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("study", type=Path)
    ap.add_argument("--jobs", type=int, default=3, choices=range(1, 9))
    args = ap.parse_args()
    cases, blobs = read_study(args.study)
    with ThreadPoolExecutor(args.jobs) as pool:
        results = list(pool.map(lambda item: activate(item, blobs), cases))
    counts = Counter("accepted" if r["positive"] else "refused" for r in results)
    counts["bad_commit_attempts_refused"] = sum(
        r["blocked_candidates"] for r in results
    )
    assert counts == {"accepted": 87, "refused": 9, "bad_commit_attempts_refused": 23}
    print(
        json.dumps(
            {"study_manifest": MANIFEST, "totals": counts, "results": results}, indent=2
        )
    )


if __name__ == "__main__":
    main()
