"""Race real launchers and interrupt only disposable child process groups."""

import json
import os
from pathlib import Path
import runpy
import select
import shutil
import signal
import subprocess as sp
from tempfile import TemporaryDirectory

if not __debug__:
    raise SystemExit("Assertions required")

d = runpy.run_path(str(Path(__file__).with_name("check-draft-dispatch.py")))
Lab, BIN, r, argv, invoke, status, directory = (
    d[name] for name in ("Lab", "BIN", "r", "argv", "invoke", "status", "directory")
)


def start(lab, cmd, env=None):
    return sp.Popen(
        cmd,
        env=env or lab.env,
        cwd=lab.repo,
        stdin=sp.DEVNULL,
        stdout=sp.PIPE,
        stderr=sp.PIPE,
        start_new_session=True,
    )


def terminate(p):
    if p.poll() is None:
        os.killpg(p.pid, signal.SIGKILL)
        p.communicate(timeout=20)


def test_parallel(lab):
    wt, first, head = r["checkpoint"](lab)
    tree = lab.git("rev-parse", "HEAD^{tree}")
    beta = lab.provision("beta")
    (beta / "own").write_text("beta work")
    second = lab.root / "beta.json"
    invoke(
        lab,
        [
            BIN,
            "run",
            "--agent",
            "beta",
            "--branch",
            "beta/work",
            "--protect-drafts",
            "--checkpoint-file",
            second,
            "--no-summary",
            "--",
            "true",
        ],
    )
    marker = lab.root / "starts"
    for job, names in (("same", ("alpha", "alpha")), ("different", ("alpha", "beta"))):
        commands = []
        for n, who in enumerate(names):
            commands.append(
                argv(
                    first if who == "alpha" else second,
                    head,
                    tree,
                    lab.root / f"{job}-{n}.json",
                    job=job,
                    agent=who,
                    body=f'printf "{n}" >> "$HOME/starts"',
                )
            )
        procs = []
        try:
            for cmd in commands:
                procs.append(start(lab, cmd))
            for p in procs:
                out, err = p.communicate(timeout=65)
                assert not out and p.returncode in (0, 65, 75), (p.returncode, out, err)
                if p.returncode:
                    assert any(
                        text in err
                        for text in (
                            b"dispatch_reserved",
                            b"active_session",
                            b"already active",
                        )
                    ), err
            codes = [p.returncode for p in procs]
            assert codes.count(0) == 1, codes
            winner = codes.index(0)
        finally:
            for p in procs:
                terminate(p)
        assert marker.read_text() == str(winner)
        assert [
            x.exists() for x in (lab.root / f"{job}-{n}.json" for n in range(2))
        ] == [winner == 0, winner == 1]
        state = status(lab, "completed", job)
        assert state["request"]["agent"] == names[winner]
        assert state["request"]["argv_sha256"] == d["digest_command"](commands[winner])
        invoke(
            lab,
            argv(first, head, tree, lab.root / "replay.json", job=job),
            code=65,
            reason="dispatch_reserved",
            readonly=True,
        )
        assert marker.read_text() == str(winner)
        marker.unlink()
    assert (beta / "own").read_text() == "beta work" and (
        wt / "sample"
    ).read_bytes() == b"private work\n"


GIT_WRAPPER = r"""#!/bin/sh
set -eu
# For late changes, stop inside the draft comparison after the second
# owner-side read, not just after the new receipt appeared.
if test "${AFTER_READ:-0}" = 1; then
  case " $* " in
    *" check-attr "*) ;;
    *) exec "$NATIVE" "$@" ;;
  esac
fi
if test -s "$GATE_FILE" && mkdir "$GATE/fired" 2>/dev/null
then
  printf G > "$GATE/arrive"
  read -r proceed < "$GATE/continue"
fi
exec "$NATIVE" "$@"
"""
CHILD = r"""printf X >> "$HOME/starts"
printf G > "$GATE/arrive"
read -r proceed < "$GATE/continue" """


def interfere(lab, kind):
    wt, first, head = r["checkpoint"](lab)
    tree = lab.git("rev-parse", "HEAD^{tree}")
    receipt = lab.root / "next.json"
    private = r["private_dir"](lab, wt)
    if kind == "late-rolling":
        prior = lab.root / "prior.json"
        result = r["launch"](
            lab, prior, "true", "--retry-from", first, "--expect-head", head
        )
        assert result.returncode == 0 and prior.is_file()
        (rolling,) = private.glob("agentic-git-retry-*.json")
        assert json.loads(rolling.read_bytes()) == json.loads(prior.read_bytes())
    store = directory(lab)
    gate = lab.root / "barrier"
    gate.mkdir()
    wrapper = gate / "git-pause"
    wrapper.write_text(GIT_WRAPPER)
    wrapper.chmod(0o700)
    child_phase = kind in ("child-killed", "result-unavailable")
    env = dict(lab.env, GATE=str(gate))
    if not child_phase:
        env.update(
            AGENTIC_GIT_REAL_GIT=str(wrapper),
            AFTER_READ="1" if kind.startswith("late-") else "0",
            GATE_FILE=str(store / "request.json" if kind == "reserved" else receipt),
            NATIVE=shutil.which("git"),
        )
    for name in ("arrive", "continue"):
        os.mkfifo(gate / name)
    incoming = os.open(gate / "arrive", os.O_RDWR | os.O_NONBLOCK)
    release = os.open(gate / "continue", os.O_RDWR | os.O_NONBLOCK)
    marker = lab.root / "starts"
    cmd = argv(first, head, tree, receipt, body=CHILD if child_phase else d["WORKER"])
    p = start(lab, cmd, env)
    try:
        assert select.select([incoming], [], [], 40)[0], (kind, p.poll())
        assert os.read(incoming, 1) == b"G"
        assert marker.exists() == child_phase
        assert receipt.exists() == (kind != "reserved")
        held = status(lab, "pending")
        assert held["handoff_ok"] is held["child_exit"] is None
        invoke(
            lab,
            argv(first, head, tree, lab.root / "duplicate.json"),
            code=65,
            reason="dispatch_reserved",
            readonly=True,
        )
        if kind in ("reserved", "child-killed"):
            os.killpg(p.pid, signal.SIGKILL)
        else:
            if kind == "receipt":
                first.write_bytes(first.read_bytes() + b" ")
            elif kind == "index":
                lab.git("reset", "-q", "HEAD", "--", "sample", cwd=wt)
            elif kind == "worktree":
                file = wt / "sample"
                st = file.stat()
                file.write_bytes(b"another work\n")
                os.utime(file, ns=(st.st_atime_ns, st.st_mtime_ns))
                assert (
                    file.stat().st_size == st.st_size
                    and file.stat().st_mtime_ns == st.st_mtime_ns
                )
            elif kind == "late-identity":
                identity = private / "agentic-git-worktree-id"
                different = (
                    b"a" * 32 if identity.read_bytes() != b"a" * 32 else b"b" * 32
                )
                identity.write_bytes(different)
            elif kind == "late-ref":
                original = json.loads(first.read_bytes())
                lab.git("update-ref", original["ref"], head, original["oid"])
            elif kind == "late-rolling":
                # Same JSON claims, different receipt bytes. Do not advance it.
                changed = rolling.read_bytes() + b" "
                rolling.write_bytes(changed)
            elif kind == "late-branch":
                lab.git("symbolic-ref", "HEAD", "refs/heads/main", cwd=wt)
                assert lab.git("rev-parse", "HEAD", cwd=wt) == head
            elif kind == "result-unavailable":
                # The outer process must never trust or overwrite a result
                # inserted by another writer before the child returned.
                (store / "result.json").write_bytes(b"unknown")
            else:
                raise AssertionError(kind)
            os.write(release, b"continue\n")
        out, err = p.communicate(timeout=40)
    finally:
        terminate(p)
        os.close(incoming)
        os.close(release)
    if kind == "result-unavailable":
        assert p.returncode == 65 and b"dispatch_unverified" in err, err
        status(lab, "unavailable", reason="dispatch_unverified")
        assert (store / "result.json").read_bytes() == b"unknown"
    else:
        assert status(lab, "pending") == held
        assert not out
        if kind in ("reserved", "child-killed"):
            assert p.returncode == -signal.SIGKILL
        else:
            assert p.returncode == 65 and b"draft_retry" in err, (p.returncode, err)
    if kind == "late-identity":
        assert b"checkpoint_unverified" in err and identity.read_bytes() == different
    elif kind == "late-ref":
        assert (
            b"checkpoint_unverified" in err
            and lab.git("rev-parse", original["ref"]) == head
        )
    elif kind == "late-rolling":
        assert b"state_changed" in err and rolling.read_bytes() == changed
    elif kind == "late-branch":
        assert (
            b"invalid_assignment" in err
            and lab.git("symbolic-ref", "HEAD", cwd=wt) == "refs/heads/main"
        )
    if kind.startswith("late-"):
        assert (wt / "sample").read_bytes() == b"private work\n"
        assert lab.git("rev-parse", ":sample", cwd=wt) == r["oid"](
            head, b"owner staged\n"
        )
    if kind == "receipt":
        assert first.read_bytes().endswith(b" ")
    elif kind == "worktree":
        assert (wt / "sample").read_bytes() == b"another work\n"
    elif kind == "index":
        assert lab.git("rev-parse", ":sample", cwd=wt) == r["oid"](head, b"baseline")
    invoke(
        lab,
        argv(first, head, tree, lab.root / "retry.json"),
        code=65,
        reason="dispatch_reserved",
        readonly=True,
    )
    assert marker.exists() == child_phase
    if marker.exists():
        assert marker.read_bytes() == b"X"
    assert (
        not (lab.root / "retry.json").exists()
        and not (lab.root / "duplicate.json").exists()
    )


if __name__ == "__main__":
    for fmt in ("sha1", "sha256"):
        with TemporaryDirectory(prefix="dispatch-parallel-") as tmp:
            test_parallel(Lab(tmp, object_format=fmt))
        for kind in (
            "reserved",
            "child-killed",
            "receipt",
            "index",
            "worktree",
            "result-unavailable",
            "late-identity",
            "late-ref",
            "late-rolling",
            "late-branch",
        ):
            with TemporaryDirectory(prefix="dispatch-interrupt-") as tmp:
                interfere(Lab(tmp, object_format=fmt), kind)
        print(f"dispatch {fmt} 2 races and 10 interruptions OK", flush=True)
