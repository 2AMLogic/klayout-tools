"""Issue #12424: a deck unit whose ngspice streams report a successful
transient operating-point fallback says so on its own report row.

ngspice exits 0 after falling back from a DC operating point to a transient
one, so the unit passed with ``diagnostics: []`` and a caller had to scan
each unit's raw streams to learn that its sweep may not start from a DC
equilibrium. The runner now appends one ``transient_op_recovery`` ``info``
diagnostic per affected unit, counting the engine's success lines over both
streams in ``occurrences``. It is evidence only: the unit's status, exit
code, other diagnostics, streams, outputs and hashes are what they were.

No test here touches the network or a real engine: the engine is a
deterministic stand-in driven by ``* stdout: <hex>`` / ``* stderr: <hex>``
lines in its deck, and the off-host transports are ``test_sim_decks``'s
fakes, which run the real deck worker. The stream constants marked ngspice 47
are the bytes that engine wrote for the issue's decks.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.batch_memory_fakes import install_fake_batch
from klayout_tools import sim_homotopy
from klayout_tools.cli import main
from test_sim import _RECOVERED_SINGULAR_MATRIX_LOG
from test_sim_decks import (
    _FakeFleet,
    _resume,
    batch_deck_request,
    deck_request,
    install_fake_remote,
    remote_deck_request,
    run_local,
    write_request,
)
from test_sim_homotopy import (
    _DYNAMIC,
    _FALLBACK,
    _NOT_A_COMPLETED_TRANSIENT_OP,
    _PRIOR,
    _SOURCE,
    _SPICE3_TO_SOURCE,
)

_CODE = "transient_op_recovery"
_BARE = "Transient op finished successfully"

_ENGINE = r"""#!/usr/bin/env python3
# Deterministic engine stand-in: writes the bytes its deck's `* stdout: <hex>`
# and `* stderr: <hex>` lines name and a fixed `* output: <name>` file, then
# blocks on `* block` or exits with `* exit: <code>`. Never touches a network.
import sys
import time

if sys.argv[1:] == ["--version"]:
    print("ngspice-47 stub banner")
    raise SystemExit(0)
code = 0
with open(sys.argv[2], encoding="utf-8") as deck:
    lines = deck.read().splitlines()
for line in lines:
    key, _, value = line.partition(": ")
    if key in ("* stdout", "* stderr"):
        stream = getattr(sys, key[2:]).buffer
        stream.write(bytes.fromhex(value))
        stream.flush()
    elif key == "* output":
        with open(value, "wb") as handle:
            handle.write(b" 1.000000e-06  1.000000e+00\n")
    elif key == "* exit":
        code = int(value)
if "* block" in lines:
    time.sleep(600)
raise SystemExit(code)
"""
_OUTPUT = b" 1.000000e-06  1.000000e+00\n"

#: ngspice 47's stderr for the issue's deck: a 1 uA source into a floating
#: 1 nF capacitor, swept by ``dc I1 1u 3u 1u``. One success line.
_STDERR_47 = (
    b"Warning: singular matrix:  check node x\n\n"
    b"Warning: singular matrix:  check node x\n\n"
    b"Note: Starting dynamic gmin stepping\n"
    b"Warning: singular matrix:  check node x\n\n"
    b"Warning: Dynamic gmin stepping failed\n"
    b"Note: Starting true gmin stepping\n"
    b"Warning: singular matrix:  check node x\n\n"
    b"Warning: singular matrix:  check node x\n\n"
    b"Warning: singular matrix:  check node x\n\n"
    b"Warning: True gmin stepping failed\n"
    b"Note: Starting source stepping\n"
    b"Warning: source stepping failed\n"
    b"Note: Transient op started\n"
    b"Note: Transient op finished successfully\n"
)
#: ngspice 47's stdout for a deck *titled* ``Note: Transient op finished
#: successfully`` that prints its sweep: the title after ``Circuit:`` and,
#: lowercased and centred, alone on a line above the table.
_TITLE_ECHO_STDOUT_47 = (
    b"\nNote: No compatibility mode selected!\n\n\n"
    b"Circuit: note: transient op finished successfully\n\n"
    b"Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n\n"
    b"Using SPARSE 1.3 as Direct Linear Solver\n\n"
    b"No. of Data Rows : 3\n"
    b"                    note: transient op finished successfully\n"
    b"                    DC transfer characteristic  Fri Jan  1 08:14:50  2027\n"
    + b"-" * 80
    + b"\nIndex   i-sweep         v(x)            \n"
    + b"-" * 80
    + b"\n0\t1.000000e-06\t1.000000e-03\t\nngspice-47 done\n"
)
#: The same deck with the title set by a ``.title`` directive, which ngspice 47
#: echoes as written (issue #12487).
_KEPT_TITLE_STDOUT_47 = _TITLE_ECHO_STDOUT_47.replace(
    b"note: transient op", b"Note: Transient op"
)
#: Everything the acceptance criteria list as *not* a recovery, in one unit:
#: the title quoted by the engine, gmin and source stepping that completed,
#: and a transient op that started and failed.
_CONTROL_STDOUT = _TITLE_ECHO_STDOUT_47
_CONTROL_STDERR = (
    _PRIOR + _SOURCE + _NOT_A_COMPLETED_TRANSIENT_OP[0]
).encode() + b"\xff\xfe not utf-8\n"


def _recovery(count: int) -> dict:
    return {
        "severity": "info",
        "code": _CODE,
        "recovered_via": "transient_op",
        "occurrences": count,
        "message": f"ngspice reported {count} successful transient "
        f"operating-point fallback{'s' if count > 1 else ''}",
    }


def _write_units(tmp_path: Path, request: dict, units: dict[str, dict]) -> dict:
    """Point ``request`` at the stand-in and give it one deck per entry of
    ``units``: ``{"stdout", "stderr"}`` bytes plus ``lines`` of further
    directives and ``fields`` of the request's deck entry."""
    engine = tmp_path / "streams-ngspice"
    engine.write_text(_ENGINE, encoding="utf-8")
    engine.chmod(0o755)
    request["options"] = {"ngspice_binary": str(engine)}
    request["decks"] = []
    for unit_id, unit in units.items():
        (tmp_path / f"{unit_id}.spice").write_text(
            f"* stdout: {unit.get('stdout', b'').hex()}\n"
            f"* stderr: {unit.get('stderr', b'').hex()}\n"
            + "".join(f"{line}\n" for line in unit.get("lines", ())),
            encoding="utf-8",
        )
        request["decks"].append(
            {"id": unit_id, "deck": f"{unit_id}.spice", **unit.get("fields", {})}
        )
    return request


#: The issue's three units: one fallback, a repeated sweep (here one success
#: line on each stream), and a sibling that never fell back.
_SWEEP = {"lines": ["* output: sweep.txt"], "fields": {"outputs": ["sweep.txt"]}}
_UNITS = {
    "sweep": {"stderr": _STDERR_47, **_SWEEP},
    "repeat": {"stdout": _FALLBACK.encode(), "stderr": _STDERR_47, **_SWEEP},
    "control": {"stdout": _CONTROL_STDOUT, "stderr": _CONTROL_STDERR, **_SWEEP},
}


def _rows(report: dict) -> dict[str, dict]:
    return {unit["id"]: unit for unit in report["units"]}


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


# --------------------------------------------------------------------------- #
# The matcher: what counts as a success line
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("streams", "count"),
    [
        ((b"", _STDERR_47), 1),  # the issue's deck
        ((b"", _STDERR_47 * 2), 2),  # its sweep run twice
        ((_FALLBACK.encode(), _FALLBACK.encode()), 2),  # one on each stream
        ((b"\xff\xfe\nTransient op finished successfully\r\n", b""), 1),  # bare, CRLF
        ((_RECOVERED_SINGULAR_MATRIX_LOG.encode(),), 1),  # the corner suite's log
        # A real fallback under a title that quotes it: the note, not the echoes.
        ((_TITLE_ECHO_STDOUT_47, _STDERR_47), 1),
        # So too when a ``.title`` is echoed as written: it is stdout's alone.
        ((_KEPT_TITLE_STDOUT_47, _STDERR_47), 1),
    ],
)
def test_occurrences_count_success_lines_over_all_streams(streams, count):
    assert sim_homotopy.deck_transient_op_diagnostic(*streams) == _recovery(count)


@pytest.mark.parametrize(
    "streams",
    [
        (b"", b""),
        *[
            (log.encode(), b"")
            for log in (_PRIOR, _DYNAMIC, _SOURCE, _SPICE3_TO_SOURCE)
        ],
        *[(b"", log.encode()) for log in _NOT_A_COMPLETED_TRANSIENT_OP],
        (_TITLE_ECHO_STDOUT_47, b""),  # the title above a print table
        (_KEPT_TITLE_STDOUT_47, b""),
        (_CONTROL_STDOUT, _CONTROL_STDERR),
    ],
)
def test_no_success_line_is_no_diagnostic(streams):
    assert sim_homotopy.deck_transient_op_diagnostic(*streams) is None


@pytest.mark.parametrize(
    "log",
    [
        _FALLBACK,
        _FALLBACK.replace("\n", "\r\n"),
        _FALLBACK.upper(),
        f"  {_BARE}\t\nNote:{_BARE}",  # indented, trailing tab, no space, no newline
        _RECOVERED_SINGULAR_MATRIX_LOG,
        _PRIOR + _SOURCE,
        *_NOT_A_COMPLETED_TRANSIENT_OP,
    ],
)
def test_matching_agrees_with_the_corner_matcher(log):
    """The raw-stream pattern is the corner matcher's own line, so a log the
    corner path reports (or does not) reads the same way on a deck unit."""
    corner = sim_homotopy.transient_op_diagnostic(log)
    deck = sim_homotopy.deck_transient_op_diagnostic(log.encode())
    assert (deck is None) == (corner is None)
    if corner is not None:
        assert deck == corner | {
            "occurrences": deck["occurrences"],
            "message": deck["message"],
        }


# --------------------------------------------------------------------------- #
# The runner: the diagnostic on the affected unit, and nothing else changed
# --------------------------------------------------------------------------- #


def test_local_report_marks_only_the_units_that_fell_back(tmp_path):
    request = _write_units(tmp_path, deck_request(tmp_path), _UNITS)

    report = run_local(tmp_path, request)

    rows = _rows(report)
    assert {name: row["diagnostics"] for name, row in rows.items()} == {
        "sweep": [_recovery(1)],
        "repeat": [_recovery(2)],
        "control": [],
    }
    assert (report["status"], report["passed"], report["errored"]) == ("pass", 3, 0)
    for name, row in rows.items():
        unit_dir = tmp_path / "out" / name
        assert (row["status"], row["exit_code"], row["timed_out"]) == ("pass", 0, False)
        # The streams and the output are the engine's bytes, hashed as written.
        for stream in ("stdout", "stderr"):
            written = _UNITS[name].get(stream, b"")
            assert (unit_dir / f"{stream}.bin").read_bytes() == written
            assert row[f"{stream}_sha256"] == _sha256(written)
        assert (unit_dir / "sweep.txt").read_bytes() == _OUTPUT
        assert row["output_sha256"] == {"sweep.txt": _sha256(_OUTPUT)}
        # The record is written from the row: the same evidence, once.
        record = json.loads((unit_dir / "unit.json").read_text(encoding="utf-8"))
        assert record["result"] == row


def test_reporting_a_recovery_changes_nothing_else(tmp_path, monkeypatch):
    """Passing, failing and timed-out units keep their status, exit code,
    failure and timeout diagnostics, streams, outputs and hashes: apart from
    the appended row, the report is the one a runner without it writes."""
    units = {
        **_UNITS,
        "failed": {"stderr": _STDERR_47, "lines": ["* exit: 3"]},
        "hung": {
            "stderr": _STDERR_47,
            "lines": ["* block"],
            "fields": {"timeout_s": 0.5},
        },
    }
    request = _write_units(tmp_path, deck_request(tmp_path), units)
    with monkeypatch.context() as patch:
        patch.setattr(
            sim_homotopy, "deck_transient_op_diagnostic", lambda *streams: None
        )
        before = run_local(tmp_path, request, outdir="before")
    after = run_local(tmp_path, request, outdir="after")

    def comparable(row: dict) -> dict:
        kept = [d for d in row["diagnostics"] if d["code"] != _CODE]
        return {**row, "diagnostics": kept, "duration_s": None}

    assert {
        name: [d["code"] for d in row["diagnostics"]]
        for name, row in _rows(after).items()
    } == {
        "sweep": [_CODE],
        "repeat": [_CODE],
        "control": [],
        "failed": ["engine_exit", "engine_output_tail", _CODE],
        "hung": ["timeout", _CODE],
    }
    assert [comparable(row) for row in after["units"]] == [
        comparable(row) for row in before["units"]
    ]
    assert all(_CODE not in json.dumps(row) for row in before["units"])
    for field in ("status", "unit_count", "passed", "errored", "timed_out"):
        assert after[field] == before[field]
    assert (after["status"], after["errored"], after["timed_out"]) == ("error", 1, 1)
    for name in units:
        for artifact in (
            "stdout.bin",
            "stderr.bin",
            *units[name].get("fields", {}).get("outputs", ()),
        ):
            assert (tmp_path / "after" / name / artifact).read_bytes() == (
                tmp_path / "before" / name / artifact
            ).read_bytes()
        records = [
            json.loads((tmp_path / outdir / name / "unit.json").read_text())
            for outdir in ("before", "after")
        ]
        assert records[0]["key"] == records[1]["key"]
        assert records[0]["output_sha256"] == records[1]["output_sha256"]
        assert comparable(records[0]["result"]) == comparable(records[1]["result"])


def test_resume_reuses_the_recorded_recovery_once(tmp_path):
    request = _write_units(tmp_path, deck_request(tmp_path), _UNITS)
    first = _resume(tmp_path, request)
    records = {
        name: (tmp_path / "out" / name / "unit.json").read_bytes() for name in _UNITS
    }

    for _ in range(2):  # a reused row is never re-derived on top of itself
        again = _resume(tmp_path, request)

        assert [row["resumed"] for row in again["units"]] == [True, True, True]
        assert {name: row["diagnostics"] for name, row in _rows(again).items()} == {
            "sweep": [_recovery(1)],
            "repeat": [_recovery(2)],
            "control": [],
        }
        assert again["status"] == first["status"] == "pass"
        assert records == {
            name: (tmp_path / "out" / name / "unit.json").read_bytes()
            for name in _UNITS
        }


@pytest.mark.parametrize(
    ("unit_ids", "exit_code", "status"),
    [(["sweep", "repeat", "control"], 0, "pass"), (["sweep", "failed"], 4, "error")],
)
def test_cli_exit_code_and_text_are_the_units_own(
    tmp_path, capsys, unit_ids, exit_code, status
):
    """Exit 0 with a recovery on a passing run; exit 4 only for the unit that
    failed. Naming the code in ``options.fail_on_diagnostic`` grades nothing."""
    units = {**_UNITS, "failed": {"stderr": _STDERR_47, "lines": ["* exit: 3"]}}
    request = _write_units(
        tmp_path, deck_request(tmp_path), {name: units[name] for name in unit_ids}
    )
    request["options"]["fail_on_diagnostic"] = [_CODE]
    path = str(write_request(tmp_path, request))
    argv = ["sim", path, "--backend", "local", "-o", str(tmp_path / "out")]

    assert main([*argv, "--format", "json"]) == exit_code
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == status
    assert _rows(report)["sweep"]["status"] == "pass"
    assert _rows(report)["sweep"]["diagnostics"] == [_recovery(1)]

    assert main(argv) == exit_code
    text = capsys.readouterr().out
    assert text.count(f"diagnostic: info {_CODE} - ") == len(unit_ids) - (
        "control" in unit_ids
    )
    assert f"info {_CODE} - {_recovery(1)['message']}" in text


# --------------------------------------------------------------------------- #
# The client: an off-host worker's recovery arrives as the worker reported it
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_recovery_survives_off_host_collection_without_duplication(
    tmp_path, monkeypatch, backend
):
    """The real worker runs the units behind the fake transport; the
    collected report and each collected ``unit.json`` carry its one row, with
    the repeated markers counted, and the control carries none."""
    units = {
        "sweep": {"stderr": _STDERR_47, **_SWEEP},
        "repeat": {"stderr": _STDERR_47 * 2, **_SWEEP},  # ngspice 47: both on stderr
        "control": {"stdout": _CONTROL_STDOUT, "stderr": _CONTROL_STDERR, **_SWEEP},
    }
    if backend == "batch":
        request = _write_units(tmp_path, batch_deck_request(tmp_path), units)
        install_fake_batch(monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"}))
    else:
        request = _write_units(tmp_path, remote_deck_request(tmp_path), units)
        install_fake_remote(monkeypatch, tmp_path)

    report = run_local(tmp_path, request, outdir="collected")

    assert (report["backend"], report["status"]) == (backend, "pass")
    assert (report["passed"], report["errored"]) == (3, 0)
    rows = _rows(report)
    assert {name: row["diagnostics"] for name, row in rows.items()} == {
        "sweep": [_recovery(1)],
        "repeat": [_recovery(2)],
        "control": [],
    }
    for name, row in rows.items():
        unit_dir = tmp_path / "collected" / name
        assert (row["status"], row["exit_code"]) == ("pass", 0)
        stderr = units[name]["stderr"]
        assert (tmp_path / "collected" / row["stderr"]).read_bytes() == stderr
        assert row["stderr_sha256"] == _sha256(stderr)
        assert row["output_sha256"] == {"sweep.txt": _sha256(_OUTPUT)}
        record = json.loads((unit_dir / "unit.json").read_text(encoding="utf-8"))
        assert record["result"]["diagnostics"] == row["diagnostics"]
