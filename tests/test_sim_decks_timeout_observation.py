"""Issue #11359: a deck unit killed at its own ``timeout_s`` reports the last
``Reference value`` its stdout holds.

``_spawn_engine`` preserves both streams to files and reports a timeout with
the wall budget alone, so a caller had to open ``stdout.bin`` to learn how
far the engine had come. ngspice 47 prints complete carriage-return-delimited
``Reference value :  <t>`` records during a transient; the worker now puts
the last complete valid one on the unit's ``timeout`` diagnostic as
``observed_reference_s`` (seconds), described in the message as a transcript
observation. A record cut by the kill is not an observation; absent or
unusable evidence leaves the diagnostic as it was. The verdict, the exit
semantics and the raw streams do not change.

No test here touches the network: the engine is a deterministic stand-in
driven by ``* stdout: <hex>`` lines in its deck, and the fleet is
``test_sim_decks._FakeFleet``, whose ``collect`` runs the real deck worker.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.batch_memory_fakes import install_fake_batch
from klayout_tools import sim_decks_timeout as st
from test_sim_decks import _FakeFleet, batch_deck_request, deck_request, run_local

_ENGINE = r"""#!/usr/bin/env python3
# Deterministic engine stand-in: prints what the deck's `* stdout: <hex>`
# lines say (any bytes, carriage returns included), then blocks on `* block`.
# Never touches a network.
import sys
import time

if sys.argv[1:] == ["--version"]:
    print("ngspice-47 stub banner")
    raise SystemExit(0)
with open(sys.argv[2], encoding="utf-8") as deck:
    lines = deck.read().splitlines()
for line in lines:
    if line.startswith("* stdout:"):
        sys.stdout.buffer.write(bytes.fromhex(line[len("* stdout:") :]))
        sys.stdout.buffer.flush()
if any(line.startswith("* block") for line in lines):
    time.sleep(600)
"""

#: ngspice 47's own bytes for the issue's RC probe, cut by a kill after two
#: records: a banner with non-UTF-8, then bare-carriage-return records.
_NGSPICE_47 = (
    b"\rTranscript start \xff\xfe not-utf8\n"
    b"Reference value :  9.56415e-05\r"
    b"Reference value :  2.11447e-04\r"
)
_GENERIC = "ngspice did not complete within 0.5s, killed -- partial streams preserved"


def _request(tmp_path: Path, stdout: bytes = b"", **fields) -> dict:
    """A one-unit local request whose stand-in prints ``stdout`` and then
    blocks, so the unit reaches its own ``timeout_s``."""
    engine = tmp_path / "reference-ngspice"
    engine.write_text(_ENGINE, encoding="utf-8")
    engine.chmod(0o755)
    request = deck_request(
        tmp_path,
        decks=[{"id": "u0", "deck": "deck.spice", "timeout_s": 0.5, **fields}],
        options={"ngspice_binary": str(engine)},
    )
    (tmp_path / "deck.spice").write_text(
        f"* stdout: {stdout.hex()}\n* block\n", encoding="utf-8"
    )
    return request


def _timeout_diagnostic(unit: dict) -> dict:
    [diagnostic] = [d for d in unit["diagnostics"] if d["code"] == "timeout"]
    return diagnostic


# --------------------------------------------------------------------------- #
# The parser: what counts as an observation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("stdout", "expected"),
    [
        (b"Reference value : 1.0e-06\rReference value : 2.5e-06\r", 2.5e-06),
        (b"Reference value : 1.0e-06\nReference value : 2.5e-06\n", 2.5e-06),
        (b"Reference value : 1.0e-06\r\n", 1.0e-06),
        (b"Reference value :  9.56415e-05\r", 9.56415e-05),  # ngspice 47: two spaces
        (b"\xff\xfeReference value : +1.5E-06 \r", 1.5e-06),  # not UTF-8, sign, space
        (b"Reference value:3\r", 3.0),
        (b"Reference value : .25e-3\r", 2.5e-4),
        # Two complete records, a truncated third: the second.
        (
            b"Reference value : 1.0e-06\rReference value : 2.0e-06\r"
            b"Reference value : 3.0e-0",
            2.0e-06,
        ),
        # The last complete *valid* record, earlier ones being unusable.
        (b"Reference value : nan\rReference value : 1.0e-06\r", 1.0e-06),
        (b"Reference value : 1.0e-06\rReference value : 1e999\r", 1.0e-06),
        # No usable evidence at all.
        (b"Reference value : 3.0e-0", None),  # truncated only
        (b"Reference value : nan\r", None),
        (b"Reference value : inf\r", None),
        (b"Reference value : -inf\r", None),
        (b"Reference value : 1e999\r", None),  # parses, but not finite
        (b"Reference value : abc\r", None),
        (b"Reference value : 1.2.3\r", None),
        (b"Reference value : 1.0e-06junk\r", None),
        (b"Reference value :\r", None),
        (b"Reference value : \r", None),
        (b"Reference values : 1.0e-06\r", None),
        (b"Circuit: probe\nDoing analysis at TEMP = 27.0\n", None),  # banner only
        (b"", None),
        (None, None),  # the deck removed its stream
    ],
)
def test_last_reference_s(stdout, expected):
    assert st.last_reference_s(stdout) == expected


def test_observe_annotates_only_the_timeout_diagnostic():
    timeout = {"severity": "error", "code": "timeout", "message": "killed"}
    other = {"severity": "error", "code": "engine_exit", "message": "exited"}
    before = dict(other)

    st.observe([timeout, other], b"Reference value : 2.11447e-04\r")

    assert timeout["observed_reference_s"] == pytest.approx(2.11447e-04)
    assert timeout["message"] == (
        "killed; last complete 'Reference value' in stdout: 2.11447e-04 s -- a "
        "transcript observation, not where the engine stopped: a buffered or "
        "silent engine may have advanced farther, and a deck can contain "
        "multiple analyses"
    )
    assert timeout["severity"] == "error" and timeout["code"] == "timeout"
    assert other == before


def test_observe_without_evidence_touches_nothing():
    timeout = {"severity": "error", "code": "timeout", "message": "killed"}

    st.observe([timeout], b"Reference value : 3.0e-0")

    assert timeout == {"severity": "error", "code": "timeout", "message": "killed"}


def test_observe_without_a_timeout_diagnostic_touches_nothing():
    other = [{"severity": "error", "code": "engine_exit", "message": "exited"}]

    st.observe(other, b"Reference value : 1.0e-06\r")

    assert other == [{"severity": "error", "code": "engine_exit", "message": "exited"}]


def test_diagnostic_is_the_ordinary_timeout():
    assert st.diagnostic(300) == ("timeout", st.diagnostic(300)[1])
    assert st.diagnostic(300)[1] == (
        "ngspice did not complete within 300s, killed -- partial streams preserved"
    )


# --------------------------------------------------------------------------- #
# The worker: the unit's own timeout, with and without evidence
# --------------------------------------------------------------------------- #


def test_timeout_reports_the_last_complete_ngspice_47_record(tmp_path):
    """The bytes ngspice 47 printed before the kill surface on the unit's
    one ``timeout`` diagnostic: the value, and a message calling it a
    transcript observation. The verdict, the exit semantics, the raw
    streams and the completion record are unchanged."""
    request = _request(tmp_path, _NGSPICE_47)

    report = run_local(tmp_path, request)

    unit, unit_dir = report["units"][0], tmp_path / "out" / "u0"
    assert (report["status"], report["timed_out"]) == ("error", 1)
    assert (unit["status"], unit["timed_out"], unit["exit_code"]) == (
        "timeout",
        True,
        None,
    )
    assert [d["code"] for d in unit["diagnostics"]] == ["timeout"]
    diagnostic = unit["diagnostics"][0]
    assert diagnostic["severity"] == "error"
    assert diagnostic["observed_reference_s"] == pytest.approx(2.11447e-04)
    assert diagnostic["message"] == _GENERIC + (
        "; last complete 'Reference value' in stdout: 2.11447e-04 s -- a "
        "transcript observation, not where the engine stopped: a buffered or "
        "silent engine may have advanced farther, and a deck can contain "
        "multiple analyses"
    )
    assert (unit_dir / "stdout.bin").read_bytes() == _NGSPICE_47
    record = (unit_dir / "unit.json").read_text(encoding="utf-8")
    assert '"observed_reference_s": 0.000211447' in record


def test_timeout_reports_the_second_of_two_complete_then_a_truncated_third(
    tmp_path,
):
    stdout = (
        b"Reference value : 1.000000e-06\r"
        b"Reference value : 2.000000e-06\r"
        b"Reference value : 3.000000e-0"
    )
    report = run_local(tmp_path, _request(tmp_path, stdout))

    diagnostic = _timeout_diagnostic(report["units"][0])
    assert diagnostic["observed_reference_s"] == pytest.approx(2.0e-06)
    assert "2.00000e-06 s" in diagnostic["message"]
    assert (tmp_path / "out" / "u0" / "stdout.bin").read_bytes() == stdout


@pytest.mark.parametrize(
    "stdout",
    [
        b"",  # a silent engine
        b"Circuit: probe\nDoing analysis at TEMP = 27.0\n",  # a banner only
        b"Reference value : 3.000000e-0",  # a truncated-only record
        b"Reference value : nan\r",  # non-finite
        b"Reference value : 1.000000e-06x\r",  # malformed
    ],
)
def test_timeout_without_usable_evidence_keeps_the_ordinary_diagnostic(
    tmp_path, stdout
):
    request = _request(tmp_path, stdout)

    report = run_local(tmp_path, request)

    unit = report["units"][0]
    assert (unit["status"], unit["timed_out"], unit["exit_code"]) == (
        "timeout",
        True,
        None,
    )
    assert unit["diagnostics"] == [
        {"severity": "error", "code": "timeout", "message": _GENERIC}
    ]
    assert (tmp_path / "out" / "u0" / "stdout.bin").read_bytes() == stdout


def test_a_passing_unit_is_untouched(tmp_path):
    """A stream with records on a unit that exits 0 is not a timeout: no
    diagnostic and no observation."""
    request = _request(tmp_path, _NGSPICE_47)
    (tmp_path / "deck.spice").write_text(
        f"* stdout: {_NGSPICE_47.hex()}\n", encoding="utf-8"
    )

    unit = run_local(tmp_path, request)["units"][0]

    assert unit["status"] == "pass" and unit["diagnostics"] == []


# --------------------------------------------------------------------------- #
# The client: the diagnostic survives fake-batch collection
# --------------------------------------------------------------------------- #


def test_observation_survives_fake_batch_collection(tmp_path, monkeypatch):
    """Through the batch transport the real worker runs the unit and the
    collected report carries the observation with its raw stream, byte for
    byte."""
    request = batch_deck_request(
        tmp_path, decks=[{"id": "u0", "deck": "deck.spice", "timeout_s": 0.5}]
    )
    engine = tmp_path / "reference-ngspice"
    engine.write_text(_ENGINE, encoding="utf-8")
    engine.chmod(0o755)
    request["options"]["ngspice_binary"] = str(engine)
    (tmp_path / "deck.spice").write_text(
        f"* stdout: {_NGSPICE_47.hex()}\n* block\n", encoding="utf-8"
    )
    install_fake_batch(monkeypatch, _FakeFleet({"state": "done", "exit_code": "4"}))

    report = run_local(tmp_path, request, outdir="batch-out")

    assert report["backend"] == "batch"
    unit = report["units"][0]
    assert unit["status"] == "timeout"
    assert _timeout_diagnostic(unit)["observed_reference_s"] == pytest.approx(
        2.11447e-04
    )
    assert "a transcript observation" in _timeout_diagnostic(unit)["message"]
    outdir = tmp_path / "batch-out"
    assert (outdir / unit["stdout"]).read_bytes() == _NGSPICE_47


def test_a_whole_job_failure_keeps_its_own_diagnostic(tmp_path, monkeypatch):
    """A job that left no report keeps its units' ``batch_job_failed``
    verdict: no observation is invented for a transcript klt never saw."""
    request = batch_deck_request(
        tmp_path, decks=[{"id": "u0", "deck": "deck.spice", "timeout_s": 0.5}]
    )
    fleet = _FakeFleet({"state": "failed", "exit_code": "1", "detail": "boom"})
    fleet.fail_collect = True
    install_fake_batch(monkeypatch, fleet)

    report = run_local(tmp_path, request, outdir="out")

    unit = report["units"][0]
    assert report["status"] == "error" and unit["status"] == "error"
    assert [d["code"] for d in unit["diagnostics"]] == ["batch_job_failed"]
    assert "observed_reference_s" not in unit["diagnostics"][0]
