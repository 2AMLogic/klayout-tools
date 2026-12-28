"""Regressions for ``sub_metals`` / ``gate_sidewalls`` (issue #11529): each
result must follow the drawn conductors, not the spelling of a cut layer or a
level name, the net scope or the extraction route. Coefficients are invented."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.gf180mcu_ldmos import make_ldmos_layout
from helpers.parasitics_file_fixtures import curated_document, write_file
from klayout_tools.decks import ParasiticsDeck
from klayout_tools.decks.parasitics import CrossLayerRC
from klayout_tools.extract import run_extract
from klayout_tools.extract_parasitics_cross import compute_cross_layer_coupling
from klayout_tools.pex_merged_leg import merge_parasitics
from test_parasitics_file_sub_metal_integration import (
    _replace_gf180_diffusion_contacts,
)
from test_parasitics_file_sub_metals import GATE_CONTACT, _document, _run


def _box(layout, layer, x1, y1, x2, y2):
    shapes = layout.top_cell().shapes(layout.layer(layer, 0))
    shapes.insert(kdb.DBox(x1, y1, x2, y2))


def _new_layout():
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("TOP")
    return layout


def _extract(tmp_path, layout, level, **kwargs):
    layout.write(str(tmp_path / "f.gds"))
    coeff = write_file(tmp_path, _document(sub_metals=[level]))
    return run_extract(
        str(tmp_path / "f.gds"),
        None,
        output=str(tmp_path / "f.spice"),
        parasitics=True,
        parasitics_file=str(coeff),
        **kwargs,
    )


@pytest.mark.parametrize("variant", ["equivalent_layer", "one_sided_cut"])
def test_strip_resistance_follows_the_interfaces_not_the_cut_layers(tmp_path, variant):
    """A 10 x 1 um strip crossed between its long edges is about 0.1 squares."""
    layout = _new_layout()
    _box(layout, 110, 0, 0, 10, 1)
    for x in (0.0, 4.9, 9.8):
        _box(layout, 111, x, 0, x + 0.2, 0.1)
        upper = 113 if variant == "equivalent_layer" and x == 4.9 else 112
        _box(layout, upper, x, 0.9, x + 0.2, 1.0)
    if variant == "one_sided_cut":
        _box(layout, 112, 4.9, 0.45, 5.1, 0.55)
    _box(layout, 100, 0, -0.5, 10, 0.1)
    _box(layout, 102, 0, 0.9, 10, 1.5)
    layout.top_cell().shapes(layout.layer(102, 10)).insert(
        kdb.DText("A", kdb.DTrans(5.0, 1.2))
    )
    level = {
        **GATE_CONTACT,
        "cuts": [*GATE_CONTACT["cuts"], {"name": "g2", "layer": "113/0", "joins": 0}],
    }
    report = _extract(tmp_path, layout, level, parasitics_top_cell_only=True)
    (net,) = report["parasitics"]["nets"]
    strip = next(b for b in net["by_layer"] if b["layer"] == "gate_contact")
    assert strip["resistance_ohm"] == pytest.approx(1.0, rel=1e-3)
    assert net["resistance_ohm_top_cell"] == pytest.approx(net["resistance_ohm"])


@pytest.mark.parametrize("names", [("aa", "zz"), ("zz", "aa")])
def test_renaming_two_levels_keeps_their_coupling(names):
    long, short = names
    deck = ParasiticsDeck(
        poly=None, cross_layer_sidewalls=(CrossLayerRC("aa", "zz", 0.2, 0.05),)
    )
    cross_ff, _ = compute_cross_layer_coupling(
        [],
        {},
        {"A": 1, "B": 2},
        {"A": "A", "B": "B"},
        deck,
        0.001,
        frozenset({"A"}),
        {
            long: {"A": kdb.Region(kdb.Box(-100, 0, 0, 500))},
            short: {"B": kdb.Region(kdb.Box(20, 200, 120, 300))},
        },
    )
    # The mean of 191.65 nm seen from the long edge and 100 nm from the short.
    assert cross_ff[(1, 2)] == pytest.approx((0.038330 + 0.02) / 2, rel=1e-4)


def test_merged_route_keeps_a_coupling_to_the_substrate_reference(tmp_path):
    netlist = tmp_path / "m.spice"
    netlist.write_text(".SUBCKT TOP D G S\nM1 D G S S nfet\n.ENDS TOP\n")
    names = ("D", "G", "S")
    rows = [
        {
            "net": name,
            "net_id": cluster,
            "resistance_ohm": 0.0,
            "capacitance_ff": 0.0,
            "coupled": [{"net": "S", "capacitance_ff": 0.1}],
        }
        for cluster, name in enumerate(names[:2], start=1)
    ]
    block: dict = {
        "matched": [
            {"cluster_id": i, "runset": n, "curated": n} for i, n in enumerate(names, 1)
        ],
        "unmatched_runset_nets": [],
        "unmatched_curated_clusters": [],
        "disagreements": [],
    }
    merge_parasitics(
        str(netlist),
        top="TOP",
        all_runset_nets=names,
        curated_nets=[{"name": n, "net_id": i} for i, n in enumerate(names, 1)],
        substrate="S",
        parasitics={"nets": rows},
        deck_name="sky130",
        report_block=block,
    )
    assert block["omitted_couplings"] == []
    cards = [line.split() for line in netlist.read_text().splitlines()]
    coupled = {(c[1], c[2]) for c in cards if c and c[0].endswith("_plcc")}
    assert coupled == {("D", "S"), ("G", "S")}


def test_an_unpriced_cut_leaves_the_graph_on_legacy(tmp_path):
    _, by_net = _run(tmp_path, _document(), resistance_graph=True)
    graph = by_net["S"]["resistance_graph"]
    assert graph["resistance_source"] == "legacy"
    assert "via_resistance_unknown" in [d["code"] for d in graph["diagnostics"]]


@pytest.mark.parametrize(
    ("scope", "expected"),
    [(None, True), (("G",), False), (("G", "S"), True)],
)
def test_named_net_scope_covers_the_substrate_end_of_a_gate_pair(
    tmp_path, scope, expected
):
    row = {"role": "diff_contact", "cap_ff_um": 0.2, "lookback_um": 0.05}
    doc = _document(gate_sidewalls=[row])
    doc["layers"]["substrate_net"] = "S"
    _run(tmp_path, doc, parasitics_nets=scope)
    cards = (tmp_path / "s.spice").read_text()
    assert ("Ccc_G_S " in cards) is expected


@pytest.mark.parametrize("polarity", ["n", "p"])
def test_ldmos_inventory_lists_the_diffusion_side_cuts(tmp_path, polarity):
    layout = make_ldmos_layout(polarity)
    _replace_gf180_diffusion_contacts(layout)
    layout.write(str(tmp_path / "l.gds"))
    level = {
        "name": "local_diffusion",
        "layer": "950/0",
        "cuts": [
            {"name": "down", "layer": "951/0", "joins": "diffusion"},
            {"name": "up", "layer": "952/0", "joins": 0},
        ],
    }
    coeff = write_file(tmp_path, curated_document("gf180mcu", sub_metals=[level]))
    report = run_extract(
        str(tmp_path / "l.gds"),
        "gf180mcu",
        output=str(tmp_path / "l.spice"),
        parasitics=True,
        parasitics_file=str(coeff),
    )
    by_net = {entry["net"]: entry for entry in report["parasitics"]["nets"]}
    for name in ("S", "D"):
        assert by_net[name]["unlisted_cut_count"] == 0
        lower = {cut["lower_role"] for cut in by_net[name]["cut_landings"]}
        assert f"{polarity}fet_sd" in lower


def test_black_box_counts_the_levels_it_masks(tmp_path):
    layout = _new_layout()
    for name, x in (("P", 0.0), ("Q", 9.0)):
        _box(layout, 102, x, 0, x + 1, 1)
        _box(layout, 112, x + 0.4, 0.4, x + 0.6, 0.6)
        layout.top_cell().shapes(layout.layer(102, 10)).insert(
            kdb.DText(name, kdb.DTrans(x + 0.2, 0.2))
        )
    _box(layout, 110, 0, 0, 10, 1)
    _box(layout, 994, 4, -1, 6, 2)
    report = _extract(tmp_path, layout, GATE_CONTACT)
    assert sorted(n["net"] for n in report["parasitics"]["nets"]) == ["P", "Q"]
    (region,) = report["black_box_regions"]
    assert region["shapes_excluded"] == 1
