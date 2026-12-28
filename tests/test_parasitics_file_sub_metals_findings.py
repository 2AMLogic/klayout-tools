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


@pytest.mark.parametrize("mode", ["dangling", "landed"])
def test_sub_metal_diffusion_requires_a_two_sided_landing(tmp_path, mode):
    from klayout_tools.extract import ExtractError
    from test_extract_resistance_port_terminals_requests import _sky130_fet

    gds = _sky130_fet(tmp_path)
    layout = kdb.Layout()
    layout.read(gds)
    level = {
        "name": "local",
        "layer": "950/0",
        "sheet_res_ohm_sq": 10,
        "cap_area_ff_um2": 0,
        "cap_perim_ff_um": 0,
        "cuts": [
            {"name": "down", "layer": "951/0", "joins": "diffusion"},
            {"name": "up", "layer": "952/0", "joins": 0},
        ],
    }
    coeff = write_file(tmp_path, curated_document("sky130", sub_metals=[level]))
    output = tmp_path / "fet.spice"

    def extract(**kwargs):
        return run_extract(
            gds,
            "sky130",
            output=str(output),
            parasitics=True,
            parasitics_file=str(coeff),
            resistance_graph=True,
            resistance_graph_r_cut_ohm=2,
            **kwargs,
        )

    extract(emit_selected_resistance=True)
    baseline = next(
        line for line in output.read_text().splitlines() if line.startswith("RS_t0 ")
    )

    _box(layout, 951, 0.8, 0.4, 0.9, 0.5)
    if mode == "landed":
        _box(layout, 950, 0.45, 0.35, 0.95, 0.55)
        _box(layout, 952, 0.47, 0.4, 0.54, 0.5)
    layout.write(gds)

    report = extract(emit_selected_resistance=True)
    source = next(net for net in report["parasitics"]["nets"] if net["net"] == "S")
    graph = source["resistance_graph"]
    port_options = {
        "resistance_ports": [
            "name=s,net=S,layer=metal0,edge=bottom",
            "name=device,net=S,terminals=$1.S",
        ]
    }
    if mode == "dangling":
        assert baseline in output.read_text().splitlines()
        assert source["unlisted_cut_count"] == 1
        assert graph["resistance_source"] == "legacy"
        with pytest.raises(
            ExtractError, match="has no contacted source or drain diffusion"
        ):
            extract(**port_options)
    else:
        assert graph["resistance_source"] == "graph"
        assert graph["selected_resistance_ohm"] > 4
        assert len(graph["terminals"]) == 2
        assert any(name.startswith("device@") for name in graph["terminals"])
        assert any(name.startswith("pin:S@") for name in graph["terminals"])
        declared = extract(**port_options)
        source = next(
            net for net in declared["parasitics"]["nets"] if net["net"] == "S"
        )
        assert (
            source["resistance_graph"]["resistance_source_reason"] == "declared_ports"
        )


def test_isolated_body_pair_reaches_report_spef_and_merged_pex(tmp_path):
    from test_extract_flavour_isolated_body import _three_unit_layout

    layout = _three_unit_layout((False, False, False), (None, None))
    for layer, box in (
        # Connect the first gate to the first well's tap.
        (33, (-670, -550, -530, -250)),
        (34, (-700, -500, -500, 1150)),
        (34, (-700, 1040, 1100, 1150)),
        (33, (900, 1060, 1080, 1140)),
        # Connect the bar 20 nm from the gate to the second well's tap.
        (34, (19350, -850, 19450, -220)),
        (34, (1220, -850, 19450, -750)),
        (34, (1220, -850, 1320, 1000)),
    ):
        layout.top_cell().shapes(layout.layer(layer, 0)).insert(kdb.Box(*box))
    gds = tmp_path / "wells.gds"
    layout.write(str(gds))
    coeff = write_file(
        tmp_path,
        curated_document(
            "gf180mcu",
            gate_sidewalls=[
                {"role": 0, "cap_ff_um": 0.2, "lookback_um": 0.05},
            ],
        ),
    )
    spice, spef = tmp_path / "wells.spice", tmp_path / "wells.spef"
    report = run_extract(
        str(gds),
        "gf180mcu",
        output=str(spice),
        spef_output=str(spef),
        declared_pins=frozenset({"D0", "S0"}),
        parasitics=True,
        parasitics_file=str(coeff),
    )
    first, second = "vsubs_iso0", "vsubs_iso1"
    para = report["parasitics"]
    assert para["cc_count"] == 1
    assert f"Ccc_{first}_{second} {first} {second} 2e-16" in spice.read_text()
    rows = {row["net"]: row for row in para["nets"]}
    for a, b in ((first, second), (second, first)):
        row = rows[a]
        assert row["resistance_ohm"] == row["capacitance_ff"] == 0.0
        (pair,) = row["coupled"]
        assert pair["net_id"] == rows[b]["net_id"]
        assert pair["net"] == b
        assert pair["capacitance_ff"] == pytest.approx(0.2)
    contents = spef.read_text()
    assert f"*D_NET {first} " in contents and f"*D_NET {second} " in contents
    caps = [
        fields[1:]
        for line in contents.splitlines()
        if len(fields := line.split()) == 4
        and fields[0].isdigit()
        and fields[1].startswith(first)
        and fields[2].startswith(second)
    ]
    assert caps == [[f"{first}:1", f"{second}:1", "0.200000"]]

    merged = tmp_path / "merged.spice"
    merged.write_text(".SUBCKT TOP bodyA bodyB\n.ENDS TOP\n")
    block = {
        "matched": [
            {"cluster_id": rows[name]["net_id"], "runset": node, "curated": name}
            for name, node in ((first, "bodyA"), (second, "bodyB"))
        ],
        "unmatched_runset_nets": [],
        "unmatched_curated_clusters": [],
        "disagreements": [],
    }
    # Another island with the same display name must not make this ID pair
    # ambiguous in the merge.
    curated_nets = report["nets"]
    duplicate_id = max(net["net_id"] for net in curated_nets) + 1
    assert (
        merge_parasitics(
            str(merged),
            top="TOP",
            all_runset_nets=["bodyA", "bodyB"],
            curated_nets=[*curated_nets, {"name": second, "net_id": duplicate_id}],
            substrate="vsubs",
            parasitics=para,
            deck_name="gf180mcu",
            report_block=block,
            renames={},
        )
        == 1
    )
    assert "CbodyA_bodyB_plcc bodyA bodyB 2e-16" in merged.read_text()
    assert block["omitted_couplings"] == []
