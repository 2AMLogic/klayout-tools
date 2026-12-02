"""Intra-row spacing in `klayout_tools.layout_plan_execute` (#8613): an omitted
``rows[].spacing_um`` no longer places a row's adjacent groups flush at 0.00um
-- each pair's horizontal gap is derived from the two groups' own declared
clearance, mirroring the inter-row ``margin_um`` default (#1170). Split out of
`test_layout_plan_execute.py` to keep it under its file-size ceiling.

Like its siblings, PDK resolution runs against a fabricated open_pdks-layout
install under `tmp_path` -- CI never downloads a real PDK.
"""

from __future__ import annotations

import pytest

from klayout_tools import pdk
from klayout_tools.layout_plan_clearance import group_clearance_um
from klayout_tools.layout_plan_execute import (
    _resolve_placement,
    execute_layout_plan_document,
    exit_code_for,
)
from test_layout_plan_execute import (
    _bbox,
    _geometry_request,
    _make_install,
    _pdk_spec,
    _strip_group,
    _write,
)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root, "sky130A")
    return root


@pytest.fixture()
def empty_netlist(tmp_path):
    return _write(tmp_path, "empty.spice", ".subckt empty\n.ends\n")


# ---------------------------------------------------------------------------
# Intra-row spacing (issue #8613): an omitted `rows[].spacing_um` no longer
# places a row's adjacent groups flush at 0.00um -- each pair's horizontal gap
# is derived from the two groups' own declared clearance, mirroring the
# inter-row `margin_um` default above (#1170).
# ---------------------------------------------------------------------------


def _offsets(response):
    return {g["id"]: g["offset_um"] for g in response["device_groups"]}


@pytest.mark.parametrize(
    ("clearances", "expected_gaps"),
    [
        # Asymmetric neighbours: each pair takes the larger of its two.
        ([0.3, 0.6, 0.2], [0.6, 0.6]),
        # ... without inflating a pair that needs less than its neighbour does.
        ([0.2, 0.2, 0.8], [0.2, 0.8]),
    ],
)
@pytest.mark.parametrize("explicit_null", [False, True], ids=["omitted", "null"])
def test_row_omitted_spacing_um_derives_each_pair_gap(
    tmp_path, pdk_root, empty_netlist, clearances, expected_gaps, explicit_null
):
    ids = ["a", "b", "c"]
    groups = [
        _strip_group(gid, 2.0, 1.0, spacing_um=clearance)
        for gid, clearance in zip(ids, clearances, strict=True)
    ]
    row = {"order": ids, "align": "bottom"}
    if explicit_null:
        # issue #8660: an explicit JSON null is the same request as omitting
        # the key, so it must select the same per-pair derivation.
        row["spacing_um"] = None
    rows = [row]
    request = _geometry_request(tmp_path, pdk_root, empty_netlist, groups, rows)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0

    offsets = _offsets(response)
    assert offsets["a"] == pytest.approx({"x": 0.0, "y": 0.0})
    cursor_x1 = 2.0
    for gid, expected_gap in zip(ids[1:], expected_gaps, strict=True):
        assert offsets[gid]["x"] - cursor_x1 == pytest.approx(expected_gap)
        cursor_x1 = offsets[gid]["x"] + 2.0
    # Every pair now clears both neighbours' declared minimum, so gen_compose's
    # "closer than ... declared drc_hints.min_spacing_um" advisory stays quiet.
    assert not any("closer than" in warning for warning in response["warnings"])


def test_row_omitted_spacing_um_prefers_foreign_clearance_over_intra_array_pitch(
    tmp_path, pdk_root
):
    """A `cap_array` whose `params.spacing_um` is a deliberately wide
    intra-array pitch reports that pitch as `drc_hints.min_spacing_um` (10.0)
    alongside a far smaller `drc_hints.foreign_clearance_um` (0.4). The derived
    row gap must read the foreign clearance -- the same choice
    `gen_compose._declared_clearance_um` makes for its own advisory (#2638) --
    not the pitch, or every neighbour of an array would be pushed 10um away."""
    netlist = _write(
        tmp_path,
        "cappair.spice",
        ".subckt cappair a b vss\n"
        "XC1 a vss sky130_fd_pr__cap_mim_m3_1 W=9 L=9 MF=1 m=1\n"
        "XC2 b vss sky130_fd_pr__cap_mim_m3_1 W=9 L=9 MF=1 m=1\n"
        "XR1 a b vss sky130_fd_pr__res_xhigh_po_1p41 L=3 mult=1 m=1\n"
        ".ends\n",
    )
    request = {
        "netlist": {
            "path": netlist,
            "top": "cappair",
            "form": "subckt-call",
            "deck": "sky130",
        },
        "pdk": _pdk_spec(pdk_root),
        "device_groups": [
            {
                "id": "r1",
                "devices": [{"name": "1", "device_class": "RES_XHIGH_PO"}],
                "generator": "res_array",
                "params": {"num": 1, "dummy": 0},
            },
            {
                "id": "c1",
                "devices": [
                    {"name": "1", "device_class": "SKY130_FD_PR__MODEL__CAP_MIM"},
                    {"name": "2", "device_class": "SKY130_FD_PR__MODEL__CAP_MIM"},
                ],
                "generator": "cap_array",
                "params": {"num": 2, "spacing_um": 10.0},
            },
        ],
        "rows": [{"order": ["r1", "c1"], "align": "bottom"}],
        "options": {"output": str(tmp_path / "cappair.gds")},
    }
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0

    bboxes = {g["id"]: g["bbox_um"] for g in response["device_groups"]}
    gap = bboxes["c1"]["x0"] - bboxes["r1"]["x1"]
    assert gap == pytest.approx(0.4)  # foreign_clearance_um, not the 10.0 pitch
    assert not any("closer than" in warning for warning in response["warnings"])


def test_row_explicit_spacing_um_zero_overrides_derived_default(
    tmp_path, pdk_root, empty_netlist
):
    """An explicit `spacing_um: 0.0` is a deliberate caller choice, distinct
    from leaving it unset, and is honored even when the derived default would
    otherwise separate the pair -- the clearance check stays advisory only
    (#692), never a hard error."""
    groups = [
        _strip_group("a", 2.0, 1.0, spacing_um=0.6),
        _strip_group("b", 2.0, 1.0, spacing_um=0.0),
    ]
    rows = [{"order": ["a", "b"], "spacing_um": 0.0, "align": "bottom"}]
    request = _geometry_request(tmp_path, pdk_root, empty_netlist, groups, rows)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0

    assert _offsets(response)["b"]["x"] == pytest.approx(2.0)  # flush -- no gap
    assert any("closer than" in warning for warning in response["warnings"])


def test_single_group_row_omitted_spacing_um_is_unaffected(
    tmp_path, pdk_root, empty_netlist
):
    """A single-group row has no neighbour to separate, so an omitted
    `spacing_um` must not shift its one group -- regression guard for
    existing single-group rows (issue #8613's acceptance criteria)."""
    groups = [_strip_group("a", 2.0, 1.0, spacing_um=0.6)]
    rows = [{"order": ["a"], "align": "bottom"}]
    request = _geometry_request(tmp_path, pdk_root, empty_netlist, groups, rows)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0

    assert _offsets(response)["a"] == pytest.approx({"x": 0.0, "y": 0.0})


def test_multi_row_omitted_margin_prefers_foreign_clearance_over_intra_array_pitch(
    tmp_path, pdk_root
):
    """The inter-row `margin_um` default (#1170) shares the clearance helper,
    so a wide-pitch array must not inflate the vertical margin either."""
    netlist = _write(
        tmp_path,
        "cappair.spice",
        ".subckt cappair a b vss\n"
        "XC1 a vss sky130_fd_pr__cap_mim_m3_1 W=9 L=9 MF=1 m=1\n"
        "XC2 b vss sky130_fd_pr__cap_mim_m3_1 W=9 L=9 MF=1 m=1\n"
        "XR1 a b vss sky130_fd_pr__res_xhigh_po_1p41 L=3 mult=1 m=1\n"
        ".ends\n",
    )
    request = {
        "netlist": {
            "path": netlist,
            "top": "cappair",
            "form": "subckt-call",
            "deck": "sky130",
        },
        "pdk": _pdk_spec(pdk_root),
        "device_groups": [
            {
                "id": "c1",
                "devices": [
                    {"name": "1", "device_class": "SKY130_FD_PR__MODEL__CAP_MIM"},
                    {"name": "2", "device_class": "SKY130_FD_PR__MODEL__CAP_MIM"},
                ],
                "generator": "cap_array",
                "params": {"num": 2, "spacing_um": 10.0},
            },
            {
                "id": "r1",
                "devices": [{"name": "1", "device_class": "RES_XHIGH_PO"}],
                "generator": "res_array",
                "params": {"num": 1, "dummy": 0},
            },
        ],
        "rows": [
            {"order": ["c1"], "align": "bottom"},
            {"order": ["r1"], "align": "bottom"},
        ],
        "options": {"output": str(tmp_path / "cappair_stack.gds")},
    }
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) == 0

    bboxes = {g["id"]: g["bbox_um"] for g in response["device_groups"]}
    margin = bboxes["r1"]["y0"] - bboxes["c1"]["y1"]
    assert margin == pytest.approx(0.4)  # foreign_clearance_um, not the 10.0 pitch
    assert not any("closer than" in warning for warning in response["warnings"])


def test_group_clearance_um_prefers_foreign_clearance_um():
    # cap_array/res_array (#2638): min_spacing_um is the intra-array pitch and
    # foreign_clearance_um the keep-out from other blocks -- the latter wins.
    assert group_clearance_um(
        {"drc_hints": {"min_spacing_um": 10.0, "foreign_clearance_um": 0.4}}
    ) == pytest.approx(0.4)
    # Pre-#2638 / hand-written reports: fall back to min_spacing_um.
    assert group_clearance_um({"drc_hints": {"min_spacing_um": 0.3}}) == (
        pytest.approx(0.3)
    )
    assert group_clearance_um(
        {"drc_hints": {"min_spacing_um": 0.3, "foreign_clearance_um": "wide"}}
    ) == pytest.approx(0.3)
    # Absent or unusable: "no clearance claimed" (0.0), never an error.
    for report in (
        {},
        {"drc_hints": None},
        {"drc_hints": {"min_spacing_um": "x", "foreign_clearance_um": None}},
        {"drc_hints": {"min_spacing_um": -1.0}},
        {"drc_hints": {"min_spacing_um": float("nan")}},
    ):
        assert group_clearance_um(report) == 0.0


def test_rc_filter_omitted_spacing_um_routes_out(tmp_path, pdk_root):
    """The issue's six-device `rc_filter` reproducer: with `rows[].spacing_um`
    omitted, neighbours in the row sit at their declared 0.40um clearance, the
    per-pair "closer than" advisories are gone, and `OUT` -- whose only
    rejection was the 0um inter-block channel -- routes. (`VSS` stays unrouted
    on the separate #1895 from-behind class, which is out of scope here.)"""
    netlist = _write(
        tmp_path,
        "rc_filter.spice",
        ".subckt rc_filter in vdd vss out\n"
        "XR1 n1 in vss sky130_fd_pr__res_xhigh_po_1p41 L=3 mult=1 m=1\n"
        "XC1 n1 vss sky130_fd_pr__cap_mim_m3_1 W=9 L=9 MF=1 m=1\n"
        "XM1 n2 n1 vdd vdd sky130_fd_pr__pfet_g5v0d10v5 L=0.5 W=2 nf=1\n"
        "XM2 n2 n1 vss vss sky130_fd_pr__nfet_g5v0d10v5 L=0.5 W=1 nf=1\n"
        "XM3 out n2 vdd vdd sky130_fd_pr__pfet_g5v0d10v5 L=0.5 W=2 nf=1\n"
        "XM4 out n2 vss vss sky130_fd_pr__nfet_g5v0d10v5 L=0.5 W=1 nf=1\n"
        ".ends\n",
    )

    def mos(group_id, name, device_class):
        return {
            "id": group_id,
            "devices": [{"name": name, "device_class": device_class}],
            "generator": "mos_array",
            "topology": "array",
            "params": {"rows": 1, "cols": 1, "dummy": 0},
        }

    request = {
        "netlist": {
            "path": netlist,
            "top": "rc_filter",
            "form": "subckt-call",
            "deck": "sky130",
        },
        "pdk": _pdk_spec(pdk_root),
        "device_groups": [
            {
                "id": "r1",
                "devices": [{"name": "1", "device_class": "RES_XHIGH_PO"}],
                "generator": "res_array",
                "params": {"num": 1, "dummy": 0},
            },
            {
                "id": "c1",
                "devices": [
                    {"name": "1", "device_class": "SKY130_FD_PR__MODEL__CAP_MIM"}
                ],
                "generator": "cap_array",
                "params": {"num": 1},
            },
            mos("p1", "1", "PFET"),
            mos("n2", "2", "NFET"),
            mos("p3", "3", "PFET"),
            mos("n4", "4", "NFET"),
        ],
        "rows": [{"order": ["r1", "c1", "p1", "n2", "p3", "n4"], "align": "bottom"}],
        "options": {
            "cell_name": "rc_filter",
            "output": str(tmp_path / "rc_filter.gds"),
        },
    }
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert exit_code_for(response) != 1

    assert not any("closer than" in warning for warning in response["warnings"])
    assert "OUT" not in response["unrouted_nets"]
    assert not any(
        "gap between blocks is only 0um" in entry["reason"]
        for entry in response["unrouted_reasons"]
    )


def test_resolve_placement_derives_each_pair_gap_from_the_clearance_map():
    # issue #8613: `spacing_um: None` derives every adjacent pair's gap as the
    # larger of the two groups' declared clearance, pair by pair -- not a
    # row-wide uniform inflation.
    offsets, warnings = _resolve_placement(
        [{"order": ["a", "b", "c"], "spacing_um": None, "align": "bottom"}],
        [],
        {k: _bbox(2.0) for k in ("a", "b", "c")},
        {"a", "b", "c"},
        {"a": 0.2, "b": 0.2, "c": 0.8},
    )
    assert offsets["a"] == pytest.approx({"x": 0.0, "y": 0.0})
    assert offsets["b"]["x"] == pytest.approx(2.2)  # max(0.2, 0.2)
    assert offsets["c"]["x"] == pytest.approx(5.0)  # 2.2 + 2.0 + max(0.2, 0.8)
    assert warnings == []


def test_resolve_placement_derived_spacing_snaps_up_as_a_lower_bound():
    widths = {"a": 1.003, "b": 1.001, "c": 1.002}
    clearances = {"a": 0.101, "b": 0.103, "c": 0.102}
    offsets, _ = _resolve_placement(
        [{"order": ["a", "b", "c"], "spacing_um": None, "align": "bottom"}],
        [],
        {k: _bbox(w) for k, w in widths.items()},
        set(widths),
        clearances,
        0.005,
    )
    for left, right in (("a", "b"), ("b", "c")):
        gap = offsets[right]["x"] - (offsets[left]["x"] + widths[left])
        assert gap >= max(clearances[left], clearances[right]) - 1e-6
    for offset in offsets.values():
        for value in offset.values():
            assert round(value / 0.005) * 0.005 == pytest.approx(value, abs=1e-9)
