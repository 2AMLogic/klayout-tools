"""The merged runset route end to end with per-terminal legs (issue
#11528): over the faked subprocess of
``tests/test_pex_net_correspondence.py`` with its runset standing in for
one that connects the gate poly (``join_poly``), on the fixture inverter and
on a two-inverter chain whose middle net carries the first inverter's
drains and the second's gates."""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.extract_inverter_fixtures import _SG13CMOS5L_TAP_LAYERS as _LAYERS
from test_pex_net_correspondence import _merged
from test_pex_net_correspondence import fake_klayout as fake_klayout

# --------------------------------------------------------------------------- #
# End to end over the faked runset
# --------------------------------------------------------------------------- #


def _make_chain_layout() -> kdb.Layout:
    """Two of the fixture's inverters in a row, the first driving the second.

    Shape-for-shape ``_make_derived_tap_inverter_layout`` twice (the second
    at x + 3 um, its drains labelled ``Z``), plus the metal1 wire that
    makes the first inverter's two drain pads the second's gate: net ``Y``
    then carries two driver drains and two receiver gates."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(role, box):
        top.shapes(layout.layer(*role)).insert(box)

    def label(text, x, y):
        top.shapes(layout.layer(_LAYERS.label)).insert(kdb.Text(text, kdb.Trans(x, y)))

    def inverter(dx, sources, drain):
        draw(_LAYERS.active, kdb.Box(dx, 0, dx + 2000, 1000))
        draw(_LAYERS.active, kdb.Box(dx, 2000, dx + 2000, 3000))
        draw(_LAYERS.nwell, kdb.Box(dx - 500, 1500, dx + 2500, 3500))
        draw(_LAYERS.poly, kdb.Box(dx + 800, -200, dx + 1200, 3200))
        for y0 in (0, 2000):
            draw(_LAYERS.contact, kdb.Box(dx + 100, y0 + 300, dx + 300, y0 + 700))
            draw(_LAYERS.contact, kdb.Box(dx + 1700, y0 + 300, dx + 1900, y0 + 700))
            draw(_LAYERS.metal1, kdb.Box(dx, y0 + 200, dx + 400, y0 + 800))
            draw(_LAYERS.metal1, kdb.Box(dx + 1600, y0 + 200, dx + 2000, y0 + 800))
            label(sources[y0], dx + 200, y0 + 500)
            label(drain, dx + 1800, y0 + 500)
        draw(_LAYERS.contact, kdb.Box(dx + 900, 1400, dx + 1100, 1600))
        draw(_LAYERS.metal1, kdb.Box(dx + 850, 1350, dx + 1150, 1650))

    inverter(0, {0: "VGND", 2000: "VPWR"}, "Y")
    label("A", 1000, 1500)
    inverter(3000, {0: "VGND", 2000: "VPWR"}, "Z")
    for box in (
        (1900, 400, 2400, 600),
        (1900, 2400, 2400, 2600),
        (2200, 400, 2400, 2600),
        (2200, 1400, 4150, 1600),
    ):
        draw(_LAYERS.metal1, kdb.Box(*box))
    return layout


def _cards(text, prefix):
    return [line.split() for line in text.splitlines() if line.startswith(prefix)]


def test_every_gate_of_the_input_net_sits_behind_its_own_leg(tmp_path, fake_klayout):
    """The fixture inverter under a runset that connects the gate poly: both
    gates leave node ``A`` for their own leg, each carrying the curated
    star's own leg value; the fake's body terminals -- on the gate net in
    the runset, on the supply in the curated deck -- are listed."""
    fake_klayout["join_poly"] = True
    report = _merged(tmp_path, fake_klayout)
    corr = report["net_correspondence"]
    text = (tmp_path / "leg.spice").read_text()

    (net,) = [row for row in corr["series_resistance"] if row["curated"] == "A"]
    assert net["topology"] == "star" and net["hub"] == "A"
    assert sorted(
        (leg["terminal"], leg["node"], leg["resistance_ohm"]) for leg in net["legs"]
    ) == [
        ("g", "A__kltt0", 0.055),
        ("g", "A__kltt1", 0.055),
    ]
    assert [
        (row["side"], row["device"], row["terminal"], row["reason"])
        for row in net["unmapped_terminals"]
    ] == [
        ("runset", "$1", "b", "no_curated_terminal"),
        ("runset", "$2", "b", "no_curated_terminal"),
    ]
    assert sorted(card[:4] for card in _cards(text, "RA_plt")) == [
        ["RA_plt0", "A__kltt0", "A", "0.055"],
        ["RA_plt1", "A__kltt1", "A", "0.055"],
    ]
    assert "CA_plc A vsubs" in text
    assert "RA_plr" not in text
    # Each device's gate reads its own leg node; its body stays on the hub.
    gates = [card[2] for card in _cards(text, "X$")]
    assert sorted(gates) == ["A__kltt0", "A__kltt1"]
    assert [card[4] for card in _cards(text, "X$")] == ["A", "A"]
    assert all(row["topology"] == "star" for row in corr["series_resistance"])
    assert corr["attached_card_count"] == 12  # 6 legs + 5 ground C + the tie
    model = report["parasitics"]["model"]["resistance"]
    assert "contact and via (cut) resistance is not included" in model
    assert "cut_landings" not in model


def test_a_runset_that_leaves_the_gate_poly_apart_has_its_gate_reported_as_a_merge(
    tmp_path, fake_klayout
):
    """``join_poly=False``: the runset never connects the gate poly to its
    contact, so the gate is two clusters there and one net in the curated
    deck. The correspondence probes the metal-less poly bar on poly
    (issue #11841): it and the gate metal both hit ``A``, so ``A`` is
    reported as a merge and gets no cards -- rather than half the gate
    matching while its devices' gates sit on the other half. The nets whose
    devices do agree keep their star."""
    fake_klayout["join_poly"] = False
    report = _merged(tmp_path, fake_klayout)
    corr = report["net_correspondence"]
    assert corr["disagreements"] == [
        {
            "kind": "merge",
            "curated_net": "A",
            "cluster_id": 3,
            "runset_nets": ["\\$5", "\\$6"],
        }
    ]
    assert sorted(row["curated"] for row in corr["series_resistance"]) == [
        "VGND",
        "VPWR",
        "Y",
        "Y",
    ]
    assert {row["topology"] for row in corr["series_resistance"]} == {"star"}
    text = (tmp_path / "leg.spice").read_text()
    assert "RA_plt" not in text and "CA_plc" not in text
    # The device cards still name the cluster the runset put their gates on.
    assert any(
        line.startswith("X") and "\\$6" in line.split() for line in text.splitlines()
    )


@pytest.mark.parametrize("pins", [None, frozenset({"Y", "A"})])
def test_driver_drain_and_receiver_gate_sit_on_distinct_nodes(
    tmp_path, fake_klayout, pins
):
    """Issue #11528's acceptance case: on the chain's middle net the first
    inverter's drains and the second's gates are distinct nodes, each
    behind a non-zero leg resistor to the hub, so shorting the parasitic
    ``R`` cards would merge terminals that were distinct."""
    fake_klayout["join_poly"] = True
    report = _merged(tmp_path, fake_klayout, layout=_make_chain_layout, pins=pins)
    corr = report["net_correspondence"]
    text = (tmp_path / "leg.spice").read_text()
    devices = {device["name"]: device["nets"] for device in report["devices"]}

    (net,) = [row for row in corr["series_resistance"] if row["curated"] == "Y"]
    assert net["topology"] == "star" and net["hub"] == "Y"
    assert len(net["legs"]) == 4
    assert {leg["terminal"] for leg in net["legs"]} == {"d", "g"}
    assert all(leg["resistance_ohm"] > 0 for leg in net["legs"])
    assert len({leg["node"] for leg in net["legs"]}) == 4
    assert net["written_resistance_ohm"] == pytest.approx(
        net["resistance_ohm"], rel=1e-3
    )
    assert sorted(row["reason"] for row in net["unmapped_terminals"]) == [
        "no_curated_terminal",
        "no_curated_terminal",
    ]

    # Every leg runs from its terminal's node to the hub, each device card
    # reads its leg nodes, and the report keeps the hub for the device.
    legs = {tuple(card[1:3]): float(card[3]) for card in _cards(text, "RY_plt")}
    assert set(legs.values()) == {leg["resistance_ohm"] for leg in net["legs"]}
    for leg in net["legs"]:
        assert (leg["node"], "Y") in legs
        card = next(card for card in _cards(text, "X" + leg["device"]))
        assert (
            card[1 + list(devices[leg["device"]]).index(leg["terminal"])] == leg["node"]
        )
        assert devices[leg["device"]][leg["terminal"]] == "Y"
    drains = [leg["node"] for leg in net["legs"] if leg["terminal"] == "d"]
    gates = [leg["node"] for leg in net["legs"] if leg["terminal"] == "g"]
    assert len(drains) == 2 and len(gates) == 2 and not set(drains) & set(gates)
    assert "CY_plc Y vsubs" in text and text.count("_plc Y ") == 1
    assert "RY_plr" not in text
    # The ports are the runset's own, or the declared ones in declared order.
    assert (".SUBCKT TOP\n" in text) if pins is None else (".SUBCKT TOP A Y\n" in text)
    assert corr["attached_card_count"] == 21  # 12 legs + 8 ground C + the tie


def _make_matched_pair_layout() -> kdb.Layout:
    """A source-coupled pair of 4 + 4 parallel NMOS units in one row: side A
    on gate ``INP`` / drain ``OUTP``, side B on ``INN`` / ``OUTN``, every
    source on ``TAIL``. Gates are tied in poly, which crosses the metal1
    drain and tail straps."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(role, *box):
        top.shapes(layout.layer(*role)).insert(kdb.Box(*box))

    def label(text, x, y):
        top.shapes(layout.layer(_LAYERS.label)).insert(kdb.Text(text, kdb.Trans(x, y)))

    for unit in range(8):
        dx = 3000 * unit
        draw(_LAYERS.active, dx, 0, dx + 2000, 1000)
        draw(_LAYERS.poly, dx + 800, -200, dx + 1200, 2800)
        for x0 in (dx, dx + 1600):
            draw(_LAYERS.contact, x0 + 100, 300, x0 + 300, 700)
            draw(_LAYERS.metal1, x0, 200, x0 + 400, 800)
        draw(_LAYERS.contact, dx + 900, 1400, dx + 1100, 1600)
        draw(_LAYERS.metal1, dx + 850, 1350, dx + 1150, 1650)
        draw(_LAYERS.metal1, dx + 100, -1000, dx + 300, 200)
        draw(_LAYERS.metal1, dx + 1700, 800, dx + 1900, 2200)
    draw(_LAYERS.metal1, 100, -1000, 21300, -800)
    label("TAIL", 200, -900)
    for dx, gate, drain in ((0, "INP", "OUTP"), (12000, "INN", "OUTN")):
        draw(_LAYERS.poly, dx + 800, 2600, dx + 10200, 2800)
        draw(_LAYERS.metal1, dx + 1700, 2000, dx + 10900, 2200)
        label(gate, dx + 1000, 1500)
        label(drain, dx + 1800, 2100)
    return layout


def _make_shared_diffusion_pair_layout() -> kdb.Layout:
    """The same pair as two strips of four fingers sharing diffusion: every
    other finger reads source and drain mirrored, and the end fingers have
    junction geometry of their own."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(role, *box):
        top.shapes(layout.layer(*role)).insert(kdb.Box(*box))

    def label(text, x, y):
        top.shapes(layout.layer(_LAYERS.label)).insert(kdb.Text(text, kdb.Trans(x, y)))

    for dx, gate, drain in ((0, "INP", "OUTP"), (12000, "INN", "OUTN")):
        draw(_LAYERS.active, dx, 0, dx + 6800, 1000)
        for pad in range(5):  # diffusion pads, alternately tail and drain
            x0 = dx + 1600 * pad
            draw(_LAYERS.contact, x0 + 100, 300, x0 + 300, 700)
            draw(_LAYERS.metal1, x0, 200, x0 + 400, 800)
            low, high = (800, 2200) if pad % 2 else (-1000, 200)
            draw(_LAYERS.metal1, x0 + 100, low, x0 + 300, high)
        for finger in range(4):
            x0 = dx + 1600 * finger + 800
            draw(_LAYERS.poly, x0, -200, x0 + 400, 2800)
            draw(_LAYERS.contact, x0 + 100, 1400, x0 + 300, 1600)
            draw(_LAYERS.metal1, x0 + 50, 1350, x0 + 350, 1650)
        draw(_LAYERS.poly, dx + 800, 2600, dx + 6000, 2800)
        draw(_LAYERS.metal1, dx + 1700, 2000, dx + 5100, 2200)
        label(gate, dx + 1000, 1500)
        label(drain, dx + 1800, 2100)
    draw(_LAYERS.metal1, 100, -1000, 18700, -800)
    label("TAIL", 200, -900)
    return layout


@pytest.mark.parametrize(
    "layout, group_size",
    [
        (_make_matched_pair_layout, 4),
        # Mirrored fingers differ in a terminal net, so each side is two
        # groups of two.
        (_make_shared_diffusion_pair_layout, 2),
    ],
)
def test_a_four_and_four_matched_pair_puts_every_signal_terminal_behind_a_leg(
    tmp_path, fake_klayout, layout, group_size
):
    """Issue #11908's acceptance case over the whole route: the units of one
    side share every net, so they pair as a group and all twenty-four gate,
    drain and source terminals get their group's even share of the star."""
    fake_klayout["join_poly"] = True
    report = _merged(tmp_path, fake_klayout, layout=layout)
    text = (tmp_path / "leg.spice").read_text()
    rows = {
        row["curated"]: row for row in report["net_correspondence"]["series_resistance"]
    }
    devices = {device["name"]: device["nets"] for device in report["devices"]}
    side_a = {name for name, nets in devices.items() if nets["g"] == "INP"}
    assert len(devices) == 8 and len(side_a) == 4

    sides = {}
    for name in ("INP", "INN", "OUTP", "OUTN", "TAIL"):
        row = rows[name]
        assert row["topology"] == "star" and row["hub"] == name
        assert len(row["legs"]) == (8 if name == "TAIL" else 4)
        assert row["written_resistance_ohm"] == pytest.approx(
            row["resistance_ohm"], rel=1e-3
        )
        assert row["unwritten_resistance_ohm"] == 0.0
        assert {item["reason"] for item in row["unmapped_terminals"]} <= {
            "no_curated_terminal"  # the fake's bodies, on the gate nets
        }
        for leg in row["legs"]:
            assert leg["group"]["resistance_rule"] == "even_share"
            assert len(leg["group"]["runset_devices"]) == group_size
            sides.setdefault(leg["device"] in side_a, set()).update(
                leg["group"]["curated_devices"]
            )
    # All four curated units of each side, and never one of the other's.
    assert [len(units) for units in sides.values()] == [4, 4]
    assert not sides[True] & sides[False]
    assert len([line for line in text.splitlines() if "_plt" in line]) == 24
    assert "_plr" not in text
    for card in _cards(text, "X$"):
        assert all("__kltt" in node for node in card[1:4])
