"""Coupling capacitors between same-labelled nets under ``--parasitics``
(issue #9516).

KLayout's SPICE writer keeps two unconnected nets that share one drawn label
apart as ``Y`` and ``Y$1``. The coupling pass used to key its pairs by that
label, so every capacitor between ``X`` and a ``Y`` island shared one device
name, the netlist kept only the last one, and every ``Y`` island's
``coupled[]`` listed the union of all of them.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from test_extract import _write_gds

_LI1, _LI1_LABEL, _MET1, _MET1_LABEL = (67, 20), (67, 5), (68, 20), (68, 5)
#: sky130 li1<->met1 ``defaultoverlap``, fF/um^2.
_OVERLAP_FF_UM2 = 0.1142


def _canvas():
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(layer, box):
        top.shapes(layout.layer(*layer)).insert(box)

    def label(layer, text, x, y):
        top.shapes(layout.layer(*layer)).insert(kdb.Text(text, kdb.Trans(x, y)))

    return layout, draw, label


def _islands_layout(areas_um2: list[float], *, bar: str = "X") -> kdb.Layout:
    """One continuous li1 bar labelled ``bar`` under ``len(areas_um2)``
    unconnected met1 squares that all carry the label ``Y``. Square ``k`` is
    1 um wide and ``areas_um2[k]`` um tall, so it overlaps the bar by exactly
    that many um^2 and the islands stay distinguishable by value."""
    layout, draw, label = _canvas()
    draw(_LI1, kdb.Box(0, 0, 6000 * len(areas_um2), 3000))
    label(_LI1_LABEL, bar, 100, 100)
    for k, area in enumerate(areas_um2):
        x0 = 6000 * k + 500
        draw(_MET1, kdb.Box(x0, 500, x0 + 1000, 500 + round(area * 1000)))
        label(_MET1_LABEL, "Y", x0 + 500, 600)
    return layout


def _same_label_overlap_layout() -> kdb.Layout:
    """A 2x2 um li1 square with a 1x1 um met1 square over its centre, both
    labelled ``Y`` and joined by no via: two distinct nets that share a label
    and overlap by exactly 1 um^2."""
    layout, draw, label = _canvas()
    draw(_LI1, kdb.Box(0, 0, 2000, 2000))
    label(_LI1_LABEL, "Y", 300, 300)
    draw(_MET1, kdb.Box(500, 500, 1500, 1500))
    label(_MET1_LABEL, "Y", 1000, 1000)
    return layout


def _same_label_side_by_side_layout() -> kdb.Layout:
    """Two 2x1 um met1 bars 0.1 um apart, both labelled ``Y`` -- the lateral
    pass's ``AGR``/``VIC`` geometry with one label on both nets."""
    layout, draw, label = _canvas()
    draw(_MET1, kdb.Box(0, 0, 2000, 1000))
    label(_MET1_LABEL, "Y", 1000, 500)
    draw(_MET1, kdb.Box(2100, 0, 4100, 1000))
    label(_MET1_LABEL, "Y", 3100, 500)
    return layout


def _extract(layout, tmp_path, **kwargs):
    path = _write_gds(layout, tmp_path / "split.gds")
    report = run_extract(
        path, "sky130", output=str(tmp_path / "split.spice"), parasitics=True, **kwargs
    )
    return report, (tmp_path / "split.spice").read_text()


def _cc_cards(netlist_text: str) -> list[list[str]]:
    cards = [line for line in netlist_text.splitlines() if line.startswith("Ccc_")]
    return [card.split() for card in cards]


def _d_net_blocks(spef_text: str) -> list[list[str]]:
    blocks, current = [], None
    for line in spef_text.splitlines():
        if line.startswith("*D_NET "):
            current = [line]
        elif current is not None:
            current.append(line)
            if line == "*END":
                blocks.append(current)
                current = None
    return blocks


def test_each_same_labelled_island_gets_its_own_coupling_capacitor(tmp_path):
    """The reproduction: ``X`` overlaps two unconnected ``Y`` islands by 1 and
    1.5 um^2. Two `Ccc` cards reach the netlist, each on its own island's hub
    with its own value, and the report's per-net lists say the same."""
    report, netlist_text = _extract(_islands_layout([1.0, 1.5]), tmp_path)
    para = report["parasitics"]
    nets = para["nets"]
    (bar,) = [n for n in nets if n["net"] == "X"]
    islands = [n for n in nets if n["net"] == "Y"]
    assert len(islands) == 2
    assert len({n["net_id"] for n in nets}) == 3

    # One pair per island -- `cc_count` is the number of overlaps the JSON's
    # own per-net lists describe (each pair is listed from both sides).
    assert para["cc_count"] == 2
    assert para["total_coupling_capacitance_ff"] == pytest.approx(_OVERLAP_FF_UM2 * 2.5)
    overlaps = {
        frozenset((n["net_id"], c["net_id"])) for n in nets for c in n["coupled"]
    }
    assert len(overlaps) == para["cc_count"]

    # Each island couples only to the bar, for its own overlap.
    bar_coupled = {c["net_id"]: c["capacitance_ff"] for c in bar["coupled"]}
    assert {c["net"] for c in bar["coupled"]} == {"Y"}
    assert len(bar_coupled) == 2
    for island in islands:
        (c,) = island["coupled"]
        assert (c["net"], c["net_id"]) == ("X", bar["net_id"])
        assert c["capacitance_ff"] == bar_coupled[island["net_id"]]
    assert sorted(bar_coupled.values()) == pytest.approx(
        [_OVERLAP_FF_UM2, 1.5 * _OVERLAP_FF_UM2]
    )

    # The netlist: two distinctly named cards, each between the bar's hub and
    # one island's own hub, carrying that island's value.
    cards = _cc_cards(netlist_text)
    assert len(cards) == 2
    assert len({card[0] for card in cards}) == 2
    by_hub = {n["hub_net"]: n for n in nets}
    card_islands = set()
    for _, node_a, node_b, value in cards:
        ends = (by_hub[node_a], by_hub[node_b])
        assert sorted(n["net"] for n in ends) == ["X", "Y"]
        island = ends[0] if ends[0]["net"] == "Y" else ends[1]
        assert float(value) == pytest.approx(
            island["coupled"][0]["capacitance_ff"] * 1e-15
        )
        card_islands.add(island["net_id"])
    assert card_islands == {n["net_id"] for n in islands}


def test_three_same_labelled_islands_couple_in_full(tmp_path):
    report, netlist_text = _extract(_islands_layout([1.0, 1.5, 2.0]), tmp_path)
    para = report["parasitics"]

    assert para["cc_count"] == 3
    assert para["total_coupling_capacitance_ff"] == pytest.approx(_OVERLAP_FF_UM2 * 4.5)
    assert sorted(
        float(card[3]) * 1e15 for card in _cc_cards(netlist_text)
    ) == pytest.approx([_OVERLAP_FF_UM2 * area for area in (1.0, 1.5, 2.0)])
    assert all(len(n["coupled"]) == 1 for n in para["nets"] if n["net"] == "Y")


def test_spef_gives_each_same_labelled_d_net_only_its_own_couplings(tmp_path):
    """The bar is named ``Z`` so both ``Y`` islands' ``*D_NET`` blocks are
    written first and each coupling `*CAP` lands in its own island's block."""
    path = _write_gds(_islands_layout([1.0, 1.5], bar="Z"), tmp_path / "split.gds")
    spef_path = tmp_path / "split.spef"
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "split.spice"),
        parasitics=True,
        spef_output=str(spef_path),
    )
    nets = report["parasitics"]["nets"]
    y_nets = [n for n in nets if n["net"] == "Y"]
    blocks = _d_net_blocks(spef_path.read_text())
    assert [block[0].split()[1] for block in blocks] == ["Y", "Y", "Z"]

    y_blocks = blocks[:2]
    coupling_values = []
    for block, net in zip(y_blocks, y_nets, strict=True):
        cap_section = block[block.index("*CAP") + 1 : block.index("*RES")]
        assert len(cap_section) == 2  # own ground cap, one coupling cap
        coupling_values.append(float(cap_section[1].split()[3]))
        # The block total is this island's own ground C plus its own coupling.
        (c,) = net["coupled"]
        assert float(block[0].split()[2]) == pytest.approx(
            net["capacitance_ff"] + c["capacitance_ff"]
        )
    assert coupling_values == pytest.approx([_OVERLAP_FF_UM2, 1.5 * _OVERLAP_FF_UM2])
    z_block = blocks[2]
    assert len(z_block[z_block.index("*CAP") + 1 : z_block.index("*RES")]) == 1


def test_overlap_between_two_same_labelled_nets_is_a_real_capacitor(tmp_path):
    """Two distinct nets that share a label are two nodes in the netlist, so
    their overlap is a genuine capacitor -- no longer skipped for fear of a
    self-loop on one shared hub."""
    report, netlist_text = _extract(_same_label_overlap_layout(), tmp_path)
    para = report["parasitics"]
    nets = para["nets"]
    assert len(nets) == 2
    assert {n["net"] for n in nets} == {"Y"}

    assert para["cc_count"] == 1
    assert para["total_coupling_capacitance_ff"] == pytest.approx(_OVERLAP_FF_UM2)
    by_id = {n["net_id"]: n for n in nets}
    for net in nets:
        (c,) = net["coupled"]
        assert c["net"] == "Y"
        assert c["net_id"] in by_id and c["net_id"] != net["net_id"]
        assert c["capacitance_ff"] == pytest.approx(_OVERLAP_FF_UM2)

    ((_, node_a, node_b, value),) = _cc_cards(netlist_text)
    by_hub = {n["hub_net"]: n for n in nets}
    assert node_a != node_b
    assert {by_hub[node_a]["net_id"], by_hub[node_b]["net_id"]} == set(by_id)
    assert float(value) == pytest.approx(_OVERLAP_FF_UM2 * 1e-15)


def test_lateral_coupling_between_same_labelled_nets_is_a_real_capacitor(tmp_path):
    """The lateral pass skips the same-name pair for the vertical pass's old
    reason and must follow it: 1 um of facing edge at sky130's met1
    ``defaultsidewall`` is 0.044 fF between the two ``Y`` islands."""
    report, netlist_text = _extract(
        _same_label_side_by_side_layout(), tmp_path, critical_nets=["Y"]
    )
    para = report["parasitics"]
    assert para["cc_count"] == 1
    assert para["total_coupling_capacitance_ff"] == pytest.approx(0.044)
    for net in para["nets"]:
        (c,) = net["coupled"]
        assert (c["net"], c["levels"], c["lateral_levels"]) == ("Y", [], [1])
        assert c["net_id"] != net["net_id"]
    ((_, node_a, node_b, value),) = _cc_cards(netlist_text)
    assert node_a != node_b
    assert float(value) == pytest.approx(0.044e-15)


def test_drop_c_coupling_omits_every_same_labelled_card(tmp_path):
    report, netlist_text = _extract(
        _islands_layout([1.0, 1.5]),
        tmp_path,
        parasitic_variants=["drop-c-coupling"],
    )
    assert _cc_cards(netlist_text) == []
    assert report["parasitics"]["cc_count"] == 0
    assert report["parasitics"]["total_coupling_capacitance_ff"] == 0.0
