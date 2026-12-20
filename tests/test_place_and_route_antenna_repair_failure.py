"""Antenna-repair failure context in the route error envelope (issue #10015).

A route stage whose ``repair_antennas`` pass fails used to surface an opaque
engine error naming neither the step nor a net: ``[ERROR GRT-0232] Routing
congestion too high.`` or ``[ERROR ODB-0269] Unable to open <bytes> to write
markers``. Each repair pass now opens with a marked ``check_antennas
-verbose`` block -- the only engine evidence that names nets, since
``repair_antennas`` prints counts alone -- and when the engine's own
``Error: <script>, <line> <code>`` trailer lands on a line of the repair
loop, the message and envelope name the step, the pass and the nets that
entered it, labelled candidates (the engine reports the set, not the failing
member). Every other failing line keeps its previous diagnostics.

The stdout shapes are verbatim (trimmed) captures of OpenROAD
26Q3-1510-g6cb3f2b704 on the reported case: ``tests/fixtures/place_and_route/
antenna_repair_macro_square.lef`` at (69, 69) on a 500 x 500 um explicit die,
one net ``n1`` violating the sky130 met1/met2 side-area ratio around the
macro. The path-lifetime half of the fix is covered by
``test_place_and_route_congestion_report_path.py``.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import place_and_route
from klayout_tools.cli import main
from klayout_tools.place_and_route_base import (
    _ANTENNA_CANDIDATES_BEGIN,
    _ANTENNA_CANDIDATES_END,
    _CONGESTION_REPORT_VAR,
)
from klayout_tools.place_and_route_hints import (
    _repair_candidates,
    antenna_repair_failure,
    antenna_repair_hint,
)
from test_place_and_route import (
    _decode_tcl_path,
    _setup_success_env,
    _stage_script,
    _stub_openroad_success,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_DIODE = "sky130_fd_sc_hd__diode_2"
_REPAIR_LINE = f"repair_antennas {_DIODE}"
_VARIABLE_CALL = (
    f"global_route -verbose -congestion_report_file ${_CONGESTION_REPORT_VAR}"
)

_GRT_0232 = (
    "[ERROR GRT-0232] Routing congestion too high. Check the congestion "
    "heatmap in the GUI."
)
#: The other reported form: the dangling path read back as garbage bytes
#: (shown as the replacement characters klt's decode leaves).
_ODB_0269 = '[ERROR ODB-0269] Unable to open \ufffd"\ufffd\ufffdY to write markers'

_REPAIR_LOG = (
    "[INFO GRT-0006] Repairing antennas, iteration 1.\n"
    "[INFO GRT-0012] Found 1 antenna violations.\n"
    "[WARNING GRT-0243] Unable to repair antennas on net with diodes.\n"
    "[INFO GRT-0015] Inserted 1 diodes.\n"
    "[INFO GRT-0009] rerouting 1 nets.\n"
    "[INFO GRT-0001] Minimum degree: 4\n"
)


def _candidates_block(pass_index: int, pass_count: int, *nets: str) -> str:
    """The block ``check_antennas -verbose`` prints before one repair pass."""
    reports = "".join(
        f"Net: {net}\n  Pin:   u_t/A (sky130_fd_sc_hd__inv_1)\n    Layer: met1\n"
        for net in nets
    )
    return (
        f"{_ANTENNA_CANDIDATES_BEGIN}\n"
        f"KLT_ANTENNA_REPAIR_PASS pass={pass_index} of {pass_count}\n"
        f"{reports}"
        f"[INFO ANT-0002] Found {len(nets)} net violations.\n"
        f"[INFO ANT-0001] Found {len(nets)} pin violations.\n"
        f"{_ANTENNA_CANDIDATES_END}\n"
    )


def _line_of(script: str, prefix: str, occurrence: int = 1) -> int:
    """1-based line of the ``occurrence``-th script line starting ``prefix``."""
    hits = [i for i, line in enumerate(script.splitlines()) if line.startswith(prefix)]
    return hits[occurrence - 1] + 1


def _trailer(script: str, prefix: str, code: str, occurrence: int = 1) -> str:
    """The bare Tcl trailer, on the ``occurrence``-th ``prefix`` line."""
    return f"Error: pnr_gcd_route.tcl, {_line_of(script, prefix, occurrence)} {code}"


def _report_path(script: str) -> str:
    """The path the generated script's ``global_route`` reports to, read
    through its variable."""
    match = re.search(
        rf"^set {re.escape(_CONGESTION_REPORT_VAR)} (\S+)$", script, re.MULTILINE
    )
    assert match is not None, "route script never sets the congestion report variable"
    return _decode_tcl_path(match[1])


def _stub_route_failure(
    monkeypatch, route_stdout: Callable[[str], str], *, report_text: str | None = None
) -> None:
    """Floorplan/place/cts succeed; the route stage exits nonzero with
    ``route_stdout(script_text)`` -- the stub reads the generated script
    first, so a test places the engine's ``Error:`` trailer on a real line
    exactly as Tcl reports it. ``report_text`` is written to the script's
    congestion-report path beforehand, where an incremental re-route that
    reached ``saveCongestion()`` has already put it."""
    _stub_openroad_success(monkeypatch)
    succeeding = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        if cmd[:2] != ["openroad", "-version"]:
            script_path = cmd[-1]
            if Path(script_path).name == "pnr_gcd_route.tcl":
                script = Path(script_path).read_text(encoding="utf-8")
                if report_text is not None:
                    Path(_report_path(script)).write_text(report_text, encoding="utf-8")
                return fake_completed(returncode=1, stdout=route_stdout(script))
        return succeeding(cmd, **kwargs)

    monkeypatch.setattr(place_and_route.subprocess, "run", fake_run)


def _run_cli_json(
    tmp_path, monkeypatch, capsys, **request_overrides
) -> tuple[dict, str]:
    request_path = _setup_success_env(tmp_path, monkeypatch, **request_overrides)
    exit_code = main(["place-and-route", request_path, "--format", "json"])
    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    return json.loads(captured.err)["error"], request_path


def test_grt_0232_in_repair_antennas_names_step_pass_and_candidates(
    tmp_path, monkeypatch, capsys
):
    def stdout(script: str) -> str:
        return (
            _candidates_block(1, 1, "n1")
            + _REPAIR_LOG
            + _GRT_0232
            + "\n"
            + _trailer(script, "repair_antennas ", "GRT-0232")
            + "\n"
        )

    _stub_route_failure(monkeypatch, stdout)
    error, request_path = _run_cli_json(tmp_path, monkeypatch, capsys)
    script = Path(_stage_script(request_path, "route")).read_text(encoding="utf-8")

    assert error["message"].startswith(
        f"openroad 'route' stage failed: {_GRT_0232} -- antenna repair pass 1 of 1 "
        f"failed in `{_REPAIR_LINE}`, which re-runs global routing incrementally, "
        "the antenna-violating nets entering the pass were (candidates; the "
        "engine reports the set, not which one failed): n1; "
        "`max_antenna_repair_iterations: 0` skips repair, leaving antenna "
        "violations in place -- openroad invocation: "
    )
    assert error["antenna_repair"] == {
        "failed_step": "repair_antennas",
        "pass_index": 1,
        "pass_count": 1,
        "diode_cell": _DIODE,
        "script_line": _line_of(script, "repair_antennas "),
        "command": _REPAIR_LINE,
        "candidate_nets": ["n1"],
        "candidate_violation_count": 1,
    }
    # The pre-existing congestion evidence rides along unchanged.
    assert "global_route" in error["congestion"]


def test_odb_0269_in_repair_antennas_is_the_same_repair_failure(
    tmp_path, monkeypatch, capsys
):
    def stdout(script: str) -> str:
        return (
            _candidates_block(1, 1, "n1")
            + _REPAIR_LOG
            + _ODB_0269
            + "\n"
            + _trailer(script, "repair_antennas ", "ODB-0269")
            + "\n"
        )

    _stub_route_failure(monkeypatch, stdout)
    error, _ = _run_cli_json(tmp_path, monkeypatch, capsys)

    assert error["message"].startswith(f"openroad 'route' stage failed: {_ODB_0269}")
    assert "antenna repair pass 1 of 1" in error["message"]
    assert error["antenna_repair"]["candidate_nets"] == ["n1"]
    assert error["antenna_repair"]["failed_step"] == "repair_antennas"


def test_failure_in_the_reroute_names_the_pass_it_closes(tmp_path, monkeypatch, capsys):
    def stdout(script: str) -> str:
        # The first `detailed_route` is the initial route; the second is the
        # reroute that closes repair pass 1.
        return (
            _candidates_block(1, 1, "n1", "n2")
            + _trailer(script, "detailed_route ", "DRT-0199", occurrence=2)
            + "\n[ERROR DRT-0199] Number of violations = 12\n"
        )

    _stub_route_failure(monkeypatch, stdout)
    error, _ = _run_cli_json(tmp_path, monkeypatch, capsys)

    repair = error["antenna_repair"]
    assert repair["failed_step"] == "detailed_route"
    assert (repair["pass_index"], repair["pass_count"]) == (1, 1)
    assert repair["candidate_nets"] == ["n1", "n2"]
    assert repair["command"].startswith("detailed_route -output_drc ")
    assert (
        "failed in the `detailed_route` reroute that closes the pass"
        in (error["message"])
    )


def test_later_pass_failure_reads_its_own_candidates(tmp_path, monkeypatch, capsys):
    def stdout(script: str) -> str:
        return (
            _candidates_block(1, 3, "a1")
            + _candidates_block(2, 3, "b1", "b2")
            + _candidates_block(3, 3, "c1")
            + _GRT_0232
            + "\n"
            + _trailer(script, "repair_antennas ", "GRT-0232", occurrence=3)
            + "\n"
        )

    _stub_route_failure(monkeypatch, stdout)
    error, _ = _run_cli_json(
        tmp_path, monkeypatch, capsys, max_antenna_repair_iterations=3
    )

    repair = error["antenna_repair"]
    assert (repair["pass_index"], repair["pass_count"]) == (3, 3)
    assert repair["candidate_nets"] == ["c1"]
    assert "antenna repair pass 3 of 3 failed" in error["message"]


@pytest.mark.parametrize(
    ("prefix", "diagnostic"),
    [
        ("global_route ", "[ERROR GRT-0116] Global routing finished with congestion."),
        ("detailed_route ", "[ERROR DRT-0305] Net zero_ of signal type GROUND"),
    ],
)
def test_failures_outside_the_repair_loop_keep_their_diagnostics(
    tmp_path, monkeypatch, capsys, prefix, diagnostic
):
    def stdout(script: str) -> str:
        # A candidates block is in the log, but the failure is elsewhere.
        return (
            _candidates_block(1, 1, "n1")
            + diagnostic
            + "\n"
            + _trailer(script, prefix, "X-0000")
            + "\n"
        )

    _stub_route_failure(monkeypatch, stdout)
    error, _ = _run_cli_json(tmp_path, monkeypatch, capsys)

    # Whatever clause the diagnostic itself earns (DRT-0305's constant-tie
    # hint, the trailing invocation record) is all this message gains.
    assert error["message"].startswith(f"openroad 'route' stage failed: {diagnostic}")
    assert "antenna repair" not in error["message"]
    assert "antenna_repair" not in error


def test_repair_failure_without_a_candidates_block_leaves_nets_null(
    tmp_path, monkeypatch, capsys
):
    def stdout(script: str) -> str:
        return _GRT_0232 + "\n" + _trailer(script, "repair_antennas ", "GRT-0232")

    _stub_route_failure(monkeypatch, stdout)
    error, _ = _run_cli_json(tmp_path, monkeypatch, capsys)

    repair = error["antenna_repair"]
    assert repair["failed_step"] == "repair_antennas"
    assert repair["candidate_nets"] is None
    assert repair["candidate_violation_count"] is None
    assert "no pre-pass antenna check was captured" in error["message"]


def test_repair_failure_still_carries_the_congestion_report(
    tmp_path, monkeypatch, capsys
):
    """After the path fix an incremental re-route that reaches
    ``saveCongestion()`` has written the report before failing, so the
    envelope names it and ranks its regions (issue #6952's evidence, which
    the dangling path used to lose)."""
    fixture = (
        Path(__file__)
        .joinpath(
            "..", "fixtures", "place_and_route", "gcd_global_route_congestion.rpt"
        )
        .resolve()
        .read_text(encoding="utf-8")
    )

    def stdout(script: str) -> str:
        return (
            _candidates_block(1, 1, "n1")
            + _GRT_0232
            + "\n"
            + _trailer(script, "repair_antennas ", "GRT-0232")
            + "\n"
        )

    _stub_route_failure(monkeypatch, stdout, report_text=fixture)
    error, _ = _run_cli_json(tmp_path, monkeypatch, capsys)

    gr = error["congestion"]["global_route"]
    assert gr["congestion_report_path"].endswith("gcd_route_congestion.rpt")
    assert os.path.isfile(gr["congestion_report_path"])
    assert len(gr["overflow_regions"]) == 20


def test_hint_caps_the_inline_candidate_list_and_labels_an_empty_set():
    many = antenna_repair_hint(
        {
            "failed_step": "repair_antennas",
            "pass_index": 2,
            "pass_count": 4,
            "command": _REPAIR_LINE,
            "candidate_nets": [f"n{i}" for i in range(25)],
        }
    )
    empty = antenna_repair_hint(
        {
            "failed_step": "repair_antennas",
            "pass_index": 1,
            "pass_count": 1,
            "command": _REPAIR_LINE,
            "candidate_nets": [],
        }
    )

    assert many.startswith(
        f"antenna repair pass 2 of 4 failed in `{_REPAIR_LINE}`, which re-runs "
        "global routing incrementally, the antenna-violating nets entering the "
        "pass were (candidates; the engine reports the set, not which one "
        "failed): n0, n1, n2,"
    )
    assert "n19 (+5 more);" in many
    assert "n20" not in many
    assert "reported no violating nets" in empty
    assert antenna_repair_hint(None) is None


# --------------------------------------------------------------------------- #
# `antenna_repair_failure`: what counts as evidence
# --------------------------------------------------------------------------- #

#: A two-pass route script in miniature (line numbers matter, commands don't).
_ROUTE_SCRIPT = [
    "read_db x.odb",
    f"set {_CONGESTION_REPORT_VAR} {{x/gcd_route_congestion.rpt}}",
    _VARIABLE_CALL,
    "detailed_route -output_drc x/pass_0_drc.rpt",
    _ANTENNA_CANDIDATES_BEGIN,
    "KLT_ANTENNA_REPAIR_PASS pass=1 of 2",
    "check_antennas -verbose",
    _ANTENNA_CANDIDATES_END,
    _REPAIR_LINE,
    "detailed_route -output_drc x/gcd_route_drc.rpt",
    _REPAIR_LINE,
    "detailed_route -output_drc x/gcd_route_drc.rpt",
    "check_antennas",
]


def _failure(stdout: str, stderr: str = "") -> dict | None:
    return antenna_repair_failure(
        "route",
        _ROUTE_SCRIPT,
        "/x/pnr_gcd_route.tcl",
        fake_completed(stdout=stdout, stderr=stderr),
    )


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (9, ("repair_antennas", _DIODE, 1, 2)),
        (10, ("detailed_route", _DIODE, 1, 2)),
        (11, ("repair_antennas", _DIODE, 2, 2)),
        (12, ("detailed_route", _DIODE, 2, 2)),
        (3, None),  # initial global_route
        (4, None),  # initial detailed_route
        (6, None),  # the pre-pass check itself
        (13, None),  # post-repair check
        (99, None),  # beyond the script
        (0, None),
    ],
)
def test_script_line_to_repair_loop_step(line, expected):
    context = _failure(f"Error: pnr_gcd_route.tcl, {line} GRT-0232\n")

    if expected is None:
        assert context is None
        return
    step, diode, pass_index, pass_count = expected
    assert (context["failed_step"], context["diode_cell"]) == (step, diode)
    assert (context["pass_index"], context["pass_count"]) == (pass_index, pass_count)
    assert (context["script_line"], context["command"]) == (
        line,
        _ROUTE_SCRIPT[line - 1],
    )
    assert context["candidate_nets"] is None  # no block in this stdout


@pytest.mark.parametrize(
    ("stage", "lines", "path", "stdout"),
    [
        (
            "place",
            _ROUTE_SCRIPT,
            "/x/pnr_gcd_place.tcl",
            "Error: pnr_gcd_place.tcl, 9 GRT-0232\n",
        ),
        (
            "route",
            None,
            "/x/pnr_gcd_route.tcl",
            "Error: pnr_gcd_route.tcl, 9 GRT-0232\n",
        ),
        ("route", _ROUTE_SCRIPT, None, "Error: pnr_gcd_route.tcl, 9 GRT-0232\n"),
        (
            "route",
            _ROUTE_SCRIPT,
            "/x/pnr_gcd_route.tcl",
            "[ERROR GRT-0232] no trailer\n",
        ),
        # Another file's trailer is that file's line, not this script's.
        (
            "route",
            _ROUTE_SCRIPT,
            "/x/pnr_gcd_route.tcl",
            "Error: helper.tcl, 9 GRT-0232\n",
        ),
        # A repair-free script has no loop for a line to fall in.
        (
            "route",
            ["global_route", "detailed_route"],
            "/x/pnr_gcd_route.tcl",
            "Error: pnr_gcd_route.tcl, 2 GRT-0232\n",
        ),
    ],
)
def test_no_context_without_a_trailer_on_this_route_script(stage, lines, path, stdout):
    completed = fake_completed(stdout=stdout)
    assert antenna_repair_failure(stage, lines, path, completed) is None


def test_trailer_on_stderr_counts_and_the_last_one_wins():
    context = _failure(
        "",
        "Error: pnr_gcd_route.tcl, 4 GRT-0001\nError: pnr_gcd_route.tcl, 9 GRT-0232\n",
    )

    assert context is not None and context["script_line"] == 9


def test_candidates_are_deduplicated_in_report_order_per_pass():
    stdout = _candidates_block(1, 2, "n1", "n2", "n1") + _candidates_block(2, 2, "n9")

    assert _repair_candidates(stdout, 1) == (["n1", "n2"], 3)
    assert _repair_candidates(stdout, 2) == (["n9"], 1)
    assert _repair_candidates(stdout, 3) == (None, None)
    assert _repair_candidates("", 1) == (None, None)


def test_engine_error_message_without_repair_context_is_unchanged():
    completed = fake_completed(returncode=1, stdout="[ERROR GRT-0000] something else\n")

    message = place_and_route._engine_error_message("route", completed)

    assert message == "openroad 'route' stage failed: [ERROR GRT-0000] something else"
