"""SPEF annotation of a structural Verilog netlist with a named submodule net."""

from pathlib import Path

from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _LIVE_ONLY,
    _sha256_of,
    _verilog_base_request,
    _write_request,
)
from test_signoff import _grade_sta_item_5

_FIXTURE = Path(__file__).parent / "fixtures" / "sta_netlist_spef"
_CORNERS = ["tt_025C_1v80", "ss_100C_1v60"]


def _run(tmp_path, spef):
    request = _verilog_base_request(
        verilog=str(_FIXTURE / "top.v"),
        spef=spef,
        pdk={"cell_library": "sky130_fd_sc_hd", "corners": _CORNERS},
        constraints={
            "clock_port": "clk",
            "clock_period_ns": 2.0,
            "input_delay_ns": 0.0,
            "output_delay_ns": 0.0,
        },
    )
    return run_sta(
        _write_request(tmp_path / "request.json", request), pdk_variant="sky130A"
    )


@_LIVE_ONLY
def test_netlist_shared_spef_at_each_liberty_corner(tmp_path):
    spef = _FIXTURE / "top.spef"
    report = _run(tmp_path, str(spef))

    assert report["geometry_source"] == "netlist_estimate"
    assert report["clock_mode"] == "ideal"
    assert report["def_path"] is None
    assert report["spef_path"] is not None
    assert report["spef_content_hash"] == _sha256_of(spef)
    assert [row["corner"] for row in report["corners"]] == _CORNERS
    for row in report["corners"]:
        annotation = row["spef_annotation"]
        assert annotation["annotation_complete"] is True, annotation
        assert annotation["delay_changed"] is True
        assert row["electrical_checks"]["parasitics_source"] == "spef"

    item = _grade_sta_item_5(tmp_path, report, require_routed_geometry=True)
    assert item["status"] == "unmet"
    assert item["detail"]["sta_geometry_not_routed"] == {
        "geometry_source": "netlist_estimate"
    }


@_LIVE_ONLY
def test_hierarchical_net_changes_slack_and_annotation_in_matrix(tmp_path):
    # Only the *D_NET name of the internal net differs between nom and max.
    full = _FIXTURE / "top.spef"
    text = full.read_text(encoding="utf-8")
    partial, missed = tmp_path / "partial.spef", tmp_path / "missed.spef"
    partial.write_text(
        text.replace("*D_NET b/mid ", "*D_NET missing "), encoding="utf-8"
    )
    missed.write_text(text.replace("*D_NET ", "*D_NET missing_"), encoding="utf-8")
    spefs = {"max": str(full), "nom": partial.name, "min": missed.name}
    report = _run(tmp_path, spefs)

    assert report["geometry_source"] == "netlist_estimate"
    assert report["spef_path"] is None
    rows = report["corners"]
    assert [(r["corner"], r["interconnect_corner"]) for r in rows] == [
        (corner, axis) for corner in _CORNERS for axis in ("min", "nom", "max")
    ]
    for corner in _CORNERS:
        none, some, all_nets = [r for r in rows if r["corner"] == corner]
        for row, path, count in zip(
            (none, some, all_nets), (missed, partial, full), (0, 2, 3), strict=True
        ):
            assert row["spef_path"] is not None
            assert row["spef_content_hash"] == _sha256_of(path)
            annotation = row["spef_annotation"]
            assert annotation["nets_annotated"] == count
            assert annotation["annotation_complete"] is (count == 3)
            assert annotation["delay_changed"] is (count > 0)
        assert some["spef_annotation"]["design_nets_missing_sample"] == ["b/mid"]
        assert all_nets["worst_slack_ns"] < some["worst_slack_ns"]
