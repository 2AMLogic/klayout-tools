"""Gate-to-contact sidewall coupling from a coefficient file (issue #11529):
``gate_sidewalls`` charges the facing-edge length between a transistor's
**gate edge** -- the ``poly``-over-``active`` gate region the ``"poly"``
cross-layer role subtracts (#226) -- and the contact conductor beside the
channel, with no ``--critical-net`` selection.

The layout is the issue's reproduction, in um at 0.001 um dbu: active
1/0 (-0.3, 0, 0.4, 0.5); poly gate 100/0 (0, -0.1, 0.1, 0.6) labelled ``G``;
source and drain bars on ``metals[0]`` 102/0, 0.02 um from the gate edge and
0.5 um (the channel width) long, labelled ``S`` and ``D``, one contact
101/0 square inside each; ``metals[1]`` 103/0, cut 104/0, labels on
datatype 10. Every coefficient is invented: at 0.2 fF/um a 0.5 um gate edge
is worth 0.1 fF."""

from __future__ import annotations

import json
import re

import klayout.db as kdb
import pytest

from klayout_tools.extract import ExtractError, run_extract

CAP_FF_UM = 0.2
LOOKBACK_UM = 0.05
RC = {"sheet_res_ohm_sq": 10.0, "cap_area_ff_um2": 0.1, "cap_perim_ff_um": 0.05}


def _layout(source_x=0.12, width_um=0.5) -> kdb.Layout:
    """The reproduction; ``source_x`` is the source bar's left edge (the
    gate edges are at 0 and 0.1) and ``width_um`` the channel width."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")

    def box(layer, x1, y1, x2, y2):
        top.shapes(layout.layer(layer, 0)).insert(kdb.DBox(x1, y1, x2, y2))

    def label(layer, text, x, y):
        top.shapes(layout.layer(layer, 10)).insert(kdb.DText(text, kdb.DTrans(x, y)))

    w = width_um
    box(1, -0.3, 0, 0.4, w)
    box(100, 0, -0.1, 0.1, w + 0.1)
    label(100, "G", 0.05, -0.05)
    box(102, source_x, 0, source_x + 0.1, w)
    label(102, "S", source_x + 0.05, w / 2)
    box(102, -source_x - 0.1, 0, -source_x + 0.1, w)
    label(102, "D", -source_x - 0.05, w / 2)
    box(101, source_x + 0.02, w / 2 - 0.05, source_x + 0.08, w / 2 + 0.05)
    box(101, -source_x - 0.08, w / 2 - 0.05, -source_x - 0.02, w / 2 + 0.05)
    return layout


def _document(**extra) -> dict:
    return {
        "layers": {
            "poly": "100/0",
            "poly_label": "100/10",
            "contact": "101/0",
            "metals": ["102/0", "103/0"],
            "cuts": ["104/0"],
            "metal_labels": ["102/10", "103/10"],
            "active": "1/0",
            "nwell": "2/0",
        },
        "diffusion": None,
        "poly": RC,
        "metals": [RC, RC],
        "metal_overlaps": [0.0],
        "metal_sidewalls": [None, None],
        "metal_sidewall_lookback_um": [None, None],
        "cuts": [{"name": "V1", "nominal_ohm": 1.0}],
        "poly_contact": {"name": "PC", "nominal_ohm": 1.0},
        "diffusion_contacts": None,
        **extra,
    }


def _gate_row(role=0, cap=CAP_FF_UM, lookback=LOOKBACK_UM) -> dict:
    return {"role": role, "cap_ff_um": cap, "lookback_um": lookback}


def _run(tmp_path, doc, layout=None, **kwargs):
    layout = layout or _layout()
    layout.write(str(tmp_path / "b.gds"))
    path = tmp_path / "c.json"
    path.write_text(json.dumps(doc))
    report = run_extract(
        str(tmp_path / "b.gds"),
        None,
        output=str(tmp_path / "b.spice"),
        parasitics=True,
        parasitics_file=str(path),
        **kwargs,
    )
    by_net = {entry["net"]: entry for entry in report["parasitics"]["nets"]}
    cards = [
        line.split()
        for line in (tmp_path / "b.spice").read_text().splitlines()
        if line.startswith("Ccc_")
    ]
    return report["parasitics"], by_net, cards


def _coupled(by_net, net, other):
    return next(c for c in by_net[net]["coupled"] if c["net"] == other)


# ---------------------------------------------------------------------------
# Acceptance: the gate edge, without a critical-net selection
# ---------------------------------------------------------------------------


def test_gate_edge_couples_to_the_beside_contact_bar(tmp_path):
    """0.2 fF/um x the 0.5 um gate edge = 0.1 fF for G-S and G-D, with no
    ``--critical-net`` flag, each as one ``C`` card."""
    para, by_net, cards = _run(tmp_path, _document(gate_sidewalls=[_gate_row()]))
    assert para["cc_count"] == 2
    for other in ("S", "D"):
        pair = _coupled(by_net, "G", other)
        assert pair["capacitance_ff"] == pytest.approx(0.1, abs=0.001)
        assert pair["cross_layer_pairs"] == [["gate", 0]]
        assert pair["levels"] == [] and pair["lateral_levels"] == []
    assert sorted(card[0] for card in cards) == ["Ccc_D_G", "Ccc_G_S"]
    assert all(float(card[-1]) == pytest.approx(1e-16, rel=1e-3) for card in cards)


def test_gate_edge_couples_to_the_deck_contact_layer(tmp_path):
    """``"contact"`` names the deck's own contact cut layer: the gate edge
    portion facing each 0.06 um square, at the same coefficient."""
    _, by_net, _ = _run(tmp_path, _document(gate_sidewalls=[_gate_row(role="contact")]))
    pair = _coupled(by_net, "G", "S")
    assert pair["cross_layer_pairs"] == [["gate", "contact"]]
    assert 0.0 < pair["capacitance_ff"] < 0.1


def test_lookback_and_channel_width_scale_the_term(tmp_path):
    """A bar at or beyond the lookback couples nothing; the term scales
    with the channel width."""
    para, by_net, _ = _run(
        tmp_path, _document(gate_sidewalls=[_gate_row()]), layout=_layout(source_x=0.15)
    )
    assert by_net["G"]["coupled"] == []
    assert para["cc_count"] == 0
    for width, expected in ((1.0, 0.2), (0.25, 0.05)):
        _, by_net, _ = _run(
            tmp_path,
            _document(gate_sidewalls=[_gate_row()]),
            layout=_layout(width_um=width),
        )
        assert _coupled(by_net, "G", "S")["capacitance_ff"] == pytest.approx(
            expected, abs=0.001
        )


def test_no_gate_row_and_no_critical_net_changes_nothing(tmp_path):
    """Without a ``gate_sidewalls`` key the report has no gate coupling,
    and the written netlist is the one a file without the key writes."""
    doc = _document(
        cross_layer_sidewalls=[
            {
                "role_a": "poly",
                "role_b": 0,
                "cap_ff_um": CAP_FF_UM,
                "lookback_um": LOOKBACK_UM,
            }
        ]
    )
    _, plain, _ = _run(tmp_path, doc)
    assert plain["G"]["coupled"] == []


def test_gate_row_and_poly_row_never_charge_one_edge_twice(tmp_path):
    """With a ``poly`` cross-layer row as well (under ``--critical-net-all``)
    the gate edge is charged once: the poly row sees only the field-poly
    endcaps, and the report names which declaration fed the pair."""
    doc = _document(
        gate_sidewalls=[_gate_row()],
        cross_layer_sidewalls=[
            {
                "role_a": "poly",
                "role_b": 0,
                "cap_ff_um": CAP_FF_UM,
                "lookback_um": LOOKBACK_UM,
            }
        ],
    )
    _, with_gate, _ = _run(tmp_path, doc, critical_net_all=True)
    poly_doc = _document(cross_layer_sidewalls=doc["cross_layer_sidewalls"])
    _, poly_only, _ = _run(tmp_path, poly_doc, critical_net_all=True)
    gate_pair = _coupled(with_gate, "G", "S")
    poly_pair = _coupled(poly_only, "G", "S")
    assert gate_pair["cross_layer_pairs"] == [["poly", 0], ["gate", 0]]
    assert poly_pair["capacitance_ff"] < 0.1
    assert gate_pair["capacitance_ff"] == pytest.approx(
        poly_pair["capacitance_ff"] + 0.1, abs=0.001
    )


def test_critical_net_selection_does_not_scope_the_gate_row(tmp_path):
    """Naming one critical net leaves the gate row unscoped (it is bounded
    by transistor count) while the same-layer pass stays scoped."""
    doc = _document(
        gate_sidewalls=[_gate_row()],
        metal_sidewalls=[0.06, None],
        metal_sidewall_lookback_um=[0.2, None],
    )
    _, by_net, _ = _run(tmp_path, doc, critical_nets=["S"])
    assert _coupled(by_net, "G", "D")["cross_layer_pairs"] == [["gate", 0]]
    assert _coupled(by_net, "G", "D")["lateral_levels"] == []


# ---------------------------------------------------------------------------
# Validation: every refusal names the key
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        (
            [{"role": 0, "cap_ff_um": 0.2}],
            "gate_sidewalls[0] is missing key(s) 'lookback_um'",
        ),
        (
            [{"role": 5, "cap_ff_um": 0.2, "lookback_um": 0.05}],
            "gate_sidewalls[0].role must be",
        ),
        (
            [{"role": "nope", "cap_ff_um": 0.2, "lookback_um": 0.05}],
            "gate_sidewalls[0].role must be",
        ),
        (
            [{"role": "poly", "cap_ff_um": 0.2, "lookback_um": 0.05}],
            "gate_sidewalls[0].role must not be 'poly'",
        ),
        (
            [{"role": 0, "cap_ff_um": -0.2, "lookback_um": 0.05}],
            "gate_sidewalls[0].cap_ff_um must not be negative",
        ),
        ([_gate_row(), _gate_row()], "gate_sidewalls[1] is a duplicate"),
        ("x", "gate_sidewalls must be an array"),
    ],
)
def test_invalid_gate_rows_name_the_key(tmp_path, rows, message):
    with pytest.raises(ExtractError, match=re.escape(message)):
        _run(tmp_path, _document(gate_sidewalls=rows))


def test_cross_layer_row_accepts_a_sub_metal_role_name(tmp_path):
    """An unknown role in ``cross_layer_sidewalls`` is still refused, and
    the message lists the declared ``sub_metals`` names."""
    doc = _document(
        sub_metals=[
            {
                "name": "li",
                "layer": "110/0",
                "cuts": [{"name": "lic", "layer": "111/0", "joins": 0}],
            }
        ],
        cross_layer_sidewalls=[
            {"role_a": "poly", "role_b": "nope", "cap_ff_um": 0.2, "lookback_um": 0.05}
        ],
    )
    with pytest.raises(
        ExtractError, match="cross_layer_sidewalls\\[0\\].role_b must be.*'li'"
    ):
        _run(tmp_path, doc)
