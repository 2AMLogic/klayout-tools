"""What a deck module load must not disturb (issue #11060): which file a
``deck_file`` names, the caller's JSON streams and ``logging``, and a process
forked while another thread is importing a deck."""

from __future__ import annotations

import json
import multiprocessing
import os
import subprocess
import sys
import threading

import pytest

from helpers.user_deck_fixtures import DECK_SOURCE
from klayout_tools import _process_output, lvs_supervisor
from klayout_tools.extract import run_extract
from klayout_tools.lvs import LvsError, run_lvs
from klayout_tools.mcp_deck_path import consumed_value
from test_user_deck import _finfet_inputs, _write


def _lvs_request(gds: str, ref: str, **extra) -> str:
    return json.dumps(
        {
            "layout": {"file": gds, "top": "INV"},
            "reference": {"netlist": ref, "top": "INV"},
            **extra,
        }
    )


@pytest.mark.parametrize("form", ["symlink/..", "$VAR"])
def test_every_form_of_a_deck_file_opens_the_same_file(tmp_path, monkeypatch, form):
    gds, _, ref = _finfet_inputs(tmp_path)
    # Lexically ``selected/..`` is ``tmp_path``; through the link it is ``rev2``.
    (tmp_path / "rev2" / "subdir").mkdir(parents=True)
    (tmp_path / "selected").symlink_to(tmp_path / "rev2" / "subdir")
    _write(tmp_path / "private_rules.py", DECK_SOURCE)
    _write(tmp_path / "rev2" / "private_rules.py", DECK_SOURCE + "# rev2\n")
    monkeypatch.setenv("KLT_TEST_RULES", str(tmp_path / "rev2"))
    monkeypatch.chdir(tmp_path)
    given = {
        "symlink/..": "selected/../private_rules.py",
        "$VAR": "$KLT_TEST_RULES/private_rules.py",
    }[form]
    bridged = consumed_value("deck_file", given, ValueError)

    reports = [
        run_extract(gds, None, deck_file=given, output=str(tmp_path / "o.sp")),
        run_extract(gds, None, deck_file=bridged, output=str(tmp_path / "o.sp")),
        run_lvs(_lvs_request(gds, ref), deck_file=given),
        run_lvs(_lvs_request(gds, ref), deck_file=bridged),
        run_lvs(_lvs_request(gds, ref, deck_file=given)),
    ]

    digests = {report["provenance"]["deck"]["content_hash"] for report in reports}
    expected = run_extract(
        gds,
        None,
        deck_file=str(tmp_path / "rev2" / "private_rules.py"),
        output=str(tmp_path / "o.sp"),
    )["provenance"]["deck"]["content_hash"]
    assert digests == {expected}


@pytest.mark.parametrize("as_flag", [False, True])
def test_netgen_refuses_a_deck_file_in_either_form(tmp_path, as_flag):
    gds, deck, ref = _finfet_inputs(tmp_path)
    extra = {} if as_flag else {"deck_file": deck}
    with pytest.raises(LvsError, match="only applies to engine"):
        run_lvs(
            _lvs_request(gds, ref, engine="netgen", **extra),
            deck_file=deck if as_flag else None,
        )


def _klt(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """The public CLI in its own interpreter, with stdout and stderr on pipes."""
    return subprocess.run(
        [sys.executable, "-m", "klayout_tools.cli", *argv, "--format", "json"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


#: A compile-time ``SyntaxWarning`` and a line left in C stdio's own buffer.
NOISY = 'import ctypes\n_ = len("") is 0\nctypes.CDLL(None).puts(b"loading")\n'


@pytest.mark.skipif(os.name != "posix", reason="CDLL(None) is POSIX")
@pytest.mark.parametrize("verb", ["extract", "lvs"])
def test_deck_diagnostics_leave_each_stream_one_json_document(tmp_path, verb):
    gds, deck, ref = _finfet_inputs(tmp_path)
    if verb == "extract":
        argv = ["extract", gds, "--deck-file", deck]
        argv += ["--output", str(tmp_path / "o.sp")]
    else:
        request = _write(tmp_path / "request.json", _lvs_request(gds, ref))
        argv = ["lvs", request, "--deck-file", deck]

    _write(tmp_path / "invfin.py", DECK_SOURCE + NOISY)
    done = _klt(argv)
    assert (done.returncode, done.stderr) == (0, "")
    json.loads(done.stdout)

    _write(tmp_path / "invfin.py", NOISY + "raise ImportError('no process')\n")
    failed = _klt(argv)
    assert (failed.returncode, failed.stdout) == (1, "")
    assert "no process" in json.loads(failed.stderr)["error"]["message"]


def test_a_deck_import_does_not_redirect_the_hosts_later_logs(tmp_path):
    gds, deck, _ = _finfet_inputs(tmp_path)
    _write(
        tmp_path / "invfin.py",
        DECK_SOURCE + "import logging\nlogging.warning('from the deck')\n"
        "logging.getLogger('deck.rules').addHandler(logging.StreamHandler())\n"
        "logging.disable(logging.CRITICAL)\n",
    )
    host = (
        "import logging, sys\n"
        "from klayout_tools.cli import main\n"
        "assert main(sys.argv[1:]) == 0\n"
        "assert not logging.root.handlers\n"
        "assert not logging.getLogger('deck.rules').handlers\n"
        "logging.warning('from the host')\n"
    )
    argv = ["extract", gds, "--deck-file", deck, "--output", str(tmp_path / "o.sp")]
    done = subprocess.run(
        [sys.executable, "-c", host, *argv, "--format", "json"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stderr == "WARNING:root:from the host\n"


def _probe_worker(*_args):
    """Stands in for the LVS compare, inside the real supervised worker."""
    free = _process_output.process_streams_lock.acquire(timeout=5)
    if free:
        _process_output.process_streams_lock.release()
    stdout = os.fstat(1)
    return {"lock_free": free, "stdout": [stdout.st_dev, stdout.st_ino]}, []


@pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(), reason="needs fork"
)
def test_the_lvs_worker_does_not_inherit_another_threads_redirect(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(lvs_supervisor, "_worker_report", _probe_worker)
    stdout = os.fstat(1)
    entered, finish = threading.Event(), threading.Event()

    def import_a_deck():
        with _process_output.discard_process_output():
            entered.set()
            finish.wait(timeout=10)

    holder = threading.Thread(target=import_a_deck)
    holder.start()
    timer = threading.Timer(0.5, finish.set)
    try:
        assert entered.wait(timeout=10)
        timer.start()
        report = lvs_supervisor.supervised_report({}, str(tmp_path), False, False)
    finally:
        finish.set()
        timer.cancel()
        holder.join(timeout=10)

    assert report == {"lock_free": True, "stdout": [stdout.st_dev, stdout.st_ino]}
