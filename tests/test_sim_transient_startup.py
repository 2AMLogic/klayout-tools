"""Transient startup failure after source stepping (issue #9182).

``Timestep too small`` ends two failures that the ``timestep_too_small`` code
cannot tell apart: a transient that ran and then gave up, and one that never
started because ngspice could not find its initial operating point. These
tests pin that only the second gets the startup message. The request helpers
are shared with ``tests/test_sim.py``, which cannot grow under the file-size
ratchet.

The captured logs are the ``-o`` logs of ``ngspice -b`` on the decks named
beside them, run on ngspice 47 (creation date 2026-11-13, the reported fleet
build). Per-iteration error lines, the ``Last Node Voltages`` tables, the
timing footer, trailing whitespace and, except in ``_STARTUP_ABORT_LOG``,
blank lines are elided.
"""

from __future__ import annotations

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim, sim_transient_startup
from test_sim import (
    _RECOVERED_SINGULAR_MATRIX_LOG,
    _TIMESTEP_ABORT_LOG,
    _write_body,
    _write_request,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

#: A model's thermal limiter rejecting a NaN. Runs that then converge print
#: it too, so on its own it says nothing about the outcome.
_THERMAL_NAN_WARNING = (
    "The temperature limiting function received NaN.\n"
    "Please check your power dissipation and improve your heat sink Rth!\n"
    "    This message will be shown only once.\n"
)

#: The terminal sequence a fleet unit reported (issue #9182), quoted verbatim
#: there: on ngspice 47 a self-heated VBIC oscillator deck no longer finds its
#: initial operating point. The byte-identical deck started on ngspice 46 with
#: no stepping at all.
_REPORTED_LOG = (
    "Using SPARSE 1.3 as Direct Linear Solver\n"
    "Note: Starting dynamic gmin stepping\n"
    "\n" + _THERMAL_NAN_WARNING + "\n"
    "Warning: Dynamic gmin stepping failed\n"
    "Note: Starting true gmin stepping\n"
    "Warning: True gmin stepping failed\n"
    "Note: Starting source stepping\n"
    "Warning: source stepping failed\n"
    "Note: Transient op started\n"
    "Error: Transient op failed, timestep too small\n"
)

#: ngspice's narration once every stepping method has failed and the fallback
#: iteration cannot find the operating point either: the startup failure.
_ALL_STEPPING_FAILED = (
    "Note: Starting dynamic gmin stepping\nWarning: Dynamic gmin stepping failed\n"
    "Note: Starting true gmin stepping\nWarning: True gmin stepping failed\n"
    "Note: Starting source stepping\nWarning: source stepping failed\n"
    "Note: Transient op started\nError: Transient op failed, timestep too small\n"
)

#: The kept ``ngspice.log`` of ``klt sim`` on a body whose operating point no
#: stepping method finds (``V1 in 0 1``, ``B1 out 0 V = sqrt(-v(in))``,
#: ``R1 out 0 1k``; ``tran 1p 20p``), blank lines as logged. ngspice 42 ends
#: the same way, one wording apart (``Transient solution failed -``).
_STARTUP_ABORT_LOG = (
    (
        "\n"
        "Note: No compatibility mode selected!\n\n\n"
        "Circuit: * klt sim -- generated corner deck, do not edit\n\n"
        "Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n\n"
        "Using SPARSE 1.3 as Direct Linear Solver\n"
    )
    + _ALL_STEPPING_FAILED
    + (
        "\n\n"
        "Error: The operating point could not be simulated successfully.\n"
        "    Any of the following steps may fail.!\n\n\n"
        "Error: Finding the operating point for transient simulation failed\n\n"
        "No. of Data Rows : 0\n"
        "doAnalyses: TRAN:  Timestep too small; initial timepoint: cause unrecorded.\n"
        "\n\n"
        "tran simulation(s) aborted\nngspice-47 done\n"
    )
)

#: The startup deck with ``.op`` before ``.tran 1p 20p``: a deck-card run
#: prints one banner, and each analysis fails to find an operating point.
_TWO_ANALYSIS_STARTUP_ABORT_LOG = (
    (
        "Circuit: * two-analysis startup failure probe: op then tran, both fail to "
        "find an operating point\n"
        "Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n"
        "Using SPARSE 1.3 as Direct Linear Solver\n"
    )
    + _ALL_STEPPING_FAILED
    + (
        "Error: The operating point could not be simulated successfully.\n"
        "    Any of the following steps may fail.!\n"
        "DC solution failed -\n"
    )
    + _ALL_STEPPING_FAILED
    + (
        "Error: The operating point could not be simulated successfully.\n"
        "    Any of the following steps may fail.!\n"
        "Error: Finding the operating point for transient simulation failed\n"
        "No. of Data Rows : 0\n"
        "doAnalyses: TRAN:  Timestep too small; initial timepoint: cause unrecorded.\n"
        "run simulation(s) aborted\n"
    )
)

#: The startup deck with ``.options srcsteps=0``: ngspice skips source stepping,
#: so the terminal line arrives with no ``source stepping failed`` of its own.
_NO_SOURCE_STEPPING_LOG = (
    "Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n"
    "Using SPARSE 1.3 as Direct Linear Solver\n"
    "Note: Starting dynamic gmin stepping\nWarning: Dynamic gmin stepping failed\n"
    "Note: Starting true gmin stepping\nWarning: True gmin stepping failed\n"
    "Note: Transient op started\nError: Transient op failed, timestep too small\n"
    "run simulation(s) aborted\n"
)

#: ``.op`` then ``.tran 1p 20p uic`` on a capacitor-only node and a source
#: that turns NaN after 5 ps (``C1 flo 0 1n``, ``V1 in 0 1``,
#: ``B1 out 0 V = sqrt(5p - time) * v(in)``, ``R1 out 0 1k``). The ``.op``
#: recovers from failed source stepping; the transient skips the operating
#: point, runs, and aborts at a positive time.
_RECOVERED_OP_THEN_ABORT_LOG = (
    "Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n"
    "Using SPARSE 1.3 as Direct Linear Solver\n"
    "Warning: singular matrix:  check node flo\n"
    "Note: Starting dynamic gmin stepping\nWarning: Dynamic gmin stepping failed\n"
    "Note: Starting true gmin stepping\nWarning: True gmin stepping failed\n"
    "Note: Starting source stepping\nWarning: source stepping failed\n"
    "Note: Transient op started\nNote: Transient op finished successfully\n"
    "No. of Data Rows : 1\n"
    "Operating point simulation skipped by 'uic',\n"
    "  now using transient initial conditions.\n"
    "No. of Data Rows : 59\n"
    "doAnalyses: TRAN:  Timestep too small; time = 5e-12, timestep = 5e-25: "
    "cause unrecorded.\n"
    "run simulation(s) aborted\n"
)

#: ``analysis_steps`` on the capacitor-only body with ``Vg g 0 0`` and
#: ``B1 out 0 V = sqrt(-v(in) * v(g))``: step ``op0`` solves the ``.op`` and
#: recovers from failed source stepping; step ``tran1`` alters ``Vg`` to 1
#: and its ``tran 1p 20p`` fails at startup.
_STEPS_RECOVERED_THEN_STARTUP_LOG = (
    "Circuit: * klt sim -- generated corner deck, do not edit\n"
    "klt_step_begin 0 unknown1\n"
    "Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n"
    "Using SPARSE 1.3 as Direct Linear Solver\n"
    "Warning: singular matrix:  check node flo\n"
    "Note: Starting dynamic gmin stepping\nWarning: Dynamic gmin stepping failed\n"
    "Note: Starting true gmin stepping\nWarning: True gmin stepping failed\n"
    "Note: Starting source stepping\nWarning: source stepping failed\n"
    "Note: Transient op started\nNote: Transient op finished successfully\n"
    "No. of Data Rows : 1\nklt_step_end 0 op1\nop0__vout = 0.000000e+00\n"
    "klt_step_begin 1 unknown2\n"
    "Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n"
    "Using SPARSE 1.3 as Direct Linear Solver\n"
    "Note: Starting dynamic gmin stepping\nWarning: Dynamic gmin stepping failed\n"
    "Note: Starting true gmin stepping\nWarning: singular matrix:  check node flo\n"
    "Warning: True gmin stepping failed\n"
    "Note: Starting source stepping\nWarning: source stepping failed\n"
    "Note: Transient op started\nError: Transient op failed, timestep too small\n"
    "Error: The operating point could not be simulated successfully.\n"
    "    Any of the following steps may fail.!\n"
    "Error: Finding the operating point for transient simulation failed\n"
    "No. of Data Rows : 0\n"
    "doAnalyses: TRAN:  Timestep too small; initial timepoint: cause unrecorded.\n"
    "tran simulation(s) aborted\nklt_step_end 1 tran2\n"
    "Error: scale vector time, frequency or dc has no data.\n"
    " meas tran m1 find v(out) at=5p failed!\n"
    "Warning from checkvalid: vector m1 is not available or has zero length.\n"
    'Error: RHS "m1" invalid\n'
    "Warning from checkvalid: vector tran1__m1 is not available or has zero "
    "length.\n"
    "ngspice-47 done\n"
)

#: The ``timestep_too_small`` message as it was before issue #9182.
_GENERIC_MESSAGE = (
    "ngspice aborted the transient: timestep too small{detail}; no results "
    "exist past the abort, so measurements beyond it produce no value "
    "(engine log: {raw})."
)


_SOLVER_LINE = "Using SPARSE 1.3 as Direct Linear Solver\n"


def _with_thermal_nan(log: str) -> str:
    """``log`` with a model's thermal NaN warning printed during its solve."""
    return log.replace(_SOLVER_LINE, _SOLVER_LINE + _THERMAL_NAN_WARNING, 1)


def _request(tmp_path, request: dict) -> str:
    _write_body(tmp_path)
    request["netlist"] = "body.spice"
    return str(_write_request(tmp_path, request))


@pytest.mark.parametrize(
    "log",
    [_REPORTED_LOG, _STARTUP_ABORT_LOG, _TWO_ANALYSIS_STARTUP_ABORT_LOG],
    ids=["reported", "klt-log", "two-analyses"],
)
def test_classify_diagnostics_names_the_transient_startup_failure(log):
    # Both codes stay, both at `error`; only the timestep message learns to
    # say that the transient never started.
    timestep, nonconvergence = sim.classify_diagnostics(log)

    assert timestep["code"] == "timestep_too_small"
    assert nonconvergence["code"] == "nonconvergence"
    assert timestep["severity"] == nonconvergence["severity"] == "error"
    assert timestep["message"].startswith("ngspice aborted the transient at startup")
    assert "initial operating point was not found" in timestep["message"]
    assert (
        "(engine log: Warning: source stepping failed; Error: Transient op "
        "failed, timestep too small)" in timestep["message"]
    )
    assert "`environment.engine_build`" in timestep["message"]
    assert "known to start" in timestep["message"]
    # The structured evidence stays in place: `null` on each part, since
    # ngspice's startup line carries no time, timestep or node.
    assert (timestep["time_s"], timestep["timestep_s"], timestep["node"]) == (
        None,
        None,
        None,
    )


def test_classify_diagnostics_positive_time_abort_keeps_its_message():
    (timestep,) = sim.classify_diagnostics(_TIMESTEP_ABORT_LOG)
    singular, later, nonconvergence = sim.classify_diagnostics(
        _RECOVERED_OP_THEN_ABORT_LOG
    )

    # The issue #2918 abort: a culprit node at a positive time.
    assert timestep["message"] == _GENERIC_MESSAGE.format(
        detail=' at time = 1.0001e-09 s (trouble with node "vctl#branch")',
        raw="doAnalyses: TRAN:  Timestep too small; time = 1.0001e-09, "
        'timestep = 5e-23: trouble with node "vctl#branch"',
    )
    assert timestep["time_s"] == pytest.approx(1.0001e-09)
    assert timestep["node"] == "vctl#branch"
    # An earlier analysis's stepping failed and recovered; the transient ran
    # and gave up at 5 ps with no culprit node.
    assert [d["code"] for d in (singular, later, nonconvergence)] == [
        "singular_matrix",
        "timestep_too_small",
        "nonconvergence",
    ]
    assert "5e-12" in later["message"]
    assert (later["time_s"], later["timestep_s"], later["node"]) == (
        pytest.approx(5e-12),
        pytest.approx(5e-25),
        None,
    )
    for diagnostic in (timestep, later):
        assert "startup" not in diagnostic["message"]
        assert "Transient op" not in diagnostic["message"]


def test_classify_diagnostics_first_abort_wins_over_a_later_startup_failure():
    # One diagnostic per code, and it describes the first `Timestep too small`
    # line: an earlier abort keeps its time and node even when a later
    # analysis in the same log failed at startup.
    timestep, _ = sim.classify_diagnostics(_TIMESTEP_ABORT_LOG + _STARTUP_ABORT_LOG)

    assert timestep["time_s"] == pytest.approx(1.0001e-09)
    assert timestep["node"] == "vctl#branch"
    assert "startup" not in timestep["message"]


def test_classify_diagnostics_startup_line_without_source_stepping_is_generic():
    # `.options srcsteps=0`: this transient failed at startup too, but the
    # log block does not say source stepping was tried, so the message claims
    # no more than the log does.
    (timestep, _) = sim.classify_diagnostics(_NO_SOURCE_STEPPING_LOG)

    assert timestep["severity"] == "error"
    assert timestep["message"] == _GENERIC_MESSAGE.format(
        detail="", raw="Error: Transient op failed, timestep too small"
    )


@pytest.mark.parametrize(
    "boundary",
    [
        # A control-script run prints the banner again for each analysis.
        "Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n" + _SOLVER_LINE,
        # A deck-card run prints it once; the found operating point ends the
        # earlier analysis instead.
        "Note: Transient op started\nNote: Transient op finished successfully\n",
    ],
    ids=["banner", "op-finished"],
)
def test_classify_diagnostics_earlier_stepping_is_not_borrowed(boundary):
    # The `.options srcsteps=0` capture above, preceded by an analysis that
    # logged `source stepping failed` and then ended: the earlier
    # analysis's line is not evidence for the later startup failure.
    log = (
        "Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n"
        "Warning: source stepping failed\n" + boundary
    ) + _NO_SOURCE_STEPPING_LOG.partition(_SOLVER_LINE)[2]

    (timestep, _) = sim.classify_diagnostics(log)

    assert timestep["code"] == "timestep_too_small"
    assert "startup" not in timestep["message"]


@pytest.mark.parametrize("thermal_nan", [False, True], ids=["plain", "thermal-nan"])
def test_classify_diagnostics_recovered_stepping_has_no_startup_diagnosis(
    thermal_nan,
):
    # ngspice falls back to the plain iteration when every stepping method
    # fails, and that fallback can converge (issue #205's captured log). With
    # or without a model's thermal NaN warning beside it, no
    # `timestep_too_small` exists to enrich.
    log = _RECOVERED_SINGULAR_MATRIX_LOG
    if thermal_nan:
        log = _with_thermal_nan(log)

    diagnostics = sim.classify_diagnostics(log)

    assert [d["code"] for d in diagnostics] == ["singular_matrix", "nonconvergence"]
    assert not any("startup" in d["message"] for d in diagnostics)


def test_startup_module_quotes_its_evidence_and_falls_back():
    log = _TWO_ANALYSIS_STARTUP_ABORT_LOG
    match = sim._TIMESTEP_TOO_SMALL_RE.search(log)

    assert sim_transient_startup.startup_failure(log, match.start()) == (
        "Warning: source stepping failed",
        "Error: Transient op failed, timestep too small",
    )
    assert sim_transient_startup.startup_failure(_TIMESTEP_ABORT_LOG, 0) is None
    # No match at all (defensive): the generic message, hint included.
    bare = sim_transient_startup.abort_message(
        "log", None, " raw line ", where="", culprit="", hint=" hint."
    )
    assert bare == _GENERIC_MESSAGE.format(detail="", raw="raw line") + " hint."


def test_trnoise_note_follows_only_the_ordinary_abort(tmp_path):
    noisy = tmp_path / "noisy.spice"
    noisy.write_text("Vn n 0 trnoise(1m 1n 0 0)\n")

    (ordinary,) = sim.classify_diagnostics(_TIMESTEP_ABORT_LOG, str(noisy))
    (startup, _) = sim.classify_diagnostics(_STARTUP_ABORT_LOG, str(noisy))

    assert "trnoise()" in ordinary["message"]
    assert "trnoise" not in startup["message"]


def test_run_sim_stubbed_transient_startup_failure_report(tmp_path, monkeypatch):
    # The whole point of #9182: from the report alone, "the deck does not
    # start on this engine" reads differently from "the circuit does not
    # converge" -- without a new code or a severity change.
    request = _request(
        tmp_path,
        {
            "analysis": {"kind": "tran", "args": "1p 20p"},
            "measurements": [
                {"name": "m1", "spice": ".meas tran m1 find v(out) at=5p"},
                {"name": "m2", "spice": ".meas tran m2 find v(out) at=9p"},
            ],
        },
    )
    _stub_subprocess_run(monkeypatch, log_text=_STARTUP_ABORT_LOG)

    report = sim.run_sim(request)

    assert report["status"] == "error"
    (corner,) = report["corners"]
    assert corner["status"] == "error"
    by_code = {d["code"]: d for d in corner["diagnostics"]}
    assert by_code["timestep_too_small"]["message"].startswith(
        "ngspice aborted the transient at startup"
    )
    assert by_code["nonconvergence"]["severity"] == "error"
    assert by_code["analysis_aborted"]["severity"] == "error"
    assert [m["value"] for m in corner["measurements"]] == [None, None]
    counts = report["diagnostic_counts"]["by_code"]
    assert counts["timestep_too_small"] == counts["nonconvergence"] == 1


def test_run_sim_stubbed_recovered_stepping_with_thermal_nan_passes(
    tmp_path, monkeypatch
):
    # The thermal NaN warning is printed by runs that then converge; with the
    # operating point recovered there is no `timestep_too_small` at all.
    request = _request(
        tmp_path,
        {
            "analysis": {"kind": "tran", "args": "1n 10n"},
            "measurements": [
                {
                    "name": "vout_meas",
                    "spice": ".meas tran vout_meas FIND v(out) AT=8n",
                    "limits": {"min": 0.9, "max": 1.1},
                }
            ],
        },
    )
    _stub_subprocess_run(
        monkeypatch, log_text=_with_thermal_nan(_RECOVERED_SINGULAR_MATRIX_LOG)
    )

    report = sim.run_sim(request)

    assert report["status"] == "pass"
    (corner,) = report["corners"]
    by_code = {d["code"]: d for d in corner["diagnostics"]}
    assert "timestep_too_small" not in by_code
    assert by_code["nonconvergence"]["severity"] == "warning"
    assert not any("startup" in d["message"] for d in corner["diagnostics"])


def test_run_sim_stubbed_later_step_startup_failure_names_that_step(
    tmp_path, monkeypatch
):
    # A recovered first step and a second step that fails at startup: the
    # second step is named, and the first step's own result keeps its value.
    request = _request(
        tmp_path,
        {
            "analysis_steps": [
                {
                    "name": "op0",
                    "analysis": {"kind": "op", "args": ""},
                    "measurements": [{"name": "vout", "expr": "v(out)", "unit": "V"}],
                },
                {
                    "name": "tran1",
                    "analysis": {"kind": "tran", "args": "1p 20p"},
                    "measurements": [
                        {"name": "m1", "spice": ".meas tran m1 find v(out) at=5p"}
                    ],
                },
            ]
        },
    )
    _stub_subprocess_run(monkeypatch, log_text=_STEPS_RECOVERED_THEN_STARTUP_LOG)

    report = sim.run_sim(request)

    assert report["status"] == "error"
    (corner,) = report["corners"]
    by_code = {d["code"]: d for d in corner["diagnostics"]}
    assert by_code["timestep_too_small"]["message"].startswith(
        "ngspice aborted the transient at startup"
    )
    values = {m["name"]: (m["value"], m["status"]) for m in corner["measurements"]}
    assert values == {"op0.vout": (0.0, "pass"), "tran1.m1": (None, "error")}


@_SKIP_NO_NGSPICE
def test_integration_transient_startup_failure_names_the_phase(tmp_path):
    # The reported failure on a real engine (verified on ngspice 42 and 47):
    # the report alone says the transient never started.
    (tmp_path / "startup.spice").write_text(
        "V1 in 0 1\nB1 out 0 V = sqrt(-v(in))\nR1 out 0 1k\n"
    )
    request = _write_request(
        tmp_path,
        {
            "netlist": "startup.spice",
            "analysis": {"kind": "tran", "args": "1p 20p"},
            "measurements": [
                {"name": "m1", "spice": ".meas tran m1 find v(out) at=5p"}
            ],
        },
    )

    report = sim.run_sim(str(request))

    (corner,) = report["corners"]
    by_code = {d["code"]: d for d in corner["diagnostics"]}
    assert report["status"] == corner["status"] == "error"
    assert by_code["timestep_too_small"]["message"].startswith(
        "ngspice aborted the transient at startup"
    )
    assert by_code["nonconvergence"]["severity"] == "error"
    assert [m["value"] for m in corner["measurements"]] == [None]
