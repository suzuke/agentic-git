"""External fault injection against a disposable repair process, including SIGKILL."""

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

r = runpy.run_path(str(Path(__file__).with_name("check-draft-repair.py")))
Lab, call, triage, launch = (r[k] for k in ("Lab", "call", "triage", "launch"))

# This test wrapper is the only barrier. The release binary has no fault flags.
WRAPPER = r"""#!/bin/sh
set -eu
if test -f "$PENDING" && ! test -e "$TEST_DIR/once"
then
  for opt in "$@"
  do
    if test "$opt" = "$STOP_AT" && test "$(cat "$WORK/sample")" = "private work"
    then
      : > "$TEST_DIR/once"
      printf G >"$TEST_DIR/arrive"
      read -r instruction <"$TEST_DIR/continue"
      if test "$instruction" = fail
      then
        exit 71
      fi
      break
    fi
  done
fi
exec "$GIT_PATH" "$@"
"""


def interfere(lab, mode):
    wt, first, head = r["both"](lab)
    base = (lab, first, head)
    private = r["private_dir"](lab, wt)
    pending = private / "agentic-git-repairs/pending"
    index = private / "index"
    raw = index.read_bytes()
    plan = r["preview"](*base)
    token = ("--expect-plan", plan["plan_id"])
    flags = ("--apply", *token)
    hooks = lab.root / "signals"
    hooks.mkdir()
    wrapper = hooks / "git-barrier"
    wrapper.write_text(WRAPPER)
    wrapper.chmod(0o700)
    for name in ("arrive", "continue"):
        os.mkfifo(hooks / name)
    arrived = os.open(hooks / "arrive", os.O_RDWR | os.O_NONBLOCK)
    release = os.open(hooks / "continue", os.O_RDWR | os.O_NONBLOCK)
    phase = (
        "check-ignore" if mode in ("late-failure", "external-after") else "for-each-ref"
    )
    env = dict(
        lab.env,
        AGENTIC_GIT_REAL_GIT=str(wrapper),
        GIT_PATH=shutil.which("git"),
        TEST_DIR=str(hooks),
        WORK=str(wt),
        PENDING=str(pending),
        STOP_AT=phase,
    )
    p = sp.Popen(
        r["args"](first, head, *flags),
        env=env,
        cwd=lab.repo,
        stdin=sp.DEVNULL,
        stdout=sp.PIPE,
        stderr=sp.PIPE,
        start_new_session=True,
    )
    try:
        assert select.select([arrived], [], [], 40)[0], (mode, p.poll())
        assert os.read(arrived, 1) == b"G"
        assert pending.read_text() == plan["plan_id"]
        assert (wt / "sample").read_bytes() == b"private work\n"
        assert (index.read_bytes() == raw) == (phase == "for-each-ref")
        if mode == "kill":
            # A second owner, plain run and Git writer must all stay out.
            call(*base, *flags, reason="active_session")
            triage(*base, "review", reason="active_session")
            blocked = launch(lab, lab.root / "collision.json", 'touch "$HOME/started"')
            assert blocked.returncode == 75 and not (lab.root / "started").exists()
            writer = sp.run(
                ["git", "add", "sample"],
                env=lab.env,
                cwd=wt,
                capture_output=True,
                timeout=10,
            )
            assert writer.returncode and b"index.lock" in writer.stderr
            os.killpg(p.pid, signal.SIGKILL)
        else:
            if mode == "external-after":
                (wt / "sample").write_bytes(b"new user work\n")
            os.write(release, b"fail\n")
        out, err = p.communicate(timeout=40)
    finally:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
            p.communicate(timeout=10)
        os.close(arrived)
        os.close(release)
    if mode == "kill":
        assert p.returncode == -signal.SIGKILL
        assert not out
    else:
        assert p.returncode == 65 and not err, (p.returncode, out, err)
        data = json.loads(out)
        assert not data["ok"] and data["plan_id"] == plan["plan_id"]
        if mode == "external-after":
            assert (
                data["status"] == "recovery_required"
                and data["reason"] == "rollback_conflict"
            ), data
            assert (wt / "sample").read_bytes() == b"new user work\n"
        else:
            assert data["status"] == "reverted", data
    assert index.read_bytes() == raw
    if mode in ("kill", "external-after"):
        assert pending.is_file() and (private / "index.lock").exists()
        triage(*base, "review", reason="repair_pending")
        call(*base, *flags, reason="repair_pending")
        bad = r["launch"](lab, lab.root / "stopped.json", 'touch "$HOME/started"')
        assert bad.returncode and b"repair_pending" in bad.stderr, (
            bad.returncode,
            bad.stderr,
        )
        simple = sp.run(
            lab.session("alpha", "sh", "-ec", 'touch "$HOME/started"'),
            cwd=lab.repo,
            env=lab.env,
            capture_output=True,
            timeout=30,
        )
        assert simple.returncode and b"repair_pending" in simple.stderr
        assert (
            not (lab.root / "started").exists()
            and not (lab.root / "stopped.json").exists()
        )
        call(*base, "--verify-backup", *token, status="verified")
        if mode == "kill":
            # A pending repair never grants permission to remove someone
            # else's lock. A fresh zero-length file also belongs to them.
            lock = private / "index.lock"
            lock.unlink()
            lock.touch()
            call(
                *base,
                "--rollback",
                *token,
                status="recovery_required",
                reason="index_busy",
                readonly=True,
            )
            assert lock.is_file() and lock.stat().st_size == 0
            lock.unlink()
            operation = private / "CHERRY_PICK_HEAD"
            operation.write_text(head + "\n")
            call(*base, "--rollback", *token, reason="git_in_progress")
            operation.unlink()
        if mode == "external-after":
            # Repeated rollback cannot discard an unrecognized writer.
            call(
                *base,
                "--rollback",
                *token,
                status="recovery_required",
                reason="rollback_conflict",
                readonly=True,
            )
            assert (wt / "sample").read_bytes() == b"new user work\n"
            # Only the external actor reconciles its file. Keep that work.
            (wt / "sample").rename(lab.root / "rescued")
            (wt / "sample").write_bytes(b"baseline")
            assert (lab.root / "rescued").read_bytes() == b"new user work\n"
        call(*base, "--rollback", *token, status="rolled_back")
    assert not pending.exists() and not (private / "index.lock").exists()
    assert lab.git("rev-parse", "HEAD", cwd=wt) == head and index.read_bytes() == raw
    assert (wt / "sample").read_bytes() == b"baseline"
    triage(*base, "repair")
    call(*base, *flags, reason="plan_changed")
    call(*base, "--verify-backup", *token, status="verified")
    if mode == "kill":
        fresh = r["preview"](*base)
        assert fresh["plan_id"] != plan["plan_id"]
        r["approved"](*base, fresh)
        triage(*base, "ready")


if __name__ == "__main__":
    for fmt in ("sha1", "sha256"):
        for mode in ("mid-failure", "late-failure", "kill", "external-after"):
            with TemporaryDirectory(prefix="repair-fault-") as tmp:
                interfere(Lab(tmp, object_format=fmt), mode)
            print(f"repair {fmt} {mode} OK", flush=True)
