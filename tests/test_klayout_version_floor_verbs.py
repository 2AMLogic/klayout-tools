"""The supported ``klayout`` module floor on the connectivity verbs (issue
#10842): ``klt components``, ``klt erc``, ``klt power``, ``klt
tap-distance`` and layout-input ``klt em``.

Each reads per-net geometry through ``LayoutToNetlist.polygons_of_net``,
which a ``klayout`` module below the declared ``klayout>=0.30`` floor does
not have, so on ``klayout==0.28.17.post1`` each died mid-run with an
``AttributeError`` traceback. Each now calls the shared
``build_identity.require_supported_klayout`` guard (#10822) with its own
error type before it reaches that API, so a below-floor module exits ``1``
with the floor message in the usual error output.

The cases sit beside ``tests/test_klayout_version_floor.py`` -- which holds
the comparison itself and the ``extract``/``lvs``/``pex`` callers -- so that
both files stay under the 500-line size limit, and they borrow each verb's
fixtures from its own test module. The module version is stubbed the same
way there, through ``build_identity.klayout_version``, the only thing the
guard reads.

Only the paths that call the newer API refuse. The paths each verb has that
work on an older module keep working, and those are pinned here too:
geometry-only ``tap-distance``, ``em`` from a supplied mesh, and the ``erc``
modes that read no layout.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

import lvs_tmp_repo
from klayout_tools import _em_layout, build_identity, erc
from klayout_tools.cli import main
from klayout_tools.components import ComponentsError, run_components_report
from klayout_tools.em import EmError, run_em
from klayout_tools.erc import ErcError, rerun_erc_report, run_erc
from klayout_tools.power import PowerError, run_power
from klayout_tools.tap_distance import TapDistanceError, run_tap_distance
from test_components import _CONDUCTORS, _VIAS, _write_crossing_with_island
from test_em import _request as _mesh_request
from test_em import _stub as _geode_stub
from test_erc import _basic_fixture as _erc_layout
from test_erc import _basic_spec as _erc_spec
from test_erc_pnr import _report as _placer_report
from test_power import _basic_fixture as _power_layout
from test_power import _basic_spec as _power_spec
from test_tap_distance import _net_layout
from test_tap_distance import _spec as _net_spec

tmp_path = lvs_tmp_repo.tmp_path

BELOW_FLOOR = "0.28.17-1"

AT_OR_ABOVE_THE_FLOOR = ["0.30", "0.30.14", None, "not-a-version"]


def _stub_module_version(monkeypatch, version=BELOW_FLOOR):
    monkeypatch.setattr(build_identity, "klayout_version", lambda: version)


def _assert_refusal(stderr: str, fmt: str, command: str) -> None:
    """``stderr`` carries the floor message the way ``fmt`` writes it, and
    no traceback."""
    assert "Traceback" not in stderr
    if fmt == "json":
        envelope = json.loads(stderr)
        assert envelope["schema_version"] == 1
        assert envelope["error"]["command"] == command
        message = envelope["error"]["message"]
    else:
        assert stderr.startswith(f"klt {command}: ")
        message = stderr
    assert BELOW_FLOOR in message
    assert "klayout>=0.30" in message
    assert "pip install" in message


def _assert_cli_refusal(argv: list[str], command: str, fmt: str, capsys) -> None:
    assert main([*argv, "--format", fmt]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    _assert_refusal(captured.err, fmt, command)


# --- klt components ----------------------------------------------------------


def _components_gds(tmp_path) -> str:
    path = tmp_path / "with_via.gds"
    _write_crossing_with_island(path, with_via=True)
    return str(path)


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_components_refuses_a_below_floor_module(
    tmp_path, monkeypatch, capsys, fmt
):
    argv = [
        "components",
        _components_gds(tmp_path),
        "--conductors",
        json.dumps(_CONDUCTORS),
    ]
    _stub_module_version(monkeypatch)

    _assert_cli_refusal(argv, "components", fmt, capsys)


def test_run_components_report_refuses_a_below_floor_module(tmp_path, monkeypatch):
    path = _components_gds(tmp_path)
    _stub_module_version(monkeypatch)

    with pytest.raises(ComponentsError, match="klayout>=0.30"):
        run_components_report(path, _CONDUCTORS, vias=_VIAS)


@pytest.mark.parametrize("version", AT_OR_ABOVE_THE_FLOOR)
def test_components_runs_as_before_at_or_above_the_floor(
    tmp_path, monkeypatch, version
):
    path = _components_gds(tmp_path)
    _stub_module_version(monkeypatch, version)

    report = run_components_report(path, _CONDUCTORS, vias=_VIAS)

    assert report["component_count"] == 2


# --- klt erc -----------------------------------------------------------------


def _erc_inputs(tmp_path) -> tuple[Path, Path]:
    gds, spec = tmp_path / "basic.gds", tmp_path / "basic.erc.json"
    _erc_layout(gds)
    _erc_spec(spec)
    return gds, spec


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_erc_refuses_a_below_floor_module(tmp_path, monkeypatch, capsys, fmt):
    gds, spec = _erc_inputs(tmp_path)
    _stub_module_version(monkeypatch)

    _assert_cli_refusal(["erc", str(gds), str(spec)], "erc", fmt, capsys)


def test_run_erc_refuses_a_below_floor_module(tmp_path, monkeypatch):
    gds, spec = _erc_inputs(tmp_path)
    _stub_module_version(monkeypatch)

    with pytest.raises(ErcError, match="klayout>=0.30"):
        run_erc(str(gds), str(spec))


def _committed_erc_report(gds: Path, spec: Path) -> Path:
    """`run_erc`'s report for ``gds``/``spec``, written beside them. The
    inputs are written once: a rewritten GDS carries a new timestamp, so a
    cheap `--check` against it would drift by the clock."""
    report_path = gds.parent / "basic.report.json"
    report_path.write_text(json.dumps(run_erc(str(gds), str(spec))))
    return report_path


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_erc_check_rerun_refuses_a_below_floor_module(
    tmp_path, monkeypatch, capsys, fmt
):
    """`--check --rerun` re-runs `run_erc`, so the refusal rides the same
    error output."""
    gds, spec = _erc_inputs(tmp_path)
    report_path = _committed_erc_report(gds, spec)
    _stub_module_version(monkeypatch)

    _assert_cli_refusal(
        ["erc", "--check", str(report_path), "--rerun"], "erc", fmt, capsys
    )


def test_rerun_erc_report_refuses_a_below_floor_module(tmp_path, monkeypatch):
    gds, spec = _erc_inputs(tmp_path)
    report_path = _committed_erc_report(gds, spec)
    _stub_module_version(monkeypatch)

    with pytest.raises(ErcError, match="klayout>=0.30"):
        rerun_erc_report(str(report_path))


@pytest.mark.parametrize("version", AT_OR_ABOVE_THE_FLOOR)
def test_erc_runs_as_before_at_or_above_the_floor(tmp_path, monkeypatch, version):
    gds, spec = _erc_inputs(tmp_path)
    _stub_module_version(monkeypatch, version)

    report = run_erc(str(gds), str(spec))

    assert report["gate_count"] == 2
    assert report["provenance"]["klayout_version"] == version


@pytest.mark.parametrize("mode", ["check", "validate-spec", "pnr-response"])
@pytest.mark.parametrize("fmt", ["text", "json"])
def test_erc_modes_that_read_no_layout_are_unchanged(
    tmp_path, monkeypatch, capsys, mode, fmt
):
    """A cheap `--check` re-hashes the recorded inputs, `--validate-spec`
    checks a spec and `--pnr-response` reads a placer report: none opens a
    layout (the run fails here if one does), so a below-floor module does
    not block them."""
    gds, spec = _erc_inputs(tmp_path)
    run = tmp_path / "run.json"
    run.write_text(json.dumps(_placer_report()))
    if mode == "check":
        argv = ["erc", "--check", str(_committed_erc_report(gds, spec))]
    else:
        argv = ["erc", f"--{mode}", str(spec if mode == "validate-spec" else run)]
    _stub_module_version(monkeypatch)

    def _no_layout(*_args, **_kwargs):
        raise AssertionError("a mode that reads no layout opened the layout")

    monkeypatch.setattr(erc, "load_layout", _no_layout)
    assert main([*argv, "--format", fmt]) == 0
    assert capsys.readouterr().err == ""


# --- klt power ---------------------------------------------------------------


def _power_inputs(tmp_path) -> tuple[str, str]:
    gds, spec = tmp_path / "basic.gds", tmp_path / "basic.power.json"
    _power_layout(gds)
    _power_spec(spec)
    return str(gds), str(spec)


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_power_refuses_a_below_floor_module(tmp_path, monkeypatch, capsys, fmt):
    gds, spec = _power_inputs(tmp_path)
    _stub_module_version(monkeypatch)

    _assert_cli_refusal(["power", gds, spec], "power", fmt, capsys)


def test_run_power_refuses_a_below_floor_module(tmp_path, monkeypatch):
    gds, spec = _power_inputs(tmp_path)
    _stub_module_version(monkeypatch)

    with pytest.raises(PowerError, match="klayout>=0.30"):
        run_power(gds, spec)


@pytest.mark.parametrize("version", AT_OR_ABOVE_THE_FLOOR)
def test_power_runs_as_before_at_or_above_the_floor(tmp_path, monkeypatch, version):
    gds, spec = _power_inputs(tmp_path)
    _stub_module_version(monkeypatch, version)

    report = run_power(gds, spec)

    assert report["island_count"] == 3
    assert report["provenance"]["klayout_version"] == version


# --- klt tap-distance --------------------------------------------------------


def _net_filtered_argv(path: str, spec: str) -> list[str]:
    return [
        "tap-distance",
        path,
        "--subject",
        "1/0",
        "--taps",
        "2/0",
        "--max-distance-um",
        "15",
        "--tap-net",
        "VSS",
        "--net-spec",
        spec,
    ]


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_tap_distance_refuses_a_below_floor_module_for_a_net_filter(
    tmp_path, monkeypatch, capsys, fmt
):
    argv = _net_filtered_argv(_net_layout(tmp_path), _net_spec(tmp_path))
    _stub_module_version(monkeypatch)

    _assert_cli_refusal(argv, "tap-distance", fmt, capsys)


def test_run_tap_distance_refuses_a_below_floor_module_for_a_net_filter(
    tmp_path, monkeypatch
):
    path, spec = _net_layout(tmp_path), _net_spec(tmp_path)
    _stub_module_version(monkeypatch)

    with pytest.raises(TapDistanceError, match="klayout>=0.30"):
        run_tap_distance(path, "1/0", "2/0", 15.0, tap_nets=["VSS"], net_spec=spec)


def test_tap_distance_without_a_net_filter_is_unchanged(tmp_path, monkeypatch, capsys):
    """Geometry-only grading never builds a connectivity graph, so a
    below-floor module does not block it -- and neither does a `--tap-net`
    with no `--net-spec`, which stays the documented `unsupported` verdict
    (exit 4) rather than an error."""
    path = _net_layout(tmp_path)
    _stub_module_version(monkeypatch)

    assert run_tap_distance(path, "1/0", "2/0", 15.0)["status"] == "pass"

    argv = [
        "tap-distance",
        path,
        "--subject",
        "1/0",
        "--taps",
        "2/0",
        "--max-distance-um",
        "15",
        "--tap-net",
        "VSS",
        "--format",
        "json",
    ]
    assert main(argv) == 4
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "unsupported"
    assert report["reason"] == "no_extraction"


@pytest.mark.parametrize("version", AT_OR_ABOVE_THE_FLOOR)
def test_tap_distance_net_filter_runs_as_before_at_or_above_the_floor(
    tmp_path, monkeypatch, version
):
    path, spec = _net_layout(tmp_path), _net_spec(tmp_path)
    _stub_module_version(monkeypatch, version)

    report = run_tap_distance(path, "1/0", "2/0", 15.0, tap_nets=["VSS"], net_spec=spec)

    assert report["status"] == "fail"


# --- klt em ------------------------------------------------------------------


@pytest.fixture
def layout_request(tmp_path, monkeypatch) -> Path:
    """A request reading a labelled two-terminal Metal1 layout through a
    resolved `gf180mcuA` stack, as ``tests/test_em_layout.py`` builds it."""
    install = tmp_path / "pdks" / "gf180mcuA"
    (install / "libs.tech").mkdir(parents=True)
    (install / "libs.ref").mkdir()
    monkeypatch.setenv("PDK_ROOT", str(install.parent))
    monkeypatch.delenv("PDK", raising=False)
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    metal1, metal1_label = layout.layer(34, 0), layout.layer(34, 10)
    for y, label in [(0, "BUS[0]"), (1000, "REF")]:
        top.shapes(metal1).insert(kdb.Box(0, y, 2000, y + 400))
        top.shapes(metal1_label).insert(kdb.Text(label, 1800, y + 200))
    layout.write(str(tmp_path / "pair.gds"))
    path = tmp_path / "layout.json"
    path.write_text(
        json.dumps(
            {"layout": "pair.gds", "region": {"cell": "TOP"}, "stackup": "gf180mcuA"}
        )
    )
    return path


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_cli_em_refuses_a_below_floor_module_for_layout_input(
    layout_request, monkeypatch, capsys, fmt
):
    _stub_module_version(monkeypatch)

    _assert_cli_refusal(["em", str(layout_request)], "em", fmt, capsys)


def test_run_em_refuses_a_below_floor_module_for_layout_input(
    layout_request, monkeypatch
):
    _stub_module_version(monkeypatch)

    with pytest.raises(EmError, match="klayout>=0.30"):
        run_em(str(layout_request))


def test_mesh_based_em_is_unchanged(tmp_path, monkeypatch):
    """A supplied mesh never reaches the layout translation, so a
    below-floor module solves as before."""
    monkeypatch.delenv("KLT_GEODE_BINARY", raising=False)
    request = _mesh_request(tmp_path, _geode_stub(tmp_path))
    _stub_module_version(monkeypatch)

    assert run_em(request)["status"] == "pass"


@pytest.mark.parametrize("version", AT_OR_ABOVE_THE_FLOOR)
def test_layout_input_translates_as_before_at_or_above_the_floor(
    layout_request, monkeypatch, version
):
    _stub_module_version(monkeypatch, version)

    prepared = _em_layout.prepare_layout(
        json.loads(layout_request.read_text()), str(layout_request.parent)
    )

    assert [terminal["name"] for terminal in prepared.terminals] == ["BUS[0]", "REF"]
