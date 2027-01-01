"""Issue #12487: a deck unit whose ngspice streams report a timestep abort
says so on its own report row, whatever its exit code.

In ``-b`` mode ngspice carries on to the next command of a ``.control`` block
after an analysis aborts, so a unit whose transient gave up with ``doAnalyses:
TRAN:  Timestep too small`` exited 0 once a later analysis completed and
passed with ``diagnostics: []``. The runner now appends one
``timestep_too_small`` diagnostic to the affected unit: the time, timestep
and node of the first abort line and the number of such lines over both
streams in ``occurrences``. It is evidence only: the unit's status, exit
code, other diagnostics, streams, outputs and hashes are what they were.

No test here touches the network or a real engine: the engine is
``test_sim_decks_transient_op``'s deterministic stand-in, which writes the
bytes its deck names, and the off-host transports are ``test_sim_decks``'s
fakes, which run the real deck worker. The stream constants marked ngspice 47
are the bytes that engine wrote for the decks their comments give.
"""

from __future__ import annotations

import json

import pytest

from helpers.batch_memory_fakes import install_fake_batch
from klayout_tools import sim, sim_decks_abort
from klayout_tools.cli import main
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
from test_sim_decks_transient_op import (
    _OUTPUT,
    _STDERR_47,
    _SWEEP,
    _recovery,
    _rows,
    _sha256,
    _write_units,
)
from test_sim_homotopy import _NOT_A_COMPLETED_TRANSIENT_OP
from test_sim_transient_startup import (
    _RECOVERED_OP_THEN_ABORT_LOG,
    _STARTUP_ABORT_LOG,
)

_CODE = "timestep_too_small"
_RECOVERY_CODE = "transient_op_recovery"

#: The issue's abort line, as ngspice 47 wrote it.
_LINE = (
    b"doAnalyses: TRAN:  Timestep too small; time = 1e-09, "
    b'timestep = 1.25e-23: trouble with node "x"'
)
_SOLVE_47 = (
    b"Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n\n"
    b"Using SPARSE 1.3 as Direct Linear Solver\n\n"
    b"Initial Transient Solution\n--------------------------\n\n"
    b"Node                                   Voltage\n"
    b"----                                   -------\n"
    b"x                                            0\n"
    b"b1#branch                                    0\n\n\n"
)
_HEAD_47 = b"\nNote: No compatibility mode selected!\n\n\nCircuit: feedback\n\n"
_TAIL_47 = b"Note: Simulation executed from .control section \n"
#: ngspice 47's streams for the issue's ``partial.cir``: a source that feeds
#: back on its own node from 1 ns on, ``tran 10p 2n`` then ``tran 10p 500p``.
#: The first transient aborts at 1 ns, the second completes, the exit is 0.
_PARTIAL_STDOUT_47 = (
    _HEAD_47
    + _SOLVE_47
    + b"No. of Data Rows : 138\n"
    + _SOLVE_47
    + b"No. of Data Rows : 59\n"
    + _TAIL_47
)
_PARTIAL_STDERR_47 = _LINE + b"\n\n\ntran simulation(s) aborted\n"
#: ngspice 47's stdout for the issue's ``clean.cir`` (the short transient
#: alone); its stderr is empty.
_CLEAN_STDOUT_47 = _HEAD_47 + _SOLVE_47 + b"No. of Data Rows : 59\n" + _TAIL_47
#: ngspice 47's stdout for a healthy deck *titled* with the abort line that
#: prints a ``dc`` sweep: the title after ``Circuit:`` and, lowercased, alone
#: on a line above the table. Its stderr is empty.
_TITLE_ECHO_STDOUT_47 = (
    b"\nNote: No compatibility mode selected!\n\n\n"
    b"Circuit: " + _LINE.lower() + b"\n\n"
    b"Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n\n"
    b"Using SPARSE 1.3 as Direct Linear Solver\n\n"
    b"No. of Data Rows : 3\n" + _LINE.lower() + b"\n"
    b"DC transfer characteristic  Fri Jan  1 12:51:12  2027\n"
    + b"-" * 80
    + b"\nIndex   v-sweep         v(x)            \n"
    + b"-" * 80
    + b"\n0\t1.000000e+00\t1.000000e+00\t\n1\t2.000000e+00\t2.000000e+00\t\n"
    b"2\t3.000000e+00\t3.000000e+00\t\n" + _TAIL_47
)
#: ngspice 47's stderr once a ``dc`` sweep follows the aborted transient on
#: the issue's circuit: the sweep's operating point is not found either, and
#: it aborts with the same phrase and no time.
_DC_LINE = b'doAnalyses: DC:  Timestep too small;  v1 = 2: trouble with node "x"'
_DC_ABORT_STDERR_47 = (
    b"Note: Starting dynamic gmin stepping\n"
    b"Warning: Dynamic gmin stepping failed\n"
    b"Note: Starting true gmin stepping\n"
    b"Warning: True gmin stepping failed\n"
    b"Note: Starting source stepping\n"
    b"Warning: source stepping failed\n"
    b"Note: Transient op started\n"
    b"Error: Transient op failed, timestep too small\n\n\n"
    b"Error: The operating point could not be simulated successfully.\n"
    b"    Any of the following steps may fail.!\n\n"
    + _DC_LINE
    + b"\n\n\ndc simulation(s) aborted\n"
)
#: Two of the progress records ngspice 47 writes to stdout during a
#: transient. Each ends with a bare carriage return, so an abort line written
#: to the same stream follows one with no newline between them.
_PROGRESS_47 = b" Reference value :  9.38765e-10\r Reference value :  1.00000e-09\r"


#: Other abort lines: a hierarchical branch, a transient that never left its
#: initial timepoint, and one that blames no node (both from the corner suite).
_BRANCH_LINE = (
    b"doAnalyses: TRAN:  Timestep too small; time = 2.5e-08, "
    b'timestep = 5e-23: trouble with node "x1.v2#branch"'
)
_STARTUP_LINE = (
    b"doAnalyses: TRAN:  Timestep too small; initial timepoint: cause unrecorded."
)
_NODELESS_LINE = (
    b"doAnalyses: TRAN:  Timestep too small; time = 5e-12, "
    b"timestep = 5e-25: cause unrecorded."
)


def _abort(
    count: int = 1,
    line: bytes = _LINE,
    time_s: float | None = 1e-09,
    timestep_s: float | None = 1.25e-23,
    node: str | None = "x",
) -> dict:
    detail = f" at time = {time_s:g} s" if time_s is not None else ""
    if node is not None:
        detail += f' (trouble with node "{node}")'
    if detail and count > 1:
        detail = ", the first" + detail
    return {
        "severity": "error",
        "code": _CODE,
        "time_s": time_s,
        "timestep_s": timestep_s,
        "node": node,
        "occurrences": count,
        "message": f"ngspice aborted {count} analys{'e' if count > 1 else 'i'}s "
        f"with a timestep too small{detail}; an aborted analysis has no results "
        "past its abort, and the unit's status reports only how the engine "
        f"exited (engine log: {line.decode()})",
    }


# --------------------------------------------------------------------------- #
# The matcher: what counts as an abort line, and what it says
# --------------------------------------------------------------------------- #


def test_the_issues_abort_is_identified_at_1_ns_on_node_x():
    found = sim_decks_abort.diagnostic(_PARTIAL_STDERR_47, _PARTIAL_STDOUT_47)

    assert found == _abort(1)
    assert (found["time_s"], found["node"], found["occurrences"]) == (1e-9, "x", 1)
    assert found["message"] == (
        "ngspice aborted 1 analysis with a timestep too small at time = 1e-09 s "
        '(trouble with node "x"); an aborted analysis has no results past its '
        "abort, and the unit's status reports only how the engine exited "
        "(engine log: doAnalyses: TRAN:  Timestep too small; time = 1e-09, "
        'timestep = 1.25e-23: trouble with node "x")'
    )


@pytest.mark.parametrize(
    ("streams", "expected"),
    [
        # The failed transient run twice before the one that completes.
        ((_PARTIAL_STDERR_47 * 2, _PARTIAL_STDOUT_47), _abort(2)),
        ((b"", _PARTIAL_STDERR_47), _abort(1)),  # on the other stream
        ((_PARTIAL_STDERR_47, _PARTIAL_STDERR_47), _abort(2)),  # one on each
        # After a progress record's bare carriage return, on one stream.
        ((b"", _PROGRESS_47 + _PARTIAL_STDERR_47), _abort(1)),
        # Indented, CRLF, a hierarchical branch, beside bytes that are not UTF-8.
        (
            (b"\xff\xfe\r\n  " + _BRANCH_LINE + b"\r\n",),
            _abort(1, _BRANCH_LINE, 2.5e-08, 5e-23, "x1.v2#branch"),
        ),
        # A real abort under a title that quotes it: the report, not the echoes.
        ((_PARTIAL_STDERR_47, _TITLE_ECHO_STDOUT_47), _abort(1)),
        # The first line is the one described; a sweep's abort names no time.
        ((_PARTIAL_STDERR_47 + _DC_ABORT_STDERR_47,), _abort(2)),
        ((_DC_ABORT_STDERR_47,), _abort(1, _DC_LINE, None, None, None)),
        # A transient that never left its initial timepoint.
        ((_STARTUP_ABORT_LOG.encode(),), _abort(1, _STARTUP_LINE, None, None, None)),
        # A recovered operating point, then an abort that blames no node.
        (
            (_RECOVERED_OP_THEN_ABORT_LOG.encode(),),
            _abort(1, _NODELESS_LINE, 5e-12, 5e-25, None),
        ),
    ],
)
def test_abort_lines_are_counted_and_the_first_described(streams, expected):
    assert sim_decks_abort.diagnostic(*streams) == expected


@pytest.mark.parametrize(
    "streams",
    [
        (b"", b""),
        (b"", _CLEAN_STDOUT_47),  # the issue's clean sibling
        (b"", _TITLE_ECHO_STDOUT_47),  # a title quoting the failure text
        (_LINE.lower() + b"\n", b""),  # not spelled as the engine reports it
        (_STDERR_47, b""),  # stepping warnings, then a successful recovery
        # A transient op that failed, without the analysis's own report.
        (_NOT_A_COMPLETED_TRANSIENT_OP[0].encode(), b""),
        (b"doAnalyses: iteration limit reached\n", b""),  # not a timestep abort
        (b"Error: see doAnalyses: TRAN:  Timestep too small above\n", b""),
        # A title the engine kept as written, and its echo above a table.
        (b"Circuit: " + _LINE + b"\n" + _LINE + b"\n", b""),
    ],
)
def test_no_abort_line_is_no_diagnostic(streams):
    assert sim_decks_abort.diagnostic(*streams) is None


@pytest.mark.parametrize(
    "log",
    [
        _PARTIAL_STDERR_47.decode(),
        (_PARTIAL_STDERR_47 * 2).decode(),
        _DC_ABORT_STDERR_47.decode(),
        _STARTUP_ABORT_LOG,
        _RECOVERED_OP_THEN_ABORT_LOG,
    ],
)
def test_fields_agree_with_the_corner_classifier(log):
    """The time, timestep and node are read by the corner path's own pattern,
    so one abort line reads the same on a corner and on a deck unit."""
    (corner,) = [d for d in sim.classify_diagnostics(log) if d["code"] == _CODE]
    deck = sim_decks_abort.diagnostic(log.encode())

    assert deck is not None
    for field in ("severity", "code", "time_s", "timestep_s", "node"):
        assert deck[field] == corner[field]


def test_a_very_long_abort_line_is_quoted_bounded():
    line = _LINE + b' and "' + b"n" * 5000 + b'"'

    found = sim_decks_abort.diagnostic(line + b"\n")

    assert (found["time_s"], found["node"], found["occurrences"]) == (1e-9, "x", 1)
    assert found["message"].endswith(f"(engine log: {line.decode()[:400]})")


# --------------------------------------------------------------------------- #
# The runner: the diagnostic on the affected unit, and nothing else changed
# --------------------------------------------------------------------------- #

#: The issue's two units, the failed transient repeated, and a control that
#: holds everything the acceptance criteria list as *not* an abort: a title
#: quoting the line and stepping warnings that ended in a recovery.
_UNITS = {
    "partial": {"stdout": _PARTIAL_STDOUT_47, "stderr": _PARTIAL_STDERR_47, **_SWEEP},
    "clean": {"stdout": _CLEAN_STDOUT_47, **_SWEEP},
    "repeat": {
        "stdout": _PARTIAL_STDOUT_47,
        "stderr": _PARTIAL_STDERR_47 * 2,
        **_SWEEP,
    },
    "control": {"stdout": _TITLE_ECHO_STDOUT_47, "stderr": _STDERR_47, **_SWEEP},
}
_EXPECTED = {
    "partial": [_abort(1)],
    "clean": [],
    "repeat": [_abort(2)],
    "control": [_recovery(1)],  # the recovery evidence is still there
}


def test_local_report_marks_only_the_units_that_aborted(tmp_path):
    request = _write_units(tmp_path, deck_request(tmp_path), _UNITS)

    report = run_local(tmp_path, request)

    rows = _rows(report)
    assert {name: row["diagnostics"] for name, row in rows.items()} == _EXPECTED
    assert (report["status"], report["passed"], report["errored"]) == ("pass", 4, 0)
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


def test_reporting_an_abort_changes_nothing_else(tmp_path, monkeypatch):
    """Passing, failing and timed-out units keep their status, exit code,
    failure and timeout diagnostics, recovery note, streams, outputs and
    hashes: apart from the appended row, the report is the one a runner
    without it writes."""
    units = {
        "partial": _UNITS["partial"],
        "clean": _UNITS["clean"],
        "recovered": {"stderr": _STDERR_47 + _PARTIAL_STDERR_47, **_SWEEP},
        "failed": {"stderr": _PARTIAL_STDERR_47, "lines": ["* exit: 1"]},
        "hung": {
            "stderr": _PARTIAL_STDERR_47,
            "lines": ["* block"],
            "fields": {"timeout_s": 0.5},
        },
    }
    request = _write_units(tmp_path, deck_request(tmp_path), units)
    with monkeypatch.context() as patch:
        patch.setattr(sim_decks_abort, "diagnostic", lambda *streams: None)
        before = run_local(tmp_path, request, outdir="before")
    after = run_local(tmp_path, request, outdir="after")

    def comparable(row: dict) -> dict:
        kept = [d for d in row["diagnostics"] if d["code"] != _CODE]
        return {**row, "diagnostics": kept, "duration_s": None}

    assert {
        name: [d["code"] for d in row["diagnostics"]]
        for name, row in _rows(after).items()
    } == {
        "partial": [_CODE],
        "clean": [],
        "recovered": [_CODE, _RECOVERY_CODE],
        "failed": ["engine_exit", "engine_output_tail", _CODE],
        "hung": ["timeout", _CODE],
    }
    assert [comparable(row) for row in after["units"]] == [
        comparable(row) for row in before["units"]
    ]
    assert all(_CODE not in json.dumps(row) for row in before["units"])
    assert {name: row["status"] for name, row in _rows(after).items()} == {
        "partial": "pass",
        "clean": "pass",
        "recovered": "pass",
        "failed": "error",
        "hung": "timeout",
    }
    assert (_rows(after)["failed"]["exit_code"], _rows(after)["hung"]["timed_out"]) == (
        1,
        True,
    )
    for field in ("status", "unit_count", "passed", "errored", "timed_out"):
        assert after[field] == before[field]
    assert (after["status"], after["passed"], after["errored"], after["timed_out"]) == (
        "error",
        3,
        1,
        1,
    )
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


def test_resume_reuses_the_recorded_abort_once(tmp_path):
    request = _write_units(tmp_path, deck_request(tmp_path), _UNITS)
    first = _resume(tmp_path, request)
    records = {
        name: (tmp_path / "out" / name / "unit.json").read_bytes() for name in _UNITS
    }

    for _ in range(2):  # a reused row is never re-derived on top of itself
        again = _resume(tmp_path, request)

        assert [row["resumed"] for row in again["units"]] == [True] * len(_UNITS)
        assert {
            name: row["diagnostics"] for name, row in _rows(again).items()
        } == _EXPECTED
        assert again["status"] == first["status"] == "pass"
        assert records == {
            name: (tmp_path / "out" / name / "unit.json").read_bytes()
            for name in _UNITS
        }


@pytest.mark.parametrize(
    ("unit_ids", "exit_code", "status", "counts"),
    [
        (["partial", "clean"], 0, "pass", (2, 0)),  # the issue's request
        (["partial", "failed"], 4, "error", (1, 1)),
    ],
)
def test_cli_exit_code_and_text_are_the_units_own(
    tmp_path, capsys, unit_ids, exit_code, status, counts
):
    """Exit 0 with an abort on a passing run; exit 4 only for the unit whose
    engine failed. Naming the code in ``options.fail_on_diagnostic`` grades
    nothing on a deck list."""
    units = {**_UNITS, "failed": {"stderr": _PARTIAL_STDERR_47, "lines": ["* exit: 1"]}}
    request = _write_units(
        tmp_path, deck_request(tmp_path), {name: units[name] for name in unit_ids}
    )
    request["options"]["fail_on_diagnostic"] = [_CODE]
    path = str(write_request(tmp_path, request))
    argv = ["sim", path, "--backend", "local", "-o", str(tmp_path / "out")]

    assert main([*argv, "--format", "json"]) == exit_code
    report = json.loads(capsys.readouterr().out)
    assert (report["status"], report["passed"], report["errored"]) == (status, *counts)
    assert _rows(report)["partial"]["status"] == "pass"
    assert _rows(report)["partial"]["exit_code"] == 0
    assert _rows(report)["partial"]["diagnostics"] == [_abort(1)]
    if "clean" in unit_ids:
        assert _rows(report)["clean"]["diagnostics"] == []
    else:
        failed = _rows(report)["failed"]
        assert (failed["status"], failed["exit_code"]) == ("error", 1)
        assert failed["diagnostics"][0]["code"] == "engine_exit"
        assert failed["diagnostics"][-1] == _abort(1)

    assert main(argv) == exit_code
    text = capsys.readouterr().out
    assert text.count(f"diagnostic: error {_CODE} - ") == len(unit_ids) - (
        "clean" in unit_ids
    )
    assert f"error {_CODE} - {_abort(1)['message']}" in text


# --------------------------------------------------------------------------- #
# The client: an off-host worker's abort arrives as the worker reported it
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_abort_survives_off_host_collection_without_duplication(
    tmp_path, monkeypatch, backend
):
    """The real worker runs the units behind the fake transport; the
    collected report and each collected ``unit.json`` carry its one row, with
    the repeated aborts counted, and the clean and control units carry none."""
    if backend == "batch":
        request = _write_units(tmp_path, batch_deck_request(tmp_path), _UNITS)
        install_fake_batch(monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"}))
    else:
        request = _write_units(tmp_path, remote_deck_request(tmp_path), _UNITS)
        install_fake_remote(monkeypatch, tmp_path)

    report = run_local(tmp_path, request, outdir="collected")

    assert (report["backend"], report["status"]) == (backend, "pass")
    assert (report["passed"], report["errored"]) == (4, 0)
    rows = _rows(report)
    assert {name: row["diagnostics"] for name, row in rows.items()} == _EXPECTED
    for name, row in rows.items():
        unit_dir = tmp_path / "collected" / name
        assert (row["status"], row["exit_code"]) == ("pass", 0)
        for stream in ("stdout", "stderr"):
            written = _UNITS[name].get(stream, b"")
            assert (tmp_path / "collected" / row[stream]).read_bytes() == written
            assert row[f"{stream}_sha256"] == _sha256(written)
        assert row["output_sha256"] == {"sweep.txt": _sha256(_OUTPUT)}
        record = json.loads((unit_dir / "unit.json").read_text(encoding="utf-8"))
        assert record["result"]["diagnostics"] == row["diagnostics"]
