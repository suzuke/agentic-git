"""Additional real Git controls outside the study fixtures."""

import json
from pathlib import Path
import subprocess as sp
from tempfile import TemporaryDirectory

from reliability import BIN, GIT, Lab

if not __debug__:
    raise SystemExit("Assertions required")


def invoke(lab, body, code=0, *, protected=True, env=None, agent="alpha", receipt=None):
    args = [BIN, "run", "--no-summary", "--agent", agent, "--branch", agent + "/work"]
    if protected:
        args.append("--protect-drafts")
    if receipt is not None:
        args.extend(["--checkpoint-file", receipt])
    p = sp.run(
        [*args, "--", "sh", "-ec", body],
        cwd=lab.repo,
        env=env or lab.env,
        capture_output=True,
        stdin=sp.DEVNULL,
        timeout=60,
    )
    assert p.returncode == code, (body, p.returncode, p.stderr[-500:], p.stdout[-300:])
    return p


def clean(lab):
    # A fresh session with no existing work. Author new content, reuse it,
    # amend, dry-run, delete and rename normally, then leave a local draft.
    original = lab.state_of(lab.repo)
    p = invoke(
        lab,
        r"""
        printf first >sample
        git commit -qam first
        git commit --amend --no-edit -q
        git mv sample renamed
        printf local >feature
        git add feature
        git commit --dry-run -m change >/dev/null
        git commit -qm change
        git rm -q renamed
        git commit -qm delete
        printf private >private.txt
        "$AGENTIC_GIT_BIN" drafts check --json
    """,
    )
    assert json.loads(p.stdout) == {"ok": True, "issues": []}
    assert not p.stderr and lab.state_of(lab.repo) == original
    assert len(lab.refs()) == 1
    # A following plain run is not protected, even with stale variables.
    p = invoke(
        lab,
        r"""
        test -z "$AGENTIC_GIT_PROTECT_DRAFTS"
        git add private.txt
        git commit -qm ordinary
    """,
        protected=False,
        env=dict(lab.env, AGENTIC_GIT_PROTECT_DRAFTS="1"),
    )
    assert not p.stderr and len(lab.refs()) == 1


def varied(lab):
    repo = lab.repo
    for name in (
        "deleted",
        "index-delete",
        "original",
        "binary",
        "mode",
        "omit",
        "rename",
    ):
        (repo / name).write_text("base\n")
    (repo / ".gitignore").write_text("ignored\n")
    lab.git("add", "-A")
    lab.git("commit", "-qm", "more files")
    wt = lab.provision("alpha")
    (wt / "deleted").unlink()
    lab.git("rm", "-q", "index-delete", cwd=wt)
    lab.git("mv", "rename", "renamed", cwd=wt)
    (wt / "added").write_text("new\n")
    (wt / "added-then-missing").write_text("present in index only\n")
    (wt / "mode").chmod(0o755)
    (wt / "binary").write_bytes(b"\0staged")
    (wt / "omit").write_text("staged only\n")
    lab.git("add", "added", "added-then-missing", "binary", "mode", "omit", cwd=wt)
    (wt / "added-then-missing").unlink()
    (wt / "omit").write_text("base\n")
    (wt / "binary").write_bytes(b"\0unstaged")
    (wt / "ignored").write_text("preexisting ignored\n")
    (wt / "symbolic").symlink_to("original")
    for name in ("line\nbreak", ":(glob)*", "-f", "space and tab\t", "草稿"):
        (wt / name).write_text("scratch")
    before = lab.git("ls-files", "-s", cwd=wt)
    p = invoke(
        lab,
        r"""
        git status --short >/dev/null
        git diff --cached >/dev/null
        git diff >/dev/null
        printf task >sample
        git commit --only -qm task -- sample
        printf ignored >ignored
        "$AGENTIC_GIT_BIN" drafts check --json
    """,
    )
    assert json.loads(p.stdout) == {"ok": True, "issues": []}
    assert b"draft_" not in p.stderr

    def without_sample(s):
        return [x for x in s.splitlines() if not x.endswith("\tsample")]

    assert without_sample(before) == without_sample(lab.git("ls-files", "-s", cwd=wt))
    assert lab.git("diff", "--name-only", "main", "HEAD", cwd=wt) == "sample"
    assert (wt / "binary").read_bytes() == b"\0unstaged"
    assert not (wt / "added-then-missing").exists()


def candidate(lab):
    wt = lab.provision("alpha")
    (wt / "sample").write_bytes(b"draft\0binary")
    (wt / "new draft").write_text("untracked")
    base = lab.git("rev-parse", "HEAD", cwd=wt)
    p = invoke(
        lab,
        r"""
        refuse() {
            if "$@"; then exit 80; else test "$?" = 1; fi
        }
        refuse git commit -qam all
        refuse git commit --only --no-verify -qm only -- sample
        refuse git -c core.hooksPath=/dev/null commit -qm override -- sample
        refuse git commit --include -qm include -- sample
        git add "new draft"
        refuse git commit -qm untracked
        git reset -q -- "new draft"
        "$AGENTIC_GIT_BIN" drafts check --json
    """,
    )
    assert p.stderr.count(b"draft_commit ") == 5 and p.stderr.count(b"[commit]") == 5, (
        p.stderr
    )
    assert json.loads(p.stdout)["ok"]
    assert set(lab.git("reflog", "--format=%H", cwd=wt).splitlines()) == {base}
    assert not lab.git("diff", "--cached", "--name-only", cwd=wt)


def partial_work(lab):
    (lab.repo / "sample").write_text("a\nb\nc\nd\n")
    lab.git("commit", "-qam", "text")
    wt = lab.provision("alpha")
    (wt / "sample").write_text("a\nowner\nc\nd\n")
    p = invoke(
        lab,
        r"""
        printf 'a\nowner\nnew task\nd\n' >sample
        "$AGENTIC_GIT_BIN" drafts check --json
        git add sample
        if "$AGENTIC_GIT_BIN" drafts check --json; then exit 85; else test "$?" = 65; fi
        git reset -q -- sample
    """,
    )
    ok, bad = map(json.loads, p.stdout.splitlines())
    assert ok["ok"] and bad["issues"] == [{"path": "sample", "layers": ["index"]}]
    assert (wt / "sample").read_text() == "a\nowner\nnew task\nd\n"


def only_writes(lab):
    wt = lab.provision("alpha")
    original = lab.state_of(lab.repo)
    (wt / "sample").write_text("staged\n")
    lab.git("add", "sample", cwd=wt)
    (wt / "sample").write_text("working\n")
    (wt / "line\nbreak").write_bytes(b"\0scratch")
    index = lab.git("ls-files", "-s", cwd=wt)
    # Preserve child stdout. A child that exits successfully but loses
    # original data is still rejected, even when it never calls Git.
    p = invoke(lab, "printf 'child only'; printf over >sample; rm 'line\nbreak'", 65)
    assert (
        p.stdout == b"child only"
        and b"draft_handoff" in p.stderr
        and b"(+1)" in p.stderr
    )
    assert p.stderr.count(b"\n") == 2 and b"\x1b" not in p.stderr
    (saved,) = lab.refs()
    assert lab.run(GIT, "show", saved + "^2:sample") == "staged"
    assert lab.run(GIT, "show", saved + ":sample") == "working"
    assert (
        lab.git("ls-files", "-s", cwd=wt) == index
        and (wt / "sample").read_text() == "over"
    )
    assert lab.state_of(lab.repo) == original
    p = invoke(lab, "printf changed >sample; exit 29", 29)
    assert b"draft_handoff" in p.stderr


def guard_state(lab):
    wt = lab.provision("alpha")
    peer = lab.provision("beta")
    (peer / "sample").write_text("peer")
    peer_before = lab.state_of(peer)
    (wt / "sample").write_text("owner")
    index_file = Path(lab.git("rev-parse", "--absolute-git-dir", cwd=wt)) / "index"
    index_before = index_file.read_bytes()
    p = invoke(
        lab,
        r"""
        if (cd "$AGENTIC_GIT_HOME/worktrees/beta/beta/work" && "$AGENTIC_GIT_BIN" drafts check --json); then exit 81; fi
        mkdir child
        cd child
        "$AGENTIC_GIT_BIN" drafts check --json
    """,
    )
    rows = [json.loads(line) for line in p.stdout.splitlines()]
    assert [r["ok"] for r in rows] == [False, True] and "error" in rows[0]
    assert index_before == index_file.read_bytes() and peer_before == lab.state_of(peer)
    p = invoke(
        lab,
        r"""
        "$AGENTIC_GIT_REAL_GIT" update-ref "$AGENTIC_GIT_CHECKPOINT_REF" HEAD
        if git commit -qam accidental; then exit 80; fi
        "$AGENTIC_GIT_BIN" drafts check --json || test "$?" = 65
    """,
        65,
    )
    assert (
        not json.loads(p.stdout)["ok"]
        and b"draft_commit" in p.stderr
        and b"draft_handoff" in p.stderr
    )
    assert lab.git("rev-parse", "HEAD", cwd=wt) == lab.git("rev-parse", "main")
    assert lab.state_of(peer) == peer_before


def preflight(lab):
    p = invoke(lab, "echo started", 1, env=dict(lab.env, AGENTIC_GIT_SNAPSHOTS="0"))
    assert not p.stdout and not lab.refs()
    wt = lab.provision("alpha")
    (wt / "pending").write_text("pending")
    lab.git("add", "-N", "pending", cwd=wt)
    prior = lab.state_of(wt)
    p = invoke(lab, "echo started", 1)
    assert not p.stdout and b"agent not started" in p.stderr
    assert not lab.refs() and prior == lab.state_of(wt)


def neighboring_lines(lab):
    # Git coalesces neighboring changes into one hunk. Each pair contains
    # a user edit and a legitimate task edit. Try the unsafe version first.
    original = "a\nb\nc\nd\ne\n"
    scenarios = [
        ("b", "B", "c", "C"),
        ("b", "i\nb", "b", "B"),
        ("b", "b\ni", "b", "B"),
        ("b\n", "", "c", "C"),
        ("b", "B", "b\n", "b\ni\n"),
        ("b", "b\ni", "d", "d\nj"),
        ("b", "b\ni\nj", "b", "B"),
        ("e\n", "e\nuser\n", "e", "E"),
        ("b", "B", "e\n", "e"),
    ]
    for n in range(len(scenarios)):
        (lab.repo / f"file-{n}").write_text(original)
    lab.git("add", "-A")
    lab.git("commit", "-qm", "text")
    wt = lab.provision("alpha")
    repo = lab.root / "edits"
    repo.mkdir()
    for n, (a, b, c, d) in enumerate(scenarios):
        name = f"file-{n}"
        (wt / name).write_text(original.replace(a, b))
        (repo / f"{name}.clean").write_text(original.replace(c, d))
        if n == 4:
            mixed = original.replace("b\n", "B\ni\n")
        elif n == 7:
            mixed = original.replace("e\n", "E\nuser\n")
        else:
            mixed = original.replace(a, b).replace(c, d)
        (repo / f"{name}.mixed").write_text(mixed)
    p = invoke(
        lab,
        r"""
        for f in file-*; do
            cp "$HOME/edits/$f.mixed" "$f"
            if git commit --only -qm mixed -- "$f"; then exit 81; fi
            oid=$(git hash-object -w "$HOME/edits/$f.clean")
            git update-index --cacheinfo "100644,$oid,$f"
            git commit -qm safe
        done
        "$AGENTIC_GIT_BIN" drafts check --json
    """,
    )
    assert p.stderr.count(b"draft_commit ") == len(scenarios), p.stderr
    assert p.stderr.count(b"[commit]") == len(scenarios)
    assert json.loads(p.stdout)["ok"]
    assert lab.git("rev-list", "--count", "main..HEAD", cwd=wt) == str(len(scenarios))
    for n in range(len(scenarios)):
        name = f"file-{n}"
        clean_oid = lab.git("hash-object", str(repo / f"{name}.clean"))
        assert lab.git("rev-parse", f"HEAD:{name}", cwd=wt) == clean_oid
        assert lab.git("rev-parse", f":{name}", cwd=wt) == clean_oid
        assert (wt / name).read_bytes() == (repo / f"{name}.mixed").read_bytes()


def restart(lab):
    # A second launch uses the current state. Passing that check alone
    # cannot prove that the first task left the user's drafts intact.
    wt = lab.provision("alpha")
    (wt / "sample").write_text("staged\n")
    lab.git("add", "sample", cwd=wt)
    (wt / "sample").write_text("draft\n")
    first = lab.root / "first.json"
    p = invoke(
        lab,
        "git reset -q HEAD -- sample; printf baseline >sample",
        65,
        receipt=first,
    )
    assert b"draft_handoff" in p.stderr
    original = first.read_bytes()
    saved = json.loads(original)
    before = lab.state_of(wt)
    second = lab.root / "second.json"
    p = invoke(
        lab,
        r"""
        "$AGENTIC_GIT_BIN" drafts check --json
        AGENTIC_GIT_CHECKPOINT_REF=$FIRST_REF AGENTIC_GIT_CHECKPOINT_OID=$FIRST_OID \
            "$AGENTIC_GIT_BIN" drafts check --json && exit 80 || test "$?" = 65
    """,
        env=dict(lab.env, FIRST_REF=saved["ref"], FIRST_OID=saved["oid"]),
        receipt=second,
    )
    new, old = [json.loads(line) for line in p.stdout.splitlines()]
    assert new == {"ok": True, "issues": []}
    assert old["ok"] is False and len(old["issues"]) == 1
    assert old["issues"][0]["layers"] == ["index", "worktree"]
    assert before == lab.state_of(wt)
    assert json.loads(second.read_bytes())["oid"] != saved["oid"]
    assert first.read_bytes() == original
    assert lab.git("rev-parse", saved["ref"]) == saved["oid"]
    assert lab.saved_sample(saved["oid"] + "^2") == b"staged\n"
    assert lab.saved_sample(saved["oid"]) == b"draft\n"


def parallel(lab):
    # Same source repo, same filename, different drafts and agents. Force
    # both checkpoints to exist before either child works.
    from concurrent.futures import ThreadPoolExecutor

    work = {}
    for who in ("alpha", "beta"):
        wt = work[who] = lab.provision(who)
        (wt / "sample").write_text(f"{who} index\n")
        lab.git("add", "sample", cwd=wt)
        (wt / "sample").write_text(f"{who} work\n")
    original = lab.state_of(lab.repo)
    before = {who: lab.state_of(wt) for who, wt in work.items()}
    start = r"""
        printf '%s\n%s\n' "$AGENTIC_GIT_CHECKPOINT_REF" "$AGENTIC_GIT_CHECKPOINT_OID" >"$HOME/$AGENTIC_GIT_AGENT.tmp"
        mv "$HOME/$AGENTIC_GIT_AGENT.tmp" "$HOME/$AGENTIC_GIT_AGENT.ready"
        until test -f "$HOME/alpha.ready" && test -f "$HOME/beta.ready"; do sleep 0.05; done
    """
    left = (
        start
        + r"""
        # Reusing another worktree's receipt must never validate this one.
        AGENTIC_GIT_CHECKPOINT_REF=$(head -1 "$HOME/beta.ready") \
        AGENTIC_GIT_CHECKPOINT_OID=$(tail -1 "$HOME/beta.ready") \
            "$AGENTIC_GIT_BIN" drafts check --json && exit 80 || test "$?" = 65
        if git commit -qm mixed; then exit 81; else test "$?" = 1; fi
        printf lost >sample
    """
    )
    right = (
        start
        + r"""
        printf task >task
        git add task
        git commit -qm own -- task
        "$AGENTIC_GIT_BIN" drafts check --json
    """
    )
    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(invoke, lab, left, 65)
        b = pool.submit(invoke, lab, right, agent="beta")
        bad, good = a.result(), b.result()
    assert not json.loads(bad.stdout)["ok"]
    assert b"draft_commit" in bad.stderr and b"draft_handoff" in bad.stderr
    assert json.loads(good.stdout)["ok"] and not good.stderr
    assert lab.state_of(work["alpha"])[:3] == before["alpha"][:3]
    assert lab.git("diff", "--name-only", "main", "HEAD", cwd=work["beta"]) == "task"
    assert (work["beta"] / "sample").read_text() == "beta work\n"
    assert lab.run(GIT, "show", ":sample", cwd=work["beta"]) == "beta index"
    for who in work:
        ref, oid = (lab.root / (who + ".ready")).read_text().splitlines()
        assert lab.git("rev-parse", ref) == oid
        assert lab.run(GIT, "show", oid + "^2:sample") == f"{who} index"
        assert lab.run(GIT, "show", oid + ":sample") == f"{who} work"
    assert lab.state_of(lab.repo) == original


def main():
    for check in (
        clean,
        varied,
        candidate,
        neighboring_lines,
        partial_work,
        only_writes,
        guard_state,
        parallel,
        restart,
        preflight,
    ):
        with TemporaryDirectory(prefix="draft boundary ") as tmp:
            check(Lab(tmp, object_format="sha1"))
        print(check.__name__, "OK", flush=True)


if __name__ == "__main__":
    main()
