"""LibreLane step unit tests as contract tests for the `klt synthesize` and
`klt place-and-route` wrappers (issue #8211, slice 5 of #8206).

`librelane-step-unit-tests` pins, per LibreLane step, the inputs a case feeds
the tool and the ``config.json`` keys that drive it. ``klt`` never calls
LibreLane: it drives the same Yosys/OpenROAD with its own generated scripts.
Each case is therefore replayed at the **request-translation boundary**: the
case's config keys are mapped by hand onto the ``klt`` request schema, the
request runs against a stubbed engine, and the generated Yosys/OpenROAD
script is compared with the invocation LibreLane's own step Tcl emits for
the same keys; the real-tool tiers live in
``tests/test_librelane_step_wrappers_live.py``. The hand-written key mapping,
the per-step verdicts and every disagreement live in
``docs/design/librelane-corpora.md`` ("Step unit tests as wrapper contract
tests"); this module is that table's executable form.

This default lane needs the corpus cache but no tool and no PDK (a
fabricated sky130A install stands in). The corpus is skipped with a reason
when absent (#8207's helper), so CI, which does not fetch it, stays green.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from helpers.librelane_corpus import (
    REPO_ROOT,
    corpus_provenance,
    corpus_root,
    requires_corpus,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import pdk as pdk_module
from klayout_tools import synthesize
from klayout_tools.lef_header import read_lef_header
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.synthesize import run_synthesize
from test_place_and_route import (
    _isolate_pdk as _isolate_pnr_pdk,
)
from test_place_and_route import (
    _make_pdk_install as _fabricate_pnr_pdk,
)
from test_place_and_route import (
    _script_lines,
    _stage_script,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_synthesize import (
    _append_liberty_cells,
    _sky130_liberty_path,
)
from test_synthesize import (
    _isolate_pdk as _isolate_synth_pdk,
)
from test_synthesize import (
    _make_pdk_install as _fabricate_synth_pdk,
)

CORPUS = "step-unit-tests"
YOSYS_SYNTHESIS = "yosys.synthesis"
FLOORPLAN = "openroad.floorplan"
GLOBALPLACEMENT = "openroad.globalplacement"
GLOBALROUTING = "openroad.globalrouting"
DESIGN_DOC = REPO_ROOT / "docs" / "design" / "librelane-corpora.md"

#: LibreLane's ``DEFAULT_CORNER`` is ``nom_tt_025C_1v80``; the sky130A
#: liberty corner it names is ``tt_025C_1v80``.
_PDK = {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"}

_YOSYS_CASES = (
    "001-success",
    "002-chparam",
    "003-defines",
    "004-tristate",
    "005-extra_excluded_cells",
)

#: The ``place_pins`` failure on a DEF whose signal pins are already placed
#: (#8293): the live ``openroad.globalplacement`` replay is an ``xfail``
#: citing it until the ``place`` stage can skip IO placement.
PLACE_PINS_ISSUE = "#8293"

#: A relative ``floorplan.def_path`` is emitted verbatim and so resolves
#: against the process cwd, not the request directory (#8295).
DEF_PATH_ISSUE = "#8295"

#: The stubbed-OpenROAD tests patch ``subprocess.run`` wholesale; keep
#: provenance's git probes on the real runner (as ``test_place_and_route`` does).
pytestmark = pytest.mark.usefixtures("real_build_identity_git")


# ---- Case access and the config -> request mapping -------------------------------


def _case_dir(step: str, case: str, record_property=None) -> Path:
    """One case's directory in the fetched corpus, after attesting the pin."""
    root = corpus_root(CORPUS)
    if record_property is not None:
        record_property(
            "librelane_corpus",
            json.dumps(corpus_provenance(CORPUS), sort_keys=True),
        )
    return root / "by_id" / step / case


def _config(case_dir: Path) -> dict:
    return json.loads((case_dir / "config.json").read_text(encoding="utf-8"))


def _input_name(ref: str) -> str:
    """A ``VERILOG_FILES`` reference (``dir::x.v`` or ``./x.v``) -> ``x.v``."""
    return ref.removeprefix("dir::").removeprefix("./")


def _synthesize_request(case_dir: Path, workdir: Path, **extra) -> dict:
    """``yosys.synthesis`` keys -> ``klt synthesize`` request:
    ``VERILOG_FILES`` -> ``sources`` (copied beside the request),
    ``DESIGN_NAME`` -> ``hdl_toplevel``, ``SYNTH_PARAMETERS ["k=v"]`` ->
    ``parameters``, ``VERILOG_DEFINES`` (``SYNTH_DEFINES`` before 2.0.0b15)
    -> ``defines``, ``EXTRA_EXCLUDED_CELLS`` -> ``constraints.dont_use``."""
    cfg = _config(case_dir)
    sources = []
    for ref in cfg["VERILOG_FILES"]:
        name = _input_name(ref)
        shutil.copyfile(case_dir / name, workdir / name)
        sources.append(name)
    request = {
        "sources": sources,
        "hdl_toplevel": cfg["DESIGN_NAME"],
        "pdk": dict(_PDK),
    }
    if cfg.get("SYNTH_PARAMETERS"):
        request["parameters"] = {
            name: int(value)
            for name, _, value in (p.partition("=") for p in cfg["SYNTH_PARAMETERS"])
        }
    defines = cfg.get("VERILOG_DEFINES") or cfg.get("SYNTH_DEFINES")
    if defines:
        request["defines"] = {name: None for name in defines}
    if cfg.get("EXTRA_EXCLUDED_CELLS"):
        request["constraints"] = {"dont_use": list(cfg["EXTRA_EXCLUDED_CELLS"])}
    request.update(extra)
    return request


def _site_size(tech_lef: str, site: str) -> tuple[float, float]:
    sites = {entry["name"]: entry for entry in read_lef_header(tech_lef)["sites"]}
    return sites[site]["width_um"], sites[site]["height_um"]


def _number(value: float) -> float:
    """An integral coordinate as ``int`` so the Tcl reads ``0`` not ``0.0``."""
    return int(value) if float(value).is_integer() else float(value)


def _absolute_floorplan(cfg: dict, site_size: tuple[float, float]) -> dict:
    """LibreLane's ``floorplan.tcl`` for ``FP_SIZING=absolute``: the core is
    the die inset by ``{LEFT,RIGHT}_MARGIN_MULT`` site widths and
    ``{TOP,BOTTOM}_MARGIN_MULT`` site heights. ``klt`` has no margin keys;
    the caller computes the core and states it as ``core_area_um``."""
    die = [_number(v) for v in str(cfg["DIE_AREA"]).split()]
    width, height = site_size
    core = [
        die[0] + cfg["LEFT_MARGIN_MULT"] * width,
        die[1] + cfg["BOTTOM_MARGIN_MULT"] * height,
        die[2] - cfg["RIGHT_MARGIN_MULT"] * width,
        die[3] - cfg["TOP_MARGIN_MULT"] * height,
    ]
    return {
        "method": "explicit",
        "die_area_um": die,
        "core_area_um": [_number(round(v, 6)) for v in core],
        "site": cfg["PLACE_SITE"],
    }


def _stage_inverter_netlist(tmp_path: Path, record_property=None) -> None:
    shutil.copyfile(
        _case_dir(FLOORPLAN, "001-success", record_property) / "inverter.nl.v",
        tmp_path / "inverter.nl.v",
    )


def _inverter_request(record_property=None, **extra) -> dict:
    """The floorplan case's netlist and absolute floorplan as a ``klt
    place-and-route`` request; ``PDK_ROOT`` must declare the ``unithd`` site."""
    cfg = _config(_case_dir(FLOORPLAN, "001-success", record_property))
    lef = pdk_module.lef_files(
        _PDK["cell_library"], variant="sky130A", root=os.environ.get("PDK_ROOT")
    )
    request = {
        "engine": "openroad",
        "netlist": "inverter.nl.v",
        "hdl_toplevel": cfg["DESIGN_NAME"],
        "pdk": dict(_PDK),
        "floorplan": _absolute_floorplan(
            cfg, _site_size(str(lef["tech_lef"]), cfg["PLACE_SITE"])
        ),
        "seed": 1,
    }
    request.update(extra)
    return request


def _globalplacement_request(
    tmp_path: Path, record_property=None, *, absolute_def_path: bool = False
) -> dict:
    """The placement case's published DEF as ``floorplan.def_path`` and its
    ``PL_TARGET_DENSITY_PCT`` as ``placement_density`` (percent -> fraction).
    ``absolute_def_path`` avoids #8295 for a real OpenROAD run."""
    case_dir = _case_dir(GLOBALPLACEMENT, "001-success", record_property)
    cfg = _config(case_dir)
    shutil.copyfile(case_dir / "inverter.def", tmp_path / "inverter.def")
    _stage_inverter_netlist(tmp_path, record_property)
    def_path = str(tmp_path / "inverter.def") if absolute_def_path else "inverter.def"
    return _inverter_request(
        record_property,
        floorplan={"method": "def", "def_path": def_path},
        io={"layer_h": cfg["FP_IO_HLAYER"], "layer_v": cfg["FP_IO_VLAYER"]},
        placement_density=cfg["PL_TARGET_DENSITY_PCT"] / 100,
        target_stage="place",
    )


def _globalrouting_request(record_property=None, **extra) -> dict:
    """The routing case's ``RT_*``, ``GRT_OVERFLOW_ITERS`` and
    ``GRT_ALLOW_CONGESTION`` keys on the floorplan case's inverter (the
    case's own DEF-only input cannot be fed to ``klt``: see the live test)."""
    cfg = _config(_case_dir(GLOBALROUTING, "001-success", record_property))
    return _inverter_request(
        record_property,
        io={"layer_h": cfg["FP_IO_HLAYER"], "layer_v": cfg["FP_IO_VLAYER"]},
        library={
            "route_layers": {"low": cfg["RT_MIN_LAYER"], "high": cfg["RT_MAX_LAYER"]}
        },
        route_congestion_iterations=cfg["GRT_OVERFLOW_ITERS"],
        route_allow_congestion=cfg["GRT_ALLOW_CONGESTION"],
        target_stage="route",
        **extra,
    )


def _write_request(path: Path, request: dict) -> str:
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _upstream_rows(def_path: Path) -> tuple[list[float], int, int]:
    """``([min_x, min_y, max_x] in µm, rows, sites)`` of a DEF's ``ROW``
    records: the core upstream's floorplan built for this design."""
    rows = re.findall(
        r"^ROW \S+ \S+ (\d+) (\d+) \S+ DO (\d+) BY \d+ STEP (\d+)",
        def_path.read_text(encoding="utf-8"),
        re.M,
    )
    xs = [
        (int(x), int(y), int(x) + int(do) * int(step), int(do))
        for x, y, do, step in rows
    ]
    return (
        [
            min(r[0] for r in xs) / 1000,
            min(r[1] for r in xs) / 1000,
            max(r[2] for r in xs) / 1000,
        ],
        len(xs),
        sum(r[3] for r in xs),
    )


# ---- yosys.synthesis: the generated .ys (no Yosys) -------------------------------


class _ScriptCaptured(Exception):
    """Raised by the fake Yosys once the generated script exists."""


def _generated_yosys_script(tmp_path, monkeypatch, case: str) -> list[str]:
    """The ``.ys`` lines ``klt synthesize`` generates for one case, through the
    real request path: a fabricated sky130A liberty and a fake Yosys (``abc``
    reporting ``-dont_use``), stopped at the script run."""
    _isolate_synth_pdk(monkeypatch, tmp_path)
    _fabricate_synth_pdk(tmp_path / "install", "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "install"))
    _append_liberty_cells(
        _sky130_liberty_path(tmp_path),
        ("sky130_fd_sc_hd__mux2_1", "sky130_fd_sc_hd__mux2_2"),
    )
    request = _synthesize_request(_case_dir(YOSYS_SYNTHESIS, case), tmp_path)
    scripts: list[str] = []

    def fake_run_in_group(cmd, **_kwargs):
        if cmd[:2] == ["yosys", "-V"]:
            return fake_completed(stdout="Yosys 0.67 (git sha1 deadbeef)\n")
        if cmd[:3] == ["yosys", "-p", "help abc"]:
            return fake_completed(stdout="    -dont_use <cell_name>\n")
        assert cmd[:2] == ["yosys", "-s"], cmd
        scripts.append(cmd[2])
        raise _ScriptCaptured

    monkeypatch.setattr(synthesize, "run_in_group", fake_run_in_group)
    with pytest.raises(_ScriptCaptured):
        run_synthesize(_write_request(tmp_path / "request.json", request))
    assert len(scripts) == 1
    text = Path(scripts[0]).read_text(encoding="utf-8")
    return [line for line in text.splitlines() if line and not line.startswith("#")]


def _one_line(lines: list[str], fragment: str) -> str:
    matches = [line for line in lines if fragment in line]
    assert len(matches) == 1, matches
    return matches[0]


@requires_corpus(CORPUS)
@pytest.mark.parametrize("case", _YOSYS_CASES)
def test_yosys_synthesis_reads_each_case_under_its_top(
    tmp_path, monkeypatch, record_property, case
):
    """Every source fixture: the case's own files reach ``read_verilog`` and
    ``DESIGN_NAME`` becomes ``hierarchy -check -top``, exactly where
    LibreLane's ``synthesize.tcl`` puts them."""
    lines = _generated_yosys_script(tmp_path, monkeypatch, case)
    cfg = _config(_case_dir(YOSYS_SYNTHESIS, case, record_property))
    reads = [line for line in lines if line.startswith("read_verilog")]
    assert [os.path.basename(line.split()[-1]) for line in reads] == [
        _input_name(ref) for ref in cfg["VERILOG_FILES"]
    ]
    assert f"hierarchy -check -top {cfg['DESIGN_NAME']}" in lines


@requires_corpus(CORPUS)
def test_yosys_chparam_is_the_upstream_chparam_line(tmp_path, monkeypatch):
    """``SYNTH_PARAMETERS: ["width=16"]`` -> ``chparam -set width 16 <top>``
    between ``read_verilog`` and ``hierarchy``: the line LibreLane's
    ``synthesize.tcl`` emits for the key, in the same position."""
    lines = _generated_yosys_script(tmp_path, monkeypatch, "002-chparam")
    chparam = lines.index("chparam -set width 16 parameterized_mux")
    assert chparam > lines.index(_one_line(lines, "read_verilog"))
    assert chparam < lines.index("hierarchy -check -top parameterized_mux")


@requires_corpus(CORPUS)
def test_yosys_verilog_defines_reach_read_verilog(tmp_path, monkeypatch):
    """``VERILOG_DEFINES: ["REMOVER"]`` -> ``read_verilog -D REMOVER``:
    LibreLane's global ``verilog_defines -DREMOVER``, attached to the read."""
    lines = _generated_yosys_script(tmp_path, monkeypatch, "003-defines")
    assert _one_line(lines, "read_verilog").split()[1:3] == ["-D", "REMOVER"]


@requires_corpus(CORPUS)
def test_yosys_extra_excluded_cells_reach_abc_dont_use(tmp_path, monkeypatch):
    """``EXTRA_EXCLUDED_CELLS`` -> ``constraints.dont_use`` -> one
    ``abc -dont_use <glob>``. LibreLane (2.0.0+) instead removes the cells
    from the liberty before ``abc -liberty``: the same mapping exclusion."""
    lines = _generated_yosys_script(tmp_path, monkeypatch, "005-extra_excluded_cells")
    abc = _one_line(lines, " abc -liberty ")
    assert "-dont_use sky130_fd_sc_hd__mux2_*" in abc


# ---- OpenROAD: the generated stage Tcl (no OpenROAD) -----------------------------

#: sky130A's real ``unithd`` declaration (``sky130_fd_sc_hd__nom.tlef``), planted
#: in the fabricated install so the floorplan translation reads the site size
#: from the LEF as ``floorplan.tcl`` does.
_UNITHD_TECH_LEF = (
    "UNITS\n  DATABASE MICRONS 1000 ;\nEND UNITS\n\nSITE unithd\n"
    "  SYMMETRY Y ;\n  CLASS CORE ;\n  SIZE 0.46 BY 2.72 ;\nEND unithd\n"
)


def _stage_pnr_pdk(tmp_path, monkeypatch) -> None:
    _isolate_pnr_pdk(monkeypatch, tmp_path)
    _fabricate_pnr_pdk(tmp_path / "install", "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "install"))
    tech_lef = (
        tmp_path
        / "install/sky130A/libs.ref/sky130_fd_sc_hd/techlef/sky130_fd_sc_hd__nom.tlef"
    )
    tech_lef.write_text(_UNITHD_TECH_LEF, encoding="utf-8")


def _stage_tcl(tmp_path, monkeypatch, request: dict, stage: str) -> list[str]:
    """``run_place_and_route`` against a fake OpenROAD: the Tcl of ``stage``."""
    request_path = _write_request(tmp_path / "request.json", request)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    run_place_and_route(request_path)
    return _script_lines(_stage_script(request_path, stage, request["hdl_toplevel"]))


@requires_corpus(CORPUS)
def test_openroad_floorplan_absolute_sizing_translates_to_initialize_floorplan(
    tmp_path, monkeypatch, record_property
):
    """``FP_SIZING=absolute``: ``DIE_AREA`` -> ``floorplan.die_area_um``,
    the four ``*_MARGIN_MULT`` keys x the LEF site -> ``floorplan.core_area_um``,
    ``PLACE_SITE`` -> ``floorplan.site``. The core is cross-checked against
    upstream's own output: the ROW records of the placement case's ``inverter.def``."""
    _stage_pnr_pdk(tmp_path, monkeypatch)
    _stage_inverter_netlist(tmp_path, record_property)
    request = _inverter_request(record_property, target_stage="floorplan")
    # Read every corpus file before the engine stub goes in: it patches
    # ``subprocess.run`` wholesale, git probes included.
    upstream, _rows, _sites = _upstream_rows(
        _case_dir(GLOBALPLACEMENT, "001-success", record_property) / "inverter.def"
    )
    lines = _stage_tcl(tmp_path, monkeypatch, request, "floorplan")

    assert request["floorplan"]["core_area_um"][:3] == pytest.approx(upstream)
    assert (
        "initialize_floorplan -die_area {0 0 34.5 57.12} "
        "-core_area {5.52 10.88 28.98 46.24} -site unithd"
    ) in lines


@requires_corpus(CORPUS)
def test_openroad_globalplacement_density_is_a_fraction(
    tmp_path, monkeypatch, record_property
):
    """``PL_TARGET_DENSITY_PCT`` is a percentage ``gpl.tcl`` divides by 100;
    ``placement_density`` is that fraction, and the percentage itself is
    rejected. ``-routability_driven`` is always emitted (upstream:
    ``PL_ROUTABILITY_DRIVEN``); ``-timing_driven`` only under a declared
    clock, which the inverter lacks (upstream: ``PL_TIME_DRIVEN``)."""
    _stage_pnr_pdk(tmp_path, monkeypatch)
    request = _globalplacement_request(tmp_path, record_property)
    percent = _config(_case_dir(GLOBALPLACEMENT, "001-success", record_property))[
        "PL_TARGET_DENSITY_PCT"
    ]
    lines = _stage_tcl(tmp_path, monkeypatch, request, "place")
    assert "global_placement -density 0.75 -routability_driven -random_seed 1" in lines

    request["placement_density"] = percent
    with pytest.raises(PlaceAndRouteError, match="placement_density"):
        _stage_tcl(tmp_path, monkeypatch, request, "place")


@requires_corpus(CORPUS)
@pytest.mark.xfail(
    strict=True,
    reason=DEF_PATH_ISSUE
    + ": a relative floorplan.def_path is emitted verbatim and OpenROAD "
    "resolves it against the process cwd, not the request directory",
)
def test_relative_def_path_resolves_against_the_request_directory(
    tmp_path, monkeypatch, record_property
):
    """``docs/cli/place-and-route.md``: relative paths inside the request
    resolve against the request file's own directory, as ``netlist`` does."""
    _stage_pnr_pdk(tmp_path, monkeypatch)
    request = _globalplacement_request(tmp_path, record_property)
    lines = _stage_tcl(tmp_path, monkeypatch, request, "floorplan")
    assert f"read_def -floorplan_initialize {tmp_path / 'inverter.def'}" in lines


@requires_corpus(CORPUS)
def test_openroad_globalrouting_layer_range_and_congestion_flags(
    tmp_path, monkeypatch, record_property
):
    """``RT_MIN_LAYER``/``RT_MAX_LAYER`` -> ``library.route_layers`` ->
    ``set_routing_layers -signal <low>-<high>`` (upstream also passes
    ``-clock`` with the same range); ``GRT_OVERFLOW_ITERS`` ->
    ``-congestion_iterations``; ``GRT_ALLOW_CONGESTION`` ->
    ``-allow_congestion``. Upstream always passes ``-congestion_iterations``
    (default 64); klt omits it unless requested."""
    _stage_pnr_pdk(tmp_path, monkeypatch)
    _stage_inverter_netlist(tmp_path, record_property)
    request = _globalrouting_request(record_property)
    lines = _stage_tcl(tmp_path, monkeypatch, request, "route")
    assert "set_routing_layers -signal met1-met4" in lines
    assert "global_route -verbose -congestion_iterations 50 -allow_congestion" in lines


@requires_corpus(CORPUS)
def test_the_mapping_table_names_every_wrapped_step_id(record_property):
    """The table in ``docs/design/librelane-corpora.md`` must name every
    ``openroad.*``/``yosys.*`` step id under ``by_id/``, so a pin bump that
    adds a step fails here instead of leaving the table stale."""
    section = DESIGN_DOC.read_text(encoding="utf-8").split(
        "## Step unit tests as wrapper contract tests", 1
    )[1]
    section = section.split("\n## ", 1)[0]
    by_id = _case_dir("yosys.synthesis", "001-success", record_property).parents[1]
    ids = sorted(
        p.name
        for p in by_id.iterdir()
        if p.is_dir() and p.name.startswith(("openroad.", "yosys."))
    )
    assert ids
    missing = [step for step in ids if f"`{step}`" not in section]
    assert not missing, missing
