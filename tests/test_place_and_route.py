"""Tests for `klt place-and-route` and the `klayout_tools.place_and_route`
library.

Four tiers, mirroring `tests/test_synthesize.py`'s own structure:

- **Request/library unit tests** exercise `load_request`/`run_place_and_route`'s
  validation paths (bad request, floorplan-method conflicts, missing
  seed/constraints, unresolvable `pdk.cell_library`/corner/LEF) directly,
  against **fabricated** open_pdks-layout PDK installs created under
  `tmp_path` (never a real PDK).
- **Stubbed-OpenROAD tests** run `run_place_and_route` end to end with
  `place_and_route.subprocess.run` replaced by a fake that writes the same
  `-metrics <file>.json` shape a real per-stage OpenROAD run produces
  (verified live for issue #425's own worked example -- see
  `place_and_route.py`'s own module docstring) -- no `openroad` binary
  required, covering a full route-stage run, a `target_stage: "place"`
  partial run (success case), and an engine failure partway through a
  stage. The DEF->GDS merge (`_merge_def_to_gds`) is stubbed out for these
  tests (it needs a real DEF + real standard-cell GDS view to exercise
  meaningfully) and covered by its own focused unit tests below.
- **CLI tests** cover exit codes and `--format text/json`.
- **Integration tests** (`@pytest.mark.skipif` when either `openroad` is not
  on `$PATH` or no real PDK install resolving that test's own
  `<cell_library>` LEF/liberty/GDS set is found) run the real GCD worked
  example end to end -- this is the acceptance criterion's "verified end to
  end against a real install" check. There is one per supported
  standard-cell library: `sky130_fd_sc_hd` (issue #425) and
  `gf180mcu_fd_sc_mcu9t5v0` (issue #637), gated via `_find_real_pnr_variant()`,
  and `sg13g2_stdcell` (issue #1784), gated via the separate
  `_find_real_ihp_pnr_variant()` -- IHP-Open-PDK ships no `techlef/`
  subdirectory at all, so it cannot be found by the open_pdks-shaped probe
  the other two share. None is required for CI (`ci.yml`'s
  PR-gating `test` job installs neither `openroad` nor a real
  standard-cell PDK; the `workflow_dispatch`-only
  `place-and-route-smoke.yml` job added by issue #1328 does provision
  both, but for sky130A only and never on a PR) but each runs on any
  machine with both halves of its toolchain. **This repo's own worked
  example for issue #425 instead verified the identical code path
  manually via a real `openroad/orfs` Docker
  image** (`openroad -no_init -exit -metrics ...`
  against a real volare-fetched `sky130A` install, floorplan through a full
  detailed route with 0 DRC violations, followed by a real DEF->GDS merge
  via this module's own `_merge_def_to_gds` producing a valid GDS) -- see
  the PR description for the full transcript; that manual run is not
  automated as a test here since it depends on Docker, which is not a
  project dependency. **The gf180mcu sibling (issue #637) has now had its
  own equivalent live run too** (issue #1331, 2026-08-22): `openroad
  26Q3-1080-gab6fd26351` from the `openroad/orfs:latest` Docker image
  against a real volare `gf180mcuC` install (`open_pdks
  c6d73a35f524070e85faff4a6a9eef49553ebc2b`), floorplan through a full
  detailed route with `route__drc_errors: 0` and 0 antenna-violating
  nets/pins, followed by a real DEF->GDS merge producing a valid GDS. See
  `docs/cli/place-and-route.md`'s "Live verification" section for the full
  result, including the two findings that run surfaced (the 5LM variant
  requirement encoded in `_find_real_pnr_variant` below, and the
  `request.power`-dependent DRC outcome of the merged GDS).
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from helpers.place_and_route_merge import (
    _skipped_m4_grid_repair,
    _skipped_power_stack_repair,
    _skipped_via_pad_trim,
)
from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import _paths, place_and_route
from klayout_tools import extract as extract_module
from klayout_tools import pdk as pdk_module
from klayout_tools import place_and_route_power_audit as power_audit
from klayout_tools._openroad_engine import timing_status
from klayout_tools.cli import main
from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    load_request,
    run_place_and_route,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_GCD_RTL = """\
module gcd #(
    parameter WIDTH = 16
) (
    input  wire             clk,
    input  wire             rst_n,
    input  wire              start,
    input  wire [WIDTH-1:0] a_in,
    input  wire [WIDTH-1:0] b_in,
    output reg              done,
    output reg  [WIDTH-1:0] result
);

    reg [WIDTH-1:0] a, b;
    reg             busy;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            a      <= {WIDTH{1'b0}};
            b      <= {WIDTH{1'b0}};
            busy   <= 1'b0;
            done   <= 1'b0;
            result <= {WIDTH{1'b0}};
        end else if (start && !busy) begin
            a      <= a_in;
            b      <= b_in;
            busy   <= 1'b1;
            done   <= 1'b0;
        end else if (busy) begin
            if (b == {WIDTH{1'b0}}) begin
                busy   <= 1'b0;
                done   <= 1'b1;
                result <= a;
            end else if (a > b) begin
                a <= a - b;
            end else begin
                b <= b - a;
            end
        end else begin
            done <= 1'b0;
        end
    end

endmodule
"""


def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


def _write_request(path: Path, request: dict) -> str:
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _synth_netlist_path(synth_request_path: str, hdl_toplevel: str, run_id: str) -> str:
    """The real absolute path `run_synthesize` wrote its mapped netlist to.

    Issue #1844 normalized the response's own `netlist_path` field to the
    `{path, scope}` shape (and `tmp_path` is not a git repo, so it reports
    `scope: "external"`, `path: None` -- correctly omitting the absolute
    path from the response). These real-binary integration tests still need
    the actual filesystem path to wire into a downstream request, so this
    reconstructs it directly from `run_synthesize`'s own documented
    convention (`synthesize.py`'s module docstring): `.klt/synthesize/
    <run_id>/<hdl_toplevel>_synth.v`, next to the request file.
    """
    request_dir = os.path.dirname(os.path.abspath(synth_request_path))
    if not isinstance(run_id, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", run_id
    ):
        raise ValueError("invalid synthesis run_id")
    return os.path.join(
        request_dir, ".klt", "synthesize", run_id, f"{hdl_toplevel}_synth.v"
    )


def _non_layer_map_warnings(report: dict) -> list[str]:
    """``report["warnings"]`` minus the DEF->GDS layer-map caveat (issue #4481).

    These fixtures resolve no KLayout layer map, so that warning rides along;
    the tests below count only the power-delivery / row-rail warnings.
    """
    return [w for w in report["warnings"] if "KLayout LEF/DEF layer map" not in w]


def _power_without_placed(report: dict) -> dict:
    """The response's `power` block minus issue #2086's additive `placed`
    audit, so an exact-dict assertion can still pin every other member.

    `power.placed` carries a `tmp_path`-derived `def_path`, which cannot be
    spelled in a literal -- every caller asserts on it separately.
    """
    return {key: value for key, value in report["power"].items() if key != "placed"}


def _fake_def(
    *,
    masters: dict[str, int] | None = None,
    special_nets: tuple[tuple[str, int, int, int], ...] = (),
) -> str:
    """A structurally real (if geometrically meaningless) DEF, for issue
    #2086's power-delivery audit.

    `masters` maps a macro name to how many `COMPONENTS` records to write
    for it; `special_nets` is one `(name, followpin_segments,
    stripe_segments, vias)` tuple per `SPECIALNETS` entry. The sections are
    real LEF/DEF 5.8 syntax -- the audit is a text scan of exactly these
    two sections, so a fixture that fakes their *shape* exercises it
    faithfully without needing a real OpenROAD run. `special_nets=()`
    writes no `SPECIALNETS` section at all, which is what a DEF from a run
    with no PDN genuinely looks like (DEF omits empty sections).
    """
    records = [
        f"- inst_{master}_{index} {master} + PLACED ( {index * 10} 0 ) N ;"
        for master, count in (masters or {}).items()
        for index in range(count)
    ]
    lines = [
        "VERSION 5.8 ;",
        "DESIGN gcd ;",
        "UNITS DISTANCE MICRONS 1000 ;",
        f"COMPONENTS {len(records)} ;",
        *records,
        "END COMPONENTS",
    ]
    if special_nets:
        lines.append(f"SPECIALNETS {len(special_nets)} ;")
        for name, followpins, stripes, vias in special_nets:
            lines.append(f"- {name} ( * {name} )")
            wiring = [
                f"  + ROUTED met1 480 + SHAPE FOLLOWPIN ( 0 {i * 100} ) ( 5000 * )"
                if i == 0
                else f"    NEW met1 480 + SHAPE FOLLOWPIN ( 0 {i * 100} ) ( 5000 * )"
                for i in range(followpins)
            ]
            # `vias` of the `stripes` strap statements carry a via instance
            # (a single-point `SHAPE STRIPE` statement naming a via master,
            # exactly how `pdngen` writes a PDN via) -- so the parsed
            # `stripe_segments` is `stripes` and `vias` is `min(vias,
            # stripes)`, never double-counted.
            wiring += [
                (
                    f"    NEW met1 0 + SHAPE STRIPE ( {i * 100} 0 ) via_M1M4_PDN"
                    if i < vias
                    else "    NEW met4 1600 + SHAPE STRIPE "
                    f"( {i * 100} 0 ) ( {i * 100} 5000 )"
                )
                for i in range(stripes)
            ]
            if not wiring:
                wiring = ["  + USE POWER"]
            else:
                wiring.append("  + USE POWER")
            lines += wiring
            lines.append("  ;")
        lines.append("END SPECIALNETS")
    lines.append("END DESIGN")
    return "\n".join(lines) + "\n"


def _base_request(**overrides) -> dict:
    request = {
        "engine": "openroad",
        "netlist": "gcd_synth.v",
        "hdl_toplevel": "gcd",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "floorplan": {
            "method": "utilization",
            "utilization_pct": 38,
            "aspect_ratio": 1.0,
            "core_margin_um": 2.0,
            "site": "unithd",
        },
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "constraints": {"clock_port": "clk", "clock_period_ns": 1.1},
        "seed": 1,
        "target_stage": "route",
    }
    request.update(overrides)
    return request


def _make_pdk_install(
    root: Path,
    variant: str,
    *,
    cell_library: str = "sky130_fd_sc_hd",
    corner: str = "tt_025C_1v80",
    with_lib: bool = True,
    with_lef: bool = True,
    with_gds: bool = True,
    prefixed_operating_conditions: bool = False,
    tech_lef_corners: tuple[str, ...] = ("nom",),
    single_underscore_naming: bool = False,
    ihp_style_lef: bool = False,
    tech_lef_filename: str = "sg13g2_tech.lef",
) -> Path:
    """Fabricate a minimal open_pdks-layout variant with a standard-cell
    library's `lib/`/`techlef/`/`lef/`/`gds/` views -- enough for
    `run_place_and_route`'s own resolution, never real, engine-parseable
    file contents (the stubbed-OpenROAD tests never invoke a real
    `openroad`; the GDS merge is separately stubbed in those tests).

    ``prefixed_operating_conditions=True`` writes the `.lib` file's
    `default_operating_conditions` attribute as `f"{cell_library}__{corner}"`
    instead of the bare ``corner`` -- gf180mcu_fd_sc_mcu9t5v0's real shape
    (issue #820); the on-disk filename is unaffected.

    ``tech_lef_corners`` (issue #1100) -- which ``__<corner>.tlef`` files to
    stage under `techlef/`; the default ``("nom",)`` matches every existing
    caller's prior fixture shape (a `"nom"`-only install) byte-for-byte.

    ``single_underscore_naming=True`` fabricates IHP-Open-PDK's
    `sg13g2_stdcell` `lib/` naming instead (issue #1790, verified live
    against a real fetched v0.3.0 install): both the on-disk filename
    (`f"{cell_library}_{corner}.lib"`, a single underscore) and the
    `default_operating_conditions` attribute (`f"{cell_library}_{corner}"`,
    the full stem) use a single underscore. Mutually exclusive with
    ``prefixed_operating_conditions``.

    ``ihp_style_lef=True`` fabricates IHP's tech-LEF layout instead of
    `techlef/`: no `techlef/` subdirectory at all, and a single,
    corner-invariant tech LEF (``tech_lef_filename``, default
    `sg13g2_tech.lef` -- deliberately **not** named after
    ``cell_library``, matching IHP's real shape where the tech LEF is named
    after the *process*) staged directly under `lef/` alongside the merged
    cell LEF. ``tech_lef_corners`` is ignored in this mode (IHP ships one
    tech LEF for the whole PDK, not one per parasitic-extraction corner)."""
    variant_dir = root / variant
    (variant_dir / "libs.tech").mkdir(parents=True, exist_ok=True)
    lib_dir = variant_dir / "libs.ref" / cell_library

    if with_lib:
        lib_views_dir = lib_dir / "lib"
        lib_views_dir.mkdir(parents=True, exist_ok=True)
        separator = "_" if single_underscore_naming else "__"
        if single_underscore_naming:
            operating_conditions = f"{cell_library}_{corner}"
        elif prefixed_operating_conditions:
            operating_conditions = f"{cell_library}__{corner}"
        else:
            operating_conditions = corner
        content = (
            f'    default_operating_conditions : "{operating_conditions}";\n'
            "    nom_process : 1.0;\n"
            "    nom_temperature : 25.0;\n"
            "    nom_voltage : 1.8;\n"
        )
        (lib_views_dir / f"{cell_library}{separator}{corner}.lib").write_text(
            content, encoding="utf-8"
        )

    if with_lef:
        lef_dir = lib_dir / "lef"
        lef_dir.mkdir(parents=True, exist_ok=True)
        (lef_dir / f"{cell_library}.lef").write_text("# merged cell lef\n")
        if ihp_style_lef:
            (lef_dir / tech_lef_filename).write_text("# tech lef\n")
        else:
            techlef_dir = lib_dir / "techlef"
            techlef_dir.mkdir(parents=True, exist_ok=True)
            for tech_lef_corner in tech_lef_corners:
                (techlef_dir / f"{cell_library}__{tech_lef_corner}.tlef").write_text(
                    "# tech lef\n"
                )

    if with_gds:
        gds_dir = lib_dir / "gds"
        gds_dir.mkdir(parents=True, exist_ok=True)
        (gds_dir / f"{cell_library}.gds").write_text("# fake gds\n")

    lib_dir.mkdir(parents=True, exist_ok=True)
    return variant_dir


def _setup_success_env(
    tmp_path, monkeypatch, *, install_kwargs: dict | None = None, **request_overrides
) -> str:
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A", **(install_kwargs or {}))
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    return _write_request(tmp_path / "request.json", _base_request(**request_overrides))


# --------------------------------------------------------------------------- #
# `load_request`
# --------------------------------------------------------------------------- #


def test_load_request_missing_file(tmp_path):
    with pytest.raises(PlaceAndRouteError, match="file not found"):
        load_request(str(tmp_path / "nope.json"))


def test_load_request_directory(tmp_path):
    with pytest.raises(PlaceAndRouteError, match="not a file"):
        load_request(str(tmp_path))


def test_load_request_invalid_json(tmp_path):
    path = _write(tmp_path / "request.json", "{not json")
    with pytest.raises(PlaceAndRouteError, match="not valid JSON"):
        load_request(path)


def test_load_request_not_an_object(tmp_path):
    path = _write(tmp_path / "request.json", "[1, 2, 3]")
    with pytest.raises(PlaceAndRouteError, match="must contain a JSON object"):
        load_request(path)


@pytest.mark.parametrize(
    "field", ["netlist", "hdl_toplevel", "pdk", "floorplan", "seed"]
)
def test_load_request_missing_required_field(tmp_path, field):
    request = _base_request()
    del request[field]
    path = _write_request(tmp_path / "request.json", request)
    with pytest.raises(PlaceAndRouteError, match=f"missing required field: {field}"):
        load_request(path)


@pytest.mark.parametrize("key", ["bogus_field", "post_route_spf", "output_dir"])
def test_load_request_rejects_unknown_top_level_key(tmp_path, key):
    path = _write_request(tmp_path / "request.json", _base_request(**{key: 1}))
    with pytest.raises(PlaceAndRouteError, match=rf"unknown field '{key}'") as exc:
        load_request(path)
    assert "request.json" in str(exc.value)


def test_load_request_accepts_comment_and_every_allowed_key(tmp_path):
    from klayout_tools.place_and_route import _ALLOWED_REQUEST_KEYS

    assert len(_ALLOWED_REQUEST_KEYS) == 28
    request = _base_request(_comment="note", schema="klt.place_and_route.request/1")
    for key in _ALLOWED_REQUEST_KEYS:
        request.setdefault(key, {} if key in ("backend", "batch", "outputs") else 1)
    path = _write_request(tmp_path / "request.json", request)
    assert load_request(path)["_comment"] == "note"


def test_cli_unknown_key_exits_one_and_writes_nothing(tmp_path, capsys):

    path = _write_request(tmp_path / "request.json", _base_request(bogus_field=1))
    report = _write(tmp_path / "report.json", "{}")
    for extra in ([], ["--check", report]):
        assert main(["place-and-route", path, "--format", "json", *extra]) == 1
        assert "bogus_field" in capsys.readouterr().err
    assert not (tmp_path / ".klt").exists()


# --------------------------------------------------------------------------- #
# `run_place_and_route` request validation (no PDK/OpenROAD involved)
# --------------------------------------------------------------------------- #


def test_run_unsupported_engine(tmp_path):
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json", _base_request(engine="siemens-tool")
    )
    with pytest.raises(PlaceAndRouteError, match="unsupported engine 'siemens-tool'"):
        run_place_and_route(request_path)


def test_run_netlist_not_found(tmp_path):
    request_path = _write_request(
        tmp_path / "request.json", _base_request(netlist="nope.v")
    )
    with pytest.raises(PlaceAndRouteError, match="netlist not found: nope.v"):
        run_place_and_route(request_path)


def test_run_hdl_toplevel_must_be_nonempty_string(tmp_path):
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json", _base_request(hdl_toplevel="")
    )
    with pytest.raises(PlaceAndRouteError, match="hdl_toplevel must be"):
        run_place_and_route(request_path)


def test_run_cell_library_required(tmp_path):
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(pdk={"corner": "tt_025C_1v80"}),
    )
    with pytest.raises(PlaceAndRouteError, match="pdk.cell_library is required"):
        run_place_and_route(request_path)


def test_run_interconnect_corner_invalid_rejected(tmp_path):
    """Issue #1100: an out-of-enum `request.pdk.interconnect_corner` raises
    `PlaceAndRouteError` -- never a silent fallback or a traceback -- caught
    by the plain enum-check alongside the existing `pdk.corner` validation,
    before any PDK resolution is attempted."""
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(
            pdk={
                "cell_library": "sky130_fd_sc_hd",
                "corner": "tt_025C_1v80",
                "interconnect_corner": "typ",
            }
        ),
    )
    with pytest.raises(
        PlaceAndRouteError, match="pdk.interconnect_corner must be one of"
    ):
        run_place_and_route(request_path)


def test_run_seed_must_be_integer(tmp_path):
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(tmp_path / "request.json", _base_request(seed="1"))
    with pytest.raises(PlaceAndRouteError, match="seed must be an integer"):
        run_place_and_route(request_path)


def test_run_target_stage_must_be_valid(tmp_path):
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json", _base_request(target_stage="cts_and_beyond")
    )
    with pytest.raises(PlaceAndRouteError, match="target_stage must be one of"):
        run_place_and_route(request_path)


# --------------------------------------------------------------------------- #
# Floorplan method validation -- the "reject more than one method" rule,
# mirroring OpenROAD-flow-scripts' own `methods_defined > 1` check.
# --------------------------------------------------------------------------- #


def test_run_floorplan_method_required(tmp_path):
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json", _base_request(floorplan={"utilization_pct": 38})
    )
    with pytest.raises(PlaceAndRouteError, match="floorplan.method must be one of"):
        run_place_and_route(request_path)


def test_run_floorplan_more_than_one_method_rejected(tmp_path):
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(
            floorplan={
                "method": "utilization",
                "utilization_pct": 38,
                "site": "unithd",
                # Stray field from the "def" method alongside "utilization"'s
                # own fields -- this is the rejection this test targets.
                "def_path": "existing.def",
            }
        ),
    )
    with pytest.raises(PlaceAndRouteError, match="more than one floorplan method"):
        run_place_and_route(request_path)


def test_run_floorplan_utilization_requires_utilization_pct(tmp_path):
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(floorplan={"method": "utilization", "site": "unithd"}),
    )
    with pytest.raises(PlaceAndRouteError, match="requires: utilization_pct"):
        run_place_and_route(request_path)


def test_run_floorplan_utilization_requires_site(tmp_path):
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(floorplan={"method": "utilization", "utilization_pct": 38}),
    )
    with pytest.raises(PlaceAndRouteError, match="floorplan.site is required"):
        run_place_and_route(request_path)


def test_run_floorplan_utilization_requires_core_margin(tmp_path):
    """Issue #4191: OpenROAD needs `-core_space` (IFP-0034) for `-utilization`,
    so reject before any engine run, naming the field."""
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(
            floorplan={
                "method": "utilization",
                "utilization_pct": 38,
                "site": "unithd",
            }
        ),
    )
    with pytest.raises(
        PlaceAndRouteError, match="floorplan.core_margin_um is required"
    ):
        run_place_and_route(request_path)


def test_run_floorplan_explicit_requires_die_and_core_area(tmp_path):
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(floorplan={"method": "explicit", "site": "unithd"}),
    )
    with pytest.raises(PlaceAndRouteError, match="requires: die_area_um, core_area_um"):
        run_place_and_route(request_path)


def test_run_floorplan_explicit_area_must_be_4_numbers(tmp_path):
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(
            floorplan={
                "method": "explicit",
                "site": "unithd",
                "die_area_um": [0, 0, 92.13],
                "core_area_um": [2.3, 2.72, 89.7, 89.76],
            }
        ),
    )
    with pytest.raises(PlaceAndRouteError, match="die_area_um must be an array"):
        run_place_and_route(request_path)


def test_run_floorplan_def_method_requires_def_path(tmp_path):
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json", _base_request(floorplan={"method": "def"})
    )
    with pytest.raises(PlaceAndRouteError, match="requires: def_path"):
        run_place_and_route(request_path)


# --------------------------------------------------------------------------- #
# constraints / io / stage-dependent requirements
# --------------------------------------------------------------------------- #


def test_run_constraints_clock_port_and_period_required_together(tmp_path):
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(constraints={"clock_port": "clk"}),
    )
    with pytest.raises(PlaceAndRouteError, match="clock_period_ns must be"):
        run_place_and_route(request_path)


# Issue #1709: `request.constraints.max_transition_ns`/`.max_capacitance_pf`/
# `.max_fanout` -- each independently optional, validated as a positive
# number when given (mirroring `clock_period_ns`'s own validation), and
# never required for `clock_port`/`clock_period_ns` to also be present.
@pytest.mark.parametrize(
    "field", ["max_transition_ns", "max_capacitance_pf", "max_fanout"]
)
@pytest.mark.parametrize("bad_value", [-1.0, 0, "fast", True, None])
def test_run_constraints_design_rule_fields_reject_non_positive(
    tmp_path, field, bad_value
):
    if bad_value is None:
        # `None` means "omitted" for every other field in this request --
        # not a rejection case for *this* field, so skip it here (covered by
        # the "none set" Tcl-generation test instead).
        pytest.skip("None means omitted, not a validation failure")
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(
            constraints={"clock_port": "clk", "clock_period_ns": 1.1, field: bad_value}
        ),
    )
    with pytest.raises(PlaceAndRouteError, match=f"{field} must be a positive number"):
        run_place_and_route(request_path)


def test_run_constraints_design_rule_field_valid_without_clock(tmp_path, monkeypatch):
    """The three design-rule-constraint fields are independently optional
    regardless of clock presence (issue #1709 acceptance criteria) -- a
    caller may set `max_fanout` alone, at `target_stage: "floorplan"` even,
    with no `clock_port`/`clock_period_ns` given at all."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        constraints={"max_fanout": 4},
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"


def test_run_target_stage_place_requires_io(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="place",
        io=None,
    )
    with pytest.raises(PlaceAndRouteError, match="io.layer_h/layer_v are required"):
        run_place_and_route(request_path)


def test_run_io_layer_below_signal_routing_range_rejected(tmp_path, monkeypatch):
    """Issue #2473: `io.layer_v: "li1"` is a real sky130 routing layer, but
    it sits *below* this library's own signal-routing range (`met1-met5`),
    so the router never draws signal conductor on it. OpenROAD still places
    the pins -- writing each DEF `PINS` port rectangle to li1's LEF
    PIN/LEFPIN purpose (GDS 67/16), with the actual route reaching the cell
    pin from above through `mcon` -- producing a DRC-clean GDS whose
    top-level pins do not electrically exist in `klt extract`'s output.
    Rejected at request time, before two minutes of routing."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        io={"layer_h": "met1", "layer_v": "li1"},
    )
    with pytest.raises(
        PlaceAndRouteError,
        match=r"request\.io\.layer_v 'li1' is outside the signal routing range",
    ):
        run_place_and_route(request_path)


def test_run_io_layer_rejection_names_the_usable_layers(tmp_path, monkeypatch):
    """The rejection is actionable: it names the concrete layer set
    `set_routing_layers -signal` opens for this library, not just the range
    string (issue #2473)."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        io={"layer_h": "li1", "layer_v": "met2"},
    )
    with pytest.raises(PlaceAndRouteError) as excinfo:
        run_place_and_route(request_path)

    message = str(excinfo.value)
    assert "request.io.layer_h 'li1'" in message
    assert "met1, met2, met3, met4, met5" in message


def test_run_io_layer_unknown_name_is_left_to_the_engine(tmp_path, monkeypatch):
    """Deliberately narrow (issue #2473): only a layer this library's own
    routing stack declares but its *signal* range excludes is rejected here.
    A name the stack does not know at all is not this validator's business
    -- it reaches OpenROAD, whose own error is already loud -- so the guard
    can never reject a request on a guess about an unmodelled layer."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        io={"layer_h": "met3", "layer_v": "not_a_real_layer"},
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"


def test_signal_routing_layers_covers_every_supported_library():
    """The two reference tables must agree: every `_ROUTING_LAYER_RANGE`
    entry's endpoints have to exist, in order, in that library's own
    `_ROUTING_LAYER_STACK` -- otherwise `_signal_routing_layers` silently
    returns `None` and issue #2473's guard quietly stops guarding."""
    for cell_library, layer_range in place_and_route._ROUTING_LAYER_RANGE.items():
        routable = place_and_route._signal_routing_layers(cell_library)
        assert routable is not None, cell_library
        low, _, high = layer_range.partition("-")
        assert (routable[0], routable[-1]) == (low, high)
        stack = place_and_route._ROUTING_LAYER_STACK[cell_library]
        # Every library reserves its bottom layer for pin access (#2473).
        assert set(routable).issubset(stack)
        assert stack[0] not in routable


def test_run_target_stage_floorplan_does_not_require_clock(tmp_path, monkeypatch):
    """A `target_stage: "floorplan"` request needs no clock/io -- those are
    only meaningful from the "place" stage onward."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        constraints=None,
        io=None,
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    report = run_place_and_route(request_path)

    assert report["stage_reached"] == "floorplan"


# --------------------------------------------------------------------------- #
# PDK / LEF / liberty resolution failures
# --------------------------------------------------------------------------- #


def test_run_no_pdk_installed(tmp_path, monkeypatch):
    _isolate_pdk(monkeypatch, tmp_path)
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(tmp_path / "request.json", _base_request())
    with pytest.raises(PlaceAndRouteError, match="no supported-layout PDK install"):
        run_place_and_route(request_path)


def test_run_liberty_not_found(tmp_path, monkeypatch):
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A", with_lib=False)
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(tmp_path / "request.json", _base_request())
    with pytest.raises(PlaceAndRouteError, match="liberty not found for deck"):
        run_place_and_route(request_path)


def test_resolve_liberty_nominal_corner_default_gf180mcu_shape(tmp_path, monkeypatch):
    """gf180mcu_fd_sc_mcu9t5v0's `.lib` files write their own
    `<cell_library>__` prefix into `default_operating_conditions`, unlike
    sky130's bare attribute. Omitting `pdk.corner` (``requested_corner=None``)
    must still resolve to the correctly-named on-disk liberty file -- not a
    doubled-prefix path that does not exist (issue #820)."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(
        install_root,
        "gf180mcuD",
        cell_library="gf180mcu_fd_sc_mcu9t5v0",
        corner="tt_025C_1v80",
        prefixed_operating_conditions=True,
    )
    monkeypatch.setenv("PDK_ROOT", str(install_root))

    liberty_path, corner, info = place_and_route._resolve_liberty(
        "gf180mcu_fd_sc_mcu9t5v0", None
    )
    assert corner == "tt_025C_1v80"
    assert liberty_path.endswith("gf180mcu_fd_sc_mcu9t5v0__tt_025C_1v80.lib")
    assert info["variant"] == "gf180mcuD"


def test_resolve_liberty_nominal_corner_default_ihp_stdcell_shape(
    tmp_path, monkeypatch
):
    """IHP-Open-PDK's `sg13g2_stdcell` names its liberty views with a single
    underscore before the corner tag (`sg13g2_stdcell_typ_1p20V_25C.lib`),
    not open_pdks' double-underscore convention. Omitting `pdk.corner`
    (``requested_corner=None``) must still resolve to the correctly-named
    on-disk liberty file -- not a doubled-prefix path
    (`sg13g2_stdcell_sg13g2_stdcell_typ_1p20V_25C.lib`) or a `None` corner
    (issue #1790, verified live against a real fetched IHP-Open-PDK v0.3.0
    install)."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(
        install_root,
        "ihp-sg13g2",
        cell_library="sg13g2_stdcell",
        corner="typ_1p20V_25C",
        single_underscore_naming=True,
        ihp_style_lef=True,
    )
    monkeypatch.setenv("PDK_ROOT", str(install_root))

    liberty_path, corner, info = place_and_route._resolve_liberty(
        "sg13g2_stdcell", None
    )
    assert corner == "typ_1p20V_25C"
    assert liberty_path.endswith("sg13g2_stdcell_typ_1p20V_25C.lib")
    assert info["variant"] == "ihp-sg13g2"


def test_resolve_lef_ihp_stdcell_shape(tmp_path, monkeypatch):
    """`_resolve_lef` resolves IHP's corner-invariant tech LEF -- staged
    directly under `lef/` with no `techlef/` subdirectory and a filename
    that does not share `cell_library`'s name -- alongside the merged cell
    LEF (issue #1790)."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(
        install_root,
        "ihp-sg13g2",
        cell_library="sg13g2_stdcell",
        corner="typ_1p20V_25C",
        single_underscore_naming=True,
        ihp_style_lef=True,
    )
    monkeypatch.setenv("PDK_ROOT", str(install_root))

    _, _, pdk_info = place_and_route._resolve_liberty("sg13g2_stdcell", None)
    tech_lef, cell_lef = place_and_route._resolve_lef("sg13g2_stdcell", pdk_info)

    assert tech_lef.endswith("sg13g2_tech.lef")
    assert cell_lef.endswith("sg13g2_stdcell.lef")


def test_run_lef_not_found(tmp_path, monkeypatch):
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A", with_lef=False)
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(tmp_path / "request.json", _base_request())
    with pytest.raises(PlaceAndRouteError, match="LEF not found for deck"):
        run_place_and_route(request_path)


def test_run_unknown_cell_library_rejects_cts_stage(tmp_path, monkeypatch):
    """A `cell_library` with liberty/LEF assets but no
    `_CTS_BUFFER_CELLS` entry still fails with the existing clear error once
    a run reaches the `cts` stage -- never a silent guess (issue #629)."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "acmeA", cell_library="acme_fd_sc_hd")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(
            pdk={"cell_library": "acme_fd_sc_hd", "corner": "tt_025C_1v80"},
            target_stage="cts",
        ),
    )
    with pytest.raises(
        PlaceAndRouteError,
        match=(
            "no clock-tree buffer cell known for standard-cell library 'acme_fd_sc_hd'"
        ),
    ):
        run_place_and_route(request_path)


def test_run_unknown_cell_library_rejects_route_stage(tmp_path, monkeypatch):
    """Same as above, one stage further -- a `cell_library` with a known CTS
    buffer but no `_ROUTING_LAYER_RANGE` entry still fails clearly when a run
    reaches `route` (issue #629). The CTS table is patched with a fake entry
    so the earlier `cts`-stage check does not mask the routing-layer check
    this test targets."""
    _isolate_pdk(monkeypatch, tmp_path)
    monkeypatch.setitem(
        place_and_route._CTS_BUFFER_CELLS, "acme_fd_sc_hd", "acme_fd_sc_hd__buf_4"
    )
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "acmeA", cell_library="acme_fd_sc_hd")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(pdk={"cell_library": "acme_fd_sc_hd", "corner": "tt_025C_1v80"}),
    )
    with pytest.raises(
        PlaceAndRouteError,
        match="no routing-layer range known for standard-cell library 'acme_fd_sc_hd'",
    ):
        run_place_and_route(request_path)


def test_run_unknown_cell_library_rejects_route_stage_missing_antenna_diode_cell(
    tmp_path, monkeypatch
):
    """Same as above, one check further -- a `cell_library` with a known CTS
    buffer and routing-layer range but no `_ANTENNA_DIODE_CELLS` entry still
    fails clearly when a run reaches `route` (issue #759), never a silent
    guess. Both earlier tables are patched with fake entries so their own
    checks do not mask the antenna-diode check this test targets."""
    _isolate_pdk(monkeypatch, tmp_path)
    monkeypatch.setitem(
        place_and_route._CTS_BUFFER_CELLS, "acme_fd_sc_hd", "acme_fd_sc_hd__buf_4"
    )
    monkeypatch.setitem(
        place_and_route._ROUTING_LAYER_RANGE, "acme_fd_sc_hd", "met1-met5"
    )
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "acmeA", cell_library="acme_fd_sc_hd")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(pdk={"cell_library": "acme_fd_sc_hd", "corner": "tt_025C_1v80"}),
    )
    with pytest.raises(
        PlaceAndRouteError,
        match="no antenna-diode cell known for standard-cell library 'acme_fd_sc_hd'",
    ):
        run_place_and_route(request_path)


def test_run_power_requested_for_unknown_cell_library_rejects_at_floorplan(
    tmp_path, monkeypatch
):
    """`request.power` on a `cell_library` with no `_POWER_PIN_PATTERNS`
    entry fails clearly -- and, unlike the CTS/routing-layer/antenna-diode
    checks above, unconditionally (issue #1091's own PDN Tcl always runs at
    the end of the `"floorplan"` stage, the first stage every run reaches),
    never a silent guess."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "acmeA", cell_library="acme_fd_sc_hd")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(
            pdk={"cell_library": "acme_fd_sc_hd", "corner": "tt_025C_1v80"},
            target_stage="floorplan",
            constraints=None,
            io=None,
            power={"straps": _BASE_STRAPS},
        ),
    )
    with pytest.raises(
        PlaceAndRouteError,
        match="no power pin-pattern table known for standard-cell library "
        "'acme_fd_sc_hd'",
    ):
        run_place_and_route(request_path)


def test_run_power_requested_at_route_stage_for_unknown_filler_cell_library(
    tmp_path, monkeypatch
):
    """A `cell_library` with power pin-pattern and tapcell entries but no
    `_FILLER_CELLS` entry still fails clearly once a `request.power` run
    reaches the `"route"` stage (never a silent guess) -- `target_stage:
    "place"` on the same fake library is unaffected, since
    `filler_placement` is a `"route"`-stage-only call."""
    _isolate_pdk(monkeypatch, tmp_path)
    monkeypatch.setitem(
        place_and_route._CTS_BUFFER_CELLS, "acme_fd_sc_hd", "acme_fd_sc_hd__buf_4"
    )
    monkeypatch.setitem(
        place_and_route._ROUTING_LAYER_RANGE, "acme_fd_sc_hd", "met1-met5"
    )
    monkeypatch.setitem(
        place_and_route._ANTENNA_DIODE_CELLS,
        "acme_fd_sc_hd",
        ("acme_fd_sc_hd__diode_1", "DIODE"),
    )
    monkeypatch.setitem(
        place_and_route._POWER_PIN_PATTERNS,
        "acme_fd_sc_hd",
        place_and_route._POWER_PIN_PATTERNS["sky130_fd_sc_hd"],
    )
    monkeypatch.setitem(
        place_and_route._TAPCELL_CELLS,
        "acme_fd_sc_hd",
        ("acme_fd_sc_hd__tap_1", None, 14),
    )
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "acmeA", cell_library="acme_fd_sc_hd")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(
            pdk={"cell_library": "acme_fd_sc_hd", "corner": "tt_025C_1v80"},
            power={"straps": _BASE_STRAPS},
        ),
    )
    with pytest.raises(
        PlaceAndRouteError,
        match="no filler-cell masters known for standard-cell library 'acme_fd_sc_hd'",
    ):
        run_place_and_route(request_path)


# --------------------------------------------------------------------------- #
# `request.macros` validation (issue #438, Epic #393 Phase 2 Capability A)
# --------------------------------------------------------------------------- #


def _write_macro_lef(path: Path, macro_name: str = "analog_block") -> None:
    path.write_text(
        "VERSION 5.7 ;\n"
        f"MACRO {macro_name}\n"
        "  CLASS BLOCK ;\n"
        "  SIZE 5.0 BY 5.0 ;\n"
        "  PIN VOUT\n"
        "    DIRECTION OUTPUT ;\n"
        "    USE ANALOG ;\n"
        "  END VOUT\n"
        f"END {macro_name}\n"
        "END LIBRARY\n",
        encoding="utf-8",
    )


def test_macros_field_absent_validates_to_empty_list(tmp_path):
    assert place_and_route._validate_macros(None, str(tmp_path)) == []


def test_macros_field_must_be_a_list(tmp_path):
    with pytest.raises(PlaceAndRouteError, match="request.macros must be a list"):
        place_and_route._validate_macros({"not": "a list"}, str(tmp_path))


def test_macro_entry_must_be_an_object(tmp_path):
    with pytest.raises(
        PlaceAndRouteError, match=r"request\.macros\[0\] must be an object"
    ):
        place_and_route._validate_macros(["not an object"], str(tmp_path))


def test_macro_instance_required(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    with pytest.raises(PlaceAndRouteError, match="instance is required"):
        place_and_route._validate_macros(
            [{"lef": "m.lef", "x_um": 1, "y_um": 1}], str(tmp_path)
        )


def test_macro_lef_must_exist(tmp_path):
    with pytest.raises(PlaceAndRouteError, match="lef not found"):
        place_and_route._validate_macros(
            [{"instance": "u1", "lef": "missing.lef", "x_um": 1, "y_um": 1}],
            str(tmp_path),
        )


def test_macro_lef_must_declare_exactly_one_macro(tmp_path):
    (tmp_path / "empty.lef").write_text(
        "VERSION 5.7 ;\nEND LIBRARY\n", encoding="utf-8"
    )
    with pytest.raises(PlaceAndRouteError, match="must declare exactly one MACRO"):
        place_and_route._validate_macros(
            [{"instance": "u1", "lef": "empty.lef", "x_um": 1, "y_um": 1}],
            str(tmp_path),
        )


def test_macro_x_y_um_required_numbers(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    with pytest.raises(PlaceAndRouteError, match=r"x_um is required"):
        place_and_route._validate_macros(
            [{"instance": "u1", "lef": "m.lef", "y_um": 1}], str(tmp_path)
        )


def test_macro_orientation_must_be_valid(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    with pytest.raises(PlaceAndRouteError, match="orientation must be one of"):
        place_and_route._validate_macros(
            [
                {
                    "instance": "u1",
                    "lef": "m.lef",
                    "x_um": 1,
                    "y_um": 1,
                    "orientation": "SIDEWAYS",
                }
            ],
            str(tmp_path),
        )


def test_macro_orientation_defaults_to_r0(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    macros = place_and_route._validate_macros(
        [{"instance": "u1", "lef": "m.lef", "x_um": 1, "y_um": 2}], str(tmp_path)
    )
    assert macros[0]["orientation"] == "R0"
    assert macros[0]["cell_name"] == "analog_block"


def test_macro_gds_must_exist_when_given(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    with pytest.raises(PlaceAndRouteError, match="gds not found"):
        place_and_route._validate_macros(
            [
                {
                    "instance": "u1",
                    "lef": "m.lef",
                    "x_um": 1,
                    "y_um": 1,
                    "gds": "missing.gds",
                }
            ],
            str(tmp_path),
        )


def test_duplicate_macro_instance_names_rejected(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    with pytest.raises(PlaceAndRouteError, match="instance values must be unique"):
        place_and_route._validate_macros(
            [
                {"instance": "u1", "lef": "m.lef", "x_um": 1, "y_um": 1},
                {"instance": "u1", "lef": "m.lef", "x_um": 2, "y_um": 2},
            ],
            str(tmp_path),
        )


# --------------------------------------------------------------------------- #
# `request.power` validation (issue #1091) -- see `_validate_power`.
# --------------------------------------------------------------------------- #

_BASE_STRAPS = [
    {"layer": "met1", "width_um": 0.48, "pitch_um": 5.44, "followpins": True},
    {"layer": "met4", "width_um": 1.6, "pitch_um": 27.14, "offset_um": 13.57},
    {"layer": "met5", "width_um": 1.6, "pitch_um": 27.2, "offset_um": 13.6},
]


def test_power_field_absent_validates_to_none():
    assert place_and_route._validate_power(None) is None


def test_power_must_be_an_object():
    with pytest.raises(PlaceAndRouteError, match="request.power must be a JSON object"):
        place_and_route._validate_power("not an object")


def test_power_straps_required():
    with pytest.raises(PlaceAndRouteError, match="request.power.straps is required"):
        place_and_route._validate_power({})


def test_power_straps_must_be_a_non_empty_list():
    with pytest.raises(PlaceAndRouteError, match="request.power.straps is required"):
        place_and_route._validate_power({"straps": []})


def test_power_strap_entry_must_be_an_object():
    with pytest.raises(
        PlaceAndRouteError, match=r"request\.power\.straps\[0\] must be an object"
    ):
        place_and_route._validate_power({"straps": ["not an object"]})


def test_power_strap_layer_required():
    with pytest.raises(PlaceAndRouteError, match="layer is required"):
        place_and_route._validate_power(
            {"straps": [{"width_um": 1.0, "pitch_um": 5.0}]}
        )


@pytest.mark.parametrize("value", [0, -1.0, "1.0", None, True])
def test_power_strap_width_um_must_be_a_positive_number(value):
    with pytest.raises(PlaceAndRouteError, match="width_um is required"):
        place_and_route._validate_power(
            {"straps": [{"layer": "met1", "width_um": value, "pitch_um": 5.0}]}
        )


@pytest.mark.parametrize("value", [0, -1.0, "5.0", None, True])
def test_power_strap_pitch_um_must_be_a_positive_number(value):
    with pytest.raises(PlaceAndRouteError, match="pitch_um is required"):
        place_and_route._validate_power(
            {"straps": [{"layer": "met1", "width_um": 1.0, "pitch_um": value}]}
        )


def test_power_strap_offset_um_must_be_a_number_when_given():
    with pytest.raises(PlaceAndRouteError, match="offset_um must be a number"):
        place_and_route._validate_power(
            {
                "straps": [
                    {
                        "layer": "met1",
                        "width_um": 1.0,
                        "pitch_um": 5.0,
                        "offset_um": "0",
                    }
                ]
            }
        )


def test_power_strap_followpins_must_be_a_boolean_when_given():
    with pytest.raises(PlaceAndRouteError, match="followpins must be a boolean"):
        place_and_route._validate_power(
            {
                "straps": [
                    {
                        "layer": "met1",
                        "width_um": 1.0,
                        "pitch_um": 5.0,
                        "followpins": "yes",
                    }
                ]
            }
        )


# --------------------------------------------------------------------------- #
# `request.power.straps[].extend_to_boundary` validation (issue #9946).
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", ["yes", "true", 1, 0, None, [True]])
def test_power_strap_extend_to_boundary_must_be_a_boolean_when_given(value):
    """Issue #9946: the opt-in is a JSON boolean only -- a truthy string or an
    integer must be refused by the indexed field name, never coerced."""
    with pytest.raises(
        PlaceAndRouteError,
        match=r"request\.power\.straps\[1\]\.extend_to_boundary must be a boolean",
    ):
        place_and_route._validate_power(
            {
                "straps": [
                    _BASE_STRAPS[0],
                    {**_BASE_STRAPS[1], "extend_to_boundary": value},
                ]
            }
        )


def test_power_strap_extend_to_boundary_omitted_defaults_to_false():
    validated = place_and_route._validate_power({"straps": _BASE_STRAPS})
    assert [strap["extend_to_boundary"] for strap in validated["straps"]] == [
        False,
        False,
        False,
    ]


def test_power_strap_extend_to_boundary_true_is_preserved_per_strap():
    """The flag is per strap: only the two entries that asked for it carry
    it, and the followpin rail left alone stays `False`."""
    straps = [dict(strap) for strap in _BASE_STRAPS]
    straps[1]["extend_to_boundary"] = True
    straps[2]["extend_to_boundary"] = True
    validated = place_and_route._validate_power({"straps": straps})
    assert [strap["extend_to_boundary"] for strap in validated["straps"]] == [
        False,
        True,
        True,
    ]


def test_power_net_and_ground_net_must_differ():
    with pytest.raises(PlaceAndRouteError, match="must differ"):
        place_and_route._validate_power(
            {
                "power_net": "VDD",
                "ground_net": "VDD",
                "straps": _BASE_STRAPS,
            }
        )


@pytest.mark.parametrize("field", ["power_net", "ground_net"])
def test_power_net_fields_must_be_non_empty_strings_when_given(field):
    with pytest.raises(PlaceAndRouteError, match=f"{field} must be a non-empty string"):
        place_and_route._validate_power({field: "", "straps": _BASE_STRAPS})


def test_power_net_fields_default_to_vdd_vss():
    validated = place_and_route._validate_power({"straps": _BASE_STRAPS})
    assert validated["power_net"] == "VDD"
    assert validated["ground_net"] == "VSS"


def test_power_tapcell_distance_defaults_to_none():
    validated = place_and_route._validate_power({"straps": _BASE_STRAPS})
    assert validated["tapcell_distance_um"] is None


def test_power_tapcell_distance_accepted():
    validated = place_and_route._validate_power(
        {"straps": _BASE_STRAPS, "tapcell": {"distance_um": 50}}
    )
    assert validated["tapcell_distance_um"] == 50


@pytest.mark.parametrize(
    "tapcell",
    [
        {"distance_um": 0},
        {"distance_um": -5},
        {"distance_um": True},
        {"distance_um": "50"},
        {"distance_um": float("nan")},
        {"distance_um": float("inf")},
        {},
        {"distance_um": 50, "halo": 1},
        "50",
    ],
)
def test_power_tapcell_rejects_invalid(tapcell):
    with pytest.raises(PlaceAndRouteError, match=r"request\.power\.tapcell"):
        place_and_route._validate_power({"straps": _BASE_STRAPS, "tapcell": tapcell})


def test_power_tapcell_override_rejected_without_tapcell_library():
    with pytest.raises(PlaceAndRouteError, match="no tap/endcap"):
        place_and_route._validate_power(
            {"straps": _BASE_STRAPS, "tapcell": {"distance_um": 50}},
            "sg13g2_stdcell",
        )


def test_tapcell_lines_default_and_override():
    default = "tapcell -distance 14 -tapcell_master sky130_fd_sc_hd__tapvpwrvgnd_1"
    assert place_and_route._tapcell_lines("sky130_fd_sc_hd") == [default]
    assert place_and_route._tapcell_lines("sky130_fd_sc_hd", None) == [default]
    assert place_and_route._tapcell_lines("sky130_fd_sc_hd", 50) == [
        "tapcell -distance 50 -tapcell_master sky130_fd_sc_hd__tapvpwrvgnd_1"
    ]
    assert place_and_route._tapcell_lines("sky130_fd_sc_hd", 12.5)[0].startswith(
        "tapcell -distance 12.5 "
    )


def test_stubbed_route_tapcell_distance_override_in_tcl_and_report(
    tmp_path, monkeypatch
):
    """Issue #3051: `request.power.tapcell.distance_um` reaches the Tcl and
    the report's `power` block."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        power={"straps": _BASE_STRAPS, "tapcell": {"distance_um": 50}},
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["power"]["tapcell_distance_um"] == 50
    floorplan_script = os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        "pnr_gcd_floorplan.tcl",
    )
    lines = _script_lines(floorplan_script)
    assert (
        "tapcell -distance 50 -tapcell_master sky130_fd_sc_hd__tapvpwrvgnd_1" in lines
    )


def test_power_normalizes_strap_numbers_and_defaults():
    validated = place_and_route._validate_power(
        {"straps": [{"layer": "met1", "width_um": 1, "pitch_um": 5}]}
    )
    strap = validated["straps"][0]
    assert strap == {
        "layer": "met1",
        "width_um": 1.0,
        "pitch_um": 5.0,
        "offset_um": 0.0,
        "spacing_um": None,
        "followpins": False,
        "extend_to_boundary": False,
    }
    assert validated["connects"] == []


# --------------------------------------------------------------------------- #
# `request.power.straps[].spacing_um` validation (issue #1133).
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("value", [0, -1.0, "0.56", True])
def test_power_strap_spacing_um_must_be_a_positive_number_when_given(value):
    with pytest.raises(
        PlaceAndRouteError, match="spacing_um must be a positive number"
    ):
        place_and_route._validate_power(
            {
                "straps": [
                    {
                        "layer": "met1",
                        "width_um": 1.0,
                        "pitch_um": 5.0,
                        "spacing_um": value,
                    }
                ]
            }
        )


def test_power_strap_spacing_um_normalizes_when_given():
    validated = place_and_route._validate_power(
        {"straps": [{"layer": "met1", "width_um": 1, "pitch_um": 5, "spacing_um": 1}]}
    )
    assert validated["straps"][0]["spacing_um"] == 1.0


def test_power_strap_spacing_um_omitted_defaults_to_none():
    validated = place_and_route._validate_power(
        {"straps": [{"layer": "met1", "width_um": 1, "pitch_um": 5}]}
    )
    assert validated["straps"][0]["spacing_um"] is None


def test_power_strap_spacing_um_valid_with_only_one_strap():
    """issue #1133: `spacing_um` describes a stripe's own paired power/ground
    spacing on its own layer -- it does not require an adjacent strap, so a
    single-strap request with `spacing_um` set validates fine."""
    validated = place_and_route._validate_power(
        {"straps": [{"layer": "met1", "width_um": 1, "pitch_um": 5, "spacing_um": 0.5}]}
    )
    assert validated["straps"][0]["spacing_um"] == 0.5


# --------------------------------------------------------------------------- #
# `request.power.connects[]` validation (issue #1133).
# --------------------------------------------------------------------------- #


def test_power_connects_omitted_defaults_to_empty_list():
    validated = place_and_route._validate_power({"straps": _BASE_STRAPS})
    assert validated["connects"] == []


def test_power_connects_must_be_a_list():
    with pytest.raises(
        PlaceAndRouteError, match="request.power.connects must be a list"
    ):
        place_and_route._validate_power(
            {"straps": _BASE_STRAPS, "connects": "not a list"}
        )


def test_power_connects_entry_must_be_an_object():
    with pytest.raises(
        PlaceAndRouteError, match=r"request\.power\.connects\[0\] must be an object"
    ):
        place_and_route._validate_power(
            {"straps": _BASE_STRAPS, "connects": ["not an object"]}
        )


@pytest.mark.parametrize(
    "layers",
    [None, "met1", ["met1"], ["met1", "met4", "met5"], ["met1", ""], [1, "met4"]],
)
def test_power_connects_layers_must_be_a_2element_list_of_strings(layers):
    with pytest.raises(PlaceAndRouteError, match=r"connects\[0\]\.layers is required"):
        place_and_route._validate_power(
            {"straps": _BASE_STRAPS, "connects": [{"layers": layers}]}
        )


def test_power_connects_layers_must_match_a_consecutive_strap_pair():
    with pytest.raises(
        PlaceAndRouteError,
        match=r"does not match any consecutive pair in request\.power\.straps",
    ):
        place_and_route._validate_power(
            {"straps": _BASE_STRAPS, "connects": [{"layers": ["met1", "met5"]}]}
        )


def test_power_connects_rejects_duplicate_pair():
    with pytest.raises(PlaceAndRouteError, match="duplicates an earlier"):
        place_and_route._validate_power(
            {
                "straps": _BASE_STRAPS,
                "connects": [
                    {"layers": ["met1", "met4"]},
                    {"layers": ["met1", "met4"], "max_columns": 5},
                ],
            }
        )


@pytest.mark.parametrize("value", [0, -1, 1.5, "5", True])
def test_power_connects_max_columns_must_be_a_positive_integer_when_given(value):
    with pytest.raises(
        PlaceAndRouteError, match="max_columns must be a positive integer"
    ):
        place_and_route._validate_power(
            {
                "straps": _BASE_STRAPS,
                "connects": [{"layers": ["met1", "met4"], "max_columns": value}],
            }
        )


@pytest.mark.parametrize("value", [[], "met2", [1, "met3"], [""]])
def test_power_connects_ongrid_must_be_a_non_empty_list_of_strings_when_given(value):
    with pytest.raises(PlaceAndRouteError, match="ongrid must be a non-empty list"):
        place_and_route._validate_power(
            {
                "straps": _BASE_STRAPS,
                "connects": [{"layers": ["met1", "met4"], "ongrid": value}],
            }
        )


def test_power_connects_split_cuts_must_be_an_object_when_given():
    with pytest.raises(PlaceAndRouteError, match="split_cuts must be an object"):
        place_and_route._validate_power(
            {
                "straps": _BASE_STRAPS,
                "connects": [
                    {"layers": ["met1", "met4"], "split_cuts": "not an object"}
                ],
            }
        )


def test_power_connects_split_cuts_layer_required():
    with pytest.raises(PlaceAndRouteError, match="split_cuts.layer is required"):
        place_and_route._validate_power(
            {
                "straps": _BASE_STRAPS,
                "connects": [
                    {
                        "layers": ["met1", "met4"],
                        "split_cuts": {"width_um": 0.128},
                    }
                ],
            }
        )


@pytest.mark.parametrize("value", [0, -1.0, "0.128", None, True])
def test_power_connects_split_cuts_width_um_must_be_a_positive_number(value):
    with pytest.raises(PlaceAndRouteError, match="split_cuts.width_um is required"):
        place_and_route._validate_power(
            {
                "straps": _BASE_STRAPS,
                "connects": [
                    {
                        "layers": ["met1", "met4"],
                        "split_cuts": {"layer": "met3", "width_um": value},
                    }
                ],
            }
        )


def test_power_connects_normalizes_full_entry():
    validated = place_and_route._validate_power(
        {
            "straps": _BASE_STRAPS,
            "connects": [
                {
                    "layers": ["met1", "met4"],
                    "max_columns": 5,
                    "ongrid": ["met2", "met3", "met4"],
                    "split_cuts": {"layer": "met3", "width_um": 0.128},
                }
            ],
        }
    )
    assert validated["connects"] == [
        {
            "layers": ["met1", "met4"],
            "max_columns": 5,
            "ongrid": ["met2", "met3", "met4"],
            "split_cuts": {"layer": "met3", "width_um": 0.128},
        }
    ]


def test_power_connects_entry_omitting_all_tuning_normalizes_to_none_fields():
    validated = place_and_route._validate_power(
        {"straps": _BASE_STRAPS, "connects": [{"layers": ["met1", "met4"]}]}
    )
    assert validated["connects"] == [
        {
            "layers": ["met1", "met4"],
            "max_columns": None,
            "ongrid": None,
            "split_cuts": None,
        }
    ]


# --------------------------------------------------------------------------- #
# `request.power.preset` -- platform-default PDN recipes (issue #2123).
#
# Each preset is this repo's own transcription of a real ORFS PDN config, so
# the expectations below are spelled out literally from those files rather
# than read back out of `_PDN_PRESETS` (which would only assert the table
# equals itself). Sources, all `The-OpenROAD-Project/OpenROAD-flow-scripts`
# @ `95ebc50a258390f4c7896e5f04db743f62279c2d`:
#
#   gf180mcu_7t_6M -> flow/platforms/gf180/openROAD/pdn/
#                     pdn_grid_strategy_7t_6M.cfg
#   gf180mcu_9t_6M -> flow/platforms/gf180/openROAD/pdn/
#                     pdn_grid_strategy_9t_6M.cfg
#   sky130hd       -> flow/platforms/sky130hd/pdn.tcl
#
# `sg13g2` (issue #2447) is the exception: IHP-Open-PDK ships no ORFS
# platform, so that recipe is transcribed from IHP's own LibreLane config
# (`libs.tech/librelane/{,sg13g2_stdcell/}config.tcl` @ IHP-Open-PDK
# v0.3.0) instead -- and one of its numbers, the `Metal1` rail pitch, is
# not a transcription at all but this repo's own derivation (see
# `_EXPECTED_PRESET_STRAPS` below and the entry's own `source` string).
# --------------------------------------------------------------------------- #


#: The `standard cell grid` straps each named preset must resolve to, keyed
#: by preset name -- transcribed here a second time, straight from the cited
#: config, so a typo in `_PDN_PRESETS` fails rather than round-trips.
_EXPECTED_PRESET_STRAPS: dict[str, list[dict[str, object]]] = {
    # Issue #4494: ORFS `grid_strategy-M1-M2-M5-M6.tcl` M1/M2 rails verbatim;
    # M5/M6 deviate (M5 0.216 wide for the tech LEF's wide-V4 rule; pitches,
    # offsets and spacings on the deck's 24/32 nm edge grids).
    "asap7sc7p5t": [
        {
            "layer": "M1",
            "width_um": 0.018,
            "pitch_um": 0.54,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        {
            "layer": "M2",
            "width_um": 0.018,
            "pitch_um": 0.54,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        {
            "layer": "M5",
            "width_um": 0.216,
            "pitch_um": 5.4,
            "offset_um": 0.312,
            "spacing_um": 0.312,
            "followpins": False,
            "extend_to_boundary": False,
        },
        {
            "layer": "M6",
            "width_um": 0.288,
            "pitch_um": 5.376,
            "offset_um": 0.344,
            "spacing_um": 0.096,
            "followpins": False,
            "extend_to_boundary": False,
        },
    ],
    "gf180mcu_7t_6M": [
        # add_pdn_stripe -grid {block} -layer {Metal1} -width {0.600}
        #     -pitch {3.92} -offset {0} -followpins
        {
            "layer": "Metal1",
            "width_um": 0.6,
            "pitch_um": 3.92,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        # add_pdn_stripe -grid {block} -layer {Metal4} -width {4.480}
        #     -spacing {0.56} -pitch {44.8} -offset {22.4}
        {
            "layer": "Metal4",
            "width_um": 4.48,
            "pitch_um": 44.8,
            "offset_um": 22.4,
            "spacing_um": 0.56,
            "followpins": False,
            "extend_to_boundary": False,
        },
        # add_pdn_stripe -grid {block} -layer {Metal5} -width {4.480}
        #     -pitch {89.6} -offset {44.8}
        {
            "layer": "Metal5",
            "width_um": 4.48,
            "pitch_um": 89.6,
            "offset_um": 44.8,
            "spacing_um": None,
            "followpins": False,
            "extend_to_boundary": False,
        },
    ],
    "gf180mcu_9t_6M": [
        # The 9t config differs from the 7t one above in exactly one place:
        # the taller row's own Metal1 rail width/pitch.
        {
            "layer": "Metal1",
            "width_um": 0.9,
            "pitch_um": 5.04,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        {
            "layer": "Metal4",
            "width_um": 4.48,
            "pitch_um": 44.8,
            "offset_um": 22.4,
            "spacing_um": 0.56,
            "followpins": False,
            "extend_to_boundary": False,
        },
        {
            "layer": "Metal5",
            "width_um": 4.48,
            "pitch_um": 89.6,
            "offset_um": 44.8,
            "spacing_um": None,
            "followpins": False,
            "extend_to_boundary": False,
        },
    ],
    "sg13g2": [
        # set ::env(PDN_RAIL_LAYER) Metal1 / PDN_RAIL_OFFSET 0, plus
        # sg13g2_stdcell/config.tcl's own PDN_RAIL_WIDTH 0.44. The pitch is
        # the one derived number in this recipe -- LibreLane states none
        # (`-followpins` places off the rows), so it is 2x the 3.78 um
        # `CoreSite` row height, i.e. one VDD/VSS rail pair.
        {
            "layer": "Metal1",
            "width_um": 0.44,
            "pitch_um": 7.56,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        # set ::env(PDN_VERTICAL_LAYER) TopMetal1 / PDN_VWIDTH 2.2 /
        # PDN_VSPACING 4.0 / PDN_VPITCH 75.6 / PDN_VOFFSET 13.6
        {
            "layer": "TopMetal1",
            "width_um": 2.2,
            "pitch_um": 75.6,
            "offset_um": 13.6,
            "spacing_um": 4.0,
            "followpins": False,
            "extend_to_boundary": False,
        },
        # set ::env(PDN_HORIZONTAL_LAYER) TopMetal2 / PDN_HWIDTH 2.2 /
        # PDN_HSPACING 4.0 / PDN_HPITCH 75.6 / PDN_HOFFSET 13.6
        {
            "layer": "TopMetal2",
            "width_um": 2.2,
            "pitch_um": 75.6,
            "offset_um": 13.6,
            "spacing_um": 4.0,
            "followpins": False,
            "extend_to_boundary": False,
        },
    ],
    "sky130hd": [
        # add_pdn_stripe -grid {grid} -layer {met1} -width {0.48}
        #     -pitch {5.44} -offset {0} -followpins
        {
            "layer": "met1",
            "width_um": 0.48,
            "pitch_um": 5.44,
            "offset_um": 0.0,
            "spacing_um": None,
            "followpins": True,
            "extend_to_boundary": False,
        },
        # add_pdn_stripe -grid {grid} -layer {met4} -width {1.600}
        #     -pitch {27.140} -offset {13.570}
        {
            "layer": "met4",
            "width_um": 1.6,
            "pitch_um": 27.14,
            "offset_um": 13.57,
            "spacing_um": None,
            "followpins": False,
            "extend_to_boundary": False,
        },
        # add_pdn_stripe -grid {grid} -layer {met5} -width {1.600}
        #     -pitch {27.200} -offset {13.600}
        {
            "layer": "met5",
            "width_um": 1.6,
            "pitch_um": 27.2,
            "offset_um": 13.6,
            "spacing_um": None,
            "followpins": False,
            "extend_to_boundary": False,
        },
    ],
}

#: The via-stack tuning each preset must resolve to. The 9t gf180mcu config
#: carries `add_pdn_connect -grid {block} -layers {Metal1 Metal4}
#: -max_columns {5} -ongrid {Metal2 Metal3 Metal4} -split_cuts {Metal3
#: 0.128}` plus a bare `{Metal4 Metal5}` pair; both gf180mcu presets drop
#: the `-split_cuts` (issue #4301: DRC-dirty vias under `klt drc --deck
#: gf180mcu`). sky130hd's `pdn.tcl` carries two bare pairs and therefore no
#: tuning at all, and IHP's LibreLane config names no via-stack tuning for
#: `sg13g2` either.
_GF180MCU_9T_PRESET_CONNECTS = [
    {
        "layers": ["Metal1", "Metal4"],
        "max_columns": 5,
        "ongrid": ["Metal2", "Metal3", "Metal4"],
        "split_cuts": None,
    }
]
_GF180MCU_7T_PRESET_CONNECTS = _GF180MCU_9T_PRESET_CONNECTS
_EXPECTED_PRESET_CONNECTS: dict[str, list[dict[str, object]]] = {
    "asap7sc7p5t": [
        {
            "layers": ["M2", "M5"],
            "max_columns": 1,
            "ongrid": ["M3", "M4"],
            "split_cuts": None,
        },
        {"layers": ["M5", "M6"], "max_columns": 1, "ongrid": None, "split_cuts": None},
    ],
    "gf180mcu_7t_6M": _GF180MCU_7T_PRESET_CONNECTS,
    "gf180mcu_9t_6M": _GF180MCU_9T_PRESET_CONNECTS,
    "sg13g2": [],
    "sky130hd": [],
}

#: Every preset's own target standard-cell library.
_PRESET_CELL_LIBRARIES = {
    "asap7sc7p5t": "asap7sc7p5t_28",
    "gf180mcu_7t_6M": "gf180mcu_fd_sc_mcu7t5v0",
    "gf180mcu_9t_6M": "gf180mcu_fd_sc_mcu9t5v0",
    "sg13g2": "sg13g2_stdcell",
    "sky130hd": "sky130_fd_sc_hd",
}

#: The provenance prefix each preset's `source` string must carry: the ORFS
#: commit the three ORFS-derived recipes were read at, and IHP-Open-PDK's
#: own release tag for the one that has no ORFS platform to read.
_PRESET_SOURCE_PREFIXES = {
    "asap7sc7p5t": "OpenROAD-flow-scripts@95ebc50a258390f4c7896e5f04db743f62279c2d:",
    "gf180mcu_7t_6M": "OpenROAD-flow-scripts@95ebc50a258390f4c7896e5f04db743f62279c2d:",
    "gf180mcu_9t_6M": "OpenROAD-flow-scripts@95ebc50a258390f4c7896e5f04db743f62279c2d:",
    "sg13g2": "IHP-Open-PDK@v0.3.0:",
    "sky130hd": "OpenROAD-flow-scripts@95ebc50a258390f4c7896e5f04db743f62279c2d:",
}


def test_pdn_presets_cover_exactly_the_documented_set():
    """The shipped preset names are part of the JSON contract (documented in
    `docs/cli/place-and-route.md`'s "Power delivery" section), so adding or
    renaming one must be a deliberate, test-visible change."""
    assert set(place_and_route._PDN_PRESETS) == set(_PRESET_CELL_LIBRARIES)


@pytest.mark.parametrize("preset_name", sorted(_PRESET_CELL_LIBRARIES))
def test_pdn_preset_entry_cites_its_source_file_and_revision(preset_name):
    """Each entry must carry the "verified live" provenance the existing
    per-library tables do: the upstream file it was transcribed from *and*
    the exact revision it was read at."""
    source = place_and_route._PDN_PRESETS[preset_name]["source"]
    assert source.startswith(_PRESET_SOURCE_PREFIXES[preset_name])
    assert re.search(r"\S+\.(cfg|tcl)\b", source)


def test_sg13g2_preset_source_flags_its_one_derived_value():
    """Issue #2447: the other three presets' `source` strings are
    line-for-line citations, so `sg13g2`'s must not read like one. Its
    `Metal1` rail pitch is this repo's own derivation (2x the 3.78 um
    `CoreSite` row height) rather than a number IHP's LibreLane config
    states -- `-followpins` takes its placement from the rows themselves --
    and the citation has to say so, or a reader re-deriving the recipe from
    the cited file will not find 7.56 in it."""
    source = place_and_route._PDN_PRESETS["sg13g2"]["source"]
    assert "libs.tech/librelane/config.tcl" in source
    assert "7.56" in source
    assert "NOT from" in source
    assert "3.78" in source


@pytest.mark.parametrize("preset_name", sorted(_PRESET_CELL_LIBRARIES))
def test_power_preset_resolves_to_its_platform_straps_and_connects(preset_name):
    """The core of issue #2123: a `preset` alone (no `straps`/`connects`)
    resolves to the cited platform config's own strap geometry and via-stack
    tuning, normalized exactly as a hand-written request would be."""
    validated = place_and_route._validate_power(
        {"preset": preset_name},
        _PRESET_CELL_LIBRARIES[preset_name],
    )
    assert validated["preset"] == preset_name
    assert validated["straps"] == _EXPECTED_PRESET_STRAPS[preset_name]
    assert validated["connects"] == _EXPECTED_PRESET_CONNECTS[preset_name]
    # The preset supplies geometry only -- net names stay the caller's own
    # (or their `"VDD"`/`"VSS"` defaults, which are also what all three
    # cited configs use).
    assert validated["power_net"] == "VDD"
    assert validated["ground_net"] == "VSS"


def test_power_preset_leaves_caller_supplied_net_names_alone():
    validated = place_and_route._validate_power(
        {"preset": "sky130hd", "power_net": "vccd1", "ground_net": "vssd1"},
        "sky130_fd_sc_hd",
    )
    assert (validated["power_net"], validated["ground_net"]) == ("vccd1", "vssd1")


def test_power_without_preset_echoes_none():
    """A hand-written block is not a preset run and must never be reported as
    one."""
    validated = place_and_route._validate_power({"straps": _BASE_STRAPS})
    assert validated["preset"] is None


def test_power_preset_unknown_name_lists_the_supported_set():
    """Mirrors the existing `_TAPCELL_CELLS`/`_FILLER_CELLS` "supported: ..."
    error shape rather than a bare KeyError."""
    with pytest.raises(
        PlaceAndRouteError,
        match=(
            r"unknown request\.power\.preset 'gf180mcu_5t_6M' \(supported: "
            r"asap7sc7p5t, gf180mcu_7t_6M, gf180mcu_9t_6M, sg13g2, sky130hd\)"
        ),
    ):
        place_and_route._validate_power({"preset": "gf180mcu_5t_6M"})


@pytest.mark.parametrize("value", ["", 7, True, []])
def test_power_preset_must_be_a_non_empty_string_when_given(value):
    with pytest.raises(
        PlaceAndRouteError, match="request.power.preset must be a non-empty string"
    ):
        place_and_route._validate_power({"preset": value, "straps": _BASE_STRAPS})


@pytest.mark.parametrize(
    ("extra", "named"),
    [
        ({"straps": _BASE_STRAPS}, "straps"),
        ({"straps": _BASE_STRAPS, "connects": []}, "straps"),
    ],
)
def test_power_preset_and_explicit_straps_are_mutually_exclusive(extra, named):
    """Issue #2123's own open decision, resolved: mutually exclusive, not a
    per-field override. A partial override would recreate exactly the
    silently-half-transcribed block presets exist to eliminate."""
    with pytest.raises(
        PlaceAndRouteError,
        match=(
            rf"request\.power\.preset 'sky130hd' and explicit "
            rf"request\.power\.{re.escape(named)} are mutually exclusive"
        ),
    ):
        place_and_route._validate_power(
            {"preset": "sky130hd", **extra}, "sky130_fd_sc_hd"
        )


def test_power_preset_accepts_connects_override_issue_4348():
    """Explicit `connects` replaces the preset's entries wholesale; `[]`
    means no via tuning. The override is flagged for auditability."""
    lib = "gf180mcu_fd_sc_mcu7t5v0"
    plain = place_and_route._validate_power({"preset": "gf180mcu_7t_6M"}, lib)
    assert plain["connects_overridden"] is False
    assert any(c["max_columns"] for c in plain["connects"])
    over = place_and_route._validate_power(
        {"preset": "gf180mcu_7t_6M", "connects": []}, lib
    )
    assert over["connects_overridden"] is True
    assert over["preset"] == "gf180mcu_7t_6M"
    assert over["straps"] == plain["straps"]
    assert over["connects"] == []
    assert (
        place_and_route._validate_power({"straps": _BASE_STRAPS})["connects_overridden"]
        is False
    )


def test_power_preset_rejects_a_mismatched_cell_library():
    """A gf180mcu recipe's `Metal4`/`Metal5` straps on a sky130 stack would
    otherwise reach `pdngen` as an obscure engine error, or draw nothing at
    all and grade `"partial"` under issue #2086's audit."""
    with pytest.raises(
        PlaceAndRouteError,
        match=(
            r"request\.power\.preset 'gf180mcu_7t_6M' is a "
            r"'gf180mcu_fd_sc_mcu7t5v0' recipe .* but request\.pdk\."
            r"cell_library is 'sky130_fd_sc_hd'"
        ),
    ):
        place_and_route._validate_power({"preset": "gf180mcu_7t_6M"}, "sky130_fd_sc_hd")


def test_power_preset_resolution_does_not_mutate_the_shipped_table():
    """`_PDN_PRESETS` is module-level state shared by every run in a process;
    validation normalizes its own copy, never the table."""
    before = copy.deepcopy(place_and_route._PDN_PRESETS)
    validated = place_and_route._validate_power(
        {"preset": "gf180mcu_9t_6M"}, "gf180mcu_fd_sc_mcu9t5v0"
    )
    validated["straps"][0]["width_um"] = 99.0
    validated["connects"][0]["ongrid"].append("Metal9")
    assert place_and_route._PDN_PRESETS == before


# --------------------------------------------------------------------------- #
# Joint floorplan/power pre-flight (issue #2170): `_validate_floorplan` and
# `_validate_power` each validate their own block in isolation and can both
# pass on a request that is *jointly* impossible -- a platform's own
# verbatim PDN strap geometry has an implicit minimum core dimension
# (`offset_um` + the strap's power/ground group width), and a small (or
# `"utilization"`-derived) floorplan can be below it. Nothing in the
# request is individually wrong, so without this check the run proceeds
# and fails deep inside the "floorplan" stage with OpenROAD's own opaque
# `PDN-0185` "Insufficient width" error, which names neither
# `request.floorplan` nor `request.power`. See
# `klayout_tools.place_and_route_pdn_fit` for the `pdngen`-derived
# arithmetic this check reuses (verified against
# `The-OpenROAD-Project/OpenROAD`'s own `src/pdn/src/straps.cpp`).
#
# Scoped to `floorplan.method: "explicit"` here (and to `"utilization"`
# when the request's own netlist/cell LEFs let the core be estimated --
# see `place_and_route_pdn_fit.core_extent_um`'s own docstring): the core
# box is either stated directly or re-derivable from data already on disk,
# so this can reject before OpenROAD is invoked without ever risking a
# false positive on a request OpenROAD would have accepted.
# --------------------------------------------------------------------------- #


def test_run_rejects_power_straps_too_wide_for_explicit_floorplan_core(
    tmp_path, monkeypatch
):
    """End to end: a `met5` strap shaped like sky130hd's own real PDN grid
    (`offset_um` 13.6 + a 15.2 um strap group = a 28.8 um minimum core)
    against an `explicit` floorplan whose 10 um core is far too small --
    rejected before OpenROAD is invoked (the `subprocess.run` stub below
    asserts this by raising if called at all), naming both
    `request.floorplan` and `request.power`."""

    def fail_if_called(cmd, **kwargs):
        raise AssertionError(f"OpenROAD must not be invoked: {cmd}")

    patch_openroad_run(monkeypatch, fail_if_called)

    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        floorplan={
            "method": "explicit",
            "die_area_um": [0, 0, 20, 20],
            "core_area_um": [5, 5, 15, 15],
            "site": "unithd",
        },
        power={
            "straps": [
                {
                    "layer": "met5",
                    "width_um": 1.6,
                    "pitch_um": 27.2,
                    "offset_um": 13.6,
                },
            ]
        },
    )

    with pytest.raises(PlaceAndRouteError) as excinfo:
        run_place_and_route(request_path)
    message = str(excinfo.value)
    assert "request.power.straps[0]" in message
    assert "request.floorplan" in message
    assert "met5" in message
    assert "28.8" in message
    assert "PDN-0185" in message


def test_run_accepts_power_straps_that_fit_the_explicit_floorplan_core(
    tmp_path, monkeypatch
):
    """The no-false-positive half: the same strap shape against a floorplan
    core that is genuinely large enough must not be rejected -- the full
    stubbed run reaches a normal `"ok"`/`"route"` report, proving the joint
    check let it through rather than merely not-yet-being-exercised."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        floorplan={
            "method": "explicit",
            "die_area_um": [0, 0, 120, 120],
            "core_area_um": [10, 10, 110, 110],
            "site": "unithd",
        },
        power={
            "straps": [
                {
                    "layer": "met5",
                    "width_um": 1.6,
                    "pitch_um": 27.2,
                    "offset_um": 13.6,
                },
            ]
        },
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)
    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"


# --------------------------------------------------------------------------- #
# Macro-pin routability cross-check (issue #464): a LEF pin with no `PORT`
# geometry at all (e.g. a device gate pin on bare poly `klt lef-abstract`
# emitted with `geometry_source: "none"`) that is actually wired into the
# netlist must be rejected before OpenROAD is invoked, rather than surfacing
# only as an opaque `GRT-0029` mid-route.
# --------------------------------------------------------------------------- #


def _write_macro_lef_with_port_less_pin(
    path: Path, macro_name: str = "diff_pair_0"
) -> None:
    """A macro LEF with one routable pin (`S`, real `PORT` on `li1`) and one
    PORT-less pin (`G`, no `PORT` at all) -- mirrors what `klt lef-abstract`
    emits for a device gate pin on bare poly (issue #464's own repro)."""
    path.write_text(
        "VERSION 5.7 ;\n"
        f"MACRO {macro_name}\n"
        "  CLASS BLOCK ;\n"
        "  SIZE 5.0 BY 5.0 ;\n"
        "  PIN S\n"
        "    DIRECTION INOUT ;\n"
        "    USE ANALOG ;\n"
        "    PORT\n"
        "      LAYER li1 ;\n"
        "        RECT 0.0 0.0 0.2 0.2 ;\n"
        "    END\n"
        "  END S\n"
        "  PIN G\n"
        "    DIRECTION INOUT ;\n"
        "    USE ANALOG ;\n"
        "  END G\n"
        f"END {macro_name}\n"
        "END LIBRARY\n",
        encoding="utf-8",
    )


def _write_structural_netlist(
    path: Path,
    *,
    cell_name: str = "diff_pair_0",
    instance_name: str = "u_analog",
    connections: dict[str, str],
) -> None:
    ports = ",\n    ".join(f".{port}({net})" for port, net in connections.items())
    path.write_text(
        "module top (clk);\n"
        "  input clk;\n"
        "  wire net_g, net_s;\n"
        f"  {cell_name} {instance_name} (\n"
        f"    {ports}\n"
        "  );\n"
        "endmodule\n",
        encoding="utf-8",
    )


def test_macro_pin_with_no_port_wired_into_netlist_is_rejected(tmp_path):
    _write_macro_lef_with_port_less_pin(tmp_path / "m.lef")
    netlist_path = tmp_path / "top.v"
    _write_structural_netlist(netlist_path, connections={"S": "net_s", "G": "net_g"})

    with pytest.raises(PlaceAndRouteError, match="pin 'G' has no PORT geometry"):
        place_and_route._validate_macros(
            [{"instance": "u_analog", "lef": "m.lef", "x_um": 1, "y_um": 1}],
            str(tmp_path),
            str(netlist_path),
        )


def test_macro_pin_with_no_port_left_unconnected_is_not_rejected(tmp_path):
    _write_macro_lef_with_port_less_pin(tmp_path / "m.lef")
    netlist_path = tmp_path / "top.v"
    _write_structural_netlist(netlist_path, connections={"S": "net_s", "G": ""})

    macros = place_and_route._validate_macros(
        [{"instance": "u_analog", "lef": "m.lef", "x_um": 1, "y_um": 1}],
        str(tmp_path),
        str(netlist_path),
    )
    assert macros[0]["instance"] == "u_analog"


def test_macro_pin_with_no_port_absent_from_port_list_is_not_rejected(tmp_path):
    """The netlist's own instantiation simply never names the PORT-less pin
    at all (e.g. an internally-terminated node the RTL author never
    exposed) -- not an error; only an *actually wired* PORT-less pin is."""
    _write_macro_lef_with_port_less_pin(tmp_path / "m.lef")
    netlist_path = tmp_path / "top.v"
    _write_structural_netlist(netlist_path, connections={"S": "net_s"})

    macros = place_and_route._validate_macros(
        [{"instance": "u_analog", "lef": "m.lef", "x_um": 1, "y_um": 1}],
        str(tmp_path),
        str(netlist_path),
    )
    assert macros[0]["instance"] == "u_analog"


def test_macro_pin_with_a_port_is_never_flagged_even_when_wired(tmp_path):
    """Edge case from the issue's own test plan: a pin with a real `PORT`
    (regardless of which routing layer it lands on) must never be flagged,
    even though it is wired -- only a `PORT`-less pin is a routability
    problem."""
    _write_macro_lef_with_port_less_pin(tmp_path / "m.lef")
    netlist_path = tmp_path / "top.v"
    _write_structural_netlist(netlist_path, connections={"S": "net_s", "G": ""})

    # No exception -- `S` (which has a real PORT) is wired, `G` (PORT-less)
    # is left unconnected.
    place_and_route._validate_macros(
        [{"instance": "u_analog", "lef": "m.lef", "x_um": 1, "y_um": 1}],
        str(tmp_path),
        str(netlist_path),
    )


def test_macro_cross_check_skipped_without_netlist_path(tmp_path):
    """`netlist_path=None` (this module's own direct unit tests above all
    rely on this default) skips the cross-check entirely -- even a pin that
    *would* be flagged if checked raises nothing."""
    _write_macro_lef_with_port_less_pin(tmp_path / "m.lef")
    macros = place_and_route._validate_macros(
        [{"instance": "u_analog", "lef": "m.lef", "x_um": 1, "y_um": 1}],
        str(tmp_path),
    )
    assert macros[0]["instance"] == "u_analog"


def test_macro_cross_check_skipped_when_instance_not_found_in_netlist(tmp_path):
    """A placeholder/non-Verilog netlist (or one that simply never
    instantiates this macro under this exact name) cannot be confidently
    parsed -- the cross-check is skipped rather than risk a false result,
    mirroring every pre-existing stubbed-OpenROAD macro test's own
    `// fake mapped netlist` fixture."""
    _write_macro_lef_with_port_less_pin(tmp_path / "m.lef")
    netlist_path = tmp_path / "top.v"
    netlist_path.write_text("// fake mapped netlist\n", encoding="utf-8")

    macros = place_and_route._validate_macros(
        [{"instance": "u_analog", "lef": "m.lef", "x_um": 1, "y_um": 1}],
        str(tmp_path),
        str(netlist_path),
    )
    assert macros[0]["instance"] == "u_analog"


def test_macro_instance_port_connections_parses_named_ports(tmp_path):
    netlist_path = tmp_path / "top.v"
    _write_structural_netlist(
        netlist_path, connections={"S": "net_s", "D": "net_d", "G": ""}
    )
    connections = place_and_route._macro_instance_port_connections(
        str(netlist_path), "diff_pair_0", "u_analog"
    )
    assert connections == {"S": "net_s", "D": "net_d", "G": ""}


def test_macro_instance_port_connections_none_when_instance_absent(tmp_path):
    netlist_path = tmp_path / "top.v"
    netlist_path.write_text("module top; endmodule\n", encoding="utf-8")
    assert (
        place_and_route._macro_instance_port_connections(
            str(netlist_path), "diff_pair_0", "u_analog"
        )
        is None
    )


def test_full_route_rejects_wired_port_less_macro_pin_before_openroad(
    tmp_path, monkeypatch
):
    """End-to-end: a `request.macros` entry whose LEF has a PORT-less pin
    that the real netlist wires up is rejected at request-validation time --
    `openroad` is never invoked (the `subprocess.run` stub below asserts
    this by raising if called at all)."""
    macro_lef = tmp_path / "diff_pair_0.lef"
    _write_macro_lef_with_port_less_pin(macro_lef, "diff_pair_0")

    def fail_if_called(cmd, **kwargs):
        raise AssertionError(f"OpenROAD must not be invoked: {cmd}")

    patch_openroad_run(monkeypatch, fail_if_called)

    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        macros=[
            {
                "instance": "u_analog",
                "lef": "diff_pair_0.lef",
                "x_um": 12.5,
                "y_um": 3.0,
            }
        ],
    )
    _write_structural_netlist(
        tmp_path / "gcd_synth.v",
        cell_name="diff_pair_0",
        instance_name="u_analog",
        connections={"S": "net_s", "G": "net_g"},
    )

    with pytest.raises(PlaceAndRouteError, match="pin 'G' has no PORT geometry"):
        run_place_and_route(request_path)


# --------------------------------------------------------------------------- #
# Stubbed OpenROAD: full `run_place_and_route` without a real `openroad`
# binary. The stub writes the same `-metrics <file>.json` shape a real
# per-stage run produces (verified live -- see `place_and_route.py`'s own
# module docstring), parsed from the generated `.tcl` script's own
# `write_db`/`write_def` lines, so the stub never hardcodes this module's
# private path-naming scheme.
# --------------------------------------------------------------------------- #

# Paths in generated write commands are backslash-quoted Tcl words.
_TCL_PATH_WORD = r"((?:\\.|[^\\ \t])+)"
_WRITE_DB_RE = re.compile(rf"^write_db {_TCL_PATH_WORD}$")
_WRITE_DEF_RE = re.compile(rf"^write_def {_TCL_PATH_WORD}$")
# write_verilog can append a -remove_cells list after its path.
_WRITE_VERILOG_RE = re.compile(rf"^write_verilog {_TCL_PATH_WORD}(?: |$)")
_OUTPUT_DRC_RE = re.compile(r"^detailed_route -output_drc (\S+) -output_maze")


def _script_lines(script_path: str) -> list[str]:
    with open(script_path, encoding="utf-8") as handle:
        return [re.sub(r" -congestion_report_file \S+|\n", "", ln) for ln in handle]


def _decode_tcl_path(word: str) -> str:
    """Apply the backslash substitutions used by tcl_literal in one pass."""
    controls = {"n": "\n", "r": "\r", "t": "\t"}
    return re.sub(r"\\(.)", lambda m: controls.get(m[1], m[1]), word)


def _script_write_path(script_path: str, pattern: re.Pattern[str]) -> str | None:
    for line in _script_lines(script_path):
        match = pattern.match(line)
        if match:
            return _decode_tcl_path(match[1])
    return None


def _script_write_db_path(script_path: str) -> str:
    path = _script_write_path(script_path, _WRITE_DB_RE)
    assert path is not None, f"no write_db line in {script_path}"
    return path


def _script_write_def_path(script_path: str) -> str | None:
    return _script_write_path(script_path, _WRITE_DEF_RE)


def _script_write_verilog_path(script_path: str) -> str | None:
    return _script_write_path(script_path, _WRITE_VERILOG_RE)


def _script_output_drc_path(script_path: str) -> str | None:
    """The `detailed_route -output_drc <rpt>` path a `"route"`-stage script
    names for the final pass, after every antenna-repair reroute."""
    for line in reversed(_script_lines(script_path)):
        match = _OUTPUT_DRC_RE.match(line)
        if match:
            return match.group(1)
    return None


def _stage_from_script_path(script_path: str) -> str:
    stem = os.path.basename(script_path)[: -len(".tcl")]
    for stage in place_and_route.STAGE_ORDER:
        if stem.endswith(f"_{stage}"):
            return stage
    raise AssertionError(f"could not determine stage from {script_path}")


_CLOCK_METRICS = {"clock__period_ns__636c6b": 1.1, "clock__registers__636c6b": 2}

#: Real per-stage `-metrics` shapes, trimmed from issue #425's own live
#: worked example (a real `openroad/orfs` Docker run against a real
#: volare-fetched sky130A install, full floorplan->place->cts->route).
_STAGE_METRICS = {
    "floorplan": {
        "timing__setup__ws": -3.71641,
        "timing__setup__tns": -143.072,
        "design__die__area": 8487.94,
        "design__core__area": 7607.3,
        "design__instance__utilization": 0.387993,
    },
    "place": {
        "route__wirelength__estimated": 7852.26,
        "timing__setup__ws": -1.9939,
        "timing__setup__tns": -75.8268,
        # Issue #1826: the nominal-corner hold WNS, present from `"place"`
        # onward (`report_worst_slack_metric -hold`, mirroring `-setup`
        # above) -- deliberately distinct per stage below, so a test
        # asserting `nominal_hold_slack_ns` catches an accidental "same
        # value at every stage" bug.
        "timing__hold__ws": 0.42011,
        "timing__fmax": 3.23217e08,
        "design__die__area": 8487.94,
        "design__core__area": 7607.3,
        "design__instance__utilization": 0.439638,
        "power__total": 0.0115449,
    },
    "cts": {
        "route__wirelength__estimated": 8095.6,
        "timing__setup__ws": -2.05,
        "timing__setup__tns": -78.1,
        "timing__hold__ws": 0.31882,
        "timing__fmax": 3.1e08,
        "design__die__area": 8487.94,
        "design__core__area": 7607.3,
        "design__instance__utilization": 0.446546,
        "power__total": 0.0116,
        # Issue #783: `report_clock_skew_metric -setup` only runs on the
        # `"cts"`/`"route"` stages -- trimmed from a real
        # `openroad/orfs:latest` A/B worked example.
        "clock__skew__setup": 0.0421,
    },
    "route": {
        "route__wirelength": 9616,
        "route__drc_errors": 0,
        "timing__setup__ws": -2.18828,
        "timing__setup__tns": -82.8171,
        "timing__hold__ws": 0.22011,
        "timing__fmax": 3.0411e08,
        "design__die__area": 8487.94,
        "design__core__area": 7607.3,
        "design__instance__utilization": 0.446546,
        "power__total": 0.0116,
        "clock__skew__setup": 0.0389,
    },
}


#: The post-route corner-sweep invocation's own `-metrics` dump shape
#: (issue #949) -- deliberately distinct from `_STAGE_METRICS["route"]`'s
#: own `timing__setup__ws`/`timing__hold__ws` values, so a test asserting
#: `worst_setup_slack_ns`/`worst_hold_slack_ns` catches an accidental alias
#: onto the existing nominal-corner-only `worst_slack_ns` field.
_CORNER_SWEEP_METRICS = {
    "timing__setup__ws": -4.02163,
    "timing__hold__ws": 0.08421,
    # Issue #1866: the matching TNS pair, deliberately distinct from the WNS
    # values above so a test asserting `total_negative_setup_slack_ns`/
    # `total_negative_hold_slack_ns` catches an accidental alias onto the
    # worst-slack fields.
    "timing__setup__tns": -82.8171,
    "timing__hold__tns": -1.5,
}


def _stub_openroad_success(
    monkeypatch,
    *,
    stages: tuple[str, ...] = place_and_route.STAGE_ORDER,
    setup_violations: dict[str, int] | None = None,
    hold_violations: dict[str, int] | None = None,
    antenna_violations: dict[str, int] | None = None,
    route_drc_violations: int = 0,
    corner_sweep_metrics: dict[str, float] | None = None,
    per_corner_sweep_metrics: dict[str, dict[str, float]] | None = None,
    max_transition_violations: int = 0,
    max_capacitance_violations: int = 0,
    per_corner_design_rule_violations: dict[str, tuple[int, int]] | None = None,
    # Issue #2357: the library-only counterpart of the three parameters
    # above -- `None` (the default) mirrors real no-stated-constraint
    # behavior by falling back to the same value the effective pass above
    # uses, so every pre-#2357 test (none of which sets a design-rule
    # constraint) sees identical library/effective counts without having to
    # be rewritten.
    max_transition_violations_vs_library: int | None = None,
    max_capacitance_violations_vs_library: int | None = None,
    per_corner_design_rule_violations_vs_library: dict[str, tuple[int, int]] | None = (
        None
    ),
    stage_metrics: dict[str, dict[str, float]] | None = None,
    version: str = "26Q3-771-gdeadbeef",
    def_text: str | None = None,
    verilog_text: str = "// fake as-built netlist\n",
) -> None:
    setup_violations = setup_violations or {}
    hold_violations = hold_violations or {}
    antenna_violations = antenna_violations or {}
    # Issue #1709: the corner-sweep invocation's own design-rule-check
    # stdout (`_design_rule_check_lines`'s two marker-delimited
    # `report_check_types ... -violators` blocks), scraped the same
    # `"(VIOLATED)"` way the setup/hold blocks below already are. Defaults to
    # a clean run (0/0), and per-corner defaults to the combined session's own
    # pair unless a test overrides a specific corner name.
    per_corner_design_rule_violations = per_corner_design_rule_violations or {}
    per_corner_design_rule_violations_vs_library = (
        per_corner_design_rule_violations_vs_library or {}
    )
    max_transition_violations_vs_library = (
        max_transition_violations
        if max_transition_violations_vs_library is None
        else max_transition_violations_vs_library
    )
    max_capacitance_violations_vs_library = (
        max_capacitance_violations
        if max_capacitance_violations_vs_library is None
        else max_capacitance_violations_vs_library
    )

    def _design_rule_stdout(
        transition: int,
        capacitance: int,
        transition_vs_library: int,
        capacitance_vs_library: int,
    ) -> str:
        # Matches the real script's own order (`_corner_sweep_script_lines`,
        # issue #2357): the library-only pass runs *before* the effective
        # pass (any caller-stated constraint is applied in between).
        return "\n".join(
            [
                place_and_route._MAX_TRANSITION_LIBRARY_VIOLATIONS_BEGIN,
                *[
                    f"pin_{i}/A 0.75 1.20 -0.45 (VIOLATED)"
                    for i in range(transition_vs_library)
                ],
                place_and_route._MAX_TRANSITION_LIBRARY_VIOLATIONS_END,
                place_and_route._MAX_CAPACITANCE_LIBRARY_VIOLATIONS_BEGIN,
                *[
                    f"pin_{i}/A 0.05 0.09 -0.04 (VIOLATED)"
                    for i in range(capacitance_vs_library)
                ],
                place_and_route._MAX_CAPACITANCE_LIBRARY_VIOLATIONS_END,
                place_and_route._MAX_TRANSITION_VIOLATIONS_BEGIN,
                *[f"pin_{i}/A 0.75 1.20 -0.45 (VIOLATED)" for i in range(transition)],
                place_and_route._MAX_TRANSITION_VIOLATIONS_END,
                place_and_route._MAX_CAPACITANCE_VIOLATIONS_BEGIN,
                *[f"pin_{i}/A 0.05 0.09 -0.04 (VIOLATED)" for i in range(capacitance)],
                place_and_route._MAX_CAPACITANCE_VIOLATIONS_END,
            ]
        )

    corner_sweep_metrics = (
        _CORNER_SWEEP_METRICS if corner_sweep_metrics is None else corner_sweep_metrics
    )
    # Issue #1092: per-corner breakdown -- one single-corner OpenROAD
    # invocation per swept corner (`_run_corner_sweep`'s own `len(corners) >
    # 1` branch), each with its own `-metrics` dump. Defaults to reporting
    # `corner_sweep_metrics` for every corner (the same value the combined
    # session's own aggregate uses) unless a test overrides a specific
    # corner's own numbers.
    per_corner_sweep_metrics = per_corner_sweep_metrics or {}

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            # `openroad -version` prints a *bare* version token on its own
            # stdout line -- confirmed live for issue #425's own worked
            # example -- distinct from the `OpenROAD <version>` banner a
            # script invocation prints; see `openroad_version`'s own
            # docstring.
            return fake_completed(stdout=f"{version} \n")
        assert cmd[0] == "openroad"
        metrics_path = cmd[-2]
        script_path = cmd[-1]
        if script_path.endswith("_route_corners.tcl"):
            # The post-route corner-sweep script (issue #949,
            # `_corner_sweep_script_lines`) -- a second, standalone OpenROAD
            # invocation, never one of `STAGE_ORDER`'s own four stages, so it
            # never reaches `_stage_from_script_path` below. It writes its own
            # `-metrics` dump -- no `write_db`/`write_def` line to fake -- plus
            # (issue #1709) its own design-rule-check marker blocks on stdout.
            with open(metrics_path, "w", encoding="utf-8") as handle:
                json.dump(corner_sweep_metrics, handle)
            return fake_completed(
                returncode=0,
                stdout=_design_rule_stdout(
                    max_transition_violations,
                    max_capacitance_violations,
                    max_transition_violations_vs_library,
                    max_capacitance_violations_vs_library,
                ),
            )
        corner_script_match = re.match(
            r".*_route_corner_(?P<name>.+)\.tcl$", os.path.basename(script_path)
        )
        if corner_script_match is not None:
            # Issue #1092's own per-corner single-corner sweep invocation
            # (`_run_corner_sweep`'s `len(corners) > 1` branch) -- same
            # shape as the combined-sweep branch above, one per swept
            # corner, defaulting to `corner_sweep_metrics` unless overridden
            # for that specific corner name.
            corner_name = corner_script_match.group("name")
            with open(metrics_path, "w", encoding="utf-8") as handle:
                json.dump(
                    per_corner_sweep_metrics.get(corner_name, corner_sweep_metrics),
                    handle,
                )
            corner_transition, corner_capacitance = (
                per_corner_design_rule_violations.get(
                    corner_name,
                    (max_transition_violations, max_capacitance_violations),
                )
            )
            corner_transition_vs_library, corner_capacitance_vs_library = (
                per_corner_design_rule_violations_vs_library.get(
                    corner_name,
                    (
                        max_transition_violations_vs_library,
                        max_capacitance_violations_vs_library,
                    ),
                )
            )
            return fake_completed(
                returncode=0,
                stdout=_design_rule_stdout(
                    corner_transition,
                    corner_capacitance,
                    corner_transition_vs_library,
                    corner_capacitance_vs_library,
                ),
            )
        stage = _stage_from_script_path(script_path)
        assert stage in stages

        checkpoint_out = _script_write_db_path(script_path)
        Path(checkpoint_out).write_text("fake odb checkpoint\n")

        with open(metrics_path, "w", encoding="utf-8") as handle:
            json.dump(
                {**_CLOCK_METRICS, **(stage_metrics or _STAGE_METRICS)[stage]}, handle
            )

        stdout_lines = []
        if stage != "floorplan":
            stdout_lines.append(place_and_route._SETUP_VIOLATIONS_BEGIN)
            stdout_lines += [
                f"pin_{i} (VIOLATED)" for i in range(setup_violations.get(stage, 0))
            ]
            stdout_lines.append(place_and_route._SETUP_VIOLATIONS_END)
            stdout_lines.append(place_and_route._HOLD_VIOLATIONS_BEGIN)
            stdout_lines += [
                f"pin_{i} (VIOLATED)" for i in range(hold_violations.get(stage, 0))
            ]
            stdout_lines.append(place_and_route._HOLD_VIOLATIONS_END)
        if stage == "route":
            stdout_lines.append(place_and_route._ANTENNA_VIOLATIONS_BEGIN)
            stdout_lines.append(
                f"[INFO ANT-0002] Found {antenna_violations.get(stage, 0)} "
                "net violations."
            )
            stdout_lines.append(place_and_route._ANTENNA_VIOLATIONS_END)

            # `detailed_route -output_drc <rpt>` writes its own report file
            # (never stdout) -- fake one violation-type-tagged entry per
            # `route_drc_violations`, mirroring the real per-violation
            # `"violation type: <Type>"` header line format confirmed live
            # against a real `openroad/orfs:latest` build (issue #938). A
            # real DRC-clean run writes a 0-byte report, so
            # `route_drc_violations=0` (the default) intentionally writes an
            # empty file rather than skipping the write.
            drc_report_path = _script_output_drc_path(script_path)
            assert drc_report_path is not None
            Path(drc_report_path).write_text(
                "".join(
                    f"violation type: Metal Short\n"
                    f"\tsrcs:\n net: net{i}\n"
                    f"\tbbox = ( 0.0, 0.0 ) - ( 0.1, 0.1 )\nLayer: met1\n"
                    for i in range(route_drc_violations)
                )
            )

        def_path = _script_write_def_path(script_path)
        if def_path is not None:
            # Without COMPONENTS the power audit reports unavailable evidence.
            Path(def_path).write_text(def_text or "fake def\n")

        verilog_path = _script_write_verilog_path(script_path)
        if verilog_path is not None:
            Path(verilog_path).write_text(verilog_text)

        return fake_completed(returncode=0, stdout="\n".join(stdout_lines))

    patch_openroad_run(monkeypatch, fake_run)


def _stub_merge_def_to_gds(monkeypatch) -> list[dict]:
    """Replace the DEF->GDS merge with a fake that just writes a placeholder
    file -- covered by its own focused unit tests below, since it needs a
    real DEF + real standard-cell GDS view to exercise meaningfully."""
    calls: list[dict] = []

    def fake_merge(**kwargs):
        calls.append(kwargs)
        Path(kwargs["out_path"]).write_text("fake gds\n")
        return {
            "output_dbu_um": 0.001,
            "path": None,
            "resolution": "none",
            "def_net_names": {
                "single_pin_markers": 0,
                "unresolved_single_pin_nets": [],
            },
            "min_area_repair": {
                "status": "skipped",
                "reason": "stubbed merge",
                "patches": 0,
                "repaired": 0,
                "remaining": 0,
                "rules": [],
                "unrepaired": [],
            },
        }

    monkeypatch.setattr(place_and_route, "_merge_def_to_gds", fake_merge)
    return calls


def _netlist_field_report(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    return run_place_and_route(request_path)


def test_response_names_input_netlist_in_repo(tmp_path, monkeypatch):
    """Issue #3751: `netlist` is the `{path, scope}` of the file whose bytes
    `provenance.input.content_hash` digests, so a consumer can re-hash it."""
    (tmp_path / ".git").mkdir()
    report = _netlist_field_report(tmp_path, monkeypatch)

    assert report["netlist"] == {"path": "gcd_synth.v", "scope": "repo"}
    digest = hashlib.sha256((tmp_path / report["netlist"]["path"]).read_bytes())
    assert (
        report["provenance"]["input"]["content_hash"] == f"sha256:{digest.hexdigest()}"
    )
    assert report["provenance"]["input"]["role"] == "netlist"


def test_response_netlist_outside_repo_is_external(tmp_path, monkeypatch):
    """Issue #3751: a netlist outside the repo never leaks an absolute path."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    report = _netlist_field_report(repo, monkeypatch)
    assert report["netlist"]["scope"] == "repo"

    outside = tmp_path / "outside"
    outside.mkdir()
    report = _netlist_field_report(outside, monkeypatch)
    assert report["netlist"] == {"path": None, "scope": "external"}


def test_route_rejects_dropped_port_binding(tmp_path, monkeypatch, capsys):
    request = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(
        monkeypatch,
        def_text="PINS 1 ;\n- a[0] + NET bus[2] + DIRECTION INPUT ;\nEND PINS\n",
        verilog_text="module gcd(a); input [1:0] a; wire [3:0] bus; endmodule\n",
    )
    _stub_merge_def_to_gds(monkeypatch)
    assert main(["place-and-route", request, "--format", "json"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    error = json.loads(output.err)["error"]
    assert error["step"] == "verilog_port_bindings"
    assert "a[0]" in error["message"] and "bus[2]" in error["message"]


def test_stubbed_full_route_success(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(
        monkeypatch,
        setup_violations={"route": 3},
        hold_violations={"route": 1},
        antenna_violations={"route": 0},
    )
    merge_calls = _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["schema_version"] == 1
    assert report["engine"] == "openroad"
    assert report["engine_version"] == "26Q3-771-gdeadbeef"
    assert report["hdl_toplevel"] == "gcd"
    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["seed"] == 1
    # Issue #1100: `request.pdk.interconnect_corner` omitted (the default
    # here) resolves to `"nom"` -- byte-identical to this module's original
    # behaviour, independently visible from the liberty corner baked into
    # `provenance.deck.name` below.
    assert report["interconnect_corner"] == "nom"

    assert report["die_area_um2"] == 8487.94
    assert report["core_area_um2"] == 7607.3
    assert report["utilization_pct"] == pytest.approx(44.6546)
    assert report["wirelength_um"] == 9616
    assert report["worst_slack_ns"] == pytest.approx(-2.18828)
    assert report["total_negative_slack_ns"] == pytest.approx(-82.8171)
    assert report["fmax_mhz"] == pytest.approx(304.11)
    assert report["setup_violation_count"] == 3
    assert report["hold_violation_count"] == 1
    assert report["antenna_violation_count"] == 0
    # Issue #938: a DRC-clean `detailed_route` run (the default,
    # `route_drc_violations=0`) reports `0`, not `null` -- a 0-byte real
    # `-output_drc` report means zero violations, a confirmed value.
    assert report["route_drc_violation_count"] == 0
    assert report["estimated_power_mw"] == pytest.approx(11.6)
    # Issue #783: `clock_skew_ns` is the `stage_reached` ("route") entry's
    # own value, restated at top level -- same convention as every other
    # top-level metric field.
    assert report["clock_skew_ns"] == pytest.approx(0.0389)
    # Issue #949: the corner-swept worst-case setup/hold slack -- from the
    # post-route corner sweep's own `-metrics` dump (`_CORNER_SWEEP_METRICS`
    # above), deliberately distinct from `worst_slack_ns`'s nominal-
    # corner-only value above (-2.18828) -- proves the new fields are not an
    # accidental alias of the existing one.
    assert report["worst_setup_slack_ns"] == pytest.approx(-4.02163)
    assert report["worst_hold_slack_ns"] == pytest.approx(0.08421)
    # Issue #1826: the single, nominal-corner hold WNS at `stage_reached`
    # ("route") -- deliberately distinct from the corner-swept
    # `worst_hold_slack_ns` aggregate above (0.08421 vs. 0.22011), proving
    # the new field is not an accidental alias of the existing one. Also
    # distinct from `unrouted_def_path`, which is `null` at `"route"` (the
    # routed `def_path` above is the artifact to use there instead).
    assert report["nominal_hold_slack_ns"] == pytest.approx(0.22011)
    assert report["unrouted_def_path"] is None

    assert [stage["name"] for stage in report["stages"]] == list(
        place_and_route.STAGE_ORDER
    )
    # floorplan stage has no wirelength/fmax/power/violation-count fields.
    assert "wirelength_um" not in report["stages"][0]
    assert "setup_violation_count" not in report["stages"][0]
    assert "antenna_violation_count" not in report["stages"][0]
    assert "route_drc_violation_count" not in report["stages"][0]
    assert "worst_setup_slack_ns" not in report["stages"][0]
    assert "worst_hold_slack_ns" not in report["stages"][0]
    # Issue #1826: `nominal_hold_slack_ns` is gated exactly like
    # `hold_violation_count` -- absent at floorplan, present from `"place"`
    # onward, each stage's own (distinct) value.
    assert "nominal_hold_slack_ns" not in report["stages"][0]
    assert report["stages"][1]["nominal_hold_slack_ns"] == pytest.approx(0.42011)
    assert report["stages"][2]["nominal_hold_slack_ns"] == pytest.approx(0.31882)
    assert report["stages"][3]["nominal_hold_slack_ns"] == pytest.approx(0.22011)
    # place/cts stages report setup/hold but not antenna (route-only check).
    assert "antenna_violation_count" not in report["stages"][1]
    assert "antenna_violation_count" not in report["stages"][2]
    # ... nor the route-only `detailed_route` DRC-violation count (#938)
    # ... nor the route-only corner sweep (#949).
    assert "route_drc_violation_count" not in report["stages"][1]
    assert "route_drc_violation_count" not in report["stages"][2]
    assert "worst_setup_slack_ns" not in report["stages"][1]
    assert "worst_setup_slack_ns" not in report["stages"][2]
    assert "worst_hold_slack_ns" not in report["stages"][1]
    assert "worst_hold_slack_ns" not in report["stages"][2]
    # place stage onward does.
    assert "wirelength_um" in report["stages"][1]
    assert report["stages"][3]["setup_violation_count"] == 3
    assert report["stages"][3]["route_drc_violation_count"] == 0
    assert report["stages"][3]["worst_setup_slack_ns"] == pytest.approx(-4.02163)
    assert report["stages"][3]["worst_hold_slack_ns"] == pytest.approx(0.08421)

    # `clock_skew_ns` only exists from `"cts"` onward -- no clock tree yet
    # at floorplan/place (issue #783).
    assert "clock_skew_ns" not in report["stages"][0]  # floorplan
    assert "clock_skew_ns" not in report["stages"][1]  # place
    assert report["stages"][2]["clock_skew_ns"] == pytest.approx(0.0421)  # cts
    assert report["stages"][3]["clock_skew_ns"] == pytest.approx(0.0389)  # route

    # The three route artifacts use plain absolute paths (#996, #2073).
    assert report["def_path"] is not None
    assert os.path.isfile(report["def_path"])
    assert report["gds_path"] is not None
    assert os.path.isfile(report["gds_path"])
    assert report["verilog_path"] is not None
    assert os.path.isfile(report["verilog_path"])
    assert len(merge_calls) == 1
    assert merge_calls[0]["hdl_toplevel"] == "gcd"
    # Issue #1029 / #1488: both additive merge-report fields reach the
    # response envelope as independent siblings, not as one blended object.
    assert report["layer_map"] == {"path": None, "resolution": "none"}
    assert report["def_net_names"] == {
        "single_pin_markers": 0,
        "unresolved_single_pin_nets": [],
    }

    provenance = report["provenance"]
    assert provenance["klt_version"]
    assert provenance["pdk"]["name"] == "sky130A"
    assert provenance["deck"]["name"] == "sky130_fd_sc_hd__tt_025C_1v80"
    # Issue #3785: the Liberty is located by the `{path, scope}` envelope,
    # never an absolute host path.
    assert set(provenance["deck"]["path"]) == {"path", "scope"}
    assert provenance["deck"]["path"]["scope"] in {"repo", "external"}
    assert not os.path.isabs(provenance["deck"]["path"]["path"] or "")

    # Issue #1091: `request.power` omitted (the default here) preserves
    # today's exact prior behavior for the *full, caller-configured* PDN --
    # no tapcell/full-PDN `add_global_connection`/`pdngen -- straps` Tcl
    # ever emitted, and the additive `power` field's own
    # `pdn`/`global_connect`/`power_net`/`ground_net`/`tapcell_master`/
    # `endcap_master`/`straps`/`connects` all still say so plainly.
    # `power.row_rail` is the one deliberate exception (issue #1442): a
    # real `sky130_fd_sc_hd` row-rail obstruction is now always emitted at
    # the "route" stage, `request.power` or not -- and, once that
    # obstruction exists, this stage's own `filler_placement`/
    # `global_connect` pair (issue #1091's existing call, previously gated
    # on `request.power` alone) also runs, closing every row gap safely --
    # see `_ROW_RAIL_STRAP`'s own docstring for the live-verified evidence.
    #
    # Issue #2086's own additive `power.placed` block is compared separately
    # below (it carries a tmp-path `def_path`) -- this assertion still pins
    # every *other* `power` member exactly, so a field addition has to be
    # deliberate (issue #9239's `split_cuts_drc` is additive and `null` here).
    assert _power_without_placed(report) == {
        "preset": None,
        "connects_overridden": False,
        "pdn": False,
        "global_connect": False,
        "power_net": None,
        "ground_net": None,
        "tapcell_master": None,
        "tapless": False,
        "endcap_master": None,
        "tapcell_distance_um": None,
        "filler_masters": [],
        "straps": [],
        "connects": [],
        "split_cuts_drc": None,
        "row_rail": {
            "emitted": True,
            "layer": "met1",
            "power_net": "VPWR",
            "ground_net": "VGND",
            "filler_masters": [
                "sky130_fd_sc_hd__fill_1",
                "sky130_fd_sc_hd__fill_2",
                "sky130_fd_sc_hd__fill_4",
                "sky130_fd_sc_hd__fill_8",
            ],
        },
    }
    # Issue #2086: this stub writes a placeholder DEF (no `COMPONENTS`
    # section), so the audit reports *unavailable evidence* -- never a
    # fabricated `0`. The measured-count path has its own tests below.
    assert report["power"]["placed"]["evidence"] == "unavailable"
    assert report["power"]["placed"]["status"] == "unknown"
    assert report["power"]["placed"]["tapcells"] is None
    floorplan_script = os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        "pnr_gcd_floorplan.tcl",
    )
    floorplan_lines = _script_lines(floorplan_script)
    assert not any(
        line.startswith(("tapcell", "add_global_connection", "pdngen"))
        for line in floorplan_lines
    )
    # Issue #1100: the nominal tech LEF (the default `interconnect_corner`)
    # is the one actually loaded, matching this module's original behaviour.
    assert any(
        line.startswith("read_lef") and line.endswith("sky130_fd_sc_hd__nom.tlef")
        for line in floorplan_lines
    )
    route_script = os.path.join(
        os.path.dirname(request_path), ".klt", "place-and-route", "pnr_gcd_route.tcl"
    )
    route_lines = _script_lines(route_script)
    # Issue #1442: the row-rail fallback is present, right before
    # `global_route` -- a real pre-existing obstruction on the same layer
    # (`met1`) `set_routing_layers -signal met1-met5` opens up to signal
    # routing -- and `filler_placement` *does* now run on this
    # `request.power`-less run too, safe only because that obstruction
    # already exists (see `_row_rail_lines`'s own docstring for the
    # live-verified "naive unconditional filler_placement without a row
    # rail shorts VPWR/VGND to signal nets" negative control). `pdngen`
    # carries `-dont_add_pins` -- without it, `pdngen` promotes VPWR/VGND
    # into this design's own top-level Verilog port list even though
    # `define_pdn_grid` above never requested `-pins` (a second, independent
    # port-promotion mechanism, live-verified against a real openroad build
    # to break `tests/test_equiv.py`'s golden/gate port-list comparison --
    # see `_row_rail_lines`'s own docstring).
    assert "pdngen -dont_add_pins" in route_lines
    assert route_lines.index("pdngen -dont_add_pins") < route_lines.index(
        "global_route -verbose"
    )
    assert (
        "filler_placement {sky130_fd_sc_hd__fill_1 sky130_fd_sc_hd__fill_2 "
        "sky130_fd_sc_hd__fill_4 sky130_fd_sc_hd__fill_8}" in route_lines
    )
    assert route_lines.index("global_route -verbose") < route_lines.index(
        "filler_placement {sky130_fd_sc_hd__fill_1 sky130_fd_sc_hd__fill_2 "
        "sky130_fd_sc_hd__fill_4 sky130_fd_sc_hd__fill_8}"
    )
    assert any(
        line.startswith("add_pdn_stripe") and "-followpins" in line and "met1" in line
        for line in route_lines
    )


# --------------------------------------------------------------------------- #
# `request.pdk.interconnect_corner` (issue #1100) -- tech-LEF parasitic
# corner selection, independent of the liberty (device) corner
# `request.pdk.corner` already selects.
# --------------------------------------------------------------------------- #


def test_stubbed_full_route_resolves_selected_interconnect_corner(
    tmp_path, monkeypatch
):
    """`interconnect_corner: "max"` on an install that stages a `max` tech
    LEF resolves and loads that file, not the nominal one -- and the
    response records it distinctly from the liberty `corner` (encoded only
    in `provenance.deck.name`)."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        install_kwargs={"tech_lef_corners": ("min", "nom", "max")},
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "interconnect_corner": "max",
        },
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["interconnect_corner"] == "max"
    # The liberty (device) corner is still visible, independently, via
    # `provenance.deck.name` -- distinct from `interconnect_corner` above,
    # never conflated even though both name "a corner".
    assert report["provenance"]["deck"]["name"] == "sky130_fd_sc_hd__tt_025C_1v80"

    floorplan_script = os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        "pnr_gcd_floorplan.tcl",
    )
    floorplan_lines = _script_lines(floorplan_script)
    assert any(
        line.startswith("read_lef") and line.endswith("sky130_fd_sc_hd__max.tlef")
        for line in floorplan_lines
    )
    assert not any(
        line.endswith("sky130_fd_sc_hd__nom.tlef") for line in floorplan_lines
    )


def test_stubbed_full_route_interconnect_corner_min_resolves_distinct_lef(
    tmp_path, monkeypatch
):
    """`interconnect_corner: "min"` resolves a different, correct tech LEF
    path than `"max"` above -- not just "any non-nominal corner works"."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        install_kwargs={"tech_lef_corners": ("min", "nom", "max")},
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "interconnect_corner": "min",
        },
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["interconnect_corner"] == "min"
    floorplan_script = os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        "pnr_gcd_floorplan.tcl",
    )
    floorplan_lines = _script_lines(floorplan_script)
    assert any(
        line.startswith("read_lef") and line.endswith("sky130_fd_sc_hd__min.tlef")
        for line in floorplan_lines
    )


def test_run_interconnect_corner_unstaged_on_nominal_only_install_raises(
    tmp_path, monkeypatch
):
    """Issue #1100 edge case: a PDK install that only stages the `"nom"`
    tech LEF (this suite's own default fixture shape) must raise
    `PlaceAndRouteError` for `interconnect_corner: "max"` -- never silently
    fall back to `"nom"`, per `lef_files`'s existing `None`-means-absent
    convention."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "interconnect_corner": "max",
        },
    )

    with pytest.raises(
        PlaceAndRouteError,
        match=r"LEF not found for deck.*requested interconnect_corner 'max'",
    ):
        run_place_and_route(request_path)


def test_stubbed_full_route_with_power_emits_pdn_tapcell_and_filler_tcl(
    tmp_path, monkeypatch
):
    """Issue #1091: `request.power` drives real `tapcell`/
    `add_global_connection`/`global_connect`/`pdngen` Tcl at the end of the
    `"floorplan"` stage (right after `place_macro`/`make_tracks`, before
    that stage's own `write_db`), and `filler_placement`/`global_connect`
    at the end of the `"route"` stage (right after the antenna-repair loop,
    before `write_def`) -- see `_power_delivery_lines`/the module docstring
    "Power delivery" section for the exact insertion points."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        power={
            "power_net": "VDD",
            "ground_net": "VSS",
            "straps": _BASE_STRAPS,
        },
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert _power_without_placed(report) == {
        # issue #2123: an explicit `straps[]`/`connects[]` request is not a
        # preset run -- echoed as `None`, never a fabricated recipe name.
        "preset": None,
        "connects_overridden": False,
        "pdn": True,
        "library_rail_labels": {"VPWR": "VDD", "VGND": "VSS"},
        "global_connect": True,
        "power_net": "VDD",
        "ground_net": "VSS",
        "tapcell_master": "sky130_fd_sc_hd__tapvpwrvgnd_1",
        "tapless": False,
        "endcap_master": None,
        "tapcell_distance_um": 14,
        "filler_masters": [
            "sky130_fd_sc_hd__fill_1",
            "sky130_fd_sc_hd__fill_2",
            "sky130_fd_sc_hd__fill_4",
            "sky130_fd_sc_hd__fill_8",
        ],
        # issue #1133: no `spacing_um`/`connects[]` given -- echoed back as
        # `None`/no-tuning; nothing is fabricated when a field is omitted.
        "straps": [
            {"layer": "met1", "spacing_um": None},
            {"layer": "met4", "spacing_um": None},
            {"layer": "met5", "spacing_um": None},
        ],
        "connects": [
            {
                "layers": ["met1", "met4"],
                "max_columns": None,
                "ongrid": None,
                "split_cuts": None,
            },
            {
                "layers": ["met4", "met5"],
                "max_columns": None,
                "ongrid": None,
                "split_cuts": None,
            },
        ],
        "split_cuts_drc": None,
        # Issue #1442: a `request.power`-bearing run's own `straps[]`
        # already carries a `met1` `-followpins` entry (`_BASE_STRAPS`
        # below) -- the row-rail fallback below is `request.power`'s own
        # complement, never active alongside it.
        "row_rail": {
            "emitted": False,
            "layer": None,
            "power_net": None,
            "ground_net": None,
            "filler_masters": [],
        },
    }
    # Issue #2086: this stub writes a placeholder DEF, so the audit says
    # "unavailable", never a fabricated zero -- and a supplied
    # `request.power` whose result cannot be verified still earns a warning.
    assert report["power"]["placed"]["evidence"] == "unavailable"
    assert report["power"]["placed"]["status"] == "unknown"
    assert len(_non_layer_map_warnings(report)) == 1
    assert "could not be verified" in _non_layer_map_warnings(report)[0]
    # Issue #4481: the merge resolved no layer map in this fixture, so the
    # response carries the layer-map caveat alongside the power one.
    assert len(report["warnings"]) == 2
    assert "KLayout LEF/DEF layer map" in report["warnings"][1]

    floorplan_script = os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        "pnr_gcd_floorplan.tcl",
    )
    floorplan_lines = _script_lines(floorplan_script)
    # `tapcell` -- well/substrate ties, before the PDN grid Tcl.
    assert (
        "tapcell -distance 14 -tapcell_master sky130_fd_sc_hd__tapvpwrvgnd_1"
        in floorplan_lines
    )
    # `add_global_connection` -- one call per `_POWER_PIN_PATTERNS` entry,
    # with the primary VDD/VSS pair carrying the `-power`/`-ground` flag.
    assert (
        "add_global_connection -net {VDD} -inst_pattern {.*} "
        "-pin_pattern {^VDD$} -power" in floorplan_lines
    )
    assert (
        "add_global_connection -net {VDD} -inst_pattern {.*} "
        "-pin_pattern {VPB}" in floorplan_lines
    )
    assert (
        "add_global_connection -net {VSS} -inst_pattern {.*} "
        "-pin_pattern {^VSS$} -ground" in floorplan_lines
    )
    assert floorplan_lines.count("global_connect") == 1
    assert (
        "set_voltage_domain -name {CORE} -power {VDD} -ground {VSS}" in floorplan_lines
    )
    assert (
        "define_pdn_grid -name {grid} -voltage_domains {CORE} -pins {met5}"
        in floorplan_lines
    )
    assert (
        "add_pdn_stripe -grid {grid} -layer {met1} -width {0.48} "
        "-pitch {5.44} -offset {0.0} -followpins" in floorplan_lines
    )
    assert (
        "add_pdn_stripe -grid {grid} -layer {met4} -width {1.6} "
        "-pitch {27.14} -offset {13.57}" in floorplan_lines
    )
    assert "add_pdn_connect -grid {grid} -layers {met1 met4}" in floorplan_lines
    assert "add_pdn_connect -grid {grid} -layers {met4 met5}" in floorplan_lines
    assert "pdngen" in floorplan_lines
    # PDN Tcl must come after `make_tracks` and before `write_db` -- the
    # same "end of floorplan stage" insertion point OpenROAD-flow-scripts
    # itself uses.
    assert floorplan_lines.index("make_tracks") < floorplan_lines.index(
        "tapcell -distance 14 -tapcell_master sky130_fd_sc_hd__tapvpwrvgnd_1"
    )
    floorplan_write_db_index = next(
        i for i, line in enumerate(floorplan_lines) if line.startswith("write_db ")
    )
    assert floorplan_lines.index("pdngen") < floorplan_write_db_index

    route_script = os.path.join(
        os.path.dirname(request_path), ".klt", "place-and-route", "pnr_gcd_route.tcl"
    )
    route_lines = _script_lines(route_script)
    assert (
        "filler_placement {sky130_fd_sc_hd__fill_1 sky130_fd_sc_hd__fill_2 "
        "sky130_fd_sc_hd__fill_4 sky130_fd_sc_hd__fill_8}" in route_lines
    )
    assert route_lines.count("global_connect") == 1
    filler_index = route_lines.index(
        "filler_placement {sky130_fd_sc_hd__fill_1 sky130_fd_sc_hd__fill_2 "
        "sky130_fd_sc_hd__fill_4 sky130_fd_sc_hd__fill_8}"
    )
    write_def_index = next(
        i for i, line in enumerate(route_lines) if line.startswith("write_def ")
    )
    assert filler_index < write_def_index
    # `write_verilog` strips the same physical-only masters via
    # `-remove_cells`, keeping the as-built netlist diffable against `klt
    # synthesize`'s own netlist (which never contains tap/fill cells).
    write_verilog_line = next(
        line for line in route_lines if line.startswith("write_verilog ")
    )
    assert "-remove_cells {sky130_fd_sc_hd__tapvpwrvgnd_1" in write_verilog_line
    assert "sky130_fd_sc_hd__fill_1" in write_verilog_line


def test_stubbed_floorplan_with_spacing_and_connect_tuning_reproduces_platform_pdn(
    tmp_path, monkeypatch
):
    """Issue #1133: `straps[].spacing_um` -> `add_pdn_stripe -spacing`, and
    `power.connects[]` -> `add_pdn_connect -max_columns`/`-ongrid`/
    `-split_cuts` -- reproducing gf180's own
    `flow/platforms/gf180/openROAD/pdn/pdn_grid_strategy_9t_6M.cfg` (cited
    verbatim in the issue):

        add_pdn_stripe  -grid {block} -layer {Metal4} -width {4.480}
            -spacing {0.56} -pitch {44.8} -offset {22.4}
        add_pdn_connect -grid {block} -layers {Metal1 Metal4}
            -max_columns {5} -ongrid {Metal2 Metal3 Metal4}
            -split_cuts {Metal3 0.128}
        add_pdn_connect -grid {block} -layers {Metal4 Metal5}
    """
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={
            "power_net": "VDD",
            "ground_net": "VSS",
            "straps": [
                {
                    "layer": "met1",
                    "width_um": 0.48,
                    "pitch_um": 5.44,
                    "followpins": True,
                },
                {
                    "layer": "met4",
                    "width_um": 4.480,
                    "pitch_um": 44.8,
                    "offset_um": 22.4,
                    "spacing_um": 0.56,
                },
                {"layer": "met5", "width_um": 1.6, "pitch_um": 27.2, "offset_um": 13.6},
            ],
            "connects": [
                {
                    "layers": ["met1", "met4"],
                    "max_columns": 5,
                    "ongrid": ["met2", "met3", "met4"],
                    "split_cuts": {"layer": "met3", "width_um": 0.128},
                }
                # `met4`/`met5` deliberately left untuned -- must fall back
                # to a plain `add_pdn_connect`, matching the platform
                # config's own `add_pdn_connect -grid {block} -layers
                # {Metal4 Metal5}` line (no via-stack flags).
            ],
        },
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["power"]["straps"] == [
        {"layer": "met1", "spacing_um": None},
        {"layer": "met4", "spacing_um": 0.56},
        {"layer": "met5", "spacing_um": None},
    ]
    assert report["power"]["connects"] == [
        {
            "layers": ["met1", "met4"],
            "max_columns": 5,
            "ongrid": ["met2", "met3", "met4"],
            "split_cuts": {"layer": "met3", "width_um": 0.128},
        },
        {
            "layers": ["met4", "met5"],
            "max_columns": None,
            "ongrid": None,
            "split_cuts": None,
        },
    ]

    floorplan_script = os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        "pnr_gcd_floorplan.tcl",
    )
    floorplan_lines = _script_lines(floorplan_script)
    assert (
        "add_pdn_stripe -grid {grid} -layer {met4} -width {4.48} "
        "-spacing {0.56} -pitch {44.8} -offset {22.4}" in floorplan_lines
    )
    assert (
        "add_pdn_connect -grid {grid} -layers {met1 met4} -max_columns {5} "
        "-ongrid {met2 met3 met4} -split_cuts {met3 0.128}" in floorplan_lines
    )
    # No tuning given for met4/met5 -- falls back to the plain call, matching
    # this module's prior (and the platform config's own) untuned pair.
    assert "add_pdn_connect -grid {grid} -layers {met4 met5}" in floorplan_lines


def test_stubbed_floorplan_preset_emits_the_platform_pdn_without_transcription(
    tmp_path, monkeypatch
):
    """Issue #2123: `"power": {"preset": "sky130hd"}` -- with **no**
    `straps`/`connects` in the request at all -- must emit exactly the
    `standard cell grid` section of ORFS's own
    `flow/platforms/sky130hd/pdn.tcl`, and echo the resolved geometry back
    in the same `power.straps[]`/`power.connects[]` fields an explicit
    request produces, so the preset is auditable rather than opaque.
    """
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={"preset": "sky130hd", "power_net": "VDD", "ground_net": "VSS"},
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    # The preset name itself is echoed, so a reader can tell a recipe run
    # from a hand-written one.
    assert report["power"]["preset"] == "sky130hd"
    # ...and the resolved geometry is echoed in exactly the shape an
    # explicit request yields (issue #1133's own fields).
    assert report["power"]["straps"] == [
        {"layer": "met1", "spacing_um": None},
        {"layer": "met4", "spacing_um": None},
        {"layer": "met5", "spacing_um": None},
    ]
    assert report["power"]["connects"] == [
        {
            "layers": ["met1", "met4"],
            "max_columns": None,
            "ongrid": None,
            "split_cuts": None,
        },
        {
            "layers": ["met4", "met5"],
            "max_columns": None,
            "ongrid": None,
            "split_cuts": None,
        },
    ]

    floorplan_lines = _script_lines(
        os.path.join(
            os.path.dirname(request_path),
            ".klt",
            "place-and-route",
            "pnr_gcd_floorplan.tcl",
        )
    )
    # Verbatim from that config's own `standard cell grid` section (modulo
    # this module's own fixed `-grid {grid}` name and its deliberate
    # omission of `define_pdn_grid -pins`).
    for expected in (
        "add_pdn_stripe -grid {grid} -layer {met1} -width {0.48} "
        "-pitch {5.44} -offset {0.0} -followpins",
        "add_pdn_stripe -grid {grid} -layer {met4} -width {1.6} "
        "-pitch {27.14} -offset {13.57}",
        "add_pdn_stripe -grid {grid} -layer {met5} -width {1.6} "
        "-pitch {27.2} -offset {13.6}",
        "add_pdn_connect -grid {grid} -layers {met1 met4}",
        "add_pdn_connect -grid {grid} -layers {met4 met5}",
    ):
        assert expected in floorplan_lines


def test_stubbed_floorplan_preset_matches_the_equivalent_explicit_request(
    tmp_path, monkeypatch
):
    """A preset is a shorthand, never a separate code path: the generated
    floorplan Tcl for `{"preset": "sky130hd"}` must be byte-identical to
    that of a request spelling the same recipe out by hand (issue #2123)."""

    def _floorplan_tcl(sub_dir: str, power: dict) -> list[str]:
        work = tmp_path / sub_dir
        work.mkdir()
        request_path = _setup_success_env(
            work, monkeypatch, target_stage="floorplan", power=power
        )
        _stub_openroad_success(monkeypatch, stages=("floorplan",))
        run_place_and_route(request_path)
        lines = _script_lines(
            os.path.join(
                os.path.dirname(request_path),
                ".klt",
                "place-and-route",
                "pnr_gcd_floorplan.tcl",
            )
        )
        # Every other line carries this run's own tmp-path, so compare the
        # power-delivery block alone -- which is the whole of what `preset`
        # resolution can affect.
        return [
            line
            for line in lines
            if line.split(" ", 1)[0]
            in {
                "tapcell",
                "add_global_connection",
                "global_connect",
                "set_voltage_domain",
                "define_pdn_grid",
                "add_pdn_stripe",
                "add_pdn_connect",
                "pdngen",
            }
        ]

    preset_lines = _floorplan_tcl("via_preset", {"preset": "sky130hd"})
    explicit_lines = _floorplan_tcl(
        "via_explicit",
        {
            "straps": [
                {
                    "layer": "met1",
                    "width_um": 0.48,
                    "pitch_um": 5.44,
                    "offset_um": 0.0,
                    "followpins": True,
                },
                {
                    "layer": "met4",
                    "width_um": 1.6,
                    "pitch_um": 27.14,
                    "offset_um": 13.57,
                },
                {
                    "layer": "met5",
                    "width_um": 1.6,
                    "pitch_um": 27.2,
                    "offset_um": 13.6,
                },
            ]
        },
    )
    assert preset_lines == explicit_lines
    # Guard against the comparison degenerating to two empty lists.
    assert any(line.startswith("add_pdn_stripe ") for line in preset_lines)


def test_stubbed_floorplan_preset_for_another_library_is_rejected_before_openroad(
    tmp_path, monkeypatch
):
    """The cross-check runs during request validation, so a gf180mcu recipe
    aimed at a sky130 run never reaches `pdngen` (where its `Metal4` straps
    would either error obscurely or silently draw nothing)."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={"preset": "gf180mcu_9t_6M"},
    )
    with pytest.raises(
        PlaceAndRouteError,
        match=r"request\.power\.preset 'gf180mcu_9t_6M' is a",
    ):
        run_place_and_route(request_path)


def test_stubbed_full_route_reports_nonzero_antenna_violation_count(
    tmp_path, monkeypatch
):
    """`antenna_violation_count` parses a multi-digit `check_antennas` count
    (issue #759), not just the zero-violations happy path above."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch, antenna_violations={"route": 12})
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["antenna_violation_count"] == 12
    assert report["stages"][3]["antenna_violation_count"] == 12


def test_count_antenna_violations_defensive_when_markers_missing():
    """`_count_antenna_violations` returns `None` (never `0`) when the
    markers are absent from stdout -- keeps a genuinely missing signal
    distinguishable from a confirmed-zero violation count, mirroring
    `count_violations`'s own defensive-`0` fallback shape but for a `None`
    sentinel (this field is nullable, unlike the setup/hold counts)."""
    assert place_and_route._count_antenna_violations("no markers here") is None


def test_stubbed_full_route_reports_nonzero_route_drc_violation_count(
    tmp_path, monkeypatch
):
    """`route_drc_violation_count` parses a multi-entry `-output_drc` report
    (issue #938), not just the DRC-clean/zero-violations happy path above."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch, route_drc_violations=5)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["route_drc_violation_count"] == 5
    assert report["stages"][3]["route_drc_violation_count"] == 5


# --------------------------------------------------------------------------- #
# `request.post_route_spef` (issue #948, Epic #700 Phase 3): real routed-
# geometry parasitics via `klt extract --parasitics`, fed back into a fresh
# OpenSTA session via `read_spef`, alongside (never replacing) the `"route"`
# stage's own `estimate_parasitics -global_routing`-derived top-level fields.
# --------------------------------------------------------------------------- #


def _stub_run_extract_for_post_route_spef(
    monkeypatch, *, net_names: tuple[str, ...] = ("A", "B", "CLK")
) -> list[dict]:
    """Replace `klayout_tools.extract.run_extract` (the function
    `_post_route_spef_metrics` imports lazily) with a fake that writes a
    placeholder SPEF file and returns a minimal `parasitics` block -- this
    module's own `_post_route_spef_metrics` only reads `parasitics.nets[]`'s
    `net` field and the `spef_output` path it was given, so nothing here
    needs a real GDS/deck. Covered on its own merits by
    `tests/test_extract.py`'s SPEF-writer tests."""
    calls: list[dict] = []

    def fake_run_extract(path, deck_name, **kwargs):
        calls.append({"path": path, "deck_name": deck_name, **kwargs})
        spef_output = kwargs["spef_output"]
        Path(spef_output).write_text("fake spef\n")
        return {"parasitics": {"nets": [{"net": name} for name in net_names]}}

    monkeypatch.setattr(extract_module, "run_extract", fake_run_extract)
    return calls


def _stub_openroad_success_with_post_route_spef(
    monkeypatch,
    *,
    setup_violation_count: int = 0,
    hold_violation_count: int = 0,
    nets_annotated: int = 3,
    nets_total: int = 3,
    design_nets_annotated: int | None = None,
    design_nets_total: int | None = None,
    worst_slack_ns: float = -0.5,
    total_negative_slack_ns: float = -1.0,
    writes_sdf: bool | None = None,
    stage_metrics: dict | None = None,
) -> None:
    """Layer the second, `_route_spef.tcl`-only `openroad` invocation on top
    of `_stub_openroad_success`'s existing per-stage fake -- that helper's
    own `_stage_from_script_path` cannot classify this new script name (it
    is not one of `STAGE_ORDER`'s own `_<stage>.tcl` suffixes), so this
    wraps it rather than editing its shared behaviour.

    `writes_sdf` (issue #1002) stands in for the session's own `write_sdf`
    call: `True` creates the file the generated script names, `False`
    deliberately does not (OpenSTA reporting success while producing
    nothing), and `None` -- the default -- asserts no `write_sdf` line was
    generated at all."""
    _stub_openroad_success(monkeypatch, stage_metrics=stage_metrics)
    base_fake_run = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"] or not cmd[-1].endswith(
            "_route_spef.tcl"
        ):
            return base_fake_run(cmd, **kwargs)

        # Stand in for the script's own `write_sdf` call (issue #1002): read
        # the generated Tcl back and honour (or deliberately ignore) it.
        script_text = Path(cmd[-1]).read_text()
        write_sdf_lines = [
            line for line in script_text.splitlines() if line.startswith("write_sdf")
        ]
        if writes_sdf is None:
            assert not write_sdf_lines
        else:
            assert len(write_sdf_lines) == 1
            if writes_sdf:
                sdf_word = re.findall(_TCL_PATH_WORD, write_sdf_lines[0])[-1]
                Path(_decode_tcl_path(sdf_word)).write_text("(DELAYFILE)\n")

        metrics_path = cmd[-2]
        with open(metrics_path, "w", encoding="utf-8") as handle:
            json.dump(
                {
                    "timing__setup__ws": worst_slack_ns,
                    "timing__setup__tns": total_negative_slack_ns,
                },
                handle,
            )
        # Two lines since issue #951: the SPEF-side pair, then the
        # design-side pair `annotation_complete` is actually keyed on.
        # `design_nets_*` default to mirroring the SPEF-side pair so every
        # pre-#951 call site keeps its original meaning.
        design_annotated = (
            nets_annotated if design_nets_annotated is None else design_nets_annotated
        )
        design_total = nets_total if design_nets_total is None else design_nets_total
        stdout_lines = [
            place_and_route._SPEF_NET_CHECK_BEGIN,
            f"{nets_annotated} {nets_total}",
            f"{design_annotated} {design_total}",
            place_and_route._SPEF_NET_CHECK_END,
            place_and_route._SETUP_VIOLATIONS_BEGIN,
        ]
        stdout_lines += [f"pin_{i} (VIOLATED)" for i in range(setup_violation_count)]
        stdout_lines.append(place_and_route._SETUP_VIOLATIONS_END)
        stdout_lines.append(place_and_route._HOLD_VIOLATIONS_BEGIN)
        stdout_lines += [f"pin_{i} (VIOLATED)" for i in range(hold_violation_count)]
        stdout_lines.append(place_and_route._HOLD_VIOLATIONS_END)
        return fake_completed(returncode=0, stdout="\n".join(stdout_lines))

    patch_openroad_run(monkeypatch, fake_run)


def test_post_route_spef_omitted_defaults_false_and_leaves_spef_sta_null(
    tmp_path, monkeypatch
):
    """`request.post_route_spef` omitted (the default) is byte-identical to
    before this feature existed: no second `openroad` invocation, no `klt
    extract` call, and the additive `spef_sta` field is `null`."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["spef_sta"] is None


def test_post_route_spef_must_be_boolean(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_spef="yes")
    with pytest.raises(PlaceAndRouteError, match="post_route_spef must be a boolean"):
        run_place_and_route(request_path)


def test_post_route_spef_reports_spef_sta_block(tmp_path, monkeypatch):
    """The acceptance-criteria shape (issue #948): opting in produces a
    `spef_sta` block with the `read_spef`-fed slack/violation counts and the
    net-name-correlation sanity check ("N of M nets annotated"), without
    disturbing the existing top-level (`estimate_parasitics -global_routing`)
    fields -- an A/B report, not a replacement."""
    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(
        monkeypatch,
        setup_violation_count=2,
        hold_violation_count=1,
        nets_annotated=3,
        nets_total=3,
        worst_slack_ns=-0.123,
        total_negative_slack_ns=-0.456,
    )
    _stub_merge_def_to_gds(monkeypatch)
    extract_calls = _stub_run_extract_for_post_route_spef(monkeypatch)

    report = run_place_and_route(request_path)

    # The existing `estimate_parasitics -global_routing`-derived top-level
    # fields are untouched -- this is an A/B addition, never a replacement
    # (`_STAGE_METRICS["route"]`'s own values, unchanged from every other
    # stubbed-success test above).
    assert report["worst_slack_ns"] == pytest.approx(-2.18828)

    spef_sta = report["spef_sta"]
    assert spef_sta is not None
    assert spef_sta["worst_slack_ns"] == pytest.approx(-0.123)
    assert spef_sta["total_negative_slack_ns"] == pytest.approx(-0.456)
    assert spef_sta["setup_violation_count"] == 2
    assert spef_sta["hold_violation_count"] == 1
    assert spef_sta["nets_annotated"] == 3
    assert spef_sta["nets_total"] == 3
    assert spef_sta["spef_path"].endswith(".spef")
    assert os.path.isfile(spef_sta["spef_path"])

    # `klt extract --parasitics` ran against the merged routed GDS (never a
    # separate/second extraction target), with `--spef` wired to the same
    # path `spef_sta.spef_path` reports.
    assert len(extract_calls) == 1
    assert extract_calls[0]["path"] == report["gds_path"]
    assert extract_calls[0]["parasitics"] is True
    assert extract_calls[0]["spef_output"] == spef_sta["spef_path"]


# --------------------------------------------------------------------------- #
# Violation-count check families (issue #2741): the nominal-stage report and
# the post-route SPEF re-time share `place_and_route._violation_count_lines`,
# so both count recovery/removal and clock-gating violators alongside data
# setup/hold -- the same populations their WNS/TNS fields measure. Replayed
# from the real OpenROAD `26Q3-1510-g6cb3f2b704` captures
# `tests/test_post_route_sta.py` also parses.
# --------------------------------------------------------------------------- #

_CHECK_FAMILY_CAPTURES = json.loads(
    (
        Path(__file__).parent
        / "fixtures"
        / "sta_check_families"
        / "openroad_26Q3-1510_captures.json"
    ).read_text(encoding="utf-8")
)

_COMBINED_SETUP_REPORT = (
    "report_check_types -max_delay -recovery -clock_gating_setup -violators -format end"
)
_COMBINED_HOLD_REPORT = (
    "report_check_types -min_delay -removal -clock_gating_hold -violators -format end"
)


def _replayed_violation_region(scenario: str, script_text: str) -> list[str]:
    """The real captured setup/hold violator region for `scenario`,
    re-delimited with this module's markers -- the combined-command capture
    when the generated script requests the combined commands, else the
    legacy data-only capture (what the pinned engine prints for that Tcl)."""
    captured = _CHECK_FAMILY_CAPTURES["scenarios"][scenario]
    script_lines = script_text.splitlines()
    if _COMBINED_SETUP_REPORT in script_lines and _COMBINED_HOLD_REPORT in script_lines:
        text = (
            captured["stdout"]
            .replace("===KLT_STA_SETUP", "===KLT_SETUP")
            .replace("===KLT_STA_HOLD", "===KLT_HOLD")
        )
    else:
        text = (
            captured["legacy_stdout"]
            .replace(
                "===LEGACY_SETUP_BEGIN===", place_and_route._SETUP_VIOLATIONS_BEGIN
            )
            .replace("===LEGACY_SETUP_END===", place_and_route._SETUP_VIOLATIONS_END)
            .replace("===LEGACY_HOLD_BEGIN===", place_and_route._HOLD_VIOLATIONS_BEGIN)
            .replace("===LEGACY_HOLD_END===", place_and_route._HOLD_VIOLATIONS_END)
        )
    return text.splitlines()


def _with_replayed_violations(stdout: str, region: list[str]) -> str:
    """Swap the stub's own (empty) setup/hold marker region for `region`,
    leaving every other marker block the base stub emitted untouched."""
    lines = stdout.splitlines()
    begin = lines.index(place_and_route._SETUP_VIOLATIONS_BEGIN)
    end = lines.index(place_and_route._HOLD_VIOLATIONS_END)
    return "\n".join(lines[:begin] + region + lines[end + 1 :])


def _replay_check_family_capture(monkeypatch, scenario: str, *, script_suffix: str):
    """Wrap whatever `openroad` fake is already installed: for scripts
    ending in `script_suffix`, replace the setup/hold violator region with
    the real captured engine output for `scenario`."""
    base_fake_run = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        completed = base_fake_run(cmd, **kwargs)
        if cmd[:2] == ["openroad", "-version"] or not cmd[-1].endswith(script_suffix):
            return completed
        region = _replayed_violation_region(scenario, Path(cmd[-1]).read_text())
        return fake_completed(
            returncode=completed.returncode,
            stdout=_with_replayed_violations(completed.stdout, region),
            stderr=completed.stderr,
        )

    patch_openroad_run(monkeypatch, fake_run)


def test_pnr_violation_count_lines_request_every_check_family():
    assert place_and_route._violation_count_lines() == [
        f'puts "{place_and_route._SETUP_VIOLATIONS_BEGIN}"',
        _COMBINED_SETUP_REPORT,
        f'puts "{place_and_route._SETUP_VIOLATIONS_END}"',
        f'puts "{place_and_route._HOLD_VIOLATIONS_BEGIN}"',
        _COMBINED_HOLD_REPORT,
        f'puts "{place_and_route._HOLD_VIOLATIONS_END}"',
    ]


def test_spef_sta_script_reuses_check_family_violation_report():
    """The post-route SPEF re-time reuses the P&R helper rather than a
    third implementation, so it carries the same check families."""
    lines = place_and_route._spef_sta_script_lines(
        checkpoint_in="/tmp/x.odb",
        liberty_path="/tmp/x.lib",
        clock_port="clk",
        clock_period_ns=1.1,
        spef_path="/tmp/x.spef",
        net_names=["_019_"],
    )
    region = place_and_route._violation_count_lines()
    start = lines.index(region[0])
    assert lines[start : start + len(region)] == region


def test_nominal_stage_counts_removal_violations(tmp_path, monkeypatch):
    """Nominal-stage scope is unchanged (floorplan still reports no counts)
    but each place/cts/route stage's hold count now includes asynchronous
    removal violators."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _replay_check_family_capture(
        monkeypatch, "removal_only", script_suffix="_route.tcl"
    )
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["hold_violation_count"] == 2
    assert report["setup_violation_count"] == 0
    assert "hold_violation_count" not in report["stages"][0]
    # place/cts were not replayed: their counts stay the stub's own zeros.
    assert report["stages"][1]["hold_violation_count"] == 0
    assert report["stages"][3]["hold_violation_count"] == 2


def test_nominal_stage_counts_recovery_and_data_without_duplication(
    tmp_path, monkeypatch
):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _replay_check_family_capture(monkeypatch, "mixed_setup", script_suffix="_route.tcl")
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    # 3 data setup endpoints + 2 recovery endpoints, each counted once.
    assert report["setup_violation_count"] == 5
    assert report["hold_violation_count"] == 0


def test_post_route_spef_counts_removal_violations(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _replay_check_family_capture(
        monkeypatch, "removal_only", script_suffix="_route_spef.tcl"
    )
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)

    report = run_place_and_route(request_path)

    spef_sta = report["spef_sta"]
    assert spef_sta["hold_violation_count"] == 2
    assert spef_sta["setup_violation_count"] == 0
    # The nominal route stage (not replayed here) keeps its own count.
    assert report["hold_violation_count"] == 0


def test_post_route_spef_flags_unmatched_nets(tmp_path, monkeypatch):
    """Net-name correlation is explicitly checked and reported, not assumed
    (issue #948 scope item 3) -- a partial match still returns a usable
    `spef_sta` block, with the design-side shortfall stated plainly."""
    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(
        monkeypatch, nets_annotated=1, nets_total=3
    )
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["spef_sta"]["nets_annotated"] == 1
    assert report["spef_sta"]["nets_total"] == 3
    # ...and stated *in words*, not left as two integers a caller has to
    # notice on their own -- the "do not silently drop annotation on
    # unmatched nets" half of issue #948's own scope item 3.
    assert report["spef_sta"]["annotation_complete"] is False
    warning = report["spef_sta"]["annotation_warning"]
    assert warning is not None
    assert "1 of 3" in warning


def test_post_route_spef_annotation_complete_keys_on_the_design_side_ratio(
    tmp_path, monkeypatch
):
    """Issue #951: a run whose SPEF names every net the design has is a real
    -parasitics measurement even though the SPEF *also* carries hundreds of
    intra-standard-cell nodes the gate-level design never had -- so
    `annotation_complete` is keyed on `design_nets_annotated ==
    design_nets_total`, not on the SPEF-side ratio, which cannot reach 1 by
    construction."""
    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(
        monkeypatch,
        nets_annotated=458,
        nets_total=1199,
        design_nets_annotated=458,
        design_nets_total=458,
    )
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)

    spef_sta = run_place_and_route(request_path)["spef_sta"]

    assert (spef_sta["nets_annotated"], spef_sta["nets_total"]) == (458, 1199)
    assert (spef_sta["design_nets_annotated"], spef_sta["design_nets_total"]) == (
        458,
        458,
    )
    assert spef_sta["annotation_complete"] is True
    assert spef_sta["annotation_warning"] is None


def test_post_route_spef_extracts_with_def_derived_net_names(tmp_path, monkeypatch):
    """Issue #951's actual fix: the `klt extract` pass behind `spef_sta`
    names routed nets from the DEF net name the DEF->GDS merge left on their
    geometry (`def_net_names=True`), not from GDS text labels -- which the
    merge only emits for top-level pins, leaving every internal net under a
    synthesized name no OpenSTA net is called (measured `0` annotated on all
    three corpus designs when #948 shipped)."""
    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    extract_calls = _stub_run_extract_for_post_route_spef(monkeypatch)

    run_place_and_route(request_path)

    assert extract_calls[0]["def_net_names"] is True
    # This suite's own `_stub_openroad_success` writes a placeholder DEF with
    # no `PINS` section (issue #961's own fixtures never need a real one) --
    # `_def_pin_net_names` returns `None` for that, which is `run_extract`'s
    # own "no restriction" default, rather than an empty set that would
    # wrongly declare the design to have zero ports.
    assert extract_calls[0]["declared_pins"] is None


def _overlay_real_def_pins(monkeypatch, *, def_pins_text: str) -> None:
    """Wraps whatever ``place_and_route.subprocess.run`` fake is *currently*
    installed (call this *after* the other `_stub_openroad_success*` helpers
    below, not before -- each of those calls `_stub_openroad_success`
    internally and would otherwise reset this wrapper right back off):
    after the wrapped fake handles a call, overwrite any DEF it just wrote
    (the `"route"` stage's own placeholder `"fake def\\n"`) with
    ``def_pins_text`` -- a real ``PINS`` section -- so
    ``_post_route_spef_metrics``'s ``_def_pin_net_names`` parse (issue #961's
    defect-1 fix) has real DEF port declarations to read."""
    base_fake_run = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        result = base_fake_run(cmd, **kwargs)
        if cmd[:2] != ["openroad", "-version"]:
            script_path = cmd[-1]
            if not script_path.endswith("_route_corners.tcl"):
                def_path = _script_write_def_path(script_path)
                if def_path is not None:
                    Path(def_path).write_text(def_pins_text)
        return result

    patch_openroad_run(monkeypatch, fake_run)


def test_post_route_spef_declares_pins_from_def_pins_section(tmp_path, monkeypatch):
    """Issue #961 defect 1: with `def_net_names=True` every routed net now
    carries a real name, so without this fix `Netlist.make_top_level_pins()`
    would promote every one of them -- the written SPEF's `*PORTS`/`*P` list
    would wrongly declare all 537 of `gcd`'s routed nets top-level ports
    instead of just its actual I/O. The routed DEF's own `PINS` section is
    the ground truth for which nets are real design ports; `run_extract`
    must be called with exactly that set as `declared_pins`."""
    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _overlay_real_def_pins(
        monkeypatch,
        def_pins_text=(
            "PINS 3 ;\n"
            "- clk + NET clk + DIRECTION INPUT + USE SIGNAL\n"
            "  + LAYER met3 ( -70 -70 ) ( 70 70 )\n"
            "  + PLACED ( 1000 2000 ) N ;\n"
            "- req_val + NET req_val + DIRECTION INPUT + USE SIGNAL ;\n"
            "- resp_val + NET resp_val + DIRECTION OUTPUT + USE SIGNAL ;\n"
            "END PINS\n"
        ),
    )
    _stub_merge_def_to_gds(monkeypatch)
    extract_calls = _stub_run_extract_for_post_route_spef(monkeypatch)

    run_place_and_route(request_path)

    assert extract_calls[0]["declared_pins"] == frozenset(
        {"clk", "req_val", "resp_val"}
    )


def test_post_route_spef_passes_def_net_connections_from_nets_section(
    tmp_path, monkeypatch
):
    """Issue #961's own remaining scope (device-terminal `*CONN` pin
    correlation): the routed DEF's own `NETS` section is parsed via
    `extract.def_net_instance_pins` and threaded through to `run_extract`'s
    `def_net_connections` kwarg, so the written SPEF can wire real
    `*I <inst>:<pin>` connectivity into its RC network."""
    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _overlay_real_def_pins(
        monkeypatch,
        def_pins_text=(
            "NETS 1 ;\n    - net1 ( u1 A ) ( u2 Y ) + USE SIGNAL ;\nEND NETS\n"
        ),
    )
    _stub_merge_def_to_gds(monkeypatch)
    extract_calls = _stub_run_extract_for_post_route_spef(monkeypatch)

    run_place_and_route(request_path)

    assert extract_calls[0]["def_net_connections"] == {
        "net1": (("u1", "A"), ("u2", "Y"))
    }


def test_post_route_spef_zero_annotation_is_reported_not_hidden(tmp_path, monkeypatch):
    """The measured reality on the routed `gcd` corpus fixture today (`0 of
    981`, verified live against `openroad/orfs:latest` while implementing
    issue #948): `klt extract` names nets from GDS text labels, and the
    DEF->GDS merge labels top-level pins only, so no internal routed net's
    SPEF name resolves in the linked design. That case must still return a
    `spef_sta` block whose own fields say so plainly -- never a block that
    reads like a real-parasitics measurement."""
    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(
        monkeypatch,
        nets_annotated=0,
        nets_total=981,
        design_nets_annotated=0,
        design_nets_total=458,
    )
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)

    report = run_place_and_route(request_path)

    spef_sta = report["spef_sta"]
    assert spef_sta["nets_annotated"] == 0
    assert spef_sta["nets_total"] == 981
    assert spef_sta["design_nets_annotated"] == 0
    assert spef_sta["annotation_complete"] is False
    assert "0 of 458" in spef_sta["annotation_warning"]


def test_post_route_spef_full_annotation_sets_no_warning(tmp_path, monkeypatch):
    """The converse: a 100%-correlated run carries `annotation_complete:
    true` and a `null` warning, so the warning field is a real signal rather
    than boilerplate present on every response."""
    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(
        monkeypatch, nets_annotated=3, nets_total=3
    )
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["spef_sta"]["annotation_complete"] is True
    assert report["spef_sta"]["annotation_warning"] is None


# --------------------------------------------------------------------------- #
# `request.post_route_sdf` (issue #1002, survey section 4.3): `write_sdf`
# inside the same post-`read_spef` OpenSTA session, so a downstream
# `klt functional-verification --options.sdf` run re-simulates the design's
# own testbench with real routed delays.
# --------------------------------------------------------------------------- #


def test_post_route_sdf_omitted_leaves_sdf_path_null(tmp_path, monkeypatch):
    """The default is off, and the additive `sdf_path` member is `null` --
    `post_route_spef`'s own behaviour is unchanged by this feature's
    existence."""
    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["spef_sta"]["sdf_path"] is None
    script = (
        tmp_path / ".klt" / "place-and-route" / "pnr_gcd_route_spef.tcl"
    ).read_text()
    assert "write_sdf" not in script


def test_post_route_sdf_must_be_boolean(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, post_route_spef=True, post_route_sdf="yes"
    )
    with pytest.raises(PlaceAndRouteError, match="post_route_sdf must be a boolean"):
        run_place_and_route(request_path)


def test_post_route_sdf_requires_post_route_spef(tmp_path, monkeypatch):
    """A request error, not a silent no-op: an SDF written from a session fed
    by `estimate_parasitics -global_routing` would carry the coarse estimate's
    delays while looking exactly like a post-route measurement to every
    downstream simulation that annotates it."""
    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_sdf=True)
    with pytest.raises(
        PlaceAndRouteError, match="post_route_sdf requires request.post_route_spef"
    ):
        run_place_and_route(request_path)


def test_post_route_sdf_writes_and_reports_the_sdf(tmp_path, monkeypatch):
    """Opting in emits the `write_sdf` Tcl line into the *same* session that
    just ran `read_spef`, and reports the written path as `spef_sta.sdf_path`
    -- the artifact `klt functional-verification`'s `options.sdf` consumes."""
    request_path = _setup_success_env(
        tmp_path, monkeypatch, post_route_spef=True, post_route_sdf=True
    )
    _stub_openroad_success_with_post_route_spef(monkeypatch, writes_sdf=True)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)

    report = run_place_and_route(request_path)

    sdf_path = report["spef_sta"]["sdf_path"]
    assert sdf_path.endswith("gcd_route.sdf")
    assert os.path.isfile(sdf_path)
    script = (
        tmp_path / ".klt" / "place-and-route" / "pnr_gcd_route_spef.tcl"
    ).read_text()
    assert f"write_sdf -divider . -include_typ {sdf_path}" in script
    # The SPEF half is untouched -- this is one added line, not a new pass.
    assert report["spef_sta"]["spef_path"].endswith(".spef")


def test_post_route_sdf_missing_output_file_is_an_error(tmp_path, monkeypatch):
    """Fail loud rather than promise an artifact that is not there: a
    `sdf_path` a downstream run cannot open surfaces there as a *silent*
    zero-delay simulation (Icarus treats an unopenable SDF as a non-fatal
    `SDF WARNING` and `vvp` still exits 0)."""
    request_path = _setup_success_env(
        tmp_path, monkeypatch, post_route_spef=True, post_route_sdf=True
    )
    # `writes_sdf=False`: OpenSTA reports success but produces no file.
    _stub_openroad_success_with_post_route_spef(monkeypatch, writes_sdf=False)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)

    with pytest.raises(PlaceAndRouteError, match="wrote no SDF file"):
        run_place_and_route(request_path)


def test_post_route_spef_not_run_before_route_stage(tmp_path, monkeypatch):
    """`post_route_spef: true` has no effect on a run that never reaches the
    `"route"` stage -- there is no routed GDS to extract parasitics from
    yet, mirroring `gds_path`/`def_path`'s own pre-`"route"` `null`."""
    request_path = _setup_success_env(
        tmp_path, monkeypatch, target_stage="place", post_route_spef=True
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place"))

    report = run_place_and_route(request_path)

    assert report["stage_reached"] == "place"
    assert report["spef_sta"] is None


def test_cell_libraries_resolve_to_their_extract_decks():
    """Issues #4559/#5825: ASAP7 and both gf180mcu cell families (7t and 9t)
    are accepted at validation time; unknown libraries are refused loudly."""
    resolve = place_and_route._require_extract_deck_for_cell_library
    assert resolve("asap7sc7p5t_rvt") == "asap7"
    assert resolve("gf180mcu_fd_sc_mcu7t5v0") == "gf180mcu"
    assert resolve("gf180mcu_fd_sc_mcu9t5v0") == "gf180mcu"
    with pytest.raises(PlaceAndRouteError, match=r"supported: .*asap7sc7p5t_rvt"):
        resolve("nope")


def test_post_route_spef_unsupported_cell_library_raises(tmp_path, monkeypatch):
    """An unrecognised `cell_library` (no `_EXTRACT_DECK_FOR_CELL_LIBRARY`
    entry) fails loudly -- never a silent skip of the requested A/B pass."""
    monkeypatch.delitem(
        place_and_route._EXTRACT_DECK_FOR_CELL_LIBRARY, "sky130_fd_sc_hd"
    )
    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    with pytest.raises(
        PlaceAndRouteError, match="post_route_spef requires a known klt extract deck"
    ):
        run_place_and_route(request_path)


@pytest.mark.parametrize("flag", ["post_route_spef", "post_route_sdf"])
def test_post_route_spef_unsupported_cell_library_fails_before_engine(
    tmp_path, monkeypatch, flag
):
    """The refusal is raised at request validation, before any engine runs."""
    monkeypatch.delitem(
        place_and_route._EXTRACT_DECK_FOR_CELL_LIBRARY, "sky130_fd_sc_hd"
    )
    overrides = {"post_route_spef": True}
    overrides[flag] = True
    request_path = _setup_success_env(tmp_path, monkeypatch, **overrides)

    def engine_must_not_run(*args, **kwargs):
        raise AssertionError("engine invoked before request validation finished")

    patch_openroad_run(monkeypatch, engine_must_not_run)

    with pytest.raises(
        PlaceAndRouteError, match="post_route_spef requires a known klt extract deck"
    ):
        run_place_and_route(request_path)


def test_unsupported_cell_library_without_post_route_spef_is_accepted(
    tmp_path, monkeypatch
):
    monkeypatch.delitem(
        place_and_route._EXTRACT_DECK_FOR_CELL_LIBRARY, "sky130_fd_sc_hd"
    )
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)


# --------------------------------------------------------------------------- #
# `_def_pin_net_names` (issue #961 defect 1): the routed DEF's own `PINS`
# section, parsed for the design's genuine top-level port net names -- fed
# to `_post_route_spef_metrics`'s `run_extract` call as `declared_pins` so
# the written SPEF's `*PORTS`/`*P` list stops wrongly declaring every
# `def_net_names`-renamed routed net a top-level port.
# --------------------------------------------------------------------------- #


def test_def_pin_net_names_parses_a_real_pins_section(tmp_path):
    def_path = tmp_path / "top.def"
    def_path.write_text(
        "VERSION 5.8 ;\n"
        "DESIGN gcd ;\n"
        "PINS 3 ;\n"
        "- clk + NET clk + DIRECTION INPUT + USE SIGNAL\n"
        "  + LAYER met3 ( -70 -70 ) ( 70 70 )\n"
        "  + PLACED ( 1000 2000 ) N ;\n"
        "- req_val + NET req_val + DIRECTION INPUT + USE SIGNAL ;\n"
        "- resp_val + NET resp_val + DIRECTION OUTPUT + USE SIGNAL ;\n"
        "END PINS\n"
        "END DESIGN\n"
    )
    assert place_and_route._def_pin_net_names(str(def_path)) == frozenset(
        {"clk", "req_val", "resp_val"}
    )


def test_def_pin_net_names_uses_net_clause_when_pin_name_differs(tmp_path):
    """A bus pin's own name can legitimately differ from the net it
    connects to -- the `+ NET <netName>` clause, when present, is what
    `klt extract`'s own net names will match, so it (not the pin name) is
    what belongs in `declared_pins`."""
    def_path = tmp_path / "top.def"
    def_path.write_text(
        "PINS 1 ;\n- data_pin[0] + NET data_bus[0] + DIRECTION INPUT ;\nEND PINS\n"
    )
    assert place_and_route._def_pin_net_names(str(def_path)) == frozenset(
        {"data_bus[0]"}
    )


def test_def_pin_net_names_falls_back_to_pin_name_without_net_clause(tmp_path):
    def_path = tmp_path / "top.def"
    def_path.write_text("PINS 1 ;\n- clk + DIRECTION INPUT ;\nEND PINS\n")
    assert place_and_route._def_pin_net_names(str(def_path)) == frozenset({"clk"})


def test_def_pin_net_names_none_when_no_pins_section(tmp_path):
    """This suite's own placeholder DEF fixtures (`"fake def\\n"``) and any
    genuinely malformed/non-DEF file alike -- `None`, never an empty set, so
    the caller never mistakes "could not determine" for "this design
    declares zero ports"."""
    def_path = tmp_path / "top.def"
    def_path.write_text("fake def\n")
    assert place_and_route._def_pin_net_names(str(def_path)) is None


def test_def_pin_net_names_none_when_pins_section_is_empty(tmp_path):
    """A present-but-empty (or unparseable) `PINS` section is a parse
    failure, not a real design with no I/O -- anything that reached
    `_post_route_spef_metrics` has at least the required
    `constraints.clock_port`. `None` keeps `run_extract` unrestricted rather
    than demoting every net."""
    def_path = tmp_path / "top.def"
    def_path.write_text("DESIGN gcd ;\nPINS 0 ;\nEND PINS\nEND DESIGN\n")
    assert place_and_route._def_pin_net_names(str(def_path)) is None


def test_def_pin_net_names_none_when_file_missing(tmp_path):
    assert place_and_route._def_pin_net_names(str(tmp_path / "missing.def")) is None


def test_tcl_net_list_brace_quotes_each_name():
    assert _paths.tcl_net_list(["A", "B|C", "clk"]) == "{A} {B|C} {clk}"


def test_spef_sta_script_embeds_net_names_unescaped_in_the_generated_tcl():
    """The generated Tcl carries each name exactly as given (issue #951) --
    the check is only honest if `get_nets` sees the real net's own name, not
    a backslash-mangled one that matches nothing. A prior version of this
    code backslash-escaped `get_nets`'s glob metacharacters; because
    `tcl_net_list` brace-quotes each name and Tcl brace-quoting performs no
    backslash substitution, that escaping reached `get_nets` as literal
    backslash characters and matched nothing -- invisible while #948's
    baseline correlation was 0%, and a live-reproduced bug the moment real
    names started matching."""
    lines = place_and_route._spef_sta_script_lines(
        checkpoint_in="/tmp/x.odb",
        liberty_path="/tmp/x.lib",
        clock_port="clk",
        clock_period_ns=1.1,
        spef_path="/tmp/x.spef",
        net_names=["a_in[13]", "_019_"],
    )
    net_list_line = next(line for line in lines if line.startswith("set klt_spef_nets"))
    assert "{a_in[13]}" in net_list_line
    assert "{_019_}" in net_list_line
    assert "\\" not in net_list_line
    # The correlation check runs *before* `read_spef`, so a `read_spef`
    # failure can never also swallow the check.
    assert lines.index(f'puts "{place_and_route._SPEF_NET_CHECK_END}"') < lines.index(
        "read_spef /tmp/x.spef"
    )


def test_spef_sta_script_also_counts_coverage_of_the_designs_own_nets():
    """Issue #951: the SPEF-side ratio alone cannot reach 1 -- flat
    extraction yields each standard cell's internal nodes, which a
    gate-level linked design has no counterpart for -- so the script also
    walks the *design's* nets and counts how many the SPEF names, which is
    the ratio `annotation_complete` is keyed on."""
    lines = place_and_route._spef_sta_script_lines(
        checkpoint_in="/tmp/x.odb",
        liberty_path="/tmp/x.lib",
        clock_port="clk",
        clock_period_ns=1.1,
        spef_path="/tmp/x.spef",
        net_names=["_019_"],
    )
    script = "\n".join(lines)
    assert "foreach klt_design_net [get_nets -quiet *]" in script
    assert "get_full_name $klt_design_net" in script
    assert 'puts "$klt_design_annotated $klt_design_total"' in script


def test_spef_sta_script_omits_write_sdf_unless_requested():
    """Byte-identical to the pre-#1002 script when `post_route_sdf` is off --
    the whole feature is one conditional line."""
    lines = place_and_route._spef_sta_script_lines(
        checkpoint_in="/tmp/x.odb",
        liberty_path="/tmp/x.lib",
        clock_port="clk",
        clock_period_ns=1.1,
        spef_path="/tmp/x.spef",
        net_names=["_019_"],
    )
    assert not any(line.startswith("write_sdf") for line in lines)


def test_spef_sta_script_writes_sdf_immediately_after_read_spef():
    """Survey section 4.3's own sequencing: the SDF must be written *after*
    section 4.1's `read_spef`, so its delays reflect the real extracted
    routed parasitics rather than the `estimate_parasitics -global_routing`
    estimate -- and before any report command, so nothing can sit between the
    parasitics and the delays derived from them."""
    lines = place_and_route._spef_sta_script_lines(
        checkpoint_in="/tmp/x.odb",
        liberty_path="/tmp/x.lib",
        clock_port="clk",
        clock_period_ns=1.1,
        spef_path="/tmp/x.spef",
        net_names=["_019_"],
        sdf_path="/tmp/gcd_route.sdf",
    )
    write_index = next(
        index for index, line in enumerate(lines) if line.startswith("write_sdf")
    )
    assert lines[write_index - 1] == "read_spef /tmp/x.spef"
    # `-divider .` (a Verilog simulator's hierarchy separator, not OpenSTA's
    # own `/` default) and `-include_typ` (Icarus's default `-T typ` selects
    # the triplet's typ member, which OpenSTA leaves empty by default) are
    # both load-bearing for the SDF to be consumable at all.
    assert lines[write_index] == "write_sdf -divider . -include_typ /tmp/gcd_route.sdf"
    assert write_index < next(
        index
        for index, line in enumerate(lines)
        if line.startswith("report_worst_slack_metric")
    )


def _count_spef_nets_annotated(stdout: str):
    """Call the shared, `_paths.py`-hosted implementation (issue #1703) with
    `place_and_route.py`'s own marker constants bound, mirroring how
    `place_and_route_sta.py` itself calls it."""
    return _paths.count_spef_nets_annotated(
        stdout,
        begin=place_and_route._SPEF_NET_CHECK_BEGIN,
        end=place_and_route._SPEF_NET_CHECK_END,
        pattern=place_and_route._SPEF_NET_CHECK_RE,
    )


def test_count_spef_nets_annotated_parses_marker_block():
    stdout = "\n".join(
        [
            "some preamble",
            place_and_route._SPEF_NET_CHECK_BEGIN,
            "7 10",
            "4 4",
            place_and_route._SPEF_NET_CHECK_END,
            "trailer",
        ]
    )
    assert _count_spef_nets_annotated(stdout) == (7, 10, 4, 4)


def test_count_spef_nets_annotated_defensive_when_markers_missing():
    assert _count_spef_nets_annotated("no markers here") is None


def test_stubbed_target_stage_place_reports_null_route_drc_violation_count(
    tmp_path, monkeypatch
):
    """A run that never reaches the `"route"` stage -- `detailed_route`
    never ran, so there is no `-output_drc` report to parse -- reports
    `route_drc_violation_count` as `null` (absent from the top level, via
    `_TOP_LEVEL_METRIC_KEYS`'s `.get` degrade), mirroring
    `antenna_violation_count`'s own pre-`"route"` `null` (issue #938)."""
    request_path = _setup_success_env(tmp_path, monkeypatch, target_stage="place")
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place"))

    report = run_place_and_route(request_path)

    assert report["stage_reached"] == "place"
    assert report["route_drc_violation_count"] is None
    assert "route_drc_violation_count" not in report["stages"][-1]


def test_count_route_drc_violations_counts_violation_type_lines(tmp_path):
    """`_count_route_drc_violations` counts one occurrence of the literal
    `"violation type: "` header line per violation entry -- the exact
    format confirmed live via `strings` against a real
    `openroad/orfs:latest` build's `openroad` binary (issue #938), not
    guessed from documentation."""
    report_path = tmp_path / "route_drc.rpt"
    report_path.write_text(
        "violation type: Metal Short\n"
        "\tsrcs:\n net: net0\n"
        "\tbbox = ( 0.0, 0.0 ) - ( 0.1, 0.1 )\nLayer: met1\n"
        "violation type: Metal Short\n"
        "\tsrcs:\n net: net1\n"
        "\tbbox = ( 0.2, 0.2 ) - ( 0.3, 0.3 )\nLayer: met2\n"
    )
    assert place_and_route._count_route_drc_violations(str(report_path)) == 2


def test_count_route_drc_violations_zero_on_empty_report(tmp_path):
    """A 0-byte `-output_drc` report -- what a real, DRC-clean
    `detailed_route` run writes -- is a confirmed-zero count, not `None`."""
    report_path = tmp_path / "route_drc.rpt"
    report_path.write_text("")
    assert place_and_route._count_route_drc_violations(str(report_path)) == 0


def test_count_route_drc_violations_none_when_report_missing(tmp_path):
    """`_count_route_drc_violations` returns `None` (never `0`) when the
    report file itself cannot be read -- keeps a genuinely missing signal
    distinguishable from a confirmed-zero violation count, mirroring
    `_count_antenna_violations`'s own `None` sentinel."""
    missing_path = tmp_path / "does_not_exist.rpt"
    assert place_and_route._count_route_drc_violations(str(missing_path)) is None


def test_stubbed_full_route_with_macro_emits_read_lef_and_place_macro(
    tmp_path, monkeypatch
):
    """Issue #438: a declared `request.macros` entry must (a) `read_lef` the
    macro before `read_verilog`/`link_design`, and (b) `place_macro` it at
    the declared location -- both inside the floorplan stage script, per
    `place_macro`'s own real-OpenROAD-verified usage (this module's
    docstring "Hard-macro placement" section)."""
    macro_lef = tmp_path / "analog_block.lef"
    _write_macro_lef(macro_lef, "analog_block")

    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        macros=[
            {
                "instance": "u_analog",
                "lef": "analog_block.lef",
                "x_um": 12.5,
                "y_um": 3.0,
                "orientation": "MX",
            }
        ],
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    # `cell`/`lib`/`halo` (#2635) and `keepout` (#5313) are additive per-entry
    # fields: the master name plus the newly-accepted request fields, `null`
    # here because this request declares none of them.
    assert report["macros"] == [
        {
            "instance": "u_analog",
            "lef": str(macro_lef),
            "x_um": 12.5,
            "y_um": 3.0,
            "orientation": "MX",
            "cell": "analog_block",
            "lib": None,
            "halo": None,
            "keepout": None,
        }
    ]

    floorplan_script = os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        "pnr_gcd_floorplan.tcl",
    )
    lines = _script_lines(floorplan_script)
    assert f"read_lef {macro_lef}" in lines
    read_lef_idx = lines.index(f"read_lef {macro_lef}")
    read_verilog_idx = next(
        i for i, ln in enumerate(lines) if ln.startswith("read_verilog")
    )
    assert read_lef_idx < read_verilog_idx

    place_macro_line = (
        "place_macro -macro_name {u_analog} -location {12.5 3.0} -orientation MX -exact"
    )
    assert place_macro_line in lines
    link_design_idx = next(
        i for i, ln in enumerate(lines) if ln.startswith("link_design")
    )
    make_tracks_idx = lines.index("make_tracks")
    place_macro_idx = lines.index(place_macro_line)
    assert link_design_idx < place_macro_idx < make_tracks_idx


def test_stubbed_no_macros_field_emits_no_place_macro_lines(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["macros"] == []
    floorplan_script = os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        "pnr_gcd_floorplan.tcl",
    )
    lines = _script_lines(floorplan_script)
    assert not any("place_macro" in line for line in lines)


def test_stubbed_target_stage_place_partial_success(tmp_path, monkeypatch):
    """A `target_stage: "place"` request that completes placement is a
    successful (exit 0) response with `def_path`/`gds_path`/`verilog_path`
    all `null` by design -- contract spike section 5's "Partial-completion
    design"."""
    request_path = _setup_success_env(tmp_path, monkeypatch, target_stage="place")
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place"))
    merge_calls = _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "place"
    assert report["def_path"] is None
    assert report["gds_path"] is None
    assert report["verilog_path"] is None
    # No merge ran, so neither merge-derived additive field has a value to
    # report (issue #1029's `layer_map`, issue #1488's `def_net_names`).
    assert report["layer_map"] is None
    assert report["def_net_names"] is None
    assert len(merge_calls) == 0
    assert [stage["name"] for stage in report["stages"]] == ["floorplan", "place"]
    # place-stage metrics are present at top level (the last completed
    # stage), even though routing never ran.
    assert report["wirelength_um"] == 7852.26
    assert report["worst_slack_ns"] == pytest.approx(-1.9939)
    # `antenna_violation_count` is `null` before the `route` stage runs --
    # the route stage is where `repair_antennas`/`check_antennas` live.
    assert report["antenna_violation_count"] is None
    # `clock_skew_ns` is `null` before the `cts` stage runs -- no clock tree
    # exists yet at `"place"` (issue #783).
    assert report["clock_skew_ns"] is None
    # Issue #1826: `nominal_hold_slack_ns` populates from `"place"` onward,
    # same as `worst_slack_ns`/`hold_violation_count`, even though routing
    # never ran.
    assert report["nominal_hold_slack_ns"] == pytest.approx(0.42011)
    # Issue #1826 (gap 1): `unrouted_def_path` points at the deterministic
    # `<hdl_toplevel>.place.def` `_stage_script_lines`'s own `"place"`
    # branch already writes unconditionally (originally internal-only per
    # issue #785) -- populated because `target_stage` itself is `"place"`.
    expected_place_def = os.path.join(
        os.path.dirname(request_path), ".klt", "place-and-route", "gcd.place.def"
    )
    assert report["unrouted_def_path"] == expected_place_def
    assert os.path.isfile(report["unrouted_def_path"])


def test_stubbed_target_stage_cts_reports_unrouted_def_path(tmp_path, monkeypatch):
    """Issue #1826 (gap 1): a `target_stage: "cts"` run gets its own
    post-CTS, still-unrouted DEF via `unrouted_def_path` -- the `"cts"`
    stage's own `write_def` call, newly added by this issue (`"place"`'s
    own DEF is a different, earlier artifact, not reused here)."""
    request_path = _setup_success_env(tmp_path, monkeypatch, target_stage="cts")
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place", "cts"))

    report = run_place_and_route(request_path)

    assert report["stage_reached"] == "cts"
    assert report["def_path"] is None
    expected_cts_def = os.path.join(
        os.path.dirname(request_path), ".klt", "place-and-route", "gcd.cts.def"
    )
    assert report["unrouted_def_path"] == expected_cts_def
    assert os.path.isfile(report["unrouted_def_path"])
    assert report["nominal_hold_slack_ns"] == pytest.approx(0.31882)


def test_stubbed_target_stage_floorplan_only(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, target_stage="floorplan", constraints=None, io=None
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    report = run_place_and_route(request_path)

    assert report["stage_reached"] == "floorplan"
    assert len(report["stages"]) == 1
    assert report["wirelength_um"] is None
    assert report["fmax_mhz"] is None
    assert report["setup_violation_count"] is None
    assert report["def_path"] is None
    assert report["gds_path"] is None
    assert report["verilog_path"] is None
    # Issue #1826: neither the pre-route DEF nor the nominal hold slack
    # exists yet at `"floorplan"` -- no placement, no DEF write.
    assert report["unrouted_def_path"] is None
    assert report["nominal_hold_slack_ns"] is None


def test_stubbed_engine_failure_mid_stage(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch)

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-771-gdeadbeef \n")
        script_path = cmd[-1]
        stage = _stage_from_script_path(script_path)
        if stage == "floorplan":
            checkpoint_out = _script_write_db_path(script_path)
            Path(checkpoint_out).write_text("fake odb\n")
            with open(cmd[-2], "w", encoding="utf-8") as handle:
                json.dump({**_CLOCK_METRICS, **_STAGE_METRICS["floorplan"]}, handle)
            return fake_completed(returncode=0)
        return fake_completed(
            returncode=1, stderr="[ERROR PPL-0001] no valid pin placement found\n"
        )

    patch_openroad_run(monkeypatch, fake_run)

    with pytest.raises(
        PlaceAndRouteError, match=r"openroad 'place' stage failed:.*PPL-0001"
    ):
        run_place_and_route(request_path)


# --------------------------------------------------------------------------- #
# Power-delivery audit -- `power.placed` + `warnings` (issue #2086)
# --------------------------------------------------------------------------- #


_LOGIC_ONLY_DEF = _fake_def(
    masters={"sky130_fd_sc_hd__nand2_1": 4, "sky130_fd_sc_hd__dfxtp_1": 2}
)

#: What a `request.power`-less run *actually* writes on the library whose
#: row-rail fallback (issue #1442) runs anyway: `gf180mcu_fd_sc_mcu9t5v0` has
#: no `_ROW_RAIL_STRAP` entry, so nothing draws rails and nothing calls
#: `filler_placement` -- logic cells only, no `SPECIALNETS` section at all.
#: This is the shape issue #2086 was reported from (a real
#: `gf180mcu_fd_sc_mcu7t5v0` run).
_GF180MCU_LOGIC_ONLY_DEF = _fake_def(
    masters={
        "gf180mcu_fd_sc_mcu9t5v0__nand2_1": 4,
        "gf180mcu_fd_sc_mcu9t5v0__dffq_1": 2,
    }
)

#: What a `request.power`-less `"route"` run on `sky130_fd_sc_hd` actually
#: writes: the row-rail fallback (issue #1442) draws real `SPECIALNETS`
#: VPWR/VGND `FOLLOWPIN` rails and drives the same `"route"`-stage
#: `filler_placement` call -- but no tapcells, no `STRIPE` straps and no PDN
#: vias, because no PDN was requested. Any fixture claiming that path emits
#: *nothing* would pin behaviour the code cannot produce.
_ROW_RAIL_FALLBACK_DEF = _fake_def(
    masters={
        "sky130_fd_sc_hd__nand2_1": 4,
        "sky130_fd_sc_hd__dfxtp_1": 2,
        "sky130_fd_sc_hd__fill_1": 3,
        "sky130_fd_sc_hd__fill_2": 2,
    },
    special_nets=(("VPWR", 6, 0, 0), ("VGND", 6, 0, 0)),
)

#: A DEF from a power-complete run: tapcells, fillers, and a VPWR/VGND
#: grid with rails, straps and vias. `VPWR`/`VGND` are `sky130_fd_sc_hd`'s
#: own pin names (and the row-rail fallback's nets), not `request.power`'s
#: `"VDD"`/`"VSS"` defaults -- the power-bearing tests below request them
#: explicitly so the request and this fixture agree.
_POWER_COMPLETE_DEF = _fake_def(
    masters={
        "sky130_fd_sc_hd__nand2_1": 4,
        "sky130_fd_sc_hd__tapvpwrvgnd_1": 3,
        "sky130_fd_sc_hd__fill_1": 5,
        "sky130_fd_sc_hd__fill_8": 2,
    },
    special_nets=(("VPWR", 6, 4, 2), ("VGND", 6, 4, 2)),
)


def test_power_audit_counts_component_records_per_master():
    counts = power_audit.parse_def_component_masters(_POWER_COMPLETE_DEF)
    assert counts == {
        "sky130_fd_sc_hd__nand2_1": 4,
        "sky130_fd_sc_hd__tapvpwrvgnd_1": 3,
        "sky130_fd_sc_hd__fill_1": 5,
        "sky130_fd_sc_hd__fill_8": 2,
    }


def test_power_audit_component_masters_none_without_a_components_section():
    """Issue #2086's central distinction: a file that carries no
    `COMPONENTS` section yields `None` ("cannot tell"), never `{}` ("zero
    instances"). A caller that conflated the two would report a fabricated
    `0 tapcells` for an unreadable artifact -- exactly the "answering when
    it cannot" failure this audit exists to prevent."""
    assert power_audit.parse_def_component_masters("fake def\n") is None
    assert power_audit.parse_def_component_masters("COMPONENTS 0 ;\n") == {}


def test_power_audit_component_masters_none_when_the_declared_count_disagrees():
    """A `COMPONENTS 99 ;` header with three records and no `END
    COMPONENTS` is a truncated/malformed section, not a measurement: the
    records that were never read would otherwise be reported as a measured
    zero (e.g. "0 filler cells") for a design that has them. The section
    boundary also stops the scan, so the `SPECIALNETS` records that follow
    are never miscounted as component instances."""
    text = "\n".join(
        [
            "COMPONENTS 99 ;",
            "- inst_0 sky130_fd_sc_hd__nand2_1 + PLACED ( 0 0 ) N ;",
            "- inst_1 sky130_fd_sc_hd__nand2_1 + PLACED ( 10 0 ) N ;",
            "SPECIALNETS 2 ;",
            "- VPWR ( * VPWR )",
            "  + USE POWER",
            "  ;",
            "- VGND ( * VGND )",
            "  + USE GROUND",
            "  ;",
            "END SPECIALNETS",
            "END DESIGN",
            "",
        ]
    )
    assert power_audit.parse_def_component_masters(text) is None


def test_power_audit_component_masters_measured_when_every_record_is_present():
    """The lenient half of the same rule: a file whose declared records
    were all read is a complete measurement even if `END COMPONENTS` never
    arrived -- the missing terminator costs no information."""
    text = "COMPONENTS 1 ;\n- inst_0 sky130_fd_sc_hd__nand2_1 + PLACED ( 0 0 ) N ;\n"
    assert power_audit.parse_def_component_masters(text) == {
        "sky130_fd_sc_hd__nand2_1": 1
    }


def test_power_audit_one_routed_supply_is_not_a_complete_grid(tmp_path):
    """A `SPECIALNETS` entry that exists but carries no rails, no straps
    and no vias is a name, not a grid: grading the structure checks as a
    *sum* across both supplies let a fully-routed VPWR mask an unrouted
    VGND and report `complete`. Each expected supply is graded on its own,
    and the warning names the deficient net."""
    def_path = _write(
        tmp_path / "one_supply.def",
        _fake_def(
            masters={
                "sky130_fd_sc_hd__nand2_1": 4,
                "sky130_fd_sc_hd__tapvpwrvgnd_1": 3,
                "sky130_fd_sc_hd__fill_1": 5,
            },
            special_nets=(("VPWR", 6, 4, 2), ("VGND", 0, 0, 0)),
        ),
    )

    placed = power_audit.audit_power_delivery(
        def_path=def_path,
        unavailable_reason=None,
        tapcell_master="sky130_fd_sc_hd__tapvpwrvgnd_1",
        endcap_master=None,
        filler_masters=("sky130_fd_sc_hd__fill_1",),
        power_net="VPWR",
        ground_net="VGND",
        expect_fillers=True,
    )

    assert placed["status"] == "partial"
    assert placed["missing"] == [
        "followpin_segments",
        "stripe_segments",
        "pdn_vias",
    ]

    warning = power_audit.power_delivery_warnings(placed, power_requested=True)[0]
    assert "on special net(s) VGND" in warning


def test_power_audit_parses_rails_straps_and_vias_per_special_net():
    nets = power_audit.parse_def_special_nets(_POWER_COMPLETE_DEF)
    assert [net["name"] for net in nets] == ["VPWR", "VGND"]
    for net in nets:
        assert net["followpin_segments"] == 6
        assert net["stripe_segments"] == 4
        # Two of the four strap statements carry a via instance; the
        # `+ USE POWER` attribute and the `( * VPWR )` connection group
        # must not be miscounted as one.
        assert net["vias"] == 2
        assert net["use"] == "POWER"
        assert sorted(net["stripe_layers"]) == ["met1", "met4"]


def test_power_audit_no_specialnets_section_is_zero_special_nets():
    """DEF omits empty sections entirely, so a `COMPONENTS`-bearing file
    with no `SPECIALNETS` section really does have no power grid -- unlike
    a missing `COMPONENTS` section, this one *is* a measured zero."""
    assert power_audit.parse_def_special_nets(_LOGIC_ONLY_DEF) == []


#: A DEF cut off mid-record: `VSS`'s last wiring statement stops at its
#: `+ SHAPE STRIPE` header, with no routing points, no terminating `;` and
#: no `END SPECIALNETS`. Counting that bare header as a placed strap (and
#: the short read as a measurement) would report a truncated file as a
#: `complete` grid -- the same "answering when it cannot" failure the
#: `COMPONENTS` gate exists to prevent.
_TRUNCATED_SPECIALNETS_DEF = """VERSION 5.8 ;
DESIGN gcd ;
COMPONENTS 3 ;
- t1 sky130_fd_sc_hd__tapvpwrvgnd_1 + PLACED ( 0 0 ) N ;
- f1 sky130_fd_sc_hd__fill_1 + PLACED ( 10 0 ) N ;
- n1 sky130_fd_sc_hd__nand2_1 + PLACED ( 20 0 ) N ;
END COMPONENTS
SPECIALNETS 2 ;
- VPWR ( * VPWR )
  + ROUTED met1 10 + SHAPE FOLLOWPIN ( 0 0 ) ( 10 0 ) via_M1M4_PDN
    NEW met4 10 + SHAPE STRIPE ( 0 0 ) ( 0 100 ) via_M1M4_PDN
  + USE POWER
  ;
- VGND + USE GROUND
  + ROUTED met1 10 + SHAPE FOLLOWPIN ( 0 20 ) ( 10 20 ) via_M1M4_PDN
    NEW met4 10 + SHAPE STRIPE
"""

#: The positive control for the fixture above: the same two nets, with the
#: final strap's coordinates, its `;` and `END SPECIALNETS` restored.
_COMPLETE_SPECIALNETS_DEF = _TRUNCATED_SPECIALNETS_DEF.replace(
    "    NEW met4 10 + SHAPE STRIPE\n",
    "    NEW met4 10 + SHAPE STRIPE ( 0 20 ) ( 0 120 ) via_M1M4_PDN\n"
    "  ;\nEND SPECIALNETS\nEND DESIGN\n",
)


def test_power_audit_truncated_specialnets_section_is_not_a_measurement():
    """A file that stops mid-record is unknown evidence, not a smaller
    grid: the scan returns `None` (which the audit reports as
    `evidence: "unavailable"`), and the unfinished `+ SHAPE STRIPE` header
    is never counted as a placed strap."""
    assert power_audit.parse_def_special_nets(_TRUNCATED_SPECIALNETS_DEF) is None
    # The control proves the rejection is about the truncation, not about
    # this grid's shape: the same two nets, terminated, measure cleanly.
    nets = power_audit.parse_def_special_nets(_COMPLETE_SPECIALNETS_DEF)
    assert [net["name"] for net in nets] == ["VPWR", "VGND"]
    assert all(net["followpin_segments"] == 1 for net in nets)
    assert all(net["stripe_segments"] == 1 for net in nets)


def test_power_audit_specialnets_count_must_match_its_header():
    """`SPECIALNETS 99 ;` followed by two records is a malformed section:
    the 97 records nobody read would otherwise be reported as a measured
    grid of exactly two."""
    miscounted = _COMPLETE_SPECIALNETS_DEF.replace(
        "SPECIALNETS 2 ;", "SPECIALNETS 99 ;"
    )
    assert power_audit.parse_def_special_nets(miscounted) is None


def test_power_audit_truncated_specialnets_grades_unavailable_not_complete(tmp_path):
    """End to end: the truncated DEF must not satisfy the complete-grid gate
    (counts `null`, `status` `"unknown"`, the run warned), and that gate's
    prose names the DEF by file name, never its host path (issue #6146)."""
    unreadable = str(tmp_path / "gone.def")  # never written
    truncated = _write(tmp_path / "truncated.def", _TRUNCATED_SPECIALNETS_DEF)
    no_components = _write(tmp_path / "empty.def", "VERSION 5.8 ;\nEND DESIGN\n")
    kwargs = dict(
        unavailable_reason=None,
        tapcell_master="sky130_fd_sc_hd__tapvpwrvgnd_1",
        endcap_master=None,
        filler_masters=("sky130_fd_sc_hd__fill_1",),
        power_net="VPWR",
        ground_net="VGND",
        expect_fillers=True,
    )
    for def_path in (unreadable, truncated, no_components):
        placed = power_audit.audit_power_delivery(def_path=def_path, **kwargs)
        assert placed["evidence"] == "unavailable"
        assert placed["status"] == "unknown"
        assert placed["special_nets"] is None
        assert placed["tapcells"] is None
        assert placed["def_path"] == def_path  # field keeps the full path (#6146)
        prose = [placed["unavailable_reason"]]
        prose += power_audit.power_delivery_warnings(placed, power_requested=True)
        prose += power_audit.power_delivery_warnings(placed, power_requested=False)
        for text in prose:
            assert str(tmp_path) not in text, text
        assert f"'{os.path.basename(def_path)}'" in placed["unavailable_reason"]
        if def_path == truncated:  # the truncated case alone names this gate
            assert "SPECIALNETS" in placed["unavailable_reason"]
            assert power_audit.power_delivery_warnings(placed, power_requested=True)
    # The same DEF with its final record terminated *is* a measurement.
    complete = power_audit.audit_power_delivery(
        def_path=_write(tmp_path / "complete.def", _COMPLETE_SPECIALNETS_DEF), **kwargs
    )
    assert complete["evidence"] == "def"
    assert complete["status"] == "complete"
    assert complete["missing"] == []


def test_stubbed_route_without_power_reports_measured_zeros_and_warns(
    tmp_path, monkeypatch
):
    """Issue #2086, the reported trap, on the library it was reported from:
    `gf180mcu_fd_sc_mcu9t5v0` has no row-rail fallback entry, so a run with
    no `request.power` really does complete carrying **no tapcells, no PDN
    and no fillers**. The response must say so in numbers a caller can
    read, and warn loudly -- not merely fail to complain."""
    request_path = _setup_gf180mcu_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch, def_text=_GF180MCU_LOGIC_ONLY_DEF)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["power"]["row_rail"]["emitted"] is False
    placed = report["power"]["placed"]
    assert placed["evidence"] == "def"
    assert placed["status"] == "absent"
    assert placed["components"] == 6
    assert placed["tapcells"] == 0
    assert placed["endcaps"] == 0
    assert placed["fillers"] == 0
    assert placed["special_nets"] == []
    assert placed["missing"] == [
        "tapcells",
        "endcaps",
        "fillers",
        "special_nets",
        "followpin_segments",
        "stripe_segments",
        "pdn_vias",
    ]

    assert len(_non_layer_map_warnings(report)) == 1
    warning = _non_layer_map_warnings(report)[0]
    assert "request.power was omitted" in warning
    assert "0 tapcell(s)" in warning
    assert "0 filler cell(s)" in warning
    assert "0 STRIPE strap segment(s)" in warning
    # Only *this* shape -- measured zeros across the board -- earns the
    # flat "no power delivery ... and no fill" prose.
    assert "no substrate/well taps and no fill" in warning
    assert "not a signoff result" in warning
    # Issue #1985: no fallback fired (`row_rail.emitted` is `False` on
    # gf180mcu -- no `_ROW_RAIL_STRAP` entry), so no row-rail caveat
    # either; the omitted-power warning is the whole array.
    assert report["power"]["row_rail"]["emitted"] is False
    assert not any("row_rail" in w for w in report["warnings"])


def test_stubbed_route_without_power_on_sky130_describes_the_row_rail_fallback(
    tmp_path, monkeypatch
):
    """The default code path, measured honestly. On `sky130_fd_sc_hd` at
    `"route"` an omitted `request.power` still runs the row-rail fallback
    (issue #1442): real VPWR/VGND `FOLLOWPIN` rails and a real
    `filler_placement` call, but no tapcells, no straps and no PDN vias.
    The warning must describe *that* -- a fixed "no filler cells ... no
    fill" template would contradict its own parenthetical counts, which is
    the exact unmeasured-claim defect issue #2086 exists to remove. Issue
    #1985 adds the second entry: the row-rail caveat, stating in the
    artifact itself that rails-plus-fillers is not PDN-complete."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch, def_text=_ROW_RAIL_FALLBACK_DEF)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["power"]["row_rail"]["emitted"] is True
    placed = report["power"]["placed"]
    assert placed["evidence"] == "def"
    assert placed["status"] == "partial"
    assert placed["tapcells"] == 0
    assert placed["fillers"] == 5
    assert [net["name"] for net in placed["special_nets"]] == ["VPWR", "VGND"]
    assert placed["missing"] == ["tapcells", "stripe_segments", "pdn_vias"]

    # Two entries now: the measured omitted-power warning (issue #2086),
    # then the row-rail caveat (issue #1985).
    assert len(_non_layer_map_warnings(report)) == 2
    warning = _non_layer_map_warnings(report)[0]
    assert "request.power was omitted" in warning
    # Measured, and therefore true: what the fallback did *not* place.
    assert "tapcell instances" in warning
    assert "STRIPE strap segments" in warning
    assert "PDN vias" in warning
    assert "5 filler cell(s)" in warning
    assert "12 FOLLOWPIN rail segment(s)" in warning
    assert "not a signoff result" in warning
    # Never the unmeasured claim: the DEF this path writes has both.
    assert "no fill" not in warning
    assert "no filler cell" not in warning

    # Issue #1985: the caveat is a separate entry, so each string stays
    # true to its own evidence -- the measured warning above never has to
    # claim "no rails", and this one states the structural fact (horizontal
    # rails only) that makes the grid incomplete even with every count
    # nonzero.
    caveat = report["warnings"][1]
    assert "power.row_rail fallback (issue #1442)" in caveat
    assert "met1" in caveat
    assert "no vertical straps" in caveat
    assert "no tapcells" in caveat
    assert "not PDN-complete" in caveat
    assert "request.power" in caveat


def test_stubbed_route_with_complete_power_reports_complete_and_no_warnings(
    tmp_path, monkeypatch
):
    """The positive control the filer supplied: a run whose DEF really does
    carry tapcells, fillers and a VPWR/VGND grid grades `complete` and
    earns no warning -- so the warning above is a signal, not noise."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        power={
            "power_net": "VPWR",
            "ground_net": "VGND",
            "straps": _BASE_STRAPS,
        },
    )
    _stub_openroad_success(monkeypatch, def_text=_POWER_COMPLETE_DEF)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    placed = report["power"]["placed"]
    assert placed["evidence"] == "def"
    assert placed["status"] == "complete"
    assert placed["tapcells"] == 3
    assert placed["fillers"] == 7
    assert placed["missing"] == []
    # Issue #1985: a full `request.power` PDN run never fires the row-rail
    # fallback (`emitted` is `False` whenever `power is not None`), so the
    # caveat is absent and the complete audit's warnings stay empty.
    assert report["power"]["row_rail"]["emitted"] is False
    assert _non_layer_map_warnings(report) == []
    assert not any("row_rail" in w for w in report["warnings"])


def test_stubbed_route_with_power_but_no_straps_reports_partial_and_warns(
    tmp_path, monkeypatch
):
    """The transcription-error case the filer flagged as equally silent: a
    supplied `request.power` whose straps draw nothing produces tapcells,
    fillers and rails but no straps and no PDN vias. The same audit catches
    it -- `partial`, naming exactly what is missing."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        power={
            "power_net": "VPWR",
            "ground_net": "VGND",
            "straps": _BASE_STRAPS,
        },
    )
    _stub_openroad_success(
        monkeypatch,
        def_text=_fake_def(
            masters={
                "sky130_fd_sc_hd__nand2_1": 4,
                "sky130_fd_sc_hd__tapvpwrvgnd_1": 3,
                "sky130_fd_sc_hd__fill_1": 5,
            },
            special_nets=(("VPWR", 6, 0, 0), ("VGND", 6, 0, 0)),
        ),
    )
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    placed = report["power"]["placed"]
    assert placed["status"] == "partial"
    assert placed["tapcells"] == 3
    assert placed["missing"] == ["stripe_segments", "pdn_vias"]

    assert len(_non_layer_map_warnings(report)) == 1
    warning = _non_layer_map_warnings(report)[0]
    assert "request.power was supplied" in warning
    assert "STRIPE strap segments" in warning
    assert "PDN vias" in warning


def test_stubbed_floorplan_stage_power_audit_is_unavailable_not_zero(
    tmp_path, monkeypatch
):
    """No DEF is written at `"floorplan"`, so every count is `null` with a
    stated reason -- never `0`, which would be an invented measurement."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        constraints=None,
        io=None,
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    report = run_place_and_route(request_path)

    placed = report["power"]["placed"]
    assert placed["evidence"] == "unavailable"
    assert placed["status"] == "unknown"
    assert placed["def_path"] is None
    assert placed["tapcells"] is None
    assert placed["special_nets"] is None
    assert (
        "no DEF is written at the 'floorplan' stage" in (placed["unavailable_reason"])
    )
    assert "placed counts unavailable" in report["warnings"][0]


def test_stubbed_place_stage_audits_the_unrouted_def_without_grading_fillers(
    tmp_path, monkeypatch
):
    """`filler_placement` is a `"route"`-stage-only call, so a `"place"`
    DEF legitimately carries no fillers -- grading it for them would be a
    false alarm. Everything else is still graded, off `unrouted_def_path`."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="place",
        power={
            "power_net": "VPWR",
            "ground_net": "VGND",
            "straps": _BASE_STRAPS,
        },
    )
    _stub_openroad_success(
        monkeypatch,
        stages=("floorplan", "place"),
        def_text=_fake_def(
            masters={
                "sky130_fd_sc_hd__nand2_1": 4,
                "sky130_fd_sc_hd__tapvpwrvgnd_1": 3,
            },
            special_nets=(("VPWR", 6, 4, 2), ("VGND", 6, 4, 2)),
        ),
    )

    report = run_place_and_route(request_path)

    placed = report["power"]["placed"]
    assert placed["def_path"] == report["unrouted_def_path"]
    assert placed["fillers"] == 0
    assert "fillers" not in placed["missing"]
    assert placed["status"] == "complete"
    assert report["warnings"] == []


def test_cli_json_keeps_stdout_clean_and_warns_on_stderr(tmp_path, monkeypatch, capsys):
    """Issue #2086: the warning has to reach an operator who never opens
    the JSON -- so it goes to stderr in `--format json` too, leaving
    stdout a single parseable document and the exit code unchanged. On
    this default sky130 route-stage path there are two entries (issue
    #1985): the measured omitted-power warning and the row-rail caveat --
    both go to stderr, one line each."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    # The DEF this default (`request.power`-less, sky130) path really
    # writes: the row-rail fallback's rails and fillers, no straps or vias.
    _stub_openroad_success(monkeypatch, def_text=_ROW_RAIL_FALLBACK_DEF)
    _stub_merge_def_to_gds(monkeypatch)

    exit_code = main(["place-and-route", request_path, "--format", "json"])

    assert exit_code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert len(_non_layer_map_warnings(payload)) == 2
    stderr_warnings = [
        line.removeprefix("klt place-and-route: warning: ")
        for line in captured.err.splitlines()
    ]
    assert captured.err.startswith("klt place-and-route: warning: ")
    assert payload["warnings"] == stderr_warnings
    assert any("power.row_rail fallback" in w for w in stderr_warnings)


def test_cli_text_reports_placed_power_counts_regardless(tmp_path, monkeypatch, capsys):
    """Issue #2086, suggestion 3: the counts appear in the run summary
    whether or not they are a problem, so a wrong run is visible in the
    artifact rather than only in the absence of a complaint."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        power={
            "power_net": "VPWR",
            "ground_net": "VGND",
            "straps": _BASE_STRAPS,
        },
    )
    _stub_openroad_success(monkeypatch, def_text=_POWER_COMPLETE_DEF)
    _stub_merge_def_to_gds(monkeypatch)

    exit_code = main(["place-and-route", request_path])

    assert exit_code == 0
    captured = capsys.readouterr()
    assert "power delivery (complete, evidence: def):" in captured.out
    assert "  tapcells: 3" in captured.out
    assert "  fillers: 7" in captured.out
    assert "    VPWR: 6 followpin, 4 stripe, 2 via" in captured.out
    # Only the layer-map caveat (issue #4481) may reach stderr: this fixture
    # resolves no KLayout layer map, and the power audit is complete.
    assert all(
        "KLayout LEF/DEF layer map" in line for line in captured.err.splitlines()
    )


# --------------------------------------------------------------------------- #
# `constraints.max_transition_ns`/`.max_capacitance_pf`/`.max_fanout` --
# design-rule-constraint Tcl generation (issue #1709)
# --------------------------------------------------------------------------- #


def test_design_rule_constraint_lines_helper_emits_only_given_fields():
    """Direct unit coverage of `_design_rule_constraint_lines` -- mirrors
    `_clock_lines`'s own shape: each field emits its own `set_max_*` line
    only when given, in `max_transition_ns`/`max_capacitance_pf`/
    `max_fanout` order, on `[current_design]`."""
    assert place_and_route._design_rule_constraint_lines(None, None, None) == []
    assert place_and_route._design_rule_constraint_lines(1.5, None, None) == [
        "set_max_transition 1.5 [current_design]"
    ]
    assert place_and_route._design_rule_constraint_lines(None, 0.2, None) == [
        "set_max_capacitance 0.2 [current_design]"
    ]
    assert place_and_route._design_rule_constraint_lines(None, None, 4.0) == [
        "set_max_fanout 4.0 [current_design]"
    ]
    assert place_and_route._design_rule_constraint_lines(1.5, 0.2, 4.0) == [
        "set_max_transition 1.5 [current_design]",
        "set_max_capacitance 0.2 [current_design]",
        "set_max_fanout 4.0 [current_design]",
    ]


@pytest.mark.parametrize("target_stage", ["place", "route"])
def test_stubbed_design_rule_constraints_all_three_emitted_after_clock(
    tmp_path, monkeypatch, target_stage
):
    """All three `constraints.max_*` fields set produces all three
    `set_max_*` lines, positioned after `create_clock` and before
    `repair_design` -- repeated across two different `target_stage` values
    (issue #1709's test plan: this is what catches a missed call site among
    the 4 real `_clock_lines`-shaped sites, since a single-stage test would
    not)."""
    stages = (
        ("floorplan", "place")
        if target_stage == "place"
        else place_and_route.STAGE_ORDER
    )
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage=target_stage,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 1.1,
            "max_transition_ns": 1.5,
            "max_capacitance_pf": 0.2,
            "max_fanout": 4,
        },
    )
    _stub_openroad_success(monkeypatch, stages=stages)
    if target_stage == "route":
        _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)
    assert report["status"] == "ok"

    place_script = os.path.join(
        os.path.dirname(request_path), ".klt", "place-and-route", "pnr_gcd_place.tcl"
    )
    lines = _script_lines(place_script)

    expected = [
        "set_max_transition 1.5 [current_design]",
        "set_max_capacitance 0.2 [current_design]",
        "set_max_fanout 4.0 [current_design]",
    ]
    for line in expected:
        assert line in lines

    create_clock_idx = next(
        i for i, ln in enumerate(lines) if ln.startswith("create_clock")
    )
    repair_design_idx = lines.index("repair_design")
    max_transition_idx = lines.index(expected[0])
    max_capacitance_idx = lines.index(expected[1])
    max_fanout_idx = lines.index(expected[2])
    assert (
        create_clock_idx
        < max_transition_idx
        < max_capacitance_idx
        < max_fanout_idx
        < repair_design_idx
    )


def test_stubbed_design_rule_constraint_single_field_emits_only_that_line(
    tmp_path, monkeypatch
):
    """A request with only `max_fanout` set (the other two omitted) produces
    a generated script containing exactly `set_max_fanout <n>
    [current_design]` and no `set_max_transition`/`set_max_capacitance`
    line."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="place",
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 1.1,
            "max_fanout": 4,
        },
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place"))

    report = run_place_and_route(request_path)
    assert report["status"] == "ok"

    place_script = os.path.join(
        os.path.dirname(request_path), ".klt", "place-and-route", "pnr_gcd_place.tcl"
    )
    lines = _script_lines(place_script)

    assert "set_max_fanout 4.0 [current_design]" in lines
    assert not any(line.startswith("set_max_transition") for line in lines)
    assert not any(line.startswith("set_max_capacitance") for line in lines)


def test_stubbed_no_design_rule_constraints_emits_no_set_max_lines(
    tmp_path, monkeypatch
):
    """A request with none of the three fields set emits no `set_max_*`
    line at all -- the regression guard for "omitted preserves prior
    behavior exactly" (issue #1709's acceptance criteria)."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)
    assert report["status"] == "ok"

    for stage in ("floorplan", "place", "cts", "route"):
        script = os.path.join(
            os.path.dirname(request_path),
            ".klt",
            "place-and-route",
            f"pnr_gcd_{stage}.tcl",
        )
        lines = _script_lines(script)
        assert not any(line.startswith("set_max_") for line in lines)


def test_stubbed_design_rule_constraints_reach_corner_sweep_script(
    tmp_path, monkeypatch
):
    """`_corner_sweep_script_lines` (issue #949) is one of the 4 real
    `_clock_lines`-shaped call sites this issue threads through -- a
    dedicated check beyond the "place"/"route" stage-script assertions
    above, since the post-route corner-sweep script is generated by a
    wholly separate function (`place_and_route_sta.py`) reached only via
    `_run_corner_sweep`, not `_stage_script_lines`."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 1.1,
            "max_transition_ns": 1.5,
            "max_capacitance_pf": 0.2,
            "max_fanout": 4,
        },
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)
    assert report["status"] == "ok"

    corner_sweep_script = os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        "pnr_gcd_route_corners.tcl",
    )
    lines = _script_lines(corner_sweep_script)
    assert "set_max_transition 1.5 [current_design]" in lines
    assert "set_max_capacitance 0.2 [current_design]" in lines
    assert "set_max_fanout 4.0 [current_design]" in lines


def test_stubbed_design_rule_constraints_reach_spef_sta_script(tmp_path, monkeypatch):
    """`_spef_sta_script_lines` (issue #948) is the 4th real
    `_clock_lines`-shaped call site -- reached only when `request.
    post_route_spef` is set, via `_post_route_spef_metrics`."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        post_route_spef=True,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 1.1,
            "max_transition_ns": 1.5,
            "max_capacitance_pf": 0.2,
            "max_fanout": 4,
        },
    )
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)

    report = run_place_and_route(request_path)
    assert report["status"] == "ok"
    assert report["spef_sta"] is not None

    spef_sta_script = os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        "pnr_gcd_route_spef.tcl",
    )
    lines = _script_lines(spef_sta_script)
    assert "set_max_transition 1.5 [current_design]" in lines
    assert "set_max_capacitance 0.2 [current_design]" in lines
    assert "set_max_fanout 4.0 [current_design]" in lines


# --------------------------------------------------------------------------- #
# `constraints.input_delay_ns`/`.output_delay_ns` -- I/O timing constraints
# (issue #1865)
# --------------------------------------------------------------------------- #


#: The exact three lines `_io_delay_lines` emits for `input_delay_ns: 0.2`
#: with `clock_port: "clk"`, and the single line it emits for
#: `output_delay_ns: 0.3` -- spelled out here so every call-site test below
#: asserts the *same* strings, and a drift in either module's copy of the
#: helper fails loudly rather than silently diverging.
_IO_INPUT_DELAY_LINES = [
    "set klt_clock_port [get_ports clk]",
    "set klt_non_clock_inputs "
    "[lsearch -inline -all -not -exact [all_inputs] $klt_clock_port]",
    "set_input_delay 0.2 -clock clk $klt_non_clock_inputs",
]
_IO_OUTPUT_DELAY_LINE = "set_output_delay 0.3 -clock clk [all_outputs]"

_IO_DELAY_CONSTRAINTS = {
    "clock_port": "clk",
    "clock_period_ns": 1.1,
    "input_delay_ns": 0.2,
    "output_delay_ns": 0.3,
}


def test_io_delay_lines_helper_emits_only_given_fields():
    """Direct unit coverage of `_io_delay_lines` -- mirrors
    `_design_rule_constraint_lines`'s own shape: each field emits its own
    line(s) only when given, and neither given emits nothing at all."""
    assert place_and_route._io_delay_lines("clk", None, None) == []
    assert place_and_route._io_delay_lines("clk", 0.2, None) == _IO_INPUT_DELAY_LINES
    assert place_and_route._io_delay_lines("clk", None, 0.3) == [_IO_OUTPUT_DELAY_LINE]
    assert place_and_route._io_delay_lines("clk", 0.2, 0.3) == [
        *_IO_INPUT_DELAY_LINES,
        _IO_OUTPUT_DELAY_LINE,
    ]
    # No `clock_port` (#4913): delays bind to the virtual clock (exact Tcl is
    # asserted in test_place_and_route_virtual_clock.py).
    assert len(place_and_route._io_delay_lines(None, 0.2, 0.3)) == 2


def test_io_delay_input_set_excludes_the_clock_port():
    """`all_inputs` includes the clock port itself, and an *arrival time* on
    the clock port is not what "input delay" means -- so the emitted Tcl
    subtracts it with the same plain-`lsearch` idiom ORFS's own
    `constraint.sdc` templates use (issue #1865)."""
    lines = place_and_route._io_delay_lines("clk", 0.2, None)

    assert "[get_ports clk]" in lines[0]
    assert "lsearch -inline -all -not -exact [all_inputs]" in lines[1]
    # The `set_input_delay` call is aimed at the filtered collection, never
    # at a bare `[all_inputs]`.
    assert lines[2].endswith("$klt_non_clock_inputs")
    assert "[all_inputs]" not in lines[2]


@pytest.mark.parametrize("field", ["input_delay_ns", "output_delay_ns"])
@pytest.mark.parametrize("bad_value", [-1.0, "fast", True, [0.2]])
def test_run_constraints_io_delay_rejects_non_numbers(tmp_path, field, bad_value):
    """Each I/O-delay field is a non-negative number when given (issue
    #1865) -- `0` *is* valid (see the dedicated test below), so unlike the
    design-rule fields this rejects only negatives and non-numbers."""
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(
            constraints={"clock_port": "clk", "clock_period_ns": 1.1, field: bad_value}
        ),
    )
    with pytest.raises(
        PlaceAndRouteError, match=f"{field} must be a non-negative number"
    ):
        run_place_and_route(request_path)


@pytest.mark.parametrize("field", ["input_delay_ns", "output_delay_ns"])
def test_run_constraints_io_delay_requires_a_clock(tmp_path, field):
    """`set_input_delay`/`set_output_delay` are both defined *relative to a
    named clock*, so neither can be honoured without `clock_port`/
    `clock_period_ns` -- a clear request error, never a silently-dropped
    field (issue #1865)."""
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(target_stage="floorplan", constraints={field: 0.2}),
    )
    with pytest.raises(PlaceAndRouteError, match="require request.constraints"):
        run_place_and_route(request_path)


def test_run_constraints_io_delay_zero_is_valid(tmp_path, monkeypatch):
    """`0` is a meaningful, commonly-written I/O delay ("the port is valid
    exactly at the clock edge"), so it must be accepted and emitted -- not
    treated as "omitted" or rejected as non-positive (issue #1865)."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="place",
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 1.1,
            "input_delay_ns": 0,
            "output_delay_ns": 0,
        },
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place"))

    report = run_place_and_route(request_path)
    assert report["status"] == "ok"

    lines = _script_lines(_stage_script(request_path, "place"))
    assert "set_input_delay 0.0 -clock clk $klt_non_clock_inputs" in lines
    assert "set_output_delay 0.0 -clock clk [all_outputs]" in lines


@pytest.mark.parametrize("target_stage", ["place", "route"])
def test_stubbed_io_delay_constraints_emitted_after_clock(
    tmp_path, monkeypatch, target_stage
):
    """Both I/O-delay fields set produces both `set_input_delay`/
    `set_output_delay` calls, positioned after `create_clock` (they name the
    clock `create_clock` defines) -- repeated across two `target_stage`
    values so a missed `_stage_script_lines` branch fails loudly."""
    stages = (
        ("floorplan", "place")
        if target_stage == "place"
        else place_and_route.STAGE_ORDER
    )
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage=target_stage,
        constraints=dict(_IO_DELAY_CONSTRAINTS),
    )
    _stub_openroad_success(monkeypatch, stages=stages)
    if target_stage == "route":
        _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)
    assert report["status"] == "ok"

    # Both the `link_design`-based floorplan branch and the `read_db`-based
    # later-stage branch of `_stage_script_lines` must emit them.
    for stage in stages:
        lines = _script_lines(_stage_script(request_path, stage))
        for line in (*_IO_INPUT_DELAY_LINES, _IO_OUTPUT_DELAY_LINE):
            assert line in lines, (stage, line)
        create_clock_idx = next(
            i for i, ln in enumerate(lines) if ln.startswith("create_clock")
        )
        assert create_clock_idx < lines.index(_IO_INPUT_DELAY_LINES[0])
        assert create_clock_idx < lines.index(_IO_OUTPUT_DELAY_LINE)


def test_stubbed_io_delay_single_field_emits_only_that_side(tmp_path, monkeypatch):
    """The two fields are independently optional: a request with only
    `input_delay_ns` emits no `set_output_delay` line at all (issue #1865's
    own edge-case list)."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="place",
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 1.1,
            "input_delay_ns": 0.2,
        },
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place"))

    report = run_place_and_route(request_path)
    assert report["status"] == "ok"

    lines = _script_lines(_stage_script(request_path, "place"))
    for line in _IO_INPUT_DELAY_LINES:
        assert line in lines
    assert not any(line.startswith("set_output_delay") for line in lines)


def test_stubbed_no_io_delay_constraints_emits_no_io_delay_lines(tmp_path, monkeypatch):
    """A request with neither field set emits no `set_input_delay`/
    `set_output_delay`/`klt_clock_port` line anywhere -- the regression
    guard for "omitted preserves today's Tcl byte-for-byte" (issue #1865's
    acceptance criteria), asserted across every generated script a full
    `"route"` run writes, not just the stage scripts."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)
    assert report["status"] == "ok"

    script_dir = os.path.join(os.path.dirname(request_path), ".klt", "place-and-route")
    scripts = sorted(
        os.path.join(script_dir, name)
        for name in os.listdir(script_dir)
        if name.endswith(".tcl")
    )
    assert scripts  # the run really did generate scripts to check
    for script in scripts:
        lines = _script_lines(script)
        assert not any(line.startswith("set_input_delay") for line in lines), script
        assert not any(line.startswith("set_output_delay") for line in lines), script
        assert not any("klt_clock_port" in line for line in lines), script


def test_stubbed_io_delay_constraints_reach_corner_sweep_script(tmp_path, monkeypatch):
    """`_corner_sweep_script_lines` runs in a *separate* OpenROAD process
    seeded from a `read_db`, which carries no SDC state -- so without
    re-emitting the I/O constraints there, every swept corner would report
    the unconstrained sentinel even though the route stage itself was
    constrained (issue #1865)."""
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints=dict(_IO_DELAY_CONSTRAINTS)
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)
    assert report["status"] == "ok"

    lines = _script_lines(_corner_sweep_script(request_path))
    for line in (*_IO_INPUT_DELAY_LINES, _IO_OUTPUT_DELAY_LINE):
        assert line in lines


def test_stubbed_io_delay_constraints_reach_spef_sta_script(tmp_path, monkeypatch):
    """`_spef_sta_script_lines` (`request.post_route_spef`) is the fourth
    `_clock_lines`-shaped call site, and a fresh `read_db` session for the
    same reason -- issue #1865 threads the I/O constraints through it too."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        post_route_spef=True,
        constraints=dict(_IO_DELAY_CONSTRAINTS),
    )
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)

    report = run_place_and_route(request_path)
    assert report["status"] == "ok"
    assert report["spef_sta"] is not None

    spef_sta_script = os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        "pnr_gcd_route_spef.tcl",
    )
    lines = _script_lines(spef_sta_script)
    for line in (*_IO_INPUT_DELAY_LINES, _IO_OUTPUT_DELAY_LINE):
        assert line in lines


# --------------------------------------------------------------------------- #
# `timing_status` -- the unconstrained-sentinel signal (issue #1865)
# --------------------------------------------------------------------------- #


#: OpenSTA's own unconstrained-design sentinel, as it reaches this repo via
#: OpenROAD's `-metrics` dump for a design with no constrained startpoint or
#: endpoint (`docs/cli/place-and-route.md`'s own measured `mult8` rows).
_UNCONSTRAINED = 1e39


def test_timing_status_constrained_on_a_real_measurement(tmp_path, monkeypatch):
    """A design with real slack numbers reports `timing_status:
    "constrained"` at top level, per stage, and per swept corner."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["timing_status"] == "constrained"
    assert [stage["timing_status"] for stage in report["stages"]] == [
        "constrained"
    ] * len(report["stages"])
    assert [corner["timing_status"] for corner in report["corners"]] == ["constrained"]


def test_timing_status_unconstrained_when_openst_reports_the_sentinel(
    tmp_path, monkeypatch
):
    """The defect issue #1865 reports: a fully-constrained, fully-routed run
    of a design with no constrained path reports `1e+39` in every slack
    field, which is a *positive* number -- so a naive `worst_slack_ns >= 0`
    gate reads "timing closed with enormous margin" on a design that was
    never timed. The raw values stay exactly as OpenROAD reported them
    (additive contract, `docs/json-contract.md`), but `timing_status` now
    says mechanically what they are."""
    sentinel_stage_metrics = {
        stage: {**metrics, "timing__setup__ws": _UNCONSTRAINED, "timing__setup__tns": 0}
        | (
            {"timing__hold__ws": _UNCONSTRAINED}
            if "timing__hold__ws" in metrics
            else {}
        )
        for stage, metrics in _STAGE_METRICS.items()
    }
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(
        monkeypatch,
        stage_metrics=sentinel_stage_metrics,
        corner_sweep_metrics={
            "timing__setup__ws": _UNCONSTRAINED,
            "timing__hold__ws": _UNCONSTRAINED,
        },
    )
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    # The sentinel itself is still reported verbatim -- this change is
    # additive, it never retypes or hides an existing field.
    assert report["worst_slack_ns"] == _UNCONSTRAINED
    assert report["total_negative_slack_ns"] == 0
    assert report["worst_setup_slack_ns"] == _UNCONSTRAINED
    assert report["worst_hold_slack_ns"] == _UNCONSTRAINED
    # ... and the new field is what a pass/fail gate should key on.
    assert report["timing_status"] == "unconstrained"
    assert all(stage["timing_status"] == "unconstrained" for stage in report["stages"])
    assert all(
        corner["timing_status"] == "unconstrained" for corner in report["corners"]
    )


def test_timing_status_unconstrained_per_corner_only_where_it_applies(
    tmp_path, monkeypatch
):
    """`timing_status` is computed per swept corner, not copied from the
    aggregate -- a corner whose own single-corner invocation reported the
    sentinel is marked `"unconstrained"` while its constrained siblings stay
    `"constrained"` (issue #1865)."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A", corner="ss_100C_1v60")
    _stub_openroad_success(
        monkeypatch,
        per_corner_sweep_metrics={
            "ss_100C_1v60": {
                "timing__setup__ws": _UNCONSTRAINED,
                "timing__hold__ws": _UNCONSTRAINED,
            },
        },
    )
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    by_name = {entry["name"]: entry for entry in report["corners"]}
    assert by_name["ss_100C_1v60"]["timing_status"] == "unconstrained"
    assert by_name["tt_025C_1v80"]["timing_status"] == "constrained"


def test_timing_status_helper_classification():
    """Unit coverage of the shared classifier: absence is not a claim
    either way, and *any* sentinel in scope is enough to withhold the
    "constrained" verdict (issue #1865)."""
    assert timing_status(()) is None
    assert timing_status((None, None)) is None
    assert timing_status((-1.5, 0.3)) == "constrained"
    assert timing_status((0.0,)) == "constrained"
    assert timing_status((_UNCONSTRAINED,)) == "unconstrained"
    assert timing_status((-_UNCONSTRAINED,)) == "unconstrained"
    # Mixed: one real number is not enough to call the whole scope timed.
    assert timing_status((-1.5, _UNCONSTRAINED)) == "unconstrained"
    assert timing_status((None, _UNCONSTRAINED)) == "unconstrained"


# --------------------------------------------------------------------------- #
# Design-rule-check verdict at the swept corners (issue #1709, the body's
# "Two smaller things found alongside" item 1).
# --------------------------------------------------------------------------- #


def test_design_rule_check_lines_reports_slew_and_cap_but_never_fanout():
    """`_design_rule_check_lines` emits exactly two marker-delimited
    `report_check_types ... -violators` blocks -- max-slew and
    max-capacitance -- and **no** fanout report of any kind: issue #1709
    reproduced a SIGSEGV inside `sta::CheckFanouts::check` on a library that
    declares no fanout limit, so the fanout *constraint* is emitted without a
    fanout *check*."""
    lines = place_and_route._design_rule_check_lines()

    assert lines == [
        f'puts "{place_and_route._MAX_TRANSITION_VIOLATIONS_BEGIN}"',
        "report_check_types -max_slew -violators",
        f'puts "{place_and_route._MAX_TRANSITION_VIOLATIONS_END}"',
        f'puts "{place_and_route._MAX_CAPACITANCE_VIOLATIONS_BEGIN}"',
        "report_check_types -max_capacitance -violators",
        f'puts "{place_and_route._MAX_CAPACITANCE_VIOLATIONS_END}"',
    ]
    assert not any("fanout" in line for line in lines)
    assert not any("max_fanout_violation_count" in line for line in lines)


def test_design_rule_check_lines_accepts_custom_markers():
    """Issue #2357: the new marker-override parameters default to the
    module's original single marker pair each -- calling with no arguments
    stays byte-identical (covered above) -- but a caller (in practice, only
    `_corner_sweep_script_lines`'s own library-only pass) can substitute a
    distinct marker pair per check, producing the identical
    `report_check_types` Tcl with different `puts` delimiters."""
    lines = place_and_route._design_rule_check_lines(
        transition_begin=place_and_route._MAX_TRANSITION_LIBRARY_VIOLATIONS_BEGIN,
        transition_end=place_and_route._MAX_TRANSITION_LIBRARY_VIOLATIONS_END,
        capacitance_begin=place_and_route._MAX_CAPACITANCE_LIBRARY_VIOLATIONS_BEGIN,
        capacitance_end=place_and_route._MAX_CAPACITANCE_LIBRARY_VIOLATIONS_END,
    )

    assert lines == [
        f'puts "{place_and_route._MAX_TRANSITION_LIBRARY_VIOLATIONS_BEGIN}"',
        "report_check_types -max_slew -violators",
        f'puts "{place_and_route._MAX_TRANSITION_LIBRARY_VIOLATIONS_END}"',
        f'puts "{place_and_route._MAX_CAPACITANCE_LIBRARY_VIOLATIONS_BEGIN}"',
        "report_check_types -max_capacitance -violators",
        f'puts "{place_and_route._MAX_CAPACITANCE_LIBRARY_VIOLATIONS_END}"',
    ]


def test_corner_sweep_script_runs_design_rule_checks_after_parasitics(
    tmp_path, monkeypatch
):
    """The generated corner-sweep script runs the two design-rule reports
    inside the *same* invocation as the slack metrics (no extra OpenROAD
    launch), and only **after** `estimate_parasitics` -- a slew/capacitance
    check against an un-estimated network is not a meaningful number."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)
    assert report["status"] == "ok"

    lines = _script_lines(_corner_sweep_script(request_path))
    assert "report_check_types -max_slew -violators" in lines
    assert "report_check_types -max_capacitance -violators" in lines
    assert lines.index("estimate_parasitics -global_routing") < lines.index(
        "report_check_types -max_slew -violators"
    )
    # No fanout check anywhere in the generated Tcl (SIGSEGV hazard).
    assert not any("max_fanout_violation_count" in line for line in lines)
    assert not any("-max_fanout" in line for line in lines)


def test_corner_sweep_script_runs_library_check_before_constraint_and_effective_after(
    tmp_path, monkeypatch
):
    """Issue #2357: the script now runs the design-rule check **twice** --
    once immediately after `estimate_parasitics` but *before* any
    `set_max_transition`/`set_max_capacitance` override
    (`_design_rule_constraint_lines`) is applied (library-only pass), and
    again afterward, unchanged from before this issue (effective pass). The
    ordering is what makes the library-only pass a pure liberty-limit
    verdict: a `set_max_transition`/`set_max_capacitance` emitted earlier in
    the same OpenSTA session would still be in force when the library-only
    report ran."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 1.1,
            "max_transition_ns": 1.5,
            "max_capacitance_pf": 0.2,
        },
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)
    assert report["status"] == "ok"

    lines = _script_lines(_corner_sweep_script(request_path))
    estimate_idx = lines.index("estimate_parasitics -global_routing")
    library_transition_idx = lines.index(
        f'puts "{place_and_route._MAX_TRANSITION_LIBRARY_VIOLATIONS_BEGIN}"'
    )
    library_capacitance_idx = lines.index(
        f'puts "{place_and_route._MAX_CAPACITANCE_LIBRARY_VIOLATIONS_BEGIN}"'
    )
    constraint_transition_idx = lines.index("set_max_transition 1.5 [current_design]")
    constraint_capacitance_idx = lines.index("set_max_capacitance 0.2 [current_design]")
    # Exactly two `report_check_types -max_slew -violators` calls now:
    # once inside the library-only pass, once inside the effective pass.
    effective_transition_indices = [
        i
        for i, ln in enumerate(lines)
        if ln == "report_check_types -max_slew -violators"
    ]
    assert len(effective_transition_indices) == 2
    assert (
        estimate_idx
        < library_transition_idx
        < library_capacitance_idx
        < constraint_transition_idx
        < constraint_capacitance_idx
        < effective_transition_indices[1]
    )
    assert effective_transition_indices[0] < constraint_transition_idx


def test_corner_sweep_populates_design_rule_violation_counts(tmp_path, monkeypatch):
    """The sweep invocation's own `report_check_types` stdout populates
    `max_transition_violation_count`/`max_capacitance_violation_count` at
    both top level and the `"route"` stage entry, next to
    `worst_setup_slack_ns`/`worst_hold_slack_ns` (issue #1709)."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(
        monkeypatch, max_transition_violations=3, max_capacitance_violations=2
    )
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["max_transition_violation_count"] == 3
    assert report["max_capacitance_violation_count"] == 2
    # Issue #2357: no `constraints.max_transition_ns`/`.max_capacitance_pf`
    # was given, so the library-only counterpart is identical to the
    # effective count above -- neither pass diverges the check target.
    assert report["max_transition_violation_count_vs_library"] == 3
    assert report["max_capacitance_violation_count_vs_library"] == 2
    route_stage = report["stages"][-1]
    assert route_stage["name"] == "route"
    assert route_stage["max_transition_violation_count"] == 3
    assert route_stage["max_capacitance_violation_count"] == 2
    assert route_stage["max_transition_violation_count_vs_library"] == 3
    assert route_stage["max_capacitance_violation_count_vs_library"] == 2
    # The single swept corner's own entry carries the same verdict.
    assert report["corners"] == [
        {
            "name": "tt_025C_1v80",
            "setup_slack_ns": pytest.approx(-4.02163),
            "hold_slack_ns": pytest.approx(0.08421),
            "total_negative_setup_slack_ns": pytest.approx(-82.8171),
            "total_negative_hold_slack_ns": pytest.approx(-1.5),
            # Issue #1865: real measurements, not the unconstrained sentinel.
            "timing_status": "constrained",
            "max_transition_violation_count": 3,
            "max_capacitance_violation_count": 2,
            "max_transition_violation_count_vs_library": 3,
            "max_capacitance_violation_count_vs_library": 2,
            "library_limit_report_path": report["library_limit_report_path"],
        }
    ]


def test_design_rule_violation_counts_are_zero_on_a_clean_run(tmp_path, monkeypatch):
    """A design-rule-clean run reports an explicit `0`, not a missing field
    -- the same present-but-zero convention `route_drc_violation_count`
    already follows, so a caller can distinguish "checked, clean" from
    "never checked" (issue #1709)."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["max_transition_violation_count"] == 0
    assert report["max_capacitance_violation_count"] == 0
    assert report["stages"][-1]["max_capacitance_violation_count"] == 0
    # Issue #2357: the library-only counterpart is present-but-zero too.
    assert report["max_transition_violation_count_vs_library"] == 0
    assert report["max_capacitance_violation_count_vs_library"] == 0
    assert report["stages"][-1]["max_capacitance_violation_count_vs_library"] == 0


def test_design_rule_violation_counts_null_before_route_stage(tmp_path, monkeypatch):
    """A `target_stage: "place"` run never reaches the sweep, so the verdict
    is `null` at top level and absent from every stage entry -- the same
    pre-`"route"` convention `worst_setup_slack_ns` already follows."""
    request_path = _setup_success_env(tmp_path, monkeypatch, target_stage="place")
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place"))

    report = run_place_and_route(request_path)

    assert report["stage_reached"] == "place"
    assert report["max_transition_violation_count"] is None
    assert report["max_capacitance_violation_count"] is None
    # Issue #2357: the library-only counterpart follows the same
    # null-before-`"route"` gating.
    assert report["max_transition_violation_count_vs_library"] is None
    assert report["max_capacitance_violation_count_vs_library"] is None
    for stage in report["stages"]:
        assert "max_transition_violation_count" not in stage
        assert "max_capacitance_violation_count" not in stage
        assert "max_transition_violation_count_vs_library" not in stage
        assert "max_capacitance_violation_count_vs_library" not in stage


def test_design_rule_violation_counts_reported_per_swept_corner(tmp_path, monkeypatch):
    """A multi-corner sweep attributes the verdict per corner, from each
    corner's own single-corner invocation -- exactly the per-corner
    attribution issue #1092 added for slack, so a caller can see which
    deck's limits a pin actually breaks (issue #1709)."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A", corner="ss_100C_1v60")
    _stub_openroad_success(
        monkeypatch,
        max_transition_violations=7,
        max_capacitance_violations=1,
        per_corner_design_rule_violations={
            "tt_025C_1v80": (0, 0),
            "ss_100C_1v60": (7, 1),
        },
        # Issue #2357: the library-only counterpart differs at the swept
        # corner that's actually in scope, confirming the per-corner
        # library-only pass is wired to each corner's own single-corner
        # invocation, not accidentally shared across corners.
        per_corner_design_rule_violations_vs_library={
            "tt_025C_1v80": (0, 0),
            "ss_100C_1v60": (2, 0),
        },
    )
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    # The aggregate comes from the combined, every-corner-loaded session.
    assert report["max_transition_violation_count"] == 7
    assert report["max_capacitance_violation_count"] == 1
    corners_by_name = {entry["name"]: entry for entry in report["corners"]}
    assert corners_by_name["tt_025C_1v80"]["max_transition_violation_count"] == 0
    assert corners_by_name["ss_100C_1v60"]["max_transition_violation_count"] == 7
    assert corners_by_name["ss_100C_1v60"]["max_capacitance_violation_count"] == 1
    assert (
        corners_by_name["tt_025C_1v80"]["max_transition_violation_count_vs_library"]
        == 0
    )
    assert (
        corners_by_name["ss_100C_1v60"]["max_transition_violation_count_vs_library"]
        == 2
    )
    assert (
        corners_by_name["ss_100C_1v60"]["max_capacitance_violation_count_vs_library"]
        == 0
    )


def test_design_rule_violation_counts_null_when_sweeping_zero_corners(
    tmp_path, monkeypatch
):
    """An explicit `sweep_corners: []` short-circuits the sweep entirely, so
    the verdict degrades to `null` alongside the slack aggregates rather
    than fabricating a `0` nothing measured (issue #1709)."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "sweep_corners": [],
        },
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["corners"] == []
    assert report["max_transition_violation_count"] is None
    assert report["max_capacitance_violation_count"] is None
    assert report["max_transition_violation_count_vs_library"] is None
    assert report["max_capacitance_violation_count_vs_library"] is None


def test_design_rule_verdict_independent_of_constraint_fields(tmp_path, monkeypatch):
    """The verdict is a statement about whatever limits the *loaded decks*
    declare, so it is reported even when the caller sets none of
    `constraints.max_transition_ns`/`.max_capacitance_pf`/`.max_fanout` --
    issue #1709's own "useful *even if* none of the constraint options above
    lands" framing. Issue #2357: with no constraint given, the two passes
    never diverge -- the library-only counterpart equals the effective
    count exactly, which is itself now a checkable, no-longer-ambiguous
    property of the report (previously this test only documented that the
    *effective* count was reported at all, not whether it agreed with the
    library's own limit)."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(
        monkeypatch, max_transition_violations=1, max_capacitance_violations=4
    )
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    sweep_lines = _script_lines(_corner_sweep_script(request_path))
    assert not any(line.startswith("set_max_") for line in sweep_lines)
    assert report["max_transition_violation_count"] == 1
    assert report["max_capacitance_violation_count"] == 4
    assert report["max_transition_violation_count_vs_library"] == 1
    assert report["max_capacitance_violation_count_vs_library"] == 4


def test_design_rule_verdict_distinguishes_guard_band_overrun_from_library_violation(
    tmp_path, monkeypatch
):
    """Issue #2357's own core reproduction: a caller-stated
    `constraints.max_capacitance_pf` guard-band tighter than the library's
    own per-pin limit produces buffers that overrun the *stated* guard-band
    while staying inside the *library's* own limit. Before this issue, the
    report's `max_capacitance_violation_count` alone could not tell that
    apart from a genuine library violation -- now the report carries both
    counts side by side, and a reader can tell a clean library check (`0`)
    from a nonzero effective count without opening `stdout.log`."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 1.1,
            "max_transition_ns": 4.0,
            "max_capacitance_pf": 0.35,
        },
    )
    _stub_openroad_success(
        monkeypatch,
        # The effective pass (against the caller's own 4.0 ns / 0.35 pF
        # guard-band) finds violations...
        max_transition_violations=720,
        max_capacitance_violations=3,
        # ...but the library-only pass, run before that guard-band is
        # applied, is clean at every swept corner -- exactly the issue's own
        # "Observed" scenario (an independent OpenSTA run against only the
        # library limits reports 0 violations).
        max_transition_violations_vs_library=0,
        max_capacitance_violations_vs_library=0,
    )
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["max_transition_violation_count"] == 720
    assert report["max_capacitance_violation_count"] == 3
    assert report["max_transition_violation_count_vs_library"] == 0
    assert report["max_capacitance_violation_count_vs_library"] == 0
    # The single swept corner's own entry carries the same distinction.
    corner = report["corners"][0]
    assert corner["max_transition_violation_count"] == 720
    assert corner["max_capacitance_violation_count"] == 3
    assert corner["max_transition_violation_count_vs_library"] == 0
    assert corner["max_capacitance_violation_count_vs_library"] == 0


def test_design_rule_verdict_confirms_a_real_library_violation(tmp_path, monkeypatch):
    """The other half of the same distinction: when the library-only pass
    is *also* nonzero, the design genuinely breaks the library's own limit
    -- not just the caller's own tighter guard-band."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 1.1,
            "max_capacitance_pf": 0.35,
        },
    )
    _stub_openroad_success(
        monkeypatch,
        max_capacitance_violations=5,
        max_capacitance_violations_vs_library=2,
    )
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["max_capacitance_violation_count"] == 5
    assert report["max_capacitance_violation_count_vs_library"] == 2


# --------------------------------------------------------------------------- #
# `DRT-0305` constant-tie diagnosis (issue #854)
# --------------------------------------------------------------------------- #

#: The two lines a real `openroad` route stage prints when TritonRoute hits a
#: constant-tie net -- the informative one on stdout (utl's logger), the
#: uninformative Tcl-level summary on stderr. Copied verbatim from issue
#: #854's own transcript (`openroad/orfs:latest`, `26Q3-1080-gab6fd26351`).
_DRT_0305_STDOUT = (
    "[INFO DRT-0149] Post-processing.\n"
    "[ERROR DRT-0305] Net zero_ of signal type GROUND is not routable by "
    "TritonRoute. Move to special nets.\n"
)
_DRT_0305_STDERR = "Error: pnr_modexp_route.tcl, 6 DRT-0305\n"


def test_engine_error_message_explains_drt_0305_constant_tie(tmp_path):
    """`DRT-0305` is diagnosed, not passed through: the message names the
    offending net and says what to do about it, instead of surfacing only
    OpenROAD's own Tcl line-number summary (`Error: …route.tcl, 6
    DRT-0305`), which is what a caller saw before issue #854."""
    completed = fake_completed(
        returncode=1, stdout=_DRT_0305_STDOUT, stderr=_DRT_0305_STDERR
    )

    message = place_and_route._engine_error_message("route", completed)

    assert "DRT-0305" in message
    assert "zero_" in message
    assert "tie cell" in message
    assert "klt synthesize" in message


def test_engine_error_message_drt_0305_names_a_one_net_too(tmp_path):
    """The tie-high half (`one_`, signal type POWER) is diagnosed the same
    way -- the net name and type both come from the matched error line, not
    from a hardcoded `zero_`."""
    completed = fake_completed(
        returncode=1,
        stdout=(
            "[ERROR DRT-0305] Net one_ of signal type POWER is not routable "
            "by TritonRoute. Move to special nets.\n"
        ),
        stderr="Error: pnr_top_route.tcl, 6 DRT-0305\n",
    )

    message = place_and_route._engine_error_message("route", completed)

    assert "one_" in message
    assert "POWER" in message


def test_engine_error_message_without_drt_0305_is_unchanged(tmp_path):
    """Every other engine failure keeps exactly its pre-#854 message -- the
    hint is appended only for the error code it explains."""
    completed = fake_completed(
        returncode=1, stderr="[ERROR PPL-0001] no valid pin placement found\n"
    )

    message = place_and_route._engine_error_message("place", completed)

    assert message == (
        "openroad 'place' stage failed: [ERROR PPL-0001] no valid pin placement found"
    )


def test_engine_error_message_prefers_bracket_error_over_trailer(tmp_path):
    """OpenROAD's own bracketed diagnostic (`[ERROR IFP-0034] ...`) wins over
    the generic `Error: <script>.tcl, <line> <code>` trailer that reliably
    follows it at `-exit` on a Tcl-level failure, even though the trailer is
    the line the pre-#1079 "last match wins" logic surfaced (issue #1079)."""
    completed = fake_completed(
        returncode=1,
        stdout="[ERROR IFP-0034] no -core_space specified.\n",
        stderr="Error: pnr_trng_top_floorplan.tcl, 7 IFP-0034\n",
    )

    message = place_and_route._engine_error_message("floorplan", completed)

    assert message == (
        "openroad 'floorplan' stage failed: [ERROR IFP-0034] no -core_space specified."
    )


def test_engine_error_message_falls_back_to_trailer_without_bracket_error(tmp_path):
    """When no bracketed `[ERROR ...]` diagnostic is present at all, the bare
    `Error:` trailer is still surfaced rather than dropped -- it is
    uninformative but better than nothing."""
    completed = fake_completed(
        returncode=1, stderr="Error: pnr_top_floorplan.tcl, 7 IFP-0034\n"
    )

    message = place_and_route._engine_error_message("floorplan", completed)

    assert message == (
        "openroad 'floorplan' stage failed: Error: pnr_top_floorplan.tcl, 7 IFP-0034"
    )


def test_engine_error_message_flags_readable_file_openroad_cannot_read(tmp_path):
    """Issue #1868: when `openroad` reports it cannot read a file that this
    process itself can read, that is a strong, cheap signal of a
    mount-namespace mismatch (e.g. a container wrapper whose bind mounts do
    not cover the resolved PDK root) -- surfaced as an actionable hint
    rather than passed through as a bare, unexplained Tcl trailer."""
    liberty = tmp_path / "sky130_fd_sc_hd__tt_025C_1v80.lib"
    liberty.write_text("library fake {}\n", encoding="utf-8")
    completed = fake_completed(
        returncode=1,
        stderr=f"Error: pnr_top_floorplan.tcl, 1\ncannot read file {liberty}.\n",
    )
    pdk_info = {
        "root": str(tmp_path),
        "resolved_via": "search root: ~/.volare",
        "variant": "sky130A",
    }

    message = place_and_route._engine_error_message(
        "floorplan", completed, pdk_info=pdk_info
    )

    assert str(liberty) in message
    assert "this process can read it" in message
    assert "container/wrapper" in message
    assert "search root: ~/.volare" in message
    assert str(tmp_path) in message
    assert "docs/cli/place-and-route.md" in message


def test_engine_error_message_names_mount_rule_for_path_outside_cwd(
    tmp_path, monkeypatch
):
    """Issue #4191 (rule extended by #5626): a readable path outside the
    invocation directory gets the mount rule and common-ancestor advice."""
    cwd = tmp_path / "work"
    cwd.mkdir()
    outside = tmp_path / "elsewhere" / "macro.lef"
    outside.parent.mkdir()
    outside.write_text("# lef\n", encoding="utf-8")
    monkeypatch.chdir(cwd)
    completed = fake_completed(
        returncode=1,
        stderr=f"Error: pnr_top_floorplan.tcl, 1\ncannot read file {outside}.\n",
    )

    message = place_and_route._engine_error_message("floorplan", completed)

    assert f"'{outside}' is outside the invocation directory" in message
    assert "(plus /tmp when $TMPDIR differs) and the klt cache root" in message
    assert "common ancestor" in message

    inside = cwd / "macro.lef"
    inside.write_text("# lef\n", encoding="utf-8")
    completed = fake_completed(returncode=1, stderr=f"cannot read file {inside}.\n")
    message = place_and_route._engine_error_message("floorplan", completed)
    assert "outside the invocation directory" not in message


def test_engine_error_message_omits_pdk_note_when_path_outside_pdk_root(tmp_path):
    """The mount-namespace hint still fires for any readable, out-of-mount
    absolute path (issue #1868's own closing note: the same hazard applies
    to an out-of-tree netlist or an absolute-path LEF) -- but the PDK
    root/`resolved_via` aside is only appended when the unreadable path
    actually lives under the resolved PDK root."""
    outside_file = tmp_path / "unrelated" / "extra_macro.lef"
    outside_file.parent.mkdir()
    outside_file.write_text("# lef\n", encoding="utf-8")
    completed = fake_completed(
        returncode=1,
        stderr=f"Error: pnr_top_floorplan.tcl, 1\ncannot read file {outside_file}.\n",
    )
    pdk_info = {
        "root": str(tmp_path / "pdk_root"),
        "resolved_via": "search root: ~/.volare",
        "variant": "sky130A",
    }

    message = place_and_route._engine_error_message(
        "floorplan", completed, pdk_info=pdk_info
    )

    assert "this process can read it" in message
    assert "resolved PDK root" not in message


def test_engine_error_message_no_hint_when_openroad_error_names_no_readable_path(
    tmp_path,
):
    """A `cannot read file <path>` failure for a path that does NOT exist (or
    isn't readable) on this host is a genuinely missing/unreadable file, not
    a mount-namespace mismatch -- no hint is appended, and the message is
    unchanged from its pre-#1868 shape."""
    missing_path = tmp_path / "does" / "not" / "exist.lib"
    completed = fake_completed(
        returncode=1,
        stderr=f"Error: pnr_top_floorplan.tcl, 1\ncannot read file {missing_path}.\n",
    )

    message = place_and_route._engine_error_message(
        "floorplan", completed, pdk_info=None
    )

    assert message == (
        "openroad 'floorplan' stage failed: Error: pnr_top_floorplan.tcl, 1"
    )


def test_stubbed_floorplan_stage_unreadable_liberty_surfaces_mount_hint(
    tmp_path, monkeypatch
):
    """End-to-end (issue #1868's own motivating scenario): the PDK resolves
    via a search root (never `$PDK_ROOT`, mirroring an unset-`$PDK_ROOT`
    `~/.volare` install), `openroad` fails on its first `read_liberty` with
    a bare "cannot read file <path>" for the exact liberty path `klt`
    resolved and can itself still read -- the container-wrapper mount gap
    documented in `scripts/install-openroad-docker.sh`. The resulting
    `PlaceAndRouteError` (i.e. `klt place-and-route`'s own JSON
    `error.message`) names the resolved PDK root and `resolved_via` right
    next to the actionable hint, not just OpenROAD's own uninformative Tcl
    trailer."""
    _isolate_pdk(monkeypatch, tmp_path)
    search_root = tmp_path / "volare_store"
    monkeypatch.setattr(pdk_module, "STORE_DIRS", [str(search_root)])
    _make_pdk_install(search_root, "sky130A")
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    request_path = _write_request(tmp_path / "request.json", _base_request())

    liberty_path, _corner, _pdk_info = place_and_route._resolve_liberty(
        "sky130_fd_sc_hd", None
    )

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-1080-gab6fd26351 \n")
        return fake_completed(
            returncode=1,
            stderr=(
                f"Error: pnr_top_floorplan.tcl, 1\ncannot read file {liberty_path}.\n"
            ),
        )

    patch_openroad_run(monkeypatch, fake_run)

    with pytest.raises(PlaceAndRouteError) as exc_info:
        run_place_and_route(request_path)

    message = str(exc_info.value)
    assert liberty_path in message
    assert "this process can read it" in message
    assert f"search root: {search_root}" in message
    assert str(search_root) in message


def test_stubbed_route_stage_drt_0305_surfaces_the_hint(tmp_path, monkeypatch):
    """The diagnosis reaches the caller through `PlaceAndRouteError`, i.e.
    through `klt place-and-route`'s own JSON `error.message` -- not just
    through the helper that builds it."""
    request_path = _setup_success_env(tmp_path, monkeypatch)

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-1080-gab6fd26351 \n")
        script_path = cmd[-1]
        stage = _stage_from_script_path(script_path)
        if stage == "route":
            return fake_completed(
                returncode=1, stdout=_DRT_0305_STDOUT, stderr=_DRT_0305_STDERR
            )
        checkpoint_out = _script_write_db_path(script_path)
        Path(checkpoint_out).write_text("fake odb\n")
        with open(cmd[-2], "w", encoding="utf-8") as handle:
            json.dump({**_CLOCK_METRICS, **_STAGE_METRICS[stage]}, handle)
        return fake_completed(returncode=0)

    patch_openroad_run(monkeypatch, fake_run)

    with pytest.raises(PlaceAndRouteError, match=r"DRT-0305.*zero_"):
        run_place_and_route(request_path)


def test_stubbed_missing_metrics_output(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, target_stage="floorplan", constraints=None, io=None
    )

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-771-gdeadbeef \n")
        script_path = cmd[-1]
        checkpoint_out = _script_write_db_path(script_path)
        Path(checkpoint_out).write_text("fake odb\n")
        return fake_completed(returncode=0)  # no metrics file written

    patch_openroad_run(monkeypatch, fake_run)

    with pytest.raises(PlaceAndRouteError, match="did not produce the expected"):
        run_place_and_route(request_path)


def test_stubbed_missing_openroad_binary(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, target_stage="floorplan", constraints=None, io=None
    )

    def fake_run(cmd, **kwargs):
        raise FileNotFoundError("no such file: openroad")

    patch_openroad_run(monkeypatch, fake_run)

    with pytest.raises(PlaceAndRouteError, match="could not launch openroad"):
        run_place_and_route(request_path)


def test_stubbed_engine_version_unresolvable(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, target_stage="floorplan", constraints=None, io=None
    )

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            raise FileNotFoundError("openroad vanished")
        script_path = cmd[-1]
        checkpoint_out = _script_write_db_path(script_path)
        Path(checkpoint_out).write_text("fake odb\n")
        with open(cmd[-2], "w", encoding="utf-8") as handle:
            json.dump({**_CLOCK_METRICS, **_STAGE_METRICS["floorplan"]}, handle)
        return fake_completed(returncode=0)

    patch_openroad_run(monkeypatch, fake_run)

    report = run_place_and_route(request_path)
    assert report["engine_version"] is None


# --------------------------------------------------------------------------- #
# Netlist pre-flight: `signed` qualifiers + bare-`x` constants (issue #1973)
#
# Both constructs reach `klt place-and-route` routinely from netlists that
# did NOT come from `klt synthesize` (hand-written, third-party, post-edited)
# and fail deterministically several stages into a real OpenROAD run --
# `signed` as OpenSTA's raw `STA-0171` syntax error at the floorplan stage,
# a bare `x` constant as TritonRoute's `DRT-0305` a full route attempt later.
# `_reject_unsupported_netlist_constructs` catches both up front, naming the
# construct and its 1-based netlist line number.
# --------------------------------------------------------------------------- #


#: A minimal well-formed structural netlist, used as the base the tests below
#: inject one defect into so the rejection is provably caused by that defect
#: and not by the surrounding text.
_CLEAN_NETLIST = """\
module gcd(clk, req_val, resp_msg);
  input clk;
  input req_val;
  output [15:0] resp_msg;
  wire [15:0] resp_msg;
  wire net1;
  sky130_fd_sc_hd__inv_2 _0_ (.A(req_val), .Y(net1));
endmodule
"""


def _reject_message(tmp_path, netlist_text: str) -> str:
    """Run `run_place_and_route` against a request whose netlist is
    `netlist_text`, and return the `PlaceAndRouteError` message it raised
    before reaching any PDK resolution or OpenROAD subprocess."""
    _write(tmp_path / "gcd_synth.v", netlist_text)
    request_path = _write_request(tmp_path / "request.json", _base_request())
    with pytest.raises(PlaceAndRouteError) as excinfo:
        run_place_and_route(request_path)
    return str(excinfo.value)


def test_preflight_rejects_signed_output_port_naming_the_line(tmp_path):
    """The original report's own Failure 1 (`output signed [15:0] sample;`):
    rejected up front with the construct and its line number named, instead
    of OpenSTA's bare `[ERROR STA-0171] <generated file> line N, syntax
    error` at the floorplan stage."""
    netlist = _CLEAN_NETLIST.replace(
        "  output [15:0] resp_msg;", "  output signed [15:0] resp_msg;"
    )

    message = _reject_message(tmp_path, netlist)

    assert "signed" in message
    assert "line 4" in message
    assert "output signed [15:0] resp_msg;" in message
    assert "klt synthesize" in message


def test_preflight_rejects_signed_wire_not_just_a_port(tmp_path):
    """Test-plan edge case: a `signed` *wire* declaration, not just a port
    -- the same failure, and caught by the same declaration-keyword anchor."""
    netlist = _CLEAN_NETLIST.replace("  wire net1;", "  wire signed [7:0] net1;")

    message = _reject_message(tmp_path, netlist)

    assert "signed" in message
    assert "line 6" in message


def test_preflight_rejects_multibit_x_constant_naming_the_line(tmp_path):
    """The original report's own Failure 2 shape -- a dangling Verilog
    `function` argument left at `5'hxx` -- rejected up front, naming the
    literal and its line, instead of costing a full route attempt to
    discover as `DRT-0305`."""
    netlist = _CLEAN_NETLIST.replace(
        "  wire net1;",
        "  wire net1;\n  wire [4:0] \\data_len$func$arg ;\n"
        "  assign \\data_len$func$arg  = 5'hxx;",
    )

    message = _reject_message(tmp_path, netlist)

    assert "5'hxx" in message
    assert "line 8" in message
    assert "DRT-0305" in message
    assert "klt synthesize" in message


def test_preflight_rejects_single_bit_x_constant(tmp_path):
    """A one-bit `1'bx` is the same defect at the smallest possible width."""
    netlist = _CLEAN_NETLIST.replace(
        "  wire net1;", "  wire net1;\n  assign net1 = 1'bx;"
    )

    message = _reject_message(tmp_path, netlist)

    assert "1'bx" in message


def test_preflight_reports_the_first_defect_when_both_are_present(tmp_path):
    """Test-plan edge case: a netlist carrying both defects at once. Both
    are already fatal, so the first in file order is reported -- the one a
    reader will go fix first."""
    netlist = _CLEAN_NETLIST.replace(
        "  output [15:0] resp_msg;", "  output signed [15:0] resp_msg;"
    ).replace("  wire net1;", "  wire net1;\n  assign net1 = 1'bx;")

    message = _reject_message(tmp_path, netlist)

    assert "signed" in message
    assert "line 4" in message


def test_preflight_accepts_signed_cast_in_an_expression(tmp_path):
    """`$signed(...)` is an expression-level cast every downstream reader
    accepts -- and precisely the RTL-side replacement
    `docs/guides/digital-review/rtl-style-guide.md` recommends for a
    `signed` port. It must never be flagged, so the pattern is anchored to a
    preceding declaration keyword rather than being a bare `\\bsigned\\b`."""
    netlist = _CLEAN_NETLIST.replace(
        "  wire net1;", "  wire net1;\n  assign net1 = $signed(req_val);"
    )
    _write(tmp_path / "gcd_synth.v", netlist)

    place_and_route._reject_unsupported_netlist_constructs(
        str(tmp_path / "gcd_synth.v")
    )


def test_preflight_accepts_resolved_constants_and_identifier_substrings(tmp_path):
    """No false positive on an ordinary resolved constant whose hex digits
    merely include letters (`8'hbe`, `16'd100`), nor on an identifier that
    contains `signed` as a substring (`unsigned_sum`)."""
    netlist = _CLEAN_NETLIST.replace(
        "  wire net1;",
        "  wire unsigned_sum;\n  wire net1;\n"
        "  assign net1 = 8'hbe;\n  assign unsigned_sum = 16'd100;",
    )
    _write(tmp_path / "gcd_synth.v", netlist)

    place_and_route._reject_unsupported_netlist_constructs(
        str(tmp_path / "gcd_synth.v")
    )


def test_preflight_ignores_constructs_inside_comments(tmp_path):
    """Comment-aware: a `signed` declaration or an x-constant quoted inside
    a `//` line comment or a multi-line `/* ... */` block -- Yosys's own
    generated netlist header banner is exactly such a block -- is prose, not
    a construct."""
    netlist = (
        "/* Generated by yosys\n"
        " * once emitted `output signed [15:0] sample;` here\n"
        " * and `assign foo = 5'hxx;` too\n"
        " */\n"
        "// wire signed [3:0] legacy;\n"
    ) + _CLEAN_NETLIST
    _write(tmp_path / "gcd_synth.v", netlist)

    place_and_route._reject_unsupported_netlist_constructs(
        str(tmp_path / "gcd_synth.v")
    )


def test_preflight_still_flags_code_after_a_block_comment_ends(tmp_path):
    """The comment blanking must resume scanning real code once `*/`
    closes -- a defect on the same line as the block comment's terminator is
    still a defect."""
    netlist = "/* banner */ wire signed [3:0] legacy;\n" + _CLEAN_NETLIST

    message = _reject_message(tmp_path, netlist)

    assert "signed" in message
    assert "line 1" in message


def test_preflight_leaves_a_clean_netlist_alone(tmp_path):
    """The control: the base netlist every test above injects into passes
    the pre-flight untouched, so each rejection is provably caused by the
    injected defect."""
    _write(tmp_path / "gcd_synth.v", _CLEAN_NETLIST)

    place_and_route._reject_unsupported_netlist_constructs(
        str(tmp_path / "gcd_synth.v")
    )


def test_preflight_leaves_the_real_corpus_netlist_alone(tmp_path):
    """No false positive on a real, full-size yosys-mapped sky130 netlist
    (`tests/corpus/statime/gcd_netlist.v`) -- the single strongest guard
    against this pre-flight rejecting netlists that route fine today."""
    corpus = Path(__file__).parent / "corpus" / "statime" / "gcd_netlist.v"

    place_and_route._reject_unsupported_netlist_constructs(str(corpus))


def test_blank_verilog_comments_preserves_line_numbering(tmp_path):
    """`blank_verilog_comments` replaces comment characters with spaces
    rather than deleting them, so a multi-line `/* ... */` does not collapse
    the line structure the caller reports line numbers against (which is
    exactly why `_strip_verilog_comments` cannot be reused here)."""
    text = "wire a;\n/* two\n   lines */ wire b;\nwire c; // trailing\n"

    lines = place_and_route.blank_verilog_comments(text)

    assert len(lines) == 4
    assert lines[0] == "wire a;"
    assert lines[1].strip() == ""
    assert lines[2].strip() == "wire b;"
    assert lines[3].strip() == "wire c;"


# --------------------------------------------------------------------------- #
# Non-sky130 cell library + `--pdk`/`--pdk-root` (issue #629)
# --------------------------------------------------------------------------- #


#: The nominal liberty corner, placement site and IO layers ORFS's own
#: `platforms/gf180/config.mk` names for this library (`TC_LIB_FILES` ->
#: `..__tt_025C_5v00.lib.gz`, `PLACE_SITE ?= GF018hv5v_green_sc9` for the
#: `9t` track option, `IO_PLACER_H/V ?= Metal3/Metal4`) -- used so the
#: fabricated install and request below mirror a real gf180mcu run rather
#: than carrying sky130's values under a gf180mcu name (issue #637).
_GF180MCU_CELL_LIBRARY = "gf180mcu_fd_sc_mcu9t5v0"
_GF180MCU_CORNER = "tt_025C_5v00"


def _setup_gf180mcu_success_env(tmp_path, monkeypatch, **request_overrides) -> str:
    """`_setup_success_env`'s gf180mcu twin: a fabricated `gf180mcuC` install
    shipping a `gf180mcu_fd_sc_mcu9t5v0` liberty/LEF/GDS set, plus a request
    whose floorplan site and IO layers match ORFS's own gf180 platform."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(
        install_root,
        "gf180mcuC",
        cell_library=_GF180MCU_CELL_LIBRARY,
        corner=_GF180MCU_CORNER,
    )
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    request = _base_request(
        pdk={"cell_library": _GF180MCU_CELL_LIBRARY, "corner": _GF180MCU_CORNER},
        io={"layer_h": "Metal3", "layer_v": "Metal4"},
        **request_overrides,
    )
    request["floorplan"]["site"] = "GF018hv5v_green_sc9"
    return _write_request(tmp_path / "request.json", request)


def test_stubbed_full_route_success_gf180mcu(tmp_path, monkeypatch):
    """A second, non-sky130 cell library reaches the `route` stage the same
    way sky130 does -- the liberty/LEF resolver was never sky130-specific,
    and `_CTS_BUFFER_CELLS`/`_ROUTING_LAYER_RANGE` now carry a real, verified
    `gf180mcu_fd_sc_mcu9t5v0` entry alongside sky130's (issue #629)."""
    request_path = _setup_gf180mcu_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    merge_calls = _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["def_path"] is not None
    assert os.path.isfile(report["def_path"])
    assert report["gds_path"] is not None
    assert os.path.isfile(report["gds_path"])
    assert report["verilog_path"] is not None
    assert os.path.isfile(report["verilog_path"])
    assert len(merge_calls) == 1

    provenance = report["provenance"]
    assert provenance["pdk"]["name"] == "gf180mcuC"
    assert provenance["deck"]["name"] == f"gf180mcu_fd_sc_mcu9t5v0__{_GF180MCU_CORNER}"


def _stage_script(request_path: str, stage: str, hdl_toplevel: str = "gcd") -> str:
    return os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        f"pnr_{hdl_toplevel}_{stage}.tcl",
    )


def test_gf180mcu_cts_and_route_scripts_carry_verified_reference_data(
    tmp_path, monkeypatch
):
    """Issue #637: both per-cell-library reference-data tables must reach the
    generated Tcl verbatim, with the values ORFS's own `platforms/gf180/
    config.mk` pins -- in particular `Metal2-Metal5`, **not**
    `Metal1-Metal5`.

    `MIN_ROUTING_LAYER ?= Metal2` there is deliberate: this library's
    standard cells pin out on `Metal1` itself (`buf_4`'s `I`/`Z` are both
    `LAYER Metal1` in the platform's own `..._9t_sc.lef`), so `Metal1` is
    reserved for pin access and intra-cell/power-rail geometry rather than
    opened up to free signal routing. sky130hd's cells pin out on `li1`
    instead, which is why its own entry legitimately does start at `met1` --
    see the sky130 counterpart test below."""
    request_path = _setup_gf180mcu_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    cts_lines = _script_lines(_stage_script(request_path, "cts"))
    assert (
        "clock_tree_synthesis -root_buf gf180mcu_fd_sc_mcu9t5v0__buf_4 "
        "-buf_list gf180mcu_fd_sc_mcu9t5v0__buf_4 "
        "-sink_clustering_enable -obstruction_aware"
    ) in cts_lines
    # The platform's own `MIN_BUF_CELL_AND_PORTS` names a `dlya` delay cell
    # (a hold-fixing buffer) -- the wrong shape for a clock-tree root buffer,
    # and deliberately not what this table carries.
    assert not any("dlya" in line for line in cts_lines)

    route_lines = _script_lines(_stage_script(request_path, "route"))
    assert "set_routing_layers -signal Metal2-Metal5" in route_lines
    assert not any("Metal1-Metal5" in line for line in route_lines)
    # sky130's lowercase `met*` convention must never leak into a gf180mcu
    # run -- the layer name is passed through to OpenROAD verbatim.
    assert not any("met1-met5" in line for line in route_lines)
    # Issue #759: the gf180mcu antenna-diode cell (`_ANTENNA_DIODE_CELLS`),
    # verified against `platforms/gf180/lef/gf180mcu_5LM_1TM_9K_9t_sc.lef`'s
    # only `CLASS core ANTENNACELL`-marked macro.
    assert "repair_antennas gf180mcu_fd_sc_mcu9t5v0__antenna" in route_lines
    assert not any("sky130_fd_sc_hd__diode_2" in line for line in route_lines)


# --------------------------------------------------------------------------- #
# sg13g2_stdcell (IHP SG13G2, issue #1784)
# --------------------------------------------------------------------------- #

#: The nominal liberty corner, placement site and IO layers IHP's own
#: LibreLane platform config names for this library
#: (`libs.tech/librelane/config.tcl`/`libs.tech/librelane/sg13g2_stdcell/
#: config.tcl`, IHP-Open-PDK v0.3.0: `DEFAULT_CORNER "nom_typ_1p20V_25C"`,
#: `PLACE_SITE "CoreSite"`, `FP_IO_HLAYER "Metal3"` / `FP_IO_VLAYER
#: "Metal2"`) -- used so the fabricated install and request below mirror a
#: real sg13g2_stdcell run rather than carrying sky130's values under an
#: sg13g2_stdcell name. The fabricated fixture still uses this test file's
#: own `_make_pdk_install` open_pdks-shaped layout (`<cell_library>__
#: <corner>.lib`/`techlef/<cell_library>__<corner>.tlef`) rather than a real
#: IHP-Open-PDK install's own single-underscore, no-`techlef/`-directory
#: naming -- `single_underscore_naming=True`/`ihp_style_lef=True` fabricate
#: that real shape instead, exercised directly by
#: `test_resolve_liberty_nominal_corner_default_ihp_stdcell_shape`/
#: `test_resolve_lef_ihp_stdcell_shape` above (issue #1790, since resolved)
#: and by the real-install-gated
#: `test_integration_real_openroad_gcd_worked_example_sg13g2` integration
#: test below. These tests exercise the platform tables themselves --
#: `_CTS_BUFFER_CELLS`/`_ROUTING_LAYER_RANGE`/`_ANTENNA_DIODE_CELLS`/etc --
#: in isolation from that separate resolver concern, the same way every
#: other non-sky130 platform test in this file already does.
_SG13G2_CELL_LIBRARY = "sg13g2_stdcell"
_SG13G2_CORNER = "typ_1p20V_25C"


def _setup_sg13g2_success_env(tmp_path, monkeypatch, **request_overrides) -> str:
    """`_setup_success_env`'s sg13g2_stdcell twin: a fabricated `ihp-sg13g2C`
    install shipping a `sg13g2_stdcell` liberty/LEF/GDS set, plus a request
    whose floorplan site and IO layers match IHP's own LibreLane platform
    config."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(
        install_root,
        "ihp-sg13g2C",
        cell_library=_SG13G2_CELL_LIBRARY,
        corner=_SG13G2_CORNER,
    )
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    request = _base_request(
        pdk={"cell_library": _SG13G2_CELL_LIBRARY, "corner": _SG13G2_CORNER},
        io={"layer_h": "Metal3", "layer_v": "Metal2"},
        **request_overrides,
    )
    request["floorplan"]["site"] = "CoreSite"
    return _write_request(tmp_path / "request.json", request)


def test_stubbed_full_route_success_sg13g2_stdcell(tmp_path, monkeypatch):
    """A third, non-sky130/gf180mcu cell library reaches the `route` stage
    the same way the others do -- `_CTS_BUFFER_CELLS`/`_ROUTING_LAYER_RANGE`/
    `_ANTENNA_DIODE_CELLS`/`_FILLER_CELLS`/`_EXTRACT_DECK_FOR_CELL_LIBRARY`
    now each carry a real, verified `sg13g2_stdcell` entry (issue #1784)."""
    request_path = _setup_sg13g2_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    merge_calls = _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["def_path"] is not None
    assert os.path.isfile(report["def_path"])
    assert report["gds_path"] is not None
    assert os.path.isfile(report["gds_path"])
    assert report["verilog_path"] is not None
    assert os.path.isfile(report["verilog_path"])
    assert len(merge_calls) == 1

    provenance = report["provenance"]
    assert provenance["pdk"]["name"] == "ihp-sg13g2C"
    assert provenance["deck"]["name"] == f"sg13g2_stdcell__{_SG13G2_CORNER}"


def test_sg13g2_cts_and_route_scripts_carry_verified_reference_data(
    tmp_path, monkeypatch
):
    """Issue #1784: both per-cell-library reference-data tables must reach
    the generated Tcl verbatim, with the values IHP's own LibreLane platform
    config pins -- in particular `Metal2-TopMetal2` (`RT_MIN_LAYER`/
    `RT_MAX_LAYER`), **not** sky130's `met1-met5` or gf180mcu's
    `Metal2-Metal5`, and `sg13g2_buf_16` (`CTS_ROOT_BUFFER`), not either
    other platform's `buf_4`."""
    request_path = _setup_sg13g2_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    cts_lines = _script_lines(_stage_script(request_path, "cts"))
    assert (
        "clock_tree_synthesis -root_buf sg13g2_buf_16 "
        "-buf_list sg13g2_buf_16 "
        "-sink_clustering_enable -obstruction_aware"
    ) in cts_lines
    assert not any("buf_4" in line for line in cts_lines)

    route_lines = _script_lines(_stage_script(request_path, "route"))
    assert "set_routing_layers -signal Metal2-TopMetal2" in route_lines
    assert not any("Metal2-Metal5" in line for line in route_lines)
    assert not any("met1-met5" in line for line in route_lines)
    # Issue #1784: the sg13g2_stdcell antenna-diode cell
    # (`_ANTENNA_DIODE_CELLS`), verified against
    # `libs.ref/sg13g2_stdcell/lef/sg13g2_stdcell.lef`'s only `CLASS CORE
    # ANTENNACELL`-marked macro, and IHP's own LibreLane `DIODE_CELL`
    # platform-config field.
    assert "repair_antennas sg13g2_antennanp" in route_lines
    assert not any("sky130_fd_sc_hd__diode_2" in line for line in route_lines)
    assert not any("gf180mcu_fd_sc_mcu9t5v0__antenna" in line for line in route_lines)


#: IHP's own LibreLane PDN geometry for `sg13g2_stdcell`, bottom-to-top:
#: the `Metal1` row rail plus the `TopMetal1`/`TopMetal2` strap pair
#: (`libs.tech/librelane/config.tcl`'s `PDN_RAIL_LAYER`/`PDN_RAIL_OFFSET`
#: and `PDN_{VERTICAL,HORIZONTAL}_LAYER`/`PDN_{V,H}WIDTH`/`_SPACING`/
#: `_PITCH`/`_OFFSET`, plus `sg13g2_stdcell/config.tcl`'s own
#: `PDN_RAIL_WIDTH 0.44`; the rail's `pitch_um` is this repo's own
#: derivation -- 2x the 3.78 um `CoreSite` row height, i.e. one VDD/VSS
#: rail pair -- since `-followpins` takes its placement from the rows
#: themselves). This exact block was driven through a real
#: `openroad/orfs` run against a real IHP-Open-PDK v0.3.0 install (issue
#: #2441) -- see `docs/cli/place-and-route.md`'s "Live verification"
#: section for that run's own numbers.
#:
#: Read out of the shipped `"sg13g2"` preset (issue #2447) rather than
#: transcribed a second time: these tests drive it as an *explicit*
#: `request.power.straps` block (the pre-preset path, which must keep
#: working), so duplicating the numbers here would let the two copies drift
#: silently -- the one thing presets exist to prevent. The literal,
#: independently-transcribed copy that guards against a typo in the table
#: itself lives in `_EXPECTED_PRESET_STRAPS["sg13g2"]` above, which is
#: where that assertion belongs.
_SG13G2_STRAPS = [
    dict(strap) for strap in place_and_route._PDN_PRESETS["sg13g2"]["straps"]
]


def test_sg13g2_stdcell_power_run_skips_tapcell_instead_of_raising(
    tmp_path, monkeypatch
):
    """Issue #2441 (superseding #1784's original posture): `sg13g2_stdcell`
    still has no `_TAPCELL_CELLS` entry -- this standard-cell library ships
    no tap/endcap cells at all (IHP's own LibreLane config: `"There are no
    endcap and welltie cells in ihp-sg13g2"`) -- but that fact is now
    recorded explicitly in `_NO_TAPCELL_LIBRARIES`, so a `request.power` run
    skips *only* the `tapcell` Tcl line and builds the rest of the PDN,
    rather than raising. The library's own PDK asks for a full PDN grid
    independent of the tapcell step, so refusing one was the wrong answer.

    The two response fields that name a master it has none of are `null`,
    never a fabricated name.
    """
    assert _SG13G2_CELL_LIBRARY not in place_and_route._TAPCELL_CELLS
    assert _SG13G2_CELL_LIBRARY in place_and_route._NO_TAPCELL_LIBRARIES

    request_path = _setup_sg13g2_success_env(
        tmp_path,
        monkeypatch,
        power={"straps": _SG13G2_STRAPS},
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    power = report["power"]
    assert power["pdn"] is True
    assert power["global_connect"] is True
    assert power["tapcell_master"] is None
    assert power["tapless"] is True
    assert power["endcap_master"] is None
    assert power["filler_masters"] == ["sg13g2_fill_1", "sg13g2_fill_2"]
    assert [strap["layer"] for strap in power["straps"]] == [
        "Metal1",
        "TopMetal1",
        "TopMetal2",
    ]
    assert [connect["layers"] for connect in power["connects"]] == [
        ["Metal1", "TopMetal1"],
        ["TopMetal1", "TopMetal2"],
    ]
    # Issue #1442's fallback is `request.power`'s complement, never active
    # alongside it -- including on this no-tapcell path.
    assert power["row_rail"]["emitted"] is False


def test_sg13g2_power_scripts_omit_tapcell_but_keep_global_connect_and_pdngen(
    tmp_path, monkeypatch
):
    """Issue #2441: the *only* difference in the generated Tcl for a
    no-tapcell library is the missing `tapcell` line. Every other
    power-delivery call -- `add_global_connection`/`global_connect`,
    `set_voltage_domain`/`define_pdn_grid`/`add_pdn_stripe`/
    `add_pdn_connect`/`pdngen`, and the `"route"` stage's own
    `filler_placement` -- is emitted exactly as it is for a library with
    tapcells, at exactly the same insertion points.

    The values asserted here are the ones a real `openroad/orfs` run
    against a real IHP-Open-PDK v0.3.0 install accepted (issue #2441).
    """
    request_path = _setup_sg13g2_success_env(
        tmp_path,
        monkeypatch,
        power={"straps": _SG13G2_STRAPS},
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    floorplan_lines = _script_lines(_stage_script(request_path, "floorplan"))
    assert not any(line.startswith("tapcell") for line in floorplan_lines)
    assert (
        "add_global_connection -net {VDD} -inst_pattern {.*} "
        "-pin_pattern {^VDD$} -power" in floorplan_lines
    )
    assert (
        "add_global_connection -net {VSS} -inst_pattern {.*} "
        "-pin_pattern {^VSS$} -ground" in floorplan_lines
    )
    assert floorplan_lines.count("global_connect") == 1
    assert (
        "set_voltage_domain -name {CORE} -power {VDD} -ground {VSS}" in floorplan_lines
    )
    assert (
        "define_pdn_grid -name {grid} -voltage_domains {CORE} -pins {TopMetal2}"
        in floorplan_lines
    )
    assert (
        "add_pdn_stripe -grid {grid} -layer {Metal1} -width {0.44} "
        "-pitch {7.56} -offset {0.0} -followpins" in floorplan_lines
    )
    assert (
        "add_pdn_stripe -grid {grid} -layer {TopMetal1} -width {2.2} "
        "-spacing {4.0} -pitch {75.6} -offset {13.6}" in floorplan_lines
    )
    assert (
        "add_pdn_stripe -grid {grid} -layer {TopMetal2} -width {2.2} "
        "-spacing {4.0} -pitch {75.6} -offset {13.6}" in floorplan_lines
    )
    assert "add_pdn_connect -grid {grid} -layers {Metal1 TopMetal1}" in floorplan_lines
    assert (
        "add_pdn_connect -grid {grid} -layers {TopMetal1 TopMetal2}" in floorplan_lines
    )
    assert "pdngen" in floorplan_lines
    # Same insertion point as every other platform: after `make_tracks`,
    # before that stage's own `write_db` -- the PDN block just starts at
    # `add_global_connection` here instead of at `tapcell`.
    floorplan_write_db_index = next(
        i for i, line in enumerate(floorplan_lines) if line.startswith("write_db ")
    )
    assert (
        floorplan_lines.index("make_tracks")
        < floorplan_lines.index("pdngen")
        < floorplan_write_db_index
    )

    route_lines = _script_lines(_stage_script(request_path, "route"))
    assert "filler_placement {sg13g2_fill_1 sg13g2_fill_2}" in route_lines
    assert route_lines.count("global_connect") == 1
    # `-remove_cells` strips only the fillers: this library places no
    # tapcell/endcap instances to strip, so it must name none.
    assert any(
        line.startswith("write_verilog ")
        and line.endswith("-remove_cells {sg13g2_fill_1 sg13g2_fill_2}")
        for line in route_lines
    )


def _sg13g2_abutment_straps(extend: bool) -> list[dict[str, object]]:
    """The documented `sg13g2` recipe as explicit straps with the boundary
    opt-in (issue #9946) on the two top metals and left off the rail."""
    straps = [dict(strap) for strap in _SG13G2_STRAPS]
    for strap in straps[1:]:
        strap["extend_to_boundary"] = extend
    return straps


@pytest.mark.parametrize("extend", [True, False])
def test_sg13g2_strap_extend_to_boundary_reaches_only_the_flagged_stripes(
    tmp_path, monkeypatch, extend
):
    """Issue #9946: `straps[].extend_to_boundary` -> `add_pdn_stripe
    -extend_to_boundary`, appended to that strap's own call and nothing
    else. The flag is the last token so every call's existing prefix is
    byte-identical; the `Metal1` rail that did not ask for it is unchanged,
    and so are `define_pdn_grid`/`add_pdn_connect`/`pdngen`. An explicit
    `false` produces the same Tcl as an omitted key."""
    request_path = _setup_sg13g2_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={"straps": _sg13g2_abutment_straps(extend)},
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    floorplan_lines = _script_lines(_stage_script(request_path, "floorplan"))
    stripes = [line for line in floorplan_lines if line.startswith("add_pdn_stripe")]
    assert len(stripes) == 3
    assert stripes[0] == (
        "add_pdn_stripe -grid {grid} -layer {Metal1} -width {0.44} "
        "-pitch {7.56} -offset {0.0} -followpins"
    )
    suffix = " -extend_to_boundary" if extend else ""
    assert stripes[1] == (
        "add_pdn_stripe -grid {grid} -layer {TopMetal1} -width {2.2} "
        f"-spacing {{4.0}} -pitch {{75.6}} -offset {{13.6}}{suffix}"
    )
    assert stripes[2] == (
        "add_pdn_stripe -grid {grid} -layer {TopMetal2} -width {2.2} "
        f"-spacing {{4.0}} -pitch {{75.6}} -offset {{13.6}}{suffix}"
    )
    flagged = [line for line in floorplan_lines if "-extend_to_boundary" in line]
    assert flagged == (stripes[1:] if extend else [])
    assert (
        "define_pdn_grid -name {grid} -voltage_domains {CORE} -pins {TopMetal2}"
        in floorplan_lines
    )
    assert "add_pdn_connect -grid {grid} -layers {Metal1 TopMetal1}" in floorplan_lines
    assert (
        "add_pdn_connect -grid {grid} -layers {TopMetal1 TopMetal2}" in floorplan_lines
    )
    assert floorplan_lines.count("pdngen") == 1


def test_power_still_raises_for_a_library_in_neither_tapcell_table(
    tmp_path, monkeypatch
):
    """Issue #2441's own guardrail: the no-tapcell skip is an explicit
    per-library allowlist, never a "missing from `_TAPCELL_CELLS` => skip
    it" fallback. A library with every *other* power table populated but no
    entry in either tapcell table is an *unverified* library, not a
    verified tap-cell-less one, and must keep failing loudly."""
    _isolate_pdk(monkeypatch, tmp_path)
    monkeypatch.setitem(
        place_and_route._POWER_PIN_PATTERNS,
        "acme_fd_sc_hd",
        place_and_route._POWER_PIN_PATTERNS["sky130_fd_sc_hd"],
    )
    monkeypatch.setitem(
        place_and_route._FILLER_CELLS, "acme_fd_sc_hd", ("acme_fd_sc_hd__fill_1",)
    )
    assert "acme_fd_sc_hd" not in place_and_route._TAPCELL_CELLS
    assert "acme_fd_sc_hd" not in place_and_route._NO_TAPCELL_LIBRARIES
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "acmeA", cell_library="acme_fd_sc_hd")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(
            pdk={"cell_library": "acme_fd_sc_hd", "corner": "tt_025C_1v80"},
            target_stage="floorplan",
            constraints=None,
            io=None,
            power={"straps": _BASE_STRAPS},
        ),
    )
    with pytest.raises(
        PlaceAndRouteError,
        match=(
            r"no tapcell master known for standard-cell library 'acme_fd_sc_hd' "
            r"\(supported: .*; libraries with no tap/endcap cells at all: "
            r"sg13g2_stdcell\)"
        ),
    ):
        run_place_and_route(request_path)


#: The `7t` track-option twin of `_GF180MCU_CELL_LIBRARY`/`_GF180MCU_CORNER`
#: above (issue #1649): same platform, same nominal corner and IO layers --
#: `platforms/gf180/config.mk` only varies `PLACE_SITE` by `TRACK_OPTION`
#: (`GF018hv5v_mcu_sc7` for `7t`, vs. `GF018hv5v_green_sc9` for `9t`).
_GF180MCU_7T_CELL_LIBRARY = "gf180mcu_fd_sc_mcu7t5v0"


def _setup_gf180mcu_7t_success_env(tmp_path, monkeypatch, **request_overrides) -> str:
    """`_setup_gf180mcu_success_env`'s `7t` twin: a fabricated `gf180mcuC`
    install shipping a `gf180mcu_fd_sc_mcu7t5v0` liberty/LEF/GDS set."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(
        install_root,
        "gf180mcuC",
        cell_library=_GF180MCU_7T_CELL_LIBRARY,
        corner=_GF180MCU_CORNER,
    )
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    request = _base_request(
        pdk={"cell_library": _GF180MCU_7T_CELL_LIBRARY, "corner": _GF180MCU_CORNER},
        io={"layer_h": "Metal3", "layer_v": "Metal4"},
        **request_overrides,
    )
    request["floorplan"]["site"] = "GF018hv5v_mcu_sc7"
    return _write_request(tmp_path / "request.json", request)


def test_stubbed_full_route_success_gf180mcu_7t(tmp_path, monkeypatch):
    """The `gf180mcu_fd_sc_mcu7t5v0` (7-track) twin of
    `test_stubbed_full_route_success_gf180mcu` (issue #1649): the six
    per-cell-library reference tables now carry a verified `7t5v0` entry
    alongside the existing `9t5v0` one, so a `7t` run reaches the `route`
    stage the same way."""
    request_path = _setup_gf180mcu_7t_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    merge_calls = _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["def_path"] is not None
    assert os.path.isfile(report["def_path"])
    assert report["gds_path"] is not None
    assert os.path.isfile(report["gds_path"])
    assert report["verilog_path"] is not None
    assert os.path.isfile(report["verilog_path"])
    assert len(merge_calls) == 1

    provenance = report["provenance"]
    assert provenance["pdk"]["name"] == "gf180mcuC"
    assert provenance["deck"]["name"] == f"gf180mcu_fd_sc_mcu7t5v0__{_GF180MCU_CORNER}"


def test_gf180mcu_7t_cts_and_route_scripts_carry_verified_reference_data(
    tmp_path, monkeypatch
):
    """Issue #1649: `gf180mcu_fd_sc_mcu7t5v0`'s `_CTS_BUFFER_CELLS`/
    `_ROUTING_LAYER_RANGE`/`_ANTENNA_DIODE_CELLS`/`_TAPCELL_CELLS`/
    `_FILLER_CELLS` entries reach the generated Tcl verbatim -- the same
    `Metal2-Metal5` range and cell-naming shape as the `9t` sibling, just
    with the `7t5v0` cell-library prefix."""
    request_path = _setup_gf180mcu_7t_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    cts_lines = _script_lines(_stage_script(request_path, "cts"))
    assert (
        "clock_tree_synthesis -root_buf gf180mcu_fd_sc_mcu7t5v0__buf_4 "
        "-buf_list gf180mcu_fd_sc_mcu7t5v0__buf_4 "
        "-sink_clustering_enable -obstruction_aware"
    ) in cts_lines

    route_lines = _script_lines(_stage_script(request_path, "route"))
    assert "set_routing_layers -signal Metal2-Metal5" in route_lines
    assert not any("Metal1-Metal5" in line for line in route_lines)
    assert "repair_antennas gf180mcu_fd_sc_mcu7t5v0__antenna" in route_lines
    assert not any("gf180mcu_fd_sc_mcu9t5v0__antenna" in line for line in route_lines)


def test_sky130hd_cts_and_route_scripts_carry_verified_reference_data(
    tmp_path, monkeypatch
):
    """The sky130hd counterpart of the gf180mcu guard above (issue #637):
    `met1-met5` per ORFS's `platforms/sky130hd/config.mk`
    (`MIN_ROUTING_LAYER ?= met1`, `MAX_ROUTING_LAYER ?= met5`), and the
    `sky130_fd_sc_hd__buf_4` that platform's own `MIN_BUF_CELL_AND_PORTS`
    names. Pins the two entries against an accidental cross-PDK edit."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    cts_lines = _script_lines(_stage_script(request_path, "cts"))
    assert (
        "clock_tree_synthesis -root_buf sky130_fd_sc_hd__buf_4 "
        "-buf_list sky130_fd_sc_hd__buf_4 "
        "-sink_clustering_enable -obstruction_aware"
    ) in cts_lines

    route_lines = _script_lines(_stage_script(request_path, "route"))
    assert "set_routing_layers -signal met1-met5" in route_lines
    # Issue #759: the sky130hd antenna-diode cell (`_ANTENNA_DIODE_CELLS`),
    # verified against `platforms/sky130hd/lef/sky130_fd_sc_hd_merged.lef`'s
    # only `CLASS CORE ANTENNACELL`-marked macro -- the same cell the survey
    # itself flagged as an unverified [LIT]-tier recollection, now confirmed.
    assert "repair_antennas sky130_fd_sc_hd__diode_2" in route_lines
    assert not any("gf180mcu_fd_sc_mcu9t5v0__antenna" in line for line in route_lines)


def test_route_stage_script_writes_the_as_built_verilog_netlist(tmp_path, monkeypatch):
    """Issue #996: the `"route"` stage must emit OpenROAD's own
    `write_verilog` (the `dbSta` command declared in
    `src/dbSta/src/dbReadVerilog.tcl`, forwarding to
    `sta::write_verilog_cmd` -- the same command ORFS calls in its
    `flow/scripts/final_outputs.tcl` to write `6_final.v`) alongside its
    existing `write_def`, so the netlist a golden-reference LVS run uses as
    its reference reflects the CTS buffers / `repair_timing` resizes /
    `repair_antennas` diodes this command itself inserted.

    Mirrors `tests/test_synthesize.py`'s own `_WRITE_VERILOG_RE` check for
    the Yosys-side `write_verilog` line in the generated `.ys` script.

    `request.power` is omitted here (the default `_setup_success_env`
    request), but `sky130_fd_sc_hd` is still covered by issue #1442's
    row-rail fallback, which drives this same stage's `filler_placement`
    call -- so the `write_verilog` line below does carry a trailing
    `-remove_cells` clause for those filler masters, unlike a cell library
    (or, before #1442, any `request.power`-less run) with no row-rail
    fallback at all."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    route_script = _stage_script(request_path, "route")
    route_lines = _script_lines(route_script)

    output_dir = os.path.join(os.path.dirname(request_path), ".klt", "place-and-route")
    expected = os.path.join(output_dir, "gcd.v")
    assert any(line.startswith(f"write_verilog {expected}") for line in route_lines)
    assert _script_write_verilog_path(route_script) == expected

    # Additive, not a replacement: `write_def` still runs, and the netlist
    # is written from the same design state immediately after it.
    def_index = route_lines.index(f"write_def {os.path.join(output_dir, 'gcd.def')}")
    verilog_index = next(
        i
        for i, line in enumerate(route_lines)
        if line.startswith(f"write_verilog {expected}")
    )
    assert verilog_index == def_index + 1

    # Both artifacts must be written *after* every cell-inserting/resizing
    # call -- a netlist snapshot taken before them would reproduce exactly
    # the pre-CTS divergence this issue exists to remove.
    last_mutating_index = max(
        i
        for i, line in enumerate(route_lines)
        if line.startswith(("repair_antennas", "detailed_route", "global_route"))
    )
    assert verilog_index > last_mutating_index

    # Flags deliberately not passed -- see `_stage_script_lines`'s own
    # `"route"` branch for why each is omitted.
    assert not any("-include_pwr_gnd" in line for line in route_lines)
    # Issue #1442: `-remove_cells` *does* now appear here -- the row-rail
    # fallback's own `filler_placement` call inserted physical-only filler
    # instances above, so this flag strips exactly those from the as-built
    # netlist (see `_stage_script_lines`'s own `physical_only_masters`
    # construction).
    assert (
        "-remove_cells {sky130_fd_sc_hd__fill_1 sky130_fd_sc_hd__fill_2 "
        "sky130_fd_sc_hd__fill_4 sky130_fd_sc_hd__fill_8}"
    ) in route_lines[verilog_index]
    assert not any("write_verilog -sort" in line for line in route_lines)


def test_only_the_route_stage_writes_the_as_built_verilog_netlist(
    tmp_path, monkeypatch
):
    """Issue #996's own open design question, resolved explicitly: the
    artifact is written at `"route"` only, never at `"cts"` (nor earlier).

    It exists to be the netlist counterpart of a *routed* layout, and
    `"route"` is the only stage that produces one -- a cts-stage snapshot
    would describe a state no shippable layout corresponds to (it predates
    `repair_antennas`'s diode insertions) and would need a second response
    field with no `def_path`/`gds_path` to pair with."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    for stage in ("floorplan", "place", "cts"):
        assert _script_write_verilog_path(_stage_script(request_path, stage)) is None
    assert _script_write_verilog_path(_stage_script(request_path, "route")) is not None


def test_verilog_path_response_field_names_the_script_written_artifact(
    tmp_path, monkeypatch
):
    """Issue #996: the response's additive `verilog_path` must be exactly
    the path the generated route-stage Tcl handed `write_verilog` -- the
    same recomputed-not-threaded convention `def_path` already follows."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["verilog_path"] == _script_write_verilog_path(
        _stage_script(request_path, "route")
    )
    assert os.path.isfile(report["verilog_path"])
    # Additive only -- `schema_version` stays at 1 per `docs/json-contract.md`
    # ("adding new fields does not [require a bump]"), and neither existing
    # artifact field is displaced.
    assert report["schema_version"] == 1
    assert report["def_path"].endswith("gcd.def")
    assert report["gds_path"].endswith("gcd.gds")
    assert report["verilog_path"].endswith("gcd.v")
    # Never collides with `klt synthesize`'s own `<top>_synth.v` netlist,
    # which is the *input* to this run.
    assert not report["verilog_path"].endswith("_synth.v")


def test_route_stage_runs_post_route_antenna_repair(tmp_path, monkeypatch):
    """Issue #759 (P&R survey section 2.7/3.3, priority 3): `repair_antennas`
    must run after `detailed_route` and before `write_def`, followed by a
    reroute pass (mirroring ORFS's own `flow/scripts/detail_route.tcl`, which
    re-runs `detailed_route` immediately after `repair_antennas` to route/
    legalize each newly inserted diode instance) and `check_antennas` to
    report the post-repair violation count."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    route_lines = _script_lines(_stage_script(request_path, "route"))
    detailed_route_indices = [
        i for i, line in enumerate(route_lines) if line.startswith("detailed_route")
    ]
    repair_index = next(
        i for i, line in enumerate(route_lines) if line.startswith("repair_antennas")
    )
    check_index = route_lines.index("check_antennas")
    write_def_index = next(
        i for i, line in enumerate(route_lines) if line.startswith("write_def")
    )

    # detailed_route -> repair_antennas -> detailed_route (reroute) ->
    # check_antennas -> ... -> write_def, in that order.
    assert len(detailed_route_indices) == 2
    assert detailed_route_indices[0] < repair_index < detailed_route_indices[1]
    assert detailed_route_indices[1] < check_index < write_def_index


def test_route_stage_omits_critical_nets_percentage_flag_by_default(
    tmp_path, monkeypatch
):
    """Issue #939: `request.route_critical_nets_percentage` omitted must
    reproduce the original `global_route` call apart from the `-verbose` flag
    (issue #2994) -- no critical-nets flag emitted,
    the A/B disable path."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    route_lines = _script_lines(_stage_script(request_path, "route"))
    assert "global_route -verbose" in route_lines
    assert not any("critical_nets_percentage" in line for line in route_lines)


def test_route_stage_passes_critical_nets_percentage_flag_when_requested(
    tmp_path, monkeypatch
):
    """Issue #939 (native-routing survey section 4.1): a real
    `global_route -critical_nets_percentage <percent>` flag, confirmed
    against OpenROAD's own upstream `src/grt/src/GlobalRouter.tcl`/
    `src/grt/README.md` (no live container available in this pass -- see
    the module docstring's methodology note). Opt-in via
    `request.route_critical_nets_percentage`."""
    request_path = _setup_success_env(
        tmp_path, monkeypatch, route_critical_nets_percentage=30
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    route_lines = _script_lines(_stage_script(request_path, "route"))
    assert "global_route -verbose -critical_nets_percentage 30" in route_lines


@pytest.mark.parametrize("value", [-1, 101, 1.5, "30", True])
def test_route_critical_nets_percentage_rejects_invalid_values(
    tmp_path, monkeypatch, value
):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, route_critical_nets_percentage=value
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    with pytest.raises(PlaceAndRouteError, match="route_critical_nets_percentage"):
        run_place_and_route(request_path)


def test_congestion_and_density_knobs_default_to_prior_tcl(tmp_path, monkeypatch):
    """Issue #4716: omitted fields leave the generated Tcl unchanged."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    place_lines = _script_lines(_stage_script(request_path, "place"))
    route_lines = _script_lines(_stage_script(request_path, "route"))
    assert any(
        line.startswith("global_placement -density 0.6 ") for line in place_lines
    )
    assert "global_route -verbose" in route_lines
    assert report["applied"] == {
        "placement_density": 0.6,
        "route_congestion_iterations": None,
        "route_allow_congestion": False,
        "signal_layers": "met1-met5",
    }


def test_congestion_and_density_knobs_emitted_when_requested(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        placement_density=0.45,
        route_congestion_iterations=60,
        route_allow_congestion=True,
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    place_lines = _script_lines(_stage_script(request_path, "place"))
    route_lines = _script_lines(_stage_script(request_path, "route"))
    assert any(
        line.startswith("global_placement -density 0.45 ") for line in place_lines
    )
    assert (
        "global_route -verbose -congestion_iterations 60 -allow_congestion"
        in route_lines
    )
    assert report["applied"] == {
        "placement_density": 0.45,
        "route_congestion_iterations": 60,
        "route_allow_congestion": True,
        "signal_layers": "met1-met5",
    }


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("placement_density", 0),
        ("placement_density", -0.1),
        ("placement_density", 1.5),
        ("placement_density", True),
        ("placement_density", "0.5"),
        ("route_congestion_iterations", 0),
        ("route_congestion_iterations", -3),
        ("route_congestion_iterations", 2.5),
        ("route_congestion_iterations", True),
        ("route_allow_congestion", 1),
        ("route_allow_congestion", "true"),
    ],
)
def test_congestion_and_density_knobs_reject_invalid_values(
    tmp_path, monkeypatch, field, value
):
    request_path = _setup_success_env(tmp_path, monkeypatch, **{field: value})
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    with pytest.raises(PlaceAndRouteError, match=field):
        run_place_and_route(request_path)


def test_route_stage_repeats_antenna_repair_pass_bounded_multi_pass(
    tmp_path, monkeypatch
):
    """Issue #939 (native-routing survey section 4.1): `-iterations` on
    `repair_antennas` itself is the wrong tool once `detailed_route` has
    already run (OpenROAD's own source warns against it -- see the module
    docstring's citation), so the bounded multi-pass option is built at the
    flow level instead: `request.max_antenna_repair_iterations` repeats the
    `repair_antennas`/`detailed_route` reroute pair that many times."""
    request_path = _setup_success_env(
        tmp_path, monkeypatch, max_antenna_repair_iterations=3
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    route_lines = _script_lines(_stage_script(request_path, "route"))
    detailed_route_indices = [
        i for i, line in enumerate(route_lines) if line.startswith("detailed_route")
    ]
    repair_indices = [
        i for i, line in enumerate(route_lines) if line.startswith("repair_antennas")
    ]
    # 1 initial detailed_route + 3 repair/reroute passes = 4 detailed_route
    # calls, 3 repair_antennas calls, strictly interleaved.
    assert len(detailed_route_indices) == 4
    assert len(repair_indices) == 3
    for repair_idx, before_dr, after_dr in zip(
        repair_indices,
        detailed_route_indices[:-1],
        detailed_route_indices[1:],
        strict=True,
    ):
        assert before_dr < repair_idx < after_dr


def test_max_antenna_repair_iterations_defaults_to_single_pass(tmp_path, monkeypatch):
    """Issue #939: omitting `request.max_antenna_repair_iterations`
    reproduces the original single repair+reroute pass byte-for-byte."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    route_lines = _script_lines(_stage_script(request_path, "route"))
    repair_indices = [
        i for i, line in enumerate(route_lines) if line.startswith("repair_antennas")
    ]
    assert len(repair_indices) == 1


@pytest.mark.parametrize("value", [-1, 9, 1.5, "3", True])
def test_max_antenna_repair_iterations_rejects_invalid_values(
    tmp_path, monkeypatch, value
):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, max_antenna_repair_iterations=value
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    with pytest.raises(PlaceAndRouteError, match="max_antenna_repair_iterations"):
        run_place_and_route(request_path)


# --------------------------------------------------------------------------- #
# Post-route multi-corner setup/hold sweep (issue #949,
# `docs/design/post-route-sta-survey.md` section 4.2) --
# `worst_setup_slack_ns`/`worst_hold_slack_ns`.
# --------------------------------------------------------------------------- #


def _corner_sweep_script(request_path: str, hdl_toplevel: str = "gcd") -> str:
    return os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        f"pnr_{hdl_toplevel}_route_corners.tcl",
    )


def test_corner_sweep_script_defines_every_shipped_corner(tmp_path, monkeypatch):
    """The generated sweep script `define_corners`s every `.lib` file the
    resolved cell library ships (not only the request's own nominal
    `pdk.corner`), then `read_liberty -corner <name>`s each -- confirmed
    live against a real `openroad/orfs:latest` container that
    `report_worst_slack_metric -setup`/`-hold` then automatically reports
    the worst value across every *loaded* corner (issue #949)."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A", corner="ss_100C_1v60")
    _make_pdk_install(install_root, "sky130A", corner="ff_n40C_1v95")
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    sweep_lines = _script_lines(_corner_sweep_script(request_path))
    define_corners_line = next(
        line for line in sweep_lines if line.startswith("define_corners")
    )
    tags = define_corners_line.split()[1:]
    assert sorted(tags) == ["ff_n40C_1v95", "ss_100C_1v60", "tt_025C_1v80"]
    for tag in tags:
        assert f"read_liberty -corner {tag} " in "\n".join(sweep_lines)

    # `define_corners` must precede every `read_liberty` in the session
    # (OpenSTA's own `STA-482` ordering rule).
    define_index = sweep_lines.index(define_corners_line)
    read_liberty_indices = [
        i for i, line in enumerate(sweep_lines) if line.startswith("read_liberty")
    ]
    assert all(define_index < i for i in read_liberty_indices)

    assert f"read_db {os.path.dirname(request_path)}" in "".join(
        line for line in sweep_lines if line.startswith("read_db")
    )
    # Issue #1709 appends `_design_rule_check_lines`'s own 6 lines after
    # these, so the WNS pair is no longer the script's own tail; issue #1866
    # then inserts the matching TNS pair immediately after the WNS pair,
    # still ahead of those 6 design-rule-check lines.
    assert sweep_lines[-10:-6] == [
        "report_worst_slack_metric -setup",
        "report_worst_slack_metric -hold",
        "report_tns_metric -setup",
        "report_tns_metric -hold",
    ]
    # No `write_db`/`write_def`/`read_verilog`/`link_design` -- this session
    # only re-derives timing over the route stage's own already-written
    # checkpoint.
    assert not any(line.startswith("write_db") for line in sweep_lines)
    assert not any(line.startswith("write_def") for line in sweep_lines)
    assert not any(line.startswith("read_verilog") for line in sweep_lines)
    assert not any(line.startswith("link_design") for line in sweep_lines)


def test_corner_sweep_excludes_ccsnoise_variant(tmp_path, monkeypatch):
    """A `_ccsnoise` `.lib` view must not reach `define_corners`/
    `read_liberty` -- see `pdk_cells.list_lib_corners`'s own docstring for the
    live-verified `STA-1140` collision this avoids (issue #949)."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    install_root = tmp_path / "install"
    lib_views_dir = install_root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "lib"
    (lib_views_dir / "sky130_fd_sc_hd__tt_025C_1v80_ccsnoise.lib").write_text(
        '    default_operating_conditions : "tt_025C_1v80";\n'
        "    nom_process : 1.0;\n"
        "    nom_temperature : 25.0;\n"
        "    nom_voltage : 1.8;\n",
        encoding="utf-8",
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    sweep_lines = _script_lines(_corner_sweep_script(request_path))
    define_corners_line = next(
        line for line in sweep_lines if line.startswith("define_corners")
    )
    assert define_corners_line == "define_corners tt_025C_1v80"
    assert not any("ccsnoise" in line for line in sweep_lines)


def test_corner_sweep_populates_worst_setup_and_hold_slack_fields(
    tmp_path, monkeypatch
):
    """End-to-end: the sweep's own `-metrics` dump populates
    `worst_setup_slack_ns`/`worst_hold_slack_ns` at both top level and the
    `"route"` stage entry, leaving the existing nominal-corner-only
    `worst_slack_ns` field untouched (issue #949's own backward-
    compatibility acceptance criterion)."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(
        monkeypatch,
        corner_sweep_metrics={
            "timing__setup__ws": -7.5,
            "timing__hold__ws": 0.25,
            "timing__setup__tns": -140.0,
            "timing__hold__tns": 0.0,
        },
    )
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["worst_setup_slack_ns"] == pytest.approx(-7.5)
    assert report["worst_hold_slack_ns"] == pytest.approx(0.25)
    assert report["worst_slack_ns"] == pytest.approx(-2.18828)  # unchanged
    route_stage = report["stages"][-1]
    assert route_stage["name"] == "route"
    assert route_stage["worst_setup_slack_ns"] == pytest.approx(-7.5)
    assert route_stage["worst_hold_slack_ns"] == pytest.approx(0.25)
    # Issue #1092: a single-shipped-corner library's per-corner breakdown is
    # a one-element array naming that corner, built directly from the
    # aggregate above -- no second OpenROAD invocation needed (see
    # `_run_corner_sweep`'s own `len(corners) == 1` docstring note).
    assert report["corners"] == [
        {
            "name": "tt_025C_1v80",
            "setup_slack_ns": -7.5,
            "hold_slack_ns": 0.25,
            # Issue #1866: that same combined session's own TNS pair.
            "total_negative_setup_slack_ns": -140.0,
            "total_negative_hold_slack_ns": 0.0,
            # Issue #1865: both slack values here are real measurements, not
            # OpenSTA's unconstrained sentinel.
            "timing_status": "constrained",
            # Issue #1709: the same entry now also carries that corner's own
            # design-rule verdict -- 0/0 here (the stub's clean-run default).
            "max_transition_violation_count": 0,
            "max_capacitance_violation_count": 0,
            "max_transition_violation_count_vs_library": 0,
            "max_capacitance_violation_count_vs_library": 0,
            "library_limit_report_path": None,
        }
    ]
    assert route_stage["corners"] == report["corners"]


def test_corner_sweep_skipped_when_target_stage_before_route(tmp_path, monkeypatch):
    """A `target_stage: "place"` run never reaches `"route"`, so the corner
    sweep never runs -- `worst_setup_slack_ns`/`worst_hold_slack_ns` are
    `null`, mirroring `route_drc_violation_count`'s own pre-`"route"`
    convention (issue #949)."""
    request_path = _setup_success_env(tmp_path, monkeypatch, target_stage="place")
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place"))

    report = run_place_and_route(request_path)

    assert report["stage_reached"] == "place"
    assert report["worst_setup_slack_ns"] is None
    assert report["worst_hold_slack_ns"] is None
    # Issue #1092: `corners` is `null`, not `[]`, pre-"route" -- same
    # `.get`-degrades-to-absent convention `worst_setup_slack_ns` follows.
    assert report["corners"] is None
    assert not os.path.isfile(_corner_sweep_script(request_path))


# --------------------------------------------------------------------------- #
# Corner-sweep per-corner breakdown + request-scoped `sweep_corners`
# (issue #1092).
# --------------------------------------------------------------------------- #


def test_corner_sweep_reports_per_corner_setup_and_hold_slack(tmp_path, monkeypatch):
    """A multi-corner library's `corners[]` breakdown names each swept
    corner's own setup/hold slack -- one single-corner OpenROAD invocation
    per corner (`_run_corner_sweep`'s `len(corners) > 1` branch), letting a
    caller identify which corner decided `worst_setup_slack_ns`/
    `worst_hold_slack_ns` without re-deriving it externally (issue #1092)."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A", corner="ss_100C_1v60")
    _make_pdk_install(install_root, "sky130A", corner="ff_n40C_1v95")
    _stub_openroad_success(
        monkeypatch,
        corner_sweep_metrics={
            "timing__setup__ws": -22.2093,
            "timing__hold__ws": 0.28443,
        },
        per_corner_sweep_metrics={
            "tt_025C_1v80": {
                "timing__setup__ws": -1.94402,
                "timing__hold__ws": 0.5,
                "timing__setup__tns": -3.88804,
                "timing__hold__tns": 0.0,
            },
            "ss_100C_1v60": {
                "timing__setup__ws": -22.2093,
                "timing__hold__ws": 1.2,
                "timing__setup__tns": -940.0,
                "timing__hold__tns": 0.0,
            },
            "ff_n40C_1v95": {
                "timing__setup__ws": -3.1,
                "timing__hold__ws": 0.28443,
                "timing__setup__tns": -6.2,
                "timing__hold__tns": -0.05,
            },
        },
    )
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["worst_setup_slack_ns"] == pytest.approx(-22.2093)
    assert report["worst_hold_slack_ns"] == pytest.approx(0.28443)
    corners_by_name = {entry["name"]: entry for entry in report["corners"]}
    assert set(corners_by_name) == {"tt_025C_1v80", "ss_100C_1v60", "ff_n40C_1v95"}
    assert corners_by_name["tt_025C_1v80"] == {
        "name": "tt_025C_1v80",
        "setup_slack_ns": pytest.approx(-1.94402),
        "hold_slack_ns": pytest.approx(0.5),
        # Issue #1866: that corner's own single-corner invocation's TNS pair.
        "total_negative_setup_slack_ns": pytest.approx(-3.88804),
        "total_negative_hold_slack_ns": pytest.approx(0.0),
        # Issue #1865: both slack values here are real measurements.
        "timing_status": "constrained",
        # Issue #1709: per-corner design-rule verdict rides in the same
        # entry -- 0/0 here (the stub's clean-run default).
        "max_transition_violation_count": 0,
        "max_capacitance_violation_count": 0,
        "max_transition_violation_count_vs_library": 0,
        "max_capacitance_violation_count_vs_library": 0,
        "library_limit_report_path": None,
    }
    assert corners_by_name["ss_100C_1v60"]["setup_slack_ns"] == pytest.approx(-22.2093)
    assert corners_by_name["ff_n40C_1v95"]["hold_slack_ns"] == pytest.approx(0.28443)
    # Issue #1866: two corners can share the same WNS while differing wildly
    # in TNS -- `ss_100C_1v60`'s -940ns (thousands of failing paths) versus
    # `ff_n40C_1v95`'s -6.2ns is exactly the "same row, very different design
    # state" gap this field closes.
    assert corners_by_name["ss_100C_1v60"][
        "total_negative_setup_slack_ns"
    ] == pytest.approx(-940.0)
    assert corners_by_name["ff_n40C_1v95"][
        "total_negative_setup_slack_ns"
    ] == pytest.approx(-6.2)
    assert corners_by_name["ff_n40C_1v95"][
        "total_negative_hold_slack_ns"
    ] == pytest.approx(-0.05)
    # The aggregate's deciding corner is derivable from the array: the
    # minimum (worst) setup slack among the three is `ss_100C_1v60`'s own
    # -22.2093, matching `worst_setup_slack_ns` above; the minimum hold
    # slack is `ff_n40C_1v95`'s own 0.28443, matching `worst_hold_slack_ns`.
    assert (
        min(report["corners"], key=lambda c: c["setup_slack_ns"])["name"]
        == "ss_100C_1v60"
    )
    assert (
        min(report["corners"], key=lambda c: c["hold_slack_ns"])["name"]
        == "ff_n40C_1v95"
    )


def test_sweep_corners_scopes_the_sweep_to_named_corners(tmp_path, monkeypatch):
    """`request.pdk.sweep_corners` narrows the swept set below the full
    shipped-corner enumeration -- the combined sweep script only
    `define_corners`s the requested subset, and `corners[]` only reports
    entries for the requested names (issue #1092)."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "sweep_corners": ["tt_025C_1v80", "ff_n40C_1v95"],
        },
    )
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A", corner="ss_100C_1v60")
    _make_pdk_install(install_root, "sky130A", corner="ff_n40C_1v95")
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    sweep_lines = _script_lines(_corner_sweep_script(request_path))
    define_corners_line = next(
        line for line in sweep_lines if line.startswith("define_corners")
    )
    tags = define_corners_line.split()[1:]
    assert sorted(tags) == ["ff_n40C_1v95", "tt_025C_1v80"]
    assert "ss_100C_1v60" not in "\n".join(sweep_lines)

    assert {entry["name"] for entry in report["corners"]} == {
        "tt_025C_1v80",
        "ff_n40C_1v95",
    }


def test_sweep_corners_empty_list_sweeps_nothing(tmp_path, monkeypatch):
    """An explicit `sweep_corners: []` is honoured literally -- distinct
    from omitting the field entirely (which sweeps everything) -- degrading
    `worst_setup_slack_ns`/`worst_hold_slack_ns`/`corners` to `null`/`[]`
    exactly like `_run_corner_sweep`'s own empty-``corners``-list
    short-circuit (issue #1092)."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "sweep_corners": [],
        },
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["worst_setup_slack_ns"] is None
    assert report["worst_hold_slack_ns"] is None
    assert report["corners"] == []
    assert not os.path.isfile(_corner_sweep_script(request_path))


def test_sweep_corners_unknown_name_raises(tmp_path, monkeypatch):
    """An unresolvable `sweep_corners` entry raises `PlaceAndRouteError`
    naming the unknown corner(s) and the corners that *are* valid --
    matching this module's existing unresolvable-request-field convention
    (issue #1092)."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "sweep_corners": ["tt_025C_1v80", "does_not_exist_corner"],
        },
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    with pytest.raises(
        PlaceAndRouteError, match="unknown corner.*does_not_exist_corner"
    ):
        run_place_and_route(request_path)


def test_sweep_corners_rejects_non_list(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "sweep_corners": "tt_025C_1v80",
        },
    )
    with pytest.raises(PlaceAndRouteError, match="sweep_corners must be a list"):
        run_place_and_route(request_path)


def test_sweep_corners_rejects_non_string_elements(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        pdk={
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
            "sweep_corners": ["tt_025C_1v80", 3],
        },
    )
    with pytest.raises(PlaceAndRouteError, match="sweep_corners must be a list"):
        run_place_and_route(request_path)


def test_place_stage_enables_routability_and_timing_driven_global_placement(
    tmp_path, monkeypatch
):
    """Issue #745 (P&R survey Priority 1): OpenROAD's `gpl` module already
    implements routability- and timing-driven global placement -- enabling
    both on the `place` stage's `global_placement` call is a pure flag
    addition, no new dependency. `-timing_driven` requires `create_clock` to
    already be in effect, which `_clock_lines` guarantees earlier in the same
    stage script."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    place_lines = _script_lines(_stage_script(request_path, "place"))
    assert any(
        "global_placement" in line
        and "-routability_driven" in line
        and "-timing_driven" in line
        for line in place_lines
    )


def test_cts_stage_runs_post_cts_hold_repair(tmp_path, monkeypatch):
    """Issue #746 (P&R survey #735 section 3.2, priority 2): post-CTS hold-
    timing repair -- `repair_timing -hold` must run after
    `clock_tree_synthesis` (with fresh post-CTS parasitics, needed for hold
    slack to be meaningful) and before the stage's closing
    `detailed_placement`, so hold-fixing buffers get legalized in the same
    pass as CTS's own buffers."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    cts_lines = _script_lines(_stage_script(request_path, "cts"))
    assert "repair_timing -hold" in cts_lines

    cts_index = next(
        i for i, line in enumerate(cts_lines) if line.startswith("clock_tree_synthesis")
    )
    hold_index = cts_lines.index("repair_timing -hold")
    placement_index = max(
        i for i, line in enumerate(cts_lines) if line == "detailed_placement"
    )
    assert cts_index < hold_index < placement_index


def test_cts_stage_enables_sink_clustering_and_obstruction_awareness(
    tmp_path, monkeypatch
):
    """Issue #783 (P&R survey #735 section 3.4, priority 4): TritonCTS's
    `-sink_clustering_enable`/`-obstruction_aware` flags must be present on
    the `clock_tree_synthesis` call, alongside the existing `-root_buf`/
    `-buf_list` pair -- and `-balance_levels` must NOT be added (confirmed
    live, via `info body clock_tree_synthesis` against a real
    `openroad/orfs:latest` container, that this OpenROAD version treats
    `-balance_levels` as obsolete: it only emits a warning, never a real
    effect)."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    cts_lines = _script_lines(_stage_script(request_path, "cts"))
    cts_call = next(
        line for line in cts_lines if line.startswith("clock_tree_synthesis")
    )
    assert "-root_buf sky130_fd_sc_hd__buf_4" in cts_call
    assert "-buf_list sky130_fd_sc_hd__buf_4" in cts_call
    assert "-sink_clustering_enable" in cts_call
    assert "-obstruction_aware" in cts_call
    assert "-balance_levels" not in cts_call
    assert not any("-balance_levels" in line for line in cts_lines)


def test_cts_stage_guards_clock_tree_synthesis_against_zero_fanout_clock(
    tmp_path, monkeypatch
):
    """Issue #1506: the `"cts"` stage's `clock_tree_synthesis` call must be
    guarded by an `all_registers -clock [get_clocks ...]` check -- zero
    registered (sequential) sinks on the declared clock skips the real
    `clock_tree_synthesis` call as a clean no-op instead of invoking it (see
    this same file's live `test_integration_real_openroad_clockless_netlist_
    cts_does_not_segfault` for the real-`openroad` confirmation that the
    unguarded call segfaults on exactly this input). `repair_timing -hold`
    (only meaningful once a real clock tree exists) must live inside the
    same guarded branch, and `detailed_placement` must remain unconditional
    -- covering both a real design's own hold-buffer legalization pass and a
    zero-fanout design's ordinary post-placement legalization."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    cts_lines = _script_lines(_stage_script(request_path, "cts"))

    guard_index = cts_lines.index(
        "    if {[llength [all_registers -clock $clk]] > 0} {"
    )
    assert cts_lines.index("foreach clk [all_clocks] {") < guard_index
    if_index = cts_lines.index("if {[llength $klt_cts_nets] > 0} {")
    cts_call_index = next(
        i for i, line in enumerate(cts_lines) if line.startswith("clock_tree_synthesis")
    )
    hold_index = cts_lines.index("repair_timing -hold")
    else_index = cts_lines.index("} else {")
    endif_index = cts_lines.index("}", else_index + 1)
    placement_index = max(
        i for i, line in enumerate(cts_lines) if line == "detailed_placement"
    )

    # `clock_tree_synthesis`/`repair_timing -hold` live strictly inside the
    # `if`/`} else {` guard, and `detailed_placement` runs unconditionally,
    # after the guard closes.
    assert (
        guard_index
        < if_index
        < cts_call_index
        < hold_index
        < else_index
        < endif_index
        < placement_index
    )


def test_cts_and_route_stages_report_clock_skew_metric(tmp_path, monkeypatch):
    """Issue #783: `report_clock_skew_metric -setup` (the response's new
    `clock_skew_ns` field) must run on the `"cts"` and `"route"` stages --
    where a real clock tree exists -- but never on `"place"`/`"floorplan"`,
    which run before `clock_tree_synthesis`."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    run_place_and_route(request_path)

    cts_lines = _script_lines(_stage_script(request_path, "cts"))
    assert "report_clock_skew_metric -setup" in cts_lines

    route_lines = _script_lines(_stage_script(request_path, "route"))
    assert "report_clock_skew_metric -setup" in route_lines

    place_lines = _script_lines(_stage_script(request_path, "place"))
    assert not any("report_clock_skew_metric" in line for line in place_lines)

    floorplan_lines = _script_lines(_stage_script(request_path, "floorplan"))
    assert not any("report_clock_skew_metric" in line for line in floorplan_lines)


def test_cli_pdk_flag_pins_variant(tmp_path, monkeypatch, capsys):
    """`--pdk` (issue #629) selects a specific installed variant, beating
    `$PDK` -- mirroring `klt extract`'s identical flag."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A")
    _make_pdk_install(install_root, "sky130B")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    monkeypatch.setenv("PDK", "sky130A")
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(target_stage="floorplan", constraints=None, io=None),
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    exit_code = main(
        ["place-and-route", request_path, "--pdk", "sky130B", "--format", "json"]
    )

    assert exit_code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["provenance"]["pdk"]["name"] == "sky130B"


# --------------------------------------------------------------------------- #
# CLI: exit codes, --format text/json
# --------------------------------------------------------------------------- #


def test_cli_success_exits_zero_json(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, target_stage="floorplan", constraints=None, io=None
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    exit_code = main(["place-and-route", request_path, "--format", "json"])

    assert exit_code == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"] == "ok"
    assert out["stage_reached"] == "floorplan"


def test_cli_text_default_format(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, target_stage="floorplan", constraints=None, io=None
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    exit_code = main(["place-and-route", request_path])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "status: ok" in out
    assert "stage_reached: floorplan" in out
    with pytest.raises(json.JSONDecodeError):
        json.loads(out)


def test_cli_error_exits_one_with_json_error(tmp_path, monkeypatch, capsys):
    _isolate_pdk(monkeypatch, tmp_path)
    request_path = _write_request(
        tmp_path / "request.json", _base_request(netlist="nope.v")
    )

    exit_code = main(["place-and-route", request_path, "--format", "json"])

    assert exit_code == 1
    err = json.loads(capsys.readouterr().err)
    assert err["schema_version"] == 1
    assert err["error"]["command"] == "place-and-route"
    assert "netlist not found" in err["error"]["message"]


def test_cli_error_exits_one_text_format(tmp_path, monkeypatch, capsys):
    _isolate_pdk(monkeypatch, tmp_path)
    request_path = _write_request(
        tmp_path / "request.json", _base_request(netlist="nope.v")
    )

    exit_code = main(["place-and-route", request_path])

    assert exit_code == 1
    err = capsys.readouterr().err
    assert err.startswith("klt place-and-route:")


def test_cli_missing_request_arg_is_usage_error():
    with pytest.raises(SystemExit) as exc_info:
        main(["place-and-route"])
    assert exc_info.value.code == 2


# --------------------------------------------------------------------------- #
# DEF -> GDS merge (`_merge_def_to_gds`) -- real `klayout.db`, no OpenROAD
# needed. Builds a tiny synthetic DEF + matching standard-cell GDS view by
# hand (real KLayout LEF/DEF/GDS readers, fabricated content) to exercise
# the merge logic's own success and failure paths.
# --------------------------------------------------------------------------- #

kdb = pytest.importorskip("klayout.db")


def _write_tiny_tech_lef(path: Path) -> None:
    path.write_text(
        "VERSION 5.7 ;\n"
        'BUSBITCHARS "[]" ;\n'
        'DIVIDERCHAR "/" ;\n'
        "UNITS\n"
        "  DATABASE MICRONS 1000 ;\n"
        "END UNITS\n"
        "MANUFACTURINGGRID 0.005 ;\n"
        "SITE unithd\n"
        "  SYMMETRY Y ;\n"
        "  CLASS CORE ;\n"
        "  SIZE 0.46 BY 2.72 ;\n"
        "END unithd\n"
        "LAYER met1\n"
        "  TYPE ROUTING ;\n"
        "  DIRECTION HORIZONTAL ;\n"
        "  WIDTH 0.14 ;\n"
        "  PITCH 0.34 ;\n"
        "END met1\n",
        encoding="utf-8",
    )


def _write_tiny_cell_lef(path: Path, cell_name: str) -> None:
    path.write_text(
        "VERSION 5.7 ;\n"
        'BUSBITCHARS "[]" ;\n'
        'DIVIDERCHAR "/" ;\n'
        "UNITS\n"
        "  DATABASE MICRONS 1000 ;\n"
        "END UNITS\n"
        f"MACRO {cell_name}\n"
        "  CLASS CORE ;\n"
        "  SITE unithd ;\n"
        "  SIZE 0.46 BY 2.72 ;\n"
        "  PIN A\n"
        "    DIRECTION INPUT ;\n"
        "    PORT\n"
        "      LAYER met1 ; RECT 0 0 0.1 0.1 ;\n"
        "    END\n"
        "  END A\n"
        "END " + cell_name + "\n",
        encoding="utf-8",
    )


def _write_matching_cell_gds(path: Path, cell_name: str) -> None:
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell(cell_name)
    layer = layout.layer(kdb.LayerInfo(68, 20))  # met1 drawing, sky130-ish
    cell.shapes(layer).insert(kdb.Box(0, 0, 100, 100))
    layout.write(str(path))


def _write_tiny_def(path: Path, *, design_name: str, cell_name: str) -> None:
    path.write_text(
        "VERSION 5.8 ;\n"
        'DIVIDERCHAR "/" ;\n'
        'BUSBITCHARS "[]" ;\n'
        f"DESIGN {design_name} ;\n"
        "UNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( 0 0 ) ( 4600 2720 ) ;\n"
        "ROW ROW_0 unithd 0 0 N DO 10 BY 1 STEP 460 0 ;\n"
        "COMPONENTS 1 ;\n"
        f"- inst1 {cell_name} + PLACED ( 0 0 ) N ;\n"
        "END COMPONENTS\n"
        "END DESIGN\n",
        encoding="utf-8",
    )


def _fake_pdk_info(root: Path, variant: str = "sky130A") -> dict:
    return {
        "schema_version": 1,
        "root": str(root),
        "variant": variant,
        "version": None,
        "resolved_via": "test",
        "assets": {
            "libs_ref": str(root / variant / "libs.ref"),
            "klayout": None,
        },
    }


# --------------------------------------------------------------------------- #
# `resolve_klayout_layer_map` -- variant-exact vs. family-fallback vs. none found
# (issue #1029: gf180mcu ships a single family-level `gf180mcu.map` shared
# across every variant rather than a `<variant>.map` per variant, unlike
# sky130).
# --------------------------------------------------------------------------- #


def test_resolve_layer_map_prefers_exact_variant_match(tmp_path):
    klayout_dir = tmp_path / "klayout"
    tech_dir = klayout_dir / "tech"
    tech_dir.mkdir(parents=True)
    (tech_dir / "sky130A.map").write_text("exact\n", encoding="utf-8")
    (tech_dir / "sky130.map").write_text("family\n", encoding="utf-8")

    pdk_info = _fake_pdk_info(tmp_path, variant="sky130A")
    pdk_info["assets"]["klayout"] = str(klayout_dir)

    path, resolution = pdk_module.resolve_klayout_layer_map(pdk_info)

    assert path == str(tech_dir / "sky130A.map")
    assert resolution == "exact"


def test_resolve_layer_map_falls_back_to_family_level_file(tmp_path):
    """gf180mcu-shaped fixture: only the bare-family `gf180mcu.map` exists,
    never a `gf180mcuC.map`/`gf180mcuD.map` -- verified against a real
    open_pdks install for issue #1029."""
    klayout_dir = tmp_path / "klayout"
    tech_dir = klayout_dir / "tech"
    tech_dir.mkdir(parents=True)
    (tech_dir / "gf180mcu.map").write_text("family\n", encoding="utf-8")

    pdk_info = _fake_pdk_info(tmp_path, variant="gf180mcuC")
    pdk_info["assets"]["klayout"] = str(klayout_dir)

    path, resolution = pdk_module.resolve_klayout_layer_map(pdk_info)

    assert path == str(tech_dir / "gf180mcu.map")
    assert resolution == "family"


def test_resolve_layer_map_strips_ihp_prefix_for_family_file(tmp_path):
    """IHP-Open-PDK shape (issue #2444): the variant is `ihp-sg13g2` but the
    shipped map is named after the process, `sg13g2.map`. Missing it made the
    DEF->GDS merge use KLayout's sequential default layer numbers."""
    klayout_dir = tmp_path / "klayout"
    tech_dir = klayout_dir / "tech"
    tech_dir.mkdir(parents=True)
    (tech_dir / "sg13g2.map").write_text("family\n", encoding="utf-8")

    pdk_info = _fake_pdk_info(tmp_path, variant="ihp-sg13g2")
    pdk_info["assets"]["klayout"] = str(klayout_dir)

    path, resolution = pdk_module.resolve_klayout_layer_map(pdk_info)

    assert path == str(tech_dir / "sg13g2.map")
    assert resolution == "family"


def test_resolve_layer_map_returns_none_when_neither_file_exists(tmp_path):
    klayout_dir = tmp_path / "klayout"
    tech_dir = klayout_dir / "tech"
    tech_dir.mkdir(parents=True)

    pdk_info = _fake_pdk_info(tmp_path, variant="gf180mcuC")
    pdk_info["assets"]["klayout"] = str(klayout_dir)

    path, resolution = pdk_module.resolve_klayout_layer_map(pdk_info)

    assert path is None
    assert resolution == "none"


def test_resolve_layer_map_returns_none_when_no_klayout_asset(tmp_path):
    pdk_info = _fake_pdk_info(tmp_path, variant="sky130A")
    assert pdk_info["assets"]["klayout"] is None

    path, resolution = pdk_module.resolve_klayout_layer_map(pdk_info)

    assert path is None
    assert resolution == "none"


def test_merge_def_to_gds_success(tmp_path):
    root = tmp_path / "install"
    cell_name = "testcell"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_tiny_tech_lef(tech_lef)
    _write_tiny_cell_lef(cell_lef, cell_name)

    gds_dir = root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "gds"
    gds_dir.mkdir(parents=True)
    _write_matching_cell_gds(gds_dir / "sky130_fd_sc_hd.gds", cell_name)

    def_path = tmp_path / "design.def"
    _write_tiny_def(def_path, design_name="top", cell_name=cell_name)

    out_path = tmp_path / "out.gds"

    result_info = place_and_route._merge_def_to_gds(
        def_path=str(def_path),
        tech_lef=str(tech_lef),
        cell_lef=str(cell_lef),
        pdk_info=_fake_pdk_info(root),
        cell_library="sky130_fd_sc_hd",
        hdl_toplevel="top",
        macros=[],
        out_path=str(out_path),
    )

    assert out_path.is_file()
    result = kdb.Layout()
    result.read(str(out_path))
    assert result.top_cell().name == "top"
    # `_fake_pdk_info`'s `assets.klayout` is `None` -- no map file to find.
    assert result_info == {
        "output_dbu_um": 0.001,
        "path": None,
        "resolution": "none",
        # This DEF declares no `NETS` section, so the #1488 marker pass is idle.
        "def_net_names": {"single_pin_markers": 0, "unresolved_single_pin_nets": []},
        # Issue #2139: no layer map resolved here either, so the merged
        # GDS's routed-net layers cannot be matched against the deck's own
        # `*.area.*` rules -- a named skip, never a silent clean (see
        # `tests/test_place_and_route_min_area.py` for the pass against a
        # fixture that *does* carry a layer map).
        "min_area_repair": {
            "status": "skipped",
            "reason": (
                "no KLayout LEF/DEF layer map resolved, so the merged GDS's "
                "routed-net layers cannot be matched against the deck's own "
                "minimum-area rules"
            ),
            "patches": 0,
            "repaired": 0,
            "remaining": 0,
            "rules": [],
            "unrepaired": [],
        },
        "via_pad_trim": _skipped_via_pad_trim("sky130A"),
        "power_stack_repair": _skipped_power_stack_repair("sky130A"),
        "m4_grid_repair": _skipped_m4_grid_repair("sky130A"),
        "pin_conductor": {
            "status": "skipped",
            "reason": "no layer map resolved",
            "layers": [],
        },
    }


def test_merge_def_to_gds_is_byte_reproducible_across_runs(tmp_path):
    """Issue #1367: the merged GDS's BGNLIB/BGNSTR records must not carry
    KLayout's default wall-clock timestamp, so re-running an identical merge
    twice produces byte-identical output. Before the fix, a bare `.write()`
    call with no `SaveLayoutOptions` stamps those records with the merge's
    own wall-clock time; without the `time.sleep()` below (crossing a whole
    GDS2 timestamp second between the two runs) that pre-fix failure could
    be flaky -- passing by accident if both runs land within the same
    wall-clock second. The fix removes the wall-clock dependency entirely,
    so this stays reliable either way."""
    root = tmp_path / "install"
    cell_name = "testcell"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_tiny_tech_lef(tech_lef)
    _write_tiny_cell_lef(cell_lef, cell_name)

    gds_dir = root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "gds"
    gds_dir.mkdir(parents=True)
    _write_matching_cell_gds(gds_dir / "sky130_fd_sc_hd.gds", cell_name)

    def_path = tmp_path / "design.def"
    _write_tiny_def(def_path, design_name="top", cell_name=cell_name)

    out_path_1 = tmp_path / "out1.gds"
    out_path_2 = tmp_path / "out2.gds"

    for i, out_path in enumerate((out_path_1, out_path_2)):
        if i:
            # Force the two runs into different wall-clock seconds so a
            # pre-fix regression (a bare `.write()` stamping GDS2's
            # whole-second BGNLIB/BGNSTR fields) fails reliably, not
            # just when the runs straddle a second boundary.
            time.sleep(1.1)
        place_and_route._merge_def_to_gds(
            def_path=str(def_path),
            tech_lef=str(tech_lef),
            cell_lef=str(cell_lef),
            pdk_info=_fake_pdk_info(root),
            cell_library="sky130_fd_sc_hd",
            hdl_toplevel="top",
            macros=[],
            out_path=str(out_path),
        )

    assert out_path_1.read_bytes() == out_path_2.read_bytes()


def test_merge_def_to_gds_applies_family_fallback_layer_map_for_gf180mcu(tmp_path):
    """A real gf180mcuC/gf180mcuD open_pdks install ships only the
    family-level `libs.tech/klayout/tech/gf180mcu.map`, never a
    variant-named `gf180mcuC.map`/`gf180mcuD.map` (issue #1029). The merge
    must still resolve and apply a layer map instead of silently proceeding
    without one."""
    root = tmp_path / "install"
    cell_name = "testcell"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_tiny_tech_lef(tech_lef)
    _write_tiny_cell_lef(cell_lef, cell_name)

    gds_dir = root / "gf180mcuC" / "libs.ref" / "gf180mcu_fd_sc_mcu9t5v0" / "gds"
    gds_dir.mkdir(parents=True)
    _write_matching_cell_gds(gds_dir / "gf180mcu_fd_sc_mcu9t5v0.gds", cell_name)

    klayout_tech_dir = root / "gf180mcuC" / "libs.tech" / "klayout" / "tech"
    klayout_tech_dir.mkdir(parents=True)
    map_path = klayout_tech_dir / "gf180mcu.map"
    map_path.write_text("met1 NET,SPNET,VIA 68 20\n", encoding="utf-8")

    def_path = tmp_path / "design.def"
    _write_tiny_def(def_path, design_name="top", cell_name=cell_name)

    out_path = tmp_path / "out.gds"

    pdk_info = _fake_pdk_info(root, variant="gf180mcuC")
    pdk_info["assets"]["klayout"] = str(root / "gf180mcuC" / "libs.tech" / "klayout")

    result_info = place_and_route._merge_def_to_gds(
        def_path=str(def_path),
        tech_lef=str(tech_lef),
        cell_lef=str(cell_lef),
        pdk_info=pdk_info,
        cell_library="gf180mcu_fd_sc_mcu9t5v0",
        hdl_toplevel="top",
        macros=[],
        out_path=str(out_path),
    )

    assert out_path.is_file()
    assert result_info == {
        "output_dbu_um": 0.001,
        "path": str(map_path),
        "resolution": "family",
        "def_net_names": {"single_pin_markers": 0, "unresolved_single_pin_nets": []},
        # Issue #2139: this fixture's map resolves `met1` -> `68/20`, so the
        # repair pass runs; the gf180mcu deck carries no plain `*.area.*`
        # rule there, so it says so rather than reporting an unmeasured clean.
        "min_area_repair": {
            "status": "skipped",
            "reason": (
                "the curated deck for PDK variant 'gf180mcuC' carries no "
                "plain minimum-area rule on any routed-net layer"
            ),
            "patches": 0,
            "repaired": 0,
            "remaining": 0,
            "rules": [],
            "unrepaired": [],
        },
        "via_pad_trim": _skipped_via_pad_trim("gf180mcuC"),
        "power_stack_repair": _skipped_power_stack_repair("gf180mcuC"),
        "m4_grid_repair": _skipped_m4_grid_repair("gf180mcuC"),
        # Issue #5700: no dual-purpose (split NET / PIN) layer in this map.
        "pin_conductor": {"status": "unchanged", "layers": []},
    }


def test_merge_def_to_gds_missing_top_cell(tmp_path):
    root = tmp_path / "install"
    cell_name = "testcell"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_tiny_tech_lef(tech_lef)
    _write_tiny_cell_lef(cell_lef, cell_name)

    gds_dir = root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "gds"
    gds_dir.mkdir(parents=True)
    _write_matching_cell_gds(gds_dir / "sky130_fd_sc_hd.gds", cell_name)

    def_path = tmp_path / "design.def"
    _write_tiny_def(def_path, design_name="top", cell_name=cell_name)

    with pytest.raises(PlaceAndRouteError, match="does not define top cell"):
        place_and_route._merge_def_to_gds(
            def_path=str(def_path),
            tech_lef=str(tech_lef),
            cell_lef=str(cell_lef),
            pdk_info=_fake_pdk_info(root),
            cell_library="sky130_fd_sc_hd",
            hdl_toplevel="wrong_top_name",
            macros=[],
            out_path=str(tmp_path / "out.gds"),
        )


def test_merge_def_to_gds_missing_gds_view(tmp_path):
    root = tmp_path / "install"
    (root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd").mkdir(parents=True)
    cell_name = "testcell"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_tiny_tech_lef(tech_lef)
    _write_tiny_cell_lef(cell_lef, cell_name)

    def_path = tmp_path / "design.def"
    _write_tiny_def(def_path, design_name="top", cell_name=cell_name)

    with pytest.raises(PlaceAndRouteError, match="standard-cell GDS view not found"):
        place_and_route._merge_def_to_gds(
            def_path=str(def_path),
            tech_lef=str(tech_lef),
            cell_lef=str(cell_lef),
            pdk_info=_fake_pdk_info(root),
            cell_library="sky130_fd_sc_hd",
            hdl_toplevel="top",
            macros=[],
            out_path=str(tmp_path / "out.gds"),
        )


def test_merge_def_to_gds_empty_cell_is_an_error(tmp_path):
    """A LEF macro with no matching GDS view produces an empty cell in the
    merged layout -- def2stream.py's own "LEF Cell has no matching GDS/OAS
    cell" check, ported here as a raised error rather than a silent GDS."""
    root = tmp_path / "install"
    cell_name = "testcell"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_tiny_tech_lef(tech_lef)
    _write_tiny_cell_lef(cell_lef, cell_name)

    gds_dir = root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "gds"
    gds_dir.mkdir(parents=True)
    # A GDS view for a *different* cell -- the DEF's own `testcell`
    # instance has nothing to merge against.
    _write_matching_cell_gds(gds_dir / "sky130_fd_sc_hd.gds", "some_other_cell")

    def_path = tmp_path / "design.def"
    _write_tiny_def(def_path, design_name="top", cell_name=cell_name)

    with pytest.raises(PlaceAndRouteError, match="empty \\(unmatched\\) cells"):
        place_and_route._merge_def_to_gds(
            def_path=str(def_path),
            tech_lef=str(tech_lef),
            cell_lef=str(cell_lef),
            pdk_info=_fake_pdk_info(root),
            cell_library="sky130_fd_sc_hd",
            hdl_toplevel="top",
            macros=[],
            out_path=str(tmp_path / "out.gds"),
        )


def _write_tiny_macro_lef(
    path: Path, macro_name: str, size_um: tuple[float, float]
) -> None:
    path.write_text(
        "VERSION 5.7 ;\n"
        f"MACRO {macro_name}\n"
        "  CLASS BLOCK ;\n"
        f"  SIZE {size_um[0]} BY {size_um[1]} ;\n"
        "END " + macro_name + "\n"
        "END LIBRARY\n",
        encoding="utf-8",
    )


def _write_tiny_def_with_macro(
    path: Path,
    *,
    design_name: str,
    cell_name: str,
    macro_cell_name: str,
    database_microns: int = 1000,
) -> None:
    path.write_text(
        "VERSION 5.8 ;\n"
        'DIVIDERCHAR "/" ;\n'
        'BUSBITCHARS "[]" ;\n'
        f"DESIGN {design_name} ;\n"
        f"UNITS DISTANCE MICRONS {database_microns} ;\n"
        "DIEAREA ( 0 0 ) ( 46000 27200 ) ;\n"
        "ROW ROW_0 unithd 0 0 N DO 10 BY 1 STEP 460 0 ;\n"
        "COMPONENTS 2 ;\n"
        f"- inst1 {cell_name} + PLACED ( 0 0 ) N ;\n"
        f"- u_macro {macro_cell_name} + PLACED ( 10000 10000 ) N ;\n"
        "END COMPONENTS\n"
        "END DESIGN\n",
        encoding="utf-8",
    )


def test_merge_def_to_gds_tolerates_abstract_only_macro_instance(tmp_path):
    """A macro instance with no declared `gds` (issue #438) stays empty in
    the merged layout without raising -- the abstract-only case this
    issue's own DEF-level placement/obstruction verification needs."""
    root = tmp_path / "install"
    cell_name = "testcell"
    macro_cell_name = "analog_block"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    macro_lef = tmp_path / "analog_block.lef"
    _write_tiny_tech_lef(tech_lef)
    _write_tiny_cell_lef(cell_lef, cell_name)
    _write_tiny_macro_lef(macro_lef, macro_cell_name, (5.0, 5.0))

    gds_dir = root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "gds"
    gds_dir.mkdir(parents=True)
    _write_matching_cell_gds(gds_dir / "sky130_fd_sc_hd.gds", cell_name)

    def_path = tmp_path / "design.def"
    _write_tiny_def_with_macro(
        def_path,
        design_name="top",
        cell_name=cell_name,
        macro_cell_name=macro_cell_name,
    )

    out_path = tmp_path / "out.gds"
    place_and_route._merge_def_to_gds(
        def_path=str(def_path),
        tech_lef=str(tech_lef),
        cell_lef=str(cell_lef),
        pdk_info=_fake_pdk_info(root),
        cell_library="sky130_fd_sc_hd",
        hdl_toplevel="top",
        macros=[
            {
                "instance": "u_macro",
                "lef": str(macro_lef),
                "cell_name": macro_cell_name,
                "x_um": 10.0,
                "y_um": 10.0,
                "orientation": "R0",
                "gds": None,
            }
        ],
        out_path=str(out_path),
    )

    assert out_path.is_file()
    result = kdb.Layout()
    result.read(str(out_path))
    assert result.cell(macro_cell_name) is not None


def test_merge_def_to_gds_merges_macro_gds_view_when_declared(tmp_path):
    """When a macro entry declares its own `gds`, that view is merged in
    (non-empty) exactly like the standard-cell GDS view."""
    root = tmp_path / "install"
    cell_name = "testcell"
    macro_cell_name = "analog_block"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    macro_lef = tmp_path / "analog_block.lef"
    macro_gds = tmp_path / "analog_block.gds"
    _write_tiny_tech_lef(tech_lef)
    _write_tiny_cell_lef(cell_lef, cell_name)
    _write_tiny_macro_lef(macro_lef, macro_cell_name, (5.0, 5.0))
    _write_matching_cell_gds(macro_gds, macro_cell_name)

    gds_dir = root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "gds"
    gds_dir.mkdir(parents=True)
    _write_matching_cell_gds(gds_dir / "sky130_fd_sc_hd.gds", cell_name)

    def_path = tmp_path / "design.def"
    _write_tiny_def_with_macro(
        def_path,
        design_name="top",
        cell_name=cell_name,
        macro_cell_name=macro_cell_name,
    )

    out_path = tmp_path / "out.gds"
    place_and_route._merge_def_to_gds(
        def_path=str(def_path),
        tech_lef=str(tech_lef),
        cell_lef=str(cell_lef),
        pdk_info=_fake_pdk_info(root),
        cell_library="sky130_fd_sc_hd",
        hdl_toplevel="top",
        macros=[
            {
                "instance": "u_macro",
                "lef": str(macro_lef),
                "cell_name": macro_cell_name,
                "x_um": 10.0,
                "y_um": 10.0,
                "orientation": "R0",
                "gds": str(macro_gds),
            }
        ],
        out_path=str(out_path),
    )

    result = kdb.Layout()
    result.read(str(out_path))
    macro_cell = result.cell(macro_cell_name)
    assert macro_cell is not None
    assert not macro_cell.is_empty()


# --------------------------------------------------------------------------- #
# DBU/DEF-UNITS mismatch (issue #1032): a tech LEF whose own `DATABASE
# MICRONS` differs from KLayout's compiled-in reader default (0.001, i.e.
# `DATABASE MICRONS 1000`) -- e.g. a gf180mcu-class tech LEF declaring 2000
# -- must not silently mismatch and drop/corrupt via-cut geometry.
# --------------------------------------------------------------------------- #


def _write_matching_cell_gds_at_dbu(path: Path, cell_name: str, dbu: float) -> None:
    """Same shape as `_write_matching_cell_gds`, but at an explicit `dbu`
    rather than always 0.001 -- a real PDK install's own std-cell GDS views
    share one resolution with its tech LEF's `DATABASE MICRONS` (e.g. every
    gf180mcu asset is 0.0005, matching `DATABASE MICRONS 2000`, never mixed
    with sky130-style 0.001 views). `_merge_def_to_gds` merges this cell GDS
    into the DEF-derived layout via a second, options-less `Layout.read()`
    call (`place_and_route.py`'s own merge loop) that resets the shared
    layout's `dbu` to match whatever it reads -- rescaling only *new*
    shapes, not shapes already inserted by the DEF/LEF read. A cell GDS at
    the wrong dbu would corrupt the DEF-derived via-cut geometry checked
    below the exact same way a DEF/tech-LEF DBU mismatch would (this is why
    every asset in a real PDK install shares one dbu, not test-fixture
    sloppiness)."""
    layout = kdb.Layout()
    layout.dbu = dbu
    cell = layout.create_cell(cell_name)
    layer = layout.layer(kdb.LayerInfo(68, 20))  # met1 drawing, sky130-ish
    cell.shapes(layer).insert(kdb.Box(0, 0, 100, 100))
    layout.write(str(path))


def _write_via_tech_lef(path: Path, *, database_microns: int | None) -> None:
    """Same shape as `_write_tiny_tech_lef` but adds a CUT layer plus a
    fixed (non-`GENERATE`) `VIA` definition between met1/met2, and -- the
    part this issue is about -- accepts an arbitrary (or omitted)
    `DATABASE MICRONS` value instead of always hard-coding 1000."""
    units_block = (
        f"UNITS\n  DATABASE MICRONS {database_microns} ;\nEND UNITS\n"
        if database_microns is not None
        else ""
    )
    path.write_text(
        "VERSION 5.7 ;\n"
        'BUSBITCHARS "[]" ;\n'
        'DIVIDERCHAR "/" ;\n'
        f"{units_block}"
        "MANUFACTURINGGRID 0.0005 ;\n"
        "SITE unithd\n"
        "  SYMMETRY Y ;\n"
        "  CLASS CORE ;\n"
        "  SIZE 0.46 BY 2.72 ;\n"
        "END unithd\n"
        "LAYER met1\n"
        "  TYPE ROUTING ;\n"
        "  DIRECTION HORIZONTAL ;\n"
        "  WIDTH 0.14 ;\n"
        "  PITCH 0.34 ;\n"
        "END met1\n"
        "LAYER via1\n"
        "  TYPE CUT ;\n"
        "END via1\n"
        "LAYER met2\n"
        "  TYPE ROUTING ;\n"
        "  DIRECTION VERTICAL ;\n"
        "  WIDTH 0.14 ;\n"
        "  PITCH 0.34 ;\n"
        "END met2\n"
        "VIA VIA1_0 DEFAULT\n"
        "  LAYER via1 ;\n"
        "    RECT -0.0705 -0.0705 -0.0700 -0.0700 ;\n"
        "    RECT 0.0700 0.0700 0.0705 0.0705 ;\n"
        "  LAYER met1 ;\n"
        "    RECT -0.1 -0.1 0.1 0.1 ;\n"
        "  LAYER met2 ;\n"
        "    RECT -0.1 -0.1 0.1 0.1 ;\n"
        "END VIA1_0\n",
        encoding="utf-8",
    )


def _write_via_def(path: Path, *, database_microns: int, cell_name: str) -> None:
    """A DEF at the given `UNITS DISTANCE MICRONS` resolution, placing one
    standard cell and routing its pin through the fixed `VIA1_0` defined by
    `_write_via_tech_lef` -- exercising the DEF->GDS via-cut merge path
    `_merge_def_to_gds` actually goes through, not just placement."""
    path.write_text(
        "VERSION 5.8 ;\n"
        'DIVIDERCHAR "/" ;\n'
        'BUSBITCHARS "[]" ;\n'
        "DESIGN top ;\n"
        f"UNITS DISTANCE MICRONS {database_microns} ;\n"
        "DIEAREA ( 0 0 ) ( 4600 2720 ) ;\n"
        "ROW ROW_0 unithd 0 0 N DO 10 BY 1 STEP 460 0 ;\n"
        "COMPONENTS 1 ;\n"
        f"- inst1 {cell_name} + PLACED ( 0 0 ) N ;\n"
        "END COMPONENTS\n"
        "NETS 1 ;\n"
        f"- net1 ( inst1 A )\n"
        "  + ROUTED met1 ( 1000 1000 ) VIA1_0 ;\n"
        "END NETS\n"
        "END DESIGN\n",
        encoding="utf-8",
    )


def test_merge_def_to_gds_resolves_dbu_from_tech_lef_database_microns(tmp_path, capfd):
    """The core regression: a tech LEF declaring `DATABASE MICRONS 2000`
    (gf180mcu-shaped, per issue #1032's own repro) merged against a DEF at
    the *same* declared units must not trigger KLayout's `DEF UNITS does
    not match reader DBU` warning, and the via-cut geometry it places must
    come out at the correct real-micron position/size.

    Before the fix, `_merge_def_to_gds` left `lefdef_config.dbu` at
    KLayout's compiled-in default (0.001, i.e. `DATABASE MICRONS 1000`)
    regardless of what the tech LEF itself declared -- confirmed live
    (`test_merge_def_to_gds_without_fix_logs_dbu_mismatch_warning` below
    reproduces exactly that warning against this same fixture by
    monkeypatching the resolution step back out)."""
    root = tmp_path / "install"
    cell_name = "testcell"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_via_tech_lef(tech_lef, database_microns=2000)
    _write_tiny_cell_lef(cell_lef, cell_name)

    gds_dir = root / "gf180mcuC" / "libs.ref" / "gf180mcu_fd_sc_mcu9t5v0" / "gds"
    gds_dir.mkdir(parents=True)
    _write_matching_cell_gds_at_dbu(
        gds_dir / "gf180mcu_fd_sc_mcu9t5v0.gds", cell_name, dbu=0.0005
    )

    def_path = tmp_path / "design.def"
    _write_via_def(def_path, database_microns=2000, cell_name=cell_name)

    out_path = tmp_path / "out.gds"

    capfd.readouterr()  # drain anything buffered before this test's own read
    place_and_route._merge_def_to_gds(
        def_path=str(def_path),
        tech_lef=str(tech_lef),
        cell_lef=str(cell_lef),
        pdk_info=_fake_pdk_info(root, variant="gf180mcuC"),
        cell_library="gf180mcu_fd_sc_mcu9t5v0",
        hdl_toplevel="top",
        macros=[],
        out_path=str(out_path),
    )
    captured = capfd.readouterr()
    assert "DEF UNITS does not match reader DBU" not in captured.out
    assert "Invalid via name" not in captured.out

    assert out_path.is_file()
    result = kdb.Layout()
    result.read(str(out_path))
    via_cell = result.cell("VIA_VIA1_0")
    assert via_cell is not None
    via1_layer = result.layer(kdb.LayerInfo(2, 0))
    cut_shapes = list(via_cell.shapes(via1_layer).each())
    assert len(cut_shapes) == 2
    # Real-micron positions, independent of whatever `result.dbu` ended up
    # being -- the fixed via's own two cut RECTs from `_write_via_tech_lef`.
    boxes_um = sorted(
        tuple(round(v * result.dbu, 4) for v in (b.left, b.bottom, b.right, b.top))
        for b in (s.bbox() for s in cut_shapes)
    )
    assert boxes_um == [
        (-0.0705, -0.0705, -0.07, -0.07),
        (0.07, 0.07, 0.0705, 0.0705),
    ]


def test_merge_def_to_gds_without_fix_logs_dbu_mismatch_warning(
    tmp_path, monkeypatch, capfd
):
    """Counterfactual proving the fixture above is a real regression guard,
    not a vacuous one: with the exact same DATABASE-MICRONS-2000 tech LEF
    and DEF, forcing `_merge_def_to_gds` to skip resolving `dbu` (as it did
    before this issue's fix -- simulated here by making `read_lef_header`
    report `database_microns: None` regardless of the LEF's actual content)
    reproduces KLayout's own `DEF UNITS does not match reader DBU` warning
    verbatim."""
    root = tmp_path / "install"
    cell_name = "testcell"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_via_tech_lef(tech_lef, database_microns=2000)
    _write_tiny_cell_lef(cell_lef, cell_name)

    gds_dir = root / "gf180mcuC" / "libs.ref" / "gf180mcu_fd_sc_mcu9t5v0" / "gds"
    gds_dir.mkdir(parents=True)
    _write_matching_cell_gds_at_dbu(
        gds_dir / "gf180mcu_fd_sc_mcu9t5v0.gds", cell_name, dbu=0.0005
    )

    def_path = tmp_path / "design.def"
    _write_via_def(def_path, database_microns=2000, cell_name=cell_name)

    real_read_lef_header = place_and_route.read_lef_header

    def _fake_read_lef_header(path):
        result = dict(real_read_lef_header(path))
        result["database_microns"] = None
        return result

    monkeypatch.setattr(place_and_route, "read_lef_header", _fake_read_lef_header)

    out_path = tmp_path / "out.gds"
    capfd.readouterr()
    place_and_route._merge_def_to_gds(
        def_path=str(def_path),
        tech_lef=str(tech_lef),
        cell_lef=str(cell_lef),
        pdk_info=_fake_pdk_info(root, variant="gf180mcuC"),
        cell_library="gf180mcu_fd_sc_mcu9t5v0",
        hdl_toplevel="top",
        macros=[],
        out_path=str(out_path),
    )
    captured = capfd.readouterr()
    assert captured.out == "" and "DEF UNITS does not match reader DBU" in captured.err
    # Falls back to KLayout's own default rather than crashing (issue
    # #1032's second acceptance criterion) -- the merge still completes.
    assert out_path.is_file()


def test_merge_def_to_gds_falls_back_when_tech_lef_omits_database_microns(tmp_path):
    """A tech LEF that never declares `DATABASE MICRONS` at all (the
    regex-based `read_lef_header` parser returns `None`, never raises) must
    fall back to KLayout's existing default DBU behavior rather than
    crashing -- issue #1032's second acceptance criterion."""
    root = tmp_path / "install"
    cell_name = "testcell"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_via_tech_lef(tech_lef, database_microns=None)
    _write_tiny_cell_lef(cell_lef, cell_name)

    gds_dir = root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "gds"
    gds_dir.mkdir(parents=True)
    _write_matching_cell_gds(gds_dir / "sky130_fd_sc_hd.gds", cell_name)

    def_path = tmp_path / "design.def"
    # KLayout's own default DBU (0.001) corresponds to `DATABASE MICRONS
    # 1000` -- matching units here so the fallback path is a clean success,
    # not itself another mismatch.
    _write_via_def(def_path, database_microns=1000, cell_name=cell_name)

    out_path = tmp_path / "out.gds"
    place_and_route._merge_def_to_gds(
        def_path=str(def_path),
        tech_lef=str(tech_lef),
        cell_lef=str(cell_lef),
        pdk_info=_fake_pdk_info(root),
        cell_library="sky130_fd_sc_hd",
        hdl_toplevel="top",
        macros=[],
        out_path=str(out_path),
    )

    assert out_path.is_file()
    result = kdb.Layout()
    result.read(str(out_path))
    assert result.top_cell().name == "top"
    assert result.cell("VIA_VIA1_0") is not None


# --------------------------------------------------------------------------- #
# Second-read DBU mismatch (issue #1090, follow-on to #1032): the DEF/tech
# LEF read itself is correct (#1032's own fix), but the *standard-cell* or
# *macro* GDS view is written at a differing DBU -- `main_layout.read(...)`
# on that second read silently adopts the incoming stream's own DBU without
# rescaling geometry already present, doubling every DEF-derived shape.
# --------------------------------------------------------------------------- #


def test_merge_def_to_gds_preserves_dbu_when_cell_gds_differs(tmp_path):
    """The DEF and tech LEF agree (`UNITS DISTANCE MICRONS 2000` /
    `DATABASE MICRONS 2000`, dbu 0.0005) -- this is deliberately *not*
    #1032's mismatch. The standard-cell GDS view is written at a *different*
    dbu (0.001, i.e. what a `DATABASE MICRONS 1000`-class PDK's own cell
    views use). Before this issue's fix, the second, options-less
    `main_layout.read(cell_gds)` call silently dragged the whole shared
    layout's dbu from 0.0005 to 0.001, doubling the DEF-derived via-cut
    geometry already present (real cause verified live against klayout
    0.30.10 -- see `_merge_gds_view`'s own docstring)."""
    root = tmp_path / "install"
    cell_name = "testcell"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_via_tech_lef(tech_lef, database_microns=2000)
    _write_tiny_cell_lef(cell_lef, cell_name)

    gds_dir = root / "gf180mcuC" / "libs.ref" / "gf180mcu_fd_sc_mcu9t5v0" / "gds"
    gds_dir.mkdir(parents=True)
    # Deliberate mismatch: tech LEF/DEF are DATABASE MICRONS 2000 (dbu
    # 0.0005), but the cell GDS view is at dbu 0.001 -- the class of defect
    # this issue reports, independent of #1032's DEF-read mismatch.
    _write_matching_cell_gds_at_dbu(
        gds_dir / "gf180mcu_fd_sc_mcu9t5v0.gds", cell_name, dbu=0.001
    )

    def_path = tmp_path / "design.def"
    _write_via_def(def_path, database_microns=2000, cell_name=cell_name)

    out_path = tmp_path / "out.gds"
    place_and_route._merge_def_to_gds(
        def_path=str(def_path),
        tech_lef=str(tech_lef),
        cell_lef=str(cell_lef),
        pdk_info=_fake_pdk_info(root, variant="gf180mcuC"),
        cell_library="gf180mcu_fd_sc_mcu9t5v0",
        hdl_toplevel="top",
        macros=[],
        out_path=str(out_path),
    )

    assert out_path.is_file()
    result = kdb.Layout()
    result.read(str(out_path))

    # DEF-derived via-cut geometry (`_write_via_tech_lef`'s own fixed
    # `VIA1_0`, placed by the DEF's `ROUTED` statement) must land at its
    # true real-micron position -- not doubled by the mismatched cell-GDS
    # read that follows it.
    via_cell = result.cell("VIA_VIA1_0")
    assert via_cell is not None
    via1_layer = result.layer(kdb.LayerInfo(2, 0))
    cut_shapes = list(via_cell.shapes(via1_layer).each())
    assert len(cut_shapes) == 2
    boxes_um = sorted(
        tuple(round(v * result.dbu, 4) for v in (b.left, b.bottom, b.right, b.top))
        for b in (s.bbox() for s in cut_shapes)
    )
    assert boxes_um == [
        (-0.0705, -0.0705, -0.07, -0.07),
        (0.07, 0.07, 0.0705, 0.0705),
    ]

    # The standard-cell GDS view's own drawn box (100x100 raw units at
    # dbu=0.001 -- 0.1 x 0.1 real microns) must also come out at its true
    # size, not further rescaled by the DBU unification.
    cell = result.cell(cell_name)
    assert cell is not None
    met1_layer = result.layer(kdb.LayerInfo(68, 20))
    cell_shapes = list(cell.shapes(met1_layer).each())
    assert len(cell_shapes) == 1
    box_um = cell_shapes[0].bbox().to_dtype(result.dbu)
    assert round(box_um.width(), 4) == pytest.approx(0.1)
    assert round(box_um.height(), 4) == pytest.approx(0.1)


def test_merge_def_to_gds_preserves_dbu_when_macro_gds_differs(tmp_path):
    """Same DBU-mismatch shape as
    `test_merge_def_to_gds_preserves_dbu_when_cell_gds_differs`, but for the
    `macros[].gds` merge path (issue #1090's second acceptance criterion):
    the standard-cell GDS view matches the tech LEF's own dbu (0.0005), but
    the macro's own declared `gds` is written at a differing dbu (0.001)."""
    root = tmp_path / "install"
    cell_name = "testcell"
    macro_cell_name = "analog_block"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    macro_lef = tmp_path / "analog_block.lef"
    macro_gds = tmp_path / "analog_block.gds"
    _write_via_tech_lef(tech_lef, database_microns=2000)
    _write_tiny_cell_lef(cell_lef, cell_name)
    _write_tiny_macro_lef(macro_lef, macro_cell_name, (5.0, 5.0))
    _write_matching_cell_gds_at_dbu(macro_gds, macro_cell_name, dbu=0.001)

    gds_dir = root / "gf180mcuC" / "libs.ref" / "gf180mcu_fd_sc_mcu9t5v0" / "gds"
    gds_dir.mkdir(parents=True)
    _write_matching_cell_gds_at_dbu(
        gds_dir / "gf180mcu_fd_sc_mcu9t5v0.gds", cell_name, dbu=0.0005
    )

    def_path = tmp_path / "design.def"
    _write_tiny_def_with_macro(
        def_path,
        design_name="top",
        cell_name=cell_name,
        macro_cell_name=macro_cell_name,
        database_microns=2000,
    )

    out_path = tmp_path / "out.gds"
    place_and_route._merge_def_to_gds(
        def_path=str(def_path),
        tech_lef=str(tech_lef),
        cell_lef=str(cell_lef),
        pdk_info=_fake_pdk_info(root, variant="gf180mcuC"),
        cell_library="gf180mcu_fd_sc_mcu9t5v0",
        hdl_toplevel="top",
        macros=[
            {
                "instance": "u_macro",
                "lef": str(macro_lef),
                "cell_name": macro_cell_name,
                "x_um": 5.0,
                "y_um": 5.0,
                "orientation": "R0",
                "gds": str(macro_gds),
            }
        ],
        out_path=str(out_path),
    )

    assert out_path.is_file()
    result = kdb.Layout()
    result.read(str(out_path))

    # The macro's own drawn box (100x100 raw units at dbu=0.001 -- 0.1x0.1
    # real microns) must come out at its true size, not rescaled by the
    # DBU-mismatched macro-GDS read.
    macro_cell = result.cell(macro_cell_name)
    assert macro_cell is not None
    met1_layer = result.layer(kdb.LayerInfo(68, 20))
    macro_shapes = list(macro_cell.shapes(met1_layer).each())
    assert len(macro_shapes) == 1
    box_um = macro_shapes[0].bbox().to_dtype(result.dbu)
    assert round(box_um.width(), 4) == pytest.approx(0.1)
    assert round(box_um.height(), 4) == pytest.approx(0.1)

    # The DEF-derived instance placement (raw 10000 / DATABASE MICRONS 2000
    # = 5.0 real microns) must also survive the subsequent macro-GDS read
    # unrescaled.
    top_cell = result.top_cell()
    macro_insts = [
        inst for inst in top_cell.each_inst() if inst.cell.name == macro_cell_name
    ]
    assert len(macro_insts) == 1
    disp_um = macro_insts[0].dtrans.disp
    assert round(disp_um.x, 4) == pytest.approx(5.0)
    assert round(disp_um.y, 4) == pytest.approx(5.0)


def test_merge_def_to_gds_rejects_merged_bbox_outside_diearea(tmp_path):
    """Regression guard for issue #1090's second, independent fix: a merged
    top-cell bounding box that extends beyond the DEF's own `DIEAREA` -- the
    same symptom a DBU mismatch produces -- must raise, not silently write a
    wrong GDS. Engineered directly (a standard-cell GDS view whose own drawn
    geometry sits far outside the die boundary) rather than via an actual
    DBU mismatch, so this test exercises the sanity check itself,
    independent of whether the read-side fix above is doing its job.

    Issue #1335 made the guard's tolerance the merged cell library's own
    *measured* abutment-box overhang (capped at the tech LEF's own row
    height, see `test_merge_def_to_gds_caps_measured_overhang_at_site_height`
    below) rather than a fixed 0.01 um -- this fixture's own shape is so far
    outside the die (tens of thousands of microns) that even a
    measurement taken directly from it, before any capping, would still
    leave the merged bbox far outside the expanded die, so this stays a
    valid regression guard for the doubling/halving symptom either way."""
    root = tmp_path / "install"
    cell_name = "testcell"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_tiny_tech_lef(tech_lef)
    _write_tiny_cell_lef(cell_lef, cell_name)

    gds_dir = root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "gds"
    gds_dir.mkdir(parents=True)
    # A cell GDS view whose own shape sits far outside the DEF's declared
    # `DIEAREA ( 0 0 ) ( 4600 2720 )` (4.6 x 2.72 um) -- e.g. a box spanning
    # 100..200 um, more than 20x the die's own extent.
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell(cell_name)
    layer = layout.layer(kdb.LayerInfo(68, 20))
    cell.shapes(layer).insert(
        kdb.Box(100_000_000, 100_000_000, 200_000_000, 200_000_000)
    )
    layout.write(str(gds_dir / "sky130_fd_sc_hd.gds"))

    def_path = tmp_path / "design.def"
    _write_tiny_def(def_path, design_name="top", cell_name=cell_name)

    with pytest.raises(PlaceAndRouteError, match="DIEAREA"):
        place_and_route._merge_def_to_gds(
            def_path=str(def_path),
            tech_lef=str(tech_lef),
            cell_lef=str(cell_lef),
            pdk_info=_fake_pdk_info(root),
            cell_library="sky130_fd_sc_hd",
            hdl_toplevel="top",
            macros=[],
            out_path=str(tmp_path / "out.gds"),
        )


def test_merge_def_to_gds_tolerates_cell_library_abutment_overhang(tmp_path):
    """Issue #1335: open_pdks standard-cell libraries (gf180mcu in
    particular) deliberately draw geometry beyond their own LEF abutment
    box so abutting cells' wells/implants merge across a row -- e.g.
    gf180mcu_fd_sc_mcu9t5v0's own cells overhang by ~0.43/0.45 um, its
    `__endcap` cell by 2.93 um. A merge whose only "defect" is this kind of
    legitimate, small, library-declared overhang must succeed, not raise --
    before this fix, the guard's fixed 0.01 um tolerance rejected it."""
    root = tmp_path / "install"
    cell_name = "testcell"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_tiny_tech_lef(tech_lef)  # SITE unithd SIZE 0.46 BY 2.72
    _write_tiny_cell_lef(cell_lef, cell_name)  # MACRO testcell SIZE 0.46 BY 2.72

    gds_dir = root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "gds"
    gds_dir.mkdir(parents=True)
    # A cell GDS view that draws 0.1 um beyond its own LEF `SIZE` box on the
    # low edges -- the same shape as open_pdks' own deliberate well/implant-
    # merge overhang, just smaller in magnitude than gf180mcu's real
    # ~0.43 um (a 0.1 um overhang already exceeds the fixed 0.01 um
    # tolerance this test would have tripped on before this fix).
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell(cell_name)
    layer = layout.layer(kdb.LayerInfo(68, 20))
    cell.shapes(layer).insert(kdb.Box(-100, -100, 460, 2720))
    layout.write(str(gds_dir / "sky130_fd_sc_hd.gds"))

    def_path = tmp_path / "design.def"
    # A single instance placed flush at the DEF's own origin (matching
    # `DIEAREA ( 0 0 ) ( 4600 2720 )`), so the cell's own left/bottom
    # overhang lands exactly at (and slightly past) the die boundary.
    _write_tiny_def(def_path, design_name="top", cell_name=cell_name)

    out_path = tmp_path / "out.gds"
    place_and_route._merge_def_to_gds(
        def_path=str(def_path),
        tech_lef=str(tech_lef),
        cell_lef=str(cell_lef),
        pdk_info=_fake_pdk_info(root),
        cell_library="sky130_fd_sc_hd",
        hdl_toplevel="top",
        macros=[],
        out_path=str(out_path),
    )

    assert out_path.is_file()


def test_merge_def_to_gds_caps_measured_overhang_at_site_height(tmp_path):
    """Issue #1335: the DIEAREA guard's tolerance is the merged cell
    library's own measured abutment-box overhang, but capped at the tech
    LEF's own row (`SITE`) height -- well/implant-merge geometry never
    spans multiple rows, so a measurement larger than that (however it
    arose) must not blindly widen the tolerance far enough to accept a
    genuinely out-of-die placement."""
    root = tmp_path / "install"
    cell_name = "testcell"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_tiny_tech_lef(tech_lef)  # SITE unithd SIZE 0.46 BY 2.72 -> 2.72 um cap
    _write_tiny_cell_lef(cell_lef, cell_name)

    gds_dir = root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "gds"
    gds_dir.mkdir(parents=True)
    # A cell GDS view that overhangs its own LEF `SIZE` box by 5 um on the
    # left -- larger than the 2.72 um row-height cap, so a die-edge
    # instance below must still be rejected rather than have its tolerance
    # widened to accept a 5 um excursion.
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell(cell_name)
    layer = layout.layer(kdb.LayerInfo(68, 20))
    cell.shapes(layer).insert(kdb.Box(-5_000, 0, 460, 2_720))
    layout.write(str(gds_dir / "sky130_fd_sc_hd.gds"))

    def_path = tmp_path / "design.def"
    _write_tiny_def(def_path, design_name="top", cell_name=cell_name)

    with pytest.raises(PlaceAndRouteError, match="DIEAREA"):
        place_and_route._merge_def_to_gds(
            def_path=str(def_path),
            tech_lef=str(tech_lef),
            cell_lef=str(cell_lef),
            pdk_info=_fake_pdk_info(root),
            cell_library="sky130_fd_sc_hd",
            hdl_toplevel="top",
            macros=[],
            out_path=str(tmp_path / "out.gds"),
        )


# --------------------------------------------------------------------------- #
# Unrouted single-pin DEF net names (issue #1488): KLayout's LEF/DEF reader
# only stamps `net_property_name` onto the *routed* geometry it draws in the
# top cell, so a net whose whole physical presence is one standard cell's own
# pin (a tie cell's output with nothing to route to) reaches `klt extract
# --def-net-names` with no name carrier at all. The merge synthesizes one.
# --------------------------------------------------------------------------- #


def _write_tie_cell_tech_lef(path: Path) -> None:
    """`_write_tiny_tech_lef`'s shape, but routing on `li1` (the layer
    sky130's own extraction deck lists first in `metals`, and the layer a
    real sky130 standard cell draws its output pin on) and with a taller
    `SITE` so the tie-cell GDS view below fits inside one row."""
    path.write_text(
        "VERSION 5.7 ;\n"
        'BUSBITCHARS "[]" ;\n'
        'DIVIDERCHAR "/" ;\n'
        "UNITS\n"
        "  DATABASE MICRONS 1000 ;\n"
        "END UNITS\n"
        "MANUFACTURINGGRID 0.005 ;\n"
        "SITE unithd\n"
        "  SYMMETRY Y ;\n"
        "  CLASS CORE ;\n"
        "  SIZE 0.46 BY 4.00 ;\n"
        "END unithd\n"
        "LAYER li1\n"
        "  TYPE ROUTING ;\n"
        "  DIRECTION HORIZONTAL ;\n"
        "  WIDTH 0.14 ;\n"
        "  PITCH 0.34 ;\n"
        "END li1\n",
        encoding="utf-8",
    )


def _write_tie_cell_lef(path: Path, *, pin_name: str = "HI") -> None:
    """A one-output-pin standard cell (the tie-cell shape issue #1488 is
    about): a single `li1` `PORT` rectangle covering the drain pad the GDS
    view below draws, and no input signal pin at all."""
    path.write_text(
        "VERSION 5.7 ;\n"
        'BUSBITCHARS "[]" ;\n'
        'DIVIDERCHAR "/" ;\n'
        "UNITS\n"
        "  DATABASE MICRONS 1000 ;\n"
        "END UNITS\n"
        "MACRO tiecell\n"
        "  CLASS CORE ;\n"
        "  SITE unithd ;\n"
        "  SIZE 2.0 BY 4.0 ;\n"
        f"  PIN {pin_name}\n"
        "    DIRECTION OUTPUT ;\n"
        "    PORT\n"
        "      LAYER li1 ; RECT 1.6 0.2 2.0 0.8 ;\n"
        "    END\n"
        f"  END {pin_name}\n"
        "END tiecell\n",
        encoding="utf-8",
    )


def _write_tie_cell_gds(path: Path) -> None:
    """A GDS view for the `tiecell` macro above carrying *real* sky130-deck
    device geometry (one NMOS + one PMOS sharing a poly gate, contacted up to
    `li1`), so extraction of the merged layout produces genuine nets rather
    than bare, purged metal islands. Shaped after `tests/test_extract.py`'s
    own `_make_inverter_layout`, minus every text label -- an unlabelled net
    is exactly what a DEF->GDS merge leaves behind for an internal net, and
    is what `--def-net-names` has to rename."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell("tiecell")

    def draw(layer, datatype, box):
        cell.shapes(layout.layer(layer, datatype)).insert(box)

    draw(65, 20, kdb.Box(0, 0, 2000, 1000))  # diff.drawing (nmos active)
    draw(65, 20, kdb.Box(0, 2000, 2000, 3000))  # diff.drawing (pmos active)
    draw(64, 20, kdb.Box(-500, 1500, 2500, 3500))  # nwell.drawing
    draw(66, 20, kdb.Box(800, -200, 1200, 3200))  # poly.drawing (shared gate)
    for y0 in (0, 2000):
        draw(66, 44, kdb.Box(100, y0 + 300, 300, y0 + 700))  # licon1 (S)
        draw(66, 44, kdb.Box(1700, y0 + 300, 1900, y0 + 700))  # licon1 (D)
        draw(67, 20, kdb.Box(0, y0 + 200, 400, y0 + 800))  # li1 (S pad)
        draw(67, 20, kdb.Box(1600, y0 + 200, 2000, y0 + 800))  # li1 (D pad)
    draw(66, 44, kdb.Box(900, 1400, 1100, 1600))  # gate contact
    draw(67, 20, kdb.Box(850, 1350, 1150, 1650))
    draw(65, 44, kdb.Box(-400, 2400, -200, 2600))  # tap.drawing (nwell tap)
    layout.write(str(path))


def _write_li1_layer_map(path: Path) -> None:
    """The three `li1` rows a real open_pdks `sky130A.map` carries, in the
    same whitespace-delimited `<lef layer> <purposes> <gds layer> <gds
    datatype>` shape -- the `NET` purpose (67/20) is what the merge resolves
    a LEF `PORT`'s own layer name through -- plus that file's own trailing
    `DIEAREA ALL 235 4` row, so every merge through this fixture carries the
    full-die boundary polygon a real merge always does (issue #2473: it sits
    under every pin label and is likewise invisible to the sky130 extraction
    deck, so leaving it out would make the fixture easier than reality)."""
    path.write_text(
        "li1     NET,SPNET,VIA            67  20\n"
        "li1     LEFPIN,PIN               67  16\n"
        "NAME    li1/LABEL,li1/LEFPIN     67  5\n"
        "DIEAREA ALL                      235 4\n",
        encoding="utf-8",
    )


def _write_tie_cell_def(path: Path, *, nets: str) -> None:
    """Two `tiecell` instances placed far apart, with a caller-supplied
    `NETS` section body (one `- <net> ...` record per line)."""
    path.write_text(
        "VERSION 5.8 ;\n"
        'DIVIDERCHAR "/" ;\n'
        'BUSBITCHARS "[]" ;\n'
        "DESIGN top ;\n"
        "UNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( -1000 -1000 ) ( 20000 20000 ) ;\n"
        "ROW ROW_0 unithd 0 0 N DO 10 BY 1 STEP 2000 0 ;\n"
        "COMPONENTS 2 ;\n"
        "- u_tie1 tiecell + PLACED ( 0 0 ) N ;\n"
        "- u_tie2 tiecell + PLACED ( 6000 8000 ) N ;\n"
        "END COMPONENTS\n"
        f"NETS {len([line for line in nets.splitlines() if line.strip()])} ;\n"
        f"{nets}"
        "END NETS\n"
        "END DESIGN\n",
        encoding="utf-8",
    )


def _tie_cell_merge_inputs(tmp_path: Path, *, layer_map: bool = True) -> dict:
    """Every `_merge_def_to_gds` keyword the tie-cell fixture needs, with the
    standard-cell GDS view (and, optionally, the `li1` layer map) written to
    the open_pdks-shaped locations `_resolve_gds_view`/`resolve_klayout_layer_map`
    look in."""
    root = tmp_path / "install"
    tech_lef = tmp_path / "tech.tlef"
    cell_lef = tmp_path / "cells.lef"
    _write_tie_cell_tech_lef(tech_lef)
    _write_tie_cell_lef(cell_lef)

    gds_dir = root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "gds"
    gds_dir.mkdir(parents=True)
    _write_tie_cell_gds(gds_dir / "sky130_fd_sc_hd.gds")

    pdk_info = _fake_pdk_info(root)
    if layer_map:
        tech_dir = root / "sky130A" / "libs.tech" / "klayout" / "tech"
        tech_dir.mkdir(parents=True)
        _write_li1_layer_map(tech_dir / "sky130A.map")
        pdk_info["assets"]["klayout"] = str(tech_dir.parent)

    return {
        "tech_lef": str(tech_lef),
        "cell_lef": str(cell_lef),
        "pdk_info": pdk_info,
        "cell_library": "sky130_fd_sc_hd",
        "hdl_toplevel": "top",
        "macros": [],
    }


def _stamped_def_net_names(gds_path: Path) -> dict[str, tuple[int, int, int, int]]:
    """`{<DEF net name>: <bbox as a dbu 4-tuple>}` for every top-cell shape in
    `gds_path` carrying the DEF net-name shape property `--def-net-names`
    reads (`extract_abstract.DEF_NET_NAME_PROPERTY_ID`, i.e. `1`)."""
    layout = kdb.Layout()
    layout.read(str(gds_path))
    top = layout.top_cell()
    stamped: dict[str, tuple[int, int, int, int]] = {}
    for layer_index in layout.layer_indexes():
        for shape in top.shapes(layer_index).each():
            name = shape.property(extract_module.DEF_NET_NAME_PROPERTY_ID)
            if isinstance(name, str) and name:
                box = shape.bbox()
                stamped[name] = (box.left, box.bottom, box.right, box.top)
    return stamped


def test_merge_stamps_def_net_names_on_unrouted_single_pin_nets(tmp_path):
    """Issue #1488's core defect: two structurally identical tie cells, each
    driving its own one-pin net with no `ROUTED` section at all. KLayout's
    DEF reader draws no top-cell geometry for either net, so neither carried
    a `net_property_name` stamp anywhere `--def-net-names` could see it. The
    merge now synthesizes one marker shape per such net, on the pin's own
    resolved GDS layer, at the pin's own placed location -- distinct per
    instance, never a shared macro-cell annotation."""
    inputs = _tie_cell_merge_inputs(tmp_path)
    def_path = tmp_path / "design.def"
    _write_tie_cell_def(
        def_path,
        nets="- net_hi_1 ( u_tie1 HI ) + USE SIGNAL ;\n"
        "- net_hi_2 ( u_tie2 HI ) + USE SIGNAL ;\n",
    )
    out_path = tmp_path / "out.gds"

    result = place_and_route._merge_def_to_gds(
        def_path=str(def_path), out_path=str(out_path), **inputs
    )

    assert result["def_net_names"] == {
        "single_pin_markers": 2,
        "unresolved_single_pin_nets": [],
    }
    stamped = _stamped_def_net_names(out_path)
    assert set(stamped) == {"net_hi_1", "net_hi_2"}
    # Each marker is the 2 dbu even-edged box nearest its own instance's placed
    # pin centre (issue #9197) -- the LEF `PORT` centre (1.8, 0.5) um + its placement.
    assert stamped["net_hi_1"] == (1800, 500, 1802, 502)
    assert stamped["net_hi_2"] == (7800, 8500, 7802, 8502)


def test_merge_single_pin_net_markers_survive_extraction(tmp_path):
    """The acceptance measurement for issue #1488, end to end: the merged
    GDS extracts with `--def-net-names` to the DEF's own two net names,
    where a default extraction (and a pre-fix `--def-net-names` run) can only
    synthesize `$<id>` placeholders for them."""
    inputs = _tie_cell_merge_inputs(tmp_path)
    def_path = tmp_path / "design.def"
    _write_tie_cell_def(
        def_path,
        nets="- net_hi_1 ( u_tie1 HI ) + USE SIGNAL ;\n"
        "- net_hi_2 ( u_tie2 HI ) + USE SIGNAL ;\n",
    )
    out_path = tmp_path / "out.gds"
    place_and_route._merge_def_to_gds(
        def_path=str(def_path), out_path=str(out_path), **inputs
    )

    default_names = {
        net["name"]
        for net in extract_module.run_extract(
            str(out_path), "sky130", output=str(tmp_path / "default.spice")
        )["nets"]
    }
    def_names = {
        net["name"]
        for net in extract_module.run_extract(
            str(out_path),
            "sky130",
            output=str(tmp_path / "def_names.spice"),
            def_net_names=True,
        )["nets"]
    }

    assert not {"net_hi_1", "net_hi_2"} & default_names
    assert {"net_hi_1", "net_hi_2"} <= def_names


def _write_li1_pin_def(path: Path) -> None:
    """One placed tie cell plus a top-level DEF `PINS` port declared on
    `li1` -- the exact shape OpenROAD's `place_pins` writes for an
    `io.layer_*` naming a layer below the signal-routing range (issue
    #2473). The port's own rectangle is a `+ LAYER li1` clause, which the
    open_pdks layer map resolves through li1's `LEFPIN,PIN` row (67/16), not
    its `NET` row (67/20)."""
    path.write_text(
        "VERSION 5.8 ;\n"
        'DIVIDERCHAR "/" ;\n'
        'BUSBITCHARS "[]" ;\n'
        "DESIGN top ;\n"
        "UNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( -1000 -1000 ) ( 20000 20000 ) ;\n"
        "ROW ROW_0 unithd 0 0 N DO 10 BY 1 STEP 2000 0 ;\n"
        "COMPONENTS 1 ;\n"
        "- u_tie1 tiecell + PLACED ( 0 0 ) N ;\n"
        "END COMPONENTS\n"
        "PINS 1 ;\n"
        "- io_a + NET io_a + DIRECTION OUTPUT + USE SIGNAL\n"
        "  + LAYER li1 ( -70 -300 ) ( 70 300 )\n"
        "  + PLACED ( 5000 4000 ) N ;\n"
        "END PINS\n"
        "NETS 1 ;\n"
        "- io_a ( PIN io_a ) ( u_tie1 HI ) + USE SIGNAL ;\n"
        "END NETS\n"
        "END DESIGN\n",
        encoding="utf-8",
    )


def test_li1_def_pin_geometry_is_invisible_to_extraction(tmp_path, monkeypatch):
    """Legacy layouts with li1 pins only on 67/16 must still report the
    #2473 extraction error. Disable #5700's conductor staging to reproduce
    that old merge output; keep the real geometry and diagnostic assertions.
    """
    monkeypatch.setattr(
        "klayout_tools.place_and_route_gds_merge._stage_pin_conductor_layer_map",
        lambda map_path, staged_path: {"status": "unchanged", "layers": []},
    )
    inputs = _tie_cell_merge_inputs(tmp_path)
    def_path = tmp_path / "design.def"
    _write_li1_pin_def(def_path)
    out_path = tmp_path / "out.gds"

    place_and_route._merge_def_to_gds(
        def_path=str(def_path), out_path=str(out_path), **inputs
    )

    # The merge put the port rectangle on li1's LEFPIN purpose, and nothing
    # on li1's conductor purpose at the port's own position.
    merged = kdb.Layout()
    merged.read(str(out_path))
    port_box = kdb.Box(4930, 3700, 5070, 4300)
    lefpin_layer = merged.find_layer(67, 16)
    assert lefpin_layer is not None
    assert merged.top_cell().shapes(lefpin_layer).size() == 1
    conductor_layer = merged.find_layer(67, 20)
    assert (
        merged.top_cell().begin_shapes_rec_touching(conductor_layer, port_box).at_end()
    )
    # And the full-die DIEAREA marker (`DIEAREA ALL 235 4` in open_pdks' own
    # layer map) really is there, covering the port position -- the extract
    # finding below is asserted against that, not against a fixture that
    # quietly omits the one other invisible layer a real merge always has.
    die_area_layer = merged.find_layer(235, 4)
    assert die_area_layer is not None
    assert (
        not merged.top_cell()
        .begin_shapes_rec_touching(die_area_layer, port_box)
        .at_end()
    )

    def_pins = place_and_route.def_pin_names(str(def_path))
    assert def_pins == frozenset({"io_a"})

    report = extract_module.run_extract(
        str(out_path),
        "sky130",
        output=str(tmp_path / "out.spice"),
        def_pins=def_pins,
    )

    # The silent symptom the issue reports: the declared port does not
    # electrically exist in the extracted netlist.
    assert report["pin_count"] == 0

    promotion = report["def_pin_promotion"]
    assert promotion["declared"] == 1
    assert promotion["promoted"] == 0
    assert promotion["unmatched"] == ["io_a"]
    # Exactly one -- 235/4 above is equally unreadable by this deck and sits
    # under the same label, but it is not another purpose of a layer number
    # the deck reads, so it earns no second, misleading finding.
    assert len(promotion["findings"]) == 1
    finding = promotion["findings"][0]
    assert finding["severity"] == "error"
    assert finding["code"] == "def_pin_geometry_outside_connectivity_graph"
    assert (finding["layer"], finding["datatype"]) == (67, 16)
    assert finding["pins"] == ["io_a"]
    assert finding["declared_pin_count"] == 1
    assert finding["promoted_pin_count"] == 0
    assert any(w.startswith("ERROR: ") and "67/16" in w for w in report["warnings"])


def test_merge_leaves_routed_single_pin_nets_to_their_own_routed_metal(tmp_path):
    """Scoped conservatively: a net KLayout's DEF reader already stamped
    (because it *does* carry a `ROUTED` section, even with a single instance
    pin -- e.g. a net whose other terminal is a top-level `PIN`) is left
    exactly as the well-tested routed-metal path produced it, so this fix
    cannot perturb issue #951's behaviour."""
    inputs = _tie_cell_merge_inputs(tmp_path)
    def_path = tmp_path / "design.def"
    _write_tie_cell_def(
        def_path,
        nets="- net_hi_1 ( u_tie1 HI ) + ROUTED li1 ( 1800 500 ) ( 3000 * ) ;\n"
        "- net_hi_2 ( u_tie2 HI ) + USE SIGNAL ;\n",
    )
    out_path = tmp_path / "out.gds"

    result = place_and_route._merge_def_to_gds(
        def_path=str(def_path), out_path=str(out_path), **inputs
    )

    assert result["def_net_names"] == {
        "single_pin_markers": 1,
        "unresolved_single_pin_nets": [],
    }
    stamped = _stamped_def_net_names(out_path)
    assert set(stamped) == {"net_hi_1", "net_hi_2"}
    # `net_hi_1`'s name still rides its own routed wire (a 0.14 um-wide
    # `li1` segment running from x = 1.8 um out to x = 3.0 um, with KLayout's
    # own half-width square end extensions), not a synthesized marker.
    assert stamped["net_hi_1"] == (1730, 430, 3070, 570)


def test_merge_reports_unresolvable_single_pin_nets_without_crashing(tmp_path):
    """The degrade-gracefully path (issue #1488's own edge case): a single-pin
    net whose pin geometry cannot be resolved -- here because the DEF names a
    pin the LEF macro never declares -- is reported by name rather than
    crashing the merge, and simply keeps the pre-fix synthesized-`$<id>`
    fallback downstream."""
    inputs = _tie_cell_merge_inputs(tmp_path)
    def_path = tmp_path / "design.def"
    _write_tie_cell_def(
        def_path,
        nets="- net_hi_1 ( u_tie1 NOSUCHPIN ) + USE SIGNAL ;\n"
        "- net_hi_2 ( u_tie2 HI ) + USE SIGNAL ;\n",
    )
    out_path = tmp_path / "out.gds"

    result = place_and_route._merge_def_to_gds(
        def_path=str(def_path), out_path=str(out_path), **inputs
    )

    assert result["def_net_names"] == {
        "single_pin_markers": 1,
        "unresolved_single_pin_nets": ["net_hi_1"],
    }
    assert out_path.is_file()
    assert set(_stamped_def_net_names(out_path)) == {"net_hi_2"}


def test_merge_reports_unresolved_single_pin_nets_without_a_layer_map(tmp_path):
    """No open_pdks layer-map file means no way to resolve a LEF `PORT`'s own
    layer name to the GDS layer the cell's view actually draws that pin on,
    so every single-pin net is reported unresolved rather than guessed at --
    the same "degrade gracefully, never fabricate" posture `resolve_klayout_layer_map`
    itself takes (`resolution: "none"`)."""
    inputs = _tie_cell_merge_inputs(tmp_path, layer_map=False)
    def_path = tmp_path / "design.def"
    _write_tie_cell_def(
        def_path,
        nets="- net_hi_1 ( u_tie1 HI ) + USE SIGNAL ;\n"
        "- net_hi_2 ( u_tie2 HI ) + USE SIGNAL ;\n",
    )
    out_path = tmp_path / "out.gds"

    result = place_and_route._merge_def_to_gds(
        def_path=str(def_path), out_path=str(out_path), **inputs
    )

    assert result["resolution"] == "none"
    assert result["def_net_names"] == {
        "single_pin_markers": 0,
        "unresolved_single_pin_nets": ["net_hi_1", "net_hi_2"],
    }
    assert _stamped_def_net_names(out_path) == {}


def test_merged_gds_carries_def_component_names_as_instance_properties(tmp_path):
    """Characterisation of the KLayout behaviour the marker pass is built on
    (`LEFDEFReaderConfiguration.instance_property_name`, whose default is
    property `1`, verified against klayout 0.30.10): each placed instance
    already carries its own DEF `COMPONENTS` name, which is what lets a
    `(instance, pin)` connection from the DEF's `NETS` section be resolved to
    *one* placement rather than to the macro cell every instance shares. The
    merge relies on the default and never sets the option, so this also
    guards the assumption against a future KLayout default change."""
    inputs = _tie_cell_merge_inputs(tmp_path)
    def_path = tmp_path / "design.def"
    _write_tie_cell_def(def_path, nets="- net_hi_1 ( u_tie1 HI ) + USE SIGNAL ;\n")
    out_path = tmp_path / "out.gds"

    place_and_route._merge_def_to_gds(
        def_path=str(def_path), out_path=str(out_path), **inputs
    )

    layout = kdb.Layout()
    layout.read(str(out_path))
    assert [inst.properties() for inst in layout.top_cell().each_inst()] == [
        {place_and_route._DEF_INSTANCE_NAME_PROPERTY_ID: "u_tie1"},
        {place_and_route._DEF_INSTANCE_NAME_PROPERTY_ID: "u_tie2"},
    ]


# --------------------------------------------------------------------------- #
# Integration: real OpenROAD + a real, host-resolved sky130 PDK
# (skipped when either is unavailable -- never required for CI, see this
# module's own docstring)
# --------------------------------------------------------------------------- #

#: Real `openroad` invocations here run a full synthesis->place->route flow
#: against a real sky130/gf180mcu PDK install -- on a dev host with a local
#: `openroad` wrapper (even a Docker-backed one, as `shutil.which` only checks
#: PATH resolution) these are genuinely slow, multi-minute-per-test
#: integration runs. CI never installs `openroad` so this tier already skips
#: there for free; `KLT_SKIP_OPENROAD_TESTS=1` (local-only, set by
#: `npm run check:ci` -- never by CI) lets a host that *does* have `openroad`
#: skip this tier locally too, mirroring `tests/test_extract.py`'s
#: `KLT_SKIP_NGSPICE_TESTS` knob for the analogous ngspice case (issue #1651).
HAVE_OPENROAD = shutil.which("openroad") is not None and (
    os.environ.get("KLT_SKIP_OPENROAD_TESTS") != "1"
)


def _techlef_declares_layers(tlef_path: str, layers: tuple[str, ...]) -> bool:
    """True when ``tlef_path`` declares a ``LAYER <name>`` for every entry in
    ``layers`` (issue #1331).

    A cheap textual scan rather than a LEF parse: the gate only needs to know
    whether a metal name the request will reference exists in this variant's
    stack at all, and every open_pdks tech LEF writes those declarations one
    per line as ``LAYER <name>``."""
    try:
        with open(tlef_path, encoding="utf-8", errors="replace") as handle:
            declared = {
                line.split()[1]
                for line in handle
                if line.startswith("LAYER ") and len(line.split()) >= 2
            }
    except OSError:
        return False
    return all(layer in declared for layer in layers)


def _find_real_pnr_variant(
    cell_library: str, required_layers: tuple[str, ...] = ()
) -> tuple[str, str] | None:
    """Search every install/variant `list_pdks()` discovers for one shipping
    a real ``cell_library`` liberty + tech/cell LEF + GDS view. Returns
    ``(root, variant)`` or ``None``.

    Parameterized by cell library (issue #637) so the same gate serves both
    the sky130hd and gf180mcu live worked examples -- the four asset paths
    it probes are exactly what `lef_files()`/`_resolve_liberty`/
    `_resolve_gds_view` resolve, and none of them is PDK-family-specific.

    ``required_layers`` additionally requires the variant's ``__nom.tlef`` to
    declare each named routing layer (issue #1331). Asset *presence* is not
    sufficient for gf180mcu: a stock volare/open_pdks gf180mcu install ships
    four sibling variants that differ **only** in metal-stack depth --
    ``gf180mcuA`` is 3LM (``Metal1``..``Metal3``), ``gf180mcuB`` 4LM,
    ``gf180mcuC``/``gf180mcuD`` 5LM -- and all four ship a complete
    ``gf180mcu_fd_sc_mcu9t5v0`` liberty/LEF/GDS set. Without this check the
    first variant sorted alphabetically (``gf180mcuA``) wins the gate, and
    the run dies mid-flow in the ``place`` stage with
    ``[ERROR PPL-0051] Layer Metal4 not found`` -- observed live against
    ``openroad 26Q3-1080-gab6fd26351`` + volare
    ``open_pdks c6d73a35f524070e85faff4a6a9eef49553ebc2b``. The layers this
    module's gf180mcu request actually references are the ORFS-sourced
    ``Metal2``..``Metal5`` signal-routing range in
    ``place_and_route._ROUTING_LAYER_RANGE`` plus the ``Metal3``/``Metal4``
    IO layers below, i.e. a 5LM variant."""
    try:
        result = pdk_module.list_pdks()
    except Exception:
        return None
    for install in result["installs"]:
        for variant in install["variants"]:
            lib_dir = os.path.join(
                install["root"], variant["name"], "libs.ref", cell_library
            )
            tlef = os.path.join("techlef", f"{cell_library}__nom.tlef")
            if not all(
                os.path.exists(os.path.join(lib_dir, sub))
                for sub in (
                    "lib",
                    tlef,
                    os.path.join("lef", f"{cell_library}.lef"),
                    os.path.join("gds", f"{cell_library}.gds"),
                )
            ):
                continue
            if required_layers and not _techlef_declares_layers(
                os.path.join(lib_dir, tlef), required_layers
            ):
                continue
            return install["root"], variant["name"]
    return None


_REAL_SKY130_PNR_VARIANT = _find_real_pnr_variant("sky130_fd_sc_hd")
#: gf180mcu needs a 5LM variant -- see `_find_real_pnr_variant`'s docstring.
_REAL_GF180MCU_PNR_VARIANT = _find_real_pnr_variant(
    _GF180MCU_CELL_LIBRARY,
    required_layers=("Metal2", "Metal3", "Metal4", "Metal5"),
)
#: The 7-track sibling (issue #2123's third preset). Same 5LM requirement --
#: `pdn_grid_strategy_7t_6M.cfg`'s own straps reach `Metal5`.
_REAL_GF180MCU_7T_PNR_VARIANT = _find_real_pnr_variant(
    _GF180MCU_7T_CELL_LIBRARY,
    required_layers=("Metal2", "Metal3", "Metal4", "Metal5"),
)


def _find_real_ihp_pnr_variant(cell_library: str) -> tuple[str, str] | None:
    """IHP-Open-PDK-shaped twin of `_find_real_pnr_variant` (issue #1784).

    `_find_real_pnr_variant` cannot find a real IHP-Open-PDK install: its
    presence probe hardcodes open_pdks' `techlef/<cell_library>__<corner>
    .tlef` layout, and IHP ships a single, corner-invariant tech LEF
    (named after the *process*, not `cell_library`) directly under `lef/`
    instead -- no `techlef/` subdirectory at all (issue #1790's
    `pdk._resolve_tech_lef` fallback, verified live against a real fetched
    IHP-Open-PDK v0.3.0 install). Rather than re-implement that structural
    "the other `.lef` file in `lef/`" resolution a second time here, this
    probe delegates to the real `pdk.lef_files()` resolver directly and
    only checks the result -- so it can never drift out of sync with what
    `_resolve_lef` itself will actually resolve at run time.

    Skips any variant that *does* ship a `techlef/` subdirectory (that
    shape is already covered by `_find_real_pnr_variant` above) so the two
    probes never double-count the same open_pdks-shaped install."""
    try:
        result = pdk_module.list_pdks()
    except Exception:
        return None
    for install in result["installs"]:
        for variant in install["variants"]:
            lib_dir = os.path.join(
                install["root"], variant["name"], "libs.ref", cell_library
            )
            if not os.path.isdir(os.path.join(lib_dir, "lib")):
                continue
            if not os.path.isfile(os.path.join(lib_dir, "gds", f"{cell_library}.gds")):
                continue
            if os.path.isdir(os.path.join(lib_dir, "techlef")):
                continue
            try:
                lefs = pdk_module.lef_files(
                    cell_library, variant=variant["name"], root=install["root"]
                )
            except Exception:
                continue
            if lefs["tech_lef"] is None or lefs["cell_lef"] is None:
                continue
            return install["root"], variant["name"]
    return None


_REAL_SG13G2_PNR_VARIANT = _find_real_ihp_pnr_variant(_SG13G2_CELL_LIBRARY)


@pytest.mark.skipif(
    not HAVE_OPENROAD, reason="openroad is not installed on this machine"
)
@pytest.mark.skipif(
    _REAL_SKY130_PNR_VARIANT is None,
    reason="no real sky130_fd_sc_hd LEF/liberty/GDS set resolves via list_pdks()",
)
def test_integration_real_openroad_gcd_worked_example(tmp_path, monkeypatch):
    """The GCD worked example, run against a real `openroad` binary and a
    real, host-resolved sky130 PDK install."""
    root, variant = _REAL_SKY130_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)

    # A real synthesized netlist, produced the same way Phase 2's own
    # integration test does (via `klt synthesize`), kept minimal here.
    from klayout_tools.synthesize import run_synthesize

    rtl_path = tmp_path / "gcd.v"
    rtl_path.write_text(_GCD_RTL, encoding="utf-8")
    synth_request = _write_request(
        tmp_path / "synth_request.json",
        {
            "engine": "yosys",
            "sources": ["gcd.v"],
            "hdl_toplevel": "gcd",
            "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        },
    )
    synth_report = run_synthesize(synth_request)

    request_path = _write_request(
        tmp_path / "pnr_request.json",
        _base_request(
            netlist=_synth_netlist_path(synth_request, "gcd", synth_report["run_id"])
        ),
    )

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["def_path"] is not None
    assert os.path.isfile(report["def_path"])
    assert report["gds_path"] is not None
    assert os.path.isfile(report["gds_path"])
    assert report["die_area_um2"] is not None
    assert report["core_area_um2"] is not None


@pytest.mark.skipif(
    not HAVE_OPENROAD, reason="openroad is not installed on this machine"
)
@pytest.mark.skipif(
    _REAL_GF180MCU_PNR_VARIANT is None,
    reason=(
        "no real gf180mcu_fd_sc_mcu9t5v0 LEF/liberty/GDS set on a 5LM "
        "variant (tech LEF declaring Metal2-Metal5) resolves via list_pdks()"
    ),
)
def test_integration_real_openroad_gcd_worked_example_gf180mcu(tmp_path, monkeypatch):
    """The same GCD worked example as above, on gf180mcu instead of sky130hd
    (issue #637) -- `klt synthesize` -> `klt place-and-route`, floorplan
    through a full detailed route, against a real `openroad` binary and a
    real host-resolved gf180mcu install.

    This is the automated form of this issue's "one real synthesized
    gf180mcu netlist reaches a routed GDS end-to-end" acceptance criterion.
    Gated exactly like its sky130hd sibling, and skipped (never failed) on
    a machine without both halves of the toolchain -- CI installs neither
    `openroad` nor a real gf180mcu standard-cell PDK today.

    `request.pdk.corner` is deliberately omitted so `_resolve_liberty`
    resolves the install's own nominal corner, rather than this test
    hard-coding one gf180mcu liberty corner name. Floorplan site and IO
    layers are ORFS's own `platforms/gf180/config.mk` values
    (`PLACE_SITE ?= GF018hv5v_green_sc9` for `TRACK_OPTION ?= 9t`,
    `IO_PLACER_H/V ?= Metal3/Metal4`); the 10 ns clock is a realistic
    180 nm/5 V target rather than sky130hd's 1.1 ns.
    """
    root, variant = _REAL_GF180MCU_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)

    from klayout_tools.synthesize import run_synthesize

    rtl_path = tmp_path / "gcd.v"
    rtl_path.write_text(_GCD_RTL, encoding="utf-8")
    synth_request = _write_request(
        tmp_path / "synth_request.json",
        {
            "engine": "yosys",
            "sources": ["gcd.v"],
            "hdl_toplevel": "gcd",
            "pdk": {"cell_library": _GF180MCU_CELL_LIBRARY},
        },
    )
    synth_report = run_synthesize(synth_request)

    request_path = _write_request(
        tmp_path / "pnr_request.json",
        _base_request(
            netlist=_synth_netlist_path(synth_request, "gcd", synth_report["run_id"]),
            pdk={"cell_library": _GF180MCU_CELL_LIBRARY},
            floorplan={
                "method": "utilization",
                "utilization_pct": 38,
                "aspect_ratio": 1.0,
                "core_margin_um": 2.0,
                "site": "GF018hv5v_green_sc9",
            },
            io={"layer_h": "Metal3", "layer_v": "Metal4"},
            constraints={"clock_port": "clk", "clock_period_ns": 10.0},
        ),
    )

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["def_path"] is not None
    assert os.path.isfile(report["def_path"])
    assert report["gds_path"] is not None
    assert os.path.isfile(report["gds_path"])
    assert report["die_area_um2"] is not None
    assert report["core_area_um2"] is not None


@pytest.mark.skipif(
    not HAVE_OPENROAD, reason="openroad is not installed on this machine"
)
@pytest.mark.skipif(
    _REAL_SG13G2_PNR_VARIANT is None,
    reason=(
        "no real sg13g2_stdcell LEF/liberty/GDS set resolves via "
        "_find_real_ihp_pnr_variant()"
    ),
)
def test_integration_real_openroad_gcd_worked_example_sg13g2(tmp_path, monkeypatch):
    """The same GCD worked example as above, on IHP's `sg13g2_stdcell`
    instead of sky130hd/gf180mcu (issue #1784) -- `klt synthesize` -> `klt
    place-and-route`, floorplan through a full detailed route, against a
    real `openroad` binary and a real host-resolved IHP-Open-PDK install
    (fetched locally via `scripts/fetch-ihp-sg13g2.sh`).

    This is the automated form of this issue's "Integration test: gate a
    full synthesize -> place-and-route run behind a real-PDK-install check
    ... mirroring the existing `_integration_real_openroad_*` gf180mcu
    pattern" test-plan item -- gated by `_find_real_ihp_pnr_variant`
    (IHP's own no-`techlef/`-directory layout; `_find_real_pnr_variant`
    itself cannot see a real ihp-sg13g2 install) and skipped, never failed,
    on a machine without both halves of the toolchain.

    Verified live 2026-09-14 against `openroad 26Q3-1278-g4421880472` +
    a real fetched IHP-Open-PDK v0.3.0 install: `status: "ok"`,
    `stage_reached: "route"`, 0 setup/hold violations, and a valid merged
    GDS -- see `docs/cli/place-and-route.md`'s "Live verification" section
    for the full transcript.

    `request.pdk.corner` is deliberately omitted so `_resolve_liberty`
    resolves the install's own nominal corner (`typ_1p20V_25C`), rather
    than this test hard-coding one. Floorplan site and IO layers are IHP's
    own LibreLane `libs.tech/librelane/sg13g2_stdcell/config.tcl` /
    `libs.tech/librelane/config.tcl` values (`PLACE_SITE "CoreSite"`,
    `FP_IO_HLAYER "Metal3"` / `FP_IO_VLAYER "Metal2"`); the 10 ns clock
    mirrors the gf180mcu worked example's own conservative choice rather
    than sky130hd's aggressive 1.1 ns target."""
    root, variant = _REAL_SG13G2_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)

    from klayout_tools.synthesize import run_synthesize

    rtl_path = tmp_path / "gcd.v"
    rtl_path.write_text(_GCD_RTL, encoding="utf-8")
    synth_request = _write_request(
        tmp_path / "synth_request.json",
        {
            "engine": "yosys",
            "sources": ["gcd.v"],
            "hdl_toplevel": "gcd",
            "pdk": {"cell_library": _SG13G2_CELL_LIBRARY},
        },
    )
    synth_report = run_synthesize(synth_request)

    request_path = _write_request(
        tmp_path / "pnr_request.json",
        _base_request(
            netlist=_synth_netlist_path(synth_request, "gcd", synth_report["run_id"]),
            pdk={"cell_library": _SG13G2_CELL_LIBRARY},
            floorplan={
                "method": "utilization",
                "utilization_pct": 38,
                "aspect_ratio": 1.0,
                "core_margin_um": 2.0,
                "site": "CoreSite",
            },
            io={"layer_h": "Metal3", "layer_v": "Metal2"},
            constraints={"clock_port": "clk", "clock_period_ns": 10.0},
        ),
    )

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["def_path"] is not None
    assert os.path.isfile(report["def_path"])
    assert report["gds_path"] is not None
    assert os.path.isfile(report["gds_path"])
    assert report["die_area_um2"] is not None
    assert report["core_area_um2"] is not None


@pytest.mark.skipif(
    not HAVE_OPENROAD, reason="openroad is not installed on this machine"
)
@pytest.mark.skipif(
    _REAL_SG13G2_PNR_VARIANT is None,
    reason=(
        "no real sg13g2_stdcell LEF/liberty/GDS set resolves via "
        "_find_real_ihp_pnr_variant()"
    ),
)
def test_integration_real_openroad_power_pdn_sg13g2(tmp_path, monkeypatch):
    """Issue #2441: the same GCD worked example as the run above, this time
    **with** `request.power` -- the case that raised "no tapcell master
    known" before this issue, because `sg13g2_stdcell` ships no tap/endcap
    cells at all.

    This is the automated form of that issue's own acceptance criterion
    ("`request.power` against `sg13g2_stdcell` completes without raising,
    `power.pdn` is `true`, and the resulting routed DEF/GDS is not
    obviously broken -- `route__drc_errors: 0` at minimum"), and the
    guarantee it protects is narrow but exact: skipping the `tapcell` Tcl
    line must cost nothing downstream. `pdngen` still builds the grid,
    `filler_placement` still closes every row gap, and the routed DEF still
    carries real `VDD`/`VSS` `SPECIALNETS` -- with *zero* tapcell/endcap
    instances, because there are none to place.

    Verified live 2026-09-24 against `openroad 26Q3-1278-g4421880472` + a
    real fetched IHP-Open-PDK v0.3.0 install: `route_drc_violation_count:
    0`, 2732 components (0 tapcells, 0 endcaps, 2343 fillers), and `VDD`/
    `VSS` special nets spanning `Metal1`..`TopMetal2`. See
    `docs/cli/place-and-route.md`'s "Live verification" section for the
    full numbers, including what `klt drc --deck sg13g2` does and does not
    report over the merged GDS (a standing platform gap, #2444, that
    predates this run).

    Every setting other than `power` reproduces that live run's own request
    verbatim -- including `core_margin_um: 4.0`, where the no-power test
    above uses `2.0` -- so `power` is the only variable between the numbers
    recorded in the docs and what this test asserts. The `power` block
    itself is `_SG13G2_STRAPS`: IHP's own LibreLane PDN geometry, cited at
    that constant's own definition.
    """
    root, variant = _REAL_SG13G2_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)

    from klayout_tools.synthesize import run_synthesize

    rtl_path = tmp_path / "gcd.v"
    rtl_path.write_text(_GCD_RTL, encoding="utf-8")
    synth_request = _write_request(
        tmp_path / "synth_request.json",
        {
            "engine": "yosys",
            "sources": ["gcd.v"],
            "hdl_toplevel": "gcd",
            "pdk": {"cell_library": _SG13G2_CELL_LIBRARY},
        },
    )
    synth_report = run_synthesize(synth_request)

    request_path = _write_request(
        tmp_path / "pnr_request.json",
        _base_request(
            netlist=_synth_netlist_path(synth_request, "gcd", synth_report["run_id"]),
            pdk={"cell_library": _SG13G2_CELL_LIBRARY},
            floorplan={
                "method": "utilization",
                "utilization_pct": 38,
                "aspect_ratio": 1.0,
                "core_margin_um": 4.0,
                "site": "CoreSite",
            },
            io={"layer_h": "Metal3", "layer_v": "Metal2"},
            constraints={"clock_port": "clk", "clock_period_ns": 10.0},
            power={"straps": _SG13G2_STRAPS},
        ),
    )

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["route_drc_violation_count"] == 0
    assert report["antenna_violation_count"] == 0

    power = report["power"]
    assert power["pdn"] is True
    assert power["global_connect"] is True
    # No master is named for cells this library does not have.
    assert power["tapcell_master"] is None
    assert power["tapless"] is True
    assert power["endcap_master"] is None
    assert power["filler_masters"] == ["sg13g2_fill_1", "sg13g2_fill_2"]

    placed = report["power"]["placed"]
    assert placed["evidence"] == "def"
    assert placed["status"] == "complete"
    assert placed["missing"] == []
    # The point of the whole change: no tapcells/endcaps, but a real PDN.
    assert placed["tapcells"] == 0
    assert placed["endcaps"] == 0
    assert placed["fillers"] > 0
    special_nets = {net["name"]: net for net in placed["special_nets"]}
    assert set(special_nets) == {"VDD", "VSS"}
    for net in special_nets.values():
        assert net["followpin_segments"] > 0
        assert net["stripe_segments"] > 0
        assert net["vias"] > 0
        # `add_pdn_connect -layers {Metal1 TopMetal1}` spans Metal2-Metal5;
        # a live run is the only thing that can confirm `pdngen` built that
        # non-adjacent via stack rather than rejecting the pairing.
        assert {"Metal1", "TopMetal1", "TopMetal2"} <= set(net["stripe_layers"])

    assert report["gds_path"] is not None
    assert os.path.isfile(report["gds_path"])


#: The `sg13g2` tile's port-to-edge assignment for the issue #9946 runs:
#: every signal port an edge pin on two adjacent die edges, so identical
#: copies abut in both axes with no facing signal pins across a seam.
_SG13G2_TILE_PIN_CONSTRAINTS = [
    {"pins": ["clk", "rst_n", "start", "a_in[*]", "b_in[*]"], "edge": "west"},
    {"pins": ["done", "result[*]"], "edge": "south"},
]

_STRIPE_WIRE_RE = re.compile(
    r"^\s*(?:\+\s+ROUTED|NEW)\s+(\S+)\s+\d+\s+\+\s+SHAPE\s+STRIPE\s+"
    r"\(\s*(-?\d+)\s+(-?\d+)\s*\)\s+\(\s*(-?\d+)\s+(-?\d+)\s*\)"
)


def _def_stripe_spans(def_path: str):
    """``(die, spans)`` from a routed DEF, in DEF units: ``die`` is the
    four-coordinate ``DIEAREA``, and ``spans[net][layer]`` lists every
    ``SHAPE STRIPE`` wire's two centreline endpoints ``(x1, y1, x2, y2)``
    -- a via statement carries one point and is skipped."""
    text = Path(def_path).read_text(encoding="utf-8")
    die = tuple(
        int(value)
        for value in re.search(
            r"^DIEAREA \( (-?\d+) (-?\d+) \) \( (-?\d+) (-?\d+) \) ;",
            text,
            re.M,
        ).groups()
    )
    spans: dict[str, dict[str, list[tuple[int, int, int, int]]]] = {}
    net = None
    in_special_nets = False
    for line in text.splitlines():
        if line.startswith("SPECIALNETS"):
            in_special_nets = True
        elif line.startswith("END SPECIALNETS"):
            break
        elif in_special_nets and line.lstrip().startswith("- "):
            net = line.split()[1]
        elif in_special_nets and net is not None:
            match = _STRIPE_WIRE_RE.match(line)
            if match:
                layer, *points = match.groups()
                spans.setdefault(net, {}).setdefault(layer, []).append(
                    tuple(int(point) for point in points)
                )
    return die, spans


@pytest.mark.skipif(
    not HAVE_OPENROAD, reason="openroad is not installed on this machine"
)
@pytest.mark.skipif(
    _REAL_SG13G2_PNR_VARIANT is None,
    reason=(
        "no real sg13g2_stdcell LEF/liberty/GDS set resolves via "
        "_find_real_ihp_pnr_variant()"
    ),
)
@pytest.mark.parametrize("extend", [True, False])
def test_integration_real_openroad_pdn_extend_to_boundary_sg13g2(
    tmp_path, monkeypatch, extend
):
    """Issue #9946: `straps[].extend_to_boundary` carries the top-metal
    straps out to the *die* bounds on a real `openroad` + real
    IHP-Open-PDK install, and omitting it leaves them inside the core.

    The tile is the GCD worked example with every signal port an edge pin
    (`io.pin_constraints`, so the die margin is occupied -- a zero core
    margin is not available, issue #9946) and the documented `sg13g2` recipe
    as explicit straps, the opt-in on `TopMetal1`/`TopMetal2` only. The
    routed DEF's own `SPECIALNETS` is the measurement: with the opt-in each
    `TopMetal2` stripe's centreline runs from the die's west bound to its
    east bound and each `TopMetal1` stripe's from south to north, for `VDD`
    and `VSS` alike -- the vertical, non-pin layer included, i.e. `pdngen`'s
    default trim pass did not pull it back. Without the opt-in the same
    stripes stay strictly inside the die (the `TopMetal2` pair span the
    core's x-range and the `TopMetal1` pair end at their last rail
    connection), which is the supply island the issue reports.

    Verified live 2026-12-16 on `openroad 26Q3-1510-g6cb3f2b704` +
    IHP-Open-PDK v0.3.0: die `( 0 0 ) ( 127725 127725 )` at 1000 DBU/um,
    `TopMetal2` wires `( 0 102960 ) ( 127725 102960 )` and `TopMetal1`
    wires `( 99720 0 ) ( 99720 127725 )`, `route_drc_violation_count: 0`,
    and `klt drc --deck sg13g2` clean over the merged GDS. A 2x2 assembly
    of the routed tiles, abutted with no stitching, grades
    `power_connectivity.status: "match"` under `klt lvs`; see
    `docs/cli/place-and-route.md`, "Reaching the die boundary".
    """
    root, variant = _REAL_SG13G2_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)

    from klayout_tools.synthesize import run_synthesize

    rtl_path = tmp_path / "gcd.v"
    rtl_path.write_text(_GCD_RTL, encoding="utf-8")
    synth_request = _write_request(
        tmp_path / "synth_request.json",
        {
            "engine": "yosys",
            "sources": ["gcd.v"],
            "hdl_toplevel": "gcd",
            "pdk": {"cell_library": _SG13G2_CELL_LIBRARY},
        },
    )
    synth_report = run_synthesize(synth_request)

    request_path = _write_request(
        tmp_path / "pnr_request.json",
        _base_request(
            netlist=_synth_netlist_path(synth_request, "gcd", synth_report["run_id"]),
            pdk={"cell_library": _SG13G2_CELL_LIBRARY},
            floorplan={
                "method": "utilization",
                "utilization_pct": 38,
                "aspect_ratio": 1.0,
                "core_margin_um": 4.0,
                "site": "CoreSite",
            },
            io={
                "layer_h": "Metal3",
                "layer_v": "Metal2",
                "pin_constraints": _SG13G2_TILE_PIN_CONSTRAINTS,
            },
            constraints={"clock_port": "clk", "clock_period_ns": 10.0},
            power={"straps": _sg13g2_abutment_straps(extend)},
        ),
    )

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["route_drc_violation_count"] == 0
    assert report["antenna_violation_count"] == 0
    signal_pins = [pin for pin in report["pins"] if pin["name"] not in ("VDD", "VSS")]
    assert len(signal_pins) == 52
    assert {pin["edge"] for pin in signal_pins} == {"west", "south"}

    die, spans = _def_stripe_spans(report["def_path"])
    for net in ("VDD", "VSS"):
        horizontal = spans[net]["TopMetal2"]
        vertical = spans[net]["TopMetal1"]
        assert len(horizontal) == 2
        assert len(vertical) == 2
        for x1, _y1, x2, _y2 in horizontal:
            x_span = (min(x1, x2), max(x1, x2))
            if extend:
                assert x_span == (die[0], die[2])
            else:
                assert die[0] < x_span[0] and x_span[1] < die[2]
        for _x1, y1, _x2, y2 in vertical:
            y_span = (min(y1, y2), max(y1, y2))
            if extend:
                assert y_span == (die[1], die[3])
            else:
                assert die[1] < y_span[0] and y_span[1] < die[3]


def _run_preset_pdn_integration(
    tmp_path,
    monkeypatch,
    *,
    variant_gate: tuple[str, str],
    cell_library: str,
    preset: str,
    floorplan: dict,
    io: dict,
    clock_period_ns: float,
) -> dict:
    """Shared body of the three `request.power.preset` integration runs
    (issue #2123): synthesize the GCD worked example, then place-and-route
    it through a full detailed route with **no** hand-written PDN geometry
    at all -- only `{"preset": ...}` -- and return the report.

    This is the automated form of this issue's "a preset-driven run reaches
    `power.placed.status == "complete"` with no #2086/#2122 audit warning on
    a real toolchain run (not a stub), for each supported library"
    acceptance criterion. Each caller below makes both assertions (a
    gf180mcu caller expects `[]` too, since #9238 put the table pitch at
    the deck's 15 um reach).
    """
    root, variant = variant_gate
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)

    from klayout_tools.synthesize import run_synthesize

    rtl_path = tmp_path / "gcd.v"
    rtl_path.write_text(_GCD_RTL, encoding="utf-8")
    synth_request = _write_request(
        tmp_path / "synth_request.json",
        {
            "engine": "yosys",
            "sources": ["gcd.v"],
            "hdl_toplevel": "gcd",
            "pdk": {"cell_library": cell_library},
        },
    )
    synth_report = run_synthesize(synth_request)

    request_path = _write_request(
        tmp_path / "pnr_request.json",
        _base_request(
            netlist=_synth_netlist_path(synth_request, "gcd", synth_report["run_id"]),
            pdk={"cell_library": cell_library},
            floorplan=floorplan,
            io=io,
            constraints={"clock_port": "clk", "clock_period_ns": clock_period_ns},
            # The entire point: no `straps`/`connects` transcribed by hand.
            power={"preset": preset},
        ),
    )

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["power"]["preset"] == preset
    assert report["power"]["pdn"] is True
    # The resolved recipe is echoed, not hidden behind the preset name.
    assert [strap["layer"] for strap in report["power"]["straps"]] == [
        strap["layer"] for strap in _EXPECTED_PRESET_STRAPS[preset]
    ]
    assert len(report["power"]["connects"]) == len(_EXPECTED_PRESET_STRAPS[preset]) - 1
    return report


@pytest.mark.skipif(
    not HAVE_OPENROAD, reason="openroad is not installed on this machine"
)
@pytest.mark.skipif(
    _REAL_SKY130_PNR_VARIANT is None,
    reason="no real sky130_fd_sc_hd LEF/liberty/GDS set resolves via list_pdks()",
)
def test_integration_real_openroad_preset_pdn_sky130hd(tmp_path, monkeypatch):
    """`"power": {"preset": "sky130hd"}` end to end against a real
    `openroad` + a real sky130 install (issue #2123)."""
    report = _run_preset_pdn_integration(
        tmp_path,
        monkeypatch,
        variant_gate=_REAL_SKY130_PNR_VARIANT,
        cell_library="sky130_fd_sc_hd",
        preset="sky130hd",
        floorplan={
            "method": "utilization",
            "utilization_pct": 38,
            "aspect_ratio": 1.0,
            "core_margin_um": 2.0,
            "site": "unithd",
        },
        io={"layer_h": "met3", "layer_v": "met2"},
        clock_period_ns=1.1,
    )
    assert report["power"]["placed"]["status"] == "complete"
    assert report["power"]["placed"]["missing"] == []
    assert report["warnings"] == []


@pytest.mark.skipif(
    not HAVE_OPENROAD, reason="openroad is not installed on this machine"
)
@pytest.mark.skipif(
    _REAL_GF180MCU_PNR_VARIANT is None,
    reason=(
        "no real gf180mcu_fd_sc_mcu9t5v0 LEF/liberty/GDS set on a 5LM "
        "variant (tech LEF declaring Metal2-Metal5) resolves via list_pdks()"
    ),
)
def test_integration_real_openroad_preset_pdn_gf180mcu_9t(tmp_path, monkeypatch):
    """`"power": {"preset": "gf180mcu_9t_6M"}` end to end against a real
    `openroad` + a real 5LM gf180mcu install (issue #2123). Floorplan/IO
    values mirror the gf180mcu worked example above."""
    report = _run_preset_pdn_integration(
        tmp_path,
        monkeypatch,
        variant_gate=_REAL_GF180MCU_PNR_VARIANT,
        cell_library=_GF180MCU_CELL_LIBRARY,
        preset="gf180mcu_9t_6M",
        floorplan={
            "method": "utilization",
            "utilization_pct": 38,
            "aspect_ratio": 1.0,
            "core_margin_um": 2.0,
            "site": "GF018hv5v_green_sc9",
        },
        io={"layer_h": "Metal3", "layer_v": "Metal4"},
        clock_period_ns=10.0,
    )
    assert report["power"]["placed"]["status"] == "complete"
    assert report["power"]["placed"]["missing"] == []
    assert report["warnings"] == []


@pytest.mark.skipif(
    not HAVE_OPENROAD, reason="openroad is not installed on this machine"
)
@pytest.mark.skipif(
    _REAL_GF180MCU_7T_PNR_VARIANT is None,
    reason=(
        "no real gf180mcu_fd_sc_mcu7t5v0 LEF/liberty/GDS set on a 5LM "
        "variant (tech LEF declaring Metal2-Metal5) resolves via list_pdks()"
    ),
)
def test_integration_real_openroad_preset_pdn_gf180mcu_7t(tmp_path, monkeypatch):
    """`"power": {"preset": "gf180mcu_7t_6M"}` end to end against a real
    `openroad` + a real 5LM gf180mcu install (issue #2123).

    The site name is this library's own, taken from the installed
    `libs.ref/gf180mcu_fd_sc_mcu7t5v0/lef/gf180mcu_fd_sc_mcu7t5v0.lef`
    (`SITE GF018hv5v_mcu_sc7`) rather than derived by analogy from the
    9-track sibling's `GF018hv5v_green_sc9` -- the two libraries do not
    share a naming stem, and guessing `GF018hv5v_green_sc7` fails live with
    `[ERROR IFP-0018] Unable to find site` (observed while writing this
    test)."""
    report = _run_preset_pdn_integration(
        tmp_path,
        monkeypatch,
        variant_gate=_REAL_GF180MCU_7T_PNR_VARIANT,
        cell_library=_GF180MCU_7T_CELL_LIBRARY,
        preset="gf180mcu_7t_6M",
        floorplan={
            "method": "utilization",
            "utilization_pct": 38,
            "aspect_ratio": 1.0,
            "core_margin_um": 2.0,
            "site": "GF018hv5v_mcu_sc7",
        },
        io={"layer_h": "Metal3", "layer_v": "Metal4"},
        clock_period_ns=10.0,
    )
    assert report["power"]["placed"]["status"] == "complete"
    assert report["power"]["placed"]["missing"] == []
    assert report["warnings"] == []


@pytest.mark.skipif(
    not HAVE_OPENROAD, reason="openroad is not installed on this machine"
)
@pytest.mark.skipif(
    _REAL_SG13G2_PNR_VARIANT is None,
    reason=(
        "no real sg13g2_stdcell LEF/liberty/GDS set resolves via "
        "_find_real_ihp_pnr_variant()"
    ),
)
def test_integration_real_openroad_preset_pdn_sg13g2(tmp_path, monkeypatch):
    """`"power": {"preset": "sg13g2"}` end to end against a real `openroad`
    + a real IHP-Open-PDK install (issue #2447).

    The same guarantee the three siblings above make, for the fourth
    supported library -- and the specific claim this issue turns on: the
    preset table's own copy of IHP's LibreLane PDN geometry drives a real
    run to a complete, warning-free PDN, so an IHP caller never has to
    hand-transcribe it. `test_integration_real_openroad_power_pdn_sg13g2`
    above is the explicit-`straps` counterpart of this run (issue #2441);
    the two now read their geometry from the same table, so a drift between
    them is impossible rather than merely unlikely.

    Every non-`power` setting reproduces that run's own request verbatim,
    including `core_margin_um: 4.0` and the `"CoreSite"` site name -- IHP's
    own LibreLane `PLACE_SITE`, which is not derivable by analogy from the
    sky130/gf180mcu site names.
    """
    report = _run_preset_pdn_integration(
        tmp_path,
        monkeypatch,
        variant_gate=_REAL_SG13G2_PNR_VARIANT,
        cell_library=_SG13G2_CELL_LIBRARY,
        preset="sg13g2",
        floorplan={
            "method": "utilization",
            "utilization_pct": 38,
            "aspect_ratio": 1.0,
            "core_margin_um": 4.0,
            "site": "CoreSite",
        },
        io={"layer_h": "Metal3", "layer_v": "Metal2"},
        clock_period_ns=10.0,
    )
    assert report["power"]["placed"]["status"] == "complete"
    assert report["power"]["placed"]["missing"] == []
    assert report["warnings"] == []
    # This library places no tapcells/endcaps at all (issue #2441), so
    # "complete" here means exactly that the checks which *can* apply
    # passed -- not that the two inapplicable ones were quietly skipped
    # into a pass.
    assert report["power"]["placed"]["tapcells"] == 0
    assert report["power"]["placed"]["endcaps"] == 0
    assert report["power"]["placed"]["fillers"] > 0


@pytest.mark.skipif(
    not HAVE_OPENROAD, reason="openroad is not installed on this machine"
)
@pytest.mark.skipif(
    _REAL_SKY130_PNR_VARIANT is None,
    reason="no real sky130_fd_sc_hd LEF/liberty/GDS set resolves via list_pdks()",
)
def test_integration_real_openroad_def_pins_extract_lvs_pipeline(tmp_path, monkeypatch):
    """The end-to-end `klt place-and-route` -> `klt extract --def-pins` ->
    `klt lvs` pipeline (issue #1390's own acceptance criterion), against a
    real `openroad` binary and a real, host-resolved sky130 PDK install.

    Feeds OpenROAD a pre-synthesized structural netlist directly
    (`tests/corpus/statime/gcd_netlist.v`, already mapped to real
    `sky130_fd_sc_hd` cells) rather than going through `klt synthesize`'s own
    Yosys step -- issue #1390's own gap is in the DEF->GDS-merged layout's
    pin promotion, independent of how the gate-level netlist reaching `klt
    place-and-route` was produced (and this sandbox's own `yosys` happens to
    be a WASI-sandboxed build that cannot read a script path under
    `/tmp` -- a pre-existing, unrelated environment limitation this test
    sidesteps rather than depends on).

    Confirms `def_pins` -- derived automatically from the routed DEF's own
    `PINS` section via `place_and_route.def_pin_names`, *never* a
    hand-derived `--pins` list -- both (a) restricts the promoted pin set to
    the design's real 52-port interface on this real, densely-routed macro
    (unlike the unrestricted default, which -- measured live against this
    same fixture while implementing this test -- promotes several hundred
    spurious, collided/comma-joined pins from internal DEF `NETS`
    connection points) and (b) still reaches a clean `klt lvs` `match`
    verdict, mirroring `tests/test_lvs.py`'s own
    `test_pnr_gcd_fixture_self_compare_matches_cleanly`'s self-compare
    convention for a macro-scale corpus fixture.
    """
    root, variant = _REAL_SKY130_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)

    netlist_src = Path(__file__).parent / "corpus" / "statime" / "gcd_netlist.v"
    netlist_path = tmp_path / "gcd_synth.v"
    netlist_path.write_text(netlist_src.read_text(encoding="utf-8"), encoding="utf-8")

    request_path = _write_request(
        tmp_path / "pnr_request.json",
        _base_request(netlist=str(netlist_path)),
    )
    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    def_path = report["def_path"]
    gds_path = report["gds_path"]
    assert def_path is not None and os.path.isfile(def_path)
    assert gds_path is not None and os.path.isfile(gds_path)

    def_pins = place_and_route.def_pin_names(def_path)
    assert def_pins is not None
    # `gcd`'s real interface: clk, rst_n, start, done, plus 3 16-bit buses
    # (a_in/b_in/result).
    assert len(def_pins) == 52

    # The unrestricted default confirms the collision problem this issue
    # fixes is real on this fixture: a majority of promoted pins carry a
    # `|`-joined name (KLayout's own comma-join, rewritten to `|` for the
    # JSON report/written netlist by `spice_safe_net_name`).
    default_report = extract_module.run_extract(
        gds_path, "sky130", output=str(tmp_path / "gcd_default.spice")
    )
    default_pins = {n["name"] for n in default_report["nets"] if n["pin"]}
    collided_default = {name for name in default_pins if "|" in name}
    assert len(collided_default) > 100

    restricted_path = tmp_path / "gcd_def_pins.spice"
    restricted_report = extract_module.run_extract(
        gds_path, "sky130", output=str(restricted_path), def_pins=def_pins
    )
    restricted_pins = {n["name"] for n in restricted_report["nets"] if n["pin"]}

    # Every declared DEF port resolved to a real promoted net -- nothing
    # silently missing.
    assert not any(
        "matched no promoted net's label set" in w
        for w in restricted_report["warnings"]
    )
    # Every promoted pin's own label set actually contains a real declared
    # DEF port name -- no leftover, purely-internal DEF `NETS` collision
    # slipped through.
    for name in restricted_pins:
        assert set(name.split("|")) & def_pins, name

    from klayout_tools.lvs import run_lvs

    lvs_request_path = _write_request(
        tmp_path / "lvs_request.json",
        {
            "layout": {
                "netlist": str(restricted_path),
                "top": restricted_report["top"],
            },
            "reference": {
                "netlist": str(restricted_path),
                "top": restricted_report["top"],
            },
        },
    )
    lvs_report = run_lvs(lvs_request_path)

    assert lvs_report["status"] == "match"


@pytest.mark.skipif(
    not HAVE_OPENROAD, reason="openroad is not installed on this machine"
)
@pytest.mark.skipif(
    _REAL_SKY130_PNR_VARIANT is None,
    reason="no real sky130_fd_sc_hd LEF/liberty/GDS set resolves via list_pdks()",
)
def test_integration_real_openroad_clockless_netlist_cts_does_not_segfault(
    tmp_path, monkeypatch
):
    """Issue #1506: a purely combinational netlist -- no `dfrtp`/`dfxtp`/etc.
    instances at all -- that still has to declare *some*
    `constraints.clock_port`/`clock_period_ns` to reach `target_stage:
    "route"` (this command's own schema requires both, unconditionally, past
    `"floorplan"`) used to crash the `"cts"` stage's real `openroad`
    subprocess with a native segfault (`exit 139`) the moment
    `clock_port` named a real net -- any real net, since this design has no
    sequential element to attach a clock to at all -- rather than the
    misspelled/nonexistent-net workaround this issue's own repro found.

    Confirmed live against this exact reproduction, `openroad
    26Q3-1510-g6cb3f2b704` + this repo's own pinned volare `sky130A` install
    (`open_pdks c6d73a35f524070e85faff4a6a9eef49553ebc2b`, matching the
    issue's own "Environment" section): the real `clock_tree_synthesis`
    call segfaults with a stack trace bottoming out in
    `cts::TritonCTS::separateMacroRegSinks` when built without this fix, and
    exits cleanly (a real `openroad` process, `exit 0`, `RuntimeError`-free)
    with it -- see `_stage_script_lines`'s own `"cts"` branch for the
    `all_registers -clock [get_clocks ...]` guard this test exercises.

    TDD: this test was run against the pre-fix `_stage_script_lines` (no
    zero-fanout guard) first, live-reproducing the reported `exit 139` and
    its `TritonCTS::separateMacroRegSinks` stack trace byte-for-byte, before
    the guard was added.
    """
    root, variant = _REAL_SKY130_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)

    # A hand-written, already-mapped structural netlist -- no sequential
    # element anywhere (mirrors the def_pins/LVS test above's precedent of
    # feeding OpenROAD a pre-mapped netlist directly, bypassing `klt
    # synthesize`/Yosys entirely). `a0` (an ordinary combinational input
    # pin) is reused below as the placeholder clock -- exactly the repro
    # this issue describes: "an ordinary combinational input pin, reused as
    # a placeholder clock purely to satisfy the schema's required-field
    # check".
    netlist_path = tmp_path / "comb_bank.v"
    netlist_path.write_text(
        "module comb_bank (input a0, input a1, input a2, input a3,\n"
        "                   output y0, output y1, output y2, output y3);\n"
        "  sky130_fd_sc_hd__inv_1 u0 (.A(a0), .Y(y0));\n"
        "  sky130_fd_sc_hd__inv_1 u1 (.A(a1), .Y(y1));\n"
        "  sky130_fd_sc_hd__inv_1 u2 (.A(a2), .Y(y2));\n"
        "  sky130_fd_sc_hd__inv_1 u3 (.A(a3), .Y(y3));\n"
        "endmodule\n",
        encoding="utf-8",
    )

    request_path = _write_request(
        tmp_path / "pnr_request.json",
        _base_request(
            netlist=str(netlist_path),
            hdl_toplevel="comb_bank",
            constraints={"clock_port": "a0", "clock_period_ns": 1000.0},
        ),
    )

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["def_path"] is not None
    assert os.path.isfile(report["def_path"])
    assert report["gds_path"] is not None
    assert os.path.isfile(report["gds_path"])


# Sanity: `subprocess` really is the module this file's stubs patch (guards
# against a future refactor silently making the stubs a no-op).
def test_place_and_route_uses_stdlib_subprocess():
    assert place_and_route.subprocess is subprocess


# --------------------------------------------------------------------------- #
# `klt place-and-route --check` / `--rerun` (issue #2224)
# --------------------------------------------------------------------------- #


def _write_report(path: Path, report: dict) -> str:
    path.write_text(json.dumps(report), encoding="utf-8")
    return str(path)


def _committed_pnr_report(tmp_path, monkeypatch, **stub_kwargs) -> tuple[str, str]:
    """A stubbed full-route run, its response committed to disk -- returns
    `(request_path, report_path)`."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch, **stub_kwargs)
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(request_path)
    return request_path, _write_report(tmp_path / "gcd.pnr.json", report)


def test_check_place_and_route_report_clean_pass(tmp_path, monkeypatch):
    """Cheap mode: an unmutated netlist/liberty re-hashes to the values the
    committed report recorded -- `status: "match"`, and no OpenROAD
    invocation at all."""
    request_path, report_path = _committed_pnr_report(tmp_path, monkeypatch)

    patch_openroad_run(
        monkeypatch, lambda *a, **k: pytest.fail("--check must not invoke OpenROAD")
    )
    result = place_and_route.check_place_and_route_report(report_path, request_path)

    assert result["schema_version"] == 1
    assert result["mode"] == "check"
    assert result["status"] == "match"
    assert len(result["checks"]) == 2
    assert all(check["match"] for check in result["checks"])


def test_check_place_and_route_report_detects_moved_netlist_hash(tmp_path, monkeypatch):
    request_path, report_path = _committed_pnr_report(tmp_path, monkeypatch)

    _write(tmp_path / "gcd_synth.v", "// a different mapped netlist\n")
    result = place_and_route.check_place_and_route_report(report_path, request_path)

    assert result["status"] == "drifted"
    by_field = {check["field"]: check for check in result["checks"]}
    assert by_field["provenance.input.content_hash"]["match"] is False
    assert by_field["provenance.deck.content_hash"]["match"] is True


def test_check_place_and_route_report_doctored_record_is_never_a_false_pass(
    tmp_path, monkeypatch
):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(request_path)
    report["provenance"]["input"]["content_hash"] = "sha256:" + "0" * 64
    report_path = _write_report(tmp_path / "doctored.pnr.json", report)

    result = place_and_route.check_place_and_route_report(report_path, request_path)

    assert result["status"] == "drifted"


def test_check_place_and_route_report_missing_hash_is_never_a_false_pass(
    tmp_path, monkeypatch
):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(request_path)
    report["provenance"]["input"] = None
    report_path = _write_report(tmp_path / "old.pnr.json", report)

    result = place_and_route.check_place_and_route_report(report_path, request_path)

    assert result["status"] == "drifted"
    by_field = {check["field"]: check for check in result["checks"]}
    assert by_field["provenance.input.content_hash"]["expected"] is None


def test_check_place_and_route_report_missing_file_raises(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    with pytest.raises(PlaceAndRouteError, match="not found"):
        place_and_route.check_place_and_route_report(
            str(tmp_path / "nope.pnr.json"), request_path
        )


def test_check_place_and_route_report_malformed_json_raises(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    report_path = _write(tmp_path / "bad.pnr.json", "not json")
    with pytest.raises(PlaceAndRouteError, match="not valid JSON"):
        place_and_route.check_place_and_route_report(report_path, request_path)


def test_rerun_place_and_route_report_clean_pass(tmp_path, monkeypatch):
    """Full mode: re-running unchanged inputs matches, even though every
    `engine_logs[].invocation_id` is a fresh uuid (dropped from the diff by
    `RERUN_BOOKKEEPING_KEYS`)."""
    request_path, report_path = _committed_pnr_report(tmp_path, monkeypatch)
    committed = json.loads(Path(report_path).read_text())

    result = place_and_route.rerun_place_and_route_report(report_path, request_path)

    assert result["mode"] == "rerun"
    assert result["status"] == "match"
    assert result["drift"] == []
    assert (
        result["fresh"]["engine_logs"][0]["invocation_id"]
        != committed["engine_logs"][0]["invocation_id"]
    )


def test_rerun_place_and_route_report_detects_a_changed_result(tmp_path, monkeypatch):
    """A re-run whose timing outcome moved drifts, naming
    `setup_violation_count` among the drifted fields."""
    request_path, report_path = _committed_pnr_report(
        tmp_path, monkeypatch, setup_violations={"route": 1}
    )

    _stub_openroad_success(monkeypatch, setup_violations={"route": 4})
    _stub_merge_def_to_gds(monkeypatch)
    result = place_and_route.rerun_place_and_route_report(report_path, request_path)

    assert result["status"] == "drifted"
    assert "setup_violation_count" in {entry["field"] for entry in result["drift"]}


def test_rerun_place_and_route_report_ignores_an_engine_upgrade(tmp_path, monkeypatch):
    """An OpenROAD upgrade that leaves the result untouched is tool churn,
    not evidence drift -- `engine_version` is in `VOLATILE_FLOW_PATHS`."""
    request_path, report_path = _committed_pnr_report(
        tmp_path, monkeypatch, version="26Q3-771-gdeadbeef"
    )

    _stub_openroad_success(monkeypatch, version="27Q1-001-gfeedface")
    _stub_merge_def_to_gds(monkeypatch)
    result = place_and_route.rerun_place_and_route_report(report_path, request_path)

    assert result["status"] == "match"
    assert result["fresh"]["engine_version"] == "27Q1-001-gfeedface"


def test_rerun_place_and_route_report_detects_a_doctored_record(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    committed = run_place_and_route(request_path)
    committed["wirelength_um"] = 1
    report_path = _write_report(tmp_path / "doctored.pnr.json", committed)

    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    result = place_and_route.rerun_place_and_route_report(report_path, request_path)

    assert result["status"] == "drifted"
    assert "wirelength_um" in {entry["field"] for entry in result["drift"]}


def test_cli_place_and_route_check_exits_zero_on_match(tmp_path, monkeypatch, capsys):
    request_path, report_path = _committed_pnr_report(tmp_path, monkeypatch)
    capsys.readouterr()

    assert (
        main(
            [
                "place-and-route",
                request_path,
                "--check",
                report_path,
                "--format",
                "json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "match"


def test_cli_place_and_route_check_exits_three_on_drift(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(request_path)
    report["provenance"]["deck"]["content_hash"] = "sha256:" + "1" * 64
    report_path = _write_report(tmp_path / "gcd.pnr.json", report)
    capsys.readouterr()

    assert (
        main(
            [
                "place-and-route",
                request_path,
                "--check",
                report_path,
                "--format",
                "json",
            ]
        )
        == 3
    )
    assert json.loads(capsys.readouterr().out)["status"] == "drifted"


def test_cli_place_and_route_rerun_without_check_is_a_clean_error(
    tmp_path, monkeypatch, capsys
):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    assert main(["place-and-route", request_path, "--rerun", "--format", "json"]) == 1
    err = json.loads(capsys.readouterr().err)
    assert "requires --check" in err["error"]["message"]


def test_cli_place_and_route_check_text_output(tmp_path, monkeypatch, capsys):
    request_path, report_path = _committed_pnr_report(tmp_path, monkeypatch)
    capsys.readouterr()

    assert main(["place-and-route", request_path, "--check", report_path]) == 0
    out = capsys.readouterr().out
    assert "status: match" in out
    assert "[OK] provenance.deck.content_hash" in out


def test_envelope_lint_finds_the_plain_string_path_fields(tmp_path, monkeypatch):
    """The other half of issue #2224, against a real envelope.

    `def_path`/`gds_path`/`verilog_path` are the *plain-string* path fields
    `docs/json-contract.md`'s "Path fields: envelope vs. plain string" table documents
    for this verb -- absolute, with no `{path, scope}` envelope to make them
    committable. Retyping them is explicitly out of scope here (it is a
    breaking change to each field); what this pins is that
    `klt env-provenance lint-envelope` *sees* them, so a repo committing this
    response as evidence gets told before a cross-checkout byte comparison
    fails on it.
    """
    from klayout_tools import env_provenance

    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(request_path)

    flagged = {
        finding["field"] for finding in env_provenance.find_absolute_path_fields(report)
    }
    assert {"def_path", "gds_path", "verilog_path"} <= flagged


# --- Issue #2378: set_dont_use parity with `klt synthesize` -----------------


def _dont_use_stage_lines(cell_library, stage):
    return place_and_route._stage_script_lines(
        stage=stage,
        checkpoint_in="/tmp/in.odb",
        checkpoint_out="/tmp/out.odb",
        tech_lef="t.lef",
        cell_lef="c.lef",
        liberty_path="c.lib",
        netlist_path="n.v",
        hdl_toplevel="top",
        floorplan={},
        io_spec={"layer_h": "met3", "layer_v": "met2"},
        macros=[],
        power=None,
        clock_port="clk",
        clock_period_ns=10.0,
        max_transition_ns=None,
        max_capacitance_pf=None,
        max_fanout=None,
        input_delay_ns=None,
        output_delay_ns=None,
        cell_library=cell_library,
        seed=1,
        output_dir="/tmp",
        route_critical_nets_percentage=0,
        max_antenna_repair_iterations=0,
    )


def test_dont_use_emitted_before_placement_cts_and_hold_repair():
    expected = [
        "set_dont_use {sky130_fd_sc_hd__lpflow_*}",
        "set_dont_use {sky130_fd_sc_hd__probe*}",
    ]
    for stage, first_resizer in (
        ("place", "global_placement"),
        ("cts", "clock_tree_synthesis"),
        ("route", None),
    ):
        lines = _dont_use_stage_lines("sky130_fd_sc_hd", stage)
        assert [ln for ln in lines if ln.startswith("set_dont_use")] == expected
        idx = lines.index(expected[-1])
        assert lines.index("read_liberty c.lib") < lines.index(expected[0])
        for i, ln in enumerate(lines):
            if ln.startswith(("global_placement", "repair_", "clock_tree_synthesis")):
                assert idx < i, (stage, ln)
        if first_resizer:
            assert any(ln.startswith(first_resizer) for ln in lines)
        if stage == "cts":
            assert idx < lines.index("repair_timing -hold")


def test_dont_use_matches_shared_synthesis_table():
    from klayout_tools.synthesize import _ABC_DONT_USE_GLOBS

    for lib, globs in _ABC_DONT_USE_GLOBS.items():
        got = [
            ln
            for ln in _dont_use_stage_lines(lib, "place")
            if ln.startswith("set_dont_use")
        ]
        assert got == [f"set_dont_use {{{g}}}" for g in globs]


def test_dont_use_absent_for_library_without_entry():
    assert place_and_route._dont_use_lines("gf180mcu_fd_sc_mcu7t5v0") == []
    lines = _dont_use_stage_lines("gf180mcu_fd_sc_mcu7t5v0", "place")
    assert not any("set_dont_use" in ln for ln in lines)


# --------------------------------------------------------------------------- #
# `request.macros[].halo` / `.lib` -- issue #2635
# --------------------------------------------------------------------------- #


def _write_macro_lef_with_power_pins(
    path: Path, macro_name: str = "sram_8x8", *, pg_layer: str = "met1"
) -> None:
    """A macro LEF with real `USE POWER`/`USE GROUND` pins that carry
    `PORT` geometry -- what `define_pdn_grid -macro`/`add_pdn_connect`
    needs, since pdngen rejects a macro grid that produces no shapes or
    vias at all (`PDN-0232`/`PDN-0233`, live-verified)."""
    path.write_text(
        "VERSION 5.7 ;\n"
        f"MACRO {macro_name}\n"
        "  CLASS BLOCK ;\n"
        "  SIZE 20.0 BY 10.0 ;\n"
        "  PIN VPWR\n"
        "    DIRECTION INOUT ;\n"
        "    USE POWER ;\n"
        "    PORT\n"
        f"      LAYER {pg_layer} ;\n"
        "        RECT 1.0 1.0 2.0 9.0 ;\n"
        "    END\n"
        "  END VPWR\n"
        "  PIN VGND\n"
        "    DIRECTION INOUT ;\n"
        "    USE GROUND ;\n"
        "    PORT\n"
        f"      LAYER {pg_layer} ;\n"
        "        RECT 3.0 1.0 4.0 9.0 ;\n"
        "    END\n"
        "  END VGND\n"
        f"END {macro_name}\n"
        "END LIBRARY\n",
        encoding="utf-8",
    )


def _write_macro_lib(path: Path, cell: str = "analog_block") -> None:
    path.write_text(
        f"library ({cell}) {{\n  cell ({cell}) {{\n    area : 25.0 ;\n  }}\n}}\n",
        encoding="utf-8",
    )


# -- `halo` validation ------------------------------------------------------ #


def test_macro_halo_absent_validates_to_none(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    macros = place_and_route._validate_macros(
        [{"instance": "u1", "lef": "m.lef", "x_um": 1, "y_um": 2}], str(tmp_path)
    )
    assert macros[0]["halo"] is None


def test_macro_halo_scalar_applies_to_all_four_sides(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    macros = place_and_route._validate_macros(
        [{"instance": "u1", "lef": "m.lef", "x_um": 1, "y_um": 2, "halo": 2.5}],
        str(tmp_path),
    )
    assert macros[0]["halo"] == {
        "left": 2.5,
        "bottom": 2.5,
        "right": 2.5,
        "top": 2.5,
    }


def test_macro_halo_object_defaults_unnamed_sides_to_zero(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    macros = place_and_route._validate_macros(
        [
            {
                "instance": "u1",
                "lef": "m.lef",
                "x_um": 1,
                "y_um": 2,
                "halo": {"left": 3, "top": 1.5},
            }
        ],
        str(tmp_path),
    )
    assert macros[0]["halo"] == {
        "left": 3.0,
        "bottom": 0.0,
        "right": 0.0,
        "top": 1.5,
    }


def test_macro_halo_rejects_a_negative_scalar(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    with pytest.raises(PlaceAndRouteError, match="halo must not be negative"):
        place_and_route._validate_macros(
            [{"instance": "u1", "lef": "m.lef", "x_um": 1, "y_um": 2, "halo": -1}],
            str(tmp_path),
        )


def test_macro_halo_rejects_a_negative_side(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    with pytest.raises(PlaceAndRouteError, match=r"halo\.right must not be negative"):
        place_and_route._validate_macros(
            [
                {
                    "instance": "u1",
                    "lef": "m.lef",
                    "x_um": 1,
                    "y_um": 2,
                    "halo": {"right": -0.5},
                }
            ],
            str(tmp_path),
        )


def test_macro_halo_rejects_an_unknown_side(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    with pytest.raises(PlaceAndRouteError, match="unknown side\\(s\\) sideways"):
        place_and_route._validate_macros(
            [
                {
                    "instance": "u1",
                    "lef": "m.lef",
                    "x_um": 1,
                    "y_um": 2,
                    "halo": {"sideways": 1},
                }
            ],
            str(tmp_path),
        )


def test_macro_halo_rejects_an_empty_object(tmp_path):
    """A caller who wrote `"halo": {}` meant something; guessing which is
    worse than asking."""
    _write_macro_lef(tmp_path / "m.lef")
    with pytest.raises(PlaceAndRouteError, match="halo must name at least one of"):
        place_and_route._validate_macros(
            [{"instance": "u1", "lef": "m.lef", "x_um": 1, "y_um": 2, "halo": {}}],
            str(tmp_path),
        )


def test_macro_halo_rejects_a_string(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    with pytest.raises(PlaceAndRouteError, match="halo must be a number"):
        place_and_route._validate_macros(
            [{"instance": "u1", "lef": "m.lef", "x_um": 1, "y_um": 2, "halo": "2um"}],
            str(tmp_path),
        )


# -- `lib` validation ------------------------------------------------------- #


def test_macro_lib_is_accepted_as_a_per_corner_map(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    _write_macro_lib(tmp_path / "m_tt.lib")
    macros = place_and_route._validate_macros(
        [
            {
                "instance": "u1",
                "lef": "m.lef",
                "x_um": 1,
                "y_um": 2,
                "lib": {"tt_025C_1v80": "m_tt.lib"},
            }
        ],
        str(tmp_path),
    )
    assert macros[0]["lib"] == {"tt_025C_1v80": str(tmp_path / "m_tt.lib")}


def test_macro_liberty_alias_is_accepted(tmp_path):
    """Issue #2635 AC4 names this field `liberty`; AC1 names the identical
    field `lib` for the other two verbs. Both spellings are accepted
    everywhere, so one declaration round-trips through all three."""
    _write_macro_lef(tmp_path / "m.lef")
    _write_macro_lib(tmp_path / "m_tt.lib")
    macros = place_and_route._validate_macros(
        [
            {
                "instance": "u1",
                "lef": "m.lef",
                "x_um": 1,
                "y_um": 2,
                "liberty": {"tt_025C_1v80": "m_tt.lib"},
            }
        ],
        str(tmp_path),
    )
    assert macros[0]["lib"] == {"tt_025C_1v80": str(tmp_path / "m_tt.lib")}


def test_macro_lib_file_must_exist(tmp_path):
    _write_macro_lef(tmp_path / "m.lef")
    with pytest.raises(PlaceAndRouteError, match=r"lib\['tt_025C_1v80'\] not found"):
        place_and_route._validate_macros(
            [
                {
                    "instance": "u1",
                    "lef": "m.lef",
                    "x_um": 1,
                    "y_um": 2,
                    "lib": {"tt_025C_1v80": "nope.lib"},
                }
            ],
            str(tmp_path),
        )


# -- emission --------------------------------------------------------------- #


def test_stubbed_macro_halo_emits_create_blockage_after_place_macro(
    tmp_path, monkeypatch
):
    """Issue #2635 AC4: the halo is honored during floorplan as a hard
    placement blockage over the macro's footprint plus its margin --
    `create_blockage -region {x1 y1 x2 y2}`, live-verified against
    OpenROAD 26Q3. `x_um`/`y_um` is the macro's lower-left corner."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        macros=[
            {
                "instance": "u_analog",
                "lef": "analog_block.lef",
                "x_um": 10.0,
                "y_um": 20.0,
                "halo": 2.0,
            }
        ],
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    report = run_place_and_route(request_path)

    assert report["macros"][0]["halo"] == {
        "left": 2.0,
        "bottom": 2.0,
        "right": 2.0,
        "top": 2.0,
    }
    lines = _script_lines(
        os.path.join(
            os.path.dirname(request_path),
            ".klt",
            "place-and-route",
            "pnr_gcd_floorplan.tcl",
        )
    )
    # `_write_macro_lef` declares `SIZE 5.0 BY 5.0`, so the footprint is
    # (10, 20)-(15, 25) and the halo'd blockage is (8, 18)-(17, 27).
    blockage = "create_blockage -region {8.0 18.0 17.0 27.0}"
    assert blockage in lines
    place_macro_index = next(
        i for i, line in enumerate(lines) if line.startswith("place_macro ")
    )
    assert place_macro_index < lines.index(blockage) < lines.index("make_tracks")


def test_stubbed_macro_halo_rotated_orientation_swaps_the_footprint(
    tmp_path, monkeypatch
):
    _write_macro_lef(tmp_path / "analog_block.lef")
    (tmp_path / "wide.lef").write_text(
        "VERSION 5.7 ;\n"
        "MACRO wide_block\n"
        "  CLASS BLOCK ;\n"
        "  SIZE 20.0 BY 5.0 ;\n"
        "  PIN A\n    DIRECTION INPUT ;\n    USE SIGNAL ;\n"
        "    PORT\n      LAYER li1 ;\n        RECT 1 1 2 2 ;\n    END\n  END A\n"
        "END wide_block\n"
        "END LIBRARY\n",
        encoding="utf-8",
    )
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        macros=[
            {
                "instance": "u_wide",
                "lef": "wide.lef",
                "x_um": 0.0,
                "y_um": 0.0,
                "orientation": "R90",
                "halo": 1.0,
            }
        ],
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    run_place_and_route(request_path)

    lines = _script_lines(
        os.path.join(
            os.path.dirname(request_path),
            ".klt",
            "place-and-route",
            "pnr_gcd_floorplan.tcl",
        )
    )
    # 20x5 rotated by 90 degrees is 5x20, so the halo'd blockage is
    # (-1, -1)-(6, 21) rather than (-1, -1)-(21, 6).
    assert "create_blockage -region {-1.0 -1.0 6.0 21.0}" in lines


def test_stubbed_no_halo_emits_no_create_blockage(tmp_path, monkeypatch):
    _write_macro_lef(tmp_path / "analog_block.lef")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        macros=[
            {
                "instance": "u_analog",
                "lef": "analog_block.lef",
                "x_um": 10.0,
                "y_um": 20.0,
            }
        ],
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    run_place_and_route(request_path)

    lines = _script_lines(
        os.path.join(
            os.path.dirname(request_path),
            ".klt",
            "place-and-route",
            "pnr_gcd_floorplan.tcl",
        )
    )
    assert not any("create_blockage" in line for line in lines)


def test_stubbed_macro_halo_with_power_emits_a_macro_pdn_grid(tmp_path, monkeypatch):
    """The PDN half of AC4: `define_pdn_grid -macro ... -halo` plus the
    `add_pdn_connect` pdngen requires to produce any shapes at all -- both
    live-verified against OpenROAD 26Q3, emitted after the flat
    standard-cell grid and before `pdngen`."""
    _write_macro_lef_with_power_pins(tmp_path / "sram.lef", pg_layer="met1")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={"preset": "sky130hd", "power_net": "VPWR", "ground_net": "VGND"},
        macros=[
            {
                "instance": "u_sram",
                "lef": "sram.lef",
                "x_um": 10.0,
                "y_um": 20.0,
                "halo": {"left": 2, "bottom": 1.84, "right": 2, "top": 2},
            }
        ],
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    run_place_and_route(request_path)

    lines = _script_lines(
        os.path.join(
            os.path.dirname(request_path),
            ".klt",
            "place-and-route",
            "pnr_gcd_floorplan.tcl",
        )
    )
    grid_line = (
        "define_pdn_grid -macro -name {macro_u_sram} -voltage_domains {CORE} "
        "-instances {u_sram} -halo {2.0 1.84 2.0 2.0} -grid_over_boundary"
    )
    connect_line = "add_pdn_connect -grid {macro_u_sram} -layers {met1 met4}"
    assert grid_line in lines
    assert connect_line in lines
    assert (
        lines.index("add_pdn_connect -grid {grid} -layers {met4 met5}")
        < lines.index(grid_line)
        < lines.index(connect_line)
        < lines.index("pdngen")
    )


def test_stubbed_bracketed_macro_instance_is_escaped_for_pdn_instances(
    tmp_path, monkeypatch
):
    """Issues #4701/#4715: a bracketed instance (single backslash per bracket)
    reaches `place_macro` literally, and `define_pdn_grid -instances` with the
    glob + list escaping (six backslashes before each bracket)."""
    instance = "top/blk/gen\\[0\\].inst"
    _write_macro_lef_with_power_pins(tmp_path / "sram.lef", pg_layer="met1")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={"preset": "sky130hd", "power_net": "VPWR", "ground_net": "VGND"},
        macros=[
            {
                "instance": instance,
                "lef": "sram.lef",
                "x_um": 10.0,
                "y_um": 20.0,
                "halo": {"left": 2, "bottom": 1.84, "right": 2, "top": 2},
            }
        ],
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    run_place_and_route(request_path)

    lines = _script_lines(
        os.path.join(
            os.path.dirname(request_path),
            ".klt",
            "place-and-route",
            "pnr_gcd_floorplan.tcl",
        )
    )
    assert (
        f"place_macro -macro_name {{{instance}}} -location {{10.0 20.0}} "
        "-orientation R0 -exact"
    ) in lines
    pdn_instance = "top/blk/gen\\\\\\\\\\\\[0\\\\\\\\\\\\].inst"
    assert any(f"-instances {{{pdn_instance}}} -halo" in ln for ln in lines)


def test_pdn_instances_arg_escapes_glob_and_list_metacharacters():
    from klayout_tools.place_and_route_script import _pdn_instances_arg

    bs = "\\"
    assert _pdn_instances_arg("u_sram") == "u_sram"
    assert _pdn_instances_arg(f"g{bs}[0{bs}]") == f"g{bs * 6}[0{bs * 6}]"
    assert (
        _pdn_instances_arg(f"a{bs}[0{bs}].b{bs}[1{bs}]")
        == f"a{bs * 6}[0{bs * 6}].b{bs * 6}[1{bs * 6}]"
    )
    assert _pdn_instances_arg("a*b?c") == f"a{bs * 2}*b{bs * 2}?c"
    assert _pdn_instances_arg(f"x{bs}y") == f"x{bs * 4}y"


def test_stubbed_macro_halo_without_power_emits_no_macro_pdn_grid(
    tmp_path, monkeypatch
):
    _write_macro_lef_with_power_pins(tmp_path / "sram.lef")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        macros=[
            {
                "instance": "u_sram",
                "lef": "sram.lef",
                "x_um": 10.0,
                "y_um": 20.0,
                "halo": 2.0,
            }
        ],
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    run_place_and_route(request_path)

    lines = _script_lines(
        os.path.join(
            os.path.dirname(request_path),
            ".klt",
            "place-and-route",
            "pnr_gcd_floorplan.tcl",
        )
    )
    assert not any("define_pdn_grid -macro" in line for line in lines)
    # ...but the placement half of the halo is still honored.
    assert any("create_blockage" in line for line in lines)


def test_macro_halo_with_power_but_no_pg_pins_is_rejected(tmp_path, monkeypatch):
    """A halo a caller asked for and this module quietly skipped would be a
    wrong answer reported as a right one -- so it is a named error."""
    _write_macro_lef(tmp_path / "analog_block.lef")  # signal pins only
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={"preset": "sky130hd", "power_net": "VPWR", "ground_net": "VGND"},
        macros=[
            {
                "instance": "u_analog",
                "lef": "analog_block.lef",
                "x_um": 10.0,
                "y_um": 20.0,
                "halo": 2.0,
            }
        ],
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    with pytest.raises(PlaceAndRouteError, match="no POWER/GROUND pin with PORT"):
        run_place_and_route(request_path)


def test_macro_halo_with_power_on_an_unstrapped_layer_connects_to_next_strap(
    tmp_path, monkeypatch
):
    """Issue #4703: only the *upper* layer of the macro connect needs a core
    strap, so a met3 pin (sky130hd straps met1/met4/met5) joins met4."""
    _write_macro_lef_with_power_pins(tmp_path / "sram.lef", pg_layer="met3")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={"preset": "sky130hd", "power_net": "VPWR", "ground_net": "VGND"},
        macros=[
            {
                "instance": "u_sram",
                "lef": "sram.lef",
                "x_um": 10.0,
                "y_um": 20.0,
                "halo": 2.0,
            }
        ],
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    run_place_and_route(request_path)

    lines = _script_lines(
        os.path.join(
            os.path.dirname(request_path),
            ".klt",
            "place-and-route",
            "pnr_gcd_floorplan.tcl",
        )
    )
    assert "add_pdn_connect -grid {macro_u_sram} -layers {met3 met4}" in lines
    assert not any("met3" in line and "add_pdn_stripe" in line for line in lines)


def test_macro_halo_with_power_above_every_strap_is_rejected(tmp_path, monkeypatch):
    _write_macro_lef_with_power_pins(tmp_path / "sram.lef", pg_layer="met6")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={"preset": "sky130hd", "power_net": "VPWR", "ground_net": "VGND"},
        macros=[
            {
                "instance": "u_sram",
                "lef": "sram.lef",
                "x_um": 10.0,
                "y_um": 20.0,
                "halo": 2.0,
            }
        ],
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    with pytest.raises(
        PlaceAndRouteError, match="strap \\*above\\* the macro's own P/G"
    ):
        run_place_and_route(request_path)


def test_macro_halo_with_power_on_unparseable_layer_is_rejected(tmp_path, monkeypatch):
    _write_macro_lef_with_power_pins(tmp_path / "sram.lef", pg_layer="mettop")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={"preset": "sky130hd", "power_net": "VPWR", "ground_net": "VGND"},
        macros=[
            {
                "instance": "u_sram",
                "lef": "sram.lef",
                "x_um": 10.0,
                "y_um": 20.0,
                "halo": 2.0,
            }
        ],
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    with pytest.raises(
        PlaceAndRouteError, match="strap \\*above\\* the macro's own P/G"
    ):
        run_place_and_route(request_path)


def test_stubbed_macro_lib_is_read_in_every_stage(tmp_path, monkeypatch):
    """`request.macros[].lib` is read right after the standard-cell liberty
    in *every* stage -- a macro whose timing were only loaded in some
    stages would make this verb's own `-metrics`/repair steps see a
    different design than the floorplan did."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    _write_macro_lib(tmp_path / "analog_tt.lib")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        macros=[
            {
                "instance": "u_analog",
                "lef": "analog_block.lef",
                "x_um": 10.0,
                "y_um": 20.0,
                "lib": {"tt_025C_1v80": "analog_tt.lib"},
            }
        ],
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["macros"][0]["lib"]["tt_025C_1v80"].endswith("analog_tt.lib")
    for stage in ("floorplan", "place", "cts", "route"):
        lines = _script_lines(
            os.path.join(
                os.path.dirname(request_path),
                ".klt",
                "place-and-route",
                f"pnr_gcd_{stage}.tcl",
            )
        )
        liberty_lines = [
            i for i, line in enumerate(lines) if line.startswith("read_liberty ")
        ]
        assert len(liberty_lines) == 2
        assert lines[liberty_lines[1]].endswith("analog_tt.lib")
        assert liberty_lines[1] == liberty_lines[0] + 1


def test_macro_lib_with_no_entry_for_the_resolved_corner_is_rejected(
    tmp_path, monkeypatch
):
    _write_macro_lef(tmp_path / "analog_block.lef")
    _write_macro_lib(tmp_path / "analog_ss.lib")
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        macros=[
            {
                "instance": "u_analog",
                "lef": "analog_block.lef",
                "x_um": 10.0,
                "y_um": 20.0,
                "lib": {"ss_100C_1v60": "analog_ss.lib"},
            }
        ],
    )
    with pytest.raises(PlaceAndRouteError) as excinfo:
        run_place_and_route(request_path)
    message = str(excinfo.value)
    assert "analog_block" in message
    assert "tt_025C_1v80" in message


def test_ord_2013_failure_names_request_macros(tmp_path, monkeypatch):
    """A macro in the netlist with no `request.macros` entry at all -- the
    case that still reproduces today -- must produce a clear, named error
    rather than a bare `ORD-2013`."""
    request_path = _setup_success_env(tmp_path, monkeypatch, target_stage="floorplan")

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-771-gdeadbeef \n")
        return fake_completed(
            returncode=1,
            stdout=(
                "[ERROR ORD-2013] instance u_sram LEF master sram_8x8 not found.\n"
            ),
        )

    patch_openroad_run(monkeypatch, fake_run)

    with pytest.raises(PlaceAndRouteError) as excinfo:
        run_place_and_route(request_path)
    message = str(excinfo.value)
    assert "ORD-2013" in message
    assert "request.macros" in message
    assert "sram_8x8" in message


# -- `_macro_pdn_grid_lines` with supplies on several layers ----------------- #


def _pdn_macro(layers):
    return {
        "instance": "u_sram",
        "halo": {"left": 2, "bottom": 2, "right": 2, "top": 2},
        "power_ground_layers": layers,
    }


_PDN_POWER = {
    "straps": [
        {"layer": "met1"},
        {"layer": "met3"},
        {"layer": "met4"},
        {"layer": "met5"},
    ]
}


def test_macro_pdn_connects_every_supply_pin_layer():
    """POWER on met1, GROUND on met3: each layer gets its own
    `add_pdn_connect`, not just the first-declared one."""
    lines = place_and_route._macro_pdn_grid_lines(
        [_pdn_macro(["met1", "met3"])], _PDN_POWER
    )

    connects = [line for line in lines if line.startswith("add_pdn_connect")]
    assert connects == [
        "add_pdn_connect -grid {macro_u_sram} -layers {met1 met3}",
        "add_pdn_connect -grid {macro_u_sram} -layers {met3 met4}",
    ]


def test_macro_pdn_connects_unstrapped_supply_layer_to_next_strap_above():
    """A second supply layer with no matching strap connects to the lowest
    strap above it (issue #4703) rather than being rejected."""
    power = {"straps": [{"layer": "met1"}, {"layer": "met4"}, {"layer": "met5"}]}
    lines = place_and_route._macro_pdn_grid_lines([_pdn_macro(["met1", "met3"])], power)
    assert "add_pdn_connect -grid {macro_u_sram} -layers {met1 met4}" in lines
    assert "add_pdn_connect -grid {macro_u_sram} -layers {met3 met4}" in lines


# --------------------------------------------------------------------------- #
# `request.portable_paths` (issue #3820): opt-in committable response paths
# --------------------------------------------------------------------------- #


def _stub_merge_with_pdk_layer_map(monkeypatch) -> None:
    """`_stub_merge_def_to_gds`, but reporting a layer-map file under the
    installed PDK root (the always-`external` path the real merge returns)."""

    def fake_merge(**kwargs):
        Path(kwargs["out_path"]).write_text("fake gds\n")
        return {
            "output_dbu_um": 0.001,
            "path": os.path.join(
                os.environ["PDK_ROOT"], "sky130A", "libs.tech", "klayout", "m.map"
            ),
            "resolution": "family",
            "def_net_names": {
                "single_pin_markers": 0,
                "unresolved_single_pin_nets": [],
            },
            "min_area_repair": {"status": "skipped", "reason": "stub", "rules": []},
        }

    monkeypatch.setattr(place_and_route, "_merge_def_to_gds", fake_merge)


def test_portable_paths_default_response_keeps_absolute_paths(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_with_pdk_layer_map(monkeypatch)

    report = run_place_and_route(request_path)

    assert os.path.isabs(report["def_path"])
    assert os.path.isabs(report["gds_path"])
    assert os.path.isabs(report["layer_map"]["path"])


def test_portable_paths_true_leaves_no_absolute_host_path(tmp_path, monkeypatch):
    from klayout_tools.env_provenance import find_absolute_path_fields

    # An outside-the-repo run: every artifact is `external`, the PDK layer map
    # is a `$PDK_ROOT/...` string.
    request_path = _setup_success_env(tmp_path, monkeypatch, portable_paths=True)
    _stub_openroad_success(monkeypatch)
    _stub_merge_with_pdk_layer_map(monkeypatch)

    report = run_place_and_route(request_path)

    assert find_absolute_path_fields(report) == []
    assert report["def_path"] == {"path": None, "scope": "external"}
    assert report["gds_path"] == {"path": None, "scope": "external"}
    assert report["verilog_path"] == {"path": None, "scope": "external"}
    assert report["unrouted_def_path"] is None
    assert report["layer_map"]["path"] == "$PDK_ROOT/sky130A/libs.tech/klayout/m.map"
    assert report["power"]["placed"]["def_path"] == {"path": None, "scope": "external"}


def test_portable_paths_repo_internal_outputs_are_repo_relative(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    request_path = _setup_success_env(tmp_path, monkeypatch, portable_paths=True)
    _stub_openroad_success(monkeypatch)
    _stub_merge_with_pdk_layer_map(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["def_path"] == {
        "path": ".klt/place-and-route/gcd.def",
        "scope": "repo",
    }
    assert report["gds_path"]["scope"] == "repo"
    assert all(
        stage["def_path"] is None or stage["def_path"]["scope"] == "repo"
        for stage in report["stages"]
        if "def_path" in stage
    )


def test_portable_paths_pre_route_stage_nulls_stay_null(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, target_stage="place", portable_paths=True
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan", "place"))

    report = run_place_and_route(request_path)

    assert report["def_path"] is None
    assert report["gds_path"] is None
    assert report["verilog_path"] is None
    assert report["unrouted_def_path"] == {"path": None, "scope": "external"}


def test_portable_paths_must_be_boolean(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch, portable_paths="yes")

    with pytest.raises(PlaceAndRouteError, match="portable_paths must be a boolean"):
        run_place_and_route(request_path)


# --------------------------------------------------------------------------- #
# `floorplan.tracks` + negative-OFFSET tech LEF preflight (issue #4088).
# --------------------------------------------------------------------------- #

_TRACKS_FLOORPLAN = {
    "method": "utilization",
    "utilization_pct": 40,
    "site": "asap7sc7p5t",
    "core_margin_um": 2.0,
}
_GOOD_TRACK = {
    "layer": "M2",
    "x_offset_um": 0.0,
    "x_pitch_um": 0.048,
    "y_offset_um": 0.0,
    "y_pitch_um": 0.048,
}


def _tech_lef_with_offset(tmp_path, offset, layer_type="ROUTING"):
    path = tmp_path / "tech.lef"
    path.write_text(
        "VERSION 5.7 ;\n"
        "LAYER M2\n"
        f"  TYPE {layer_type} ;\n"
        "  DIRECTION VERTICAL ;\n"
        "  PITCH 0.048 ;\n"
        f"  OFFSET {offset} ;\n"
        "  WIDTH 0.024 ;\n"
        "END M2\n"
        "END LIBRARY\n"
    )
    return str(path)


def test_negative_offset_tech_lef_without_tracks_is_rejected(tmp_path):
    tech_lef = _tech_lef_with_offset(tmp_path, "-0.27")
    with pytest.raises(PlaceAndRouteError) as exc:
        place_and_route.validate_tech_lef_track_offsets(_TRACKS_FLOORPLAN, tech_lef)
    message = str(exc.value)
    assert "M2" in message and "-0.27" in message
    assert "floorplan.tracks" in message


def test_negative_offset_tech_lef_with_tracks_is_accepted(tmp_path):
    tech_lef = _tech_lef_with_offset(tmp_path, "-0.27")
    floorplan = {**_TRACKS_FLOORPLAN, "tracks": [_GOOD_TRACK]}
    place_and_route.validate_tech_lef_track_offsets(floorplan, tech_lef)


def test_nonnegative_or_nonrouting_offset_does_not_trigger_preflight(tmp_path):
    place_and_route.validate_tech_lef_track_offsets(
        _TRACKS_FLOORPLAN, _tech_lef_with_offset(tmp_path, "0.024")
    )
    place_and_route.validate_tech_lef_track_offsets(
        _TRACKS_FLOORPLAN, _tech_lef_with_offset(tmp_path, "-0.27", "MASTERSLICE")
    )


def test_tracks_emit_explicit_make_tracks_lines():
    from klayout_tools.place_and_route_script import _make_tracks_lines

    assert _make_tracks_lines(_TRACKS_FLOORPLAN) == ["make_tracks"]
    lines = _make_tracks_lines(
        {**_TRACKS_FLOORPLAN, "tracks": [_GOOD_TRACK, {**_GOOD_TRACK, "layer": "M3"}]}
    )
    assert lines == [
        "make_tracks M2 -x_offset 0.0 -x_pitch 0.048 -y_offset 0.0 -y_pitch 0.048",
        "make_tracks M3 -x_offset 0.0 -x_pitch 0.048 -y_offset 0.0 -y_pitch 0.048",
    ]


@pytest.mark.parametrize(
    "tracks",
    [
        "M2",
        [],
        ["M2"],
        [{k: v for k, v in _GOOD_TRACK.items() if k != "x_pitch_um"}],
        [{**_GOOD_TRACK, "layer": ""}],
        [{**_GOOD_TRACK, "x_pitch_um": "0.048"}],
        [{**_GOOD_TRACK, "y_pitch_um": 0}],
        [{**_GOOD_TRACK, "x_offset_um": -0.27}],
        [{**_GOOD_TRACK, "x_pitch_um": float("inf")}],
        [_GOOD_TRACK, _GOOD_TRACK],
    ],
)
def test_malformed_tracks_rejected(tracks):
    with pytest.raises(PlaceAndRouteError, match="floorplan.tracks"):
        place_and_route._validate_floorplan({**_TRACKS_FLOORPLAN, "tracks": tracks})


def test_valid_tracks_pass_floorplan_validation():
    out = place_and_route._validate_floorplan(
        {**_TRACKS_FLOORPLAN, "tracks": [_GOOD_TRACK]}
    )
    assert out["tracks"] == [_GOOD_TRACK]


def test_documented_asap7_tracks_example_validates_and_emits_issue_4493():
    from klayout_tools.place_and_route_script import _make_tracks_lines

    tracks = [
        {
            "layer": layer,
            "x_offset_um": offset,
            "x_pitch_um": pitch,
            "y_offset_um": offset,
            "y_pitch_um": pitch,
        }
        for layer, pitch, offset in (
            ("M4", 0.048, 0.012),
            ("M5", 0.048, 0.012),
            ("M6", 0.064, 0.016),
            ("M7", 0.064, 0.016),
        )
    ]
    floorplan = place_and_route._validate_floorplan(
        {**_TRACKS_FLOORPLAN, "tracks": tracks}
    )
    lines = _make_tracks_lines(floorplan)
    assert len(lines) == 4
    assert "make_tracks M4 -x_offset 0.012 -x_pitch 0.048" in lines[0]
    assert "make_tracks M7 -x_offset 0.016 -x_pitch 0.064" in lines[3]


def test_place_and_route_clock_lines_pin_units_issue_4089():
    lines = place_and_route._clock_lines("clk", 1.0)
    assert [lines[0], lines[-1]] == [
        "set_cmd_units -time ns -capacitance pF",
        "create_clock -name clk -period 1.0 $klt_root",
    ]
    assert place_and_route._clock_lines(None, None) == []


_PPL_0110_STDOUT = (
    "[ERROR PPL-0110] Constraint has 4 pins, but only 2 available slots.\n"
    "[ERROR PPL-0111] 1 constraint(s) does not have available slots.\n"
)


def test_engine_error_message_names_over_subscribed_pin_constraint():
    completed = fake_completed(returncode=1, stdout=_PPL_0110_STDOUT)
    constraints = [
        {"pins": ["a[*]"], "edge": "west", "range_um": [0, 2]},
        {"pins": ["b[*]"], "edge": "east"},
    ]
    ports = [f"a[{i}]" for i in range(4)] + ["b[0]", "b[1]"]

    message = place_and_route._engine_error_message(
        "place", completed, pin_constraints=constraints, top_ports=ports
    )

    assert "openroad 'place' stage failed: [ERROR PPL-0110]" in message
    assert "io.pin_constraints[0] has 4 pins" in message
    assert "only 2 available slots" in message


def test_engine_error_message_quotes_ppl_0110_when_entry_unmappable():
    completed = fake_completed(returncode=1, stdout=_PPL_0110_STDOUT)

    message = place_and_route._engine_error_message("place", completed)

    assert "Constraint has 4 pins, but only 2 available slots" in message
    assert "io.pin_constraints[" not in message


def test_engine_error_message_ppl_0111_alone_is_unchanged():
    completed = fake_completed(
        returncode=1,
        stdout="[ERROR PPL-0111] 2 constraint(s) does not have available slots\n",
    )

    message = place_and_route._engine_error_message("place", completed)

    assert message == (
        "openroad 'place' stage failed: [ERROR PPL-0111] 2 constraint(s) "
        "does not have available slots"
    )
