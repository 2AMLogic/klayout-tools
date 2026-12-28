"""Sub-metal cuts through device extraction, abstraction and resistance graphs."""

from __future__ import annotations

import json
import re
from functools import partial

import klayout.db as kdb
import pytest

from helpers.gf180mcu_ldmos import make_ldmos_layout
from helpers.parasitics_file_fixtures import curated_document, write_file
from klayout_tools import extract_declared_ports
from klayout_tools.cli import main
from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.parasitics_file import resolve_parasitics_file
from test_extract import _draw_gf180mcu_nmos
from test_extract_resistance_graph_budget import _assert_skipped
from test_extract_resistance_graph_budget import clock as clock
from test_extract_resistance_port_terminals_requests import _sky130_fet
from test_parasitics_file_sub_metals import DIFF_CONTACT, RC, _document


def _replace_gf180_diffusion_contacts(layout):
    """Leave the gate and tap contacts intact."""
    top = layout.top_cell()
    for contact in list(top.shapes(layout.layer(33, 0)).each()):
        box = contact.box
        if box.left >= 0 and box.bottom < 1000:
            for layer in (950, 951, 952):
                top.shapes(layout.layer(layer, 0)).insert(box)
            contact.delete()


@pytest.mark.parametrize(
    "variant", ["plain", "outside", "inside", "ldmos_n", "ldmos_p"]
)
def test_sub_metal_cuts_reach_registered_diffusion_terminals(tmp_path, variant):
    if variant.startswith("ldmos_"):
        layout = make_ldmos_layout(variant[-1])
    else:
        layout = kdb.Layout()
        layout.dbu = 0.001
        top = layout.create_cell("TOP")
        _draw_gf180mcu_nmos(top, layout, 0, "S", "D")
        if variant == "outside":
            top.shapes(layout.layer(12, 0)).insert(kdb.Box(-5000, -5000, -3000, -3000))
        elif variant == "inside":
            top.shapes(layout.layer(12, 0)).insert(kdb.Box(-1000, -1000, 4000, 2000))
    _replace_gf180_diffusion_contacts(layout)
    gds = tmp_path / "gf180.gds"
    layout.write(str(gds))
    level = {
        "name": "local_diffusion",
        "layer": "950/0",
        "cuts": [
            {"name": "down", "layer": "951/0", "joins": "diffusion"},
            {"name": "up", "layer": "952/0", "joins": 0},
        ],
    }
    coeff = write_file(tmp_path, curated_document("gf180mcu", sub_metals=[level]))
    report = run_extract(str(gds), "gf180mcu", parasitics_file=str(coeff))
    assert len(report["devices"]) == 1
    terminals = report["devices"][0]["nets"]
    if variant.startswith("ldmos_"):
        assert (terminals["s"], terminals["d"]) == ("S", "D")
    else:
        assert {terminals["s"], terminals["d"]} == {"S", "D"}


@pytest.mark.parametrize("bridge_in_leaf", [False, True])
def test_abstraction_keeps_sub_metal_routing(tmp_path, bridge_in_leaf):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    leaf = layout.create_cell("LEAF")
    top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
    li1 = layout.layer(67, 20)
    label = layout.layer(67, 5)
    top.shapes(li1).insert(kdb.Box(3000, 0, 4000, 1000))
    top.shapes(label).insert(kdb.Text("PAD", kdb.Trans(3500, 500)))
    leaf.shapes(li1).insert(kdb.Box(0, 0, 1000, 1000))
    leaf.shapes(label).insert(kdb.Text("P", kdb.Trans(500, 500)))
    bridge = leaf if bridge_in_leaf else top
    bridge.shapes(layout.layer(950, 0)).insert(kdb.Box(500, 300, 3500, 700))
    for x in (600, 3200):
        bridge.shapes(layout.layer(951, 0)).insert(kdb.Box(x, 400, x + 100, 600))
    level = {
        "name": "bridge",
        "layer": "950/0",
        "cuts": [{"name": "to_li1", "layer": "951/0", "joins": 0}],
    }
    coeff = write_file(tmp_path, curated_document("sky130", sub_metals=[level]))
    gds = tmp_path / "layout.gds"
    spice = tmp_path / "leaf.spice"
    layout.write(str(gds))
    run_extract(
        str(gds),
        "sky130",
        parasitics_file=str(coeff),
        output=str(spice),
        abstract_cell_patterns=("LEAF",),
    )
    assert "XLEAF_0 PAD LEAF" in spice.read_text().splitlines()


@pytest.mark.parametrize(
    ("joins", "reason"),
    [
        ("poly", "this deck has no diffusion contacts"),
        ("diffusion", "has no contacted source or drain diffusion on this net"),
    ],
)
def test_undrawn_sub_metal_cut_cannot_attach_a_declared_mos_terminal(
    tmp_path, joins, reason
):
    """Ordinary sky130 contacts connect this FET but cannot locate a graph face."""
    level = {
        "name": "local",
        "layer": "950/0",
        "cuts": [{"name": "down", "layer": "951/0", "joins": joins}],
    }
    coeff = write_file(tmp_path, curated_document("sky130", sub_metals=[level]))
    with pytest.raises(ExtractError, match=reason):
        run_extract(
            _sky130_fet(tmp_path),
            "sky130",
            parasitics=True,
            parasitics_file=str(coeff),
            resistance_graph=True,
            resistance_graph_r_cut_ohm=2.0,
            resistance_ports=(
                "name=pad,net=S,layer=metal0,edge=bottom",
                "name=face,net=S,terminals=$1.S",
            ),
        )


@pytest.fixture
def extract_declared_bridge(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    metal = layout.layer(102, 0)
    top.shapes(metal).insert(kdb.DBox(0, 0, 2, 1))
    top.shapes(metal).insert(kdb.DBox(9, 0, 11, 1))
    top.shapes(layout.layer(102, 10)).insert(kdb.DText("BUS", kdb.DTrans(0.5, 0.5)))
    top.shapes(layout.layer(110, 0)).insert(kdb.DBox(1, 0, 10, 1))
    for x in (1.5, 9.2):
        top.shapes(layout.layer(111, 0)).insert(kdb.DBox(x, 0.25, x + 0.3, 0.75))
    level = {
        "name": "bridge",
        "layer": "110/0",
        **RC,
        "cuts": [{"name": "up", "layer": "111/0", "joins": 0}],
    }
    gds = tmp_path / "bridge.gds"
    layout.write(str(gds))
    coeff = write_file(tmp_path, _document(sub_metals=[level]))
    ports = (
        {"name": "left", "net": "BUS", "layer": "metal0", "box": (0, 0, 1, 1)},
        {"name": "right", "net": "BUS", "layer": "metal0", "box": (10, 0, 11, 1)},
    )
    return partial(
        run_extract,
        str(gds),
        None,
        parasitics_file=str(coeff),
        parasitics=True,
        resistance_graph=True,
        resistance_ports=ports,
    )


@pytest.mark.parametrize("cut_override", [None, 0.0, 2.0])
def test_declared_port_resistance_traverses_sub_metal_bridge(
    extract_declared_bridge, cut_override
):
    report = extract_declared_bridge(resistance_graph_r_cut_ohm=cut_override)
    (bus,) = report["parasitics"]["nets"]
    assert bus["net"] == "BUS"
    graph = bus["resistance_graph"]
    if cut_override is None:
        # No price is missing data, never an ideal cut (issue #11529).
        codes = [d["code"] for d in graph["diagnostics"]]
        assert graph["status"] != "ok" and "via_resistance_unknown" in codes
        return
    assert graph["pair_resistance_ohm"][0][1] > 0
    assert graph["pair_cut_resistance_ohm"][0][1] == pytest.approx(2 * cut_override)


def test_declared_bridge_stops_between_sub_metal_cuts(
    extract_declared_bridge, monkeypatch, clock
):
    priced = []

    def slow_price(lower, upper):
        priced.append((lower, upper))
        clock.now += 11.0
        return 2.0

    monkeypatch.setattr(
        extract_declared_ports, "cut_resistance_resolver", lambda *_: slow_price
    )
    report = extract_declared_bridge(resistance_graph_caps={"max_net_seconds": 10})
    (bus,) = report["parasitics"]["nets"]
    assert priced == [("bridge", "metal0")]
    _assert_skipped(bus, 10)


@pytest.mark.parametrize("where", ["layer", "cuts[0].layer"])
@pytest.mark.parametrize("layer", ["102/10", "994/0"])
def test_sub_metal_cannot_reuse_label_or_annotation_layer(tmp_path, where, layer):
    level = dict(DIFF_CONTACT)
    if where == "layer":
        level["layer"] = layer
    else:
        first, second = level["cuts"]
        level["cuts"] = [{**first, "layer": layer}, second]
    path = write_file(tmp_path, _document(sub_metals=[level]))
    with pytest.raises(
        ExtractError, match=re.escape(f"sub_metals[0].{where} is {layer}")
    ):
        resolve_parasitics_file(
            str(path), deck_name=None, deck_options=None, label_layers=None
        )


@pytest.mark.parametrize("deck_name", [None, "sky130"])
def test_label_override_cannot_claim_a_sub_metal_layer(tmp_path, deck_name):
    if deck_name:
        doc = curated_document(deck_name, sub_metals=[DIFF_CONTACT])
    else:
        doc = _document(sub_metals=[DIFF_CONTACT])
    path = write_file(tmp_path, doc)
    with pytest.raises(ExtractError, match=r"sub_metals\[0\]\.layer is 120/0"):
        resolve_parasitics_file(
            str(path),
            deck_name=deck_name,
            deck_options=None,
            label_layers={"metal0": (120, 0)},
        )


def test_curated_label_override_frees_the_previous_layer(tmp_path):
    level = {**DIFF_CONTACT, "layer": "66/5"}
    path = write_file(tmp_path, curated_document("sky130", sub_metals=[level]))
    _, deck = resolve_parasitics_file(
        str(path),
        deck_name="sky130",
        deck_options=None,
        label_layers={"poly": (66, 10)},
    )
    assert deck.poly_label == (66, 10)
    assert deck.sub_metals[0].layer == (66, 5)


@pytest.mark.parametrize(
    ("extra", "key"),
    [
        (
            {"gate_sidewalls": [{"role": 0, "cap_ff_um": 0.2, "lookback_um": 0.05}]},
            "gate_sidewalls",
        ),
        ({"sub_metals": [DIFF_CONTACT]}, "sub_metals[0].cuts[0].joins"),
    ],
)
def test_gate_rows_and_diffusion_cuts_require_mos_layers(tmp_path, extra, key):
    doc = _document(**({"sub_metals": []} | extra))
    doc["layers"].pop("active")
    doc["layers"].pop("nwell")
    path = write_file(tmp_path, doc)
    with pytest.raises(
        ExtractError, match=re.escape(key) + ".*layers.active.*layers.nwell"
    ):
        resolve_parasitics_file(
            str(path), deck_name=None, deck_options=None, label_layers=None
        )


def test_curated_extended_deck_preserves_json_option_error(tmp_path, capsys):
    layout = kdb.Layout()
    layout.create_cell("TOP")
    gds = tmp_path / "layout.gds"
    layout.write(str(gds))
    path = write_file(tmp_path, curated_document("sky130", sub_metals=[DIFF_CONTACT]))
    args = [
        "extract",
        str(gds),
        "--deck",
        "sky130",
        "--deck-option",
        "unknown=1",
        "--format",
        "json",
    ]
    assert main(args) == 1
    expected = json.loads(capsys.readouterr().err)
    assert main([*args, "--parasitics-file", str(path)]) == 1
    assert json.loads(capsys.readouterr().err) == expected


def test_abstracted_poly_pin_connects_at_remote_declared_cut(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.001
    leaf = layout.create_cell("LEAF")
    leaf.shapes(layout.layer(30, 0)).insert(kdb.Box(0, 0, 1000, 500))
    leaf.shapes(layout.layer(30, 10)).insert(kdb.Text("P", 100, 250))
    top = layout.create_cell("TOP")
    top.insert(kdb.CellInstArray(leaf.cell_index(), kdb.Trans()))
    for layer in (950, 951, 952):
        top.shapes(layout.layer(layer, 0)).insert(kdb.Box(900, 100, 1050, 350))
    top.shapes(layout.layer(34, 0)).insert(kdb.Box(850, 0, 1500, 500))
    top.shapes(layout.layer(34, 10)).insert(kdb.Text("PAD", 1250, 250))
    level = {
        "name": "gate_contact",
        "layer": "950/0",
        "cuts": [
            {"name": "down", "layer": "951/0", "joins": "poly"},
            {"name": "up", "layer": "952/0", "joins": 0},
        ],
    }
    gds, spice = tmp_path / "poly.gds", tmp_path / "poly.spice"
    coeff = write_file(tmp_path, curated_document("gf180mcu", sub_metals=[level]))
    layout.write(str(gds))
    run_extract(
        str(gds),
        "gf180mcu",
        parasitics_file=str(coeff),
        output=str(spice),
        abstract_cell_patterns=("LEAF",),
    )
    assert "XLEAF_0 PAD LEAF" in spice.read_text().splitlines()


@pytest.mark.parametrize(
    ("gap", "taper", "lookback", "expected"),
    [
        (0, 0, 0.0, 0.0),
        (20, 0, 0.02, 0.0),
        (20, 0, 0.0201, 0.1),
        (20, 2, 0.0201, 0.005),
    ],
)
def test_named_cross_layer_lookback(tmp_path, gap, taper, lookback, expected):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    # Label the sub-metal through a pad at its far end on metal1.
    top.shapes(layout.layer(120, 0)).insert(kdb.Box(-100, 0, 0, 500))
    top.shapes(layout.layer(122, 0)).insert(kdb.Box(-90, 20, -70, 40))
    top.shapes(layout.layer(103, 0)).insert(kdb.Box(-100, 0, -50, 100))
    top.shapes(layout.layer(103, 10)).insert(kdb.Text("A", -80, 30))
    top.shapes(layout.layer(102, 0)).insert(
        kdb.Polygon(
            [
                kdb.Point(gap, 0),
                kdb.Point(gap + taper, 500),
                kdb.Point(gap + taper + 100, 500),
                kdb.Point(gap + 100, 0),
            ]
        )
    )
    top.shapes(layout.layer(102, 10)).insert(kdb.Text("B", gap + 50, 250))
    level = {**DIFF_CONTACT, "cuts": [{"name": "up", "layer": "122/0", "joins": 1}]}
    doc = _document(
        sub_metals=[level],
        cross_layer_sidewalls=[
            {
                "role_a": "diff_contact",
                "role_b": 0,
                "cap_ff_um": 0.2,
                "lookback_um": lookback,
            }
        ],
    )
    gds = tmp_path / "parallel.gds"
    layout.write(str(gds))
    report = run_extract(
        str(gds),
        None,
        parasitics=True,
        critical_net_all=True,
        parasitics_file=str(write_file(tmp_path, doc)),
    )
    assert report["parasitics"]["cc_count"] == int(expected > 0)
    assert report["parasitics"]["total_coupling_capacitance_ff"] == pytest.approx(
        expected, abs=0.00002
    )


def test_cut_inventory_adds_layers_of_one_type_and_counts_one_sided_cuts(tmp_path):
    from test_parasitics_file_sub_metals import _layout

    layout = _layout()
    shapes = layout.top_cell().shapes(layout.layer(123, 0))
    # The first cut lands on both source conductors. The second lands on the
    # same sub-metal but lies below the end of the labelled metal pad.
    shapes.insert(kdb.Box(140, 380, 200, 440))
    shapes.insert(kdb.Box(140, 100, 200, 120))
    level = {
        **DIFF_CONTACT,
        "cuts": [
            *DIFF_CONTACT["cuts"],
            {"name": "second_up", "layer": "123/0", "joins": 0},
        ],
    }
    # Landings remain physical even when the file omits the level's own R/C.
    for key in RC:
        level.pop(key)
    doc = _document(sub_metals=[level])
    gds = tmp_path / "cuts.gds"
    layout.write(str(gds))
    report = run_extract(
        str(gds), None, parasitics=True, parasitics_file=str(write_file(tmp_path, doc))
    )
    source = next(n for n in report["parasitics"]["nets"] if n["net"] == "S")
    assert source["unlisted_cut_count"] == 1
    assert [
        (cut["lower_role"], cut["upper_role"], cut["cut_count"])
        for cut in source["cut_landings"]
    ] == [("diff_contact", "metal0", 2), ("nfet_sd", "diff_contact", 1)]
