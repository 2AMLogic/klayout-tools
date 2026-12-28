"""Drawn-resistor terminal conventions of the resistance graph (issue #11573).

A sky130 poly resistor's facing heads joined by one li1 strip: the body-edge
convention (``res_generic_po``, whose card has no end term) counts each
head's poly sheet and its licon; the contacted-end convention
(``res_high_po``, whose card carries the model's end term) leaves both to
the device card and keeps only the li1 between the contacted ends. Every
strip is one licon (0.17 um) wide, so the sheet part grows by
``sheet * length / width`` per head and per unit of link, and the per-cut
part is exactly the deck's licons.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.pex import run_pex
from test_extract import _make_pdk_install, _write_gds
from test_extract_resistance_network import _nodal_pair_resistances
from test_extract_resistance_network_fingers import _cards

W = 170  # dbu: every strip is one licon wide
POLY_SHEET = 48.2  # ohm/sq, sky130 PARASITICS.poly
LI1_SHEET = 12.8  # ohm/sq, sky130 PARASITICS.metals[0]
LICON = 152.0  # ohm, sky130 PARASITICS.poly_contact


def _resistor_chain(device_class="res_high_po", *, head=W, gap=1000, third=False):
    """Two (with ``third``, three) sky130 poly resistors with facing heads
    joined by one li1 strip. ``head`` is the poly between a body edge and
    its licon; ``gap`` the li1 between the two licons. Each outer head has a
    labelled li1 pad. The third device hangs above the link."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("CHAIN")
    poly, marker, licon, li, li_lbl = (66, 20), (66, 13), (66, 44), (67, 20), (67, 5)
    rpm, psdm = (86, 20), (94, 20)

    def draw(layer, x0, y0, x1, y1):
        top.shapes(layout.layer(*layer)).insert(kdb.Box(x0, y0, x1, y1))

    def label(text, x, y):
        top.shapes(layout.layer(*li_lbl)).insert(kdb.Text(text, kdb.Trans(x, y)))

    def body(x0, y=0):
        draw(poly, x0, y, x0 + 8000, y + W)
        draw(marker, x0, y, x0 + 8000, y + W)
        if device_class == "res_high_po":
            draw(rpm, x0, y - 100, x0 + 8000, y + W + 100)
            draw(psdm, x0, y - 100, x0 + 8000, y + W + 100)

    body(0)
    draw(poly, 8000, 0, 8000 + head + W, W)
    draw(licon, 8000 + head, 0, 8000 + head + W, W)
    left = 8000 + head + W + gap + W + head
    draw(poly, left - head - W, 0, left, W)
    draw(licon, left - head - W, 0, left - head, W)
    body(left)
    draw(li, 8000 + head, 0, left - head, W)
    draw(poly, -head - W, 0, 0, W)
    draw(licon, -head - W, 0, -head, W)
    draw(li, -head - W - 1000, 0, -head, W)
    label("A", -head - W - 500, W // 2)
    right = left + 8000
    draw(poly, right, 0, right + head + W, W)
    draw(licon, right + head, 0, right + head + W, W)
    draw(li, right + head, 0, right + head + W + 1000, W)
    label("B", right + head + W + 500, W // 2)
    if third:
        cx = 8000 + head + W + gap // 2
        draw(li, cx - head - W, 0, cx - head, 1500)
        draw(poly, cx - head - W, 1330, cx, 1500)
        draw(licon, cx - head - W, 1330, cx - head, 1500)
        body(cx, 1330)
        draw(poly, cx + 8000, 1330, cx + 8000 + head + W, 1500)
    return layout


def _run(tmp_path, layout, *, network=False, r_cut=None, **options):
    path = _write_gds(layout, tmp_path / "chain.gds")
    out = tmp_path / "chain.spice"
    report = run_extract(
        path,
        "sky130",
        output=str(out),
        parasitics=True,
        resistance_graph=True,
        resistance_graph_r_cut_ohm=r_cut,
        emit_selected_resistance=True,
        emit_resistance_network=network,
        **options,
    )
    return report, Path(out)


def _link(report):
    """The inter-device net: two resistor terminals (three with ``third``)."""
    return next(
        entry
        for entry in report["parasitics"]["nets"]
        if sum(
            detail["site"].startswith("resistor_")
            for detail in entry["resistance_graph"]["terminal_details"]
        )
        >= 2
    )


def _legs(path, net_id):
    """The netlist's resistors of one net: ``{name: (a, b, ohm)}``."""
    return {
        card[0]: (card[1], card[2], float(card[3]))
        for card in _cards(path)
        if card[0].startswith(f"R_{net_id}_")
    }


def _sheet(tmp_path, device_class, *, head, gap, network=False, r_cut=None):
    report, path = _run(
        tmp_path,
        _resistor_chain(device_class, head=head, gap=gap),
        network=network,
        r_cut=r_cut,
    )
    graph = _link(report)["resistance_graph"]
    assert graph["resistance_source"] == "graph"
    # The model note discloses the convention only when it applied.
    assert ("resistor_terminal" in report["parasitics"]["model"]) == (
        device_class == "res_high_po"
    )
    legs = _legs(path, _link(report)["net_id"])
    assert len(legs) == 2
    assert sum(ohm for _a, _b, ohm in legs.values()) == pytest.approx(
        graph["selected_resistance_ohm"], rel=1e-6
    )
    assert graph.get("network", {}).get("written") == ("scalar" if network else None)
    return graph["selected_resistance_split_ohm"]


@pytest.mark.parametrize("network", [False, True], ids=["scalar", "network"])
@pytest.mark.parametrize(("head", "gap"), [(W, 1000), (3 * W, 1000), (W, 200)])
def test_body_edge_counts_head_poly_contacts_and_link(tmp_path, network, head, gap):
    """``res_generic_po`` keeps the body edge: the per-cut part is exactly two
    deck licons, and the sheet part is head poly plus link li1. Both appear
    in the netlist's star legs."""
    split = _sheet(tmp_path, "res_generic_po", head=head, gap=gap, network=network)
    assert split["cut_ohm"] == pytest.approx(2 * LICON, rel=1e-9)
    assert (
        _sheet(tmp_path, "res_generic_po", head=head, gap=gap, r_cut=0.0)["cut_ohm"]
        == 0.0
    )


@pytest.mark.parametrize("network", [False, True], ids=["scalar", "network"])
def test_body_edge_sheet_grows_with_head_and_link_by_hand(tmp_path, network):
    def sheet(head, gap, **options):
        return _sheet(
            tmp_path, "res_generic_po", head=head, gap=gap, network=network, **options
        )["sheet_ohm"]

    base = sheet(W, 1000)
    assert sheet(3 * W, 1000) - base == pytest.approx(4 * POLY_SHEET, rel=2e-3)
    assert base - sheet(W, 200) == pytest.approx(LI1_SHEET * 800 / W, rel=2e-3)
    assert sheet(W, 1000, r_cut=0.0) == pytest.approx(base, rel=1e-9)


@pytest.mark.parametrize("network", [False, True], ids=["scalar", "network"])
@pytest.mark.parametrize(("head", "gap"), [(W, 1000), (3 * W, 1000), (W, 200)])
def test_contacted_end_keeps_only_the_link(tmp_path, network, head, gap):
    """``res_high_po`` sits at the contacted end: neither head poly nor the
    two licons are counted, only the li1 between the contacted ends, and the
    netlist's legs carry that."""
    report, _path = _run(tmp_path, _resistor_chain(head=head, gap=gap), network=network)
    graph = _link(report)["resistance_graph"]
    assert [detail["site"] for detail in graph["terminal_details"]] == [
        "resistor_contacted_end",
        "resistor_contacted_end",
    ]
    assert {r for d in graph["terminal_details"] for r in d["roles"]} == {"metal0"}
    assert report["parasitics"]["model"]["resistor_terminal"]
    split = graph["selected_resistance_split_ohm"]
    assert split["cut_ohm"] == 0.0
    for i, j in ((0, 1), (1, 0)):
        assert graph["pair_sheet_resistance_ohm"][i][j] == pytest.approx(
            split["sheet_ohm"], rel=1e-9
        )
        assert graph["pair_cut_resistance_ohm"][i][j] == 0.0
    assert graph["selected_resistance_ohm"] == pytest.approx(
        split["sheet_ohm"], rel=1e-9
    )


def test_contacted_end_ignores_head_length_and_shrinks_with_the_link(tmp_path):
    def link(head, gap):
        return _sheet(tmp_path, "res_high_po", head=head, gap=gap)["sheet_ohm"]

    assert link(4 * W, 1000) == pytest.approx(link(W, 1000), rel=1e-12)
    assert link(W, 1000) - link(W, 170) == pytest.approx(LI1_SHEET * 830 / W, rel=2e-3)
    body_edge = _sheet(tmp_path, "res_generic_po", head=W, gap=170)["sheet_ohm"]
    assert body_edge - link(W, 170) > 2 * POLY_SHEET


def test_reduced_network_of_three_contacted_ends_is_sheet_only(tmp_path):
    report, path = _run(tmp_path, _resistor_chain(third=True), network=True)
    entry = _link(report)
    graph = entry["resistance_graph"]
    assert {detail["site"] for detail in graph["terminal_details"]} == {
        "resistor_contacted_end"
    }
    assert graph["network"]["written"] == "reduced"
    resistors = [c for c in _cards(path) if c[0].startswith(f"R_{entry['net_id']}_g")]
    assert len(resistors) == graph["network"]["resistor_count"] == 3
    nodes = sorted({n for c in resistors for n in c[1:3]})
    pairs = _nodal_pair_resistances(
        [(nodes.index(a), nodes.index(b), 1 / float(r)) for _, a, b, r in resistors],
        len(nodes),
    )
    written = sorted(
        pairs[i][j] for i in range(len(nodes)) for j in range(i + 1, len(nodes))
    )
    assert written == pytest.approx(
        sorted(
            graph["pair_resistance_ohm"][i][j]
            for i in range(len(graph["terminals"]))
            for j in range(i + 1, len(graph["terminals"]))
        ),
        rel=1e-6,
    )
    assert all(
        value == 0.0 for row in graph["pair_cut_resistance_ohm"] for value in row
    )
    assert all(
        s == pytest.approx(r, rel=1e-9)
        for row_s, row_r in zip(
            graph["pair_sheet_resistance_ohm"],
            graph["pair_resistance_ohm"],
            strict=True,
        )
        for s, r in zip(row_s, row_r, strict=True)
    )


def test_pex_echo_names_the_convention(tmp_path):
    path = _write_gds(_resistor_chain(), tmp_path / "chain.gds")
    report = run_pex(
        str(path),
        [],
        "sky130",
        top="CHAIN",
        output=str(tmp_path / "chain.spice"),
        artifacts_dir=str(tmp_path / "art"),
        extract_only=True,
        resistance_graph=True,
        resistance_network=True,
    )
    echo = report["extraction"]["resistance_graph"]
    assert echo["resistor_terminal"] == {
        "default": "body_edge",
        "card_end_term": "contacted_end",
    }
    link = next(
        n
        for n in echo["nets"]
        if any(d["site"] == "resistor_contacted_end" for d in n["terminal_details"])
    )
    assert link["selected_resistance_split_ohm"]["cut_ohm"] == 0.0
    assert link["pair_cut_resistance_ohm"][0][1] == 0.0


def test_pin_net_of_a_resistor_without_end_term_keeps_its_body_edge(tmp_path):
    """The ``res_generic_po`` head of the #7029 fixture: the body edge and its
    licon stay on the promoted-pin path (``test_extract_resistance_graph_pins``
    pins the value itself); the split names the licon as the per-cut part."""
    from test_extract_resistance_graph_pins import (
        _contacted_heads,
        _extract,
        _graphs,
    )

    graph = _graphs(_extract(tmp_path, _contacted_heads(), 1))["RA"]
    assert [detail["site"] for detail in graph["terminal_details"]] == [
        "resistor_body_edge",
        "pin",
    ]
    # The licon and the mcon on the pin path, at the fixture's 1 ohm per cut.
    assert graph["selected_resistance_split_ohm"]["cut_ohm"] == pytest.approx(2.0)
    assert graph["selected_resistance_split_ohm"]["sheet_ohm"] == pytest.approx(
        graph["selected_resistance_ohm"] - 2.0, rel=1e-9
    )


def test_shared_poly_keeps_each_bound_resistors_own_face(tmp_path):
    layout = _resistor_chain()
    layout.top_cell().shapes(layout.layer(66, 20)).insert(kdb.Box(8000, 0, 9680, W))
    report, path = _run(
        tmp_path,
        layout,
        network=True,
        pdk_variant="sky130A",
        pdk_root=_make_pdk_install(tmp_path, "sky130A"),
    )
    entry = _link(report)
    graph = entry["resistance_graph"]
    assert sum("sky130_fd_pr__res_high_po" in c for c in _cards(path)) == 2
    assert graph["terminals"] == ["device@8.0000,0.0850", "device@9.6800,0.0850"]
    assert [d["site"] for d in graph["terminal_details"]] == [
        "resistor_contacted_end"
    ] * 2
    assert graph["network"]["written"] == "scalar"
    legs = _legs(path, entry["net_id"])
    assert len(legs) == 2
    assert sum(r for _, _, r in legs.values()) == pytest.approx(
        graph["selected_resistance_ohm"]
    )


def test_multiple_cuts_on_a_resistor_head_form_one_terminal(tmp_path):
    head = 850
    layout = _resistor_chain(head=head)
    top = layout.top_cell()
    left = 8000 + head
    right = left + W + 1000
    cuts = top.shapes(layout.layer(66, 44))
    for x in (left - 2 * W, right + 2 * W):
        cuts.insert(kdb.Box(x, 0, x + W, W))
    top.shapes(layout.layer(67, 20)).insert(kdb.Box(left - 2 * W, 0, right + 3 * W, W))
    report, path = _run(tmp_path, layout, network=True)
    entry = _link(report)
    graph = entry["resistance_graph"]
    parts = graph["selected_resistance_split_ohm"]
    assert [d["site"] for d in graph["terminal_details"]] == [
        "resistor_contacted_end"
    ] * 2
    assert parts["cut_ohm"] == pytest.approx(0, abs=1e-15)
    assert parts["sheet_ohm"] == pytest.approx(graph["selected_resistance_ohm"])
    assert sum(r for _, _, r in _legs(path, entry["net_id"]).values()) == pytest.approx(
        parts["sheet_ohm"]
    )


def test_sg13g2_one_sided_contacts_report_resistor_ownership(tmp_path):
    from test_sg13g2_deck import _FLAVOUR_MASKS, _make_pcell_poly_resistor_layout

    layout = _make_pcell_poly_resistor_layout(_FLAVOUR_MASKS["rppd"])
    top = layout.top_cell()
    top.shapes(layout.layer(8, 25)).clear()
    for layer in layout.layer_indexes():
        shapes = top.shapes(layer)
        for box in [s.box for s in shapes.each()]:
            shapes.insert(box.moved(8000, 0))
    top.shapes(layout.layer(8, 0)).insert(kdb.Box(6500, 200, 8400, 800))
    path = _write_gds(layout, tmp_path / "sg13.gds")
    report = run_extract(
        path,
        "sg13g2",
        output=str(tmp_path / "r.spice"),
        parasitics=True,
        resistance_graph=True,
        emit_resistance_network=True,
        emit_selected_resistance=True,
    )
    graph = _link(report)["resistance_graph"]
    assert [d["roles"] for d in graph["terminal_details"]] == [["metal0"], ["metal0"]]
    assert [d["site"] for d in graph["terminal_details"]] == [
        "resistor_contacted_end"
    ] * 2
    assert graph["network"]["written"] == "scalar"
    assert graph["selected_resistance_split_ohm"]["cut_ohm"] == 0
    assert report["parasitics"]["model"]["resistor_terminal"]
    pex = run_pex(
        path,
        [],
        "sg13g2",
        top="TOP",
        output=str(tmp_path / "pex.spice"),
        artifacts_dir=str(tmp_path / "art"),
        extract_only=True,
        resistance_graph=True,
    )
    echo = pex["extraction"]["resistance_graph"]
    assert echo["resistor_terminal"]["card_end_term"] == "contacted_end"
    assert any(n["terminal_details"] == graph["terminal_details"] for n in echo["nets"])


def test_deferred_correction_is_disclosed_and_keeps_contacted_end(tmp_path):
    def extract(applied):
        report, path = _run(
            tmp_path, _resistor_chain(), apply_resistor_fixed_offset=applied
        )
        cards = [c for c in _cards(path) if c[0].startswith("X") and "res_high_po" in c]
        assert len(cards) == 2
        values = [
            float(next(t[2:] for t in card if t.startswith("r="))) for card in cards
        ]
        assert values == pytest.approx(
            [d["params"]["r_ohm"] for d in report["devices"]]
        )
        note = report["parasitics"]["model"]["resistor_terminal"]
        assert (
            "applied to the extracted"
            if applied
            else "deferred for a downstream consumer"
        ) in note
        return values[0], _link(report)["resistance_graph"][
            "selected_resistance_split_ohm"
        ]

    corrected, split = extract(True)
    raw, deferred_split = extract(False)
    assert raw < corrected
    assert deferred_split == split
    assert split["cut_ohm"] == 0.0


def test_contact_on_a_remote_poly_route_is_not_part_of_the_head_pad(tmp_path):
    layout = _resistor_chain()
    top = layout.top_cell()
    # Route the left resistor's head north in poly to a second licon.
    # A separate li1 strip from there to the right end carries parallel current.
    x, y = 8000 + W, 1000
    right = x + W + 1000
    top.shapes(layout.layer(66, 20)).insert(kdb.Box(x, 0, x + W, y + W))
    top.shapes(layout.layer(66, 44)).insert(kdb.Box(x, y, x + W, y + W))
    li1 = top.shapes(layout.layer(67, 20))
    li1.insert(kdb.Box(x, y, right + W, y + W))
    li1.insert(kdb.Box(right, 0, right + W, y + W))
    report, _ = _run(tmp_path, layout, network=True)
    graph = _link(report)["resistance_graph"]
    assert [d["site"] for d in graph["terminal_details"]] == [
        "resistor_contacted_end"
    ] * 2
    assert 0 < graph["selected_resistance_split_ohm"]["cut_ohm"] < 2 * LICON


def test_shared_equidistant_cut_keeps_both_body_faces(tmp_path):
    layout = _resistor_chain()
    top = layout.top_cell()
    top.shapes(layout.layer(66, 20)).insert(kdb.Box(8000, 0, 9680, W))
    cuts = top.shapes(layout.layer(66, 44))
    for s in [s for s in cuts.each() if 8000 < s.box.left < 9680]:
        s.delete()
    mid = (8000 + 9680 - W) // 2
    cuts.insert(kdb.Box(mid, 0, mid + W, W))
    report, _ = _run(tmp_path, layout)
    graph = _link(report)["resistance_graph"]
    assert [d["site"] for d in graph["terminal_details"]] == ["resistor_body_edge"] * 2
