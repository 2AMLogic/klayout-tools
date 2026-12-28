"""Electrical contact at label-derived ladder pads in the composed GDS."""

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.drc import run_drc
from test_gen_compose_pad_block_contact import (
    LI1,
    LI1_PIN,
    MCON,
    MET1,
    MET1_PIN,
    MET3,
    _labelled_request,
    _refusal,
    _routed_labels,
    _run_labelled,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")


def _read_cell(request, index):
    spec = request["blocks"][index]["cell"]
    layout = kdb.Layout()
    layout.read(spec["gds_path"])
    return layout, layout.cell(spec["cell_name"]), spec


@pytest.mark.parametrize("edge_dbu, crossing", [(2441, True), (2442, False)])
def test_scaled_child_ladder_contact_on_the_writer_grid(tmp_path, edge_dbu, crossing):
    request = _labelled_request(tmp_path, b_box=(0, 1.22, 4, 1.35), u2_dbu=0.0005)
    layout, top, spec = _read_cell(request, 0)
    layer = layout.layer(*MET1)
    top.shapes(layer).clear()
    child = layout.create_cell("child")
    child.shapes(layer).insert(kdb.Box(0, edge_dbu, 8000, 2700))
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.ICplxTrans(0.5)))
    layout.write(spec["gds_path"])
    request["routing"]["landing_pad_size_um"] = 0.501

    result, extracted = _run_labelled(tmp_path, request)
    if crossing:
        assert "foreign port 'u1.B'" in _refusal(result)
        assert "B" not in _routed_labels(extracted)
    else:
        assert result["nets"][0]["routed"]
        assert _routed_labels(extracted) == {"A", "Y"}


@pytest.mark.parametrize("labelled", [False, True])
def test_foreign_strip_allows_a_safe_plane_climb(tmp_path, labelled):
    request = _labelled_request(tmp_path, b_label=labelled)
    for index in range(2):
        layout, _top, spec = _read_cell(request, index)
        for source, target in (
            (MET1, (69, 20)),
            (MET1_PIN, (69, 5)),
            (LI1, MET3),
            (LI1_PIN, (70, 5)),
        ):
            layout.swap_layers(layout.layer(*source), layout.layer(*target))
        spec["ports_from_labels"]["layers"] = [
            {"layer": {67: 70, 68: 69}[layer["layer"]], "datatype": 5}
            for layer in spec["ports_from_labels"]["layers"]
        ]
        layout.write(spec["gds_path"])
    request["routing"]["layer_role"] = "metal2"

    result, extracted = _run_labelled(tmp_path, request)
    assert result["nets"][0]["routed"]
    assert not result["unrouted_nets"]
    assert _routed_labels(extracted) == {"A", "Y"}
    # B has no label in one control. Inspect the actual GDS for both: the
    # successful retry drew no ladder pad on the crossing strip's plane.
    layout = kdb.Layout()
    layout.read(request["options"]["output"])
    assert layout.top_cell().shapes(layout.layer(69, 20)).is_empty()


def test_contacted_net_has_its_label_on_another_layer(tmp_path):
    request = _labelled_request(
        tmp_path,
        extra=[(LI1, (3, 0.9, 4, 1.04)), (MCON, (3.4, 0.92, 3.6, 1.02))],
    )
    layout, top, spec = _read_cell(request, 0)
    top.shapes(layout.layer(*MET1_PIN)).clear()
    top.shapes(layout.layer(*LI1_PIN)).insert(kdb.DText("B", 3.5, 0.97))
    layout.write(spec["gds_path"])

    result, extracted = _run_labelled(tmp_path, request)
    reason = _refusal(result)
    assert "foreign port 'u1.B'" in reason and "layer (68, 20)" in reason
    assert "B" not in _routed_labels(extracted)


@pytest.mark.parametrize("crossing", [True, False])
@pytest.mark.parametrize(
    "hand_xy",
    [(0.5, 0.5), (1, 0.97), (0.5, 2.5)],
    ids=["same-conductor", "coincident", "separate-conductor"],
)
def test_derived_ladder_on_block_with_a_same_net_manual_port(
    tmp_path, crossing, hand_xy
):
    box = (0, 0.9, 4, 1.04) if crossing else (0, 1.5, 4, 1.64)
    request = _labelled_request(tmp_path, b_box=box, extra=[(LI1, (0, 2.3, 1, 2.7))])
    request["blocks"][0]["cell"]["ports"] = [
        {
            "name": "H",
            "x_um": hand_xy[0],
            "y_um": hand_xy[1],
            "width_um": 0.3,
            "direction_deg": 0,
            "layer": {"layer": 67, "datatype": 20},
        }
    ]
    request["connectivity"][0]["pins"].append({"block": "u1", "port": "H"})

    result, extracted = _run_labelled(tmp_path, request)
    if crossing:
        assert "foreign port 'u1.B'" in _refusal(result)
        assert "B" not in _routed_labels(extracted)
    else:
        assert _routed_labels(extracted) == {"A", "Y"}
        assert "B" not in _routed_labels(extracted)
        if hand_xy == (0.5, 0.5):
            # H's ladder pads sit 0.01um from A's on every metal of the
            # stack: one net, so no foreign contact to refuse, but a real
            # `met1..3.space.1` gap the leg that reaches H is declined for
            # (#9156). H lies on A's own conductor, so the net is connected.
            leg = next(
                leg
                for leg in result["nets"][0]["legs"]
                if not leg["routed"] and "earlier leg of this same net" in leg["reason"]
            )
            assert "0.01um gap" in leg["reason"]
            assert run_drc(request["options"]["output"], "sky130")["status"] == "clean"
        else:
            assert result["nets"][0]["routed"]


def test_writer_grid_keeps_a_cut_separate_from_the_foreign_strip(tmp_path):
    request = _labelled_request(tmp_path, u2_dbu=0.00025)
    layout, top, spec = _read_cell(request, 0)
    # The cut connects to A's li1. Its lower edge at 1.04025 um rounds
    # onto B's met1 edge at 1.040 on the source grid, only.
    child = layout.create_cell("cut")
    child.shapes(layout.layer(*MCON)).insert(kdb.Box(6000, 4161, 6680, 4600))
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.ICplxTrans(0.25)))
    layout.write(spec["gds_path"])

    result, extracted = _run_labelled(tmp_path, request)
    assert "foreign port 'u1.B'" in _refusal(result)
    assert "B" not in _routed_labels(extracted)
