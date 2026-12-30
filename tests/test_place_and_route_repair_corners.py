"""Issue #12204: ``request.pdk.repair_corners`` loads every named Liberty
corner, with ``pdk.corner`` first, in the two sessions that repair timing
(``place`` and ``cts``). Every other session and an omitted field are
unchanged, and a request that could not repair at them is refused."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools._provenance import content_hash
from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    check_place_and_route_report,
    run_place_and_route,
)
from klayout_tools.place_and_route_timing_repair import validate_margins
from test_place_and_route import (
    _make_pdk_install,
    _script_lines,
    _setup_sg13g2_success_env,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
    _write_macro_lef,
    _write_macro_lib,
)
from test_place_and_route_corners import _setup as _setup_rebuild
from test_place_and_route_resume import STAGES, _record_stage_runs
from test_post_route_sta import _LIVE_ONLY
from test_sta_multicycle_run import _feedback_netlist

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

CLOCK = {"clock_port": "clk", "clock_period_ns": 2}
TT, SS, FF = "tt_025C_1v80", "ss_100C_1v60", "ff_n40C_1v95"


def _pdk(**extra) -> dict:
    return {"cell_library": "sky130_fd_sc_hd", "corner": TT, **extra}


def _env(tmp_path, monkeypatch, **overrides) -> str:
    """The stubbed flow over an install shipping the three corners."""
    for corner in (SS, FF):
        _make_pdk_install(tmp_path / "install", "sky130A", corner=corner)
    overrides.setdefault("pdk", _pdk(repair_corners=[SS, FF]))
    overrides.setdefault("constraints", CLOCK)
    request_path = _setup_success_env(tmp_path, monkeypatch, **overrides)
    if overrides.get("post_route_spef"):
        _stub_openroad_success_with_post_route_spef(monkeypatch)
        _stub_run_extract_for_post_route_spef(monkeypatch)
    else:
        _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    return request_path


def _scripts(tmp_path) -> dict[str, list[str]]:
    directory = tmp_path / ".klt" / "place-and-route"
    return {
        path.name: _script_lines(str(path)) for path in sorted(directory.glob("*.tcl"))
    }


def _liberty_lines(lines: list[str]) -> list[str]:
    return [ln for ln in lines if ln.startswith(("define_corners", "read_liberty"))]


def _lib(tmp_path, corner: str) -> str:
    lib_dir = tmp_path / "install" / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "lib"
    return str(lib_dir / f"sky130_fd_sc_hd__{corner}.lib")


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #


def _validate(value, period=2.0, **request):
    request["pdk"] = _pdk(repair_corners=value, **request.pop("pdk_extra", {}))
    return validate_margins({}, period, request).repair_corners


def test_omitted_and_null_name_no_corners():
    assert validate_margins({}, 2.0, {"pdk": _pdk()}).repair_corners is None
    assert _validate(None) is None
    assert _validate([SS, FF]) == (SS, FF)


@pytest.mark.parametrize("value", [[], SS, [""], [1], [SS, None], {SS: 1}])
def test_rejects_malformed_lists(value):
    with pytest.raises(PlaceAndRouteError, match="pdk.repair_corners must be"):
        _validate(value)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"value": [SS, SS]}, "more than once"),
        ({"value": [SS], "period": None}, "needs a clock"),
        ({"value": [SS], "resizer_repair": False}, "resizer_repair: false"),
        (
            {"value": [SS], "pdk_extra": {"rebuild_corners": [TT]}},
            "rebuild_corners are mutually exclusive",
        ),
    ],
)
def test_rejects_contradictory_requests(kwargs, message):
    with pytest.raises(PlaceAndRouteError, match=message):
        _validate(**kwargs)


def test_timing_driven_placement_off_is_not_a_contradiction():
    assert _validate([SS], timing_driven_placement=False) == (SS,)


def test_unknown_corner_fails_before_any_stage(tmp_path, monkeypatch):
    request_path = _env(tmp_path, monkeypatch, pdk=_pdk(repair_corners=[SS, "nope"]))
    ran = _record_stage_runs(monkeypatch)
    with pytest.raises(
        PlaceAndRouteError,
        match=r"request\.pdk\.repair_corners names unknown corner\(s\) nope",
    ):
        run_place_and_route(request_path)
    assert ran == []


def _macro(lib: dict) -> dict:
    return {
        "instance": "u_analog",
        "lef": "analog_block.lef",
        "x_um": 10.0,
        "y_um": 20.0,
        "lib": lib,
    }


def test_macro_without_a_corner_liberty_fails_before_any_stage(tmp_path, monkeypatch):
    _write_macro_lef(tmp_path / "analog_block.lef")
    _write_macro_lib(tmp_path / "analog_tt.lib")
    request_path = _env(
        tmp_path,
        monkeypatch,
        macros=[_macro({TT: "analog_tt.lib"})],
        pdk=_pdk(repair_corners=[SS], sweep_corners=[]),
    )
    ran = _record_stage_runs(monkeypatch)
    with pytest.raises(PlaceAndRouteError, match=rf"nothing for corner '{SS}'"):
        run_place_and_route(request_path)
    assert ran == []


def test_signal_macro_without_any_liberty_fails_before_any_stage(tmp_path, monkeypatch):
    (tmp_path / "analog_block.lef").write_text(
        "VERSION 5.7 ;\n"
        "MACRO analog_block\n  CLASS BLOCK ;\n  SIZE 5 BY 5 ;\n"
        "  PIN A\n    DIRECTION INPUT ;\n    PORT\n"
        "      LAYER met2 ;\n      RECT 0 0 1 1 ;\n    END\n  END A\n"
        "  PIN Y\n    DIRECTION OUTPUT ;\n    PORT\n"
        "      LAYER met2 ;\n      RECT 4 4 5 5 ;\n    END\n  END Y\n"
        "END analog_block\nEND LIBRARY\n"
    )
    macro = _macro({})
    del macro["lib"]
    request_path = _env(
        tmp_path,
        monkeypatch,
        macros=[macro],
        pdk=_pdk(repair_corners=[SS], sweep_corners=[]),
        target_stage="place",
    )
    (tmp_path / "gcd_synth.v").write_text(
        "module gcd(input clk, input a, output y);\n"
        "  analog_block u_analog (.A(a), .Y(y));\n"
        "endmodule\n"
    )
    ran = _record_stage_runs(monkeypatch)
    with pytest.raises(PlaceAndRouteError, match=r"macros\[\]\.lib.*u_analog"):
        run_place_and_route(request_path)
    assert ran == []


def test_power_only_macro_does_not_need_liberty_for_repair(tmp_path, monkeypatch):
    lef = tmp_path / "analog_block.lef"
    _write_macro_lef(lef)
    lef.write_text(lef.read_text().replace("USE ANALOG", "USE POWER"))
    macro = _macro({})
    del macro["lib"]
    request_path = _env(tmp_path, monkeypatch, macros=[macro], target_stage="place")
    assert run_place_and_route(request_path)["timing_repair"]["corners"] == [TT, SS, FF]


def test_rebuild_corners_combination_fails_once(tmp_path, monkeypatch):
    request_path = _setup_rebuild(tmp_path, monkeypatch, {"repair_corners": [SS]})
    path = Path(request_path)
    doc = json.loads(path.read_text())
    doc["constraints"] = CLOCK
    path.write_text(json.dumps(doc))
    _stub_openroad_success(monkeypatch)
    ran = _record_stage_runs(monkeypatch)
    with pytest.raises(PlaceAndRouteError, match="mutually exclusive"):
        run_place_and_route(request_path)
    assert ran == []


# --------------------------------------------------------------------------- #
# Tcl and response
# --------------------------------------------------------------------------- #


def _multi_corner(line: str) -> str:
    """A single-corner script line as a several-corner session emits it: the
    power report names `pdk.corner` (STA-0103), CTS takes no dummy loads
    (CTS-0118)."""
    if line == "report_power_metric":
        return f"{line} -corner {TT}"
    if line.startswith("clock_tree_synthesis "):
        return f"{line} -dont_use_dummy_load"
    return line


def test_only_place_and_cts_load_every_corner(tmp_path, monkeypatch):
    plain_path = _env(tmp_path, monkeypatch, pdk=_pdk(), post_route_spef=True)
    plain = run_place_and_route(plain_path)
    before = _scripts(tmp_path)
    assert "corners" not in plain["timing_repair"]

    report = run_place_and_route(_env(tmp_path, monkeypatch, post_route_spef=True))
    after = _scripts(tmp_path)

    assert after.keys() == before.keys()
    expected = [f"define_corners {TT} {SS} {FF}"] + [
        f"read_liberty -corner {corner} {_lib(tmp_path, corner)}"
        for corner in (TT, SS, FF)
    ]
    for name, lines in after.items():
        if name not in ("pnr_gcd_place.tcl", "pnr_gcd_cts.tcl"):
            assert lines == before[name], name
            continue
        assert _liberty_lines(lines) == expected, name
        assert lines[0].startswith("read_db ")
        assert lines[1:5] == expected
        # Beyond the Liberty load, only what OpenROAD needs under several
        # corners differs.
        assert f"report_power_metric -corner {TT}" in lines, name
        assert lines[5:] == [_multi_corner(line) for line in before[name][2:]], name
    (cts,) = [
        line
        for line in after["pnr_gcd_cts.tcl"]
        if line.startswith("clock_tree_synthesis ")
    ]
    assert cts.endswith(" -dont_use_dummy_load")
    assert report["timing_repair"] == {
        **plain["timing_repair"],
        "corners": [TT, SS, FF],
    }
    assert report["applied"] == plain["applied"]


def test_repair_corners_keep_the_sg13g2_wire_rc_fit(tmp_path, monkeypatch):
    request_path = Path(
        _setup_sg13g2_success_env(
            tmp_path, monkeypatch, constraints=CLOCK, target_stage="place"
        )
    )
    request = json.loads(request_path.read_text())
    nominal = request["pdk"]["corner"]
    slow = "slow_1p08V_125C"
    _make_pdk_install(
        tmp_path / "install",
        "ihp-sg13g2C",
        cell_library="sg13g2_stdcell",
        corner=slow,
    )
    request["pdk"].update(repair_corners=[slow], sweep_corners=[])
    request_path.write_text(json.dumps(request))
    _stub_openroad_success(monkeypatch)

    report = run_place_and_route(str(request_path))

    assert report["timing_repair"]["corners"] == [nominal, slow]
    placement = report["applied"]["wire_rc"]["placement"]
    assert placement["model"] == "ihp-sg13g2-v0.3.0-fit"
    assert placement["estimates"] == ["place"]

    lines = _scripts(tmp_path)["pnr_gcd_place.tcl"]
    corners = _liberty_lines(lines)
    assert corners[0] == f"define_corners {nominal} {slow}"
    assert corners[-1].startswith(f"read_liberty -corner {slow} ")
    fit = next(line for line in lines if line.startswith("set_layer_rc -layer Metal2 "))
    assert lines.index(corners[-1]) < lines.index(fit)
    assert lines.index(fit) < lines.index("set_wire_rc -layer Metal2")
    assert lines.index("set_wire_rc -layer Metal2") < lines.index(
        "estimate_parasitics -placement"
    )


def test_naming_pdk_corner_does_not_load_it_twice(tmp_path, monkeypatch):
    request_path = _env(tmp_path, monkeypatch, pdk=_pdk(repair_corners=[SS, TT]))
    report = run_place_and_route(request_path)
    assert report["timing_repair"]["corners"] == [TT, SS]
    place = _scripts(tmp_path)["pnr_gcd_place.tcl"]
    assert _liberty_lines(place)[0] == f"define_corners {TT} {SS}"
    assert len(_liberty_lines(place)) == 3


def test_one_repair_corner_keeps_the_single_corner_commands(tmp_path, monkeypatch):
    request_path = _env(tmp_path, monkeypatch, pdk=_pdk(repair_corners=[TT]))
    run_place_and_route(request_path)
    scripts = _scripts(tmp_path)
    assert "report_power_metric" in scripts["pnr_gcd_place.tcl"]
    assert "dont_use_dummy_load" not in "\n".join(scripts["pnr_gcd_cts.tcl"])


def test_each_corner_reads_its_own_macro_liberty(tmp_path, monkeypatch):
    _write_macro_lef(tmp_path / "analog_block.lef")
    for name in ("analog_tt.lib", "analog_other.lib"):
        _write_macro_lib(tmp_path / name)
    request_path = _env(
        tmp_path,
        monkeypatch,
        macros=[_macro({TT: "analog_tt.lib", "default": "analog_other.lib"})],
        pdk=_pdk(repair_corners=[SS], sweep_corners=[]),
    )
    run_place_and_route(request_path)
    assert _liberty_lines(_scripts(tmp_path)["pnr_gcd_cts.tcl"]) == [
        f"define_corners {TT} {SS}",
        f"read_liberty -corner {TT} {_lib(tmp_path, TT)}",
        f"read_liberty -corner {TT} {tmp_path / 'analog_tt.lib'}",
        f"read_liberty -corner {SS} {_lib(tmp_path, SS)}",
        f"read_liberty -corner {SS} {tmp_path / 'analog_other.lib'}",
    ]


@pytest.mark.parametrize(
    ("target_stage", "corners"),
    [("floorplan", None), ("place", [TT, SS, FF]), ("cts", [TT, SS, FF])],
)
def test_response_records_the_corners_repair_used(
    tmp_path, monkeypatch, target_stage, corners
):
    request_path = _env(tmp_path, monkeypatch, target_stage=target_stage)
    report = run_place_and_route(request_path)
    assert report["timing_repair"]["corners"] == corners
    if corners is None:
        assert "repair_decks" not in report["provenance"]
    else:
        assert report["provenance"]["repair_decks"] == {
            name: content_hash(_lib(tmp_path, name)) for name in (SS, FF)
        }


@pytest.mark.parametrize("change", ["edit", "delete", "unrecorded", "unrequested"])
def test_check_verifies_unswept_repair_decks(tmp_path, monkeypatch, change):
    request_path = _env(
        tmp_path,
        monkeypatch,
        pdk=_pdk(repair_corners=[SS, FF], sweep_corners=[]),
        target_stage="place",
    )
    report = run_place_and_route(request_path)
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))
    assert (
        check_place_and_route_report(str(report_path), request_path)["status"]
        == "match"
    )

    deck = Path(_lib(tmp_path, SS))
    if change == "edit":
        deck.write_text(deck.read_text() + "    /* re-characterised */\n")
    elif change == "delete":
        deck.unlink()
    elif change == "unrecorded":
        del report["provenance"]["repair_decks"]
        report_path.write_text(json.dumps(report))
    else:
        path = Path(request_path)
        request = json.loads(path.read_text())
        request["pdk"]["repair_corners"] = [FF]
        path.write_text(json.dumps(request))

    result = check_place_and_route_report(str(report_path), request_path)
    assert result["status"] == "drifted"
    failures = [check["field"] for check in result["checks"] if not check["match"]]
    assert failures == [
        f"provenance.repair_decks[{name}]"
        for name in ([FF, SS] if change == "unrecorded" else [SS])
    ]


def test_changed_repair_corner_liberty_invalidates_resume(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    request_path = _env(
        tmp_path,
        monkeypatch,
        outputs={"dir": "artifacts"},
        target_stage="cts",
    )
    run_place_and_route(request_path)
    ran = _record_stage_runs(monkeypatch)
    reused = run_place_and_route(request_path, resume=True)
    assert reused["resume"]["resumed_stages"] == STAGES[:3]

    ran.clear()
    library = Path(_lib(tmp_path, SS))
    library.write_text(library.read_text() + "    /* re-characterised */\n")
    changed = run_place_and_route(request_path, resume=True)
    # `floorplan` never loads it.
    assert changed["resume"]["resumed_stages"] == STAGES[:1]
    assert [s for s in ran if s in STAGES] == STAGES[1:3]


# --------------------------------------------------------------------------- #
# OpenROAD integration (skipped without openroad + a sky130A PDK_ROOT)
# --------------------------------------------------------------------------- #

#: Long enough for every corner: the probe run only measures path delays.
_PROBE_PERIOD_NS = 40.0


def _live_run(directory, period_ns, pdk) -> dict:
    directory.mkdir()
    (directory / "top.v").write_text(_feedback_netlist())
    request = {
        "engine": "openroad",
        "netlist": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": FF, **pdk},
        "floorplan": {
            "method": "utilization",
            "utilization_pct": 30,
            "core_margin_um": 2.0,
            "site": "unithd",
        },
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "constraints": {"clock_port": "clk", "clock_period_ns": period_ns},
        "seed": 1,
        "target_stage": "route",
    }
    path = directory / "request.json"
    path.write_text(json.dumps(request))
    return run_place_and_route(str(path))


def _slow_slack(run) -> float:
    """The post-route sweep's setup slack at the slow corner."""
    return run["stages"][-1]["corners"][0]["setup_slack_ns"]


@_LIVE_ONLY
def test_live_repair_sees_a_violation_only_the_slow_corner_has(tmp_path, monkeypatch):
    """The period is measured, not guessed: halfway between the unrepaired
    chain's fast- and slow-corner delays, so only the slow corner misses it.
    Both graded runs use the same post-route sweep at that corner."""
    monkeypatch.setenv("PDK", "sky130A")
    sweep = {"sweep_corners": [SS]}
    probe = _live_run(tmp_path / "probe", _PROBE_PERIOD_NS, sweep)
    fast_delay = _PROBE_PERIOD_NS - probe["stages"][1]["worst_slack_ns"]
    slow_delay = _PROBE_PERIOD_NS - _slow_slack(probe)
    assert slow_delay > fast_delay
    period = round((fast_delay + slow_delay) / 2, 2)

    single = _live_run(tmp_path / "single", period, sweep)
    multi = _live_run(tmp_path / "multi", period, {**sweep, "repair_corners": [SS]})

    # `pdk.corner` alone: repair sees nothing, yet the slow corner misses.
    assert single["stages"][1]["setup_violation_count"] == 0
    assert _slow_slack(single) < 0
    # With the slow corner loaded, `place` times it ...
    assert multi["stages"][1]["worst_slack_ns"] < single["stages"][1]["worst_slack_ns"]
    # ... and repair acts on what it sees.
    assert _slow_slack(multi) > _slow_slack(single)
    assert multi["timing_repair"]["corners"] == [FF, SS]
