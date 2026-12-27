"""Macro pin gaps through the stubbed flow (issue #10486).

Where the gap report and the pin-edge attribution land in a run: the
floorplan stage entry and ``warnings``, the generated stage scripts, the
resume record, and the ``route_blocked_gcell_overflow`` envelope. OpenROAD is
stubbed; ``test_place_and_route_macro_gaps.py`` covers the geometry and
``test_place_and_route_macro_gaps_live.py`` the real engine.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_macro_gaps import (
    net_macro_pins,
    pin_net_dump_lines,
    pin_net_path,
)
from klayout_tools.place_and_route_route_overflow import (
    BLOCKED_GCELL_CODE,
    blocked_gcell_hint,
    blocked_gcell_segments,
)
from test_place_and_route import _setup_success_env, _stub_openroad_success
from test_place_and_route_blocked_gcell import _BLOCKED_REPORT, _GRT_0116, _stub_route
from test_place_and_route_macro_gaps import (
    _CHANNEL_WARNING,
    _ENGINE_LINES,
    _FIXTURE,
    _lef,
    _macro,
    _stack,
)
from test_place_and_route_power_connections import _probe_stdout
from test_place_and_route_resume import _record_stage_runs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_NO_RECORD_KEY = "global_route.blocked_gcell_segments.by_macro_edge"


def _stack_request(tmp_path, monkeypatch, **overrides):
    """The stacked SRAM placement on the stubbed PDK install."""
    (tmp_path / ".git").mkdir(exist_ok=True)
    (tmp_path / "blk.lef").write_bytes(_FIXTURE.read_bytes())
    return _setup_success_env(
        tmp_path,
        monkeypatch,
        macros=[
            {"instance": "u0", "lef": "blk.lef", "x_um": 11, "y_um": 12},
            {"instance": "u1", "lef": "blk.lef", "x_um": 11, "y_um": 705},
        ],
        **overrides,
    )


def _answer_probe(
    monkeypatch, engine_lines="", pin_nets=None, returncode=0, *, floorplan_stdout=""
):
    """Wrap the installed engine stub the way the real engine behaves.

    The pin gap probe's own run prints ``engine_lines`` and exits
    ``returncode``. The route stage first writes ``pin_nets`` where its
    script opens the pin net record. Returns the script lines of each run,
    keyed by stage, ``"gaps"`` for the probe.
    """
    inner = place_and_route.subprocess.run
    scripts: dict[str, list[str]] = {}

    def run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return inner(cmd, **kwargs)
        lines = Path(cmd[-1]).read_text(encoding="utf-8").splitlines()
        stage = Path(cmd[-1]).stem.rsplit("_", 1)[-1]
        scripts[stage] = lines
        if stage == "gaps":
            return fake_completed(stdout=engine_lines, returncode=returncode)
        if stage == "route" and pin_nets is not None:
            opened = next(line for line in lines if line.startswith("set klt_pin_nets"))
            path = re.sub(r"\\(.)", r"\1", opened.split()[3])
            Path(path).write_text(pin_nets, encoding="utf-8")
        completed = inner(cmd, **kwargs)
        if stage == "floorplan":
            completed.stdout += floorplan_stdout
        return completed

    patch_openroad_run(monkeypatch, run)
    return scripts


def _ran(report):
    """The script of every engine run the response retains, in order."""
    return [log["script_name"] for log in report["engine_logs"]]


_PROBE_SCRIPT = "pnr_gcd_floorplan_macro_gaps.tcl"
_ORD_2008 = "[CRITICAL ORD-2008] unknown master term type"


# -- before routing: the floorplan stage ------------------------------------ #


def test_floorplan_only_run_reports_the_undersized_channel(
    tmp_path, monkeypatch, capsys
):
    request_path = _stack_request(tmp_path, monkeypatch, target_stage="floorplan")
    _stub_openroad_success(monkeypatch)
    scripts = _answer_probe(monkeypatch, _ENGINE_LINES)

    report = run_place_and_route(request_path)

    block = report["stages"][0]["macro_pin_gaps"]
    assert block["status"] == "measured"
    assert block["undersized_count"] == 1
    channel = block["gaps"][0]
    assert [(edge["instance"], edge["side"]) for edge in channel["edges"]] == [
        ("u0", "north"),
        ("u1", "south"),
    ]
    assert (channel["connected_pin_count"], channel["gcell_count"]) == (64, 2)
    assert (channel["tracks"], channel["pins_exceed_tracks"]) == (62, True)
    assert _CHANNEL_WARNING in report["warnings"]
    assert f"warning: {_CHANNEL_WARNING}\n" in capsys.readouterr().err
    # The probe empties the design, in its own run over the checkpoint the
    # floorplan stage wrote (issue #11124).
    assert _ran(report) == ["pnr_gcd_floorplan.tcl", _PROBE_SCRIPT]
    floorplan = scripts["floorplan"]
    assert floorplan[-1].startswith("write_db ")
    assert not any("klt_macro_gap" in line for line in floorplan)
    checkpoint = floorplan[-1].removeprefix("write_db ")
    assert scripts["gaps"][0] == f"read_db {checkpoint}"
    assert "klt_macro_gap_grid" in scripts["gaps"]


def test_resume_replays_the_gap_report_without_rerunning_floorplan(
    tmp_path, monkeypatch
):
    request_path = _stack_request(
        tmp_path, monkeypatch, target_stage="floorplan", outputs={"dir": "artifacts"}
    )
    _stub_openroad_success(monkeypatch)
    _answer_probe(monkeypatch, _ENGINE_LINES)
    first = run_place_and_route(request_path)

    ran = _record_stage_runs(monkeypatch)
    resumed = run_place_and_route(request_path, resume=True)

    assert ran == []
    assert (
        resumed["stages"][0]["macro_pin_gaps"] == first["stages"][0]["macro_pin_gaps"]
    )
    assert _CHANNEL_WARNING in resumed["warnings"]


def test_a_probe_the_engine_rejects_costs_the_measurement_not_the_stage(
    tmp_path, monkeypatch
):
    request_path = _stack_request(tmp_path, monkeypatch, target_stage="floorplan")
    _stub_openroad_success(monkeypatch)
    _answer_probe(monkeypatch, "KLT_MACRO_GAPS_FAILED GRT-0010 not placed")

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    block = report["stages"][0]["macro_pin_gaps"]
    assert (block["status"], block["reason"]) == ("unmeasured", "GRT-0010 not placed")
    assert [gap["pin_count"] for gap in block["gaps"]] == [64, 32, 32]
    assert any(
        "were not measured: GRT-0010 not placed" in w for w in report["warnings"]
    )


def test_a_probe_that_ends_the_engine_leaves_the_flow_running(tmp_path, monkeypatch):
    """Issue #11124: a CRITICAL exits OpenROAD past the script's `catch`."""
    request_path = _stack_request(
        tmp_path,
        monkeypatch,
        target_stage="place",
        outputs={"dir": "artifacts"},
        power={"preset": "sky130hd", "require_connected_supplies": True},
    )
    _stub_openroad_success(monkeypatch)
    scripts = _answer_probe(
        monkeypatch,
        f"KLT_MACRO_GAP_WIRED 0 0 32\nKLT_MACRO_GAP_WIRED 0 1 32\n{_ORD_2008}\n",
        returncode=1,
        floorplan_stdout=_probe_stdout(0),
    )

    report = run_place_and_route(request_path)

    assert (report["status"], report["stage_reached"]) == ("ok", "place")
    assert _ran(report) == [
        "pnr_gcd_floorplan.tcl",
        _PROBE_SCRIPT,
        "pnr_gcd_place.tcl",
    ]
    assert [log["returncode"] for log in report["engine_logs"]] == [0, 1, 0]
    # The later stage reads the checkpoint as the floorplan stage left it.
    checkpoint = tmp_path / "artifacts" / "gcd_floorplan.odb"
    assert checkpoint.read_text() == "fake odb checkpoint\n"
    assert scripts["place"][0] == f"read_db {checkpoint}"
    supplies = {"count": 0, "sample": [], "reason": None}
    assert report["power"]["unconnected_supplies"] == supplies
    assert report["power"]["crossed_supplies"] == supplies
    block = report["stages"][0]["macro_pin_gaps"]
    assert block["status"] == "unmeasured"
    assert block["reason"] == (
        f"the probe's OpenROAD run exited with code 1: {_ORD_2008}"
    )
    assert block["undersized_count"] == 0
    assert [gap["pin_count"] for gap in block["gaps"]] == [64, 32, 32]
    assert [
        (edge["instance"], edge["side"], edge["pin_count"])
        for edge in block["gaps"][0]["edges"]
    ] == [("u0", "north", 32), ("u1", "south", 32)]
    (warning,) = [w for w in report["warnings"] if w.startswith("macro pin gap")]
    assert f"were not measured: {block['reason']}." in warning

    ran = _record_stage_runs(monkeypatch)
    resumed = run_place_and_route(request_path, resume=True)

    assert ran == []
    assert resumed["stages"][0]["macro_pin_gaps"] == block
    assert resumed["power"]["unconnected_supplies"] == supplies
    assert resumed["power"]["crossed_supplies"] == supplies
    assert warning in resumed["warnings"]


def test_required_supply_check_runs_before_the_gap_probe(tmp_path, monkeypatch):
    request_path = _stack_request(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power={"preset": "sky130hd", "require_connected_supplies": True},
    )
    _stub_openroad_success(monkeypatch)
    scripts = _answer_probe(
        monkeypatch, floorplan_stdout=_probe_stdout(1, ["u0/VDDMAC"])
    )

    with pytest.raises(
        PlaceAndRouteError, match=r"require_connected_supplies: .*u0/VDDMAC"
    ):
        run_place_and_route(request_path)

    assert list(scripts) == ["floorplan"]


def test_a_macro_with_no_pin_on_an_edge_launches_no_probe(tmp_path, monkeypatch):
    request_path = _stack_request(tmp_path, monkeypatch, target_stage="floorplan")
    _lef(tmp_path / "blk.lef", {"inner": ("SIGNAL", [(5, 4, 6, 5)])})
    _stub_openroad_success(monkeypatch)
    scripts = _answer_probe(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["stages"][0]["macro_pin_gaps"] is None
    assert _ran(report) == ["pnr_gcd_floorplan.tcl"]
    assert "gaps" not in scripts


def test_a_run_without_macros_carries_no_probe(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch, target_stage="floorplan")
    _stub_openroad_success(monkeypatch)
    scripts = _answer_probe(monkeypatch)

    report = run_place_and_route(request_path)

    assert report["stages"][0]["macro_pin_gaps"] is None
    assert not any("macro pin gap" in warning for warning in report["warnings"])
    assert _ran(report) == ["pnr_gcd_floorplan.tcl"]
    assert "gaps" not in scripts


# -- which net each macro pin is on (route stage) --------------------------- #


def test_route_stage_records_each_macro_pin_net(tmp_path):
    out = str(tmp_path)

    lines = pin_net_dump_lines(_stack(), out, "top")

    assert pin_net_path(out, "top") == f"{out}/top_route_macro_pin_nets.tsv"
    assert lines[0] == f"set klt_pin_nets [open {pin_net_path(out, 'top')} w]"
    assert lines[1] == "foreach klt_name [list u0 u1] {"
    assert lines[-1] == "close $klt_pin_nets"
    assert pin_net_dump_lines([], out, "top") == []


def test_net_pins_join_the_record_with_the_pin_edges(tmp_path):
    lef = _lef(
        tmp_path / "blk.lef",
        {
            "inner": ("SIGNAL", [(5, 4, 6, 5)]),
            "corner": ("SIGNAL", [(19.5, 9.5, 20, 10)]),
        },
    )
    macros = [*_stack(), _macro("a", 900, 0, lef=lef, size=(20.0, 10.0))]
    Path(pin_net_path(str(tmp_path), "top")).write_text(
        "u0\tdout1[3]\tu0_out[3]\n"
        "u0\tdin0[3]\tna[3]\n"
        "u1\tdin0[3]\tna[3]\n"
        "a\tinner\tn_inner\n"
        "a\tcorner\tn_corner\n"
        "a\tnot_in_the_lef\tn_other\n"
        "a truncated line\n",
        encoding="utf-8",
    )

    assert net_macro_pins(str(tmp_path), "top", macros) == {
        "u0_out[3]": [{"instance": "u0", "pin": "dout1[3]", "side": "north"}],
        "na[3]": [
            {"instance": "u0", "pin": "din0[3]", "side": "south"},
            {"instance": "u1", "pin": "din0[3]", "side": "south"},
        ],
        "n_inner": [{"instance": "a", "pin": "inner", "side": None}],
        "n_corner": [
            {"instance": "a", "pin": "corner", "side": "east"},
            {"instance": "a", "pin": "corner", "side": "north"},
        ],
        "n_other": [{"instance": "a", "pin": "not_in_the_lef", "side": None}],
    }


def test_net_pins_tell_no_macros_from_no_record(tmp_path):
    assert net_macro_pins(str(tmp_path), "top", []) == {}
    assert net_macro_pins(str(tmp_path), "top", _stack()) is None


# -- the blocked-GCell envelope, by macro pin edge -------------------------- #


def _blocked(overflow, *nets):
    return {
        "capacity": 0,
        "overflow": overflow,
        "macro": None,
        "layer": None,
        "nets": list(nets),
    }


def _pin(instance, pin, side):
    return {"instance": instance, "pin": pin, "side": side}


def test_a_blocked_edge_counts_once_per_distinct_pin_edge():
    macro_pins = {
        "a": [_pin("u0", "dout1[0]", "north")],
        "b": [_pin("u0", "dout1[1]", "north")],
        "c": [_pin("u0", "din0[0]", "south"), _pin("u1", "din0[0]", "south")],
        "inner": [_pin("u1", "x", None)],
    }
    records = [
        # Two nets of one edge on one record: the record counts once.
        _blocked(4, "a", "b"),
        _blocked(3, "a", "c", "inner", "not_on_a_macro"),
        # Ordinary overflow is not a blocked edge.
        {**_blocked(9, "a"), "capacity": 3},
    ]

    block = blocked_gcell_segments(records, macro_pins)

    assert block["by_macro_edge"] == [
        {
            "instance": "u0",
            "side": "north",
            "net_count": 2,
            "edge_count": 2,
            "overflow_sum": 7,
        },
        {
            "instance": "u0",
            "side": "south",
            "net_count": 1,
            "edge_count": 1,
            "overflow_sum": 3,
        },
        {
            "instance": "u1",
            "side": "south",
            "net_count": 1,
            "edge_count": 1,
            "overflow_sum": 3,
        },
    ]
    pins = {entry["net"]: entry["macro_pins"] for entry in block["nets"]}
    assert pins["c"] == macro_pins["c"]
    assert pins["not_on_a_macro"] == []
    assert (
        "Their macro pins sit on u0.north (2 net(s), overflow 7); u0.south "
        "(1 net(s), overflow 3); u1.south (1 net(s), overflow 3). "
    ) in blocked_gcell_hint(block)


def test_pin_edges_aggregate_every_blocked_edge_before_the_net_list_is_capped():
    records = [_blocked(index, f"n{index:02d}") for index in range(1, 26)]
    macro_pins = {
        f"n{index:02d}": [_pin("u0", f"dout1[{index}]", "north")]
        for index in range(1, 26)
    }

    block = blocked_gcell_segments(records, macro_pins)

    assert len(block["nets"]) == 20
    assert block["by_macro_edge"] == [
        {
            "instance": "u0",
            "side": "north",
            "net_count": 25,
            "edge_count": 25,
            "overflow_sum": sum(range(1, 26)),
        }
    ]


def test_no_pin_record_leaves_the_attribution_null():
    block = blocked_gcell_segments([_blocked(1, "a")])

    assert block["by_macro_edge"] is None
    assert block["nets"][0]["macro_pins"] is None
    assert "Their macro pins" not in blocked_gcell_hint(block)
    assert blocked_gcell_segments([_blocked(1, "a")], {})["by_macro_edge"] == []


def test_blocked_route_names_the_pin_edges_behind_its_nets(tmp_path, monkeypatch):
    _stub_route(
        monkeypatch, returncode=1, stdout=_GRT_0116, report_text=_BLOCKED_REPORT
    )
    scripts = _answer_probe(
        monkeypatch,
        _ENGINE_LINES,
        pin_nets="u0\tdout1[1]\tn1\nu0\tdin0[1]\tn2\nu1\tdin0[1]\tn2\n",
    )
    request_path = _stack_request(tmp_path, monkeypatch)

    with pytest.raises(PlaceAndRouteError) as info:
        run_place_and_route(request_path)

    error = info.value
    assert error.code == BLOCKED_GCELL_CODE
    congestion = error.details["congestion"]
    block = congestion["global_route"]["blocked_gcell_segments"]
    # n1 is on both blocked edges (overflow 1 + 2), n2 on the second.
    assert [
        (edge["instance"], edge["side"], edge["edge_count"], edge["overflow_sum"])
        for edge in block["by_macro_edge"]
    ] == [("u0", "north", 2, 3), ("u0", "south", 1, 2), ("u1", "south", 1, 2)]
    assert block["nets"][0]["macro_pins"] == [_pin("u0", "dout1[1]", "north")]
    assert _NO_RECORD_KEY not in congestion["null_reasons"]
    assert "Their macro pins sit on u0.north (1 net(s), overflow 3); " in error.args[0]
    # The record is read from OpenDB just before global routing.
    route = scripts["route"]
    opened = next(i for i, line in enumerate(route) if "klt_pin_nets [open" in line)
    assert opened < next(i for i, line in enumerate(route) if "global_route" in line)


def test_blocked_route_without_a_pin_record_says_why(tmp_path, monkeypatch):
    """A record a prior attempt left in the reused default output directory
    is not this attempt's evidence: it is removed before the route launches."""
    _stub_route(
        monkeypatch, returncode=1, stdout=_GRT_0116, report_text=_BLOCKED_REPORT
    )
    _answer_probe(monkeypatch, pin_nets="u0\tdout1[1]\tn1\n")
    request_path = _stack_request(tmp_path, monkeypatch)
    with pytest.raises(PlaceAndRouteError):
        run_place_and_route(request_path)
    stale = Path(pin_net_path(str(tmp_path / ".klt/place-and-route"), "gcd"))
    assert stale.is_file()
    # The second attempt's engine writes no record.
    _stub_route(
        monkeypatch, returncode=1, stdout=_GRT_0116, report_text=_BLOCKED_REPORT
    )

    with pytest.raises(PlaceAndRouteError) as info:
        run_place_and_route(request_path)

    assert not stale.exists()
    congestion = info.value.details["congestion"]
    block = congestion["global_route"]["blocked_gcell_segments"]
    assert block["by_macro_edge"] is None
    assert {entry["macro_pins"] for entry in block["nets"]} == {None}
    assert congestion["null_reasons"][_NO_RECORD_KEY] == (
        "the route stage wrote no macro pin net record before `global_route`; "
        "`nets[].macro_pins` is null for the same reason"
    )
