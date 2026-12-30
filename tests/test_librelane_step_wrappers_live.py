"""Live tiers of the LibreLane step-wrapper contract tests (issue #8211).

Companion of ``tests/test_librelane_step_wrappers.py``: the same cases, run
for real against the tool each wrapper drives, with the outcome compared
against what the case's ``handler.py`` asserts upstream.

- ``yosys.synthesis`` (``slow``): a real ``yosys`` and a real sky130A
  liberty. CI installs Yosys but does not fetch the corpus, so this tier
  runs wherever both are present.
- OpenROAD (``live_openroad``): a real ``openroad`` and a real sky130A
  LEF/liberty/GDS install. The marker joins the ``post-route-sta-live`` lane,
  which fetches the corpus for exactly these tests.

Both tiers also need the corpus cache (#8207's helper skips with a reason
when it is absent) and are skipped by the same ``KLT_SKIP_OPENROAD_TESTS``
opt-out as the other real-OpenROAD tiers.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from helpers.librelane_corpus import requires_corpus
from klayout_tools import synthesize
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.synthesize import SynthesizeError, run_synthesize
from test_librelane_step_wrappers import (
    CORPUS,
    GLOBALPLACEMENT,
    PLACE_PINS_ISSUE,
    YOSYS_SYNTHESIS,
    _case_dir,
    _globalplacement_request,
    _globalrouting_request,
    _inverter_request,
    _stage_inverter_netlist,
    _synthesize_request,
    _upstream_rows,
    _write_request,
)
from test_place_and_route import _REAL_SKY130_PNR_VARIANT, _stage_script
from test_synthesize import _REAL_SKY130_VARIANT, HAVE_YOSYS
from test_synthesize_arithmetic import _synth_script_path

_LIVE_YOSYS = pytest.mark.skipif(
    not HAVE_YOSYS or _REAL_SKY130_VARIANT is None,
    reason="needs yosys on PATH and a host-resolved sky130_fd_sc_hd liberty",
)
_LIVE_SV2V = pytest.mark.skipif(
    shutil.which("sv2v") is None, reason="needs sv2v on PATH"
)
_LIVE_OPENROAD = pytest.mark.skipif(
    _REAL_SKY130_PNR_VARIANT is None
    or shutil.which("openroad") is None
    or os.environ.get("KLT_SKIP_OPENROAD_TESTS") == "1",
    reason="needs openroad on PATH, a sky130_fd_sc_hd LEF/liberty/GDS install, "
    "and KLT_SKIP_OPENROAD_TESTS unset",
)


def _live_synthesize(tmp_path, monkeypatch, case: str, *, tag: str, **extra) -> dict:
    """``run_synthesize`` on one ``yosys.synthesis`` case against the real
    host-resolved sky130A liberty."""
    root, variant = _REAL_SKY130_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    request = _synthesize_request(_case_dir(YOSYS_SYNTHESIS, case), tmp_path, **extra)
    return run_synthesize(_write_request(tmp_path / f"request-{tag}.json", request))


def _netlist_text(tmp_path, report: dict, top: str) -> str:
    """The mapped netlist of a real run: ``netlist_path`` omits the absolute
    path outside a repo (issue #1844), so it is rebuilt from ``run_id``."""
    run_dir = Path(_synth_script_path(tmp_path, report, top)).parent
    return (run_dir / f"{top}_synth.v").read_text(encoding="utf-8")


def _live_pnr(tmp_path, monkeypatch, request: dict) -> dict:
    """``run_place_and_route`` on one request against the real host-resolved
    sky130A install; inputs are staged under ``tmp_path`` so a Docker-backed
    ``openroad`` wrapper (which mounts ``$PWD`` and ``$TMPDIR``) sees them."""
    root, variant = _REAL_SKY130_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    return run_place_and_route(_write_request(tmp_path / "request.json", request))


# --------------------------------------------------------------------------- #
# yosys.synthesis, for real
# --------------------------------------------------------------------------- #


@requires_corpus(CORPUS)
@_LIVE_YOSYS
@_LIVE_SV2V
@pytest.mark.slow
def test_live_yosys_001_success_needs_the_sv2v_frontend(
    tmp_path, monkeypatch, record_property
):
    """Upstream reads every file with ``read_verilog -sv``; ``nr_ff.v`` is
    SystemVerilog under a ``.v`` name. klt chooses the frontend by extension,
    so the upstream expectation (success, one mapped flop) reproduces with
    ``sv_frontend: "sv2v"``; the default reader's syntax error at line 6 is
    the control recorded in the doc."""
    with pytest.raises(SynthesizeError, match=r"nr_ff\.v:6: ERROR: syntax error"):
        _live_synthesize(tmp_path, monkeypatch, "001-success", tag="default")
    report = _live_synthesize(
        tmp_path, monkeypatch, "001-success", tag="sv2v", sv_frontend="sv2v"
    )
    assert report["status"] == "ok"
    assert report["instance_count"] == 1
    assert "dfxtp" in next(iter(report["instance_counts_by_type"]))


@requires_corpus(CORPUS)
@_LIVE_YOSYS
@pytest.mark.slow
def test_live_yosys_002_chparam_narrows_the_port(
    tmp_path, monkeypatch, record_property
):
    """The handler asserts port ``A`` is 16 bits after ``SYNTH_PARAMETERS``;
    the control is the Verilog default of 32."""
    top = "parameterized_mux"
    report = _live_synthesize(tmp_path, monkeypatch, "002-chparam", tag="set")
    assert report["parameters"] == {"width": 16}
    assert "input [15:0] A;" in _netlist_text(tmp_path, report, top)
    control = _live_synthesize(
        tmp_path, monkeypatch, "002-chparam", tag="unset", parameters=None
    )
    assert "input [31:0] A;" in _netlist_text(tmp_path, control, top)
    assert report["instance_count"] < control["instance_count"]


@requires_corpus(CORPUS)
@_LIVE_YOSYS
@pytest.mark.slow
def test_live_yosys_003_defines_remove_the_module(
    tmp_path, monkeypatch, record_property
):
    """The handler asserts the step raises: ``REMOVER`` blanks the only
    module, so there is no top. klt fails the same way; without the define
    the same source maps."""
    with pytest.raises(SynthesizeError, match="parameterized_mux' not found"):
        _live_synthesize(tmp_path, monkeypatch, "003-defines", tag="defined")
    control = _live_synthesize(
        tmp_path, monkeypatch, "003-defines", tag="undefined", defines=None
    )
    assert control["status"] == "ok"


@requires_corpus(CORPUS)
@_LIVE_YOSYS
@pytest.mark.slow
def test_live_yosys_004_tristate_fails_on_the_shared_wire(
    tmp_path, monkeypatch, record_property
):
    """Upstream's handler expects the step to complete and report one
    ``synthesis__check_error__count``; klt has no such metric and fails in
    ``synth`` on the two ``1'bz`` ternary drivers of ``k`` (``mux.v`` lines 32
    and 33). LibreLane's own pass sequence fails at the same cell on this
    Yosys build (see the doc), so the gap is upstream's stale expectation;
    this pins the diagnostic klt gives."""
    with pytest.raises(SynthesizeError) as excinfo:
        _live_synthesize(tmp_path, monkeypatch, "004-tristate", tag="x")
    message = str(excinfo.value)
    assert "already driven" in message
    assert "mux.v:32" in message and "mux.v:33" in message


@requires_corpus(CORPUS)
@_LIVE_YOSYS
@pytest.mark.slow
def test_live_yosys_005_extra_excluded_cells_drop_every_mux2(
    tmp_path, monkeypatch, record_property
):
    """The handler asserts no ``sky130_fd_sc_hd__mux2_*`` cell survives; the
    control (no exclusion) maps the muxes to mux2 cells."""
    if not synthesize._abc_supports_dont_use():
        pytest.skip("the installed Yosys has no abc -dont_use")
    report = _live_synthesize(
        tmp_path, monkeypatch, "005-extra_excluded_cells", tag="x"
    )
    assert report["cell_exclusions"]["requested"] == ["sky130_fd_sc_hd__mux2_*"]
    assert not [
        cell
        for cell in report["instance_counts_by_type"]
        if cell.startswith("sky130_fd_sc_hd__mux2_")
    ]
    control = _live_synthesize(
        tmp_path,
        monkeypatch,
        "005-extra_excluded_cells",
        tag="control",
        constraints=None,
    )
    assert any(
        cell.startswith("sky130_fd_sc_hd__mux2_")
        for cell in control["instance_counts_by_type"]
    )


# --------------------------------------------------------------------------- #
# OpenROAD, for real
# --------------------------------------------------------------------------- #


@requires_corpus(CORPUS)
@_LIVE_OPENROAD
@pytest.mark.live_openroad
def test_live_openroad_floorplan_001_success(tmp_path, monkeypatch, record_property):
    """The upstream handler asserts the die OpenROAD built equals
    ``DIE_AREA``. The core, row and site counts are asserted against
    upstream's own floorplan output: the ROW records of the placement case's
    published ``inverter.def``."""
    _stage_inverter_netlist(tmp_path, record_property)
    request = _inverter_request(record_property, threads=1, target_stage="floorplan")
    report = _live_pnr(tmp_path, monkeypatch, request)
    assert report["stage_reached"] == "floorplan"

    die = request["floorplan"]["die_area_um"]
    core = request["floorplan"]["core_area_um"]
    assert report["die_area_um2"] == pytest.approx(
        (die[2] - die[0]) * (die[3] - die[1]), abs=0.01
    )
    assert report["core_area_um2"] == pytest.approx(
        (core[2] - core[0]) * (core[3] - core[1]), abs=0.01
    )
    upstream, rows, sites = _upstream_rows(
        _case_dir(GLOBALPLACEMENT, "001-success", record_property) / "inverter.def"
    )
    assert core[:3] == pytest.approx(upstream)
    metrics_path = (
        Path(
            _stage_script(
                os.path.join(str(tmp_path), "request.json"), "floorplan", "inverter"
            )
        ).parent
        / "inverter_floorplan_metrics.json"
    )
    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    assert (metrics["design__rows"], metrics["design__sites"]) == (rows, sites)


@requires_corpus(CORPUS)
@_LIVE_OPENROAD
@pytest.mark.live_openroad
@pytest.mark.xfail(
    strict=True,
    raises=PlaceAndRouteError,
    reason=PLACE_PINS_ISSUE
    + ": the place stage's place_pins stops with PPL-0106/PPL-0107 on the "
    "pre-placed signal pins the published DEF carries",
)
def test_live_openroad_globalplacement_001_success(
    tmp_path, monkeypatch, record_property
):
    """Upstream's ``OpenROAD.GlobalPlacement`` has no handler: the step
    succeeds on the published ``inverter.def`` at ``PL_TARGET_DENSITY_PCT=75``."""
    request = _globalplacement_request(
        tmp_path, record_property, absolute_def_path=True
    )
    request["threads"] = 1
    try:
        report = _live_pnr(tmp_path, monkeypatch, request)
    except PlaceAndRouteError as exc:
        assert "PPL-0107" in str(exc), str(exc)
        raise
    assert report["stage_reached"] == "place"
    assert report["applied"]["placement_density"] == 0.75


@requires_corpus(CORPUS)
@_LIVE_OPENROAD
@pytest.mark.live_openroad
def test_live_openroad_globalrouting_001_success(
    tmp_path, monkeypatch, record_property
):
    """The case's own input is DEF/ODB only (no netlist), which ``klt
    place-and-route`` cannot take: it links a netlist before ``read_def``.
    Its routing keys are replayed on the inverter instead. Upstream's
    ``OpenROAD.GlobalRouting`` has no handler: the step succeeds on TinyQV."""
    _stage_inverter_netlist(tmp_path, record_property)
    report = _live_pnr(
        tmp_path, monkeypatch, _globalrouting_request(record_property, threads=1)
    )
    assert report["stage_reached"] == "route"
    assert report["applied"] == {
        "placement_density": 0.6,
        # No clock in the request, so neither pass has anything to work from.
        "timing_driven_placement": False,
        "resizer_repair": False,
        "route_congestion_iterations": 50,
        "route_allow_congestion": True,
        "antenna_repair_ratio_margin": 0,
        "signal_layers": "met1-met4",
        "route_detailed_iterations": None,
        "route_disable_via_gen": False,
    }
    assert report["route_drc_violation_count"] == 0
