"""A merge killed inside a pass is found by its record (issue #10927).

The reported run died under an external ``timeout`` (SIGTERM) after about 110
minutes and left ``report.json`` ``{}``: no pass named, nothing on disk to
say where the step was. A Python signal handler cannot be the answer -- it
runs only between bytecodes, so inside one long native KLayout call it would
wait for the call to return, and ``timeout``'s SIGTERM would no longer end
the process at once. The merge installs none: the record is written before
each pass starts, and the pass's ``started`` line is flushed to stderr before
the pass does.

Each test starts a real ``klt place-and-route --from-def`` child whose
``min_area_repair`` blocks, kills it, and reads what it left.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from test_place_and_route_from_def import _build_env
from test_place_and_route_post_route_progress import _PASSES, _events

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

pytest.importorskip("klayout.db")

#: Runs the real ``--from-def`` merge with ``min_area_repair`` replaced by a
#: stub that says it has been entered, then blocks. ``native`` blocks inside
#: one C call -- catastrophic regular-expression backtracking, which keeps the
#: interpreter out of its eval loop exactly as a long KLayout call does -- so
#: a Python-level signal handler could not run until it returns. ``sleep``
#: blocks in ``time.sleep``; SIGKILL needs no cooperation either way.
_CHILD = """
import pathlib, re, signal, sys, time
from klayout_tools import place_and_route_gds_merge
from klayout_tools.cli import main

mode, marker, request, routed = sys.argv[1:5]


def blocked(*args, **kwargs):
    pathlib.Path(marker).write_text("in min_area_repair", encoding="utf-8")
    if mode == "native":
        re.match(r"(a+)+$", "a" * 40 + "b")
    time.sleep(600)


# An external timeout sends SIGTERM with its default effect, whatever the
# process that launched this one did with the signal.
signal.signal(signal.SIGTERM, signal.SIG_DFL)
place_and_route_gds_merge.repair_min_area = blocked
sys.exit(main(["place-and-route", request, "--from-def", routed, "--format", "json"]))
"""


def _killed(tmp_path, monkeypatch, *, mode: str, sig: int) -> tuple[int, str, str]:
    """Start the child, wait until it is inside ``min_area_repair``, send
    ``sig``; the child's ``(wait status, stdout, stderr)``."""
    request, routed = _build_env(tmp_path, monkeypatch)
    marker = tmp_path / "blocked"
    child = subprocess.Popen(
        [sys.executable, "-c", _CHILD, mode, str(marker), request, routed],
        cwd=tmp_path,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 180
    while not marker.exists():
        if child.poll() is not None or time.monotonic() > deadline:
            out, err = child.communicate()
            pytest.fail(f"child never reached min_area_repair:\n{out}\n{err}")
        time.sleep(0.05)
    if mode == "native":
        # The marker is written just before the native call; give the child
        # time to be inside it.
        time.sleep(1.0)
    child.send_signal(sig)
    out, err = child.communicate(timeout=30)
    return child.returncode, out, err


def _assert_found_in_min_area_repair(
    tmp_path, returncode: int, out: str, err: str, sig: int
) -> None:
    artifacts = tmp_path / "artifacts"
    # Ended by the signal itself -- promptly, not at the end of the pass.
    assert returncode == -sig
    # No report: a wrapper that writes one on any exit cannot read this as ok.
    assert out == ""
    assert not (artifacts / "top_from_def.gds").exists()
    # The pass lines were flushed before the kill.
    assert _events(err) == [
        event
        for name in _PASSES[:4]
        for event in ((name, "started"), (name, "finished"))
    ] + [("min_area_repair", "started")]
    record_path = artifacts / "top_from_def_post_route_progress.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["status"] == "in_progress"
    assert record["current_pass"] == "min_area_repair"
    assert [entry["pass"] for entry in record["passes"]] == _PASSES[:4]
    assert all(entry["elapsed_s"] >= 0.0 for entry in record["passes"])
    assert record["gds"] == "top_from_def.gds"
    assert sorted(os.listdir(artifacts)) == ["top.gds", record_path.name]


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
def test_sigterm_inside_a_pass_leaves_a_record_naming_it(tmp_path, monkeypatch):
    returncode, out, err = _killed(
        tmp_path, monkeypatch, mode="sleep", sig=signal.SIGTERM
    )

    _assert_found_in_min_area_repair(tmp_path, returncode, out, err, signal.SIGTERM)
    # What `timeout`'s own exit status reports for this child: 128 + 15.
    assert returncode == -15


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
def test_sigkill_inside_a_pass_leaves_a_record_naming_it(tmp_path, monkeypatch):
    returncode, out, err = _killed(
        tmp_path, monkeypatch, mode="sleep", sig=signal.SIGKILL
    )

    _assert_found_in_min_area_repair(tmp_path, returncode, out, err, signal.SIGKILL)


@pytest.mark.skipif(os.name != "posix", reason="POSIX signals")
def test_sigterm_ends_the_merge_inside_one_long_native_call(tmp_path, monkeypatch):
    """Termination is not postponed until a long native call returns: with a
    handler installed this child would stay in the call for hours, and
    ``communicate`` would time out."""
    returncode, out, err = _killed(
        tmp_path, monkeypatch, mode="native", sig=signal.SIGTERM
    )

    _assert_found_in_min_area_repair(tmp_path, returncode, out, err, signal.SIGTERM)
