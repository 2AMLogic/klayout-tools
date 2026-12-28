"""Conductor levels below ``metals[0]`` from a coefficient file (issue
#11529): ``sub_metals`` binds each level to a layer, gives it R and C, and
names the cut layers that join it to ``poly``, the MOS source/drain regions,
a ``metals`` index or another level. Each level is a coupling role.

The layout, in um at 0.001 um dbu, is the issue's reproduction with two
contact levels: the gate (poly 100/0, labelled ``G``) lands through a
``plicon`` cut 111/0 on the ``gate_contact`` conductor 110/0, which lands
through ``gup`` 112/0 on ``metals[0]`` 102/0; each source/drain bar is a
``diff_contact`` conductor 120/0 (the coupling role), landed on the
source/drain region through ``dlicon`` 121/0 and on ``metals[0]`` through
``dup`` 122/0, labelled ``S`` and ``D``. Every coefficient is invented."""

from __future__ import annotations

import json
import re

import klayout.db as kdb
import pytest

from klayout_tools.extract import ExtractError, run_extract

RC = {"sheet_res_ohm_sq": 10.0, "cap_area_ff_um2": 0.1, "cap_perim_ff_um": 0.05}
GATE_CONTACT = {
    "name": "gate_contact",
    "layer": "110/0",
    **RC,
    "cuts": [
        {"name": "plicon", "layer": "111/0", "joins": "poly"},
        {"name": "gup", "layer": "112/0", "joins": 0},
    ],
}
DIFF_CONTACT = {
    "name": "diff_contact",
    "layer": "120/0",
    **RC,
    "cuts": [
        {"name": "dlicon", "layer": "121/0", "joins": "diffusion"},
        {"name": "dup", "layer": "122/0", "joins": 0},
    ],
}


def _layout() -> kdb.Layout:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")

    def box(layer, x1, y1, x2, y2):
        top.shapes(layout.layer(layer, 0)).insert(kdb.DBox(x1, y1, x2, y2))

    def label(layer, text, x, y):
        top.shapes(layout.layer(layer, 10)).insert(kdb.DText(text, kdb.DTrans(x, y)))

    box(1, -0.3, 0, 0.4, 0.5)
    box(100, 0, -0.1, 0.1, 0.7)
    # Gate: poly -> plicon -> gate_contact -> gup -> metals[0] (label G).
    box(111, 0.0, 0.52, 0.1, 0.6)
    box(110, 0.0, 0.5, 0.1, 0.7)
    box(112, 0.0, 0.6, 0.1, 0.68)
    box(102, 0.0, 0.54, 0.3, 0.7)
    label(102, "G", 0.2, 0.62)
    for name, sign in (("S", 1), ("D", -1)):
        x0 = 0.12 if sign > 0 else -0.22
        box(120, x0, 0, x0 + 0.1, 0.5)
        box(121, x0 + 0.02, 0.2, x0 + 0.08, 0.3)
        box(122, x0 + 0.02, 0.38, x0 + 0.08, 0.44)
        box(102, x0, 0.3, x0 + 0.1, 0.5)
        label(102, name, x0 + 0.05, 0.4)
    return layout


def _document(**extra) -> dict:
    return {
        "layers": {
            "poly": "100/0",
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
        "sub_metals": [GATE_CONTACT, DIFF_CONTACT],
        **extra,
    }


def _run(tmp_path, doc, deck=None, **kwargs):
    layout = _layout()
    layout.write(str(tmp_path / "s.gds"))
    path = tmp_path / "s.json"
    path.write_text(json.dumps(doc))
    report = run_extract(
        str(tmp_path / "s.gds"),
        deck,
        output=str(tmp_path / "s.spice"),
        parasitics=True,
        parasitics_file=str(path),
        **kwargs,
    )
    by_net = {entry["net"]: entry for entry in report["parasitics"]["nets"]}
    return report, by_net


def test_levels_join_devices_to_the_first_metal(tmp_path):
    """The gate reaches ``metals[0]`` through ``gate_contact``, each
    source/drain through ``diff_contact``: three nets, one nfet, and no
    ``sub_metals`` layer reported as ignored."""
    report, by_net = _run(tmp_path, _document())
    assert sorted(by_net) == ["D", "G", "S"]
    assert [d["class"] for d in report["devices"]] == ["nfet"]
    assert report["ignored_layers"] == []
    assert [b["layer"] for b in by_net["G"]["by_layer"]] == [
        "poly",
        "gate_contact",
        "metal0",
    ]
    assert [b["layer"] for b in by_net["S"]["by_layer"]] == ["diff_contact", "metal0"]


def test_level_ground_rc_comes_from_its_coefficients(tmp_path):
    """``gate_contact`` is one 0.1 x 0.2 um square: 2 squares x 10 ohm/sq
    series R, and (0.02 x 0.1 + 0.6 x 0.05) fF to ground."""
    _, by_net = _run(tmp_path, _document())
    entry = next(b for b in by_net["G"]["by_layer"] if b["layer"] == "gate_contact")
    assert entry["resistance_ohm"] == pytest.approx(20.0, rel=1e-5)
    assert entry["capacitance_ff"] == pytest.approx(0.02 * 0.1 + 0.6 * 0.05)


def test_each_level_is_a_coupling_role(tmp_path):
    """The gate edge couples to ``diff_contact`` beside the channel (0.1 fF
    at 0.2 fF/um, no critical net), and a cross-layer row names both
    levels."""
    doc = _document(
        gate_sidewalls=[
            {"role": "diff_contact", "cap_ff_um": 0.2, "lookback_um": 0.05}
        ],
        cross_layer_sidewalls=[
            {
                "role_a": "gate_contact",
                "role_b": "diff_contact",
                "cap_ff_um": 0.5,
                "lookback_um": 0.05,
            }
        ],
    )
    report, by_net = _run(tmp_path, doc, critical_net_all=True)
    pair = next(c for c in by_net["G"]["coupled"] if c["net"] == "S")
    assert pair["cross_layer_pairs"] == [
        ["gate", "diff_contact"],
        ["diff_contact", "gate_contact"],
    ]
    assert pair["capacitance_ff"] >= 0.1 - 0.001
    gaps = report["parasitics"]["cross_layer_pairs_without_coefficient"]
    assert all(
        not ({row["role_a"], row["role_b"]} == {"gate_contact", "diff_contact"})
        for row in gaps
    )


def test_a_cut_may_join_another_level(tmp_path):
    """``dup`` joining ``gate_contact`` by name resolves to that level's
    conductor: here no ``gate_contact`` shape sits under a ``dup``, so the
    bars stay on their own unnamed nets while the gate still reaches ``G``."""
    levels = [
        GATE_CONTACT,
        {
            **DIFF_CONTACT,
            "cuts": [
                {"name": "dlicon", "layer": "121/0", "joins": "diffusion"},
                {"name": "dup", "layer": "122/0", "joins": "gate_contact"},
            ],
        },
    ]
    report, by_net = _run(tmp_path, _document(sub_metals=levels))
    assert "G" in by_net and len(report["devices"]) == 1
    unnamed = [k for k in by_net if k.startswith("\\$")]
    assert len(unnamed) == 2  # the two diff_contact bars reach no label


def test_levels_extend_a_curated_deck(tmp_path):
    """With ``--deck`` (no ``layers`` block) the levels still bind: a
    sky130 run with a level joined to ``metals[0]`` extracts cleanly, and
    the level is in ``by_layer`` where it has geometry."""
    from helpers.parasitics_file_fixtures import sky130_document

    level = {
        "name": "li0",
        "layer": "951/0",
        **RC,
        "cuts": [{"name": "li0c", "layer": "950/0", "joins": "poly"}],
    }
    doc = sky130_document(sub_metals=[level])
    doc.pop("layers", None)
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(66, 20)).insert(kdb.DBox(0, 0, 10, 0.2))
    top.shapes(layout.layer(66, 5)).insert(kdb.DText("A", kdb.DTrans(5, 1)))
    top.shapes(layout.layer(951, 0)).insert(kdb.DBox(0, 0.5, 10, 0.7))
    top.shapes(layout.layer(950, 0)).insert(kdb.DBox(0, 0, 1, 0.6))
    layout.write(str(tmp_path / "d.gds"))
    path = tmp_path / "d.json"
    path.write_text(json.dumps(doc))
    report = run_extract(
        str(tmp_path / "d.gds"),
        "sky130",
        output=str(tmp_path / "d.spice"),
        parasitics=True,
        parasitics_file=str(path),
    )
    by_net = {entry["net"]: entry for entry in report["parasitics"]["nets"]}
    assert [b["layer"] for b in by_net["A"]["by_layer"]] == ["poly", "li0"]


@pytest.mark.parametrize(
    ("levels", "message"),
    [
        (
            [{**GATE_CONTACT, "name": "poly"}],
            "sub_metals[0].name must not be the reserved role 'poly'",
        ),
        (
            [GATE_CONTACT, {**DIFF_CONTACT, "name": "gate_contact"}],
            "sub_metals[1].name 'gate_contact' is declared twice",
        ),
        (
            [GATE_CONTACT, {**DIFF_CONTACT, "layer": "110/0"}],
            "sub_metals[1].layer duplicates sub_metals[0].layer on 110/0",
        ),
        (
            [{**GATE_CONTACT, "cuts": []}],
            "sub_metals[0].cuts must be a non-empty array",
        ),
        (
            [{**GATE_CONTACT, "cuts": [{"name": "c", "layer": "111/0", "joins": 9}]}],
            "sub_metals[0].cuts[0].joins must be",
        ),
        (
            [
                {
                    **GATE_CONTACT,
                    "cuts": [{"name": "c", "layer": "111/0", "joins": "nope"}],
                }
            ],
            "sub_metals[0].cuts[0].joins names no level 'nope'",
        ),
        (
            [
                {
                    **GATE_CONTACT,
                    "cuts": [{"name": "c", "layer": "111/0", "joins": "gate_contact"}],
                }
            ],
            "must not name its own level",
        ),
        (
            [
                {
                    **GATE_CONTACT,
                    "cuts": [
                        {"name": "c", "layer": "111/0", "joins": "poly"},
                        {"name": "c", "layer": "112/0", "joins": 0},
                    ],
                }
            ],
            "sub_metals[0].cuts[1].name 'c' is declared twice",
        ),
        (
            [{**GATE_CONTACT, "layer": "100/0"}],
            "sub_metals[0].layer duplicates layers.poly on 100/0",
        ),
        (
            [{**GATE_CONTACT, "cap_perim_ff_um": -1.0}],
            "sub_metals[0].cap_perim_ff_um must not be negative",
        ),
        (
            [{**GATE_CONTACT, "typo": 1}],
            "sub_metals[0] has unknown key(s) 'typo'",
        ),
        (
            [{k: v for k, v in GATE_CONTACT.items() if k != "sheet_res_ohm_sq"}],
            "sub_metals[0] is missing key(s) 'sheet_res_ohm_sq'",
        ),
    ],
)
def test_invalid_levels_name_the_key(tmp_path, levels, message):
    with pytest.raises(
        ExtractError,
        match=re.escape(message),
    ):
        _run(tmp_path, _document(sub_metals=levels))


def test_levels_split_under_parasitics_top_cell_only(tmp_path):
    """``--parasitics-top-cell-only`` masks every level's drawn layer: all
    geometry here is top-cell-drawn, so the top-cell share is the whole."""
    _, by_net = _run(tmp_path, _document(), parasitics_top_cell_only=True)
    gate = by_net["G"]
    assert gate["resistance_ohm_top_cell"] == pytest.approx(gate["resistance_ohm"])
    assert gate["capacitance_ff_top_cell"] == pytest.approx(gate["capacitance_ff"])


def test_roles_without_gate_rows_measure_no_gate_geometry():
    """``measure_coupling_regions`` is a no-op without a gate row, and the
    role builder names a level with no R/C that a cross-layer row uses."""
    from klayout_tools.decks.extraction_sub_metal import SubMetalCut, SubMetalLevel
    from klayout_tools.decks.parasitics import CrossLayerRC, ParasiticsDeck
    from klayout_tools.extract_parasitics import _GroundMeasurements
    from klayout_tools.extract_parasitics_roles import (
        _build_non_metal_roles,
        measure_coupling_regions,
    )

    class _Deck:
        active = (1, 0)
        poly = (100, 0)
        mos_flavours = ()
        sub_metals = (
            SubMetalLevel("li", (110, 0), (SubMetalCut("c", (111, 0), "poly"),)),
        )

    deck = _Deck()
    layer_index = {
        "nfet_sd": 0,
        "pfet_sd": 1,
        "nfet_gate": 2,
        "pfet_gate": 3,
        "poly": 4,
        "sub_metal_level.li": 5,
    }
    parasitics = ParasiticsDeck(
        poly=None,
        cross_layer_sidewalls=(CrossLayerRC("poly", "li", 0.1, 0.1),),
        sub_metals=(None,),
    )
    assert [
        role[0] for role in _build_non_metal_roles(deck, layer_index, parasitics)
    ] == ["poly", "li"]
    state = _GroundMeasurements(num_metals=0)
    measure_coupling_regions(None, None, deck, layer_index, parasitics, state)
    assert state.role_regions == {}


@pytest.fixture(
    params=[False, True], ids=["no_deck_diffusion_price", "priced_deck_contacts"]
)
def diffusion_contact_doc(request):
    prices = {
        role: {"name": role, "nominal_ohm": 7.0} for role in ("nfet_sd", "pfet_sd")
    }
    return _document(diffusion_contacts=prices if request.param else None)


def test_diffusion_cut_connects_device_face_to_its_promoted_pin(
    tmp_path, diffusion_contact_doc
):
    _, by_net = _run(
        tmp_path,
        diffusion_contact_doc,
        resistance_graph=True,
        resistance_graph_r_cut_ohm=2.0,
    )
    for name in ("S", "D"):
        graph = by_net[name]["resistance_graph"]
        face, pin = graph["terminal_details"]
        assert (face["site"], face["roles"]) == ("device_face", ["nfet_sd"])
        assert pin["name"].startswith(f"pin:{name}@")
        assert graph["resistance_source"] == "graph"
        assert graph["pair_cut_resistance_ohm"][0][1] == pytest.approx(4.0)
        assert graph["selected_resistance_ohm"] == graph["pair_resistance_ohm"][0][1]


def test_declared_device_port_reaches_metal_through_both_sub_metal_cuts(
    tmp_path, diffusion_contact_doc
):
    """The metal pad reaches the MOS face only through dlicon and dup."""
    # The symmetric MOS may exchange source and drain during extraction.
    _, nets = _run(tmp_path, diffusion_contact_doc)
    terminal = nets["S"]["terminals"][0]
    selection = f"{terminal['device']}.{terminal['terminal']}"
    ports = [
        "name=pad,net=S,layer=metal0,box=0.12:0.3:0.22:0.5",
        f"name=face,net=S,terminals={selection}",
    ]
    _, nets = _run(
        tmp_path,
        diffusion_contact_doc,
        resistance_graph=True,
        resistance_graph_r_cut_ohm=2.0,
        resistance_ports=ports,
    )
    graph = nets["S"]["resistance_graph"]
    assert graph["status"] == "ok"
    assert graph["terminals"] == ["pad", "face"]
    assert graph["pair_cut_resistance_ohm"][0][1] == pytest.approx(4.0)
    assert graph["pair_resistance_ohm"][0][1] > 4.0


def test_default_cut_inventory_counts_both_declared_cuts(tmp_path):
    _, by_net = _run(tmp_path, _document())
    for name, lower, level in (
        ("G", "poly", "gate_contact"),
        ("S", "nfet_sd", "diff_contact"),
        ("D", "nfet_sd", "diff_contact"),
    ):
        assert by_net[name]["unlisted_cut_count"] == 0
        assert {
            (cut["lower_role"], cut["upper_role"], cut["cut_count"], cut["ohm_per_cut"])
            for cut in by_net[name]["cut_landings"]
        } == {(lower, level, 1, None), (level, "metal0", 1, None)}


def test_sub_metal_port_refusal_identifies_unsupported_layer(tmp_path):
    ports = (
        {"name": "a", "net": "S", "layer": "diff_contact", "edge": "left"},
        {"name": "b", "net": "S", "layer": "metal0", "edge": "right"},
    )
    with pytest.raises(
        ExtractError, match="unsupported measurement port layer 'diff_contact'"
    ):
        _run(tmp_path, _document(), resistance_graph=True, resistance_ports=ports)
