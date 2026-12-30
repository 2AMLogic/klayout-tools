"""The tap-cell gap pre-flight through the orchestrator (issue #10883).

The pure-function half lives in ``test_place_and_route_tap_gap.py``, whose
LEF fixtures these tests stage into a stubbed gf180mcu install: the warning
must be on stderr before the first stage runs and in ``warnings[]`` of a
completed run, and it must stay non-fatal.
"""

from __future__ import annotations

import json

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools.cli import main
from klayout_tools.place_and_route_tap_gap import (
    tap_gap_details,
    tap_gap_risk,
    tap_gap_warning,
)
from test_place_and_route import (
    _script_lines,
    _setup_gf180mcu_7t_success_env,
    _setup_gf180mcu_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _write,
)
from test_place_and_route_tap_gap import (
    _AT_THE_GAP,
    _HEADLINE,
    _NINE_TRACK,
    _OVER_WIDE,
    _OVER_WIDE_ORDERED,
    _PHYSICAL,
    _SEVEN_TRACK,
    _SKY130,
    _TAP,
    _TECH,
    _lef_text,
    _power,
    _stage,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_NONCONVERGENCE = (
    "[WARNING DPL-0701] NegotiationLegalizer did not fully converge. "
    "Violations remain: 2\n"
)


def _setup(
    tmp_path,
    monkeypatch,
    cell_library=_NINE_TRACK,
    *,
    netlist_text=None,
    **request_overrides,
) -> str:
    """A gf180mcu stub environment whose install carries the width ladder in
    its cell LEF and ``UNITS`` in its tech LEF."""
    setup = (
        _setup_gf180mcu_7t_success_env
        if cell_library == _SEVEN_TRACK
        else _setup_gf180mcu_success_env
    )
    request_path = setup(tmp_path, monkeypatch, **request_overrides)
    if netlist_text is not None:
        _write(tmp_path / "gcd_synth.v", netlist_text)
    lib_dir = tmp_path / "install" / "gf180mcuC" / "libs.ref" / cell_library
    _write(
        lib_dir / "lef" / f"{cell_library}.lef",
        _lef_text(
            cell_library,
            {**_AT_THE_GAP, **_OVER_WIDE},
            {**_TAP[cell_library], **_PHYSICAL},
        ),
    )
    _write(lib_dir / "techlef" / f"{cell_library}__nom.tlef", _TECH.format(2000))
    return request_path


def _stub_success(monkeypatch) -> None:
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)


def _stub_failing(monkeypatch, stage) -> None:
    """The success stub, with ``stage``'s output ending in the legalizer's
    nonconvergence verdict."""
    _stub_success(monkeypatch)
    succeeding = place_and_route.subprocess.run

    def run(cmd, **kwargs):
        result = succeeding(cmd, **kwargs)
        if cmd[-1].endswith(f"_{stage}.tcl"):
            result.stdout += "\n" + _NONCONVERGENCE
        return result

    patch_openroad_run(monkeypatch, run)


def _tap_gap_warnings(report) -> list[str]:
    """The response's tap-gap entries alone; the stubbed environment always
    carries the measured power audit's own ``warnings[]`` strings."""
    return [w for w in report["warnings"] if w.startswith(_HEADLINE)]


@pytest.mark.parametrize(
    ("cell_library", "preset"),
    [(_NINE_TRACK, "gf180mcu_9t_6M"), (_SEVEN_TRACK, "gf180mcu_7t_6M")],
)
def test_run_warns_on_stderr_before_the_stages_and_echoes_in_the_report(
    tmp_path, monkeypatch, capsys, cell_library, preset
):
    """Acceptance criterion: the string is on stderr before the first stage
    and in ``warnings[]`` of a completed run, and nothing else changes."""
    request_path = _setup(tmp_path, monkeypatch, cell_library, power={"preset": preset})
    _stub_success(monkeypatch)

    report = place_and_route.run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["power"]["tapcell_distance_um"] == 15
    (warning,) = _tap_gap_warnings(report)
    assert (
        f"tapcell master {cell_library}__filltie in every row every 29.12 um" in warning
    )
    assert f"klt place-and-route: warning: {warning}" in capsys.readouterr().err
    floorplan = tmp_path / ".klt" / "place-and-route" / "pnr_gcd_floorplan.tcl"
    assert (
        f"tapcell -distance 15 -tapcell_master {cell_library}__filltie "
        f"-endcap_master {cell_library}__endcap"
    ) in _script_lines(floorplan)


def test_run_with_the_dont_use_workaround_is_silent(tmp_path, monkeypatch, capsys):
    """The workaround from the report: the same request with the masters in
    ``library.dont_use`` no longer warns."""
    request_path = _setup(
        tmp_path,
        monkeypatch,
        power={"preset": "gf180mcu_9t_6M"},
        library={"dont_use": [f"{_NINE_TRACK}__{name}" for name in _OVER_WIDE]},
    )
    _stub_success(monkeypatch)

    report = place_and_route.run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert _tap_gap_warnings(report) == []
    assert _HEADLINE not in capsys.readouterr().err


@pytest.mark.parametrize(
    "power",
    [{"preset": "gf180mcu_9t_6M", "tapcell": {"distance_um": 20}}, None],
    ids=["wider-pitch", "no-power"],
)
def test_run_is_silent_without_a_risk(tmp_path, monkeypatch, capsys, power):
    """A pitch wide enough to clear every master, and a request with no tap
    insertion, both leave ``warnings`` as they were."""
    request_path = _setup(tmp_path, monkeypatch, **({"power": power} if power else {}))
    _stub_success(monkeypatch)

    report = place_and_route.run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert _tap_gap_warnings(report) == []
    assert _HEADLINE not in capsys.readouterr().err


def test_cli_json_mirrors_the_warning_once(tmp_path, monkeypatch, capsys):
    """The pre-flight line and the report mirror are the same string, so
    stderr carries it exactly once and stdout stays one JSON document."""
    request_path = _setup(tmp_path, monkeypatch, power={"preset": "gf180mcu_9t_6M"})
    _stub_success(monkeypatch)

    exit_code = main(["place-and-route", request_path, "--format", "json"])

    captured = capsys.readouterr()
    assert exit_code == 0
    (warning,) = _tap_gap_warnings(json.loads(captured.out))
    assert captured.err.count(_HEADLINE) == 1
    assert f"klt place-and-route: warning: {warning}" in captured.err


def test_warning_reaches_stderr_before_a_failing_place_stage(
    tmp_path, monkeypatch, capsys
):
    """Acceptance criterion: the ``place`` stage fails with ``DPL-0701`` and
    assembles no report; the diagnosis is on stderr regardless."""
    (tmp_path / ".git").mkdir()
    request_path = _setup(tmp_path, monkeypatch, power={"preset": "gf180mcu_9t_6M"})
    _stub_failing(monkeypatch, "place")

    exit_code = main(["place-and-route", request_path])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "DPL-0701" in captured.err
    assert f"klt place-and-route: warning: {_HEADLINE}" in captured.err
    for name in _OVER_WIDE:
        assert f"{_NINE_TRACK}__{name}" in captured.err
    assert captured.err.index(_HEADLINE) < captured.err.index("DPL-0701")


def _json_place_abort(tmp_path, monkeypatch, capsys, **request) -> dict:
    """``error`` of a ``--format json`` run under ``power`` whose ``place``
    stage ends in ``DPL-0701``, with the single-envelope contract pinned:
    exit 1, empty stdout and all of stderr one JSON document."""
    (tmp_path / ".git").mkdir()
    request_path = _setup(tmp_path, monkeypatch, **request)
    _stub_failing(monkeypatch, "place")

    exit_code = main(["place-and-route", request_path, "--format", "json"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    return json.loads(captured.err)["error"]


def test_cli_json_place_abort_carries_the_tap_gap_advisory_in_the_envelope(
    tmp_path, monkeypatch, capsys
):
    """Issue #11402: stderr is the envelope alone, and its ``error`` carries
    the pre-flight's finding as ``tap_gap_risk`` -- a risk detected for the
    request, beside the stage, the count, the diagnosis and the log record.
    The run stops before ``place`` commits or ``cts`` starts."""
    error = _json_place_abort(
        tmp_path, monkeypatch, capsys, power={"preset": "gf180mcu_9t_6M"}
    )

    assert error["stage"] == "place"
    assert error["placement"]["remaining_violation_count"] == 2
    diagnosis, _, raw_log = error["message"].partition(" -- openroad invocation: ")
    assert _NONCONVERGENCE.strip() in diagnosis
    assert json.loads(raw_log)["returncode"] == 0
    named = [f"{_NINE_TRACK}__{name}" for name in _OVER_WIDE_ORDERED]
    advisory = error["tap_gap_risk"]
    message = advisory.pop("message")
    assert advisory == {
        "cell_library": _NINE_TRACK,
        "tap_master": f"{_NINE_TRACK}__filltie",
        "distance_um": 15,
        "distance_source": "the built-in per-library pitch",
        "pitch_um": 29.12,
        "gap_um": 28.0,
        "masters": [
            {"name": name, "width_um": _OVER_WIDE[name.split("__", 1)[1]]}
            for name in named
        ],
        "dont_use": named,
    }
    assert message.startswith(_HEADLINE)
    assert "leaves a 28 um gap between tap cells" in message
    assert all(name in message for name in named)
    assert "request.library.dont_use" in message
    artifacts = tmp_path / ".klt" / "place-and-route"
    assert not (artifacts / "gcd_place.commit.json").exists()
    assert not (artifacts / "pnr_gcd_cts.tcl").exists()


def test_cli_json_place_abort_without_a_tap_gap_risk_carries_no_advisory(
    tmp_path, monkeypatch, capsys
):
    """Negative control: a pitch that clears every master fails the same
    way, and the envelope names no tap-gap risk."""
    error = _json_place_abort(
        tmp_path,
        monkeypatch,
        capsys,
        power={"preset": "gf180mcu_9t_6M", "tapcell": {"distance_um": 20}},
    )

    assert error["stage"] == "place"
    assert "DPL-0701" in error["message"]
    assert "tap_gap_risk" not in error
    assert _HEADLINE not in json.dumps(error)


_HIERARCHY = f"""
module pair(clk);
  input clk;
  {_NINE_TRACK}__buf_20 b0(.I(clk));
  {_NINE_TRACK}__buf_20 b1(.I(clk));
endmodule
module gcd(clk);
  input clk;
  pair p0(.clk(clk));
  pair p1(.clk(clk));
  {_NINE_TRACK}__invz_12 i0(.I(clk));
  {_NINE_TRACK}__buf_16 fits(.I(clk));
endmodule
module unused(clk);
  input clk;
  {_NINE_TRACK}__invz_16 unrelated(.I(clk));
endmodule
"""


@pytest.mark.parametrize("stage", ["floorplan", "place"])
def test_existing_wide_cells_warn_before_floorplan_and_allow_success(
    tmp_path, monkeypatch, capsys, stage
):
    excluded = f"{_NINE_TRACK}__buf_20"
    selectable = f"{_NINE_TRACK}__invz_12"
    request_path = _setup(
        tmp_path,
        monkeypatch,
        target_stage=stage,
        power={"preset": "gf180mcu_9t_6M"},
        library={"dont_use": [excluded]},
        netlist_text=_HIERARCHY,
    )
    _stub_success(monkeypatch)
    succeeding = place_and_route.subprocess.run
    before_floorplan = []

    def run(cmd, **kwargs):
        if cmd[-1].endswith("_floorplan.tcl"):
            before_floorplan.append(capsys.readouterr().err)
        return succeeding(cmd, **kwargs)

    patch_openroad_run(monkeypatch, run)
    report = place_and_route.run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == stage
    (warning,) = _tap_gap_warnings(report)
    assert len(before_floorplan) == 1 and warning in before_floorplan[0]
    existing, future = warning.split("3 standard-cell masters")
    assert f"{excluded} (4 instances), {selectable} (1 instance)" in existing
    assert "Repair may remove or replace" in existing
    assert "Re-synthesize" in existing and "dont_use" not in existing
    assert "__buf_16" not in warning and "__invz_16" not in existing
    assert (
        "may still select" in future and selectable in future and excluded not in future
    )


def test_json_failure_reports_existing_masters_when_none_are_selectable(
    tmp_path, monkeypatch, capsys
):
    error = _json_place_abort(
        tmp_path,
        monkeypatch,
        capsys,
        netlist_text=_HIERARCHY,
        power={"preset": "gf180mcu_9t_6M"},
        library={"dont_use": [f"{_NINE_TRACK}__{name}" for name in _OVER_WIDE]},
    )
    assert "DPL-0701" in error["message"]
    advisory = error["tap_gap_risk"]
    assert advisory["instantiated_masters"] == [
        {"name": f"{_NINE_TRACK}__buf_20", "width_um": 34.72, "instance_count": 4},
        {"name": f"{_NINE_TRACK}__invz_12", "width_um": 29.12, "instance_count": 1},
    ]
    assert advisory["masters"] == advisory["dont_use"] == []
    assert "dont_use" not in advisory["message"]
    assert "distance_um" in advisory["message"] and "4 instances" in advisory["message"]


def test_library_defaults_still_leave_an_existing_instance(tmp_path):
    master = f"{_SKY130}__probe_1"
    lefs = _stage(tmp_path, _SKY130, {"probe_1": 28})
    path = _write(tmp_path / "top.v", f"module top(); {master} probe(); endmodule")
    risk = tap_gap_risk(
        _SKY130, None, _power(_SKY130), *lefs, netlist_path=path, hdl_toplevel="top"
    )
    assert risk.masters == ()
    assert risk.instantiated_masters == ((master, 28, 1),)
    message = tap_gap_warning(risk)
    assert message.startswith(_HEADLINE)
    assert f"already instantiates {master} (1 instance)" in message
    assert tap_gap_details(risk)["tap_gap_risk"]["message"] == message
    assert (
        tap_gap_risk(_SKY130, None, None, *lefs, netlist_path=path, hdl_toplevel="top")
        is None
    )


def test_existing_physical_cell_counts_even_without_signal_pins(tmp_path):
    master = f"{_NINE_TRACK}__fill_64"
    lefs = _stage(tmp_path, _NINE_TRACK, {}, _PHYSICAL)
    # Brackets in an escaped identifier are part of a single instance's name.
    netlist = rf"module top(); {master} \fill[3:0] (); endmodule"
    path = _write(tmp_path / "top.v", netlist)
    risk = tap_gap_risk(
        _NINE_TRACK,
        None,
        _power(_NINE_TRACK),
        *lefs,
        netlist_path=path,
        hdl_toplevel="top",
    )
    assert risk.masters == ()
    assert risk.instantiated_masters == ((master, 35.84, 1),)


def test_yosys_hierarchy_with_concatenated_assigns_is_still_counted(tmp_path):
    """The converters reject a concatenation on an ``assign``'s left side,
    which yosys writes for an un-flattened design. Counting does not need it."""
    master = f"{_NINE_TRACK}__buf_20"
    child = r"\$paramod\leaf\W=s32'00000000000000000000000000001000 "
    netlist = f"""/* Generated by Yosys */
module {child}(a, y);
  input [1:0] a;
  wire [1:0] a;
  output [1:0] y;
  wire [1:0] y;
  wire [1:0] n;
  {master} _0_ (
    .I(a[0]),
    .Z(n[0])
  );
  assign {{ y[1], y[0] }} = {{ a[1], n[0] }};
endmodule
module top(a, y);
  input [1:0] a;
  output [3:0] y;
  {child} u0 (.a(a), .y(y[1:0]));
  {child} u1 (.a(a), .y(y[3:2]));
endmodule
"""
    lefs = _stage(tmp_path, _NINE_TRACK, _OVER_WIDE)
    path = _write(tmp_path / "top.v", netlist)
    risk = tap_gap_risk(
        _NINE_TRACK,
        None,
        _power(_NINE_TRACK),
        *lefs,
        netlist_path=path,
        hdl_toplevel="top",
    )
    assert risk.instantiated_masters == ((master, 34.72, 2),)


@pytest.mark.parametrize(
    "netlist",
    [
        f"module top(); {_NINE_TRACK}__buf_16 fits(); endmodule",
        _HIERARCHY,  # No module named top.
        f"module top(input clk); {_NINE_TRACK}__buf_20 b(.I(clk)); endmodule",
        f"module top(); {_NINE_TRACK}__buf_20 b[3:0](); endmodule",
        "module top(); top cycle(); endmodule",
        "module top(); endmodule module top(); endmodule",
    ],
    ids=[
        "exact-fit",
        "different-top",
        "outside-parser-grammar",
        "instance-array",
        "cycle",
        "duplicate",
    ],
)
def test_no_instance_evidence_preserves_the_library_advisory(tmp_path, netlist):
    lefs = _stage(tmp_path, _NINE_TRACK, {**_AT_THE_GAP, **_OVER_WIDE})
    args = (_NINE_TRACK, None, _power(_NINE_TRACK), *lefs)
    baseline = tap_gap_details(tap_gap_risk(*args))
    path = _write(tmp_path / "top.v", netlist)
    risk = tap_gap_risk(*args, netlist_path=path, hdl_toplevel="top")
    assert tap_gap_details(risk) == baseline
