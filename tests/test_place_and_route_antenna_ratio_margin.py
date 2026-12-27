"""``antenna_repair_ratio_margin``: ``repair_antennas -ratio_margin``
pass-through (issue #11366).

The router decides which nets get a protection cell against the tech LEF's
own antenna model, which credits a net's diffusion ``ANTENNAGATEPLUSDIFF``
times (15 on gf180mcu Metal2-Metal5); the PDK's signoff deck weights the same
diffusion by 2. A net the deck fails can therefore sit under the LEF limit
after the credit, and the default repair pass leaves it alone. The margin
lowers every limit the repair pass judges against, so the pass acts on such
a net; the final ``check_antennas`` is never margined, so
``antenna_violation_count`` keeps its meaning.

Live numbers below are from OpenROAD ``26Q3-1510-g6cb3f2b704`` with
gf180mcuD ``gf180mcu_fd_sc_mcu7t5v0`` (``tt_025C_1v80``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from helpers.lef_rule_skips import GF180MCU_SKIPPED_LEF_RULES, assert_lef_rule_skips
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_antenna import validate_ratio_margin
from test_place_and_route import (
    _REAL_GF180MCU_7T_PNR_VARIANT,
    HAVE_OPENROAD,
    _setup_success_env,
    _stage_script,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_place_and_route_antenna_repair_failure import (
    _GRT_0232,
    _REPAIR_LOG,
    _candidates_block,
    _line_of,
    _run_cli_json,
    _stub_route_failure,
    _trailer,
)
from test_place_and_route_batch import fake  # noqa: F401
from test_place_and_route_batch_single import _single

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_DIODE = "sky130_fd_sc_hd__diode_2"
_BARE = f"repair_antennas {_DIODE}"
_FIELD = "request.antenna_repair_ratio_margin"


def _route(tmp_path, monkeypatch, **overrides) -> tuple[dict, list[str]]:
    """A stubbed run's response and its route-script lines."""
    request_path = _setup_success_env(tmp_path, monkeypatch, **overrides)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(request_path)
    lines = Path(_stage_script(request_path, "route")).read_text().splitlines()
    return report, lines


@pytest.mark.parametrize("margin", [None, 0])
def test_without_a_margin_the_repair_call_is_unchanged(tmp_path, monkeypatch, margin):
    overrides = {} if margin is None else {"antenna_repair_ratio_margin": margin}

    report, lines = _route(tmp_path, monkeypatch, **overrides)

    assert [line for line in lines if line.startswith("repair_antennas")] == [_BARE]
    assert not any("ratio_margin" in line for line in lines)
    assert report["applied"]["antenna_repair_ratio_margin"] == 0


def test_the_margin_reaches_every_repair_pass_but_never_the_final_check(
    tmp_path, monkeypatch
):
    report, lines = _route(
        tmp_path,
        monkeypatch,
        antenna_repair_ratio_margin=90,
        max_antenna_repair_iterations=3,
    )

    margined = f"{_BARE} -ratio_margin 90"
    assert [line for line in lines if line.startswith("repair_antennas")] == [
        margined
    ] * 3
    # Each margined pass is still closed by its own reroute and opens with
    # its own unmargined candidate check; the final check carries no margin.
    assert sum(line.startswith("detailed_route") for line in lines) == 4
    checks = [line for line in lines if line.startswith("check_antennas")]
    assert checks[:3] == ["check_antennas -verbose"] * 3
    assert re.fullmatch(r"check_antennas -report_file \S+", checks[3])
    assert len(checks) == 4
    assert report["applied"]["antenna_repair_ratio_margin"] == 90


@pytest.mark.parametrize(
    "value, message",
    [
        (100, "must be between 0 and 99"),
        (-1, "must be between 0 and 99"),
        (1.5, "must be an integer"),
        ("90", "must be an integer"),
        (True, "must be an integer"),
        ([90], "must be an integer"),
        ({"percent": 90}, "must be an integer"),
    ],
)
def test_an_invalid_margin_is_a_request_error(
    tmp_path, monkeypatch, capsys, value, message
):
    error, _ = _run_cli_json(
        tmp_path, monkeypatch, capsys, antenna_repair_ratio_margin=value
    )

    assert error["message"].startswith(f"{_FIELD} {message}")
    assert error["command"] == "place-and-route"


def test_the_valid_bounds_are_inclusive():
    assert validate_ratio_margin(None) == 0
    assert validate_ratio_margin(0) == 0
    assert validate_ratio_margin(99) == 99


@pytest.mark.parametrize(
    "overrides, cannot",
    [
        ({"max_antenna_repair_iterations": 0}, "max_antenna_repair_iterations is 0"),
        ({"library": {"antenna_diode": None}}, "antenna_diode is null"),
    ],
)
def test_a_margin_no_repair_pass_could_apply_is_refused(
    tmp_path, monkeypatch, capsys, overrides, cannot
):
    error, _ = _run_cli_json(
        tmp_path, monkeypatch, capsys, antenna_repair_ratio_margin=90, **overrides
    )

    assert error["message"].startswith(f"{_FIELD} (90) cannot be applied")
    assert cannot in error["message"]
    assert not (tmp_path / ".klt").exists()


def test_the_same_request_without_a_margin_still_runs(tmp_path, monkeypatch):
    report, lines = _route(tmp_path, monkeypatch, max_antenna_repair_iterations=0)

    assert report["status"] == "ok"
    assert not any(line.startswith("repair_antennas") for line in lines)


def test_a_failing_margined_pass_keeps_the_cell_and_quotes_the_call(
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
    error, request_path = _run_cli_json(
        tmp_path, monkeypatch, capsys, antenna_repair_ratio_margin=90
    )
    script = Path(_stage_script(request_path, "route")).read_text(encoding="utf-8")
    call = f"{_BARE} -ratio_margin 90"

    assert error["antenna_repair"] == {
        "failed_step": "repair_antennas",
        "pass_index": 1,
        "pass_count": 1,
        "diode_cell": _DIODE,
        "script_line": _line_of(script, "repair_antennas "),
        "command": call,
        "candidate_nets": ["n1"],
        "candidate_violation_count": 1,
    }
    assert f"antenna repair pass 1 of 1 failed in `{call}`" in error["message"]


def test_the_margin_is_shipped_to_a_batch_runner(fake):  # noqa: F811
    request_path = _single(fake, antenna_repair_ratio_margin=90)

    run_place_and_route(request_path, backend="batch")

    unit = json.loads(fake.upload(fake.launched[0], "request.json").read_text())
    assert unit["antenna_repair_ratio_margin"] == 90


def test_a_batch_margin_without_repair_is_refused_before_launch(fake):  # noqa: F811
    request_path = _single(
        fake, antenna_repair_ratio_margin=90, max_antenna_repair_iterations=0
    )

    with pytest.raises(PlaceAndRouteError, match="cannot be applied"):
        run_place_and_route(request_path, backend="batch")

    assert fake.launched == []


# -- live engine ----------------------------------------------------------- #

_LIB = "gf180mcu_fd_sc_mcu7t5v0"
_SITE = "GF018hv5v_mcu_sc7"
#: The LEF's own diffusion weight on Metal2-Metal5, and the deck's.
_LEF_WEIGHT, _DECK_WEIGHT = 15, 2
#: `ANTENNADIFFSIDEAREARATIO` on every checked layer.
_LIMIT = 400
#: Metal3's `THICKNESS` and `WIDTH` in the nominal tech LEF: side area is
#: the wire perimeter times the thickness.
_M3_THICKNESS_UM, _M3_WIDTH_UM = 0.54, 0.28
#: `inv_1`'s input `ANTENNAGATEAREA` and `tieh`'s output `ANTENNADIFFAREA`.
_GATE_UM2, _TIEH_DIFF_UM2 = 1.102, 0.5368
#: The synthetic macro's output-pin diffusion.
_MACRO_DIFF_UM2 = 0.1

#: A macro whose output pin carries its own `ANTENNADIFFAREA`, the shape of
#: a hard macro abstracted with #11330's `ANTENNA*` pin data.
_MACRO_LEF = f"""VERSION 5.7 ;
UNITS
  DATABASE MICRONS 1000 ;
END UNITS
MACRO antenna_diff_macro
  CLASS BLOCK ;
  FOREIGN antenna_diff_macro 0.0 0.0 ;
  SIZE 20.0 BY 20.0 ;
  SYMMETRY X Y ;
  PIN OUT
    DIRECTION OUTPUT ;
    USE SIGNAL ;
    PORT
      LAYER Metal2 ;
        RECT 9.8 9.8 10.2 10.2 ;
    END
    ANTENNADIFFAREA {_MACRO_DIFF_UM2} LAYER Metal2 ;
  END OUT
END antenna_diff_macro
END LIBRARY
"""

_CASES = {
    # A macro output pin's diffusion is the only credit on `n1`.
    "macro_pin": {
        "netlist": (
            "module top (output wire out);\n  wire n1;\n"
            "  antenna_diff_macro u_src (.OUT(n1));\n"
            f"  {_LIB}__inv_1 u_load (.I(n1), .ZN(out));\nendmodule\n"
        ),
        "macros": [{"instance": "u_src", "lef": "src.lef", "x_um": 20.0, "y_um": 40.0}],
        "groups": [{"name": "far", "instances": ["u_load"]}],
        "width_um": 700,
        "diff_um2": _MACRO_DIFF_UM2,
    },
    # The credit is an ordinary standard-cell output's own diffusion.
    "std_cell_output": {
        "netlist": (
            "module top (output wire out);\n  wire n1;\n"
            f"  {_LIB}__tieh u_src (.Z(n1));\n"
            f"  {_LIB}__inv_1 u_load (.I(n1), .ZN(out));\nendmodule\n"
        ),
        "groups": [
            {"name": "near", "instances": ["u_src"]},
            {"name": "far", "instances": ["u_load"]},
        ],
        "width_um": 1250,
        "diff_um2": _TIEH_DIFF_UM2,
    },
}
#: The rows' y-range inside `core_area_um` `[10, 10, <width>, 90]`.
_ROW_Y0, _ROW_Y1 = 11.76, 86.24


def _fence(x0: float, x1: float) -> dict:
    return {"region_um": [x0, _ROW_Y0, x1, _ROW_Y1], "enforce_region": True}


def _live_request(directory: Path, case: str, margin: int | None) -> str:
    spec = _CASES[case]
    directory.mkdir()
    (directory / "top.v").write_text(spec["netlist"], encoding="utf-8")
    (directory / "src.lef").write_text(_MACRO_LEF, encoding="utf-8")
    groups = []
    for group in spec["groups"]:
        # `near` hugs the west edge, `far` the east edge of the core.
        x0, x1 = (
            (spec["width_um"] - 100, spec["width_um"] - 10.08)
            if group["name"] == "far"
            else (10, 100)
        )
        groups.append({**group, **_fence(x0, x1)})
    request = {
        "engine": "openroad",
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": _LIB},
        "floorplan": {
            "method": "explicit",
            "die_area_um": [0, 0, spec["width_um"], 100],
            "core_area_um": [10, 10, spec["width_um"] - 10, 90],
            "site": _SITE,
        },
        "instance_groups": groups,
        "io": {"layer_h": "Metal3", "layer_v": "Metal4"},
        "seed": 1,
        "target_stage": "route",
    }
    if case == "macro_pin":
        request["macros"] = spec["macros"]
    if margin is not None:
        request["antenna_repair_ratio_margin"] = margin
    (directory / "request.json").write_text(json.dumps(request), encoding="utf-8")
    return str(directory / "request.json")


def _diodes_on(report: dict, net: str) -> int:
    """Protection-cell instances the as-built netlist connects to ``net``."""
    text = Path(report["verilog_path"]).read_text(encoding="utf-8")
    return len(re.findall(rf"{_LIB}__antenna\s+\S+\s*\(\s*\.I\({net}\)\s*\);", text))


def _metal3_run_um(report: dict, net: str) -> float:
    """The longest Metal3 run of ``net`` in the routed DEF, in um."""
    text = Path(report["def_path"]).read_text(encoding="utf-8")
    body = text.split(f"\n    - {net} ", 1)[1].split("\n    - ", 1)[0]
    dbu = int(re.search(r"UNITS DISTANCE MICRONS (\d+)", text)[1])
    runs = [
        abs(int(x1) - int(x0)) / dbu
        for x0, y0, x1, y1 in re.findall(
            r"(?:NEW |ROUTED )Metal3 \( (-?\d+) (-?\d+) \) \( (-?\d+) (\*|-?\d+) \)",
            body,
        )
    ]
    return max(runs)


def _side_area_ratio(report: dict, case: str, weight: int) -> float:
    """`n1`'s Metal3 partial side-area ratio under one diffusion weight."""
    spec = _CASES[case]
    run = _metal3_run_um(report, "n1")
    side_area = 2 * (run + _M3_WIDTH_UM) * _M3_THICKNESS_UM
    return side_area / (_GATE_UM2 + weight * spec["diff_um2"])


@pytest.mark.skipif(not HAVE_OPENROAD, reason="openroad is not installed")
@pytest.mark.skipif(
    _REAL_GF180MCU_7T_PNR_VARIANT is None,
    reason="no 5LM gf180mcu variant ships gf180mcu_fd_sc_mcu7t5v0",
)
@pytest.mark.parametrize("case", sorted(_CASES))
def test_live_margin_protects_a_net_the_lef_credit_spares(tmp_path, monkeypatch, case):
    """The default pass leaves `n1` alone because the LEF credits its
    diffusion 15x; the deck (2x) fails it. A 90% margin -- the strength that
    covers a 15-vs-2 gap on every net, 100 * (1 - 2/15) = 86.7 rounded up --
    makes the pass insert protection cells, while the final unmargined check
    still reports the net clean."""
    root, variant = _REAL_GF180MCU_7T_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)

    default = run_place_and_route(_live_request(tmp_path / "default", case, None))
    margined = run_place_and_route(_live_request(tmp_path / "margined", case, 90))

    for report in (default, margined):
        assert_lef_rule_skips(report, GF180MCU_SKIPPED_LEF_RULES, check_warnings=False)
        assert report["route_drc_violation_count"] == 0
        # The count is judged at the unmargined LEF limit in both runs.
        assert report["antenna_violation_count"] == 0
    assert default["applied"]["antenna_repair_ratio_margin"] == 0
    assert margined["applied"]["antenna_repair_ratio_margin"] == 90
    # Within the LEF limit after the credit, over the deck's.
    assert _side_area_ratio(default, case, _LEF_WEIGHT) < _LIMIT
    assert _side_area_ratio(default, case, _DECK_WEIGHT) > _LIMIT
    assert _diodes_on(default, "n1") == 0
    assert _diodes_on(margined, "n1") >= 1
