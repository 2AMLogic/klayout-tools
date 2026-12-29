"""``klt power``'s IR solve on a long-running network (issue #11561): the
``max_ir_iterations`` bound (spec field and ``--max-ir-iterations``), the
stderr progress of a slow solve, and what a capped-out island reports.

The fixture's mesh island keeps a two-dimensional core after the series
reduction, so the solver needs five iterations for it: few enough to stay
instant, enough for a cap of one to bite.
"""

from __future__ import annotations

import io
import json

import klayout.db as kdb
import pytest

import klayout_tools._ir_solve_progress as progress_module
from klayout_tools._ir_solve_progress import SolveProgress
from klayout_tools.cli import main
from klayout_tools.power import PowerError, run_power
from test_power import _um


def _mesh_fixture(path) -> None:
    """Two ``VPWR`` islands:

    - a ``#``-shaped mesh, 50 x 50 um with four 10 x 10 um windows, whose
      decomposition leaves a two-dimensional core the solver must iterate
      on (five iterations unbounded), and
    - a plain 10 x 1 um rail, solved exactly by the series reduction.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    met1 = layout.layer(1, 0)
    met1_label = layout.layer(1, 5)
    region = kdb.Region(kdb.Box.new(_um(0), _um(0), _um(50), _um(50)))
    for x0 in (10, 30):
        for y0 in (10, 30):
            hole = kdb.Box.new(_um(x0), _um(y0), _um(x0 + 10), _um(y0 + 10))
            region -= kdb.Region(hole)
    top.shapes(met1).insert(region)
    top.shapes(met1_label).insert(kdb.Text("VPWR", kdb.Trans(_um(5), _um(5))))
    top.shapes(met1).insert(kdb.Box.new(_um(60), _um(0), _um(70), _um(1)))
    top.shapes(met1_label).insert(kdb.Text("VPWR", kdb.Trans(_um(65), _um(0.5))))
    layout.write(str(path))


_PADS = [
    {"name": "P0", "net": "VPWR", "x_um": 0.0, "y_um": 25.0, "voltage_v": 1.8},
    {"name": "P1", "net": "VPWR", "x_um": 60.0, "y_um": 0.5, "voltage_v": 1.8},
]
_LOADS = (
    {"name": "u_right", "x_um": 50.0, "y_um": 25.0, "current_a": 0.01},
    {"name": "u_top", "x_um": 25.0, "y_um": 50.0, "current_a": 0.02},
    {"name": "u_bottom", "x_um": 25.0, "y_um": 0.0, "current_a": 0.02},
    {"name": "u_rail", "x_um": 70.0, "y_um": 0.5, "current_a": 0.005},
)


def _spec(path, **extra) -> None:
    payload = {
        "power_nets": ["VPWR"],
        "stackup": [
            {
                "name": "met1",
                "layer": "1/0",
                "label_layer": "1/5",
                "sheet_resistance_ohm_per_sq": 0.1,
                # An EM limit, so every solved edge is a checked one and the
                # status reads "pass" only when no edge was skipped.
                "current_limit_a_per_um": 1.0,
            }
        ],
        "pads": _PADS,
        "current_model": {"supply_net": "VPWR", "instances": list(_LOADS)},
    }
    payload.update(extra)
    path.write_text(json.dumps(payload))


def _islands(report):
    return report["ir_drop_map"]["nets"][0]["islands"]


def _mesh(report):
    """The mesh island (the one that needs iterating)."""
    return _islands(report)[0]


@pytest.fixture
def case(tmp_path):
    """The layout, the spec and the unbounded report. Unbounded, the mesh
    island takes five iterations: the guard the cap tests rest on."""
    gds, spec = tmp_path / "mesh.gds", tmp_path / "mesh.power.json"
    _mesh_fixture(gds)
    _spec(spec)
    report = run_power(str(gds), str(spec))
    assert len(_islands(report)) == 2
    assert _mesh(report)["solved"] and _mesh(report)["iterations"] == 5
    assert _islands(report)[1]["iterations"] == 0
    return gds, spec, report


# --- the bound --------------------------------------------------------------


def test_default_report_echoes_no_cap_and_solves(case, capsys):
    _, _, report = case
    assert _mesh(report)["unsolved_reason"] is None
    assert report["status"] == "pass"
    # A sub-second solve writes nothing to stderr.
    assert capsys.readouterr().err == ""


def test_capped_island_reports_not_converged_with_nulls(case):
    gds, spec, _ = case
    report = run_power(str(gds), str(spec), max_iterations=1)
    mesh = _mesh(report)
    assert mesh["solved"] is False
    assert mesh["unsolved_reason"] == "not_converged"
    assert mesh["iterations"] == 1 and mesh["residual"] > 1e-6
    assert {node["voltage_v"] for node in mesh["nodes"]} == {None}
    assert {node["droop_mv"] for node in mesh["nodes"]} == {None}
    assert {edge["current_a"] for edge in mesh["edges"]} == {None}
    assert mesh["worst_case_droop_mv"] is None and mesh["pad_current_a"] is None
    assert mesh["unsolved_node_count"] == len(mesh["nodes"])
    # The rest of the report is still emitted: the rail island is solved
    # as before, and nothing claims a pass.
    rail = _islands(report)[1]
    assert rail["solved"] and rail["unsolved_reason"] is None
    assert report["status"] == "pass_partial"
    assert report["em_verdict"]["status"] == "pass_partial"
    assert report["coverage"]["skipped"]
    assert report["ir_drop_map"]["worst_case"]["island_id"] == rail["island_id"]
    assert report["node_count"] == sum(len(i["nodes"]) for i in _islands(report))
    naming = [w for w in report["warnings"] if "not solved" in w]
    assert len(naming) == 1
    assert naming[0] == (
        f"island {mesh['island_id']!r}: {len(mesh['nodes'])} of "
        f"{len(mesh['nodes'])} node(s) not solved (not_converged) after "
        f"1 iteration(s), relative residual {mesh['residual']:.3g} -- raise "
        "max_ir_iterations if it was still falling -- 50 mA of the current "
        "model lands there unsolved"
    )


def test_a_generous_bound_leaves_the_islands_unchanged(case):
    gds, spec, report = case
    generous = run_power(str(gds), str(spec), max_iterations=10_000)
    assert _islands(generous) == _islands(report)
    assert generous["status"] == "pass"


def test_spec_max_ir_iterations_is_honoured_and_overridden_by_the_cli(case):
    gds, spec, _ = case
    _spec(spec, max_ir_iterations=1)
    from_spec = run_power(str(gds), str(spec))
    assert _mesh(from_spec)["unsolved_reason"] == "not_converged"
    # The CLI cap wins over the spec's.
    overridden = run_power(str(gds), str(spec), max_iterations=50)
    assert _mesh(overridden)["solved"]


@pytest.mark.parametrize("bad", [0, -5, 2.5, "10", True])
def test_spec_max_ir_iterations_must_be_a_positive_integer(tmp_path, bad):
    gds, spec = tmp_path / "mesh.gds", tmp_path / "mesh.power.json"
    _mesh_fixture(gds)
    _spec(spec, max_ir_iterations=bad)
    with pytest.raises(
        PowerError, match="max_ir_iterations' must be a positive integer"
    ):
        run_power(str(gds), str(spec))


def test_cli_cap_must_be_positive(case, capsys):
    gds, spec, _ = case
    assert main(["power", str(gds), str(spec), "--max-ir-iterations", "0"]) == 1
    assert (
        "--max-ir-iterations must be a positive integer, got 0"
        in capsys.readouterr().err
    )


def test_cli_cap_and_json_shape(case, capsys):
    gds, spec, _ = case
    code = main(
        ["power", str(gds), str(spec), "--max-ir-iterations", "1", "--format", "json"]
    )
    captured = capsys.readouterr()
    assert captured.err == ""
    data = json.loads(captured.out)
    assert _mesh(data)["unsolved_reason"] == "not_converged"
    assert data["status"] == "pass_partial"
    assert code == 0


# --- progress ---------------------------------------------------------------


def test_progress_lines_name_net_island_iteration_and_residual(
    case, monkeypatch, capsys
):
    """With the quiet period removed, every iteration of a multi-iteration
    solve lands on stderr; stdout stays the pure JSON envelope."""
    gds, spec, report = case
    monkeypatch.setattr(progress_module, "QUIET_SECONDS", 0.0)
    monkeypatch.setattr(progress_module, "INTERVAL_SECONDS", 0.0)
    assert main(["power", str(gds), str(spec), "--format", "json"]) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["ir_drop_map"] == report["ir_drop_map"]
    mesh = _mesh(report)
    lines = captured.err.splitlines()
    prefix = f"klt power: net 'VPWR' island '{mesh['island_id']}': "
    assert lines[0].startswith(prefix + "iteration 1, relative residual ")
    assert len(lines) == mesh["iterations"] + 1
    for k, line in enumerate(lines[:-1], start=1):
        assert line.startswith(f"{prefix}iteration {k}, relative residual ")
    assert lines[-1].startswith(
        prefix + f"finished after {mesh['iterations']} iteration(s), relative residual "
    )


def test_progress_is_silent_for_a_fast_solve_by_default(case, capsys):
    gds, spec, _ = case
    assert main(["power", str(gds), str(spec)]) == 0
    assert capsys.readouterr().err == ""


def test_no_progress_flag_silences_a_long_solve(case, monkeypatch, capsys):
    gds, spec, _ = case
    monkeypatch.setattr(progress_module, "QUIET_SECONDS", 0.0)
    monkeypatch.setattr(progress_module, "INTERVAL_SECONDS", 0.0)
    assert main(["power", str(gds), str(spec), "--no-progress"]) == 0
    assert capsys.readouterr().err == ""


def test_library_is_silent_without_a_progress_stream(case, monkeypatch, capfd):
    gds, spec, _ = case
    monkeypatch.setattr(progress_module, "QUIET_SECONDS", 0.0)
    assert run_power(str(gds), str(spec))["status"] == "pass"
    assert capfd.readouterr().err == ""


def test_run_power_progress_stream_names_the_island(case, monkeypatch):
    gds, spec, _ = case
    monkeypatch.setattr(progress_module, "QUIET_SECONDS", 0.0)
    stream = io.StringIO()
    report = run_power(str(gds), str(spec), max_iterations=1, progress=stream)
    mesh = _mesh(report)
    lines = stream.getvalue().splitlines()
    prefix = f"klt power: net 'VPWR' island '{mesh['island_id']}': "
    assert lines[0].startswith(prefix + "iteration 1, relative residual ")
    assert lines[-1].startswith(prefix + "stopped unconverged after 1 iteration(s)")


class _FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_solve_progress_waits_out_the_quiet_period_then_throttles():
    clock = _FakeClock()
    stream = io.StringIO()
    progress = SolveProgress("klt power: island 'x'", stream, clock=clock)
    for iteration in range(1, 51):
        clock.now += 0.05
        progress.step(iteration, 1.0 / iteration)
    assert stream.getvalue() == ""
    clock.now += 2.4  # 4.9 s in: still inside the quiet period
    progress.step(51, 5e-3)
    assert stream.getvalue() == ""
    clock.now += 0.2  # past QUIET_SECONDS
    progress.step(52, 4e-3)
    progress.step(53, 2e-3)  # at once: throttled
    clock.now += 10.5
    progress.step(54, 1e-3)
    progress.finish(54, 1e-3, True)
    assert stream.getvalue().splitlines() == [
        "klt power: island 'x': iteration 52, relative residual 0.004 (5 s)",
        "klt power: island 'x': iteration 54, relative residual 0.001 (16 s)",
        "klt power: island 'x': finished after 54 iteration(s), "
        "relative residual 0.001 (15.6 s)",
    ]


def test_solve_progress_finish_is_silent_when_nothing_was_shown():
    clock = _FakeClock()
    stream = io.StringIO()
    progress = SolveProgress("klt power", stream, clock=clock)
    clock.now += 1.0
    progress.step(1, 0.5)
    progress.finish(1, 0.5, True)
    assert stream.getvalue() == ""


def test_solve_progress_never_raises_on_a_closed_stream():
    stream = io.StringIO()
    stream.close()
    progress = SolveProgress("klt power", stream, clock=_FakeClock())
    progress.step(1, 1.0)
    progress.finish(1, 1.0, False)
