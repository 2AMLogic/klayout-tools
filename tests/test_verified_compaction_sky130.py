"""Real-deck acceptance of opt-in verified compaction (#11307).

The padded SKY130 mixed block of ``tests/test_layout_plan_mixed_sky130_block.py``
-- 6um between the row's groups and a 2um margin above it, far above the
generators' 0.4um clearance -- is compacted through both entry points. Every
published layout is re-checked with the real engines: every net routed, LVS
``match`` against the unchanged reference and zero curated-deck violations.
The rejected-candidate rollback and the channel back-off are driven by an LVS
stand-in that refuses layouts narrower than a chosen width.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import layout_plan_ports, verified_compaction
from klayout_tools.cli import main
from klayout_tools.drc import run_drc
from klayout_tools.economy import economy_report
from klayout_tools.gen_compose import GenComposeError, compose
from klayout_tools.layout_plan import validate_layout_plan
from klayout_tools.layout_plan_execute import (
    LayoutPlanExecuteError,
    execute_layout_plan_document,
    exit_code_for,
)
from klayout_tools.lvs import run_lvs
from test_layout_plan_mixed_sky130_block import _NETLIST, _request

pytestmark = pytest.mark.usefixtures("pdk_isolation")

#: The padded block's bbox: 55.5um x 13.66um.
_BASELINE_WIDTH_UM = 55.5


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    (root / "sky130A" / "libs.tech").mkdir(parents=True)
    return root


def _padded_request(tmp_path, pdk_root):
    """The mixed block with room to shrink."""
    request = _request(tmp_path, pdk_root)
    request["rows"][0]["spacing_um"] = 6.0
    request["rows"][1]["margin_um"] = 2.0
    return request


def _area(response):
    layout = kdb.Layout()
    layout.read(response["gds_path"])
    box = layout.top_cell().bbox()
    return box.width() * box.height() * layout.dbu**2


def _width(response):
    return response["bbox_um"]["x1"] - response["bbox_um"]["x0"]


def _published_verdict(gds):
    """LVS and curated DRC of a written stream through the real engines."""
    reference = _reference()
    report = run_lvs(
        json.dumps({"layout": {"file": gds, "deck": "sky130"}, "reference": reference})
    )
    return (
        report["status"],
        report["body_verification"]["status"],
        run_drc(gds, "sky130")["violation_count"],
    )


def _netlist_spec():
    """The request-shaped reference: ``netlist.path`` plus the reader hints."""
    return {
        "path": str(_NETLIST),
        "top": "glitch_filter",
        "form": "subckt-call",
        "deck": "sky130",
    }


def _reference():
    """The same reference as ``klt lvs`` spells it."""
    spec = _netlist_spec()
    spec["netlist"] = spec.pop("path")
    return spec


def _narrower_than(width_um):
    """An LVS stand-in that rejects every layout narrower than ``width_um``,
    standing in for a candidate whose tighter channels cannot be verified."""

    def lvs(payload):
        layout = kdb.Layout()
        layout.read(json.loads(payload)["layout"]["file"])
        status = (
            "match"
            if layout.top_cell().bbox().width() * layout.dbu >= width_um
            else "mismatch"
        )
        return {"status": status, "body_verification": {"status": "verified"}}

    return lvs


def _gen_compose_request(tmp_path, monkeypatch, pdk_root):
    """The gen-compose request ``layout-plan execute`` builds for the padded
    block, its block streams kept under ``tmp_path`` for a direct replay."""
    captured = {}
    real = layout_plan_ports.compose

    def capture(compose_request, request_dir=None, **kwargs):
        captured.setdefault("request", copy.deepcopy(compose_request))
        return real(compose_request, request_dir, **kwargs)

    monkeypatch.setattr(layout_plan_ports, "compose", capture)
    execute_layout_plan_document(
        _padded_request(tmp_path, pdk_root),
        request_dir=str(tmp_path),
        work_dir=str(tmp_path / "work"),
    )
    request = captured["request"]
    request["netlist"] = _netlist_spec()
    return request


def _assert_economy_paths(block, gds):
    """The reported chains are ``klt economy --critical-paths``'s own, and
    each sums to the tight extent of the published layout."""
    economy = economy_report(gds, top="glitch_filter_0", critical_paths=True)
    paths = economy["critical_paths"]
    assert block["critical_path_x"] == paths["critical_path_x"]
    assert block["critical_path_y"] == paths["critical_path_y"]
    for axis, extent in (("x", "width"), ("y", "height")):
        path = block[f"critical_path_{axis}"]
        assert path["covered_um"] + path["gap_um"] == pytest.approx(path["span_um"])
        assert path["span_um"] == pytest.approx(economy["tight_bbox_um"][extent])


def _compacted_gen_compose_report(tmp_path, pdk_root, monkeypatch, capsys):
    """The padded block compacted through ``klt gen-compose`` itself."""
    request = _gen_compose_request(tmp_path, monkeypatch, pdk_root)
    baseline = compose(copy.deepcopy(request), request_dir=str(tmp_path))
    assert baseline["unrouted_nets"] == []
    assert _width(baseline) == pytest.approx(_BASELINE_WIDTH_UM)
    request["options"] = {
        "cell_name": "glitch_filter_0",
        "output": str(tmp_path / "compact.gds"),
        "compact": True,
    }
    path = tmp_path / "compose.json"
    path.write_text(json.dumps(request))

    assert main(["gen-compose", str(path), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    block = report["compaction"]
    assert (block["status"], block["reason"]) == ("compacted", "")
    assert block["area_before_um2"] == pytest.approx(_area(baseline))
    assert block["area_after_um2"] == pytest.approx(_area(report))
    assert _area(report) < _area(baseline)
    assert block["area_reduction_fraction"] > 0.5
    assert report["gds_path"] == str(tmp_path / "compact.gds")
    assert report["unrouted_nets"] == []
    assert _published_verdict(report["gds_path"]) == ("match", "verified", 0)
    _assert_economy_paths(block, report["gds_path"])

    # The default text output summarises the search.
    assert main(["gen-compose", str(path)]) == 0
    text = capsys.readouterr().out
    assert "compaction:" in text
    assert f"bbox area: {_area(baseline):.6g} -> {_area(report):.6g} um2" in text
    return request, report


def test_opt_in_compaction_shrinks_the_padded_block_and_verifies(tmp_path, pdk_root):
    """The layout-plan entry: ``options.compact: true`` publishes a strictly
    smaller placement that every net still routes on, LVS matches as a
    four-terminal compare and the curated deck passes."""
    request = _padded_request(tmp_path, pdk_root)
    baseline = execute_layout_plan_document(request, request_dir=str(tmp_path))
    baseline_area = _area(baseline)
    assert baseline_area > 55.5 * 13.66  # Routing extends past the placed blocks.
    request["options"]["compact"] = True
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    assert response["unrouted_nets"] == []
    block = response["compaction"]
    assert (block["status"], block["reason"]) == ("compacted", "")
    assert block["area_before_um2"] == pytest.approx(baseline_area)
    assert block["area_after_um2"] == pytest.approx(_area(response))
    assert block["area_reduction_fraction"] == pytest.approx(
        1.0 - block["area_after_um2"] / block["area_before_um2"]
    )
    assert block["area_reduction_fraction"] > 0.5
    assert (block["candidates_rejected"], block["search_steps"]) == (0, 1)
    assert block["rejections"] == []
    assert response["gds_path"] == request["options"]["output"]
    assert _published_verdict(response["gds_path"]) == ("match", "verified", 0)
    _assert_economy_paths(block, response["gds_path"])
    # The reported groups are the published placement: 6um gaps became the
    # generators' clearance, and the tie rings left their padded row.
    offsets = {group["id"]: group["offset_um"] for group in response["device_groups"]}
    assert offsets["c1"]["x"] == pytest.approx(8.88)
    assert offsets["vdd_ring"]["y"] < 8.02
    assert _width(response) == pytest.approx(28.63)


def test_rejected_candidates_roll_back_to_the_verified_baseline(
    tmp_path, pdk_root, monkeypatch
):
    """No candidate is published on trust: when every smaller layout fails
    verification, the written stream is the baseline's own bytes, unchanged."""
    monkeypatch.setattr(
        verified_compaction, "run_lvs", _narrower_than(_BASELINE_WIDTH_UM)
    )
    expected = execute_layout_plan_document(
        _padded_request(tmp_path, pdk_root), request_dir=str(tmp_path)
    )
    baseline_bytes = Path(expected["gds_path"]).read_bytes()
    baseline_area = _area(expected)
    request = _padded_request(tmp_path, pdk_root)
    request["options"]["output"] = str(tmp_path / "candidate_1.gds")
    request["options"]["compact"] = True
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    block = response["compaction"]
    assert (block["status"], block["reason"]) == ("no_candidate", "rejected")
    assert block["area_reduction_fraction"] == 0.0
    assert (
        block["area_after_um2"]
        == block["area_before_um2"]
        == pytest.approx(baseline_area)
    )
    assert block["candidates_considered"] == block["candidates_rejected"] > 0
    assert block["search_steps"] == verified_compaction.MAX_SEARCH_STEPS
    assert all(
        r.endswith("LVS status is mismatch, not match") for r in block["rejections"]
    )
    assert response["bbox_um"] == expected["bbox_um"]
    assert Path(request["options"]["output"]).read_bytes() == baseline_bytes
    assert _published_verdict(response["gds_path"]) == ("match", "verified", 0)


def test_rejected_channels_back_off_to_the_smallest_verified_gaps(
    tmp_path, pdk_root, monkeypatch
):
    """A layout under 34um wide does not verify: the minimum floors are
    rejected, the back-off bisects the channel range and keeps the smallest
    layout that passed, which the real engines then confirm."""
    monkeypatch.setattr(verified_compaction, "run_lvs", _narrower_than(34.0))
    request = _padded_request(tmp_path, pdk_root)
    request["options"]["compact"] = True
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0
    block = response["compaction"]
    assert (block["status"], block["reason"]) == ("compacted", "")
    assert 34.0 <= _width(response) < _BASELINE_WIDTH_UM
    assert block["area_reduction_fraction"] == pytest.approx(
        1.0 - block["area_after_um2"] / block["area_before_um2"]
    )
    assert block["search_steps"] == verified_compaction.MAX_SEARCH_STEPS
    assert [r.split(":")[0] for r in block["rejections"]][
        0
    ] == "candidate 1 at back-off 0"
    assert _published_verdict(response["gds_path"]) == ("match", "verified", 0)


def test_gen_compose_compaction_verifies_against_the_request_netlist(
    tmp_path, pdk_root, monkeypatch, capsys
):
    """The direct entry: the padded placement as a gen-compose request with
    ``options.compact: true`` and a top-level ``netlist`` of the ``klt lvs``
    reference shape, through the public CLI."""
    _request, report = _compacted_gen_compose_report(
        tmp_path, pdk_root, monkeypatch, capsys
    )
    assert report["compaction"]["candidates_rejected"] == 0


def test_gen_compose_compaction_of_a_tight_placement_publishes_it_unchanged(
    tmp_path, pdk_root, monkeypatch, capsys
):
    """Opting in again on the compacted explicit origins: nothing is smaller,
    exit 0 with the original geometry byte for byte and no reduction."""
    request, compacted = _compacted_gen_compose_report(
        tmp_path, pdk_root, monkeypatch, capsys
    )
    tight = copy.deepcopy(request)
    tight["placement"]["origins_um"] = {
        block["id"]: block["offset_um"] for block in compacted["blocks"]
    }
    tight["options"] = {
        "cell_name": "glitch_filter_0",
        "output": str(tmp_path / "tight.gds"),
        "compact": True,
    }
    path = tmp_path / "tight.json"
    path.write_text(json.dumps(tight))
    assert main(["gen-compose", str(path), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    block = report["compaction"]
    assert (block["status"], block["reason"]) == ("no_candidate", "already_tight")
    assert block["area_reduction_fraction"] == 0.0
    assert (
        block["area_before_um2"]
        == block["area_after_um2"]
        == pytest.approx(_area(compacted))
    )
    assert (block["candidates_considered"], block["search_steps"]) == (0, 1)
    assert (
        Path(report["gds_path"]).read_bytes()
        == Path(compacted["gds_path"]).read_bytes()
    )
    assert _published_verdict(report["gds_path"]) == ("match", "verified", 0)


def test_compaction_refuses_a_baseline_that_does_not_verify(tmp_path, pdk_root):
    """Opting in against a baseline that is not verified is an error, not a
    published layout: nothing is written to ``options.output``."""
    # A plain-element netlist whose nfet bodies have no tie: the layout routes
    # (exit 0 without compaction) but does not LVS-match its reference.
    netlist = tmp_path / "pair.spice"
    netlist.write_text(
        ".subckt pair A B MID S0\n"
        "M1 MID B S0 S0 nfet L=0.5U W=1U\n"
        "M2 A B MID MID nfet L=0.5U W=1U\n"
        ".ends\n"
    )
    request = {
        "netlist": {"path": str(netlist), "top": "pair"},
        "pdk": {"variant": "sky130A", "root": str(pdk_root)},
        "device_groups": [
            {
                "id": "m1",
                "devices": ["1"],
                "generator": "mos_array",
                "topology": "array",
                "params": {"rows": 1, "cols": 1, "dummy": 0},
            },
            {
                "id": "m2",
                "devices": ["2"],
                "generator": "mos_array",
                "topology": "array",
                "params": {"rows": 1, "cols": 2, "dummy": 0},
            },
        ],
        "rows": [{"order": ["m1", "m2"], "spacing_um": 2.0, "align": "bottom"}],
        "routing": {"layer_role": "metal", "width_um": 0.17},
        "options": {"cell_name": "pair_0", "output": str(tmp_path / "pair_0.gds")},
    }
    assert (
        exit_code_for(execute_layout_plan_document(request, request_dir=str(tmp_path)))
        == 0
    )
    Path(request["options"]["output"]).unlink()
    request["options"]["compact"] = True
    with pytest.raises(LayoutPlanExecuteError, match="LVS status is mismatch"):
        execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert not (tmp_path / "pair_0.gds").exists()

    # A placement-only request leaves every net unrouted by design.
    request = _padded_request(tmp_path, pdk_root)
    request["routing"] = {"enabled": False}
    request["options"]["compact"] = True
    with pytest.raises(
        LayoutPlanExecuteError,
        match=r"does not verify.*unrouted net\(s\).*nothing was routed",
    ):
        execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert not Path(request["options"]["output"]).exists()


def test_gen_compose_compaction_requires_a_reference_netlist(
    tmp_path, pdk_root, monkeypatch
):
    request = _gen_compose_request(tmp_path, monkeypatch, pdk_root)
    del request["netlist"]
    request["options"] = {
        "cell_name": "glitch_filter_0",
        "output": str(tmp_path / "out.gds"),
        "compact": True,
    }
    Path(request["options"]["output"]).write_bytes(b"existing")
    with pytest.raises(GenComposeError, match="requires request.netlist"):
        compose(request, request_dir=str(tmp_path))
    assert Path(request["options"]["output"]).read_bytes() == b"existing"


def test_compaction_disabled_keeps_the_ordinary_output(tmp_path, pdk_root):
    """``compact`` absent and ``compact: false`` write the same bytes and the
    same response; the normalized plan echoes the flag only when declared."""
    plain = _padded_request(tmp_path, pdk_root)
    plain["options"]["output"] = str(tmp_path / "plain.gds")
    off = _padded_request(tmp_path, pdk_root)
    off["options"]["output"] = str(tmp_path / "off.gds")
    off["options"]["compact"] = False
    first = execute_layout_plan_document(plain, request_dir=str(tmp_path))
    second = execute_layout_plan_document(off, request_dir=str(tmp_path))
    first["gds_path"] = second["gds_path"] = "same"
    assert first == second
    assert "compaction" not in first
    assert (
        Path(plain["options"]["output"]).read_bytes()
        == Path(off["options"]["output"]).read_bytes()
    )
    assert (
        "compact"
        not in validate_layout_plan(plain, _digest(plain, tmp_path))["options"]
    )
    assert (
        validate_layout_plan(off, _digest(off, tmp_path))["options"]["compact"] is False
    )
    assert _width(first) == pytest.approx(_BASELINE_WIDTH_UM)


def _digest(request, tmp_path):
    from klayout_tools._paths import resolve_relative
    from klayout_tools.layout_plan_fields import ingest_netlist, parse_netlist

    spec = parse_netlist(request["netlist"])
    return ingest_netlist(spec, resolve_relative(spec["path"], str(tmp_path)))
