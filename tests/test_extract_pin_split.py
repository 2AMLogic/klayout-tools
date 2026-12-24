"""Two pin labels on one route in ``klt pex --resistance-network`` (#10720).

A Metal1 wire labelled ``PAD`` near one end and ``AIN`` at the other was
promoted to the single pin ``AIN|PAD``, so a testbench read 0 ohm between
them. The checks read the pins from the written ``.SUBCKT`` line and solve the
written resistor cards; the expected route is the wire's own squares.
"""

from types import SimpleNamespace

import klayout.db as kdb
import pytest

from klayout_tools import extract as extract_module
from klayout_tools.extract import run_extract
from klayout_tools.extract_graph_ports import PinSite
from klayout_tools.extract_pin_split import (
    PinLabelScope,
    SplitPins,
    _StaysJoined,
    _usable_sites,
    pin_label_scope,
    retie_split_pins,
)
from klayout_tools.pex import run_pex
from test_extract_resistance_network import _nodal_pair_resistances

DECK = "gf180mcu"
METAL1, METAL1_LABEL, METAL2, METAL2_LABEL, VIA1 = (
    (34, 0),
    (34, 10),
    (36, 0),
    (36, 10),
    (35, 0),
)
# 19.3 um of 0.4 um wide Metal1 between the two labels, at 0.09 ohm/square.
ROUTE_OHM = 19.3 / 0.4 * 0.09
PAD, AIN = ("PAD", 2500, 500), ("AIN", 21800, 500)


def _draw(cell, layer, *box):
    cell.shapes(cell.layout().layer(*layer)).insert(kdb.Box(*box))


def _label(cell, name, x, y, layer=METAL1_LABEL):
    cell.shapes(cell.layout().layer(*layer)).insert(kdb.Text(name, x, y))


def _wire(*labels):
    """The issue's device-free fixture: one 20.5 x 0.4 um Metal1 box."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("tiny")
    _draw(top, METAL1, 1900, 300, 22400, 700)
    for label in labels:
        _label(top, *label)
    return layout


def _nmos(*labels):
    """The same wire on the drain of one NMOS."""
    layout = _wire(*labels)
    top = layout.top_cell()
    _draw(top, (22, 0), 0, 0, 2400, 1000)  # active
    _draw(top, (32, 0), -200, -200, 2600, 1200)  # N+ implant
    _draw(top, (30, 0), 1060, -300, 1340, 1700)  # gate
    _draw(top, (30, 0), 900, 1350, 1500, 1950)  # gate contact pad
    for x, y in ((500, 500), (2010, 500), (1200, 1650)):
        _draw(top, (33, 0), x - 110, y - 110, x + 110, y + 110)
    for name, x, y in (("S", 500, 500), ("G", 1200, 1650)):
        _draw(top, METAL1, x - 210, y - 210, x + 210, y + 210)
        _label(top, name, x, y)
    return layout


class _Run:
    """One ``klt pex --extract-only`` run: its report and its written deck."""

    def __init__(self, tmp_path, layout, *, network=True, **options):
        gds, spice = tmp_path / "cell.gds", tmp_path / "cell.spice"
        layout.write(str(gds))
        report = run_pex(
            str(gds),
            [],
            DECK,
            output=str(spice),
            artifacts_dir=str(tmp_path / "artifacts"),
            extract_only=True,
            resistance_graph=network,
            resistance_network=network,
            **options,
        )
        self.extraction = report["extraction"]
        self.deck = spice.read_text()
        lines = self.deck.replace("\n+", "").splitlines()
        self.cards = [line.split() for line in lines if line and line[0] not in "*."]
        (self.ports,) = [
            line.split()[2:] for line in lines if line.startswith(".SUBCKT")
        ]

    def net(self, name):
        nets = self.extraction["resistance_graph"]["nets"]
        (net,) = [net for net in nets if net["net"] == name]
        return net

    def labels(self, name):
        return self.net(name)["network"]["pin_labels"]

    def ties(self):
        return [card for card in self.cards if card[0].startswith("Rtie_")]

    def ohms(self, *nodes):
        """Solve the resistor cards that join ``nodes``, for each pair."""
        resistors = [
            (a, b, float(ohm))
            for name, a, b, ohm in (c for c in self.cards if c[0][0] == "R")
            if not name.startswith(("Rtie_", "Rvsubs"))
        ]
        reached, grown = {nodes[0]}, True
        while grown:
            more = {n for a, b, _ in resistors if {a, b} & reached for n in (a, b)}
            grown = not more <= reached
            reached |= more
        assert set(nodes) <= reached, "the written network does not join the nodes"
        order = sorted(reached)
        solved = _nodal_pair_resistances(
            [
                (order.index(a), order.index(b), 1 / ohm)
                for a, b, ohm in resistors
                if a in reached
            ],
            len(order),
        )
        return {
            (a, b): solved[order.index(a)][order.index(b)] for a in nodes for b in nodes
        }


@pytest.fixture
def joined_deck(tmp_path, monkeypatch):
    """The deck the same request wrote before labels could be separate pins."""

    def write(layout, **options):
        directory = tmp_path / "before"
        directory.mkdir()
        with monkeypatch.context() as patch:
            patch.setattr(extract_module, "pin_label_scope", lambda *_, **__: None)
            return _Run(directory, layout, **options).deck

    return write


def test_labels_on_a_device_net_are_pins_with_the_route_between_them(tmp_path):
    run = _Run(tmp_path, _nmos(PAD, AIN))
    # The new pin follows the existing ports, so their positions do not move.
    assert run.ports == ["AIN", "G", "S", "vsubs", "PAD"]
    (mos,) = [card for card in run.cards if card[0].startswith("M")]
    drain = mos[1]
    assert drain == "AIN|PAD__t0"

    net = run.net("AIN|PAD")
    ports, pairs = net["terminals"], net["pair_resistance_ohm"]
    assert [port.split("@")[0] for port in ports] == ["device", "pin:AIN", "pin:PAD"]
    solved = run.ohms(drain, "AIN", "PAD")
    assert solved["AIN", "PAD"] == pytest.approx(ROUTE_OHM, rel=1e-6)
    for i, a in enumerate((drain, "AIN", "PAD")):
        for j, b in enumerate((drain, "AIN", "PAD")):
            assert solved[a, b] == pytest.approx(pairs[i][j], rel=1e-6)
    # The device is beyond PAD, so AIN sees PAD's resistance plus the route.
    assert solved[drain, "AIN"] == pytest.approx(
        solved[drain, "PAD"] + ROUTE_OHM, rel=1e-6
    )
    assert net["network"] == {
        "written": "reduced",
        "resistor_count": 2,
        "fallback_reason": None,
        "pin_labels": {
            "labels": ["AIN", "PAD"],
            "separate_pins": True,
            "reason": None,
            "pins": [
                {
                    "pin": "AIN",
                    "labels": ["AIN"],
                    "graph_terminal": "pin:AIN@21.8000,0.5000",
                },
                {
                    "pin": "PAD",
                    "labels": ["PAD"],
                    "graph_terminal": "pin:PAD@2.5000,0.5000",
                },
            ],
        },
    }
    # A net with one label carries no label report.
    assert "pin_labels" not in run.net("G")["network"]
    integrity = run.extraction["parasitic_integrity"]
    assert integrity["nets_with_findings"] == integrity["open_nets"] == 0


def test_labels_on_a_device_free_wire_are_pins_with_the_route_between_them(tmp_path):
    run = _Run(tmp_path, _wire(PAD, AIN))
    assert run.ports == ["AIN", "PAD"]
    assert run.ohms("AIN", "PAD")["AIN", "PAD"] == pytest.approx(ROUTE_OHM, rel=1e-6)
    assert "__par" not in run.deck
    # The net's ground capacitance is conserved over the two pins.
    farads = [float(c[3]) for c in run.cards if c[0].startswith("CAIN_PAD_n")]
    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    plain = _Run(plain_dir, _wire(PAD, AIN), network=False)
    (total,) = [float(c[3]) for c in plain.cards if c[0] == "CAIN_PAD"]
    assert len(farads) == 2 and sum(farads) == pytest.approx(total, rel=1e-6)


def test_three_labels_across_two_metal_levels(tmp_path):
    layout = _wire(PAD, ("MID", 12000, 500))
    top = layout.top_cell()
    _draw(top, VIA1, 21970, 370, 22230, 630)
    _draw(top, METAL2, 21900, 300, 32400, 700)
    _label(top, "AIN", 31800, 500, METAL2_LABEL)
    run = _Run(tmp_path, layout)
    assert run.ports == ["AIN", "MID", "PAD"]
    solved = run.ohms(*run.ports)
    assert solved["MID", "PAD"] == pytest.approx(9.5 / 0.4 * 0.09, rel=1e-6)
    assert solved["AIN", "PAD"] == pytest.approx(
        solved["AIN", "MID"] + solved["MID", "PAD"], rel=1e-6
    )
    # Metal2 and the via are in the path, not only the Metal1 squares.
    assert solved["AIN", "MID"] > 10 / 0.4 * 0.09


def test_other_modes_keep_the_joined_pin(tmp_path):
    run = _Run(tmp_path, _nmos(PAD, AIN), network=False)
    assert run.ports == ["AIN|PAD", "G", "S", "vsubs"]
    report = run_extract(
        str(tmp_path / "cell.gds"),
        DECK,
        output=str(tmp_path / "extract.spice"),
        parasitics=True,
        resistance_graph=True,
    )
    (net,) = [n for n in report["parasitics"]["nets"] if n["net"] == "AIN|PAD"]
    assert len(net["resistance_graph"]["terminals"]) == 1
    assert ".SUBCKT tiny AIN|PAD G S vsubs\n" in (
        (tmp_path / "extract.spice").read_text()
    )


@pytest.mark.parametrize(
    ("labels", "reason"),
    [
        ([("VDD", 2500, 500), ("vdd", 21800, 500)], "repeated_label"),
        ([PAD, ("AIN", 2500, 500)], "coincident_labels"),
        # The same cross section of the wire, 0.1 um apart.
        ([PAD, ("AIN", 2500, 600)], "coincident_labels"),
        # 1 nm apart: two ports, which the solve puts 0 ohm apart (#10576).
        ([PAD, ("AIN", 2501, 500)], "coincident_labels"),
        ([PAD, AIN, ("AIN", 9000, 500)], "repeated_label"),
        ([("PAD", 2500, 500), ("0", 21800, 500)], "name_unavailable"),
    ],
    ids=[
        "letter-case",
        "position",
        "cross-section",
        "1nm-apart",
        "drawn-twice",
        "ground",
    ],
)
def test_labels_that_cannot_be_separate_stay_on_one_pin(
    tmp_path, joined_deck, labels, reason
):
    for build in (_nmos, _wire):
        directory = tmp_path / build.__name__
        directory.mkdir()
        run = _Run(directory, build(*labels))
        joined = "|".join(sorted({name for name, _, _ in labels}))
        assert joined in run.ports
        assert run.labels(joined) == {
            "labels": joined.split("|"),
            "separate_pins": False,
            "reason": reason,
            "pins": [],
        }
    assert run.deck == joined_deck(_wire(*labels))


def test_labels_at_one_position_share_the_pin_there(tmp_path):
    run = _Run(tmp_path, _wire(PAD, ("BOND", 2500, 500), AIN))
    assert run.ports == ["AIN", "BOND|PAD"]
    assert run.ohms(*run.ports)["AIN", "BOND|PAD"] == pytest.approx(ROUTE_OHM, rel=1e-6)
    assert run.labels("AIN|BOND|PAD")["pins"][1]["labels"] == ["BOND", "PAD"]


def test_a_name_another_net_carries_stays_joined(tmp_path):
    layout = _wire(PAD, AIN)
    top = layout.top_cell()
    _draw(top, METAL1, 1900, 3300, 22400, 3700)
    _label(top, "ain", 2500, 3500)
    _label(top, "Z", 21800, 3500)
    run = _Run(tmp_path, layout)
    assert sorted(run.ports) == ["AIN|PAD", "Z|ain"]
    for net in run.ports:
        assert run.labels(net)["reason"] == "name_unavailable"


def test_only_declared_labels_become_pins(tmp_path, joined_deck):
    labels = (PAD, AIN, ("PROBE", 9000, 500))
    run = _Run(tmp_path, _wire(*labels), declared_pins=frozenset({"AIN", "PAD"}))
    assert run.ports == ["AIN", "PAD"]
    assert run.ohms("AIN", "PAD")["AIN", "PAD"] == pytest.approx(ROUTE_OHM, rel=1e-6)

    one = {"declared_pins": frozenset({"PAD"})}
    run = _Run(tmp_path, _nmos(PAD, AIN), **one)
    assert run.ports == ["AIN|PAD"]
    assert "pin_labels" not in run.net("AIN|PAD")["network"]
    assert run.deck == joined_deck(_nmos(PAD, AIN), **one)


def test_top_cell_pins_ignores_labels_drawn_in_a_sub_cell(tmp_path):
    layout = _wire(PAD, AIN)
    child = layout.create_cell("child")
    _draw(child, METAL1, 0, 0, 1000, 400)
    # An internal name, and a second AIN that would make the label ambiguous.
    _label(child, "A", 300, 200)
    _label(child, "AIN", 700, 200)
    layout.cell("tiny").insert(
        kdb.CellInstArray(child.cell_index(), kdb.Trans(9000, 300))
    )
    run = _Run(tmp_path, layout, top="tiny")
    assert run.ports == ["A|AIN|PAD"]
    assert run.labels("A|AIN|PAD")["reason"] == "repeated_label"
    run = _Run(tmp_path, layout, top="tiny", top_cell_pins_only=True)
    assert run.ports == ["AIN", "PAD"]
    assert run.ohms("AIN", "PAD")["AIN", "PAD"] == pytest.approx(ROUTE_OHM, rel=1e-6)


def test_declared_pins_get_the_route_instead_of_the_tie(tmp_path):
    pins = {
        "declared_pins": frozenset({"AIN", "PAD", "G", "S"}),
        "tie_declared_pins": True,
    }
    (tmp_path / "plain").mkdir()
    plain = _Run(tmp_path / "plain", _nmos(PAD, AIN), network=False, **pins)
    assert plain.ties() == [["Rtie_PAD", "PAD", "AIN", "1u"]]

    run = _Run(tmp_path, _nmos(PAD, AIN), **pins)
    assert run.ports == plain.ports == ["AIN", "G", "S", "PAD"]
    assert run.ties() == []
    assert run.ohms("AIN", "PAD")["AIN", "PAD"] == pytest.approx(ROUTE_OHM, rel=1e-6)

    report = run_extract(
        str(tmp_path / "cell.gds"),
        DECK,
        output=str(tmp_path / "extract.spice"),
        parasitics=True,
        resistance_graph=True,
        emit_resistance_network=True,
        **pins,
    )
    assert report["pin_ties"] == report["pin_renames"]["ties"] == []
    (finding,) = report["pin_renames"]["findings"]
    assert "extracted route resistance" in finding["message"]
    assert finding["message"] in report["warnings"]
    assert not any("zero-ohm resistor" in text for text in report["warnings"])
    # Every pre-existing port is still where nets[].pin_index says it is.
    for net in report["nets"]:
        if net["pin"] and net["name"] in run.ports:
            assert run.ports[net["pin_index"]] == net["name"]


def test_declared_pins_without_their_own_position_keep_the_tie(tmp_path):
    labels = (
        PAD,
        ("BOND", 2500, 500),  # at PAD: tied to the pin at that position
        AIN,
        ("SUB", 9000, 500),  # drawn twice: tied to the first pin
        ("SUB", 12000, 500),
    )
    run = _Run(
        tmp_path,
        _wire(*labels),
        declared_pins=frozenset({"AIN", "BOND", "PAD", "SUB"}),
        tie_declared_pins=True,
    )
    assert sorted(run.ports) == ["AIN", "BOND", "PAD", "SUB"]
    assert sorted(card[1:3] for card in run.ties()) == [["PAD", "BOND"], ["SUB", "AIN"]]
    assert run.ohms("AIN", "BOND")["AIN", "BOND"] == pytest.approx(ROUTE_OHM, rel=1e-6)


def test_a_tied_net_whose_first_name_has_no_position(tmp_path):
    labels = (("A", 9000, 500), ("A", 12000, 500), PAD, AIN)
    run = _Run(
        tmp_path,
        _wire(*labels),
        declared_pins=frozenset({"A", "AIN", "PAD"}),
        tie_declared_pins=True,
    )
    assert sorted(run.ports) == ["A", "AIN", "PAD"]
    assert run.ties() == [["Rtie_A", "A", "AIN", "1u"]]
    assert run.ohms("AIN", "PAD")["AIN", "PAD"] == pytest.approx(ROUTE_OHM, rel=1e-6)


@pytest.mark.parametrize(
    ("options", "reason"),
    [
        ({"resistance_graph_caps": {"max_terminals": 2}}, "graph_too_large"),
        ({"parasitic_variants": ["drop-r:AIN|PAD"]}, "parasitic_variant"),
        (
            {"mom_rlc_net": "AIN,PAD", "mom_rlc_resistance_ohm": 7.0},
            "mom_rlc_override",
        ),
    ],
    ids=["cap", "variant", "mom"],
)
def test_a_net_kept_off_the_network_is_written_as_before(
    tmp_path, joined_deck, options, reason
):
    run = _Run(tmp_path, _nmos(PAD, AIN), **options)
    assert run.ports == ["AIN|PAD", "G", "S", "vsubs"]
    assert run.labels("AIN|PAD")["separate_pins"] is False
    assert run.labels("AIN|PAD")["reason"] == reason
    assert len(run.net("AIN|PAD")["terminals"]) == 1
    assert run.deck == joined_deck(_nmos(PAD, AIN), **options)


def test_a_label_on_a_step_in_the_wire_has_no_cross_section(tmp_path, joined_deck):
    def stepped(*labels):
        layout = _wire(*labels)
        _draw(layout.top_cell(), METAL1, 12000, 300, 22400, 1100)
        return layout

    step = ("MID", 12000, 500)
    run = _Run(tmp_path, stepped(PAD, step))
    assert run.ports == ["MID|PAD"]
    assert run.labels("MID|PAD")["reason"] == "unplaced_label"
    assert run.deck == joined_deck(stepped(PAD, step))

    # Under ties the other labels are still pins, and MID keeps its tie.
    tied = tmp_path / "tied"
    tied.mkdir()
    run = _Run(
        tied,
        stepped(PAD, step, AIN),
        declared_pins=frozenset({"AIN", "MID", "PAD"}),
        tie_declared_pins=True,
    )
    assert sorted(run.ports) == ["AIN", "MID", "PAD"]
    assert [card[1:3] for card in run.ties()] == [["MID", "AIN"]]
    assert run.ohms("AIN", "PAD")["AIN", "PAD"] > 1


def test_a_refused_reduction_keeps_the_joined_pin(tmp_path, joined_deck, monkeypatch):
    monkeypatch.setattr(
        "klayout_tools.extract_resistance_network._reduce_mapped_network",
        lambda *_: (None, "singular_system"),
    )
    run = _Run(tmp_path, _nmos(PAD, AIN))
    assert run.ports == ["AIN|PAD", "G", "S", "vsubs"]
    assert run.labels("AIN|PAD")["reason"] == "singular_system"
    assert len(run.net("AIN|PAD")["terminals"]) == 1
    assert run.deck == joined_deck(_nmos(PAD, AIN))


def test_scope_follows_the_pin_source_labels_and_refuses_what_has_no_position():
    site = PinSite("A", "metal0", 0, 0)
    other = PinSite("B", "metal0", 5, 0)
    scope = PinLabelScope({"a": {7}, "b": {7, 9}}, selected={7: {"A"}})
    assert scope.admits(7, site) and not scope.admits(7, other)
    assert scope.admits(8, other)  # a net the pin-source probe did not reach
    assert scope.available(7, "A") and not scope.available(7, "b")
    assert not scope.available(7, "x.y")  # a hierarchical path

    def net(name, subcircuit_pins=0):
        return SimpleNamespace(
            cluster_id=7,
            expanded_name=lambda: name,
            subcircuit_pin_count=lambda: subcircuit_pins,
        )

    free = PinLabelScope({})
    assert _usable_sites(net("A,B"), {other, site}, free, False) == [site, other]
    for joined, reason in (
        (net("A,B", 1), "subcircuit_pins"),
        (net("A,B,vsubs"), "unplaced_label"),
    ):
        with pytest.raises(_StaysJoined, match=reason):
            _usable_sites(joined, {site, other}, free, False)


def test_no_scope_and_no_retie_outside_the_network_mode():
    assert pin_label_scope(False, None, None, None) is None
    tie = {"net": "A|B", "pin": "A", "tied_pins": ["B"]}
    renames = {"ties": [tie], "findings": []}
    entries = [{"net": "A"}, {"net": "A", "_split_pins": SplitPins(("A", "B"))}]
    retie_split_pins((entries, [], {}), renames, [])
    assert renames["ties"] == [tie]
