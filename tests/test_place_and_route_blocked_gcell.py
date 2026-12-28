"""Fully blocked GCells: ``route_blocked_gcell_overflow`` (issue #10002).

The global router charges a GCell edge with zero capacity on every signal
routing layer a finite cost, not an impassable one, so it routes through a
fully blocked macro interior whenever that is cheaper than the detour. Its
``-congestion_report_file`` names the result: every aggregate record at
``capacity:0`` is one GCell edge no layer can host, and its ``srcs:`` line
names the nets on it. ``klt place-and-route`` now splits those segments from
ordinary congestion, names the nets behind them under a stable code, and
refuses the route whether the engine exited nonzero (``GRT-0116``) or was
allowed to continue (``route_allow_congestion``).

These tests stub OpenROAD and write synthetic reports; the real engine on
the committed macro fixture is ``test_place_and_route_blocked_gcell_live.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route, place_and_route_resume
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_reports import parse_congestion_report_records
from klayout_tools.place_and_route_route_overflow import (
    BLOCKED_GCELL_CODE,
    blocked_gcell_failure,
    blocked_gcell_hint,
    blocked_gcell_segments,
)
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _write,
)
from test_place_and_route_grt_0116_hint import _congestion_report_path
from test_place_and_route_resume import _record_stage_runs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: The one ordinary-overflow record ``_BLOCKED_REPORT`` ends with.
_ORDINARY_RECORD = (
    "violation type: Horizontal congestion\n"
    "    srcs: net:n3\n"
    "    comment: capacity:3 usage:5 congestion:2\n"
    "    bbox = (62.1000, 6.9000) - (69.0000, 13.8000) on Layer -\n"
)

#: Three records in OpenROAD 26Q3-1510-g6cb3f2b704's report format: two on
#: GCell edges with no capacity on any signal routing layer, both inside the
#: 20x20 macro this module places at (0, 30), and one ordinary overflow.
_BLOCKED_REPORT = (
    "violation type: Horizontal congestion\n"
    "    srcs: net:n1\n"
    "    comment: capacity:0 usage:1 congestion:1\n"
    "    bbox = (6.9000, 34.5000) - (13.8000, 41.4000) on Layer -\n"
    "violation type: Vertical congestion\n"
    "    srcs: net:n1 net:n2\n"
    "    comment: capacity:0 usage:2 congestion:2\n"
    "    bbox = (6.9000, 34.5000) - (13.8000, 41.4000) on Layer -\n"
) + _ORDINARY_RECORD

_GRT_OVERFLOW = """\
[INFO GRT-0096] Final congestion report:
Layer     Resource    Demand    Usage (%)    Max H / Max V / Total Congestion
-------------------------------------------------------------------------------
met1              2811         15          0.53%            3 /  0 /  5
met2              2730          0          0.00%             0 /  0 /  0
-------------------------------------------------------------------------------
Total             5541         15          0.27%             3 /  0 /  5

[INFO GRT-0014] Routed nets: 492
"""

_GRT_0116 = (
    _GRT_OVERFLOW + "[ERROR GRT-0116] Global routing finished with congestion.\n"
)

_ZERO = {"edge_count": 0, "overflow_sum": 0, "net_count": 0}
#: The stubbed engine writes no macro pin net record (issue #10486).
_EMPTY_BLOCK = {**_ZERO, "nets": [], "by_macro_edge": None}

_EXPECTED_BLOCK = {
    "edge_count": 2,
    "overflow_sum": 3,
    "net_count": 2,
    "nets": [
        {
            "net": "n1",
            "edge_count": 2,
            "edge_overflow_sum": 3,
            "macros": {"inside_footprint": ["u_blk"], "keepout_band": []},
            "macro_pins": None,
        },
        {
            "net": "n2",
            "edge_count": 1,
            "edge_overflow_sum": 2,
            "macros": {"inside_footprint": ["u_blk"], "keepout_band": []},
            "macro_pins": None,
        },
    ],
    "by_macro_edge": None,
}


def _write_macro_lef(path) -> str:
    """A 20x20 hard macro whose footprint, placed at (0, 30), holds the
    zero-capacity GCells of ``_BLOCKED_REPORT``."""
    return _write(
        path,
        "VERSION 5.7 ;\n"
        "MACRO blk_20x20\n"
        "  CLASS BLOCK ;\n"
        "  SIZE 20.0 BY 20.0 ;\n"
        "  PIN A\n"
        "    DIRECTION INOUT ;\n"
        "    USE SIGNAL ;\n"
        "    PORT\n"
        "      LAYER met1 ;\n"
        "        RECT 0.0 0.0 0.2 0.2 ;\n"
        "    END\n"
        "  END A\n"
        "END blk_20x20\n"
        "END LIBRARY\n",
    )


def _stub_route(monkeypatch, *, returncode, stdout, report_text=None):
    """Floorplan/place/cts succeed through the shared success stub; the route
    stage exits ``returncode`` with ``stdout``, first writing ``report_text``
    where its own script names the report -- what a real run leaves behind."""
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    succeeding = place_and_route.subprocess.run

    def run(cmd, **kwargs):
        completed = succeeding(cmd, **kwargs)
        if cmd[:2] != ["openroad", "-version"] and str(cmd[-1]).endswith("_route.tcl"):
            if report_text is not None:
                report_path = _congestion_report_path(
                    Path(cmd[-1]).read_text(encoding="utf-8")
                )
                assert report_path is not None, "no congestion_report_file in script"
                Path(report_path).write_text(report_text, encoding="utf-8")
            # The engine's own output first: the parsers read the first table.
            return fake_completed(
                returncode=returncode, stdout=stdout + completed.stdout
            )
        return completed

    patch_openroad_run(monkeypatch, run)


def _macro_request(tmp_path, monkeypatch, **overrides):
    _write_macro_lef(tmp_path / "blk_20x20.lef")
    return _setup_success_env(
        tmp_path,
        monkeypatch,
        macros=[
            {"instance": "u_blk", "lef": "blk_20x20.lef", "x_um": 0.0, "y_um": 30.0}
        ],
        **overrides,
    )


# -- offline: the report and the diagnostic block --------------------------- #


def test_report_records_name_the_nets_on_each_gcell_edge(tmp_path):
    report = _write(tmp_path / "rpt", _BLOCKED_REPORT)

    records = parse_congestion_report_records(report, [])

    assert [r["nets"] for r in records] == [["n1"], ["n1", "n2"], ["n3"]]
    assert [(r["capacity"], r["overflow"]) for r in records] == [(0, 1), (0, 2), (3, 2)]


def test_records_without_a_srcs_line_carry_no_nets(tmp_path):
    report = _write(
        tmp_path / "rpt", _ORDINARY_RECORD.replace("    srcs: net:n3\n", "")
    )

    assert parse_congestion_report_records(report, [])[0]["nets"] == []


def test_blocked_segments_count_only_zero_capacity_records(tmp_path):
    report = _write(tmp_path / "rpt", _BLOCKED_REPORT)
    boxes = [
        {
            "instance": "u_blk",
            "footprint": (0.0, 30.0, 20.0, 50.0),
            "margin": {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0},
        }
    ]

    records = parse_congestion_report_records(report, boxes)

    assert [(r["where"], r["macro"]) for r in records][:2] == [
        ("inside_footprint", "u_blk")
    ] * 2
    assert blocked_gcell_segments(records) == _EXPECTED_BLOCK


def test_blocked_segments_without_a_report_or_without_segments(tmp_path):
    assert blocked_gcell_segments([]) == _EMPTY_BLOCK
    report = _write(tmp_path / "rpt", _ORDINARY_RECORD)

    assert (
        blocked_gcell_segments(parse_congestion_report_records(report, []))
        == _EMPTY_BLOCK
    )


def test_blocked_segments_rank_nets_by_overflow_and_cap_the_list():
    records = [
        {
            "capacity": 0,
            "overflow": index,
            "macro": None,
            "layer": None,
            "nets": [f"n{index:02d}"],
        }
        for index in range(1, 26)
    ]

    block = blocked_gcell_segments(records)

    assert (block["edge_count"], block["net_count"]) == (25, 25)
    assert [entry["net"] for entry in block["nets"]] == [
        f"n{index:02d}" for index in range(25, 5, -1)
    ]


def test_hint_names_the_worst_nets_and_their_macro():
    message, code = blocked_gcell_failure(
        "openroad 'route' stage failed",
        {"congestion": {"global_route": {"blocked_gcell_segments": _EXPECTED_BLOCK}}},
    )

    assert code == BLOCKED_GCELL_CODE
    assert message.startswith("openroad 'route' stage failed -- " + BLOCKED_GCELL_CODE)
    assert "2 blocked edge(s), 2 named net(s)" in message
    assert "n1 (2 edge(s), edge overflow 3, inside u_blk)" in message
    assert "n2 (1 edge(s), edge overflow 2, inside u_blk)" in message
    assert "`route_allow_congestion` cannot waive it" in message
    assert "more in" not in message


@pytest.mark.parametrize(("net_count", "extra", "omitted"), [(6, 1, 0), (21, 15, 1)])
def test_hint_counts_detail_and_omitted_nets(tmp_path, net_count, extra, omitted):
    nets = " ".join(f"net:n{i:02}" for i in range(net_count))
    record = _BLOCKED_REPORT.split("violation type: Vertical")[0].replace(
        "net:n1", nets
    )
    report = _write(tmp_path / "rpt", record)
    block = blocked_gcell_segments(parse_congestion_report_records(report, []))

    message = blocked_gcell_hint(block)

    assert block["edge_count"] == 1
    assert f"{net_count} named net(s)" in message
    assert "n04 (" in message and "n05 (" not in message
    assert f"{extra} more in congestion.global_route.blocked_gcell_segments" in message
    if omitted:
        assert f"{omitted} omitted from the detail list" in message
    else:
        assert "omitted" not in message


def test_hint_preserves_footprint_and_keepout_attribution_for_same_net(tmp_path):
    report = _write(
        tmp_path / "rpt",
        _BLOCKED_REPORT.replace(
            "(6.9000, 34.5000) - (13.8000, 41.4000)", "(20, 34) - (24, 41)", 1
        ).replace("net:n1", "net:n1 net:band_only", 1),
    )
    boxes = [
        {
            "instance": "u_blk",
            "footprint": (0, 30, 20, 50),
            "margin": {"left": 0, "right": 5, "bottom": 0, "top": 0},
        }
    ]
    block = blocked_gcell_segments(parse_congestion_report_records(report, boxes))
    n1, n2, band_only = block["nets"]
    assert n1["macros"] == {"inside_footprint": ["u_blk"], "keepout_band": ["u_blk"]}
    assert n2["macros"] == {"inside_footprint": ["u_blk"], "keepout_band": []}
    assert band_only["macros"] == {"inside_footprint": [], "keepout_band": ["u_blk"]}
    message = blocked_gcell_hint(block)
    assert "inside u_blk, in keep-out band of u_blk" in message
    assert (
        "band_only (1 edge(s), edge overflow 1, in keep-out band of u_blk)" in message
    )


@pytest.mark.parametrize("returncode", [0, 1])
def test_layer_scoped_zero_with_usable_over_macro_layer(
    tmp_path, monkeypatch, returncode
):
    record = _BLOCKED_REPORT.split("violation type: Vertical")[0]
    report = record.replace("Layer -", "Layer met1") + record.replace(
        "Layer -", "Layer met3"
    ).replace("capacity:0 usage:1", "capacity:3 usage:4")
    _stub_route(
        monkeypatch,
        returncode=returncode,
        stdout=_GRT_0116 if returncode else _GRT_OVERFLOW,
        report_text=report,
    )
    request = _macro_request(tmp_path, monkeypatch, route_allow_congestion=True)
    if returncode:
        with pytest.raises(PlaceAndRouteError) as info:
            run_place_and_route(request)
        assert info.value.code is None
        congestion = info.value.details["congestion"]
    else:
        result = run_place_and_route(request)
        assert result["status"] == "ok"
        congestion = result["congestion"]
    gr = congestion["global_route"]
    assert [r["layer"] for r in gr["overflow_regions"]] == ["met1", "met3"]
    assert (
        gr["overflow_by_region"]["horizontal"]["inside_footprint"][
            "zero_capacity_tile_count"
        ]
        == 1
    )
    assert gr["blocked_gcell_segments"]["edge_count"] == 0


def test_resume_rechecks_route_from_before_the_blocked_edge_diagnostic(
    tmp_path, monkeypatch
):
    request = _macro_request(
        tmp_path, monkeypatch, route_allow_congestion=True, outputs={"dir": "artifacts"}
    )
    _stub_route(
        monkeypatch, returncode=0, stdout=_GRT_OVERFLOW, report_text=_BLOCKED_REPORT
    )
    # Recreate a successful checkpoint written before the diagnostic existed.
    with monkeypatch.context() as old:
        old.setattr(place_and_route_resume, "_ROUTE_CHECK_VERSION", b"")
        old.setattr(
            place_and_route._route_overflow, "refuse_blocked", lambda *args: None
        )
        run_place_and_route(request)
    path = tmp_path / "artifacts" / "gcd_route.commit.json"
    record = json.loads(path.read_text())
    del record["stage_entry"]["congestion"]["global_route"]["blocked_gcell_segments"]
    path.write_text(json.dumps(record))

    ran = _record_stage_runs(monkeypatch)
    with pytest.raises(PlaceAndRouteError) as info:
        run_place_and_route(request, resume=True)
    assert ran == ["route"]
    assert info.value.code == BLOCKED_GCELL_CODE
    assert (
        info.value.details["congestion"]["global_route"]["blocked_gcell_segments"]
        == _EXPECTED_BLOCK
    )
    assert not path.exists()


def test_no_blocked_segment_leaves_the_failure_untouched():
    for details in (
        None,
        {"congestion": {"global_route": {"blocked_gcell_segments": None}}},
        {"congestion": {"global_route": {"blocked_gcell_segments": _EMPTY_BLOCK}}},
    ):
        assert blocked_gcell_failure("openroad 'route' stage failed", details) == (
            "openroad 'route' stage failed",
            None,
        )


# -- offline: the route stage, stubbed OpenROAD ----------------------------- #


def test_engine_failure_through_a_blocked_macro_is_named_not_plain_overflow(
    tmp_path, monkeypatch
):
    _stub_route(
        monkeypatch,
        returncode=1,
        stdout=_GRT_0116,
        report_text=_BLOCKED_REPORT,
    )
    request_path = _macro_request(tmp_path, monkeypatch)

    with pytest.raises(PlaceAndRouteError) as info:
        run_place_and_route(request_path)

    error = info.value
    assert error.code == BLOCKED_GCELL_CODE
    assert error.args[0].startswith("openroad 'route' stage failed: [ERROR GRT-0116]")
    assert "total overflow 5" in error.args[0]
    # The invocation record the engine wrapper appends comes after the clause.
    clause = error.args[0].index(BLOCKED_GCELL_CODE)
    assert clause > error.args[0].index("total overflow 5")
    assert error.args[0][clause:].startswith(
        BLOCKED_GCELL_CODE + ": 2 blocked edge(s), 2 named net(s)"
    )
    assert "n1 (2 edge(s), edge overflow 3, inside u_blk)" in error.args[0]
    gr = error.details["congestion"]["global_route"]
    assert gr["blocked_gcell_segments"] == _EXPECTED_BLOCK
    assert gr["total_overflow"] == 5
    assert gr["congestion_report_path"].endswith("gcd_route_congestion.rpt")
    assert gr["overflow_regions"][0]["nets"] == ["n1", "n2"]


def test_ordinary_overflow_failure_keeps_its_message_and_has_no_code(
    tmp_path, monkeypatch
):
    _stub_route(
        monkeypatch, returncode=1, stdout=_GRT_0116, report_text=_ORDINARY_RECORD
    )
    request_path = _macro_request(tmp_path, monkeypatch)

    with pytest.raises(PlaceAndRouteError) as info:
        run_place_and_route(request_path)

    error = info.value
    assert error.code is None
    assert BLOCKED_GCELL_CODE not in error.args[0]
    assert "total overflow 5" in error.args[0]
    gr = error.details["congestion"]["global_route"]
    assert gr["blocked_gcell_segments"] == _EMPTY_BLOCK
    assert gr["overflow_by_region"]["horizontal"]["elsewhere"]["overflow_sum"] == 2


def test_route_allow_congestion_cannot_carry_a_route_through_a_blocked_macro(
    tmp_path, monkeypatch
):
    """The engine exits 0 with ``route_allow_congestion``; the stage still
    fails, with the same code and evidence as the ``GRT-0116`` path."""
    _stub_route(
        monkeypatch, returncode=0, stdout=_GRT_OVERFLOW, report_text=_BLOCKED_REPORT
    )
    request_path = _macro_request(tmp_path, monkeypatch, route_allow_congestion=True)

    with pytest.raises(PlaceAndRouteError) as info:
        run_place_and_route(request_path)

    error = info.value
    assert error.code == BLOCKED_GCELL_CODE
    assert error.args[0].startswith(
        "openroad 'route' stage failed: the engine exited 0 but global routing "
        "used 2 fully blocked GCell edge(s) -- " + BLOCKED_GCELL_CODE
    )
    gr = error.details["congestion"]["global_route"]
    assert gr["blocked_gcell_segments"] == _EXPECTED_BLOCK
    assert Path(gr["congestion_report_path"]).is_file()


def test_route_allow_congestion_still_reports_ordinary_overflow(tmp_path, monkeypatch):
    _stub_route(
        monkeypatch, returncode=0, stdout=_GRT_OVERFLOW, report_text=_ORDINARY_RECORD
    )
    request_path = _macro_request(tmp_path, monkeypatch, route_allow_congestion=True)

    report = run_place_and_route(request_path)

    assert report["status"] == "ok"
    gr = report["congestion"]["global_route"]
    assert gr["total_overflow"] == 5
    assert gr["blocked_gcell_segments"] == _EMPTY_BLOCK
    assert gr["overflow_regions"][0]["nets"] == ["n3"]


def test_cli_error_envelope_carries_the_code_and_the_named_nets(
    tmp_path, monkeypatch, capsys
):
    from klayout_tools.cli import main

    _stub_route(
        monkeypatch,
        returncode=1,
        stdout=_GRT_0116,
        report_text=_BLOCKED_REPORT,
    )
    request_path = _macro_request(tmp_path, monkeypatch)

    exit_code = main(["place-and-route", request_path, "--format", "json"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["code"] == BLOCKED_GCELL_CODE
    assert "n1 (2 edge(s), edge overflow 3, inside u_blk)" in error["message"]
    assert (
        error["congestion"]["global_route"]["blocked_gcell_segments"] == _EXPECTED_BLOCK
    )
