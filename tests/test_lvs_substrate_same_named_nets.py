"""Disjoint NMOS bulk nets that share one name (issue #11233).

Inline extraction keeps one name per label text, so two gf180mcu DNWELL
islands whose substrate taps each read ``VSS`` are two ``kdb.Net`` objects
both called ``VSS``. The flat bulk census that answers a substrate-layer LEF
pin judged each body by that string, so a tap network fragmented into
same-labelled islands read as one tied network and the pin matched. Bulk nets
are now spelled by net with the rule the power rows use (#11196): the later
net is ``VSS$1`` and does not satisfy an expectation of ``VSS``.

Real-extraction controls run at the ``run_lvs`` entry point on a DNWELL-island
row adapted from ``test_extract_body_nets_isolated_region.py``; unit tests pin
the census, the finding and the synthesized identity's reading.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools.extract import extract_netlist_from_layout
from klayout_tools.lvs_power_pins import _respelled_nets
from klayout_tools.lvs_substrate import (
    NmosBody,
    nmos_bodies,
    substrate_pin_findings,
)
from test_abstract_nwell_body_pins import _lef, _lvs
from test_abstract_substrate_body_pins import _substrate_finding, _write

_CELL = "ROW_A"
_PINS = {"A": "SIGNAL", "Y": "SIGNAL", "VPW": "GROUND"}
_LEF = _lef(
    _CELL,
    [
        ("A", "SIGNAL", "Metal1", [(0.0, 0.2, 0.4, 0.8)]),
        ("Y", "SIGNAL", "Metal1", [(1.6, 0.2, 2.0, 0.8)]),
        ("VPW", "GROUND", "Pwell", [(-0.9, -0.9, 2.9, 1.9)]),
    ],
)
_PITCH = 20000
_EXPECTED = {"VPW": "VSS"}
_METHOD = {"method": "flat-device-bulk", "pins": ["VPW"]}


def _groups(finding: dict) -> list[tuple[str, int]]:
    return [(group["net"], group["instance_count"]) for group in finding["nets"]]


# --- A gf180mcu DNWELL-island row ---------------------------------------------


def _island_cell(layout: kdb.Layout) -> kdb.Cell:
    """``ROW_A``: one NMOS inside its own DNWELL island, with a substrate tie
    (Pplus over ``Comp``, contacted to ``Metal1``) that carries no label --
    each placement's tie is labelled in ``top``, so two placements of one
    master can be tied to different nets while both declare ``VPW``."""
    cell = layout.create_cell(_CELL)

    def draw(layer, datatype, box):
        cell.shapes(layout.layer(layer, datatype)).insert(box)

    draw(22, 0, kdb.Box(0, 0, 2000, 1000))  # Comp
    draw(30, 0, kdb.Box(800, -200, 1200, 1200))  # Poly2 (gate)
    draw(33, 0, kdb.Box(100, 300, 300, 700))  # Contact (S)
    draw(33, 0, kdb.Box(1700, 300, 1900, 700))  # Contact (D)
    draw(34, 0, kdb.Box(0, 200, 400, 800))  # Metal1 (S)
    draw(34, 0, kdb.Box(1600, 200, 2000, 800))  # Metal1 (D)
    draw(12, 0, kdb.Box(-900, -900, 2900, 1900))  # DNWELL island
    draw(22, 0, kdb.Box(-700, -700, -500, -100))  # tie Comp
    draw(31, 0, kdb.Box(-700, -700, -500, -100))  # Pplus
    draw(33, 0, kdb.Box(-680, -650, -520, -150))  # tie contact
    draw(34, 0, kdb.Box(-750, -600, -450, -200))  # Metal1
    return cell


def _island_row(
    *, ties: tuple[str | None, ...], strap: bool = False, stray: bool = False
) -> kdb.Layout:
    """One placement of ``ROW_A`` per ``ties`` entry, its tie labelled with it
    (``None``: no label, an open island). ``strap`` joins the ties' ``Metal1``
    into one net; ``stray`` adds a separate ``VSS``-labelled ``Metal1`` strap
    no body reaches."""
    layout = kdb.Layout()
    cell = _island_cell(layout)
    top = layout.create_cell("top")
    labels = top.shapes(layout.layer(34, 10))
    for index, tie in enumerate(ties):
        x = index * _PITCH
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(x, 0)))
        if tie is not None:
            labels.insert(kdb.Text(tie, kdb.Trans(x - 600, -400)))
        for name, dx in ((f"a{index}", 200), (f"y{index}", 1800)):
            labels.insert(kdb.Text(name, kdb.Trans(x + dx, 500)))
    if strap:
        top.shapes(layout.layer(34, 0)).insert(
            kdb.Box(-750, -600, (len(ties) - 1) * _PITCH - 450, -200)
        )
    if stray:
        top.shapes(layout.layer(34, 0)).insert(kdb.Box(60000, 60000, 62000, 61000))
        labels.insert(kdb.Text("VSS", kdb.Trans(61000, 60500)))
    return layout


def _power(tmp_path, expected, *, join: bool = False, **row) -> dict:
    lef = tmp_path / "row.lef"
    lef.write_text(_LEF)
    layout = {
        "file": _write(tmp_path, _island_row(**row), "islands.gds"),
        "deck": "gf180mcu",
        "top": "top",
        "abstract_cells": [_CELL],
        "abstract_cell_lef": [str(lef)],
    }
    if join:
        layout["join_same_named_nets"] = True
    return _lvs(
        tmp_path,
        None,
        str(lef),
        _CELL,
        _PINS,
        ("A", "Y"),
        len(row["ties"]),
        expected,
        layout=layout,
    )


def test_bodies_split_across_same_named_islands_are_a_mismatch(tmp_path):
    """Two DNWELL islands, each tapped and labelled ``VSS``: two nets. Every
    body attributable to ``VPW`` must reach ``VSS``; the later island's is
    ``VSS$1``, which is named, where the row read as one tied network."""
    power = _power(tmp_path, _EXPECTED, ties=("VSS", "VSS"))
    assert power["status"] == "mismatch"
    assert power["substrate_pin_method"] == _METHOD
    finding = _substrate_finding(power, "VPW")
    assert finding["rule"] == "power.unexpected_pin_net"
    assert finding["expected_net"] == "VSS"
    assert _groups(finding) == [("VSS$1", 1)]
    assert finding["instance_count"] == 2
    assert "1 of 2 NMOS device(s)" in finding["description"]
    assert "'VSS$1' (1 NMOS device(s))" in finding["description"]


@pytest.mark.parametrize(
    "ties, respelled",
    [(("VSS", "vss"), "vss$1"), (("vss", "VSS"), "VSS$1")],
    ids=["lower-case-second", "upper-case-second"],
)
def test_names_differing_only_in_case_are_two_nets(tmp_path, ties, respelled):
    """The finding compares names upper-cased, so ``vss`` beside ``VSS`` is
    the same collision whichever spelling comes first: the later net is
    respelled and named."""
    power = _power(tmp_path, _EXPECTED, ties=ties)
    assert power["status"] == "mismatch"
    assert _groups(_substrate_finding(power, "VPW")) == [(respelled, 1)]


def test_one_label_per_island_names_the_other_rail(tmp_path):
    """Control: the same row with a distinct label on the second island
    reports it as before -- the fixture does tell the islands apart."""
    power = _power(tmp_path, _EXPECTED, ties=("VSS", "OTHER"))
    assert power["status"] == "mismatch"
    assert _groups(_substrate_finding(power, "VPW")) == [("OTHER", 1)]


def test_a_tap_network_drawn_as_one_net_still_matches(tmp_path):
    """Both islands' ties strapped together are one ``VSS``: every body on
    the unsuffixed net, no finding."""
    power = _power(tmp_path, _EXPECTED, ties=("VSS", "VSS"), strap=True)
    assert power["status"] == "match", power["findings"]
    assert power["findings"] == []
    assert power["substrate_pin_method"] == _METHOD


def test_join_same_named_nets_still_matches(tmp_path):
    """``layout.join_same_named_nets: true`` declares the two ``VSS`` islands
    connected, and the flat extraction that reads the bulk nets honours it:
    one net, every body on it."""
    power = _power(tmp_path, _EXPECTED, ties=("VSS", "VSS"), join=True)
    assert power["status"] == "match", power["findings"]
    assert power["findings"] == []
    assert power["substrate_pin_method"] == _METHOD


def test_a_body_less_net_of_the_same_name_follows_net_order(tmp_path):
    """Every body on one island tied ``VSS``; a separate ``VSS``-labelled
    strap no body reaches. Which of the two keeps the bare name follows
    ``each_net()`` order: here the tap's net is the earlier one, so it stays
    ``VSS`` and the pin matches, and the strap is the ``VSS$1``. Had the strap
    come first, the tap's net would read ``VSS$1`` and the pin mismatched --
    the unsuffixed net alone satisfies the expectation, as for the power
    rows."""
    gds = _write(tmp_path, _island_row(ties=("VSS",), stray=True), "stray.gds")
    extraction = extract_netlist_from_layout(gds, "gf180mcu", top="top")
    (circuit,) = extraction[0].each_circuit()
    assert [net.expanded_name() for net in circuit.each_net()].count("VSS") == 2
    assert [spelling for _, spelling in _respelled_nets(circuit)] == ["VSS$1"]
    assert [body.net for body in nmos_bodies(extraction[0], "nfet", "top")] == ["VSS"]

    power = _power(tmp_path, _EXPECTED, ties=("VSS",), stray=True)
    assert power["status"] == "match", power["findings"]
    assert power["findings"] == []


# --- Unit: the census, the finding and the synthesized identity ---------------


def _bulk_netlist(**circuits: list[str]) -> kdb.Netlist:
    """One circuit per keyword holding one net per listed name -- repeated
    names included -- and one ``nfet`` per net, its body terminal on it."""
    netlist = kdb.Netlist()
    nfet = kdb.DeviceClassMOS4Transistor()
    nfet.name = "nfet"
    netlist.add(nfet)
    for name, net_names in circuits.items():
        circuit = kdb.Circuit()
        circuit.name = name
        netlist.add(circuit)
        for net_name in net_names:
            circuit.create_device(nfet).connect_terminal(
                3, circuit.create_net(net_name)
            )
    return netlist


def test_census_spells_same_named_bulk_nets_apart():
    """The analogue of the power rows: a later net of a name an earlier net
    of the circuit holds is ``VSS$1``, ``vss$2``, ... in ``each_net()`` order;
    per circuit, so each circuit's only ``VSS`` stays ``VSS``."""
    bodies = nmos_bodies(_bulk_netlist(TOP=["VSS", "VSS", "vss"]), "nfet")
    assert [body.net for body in bodies] == ["VSS", "VSS$1", "vss$2"]
    bodies = nmos_bodies(_bulk_netlist(TOP=["VSS"], BLOCK=["VSS"]), "nfet")
    assert [body.net for body in bodies] == ["VSS", "VSS"]


def test_finding_names_the_later_same_named_bulk_net_only():
    """Only the unsuffixed net satisfies the expectation, so of two same-named
    islands the later one is named and the first is not; one net, or a
    distinct second label, reads as before."""
    (finding,) = substrate_pin_findings(
        "VPW", "VSS", nmos_bodies(_bulk_netlist(TOP=["VSS", "VSS"]), "nfet"), "vsubs"
    )
    assert _groups(finding) == [("VSS$1", 1)]
    assert finding["instance_count"] == 2
    (finding,) = substrate_pin_findings(
        "VPW", "VSS", nmos_bodies(_bulk_netlist(TOP=["VSS", "vss"]), "nfet"), "vsubs"
    )
    assert _groups(finding) == [("vss$1", 1)]
    assert (
        substrate_pin_findings(
            "VPW", "VSS", nmos_bodies(_bulk_netlist(TOP=["VSS"]), "nfet"), "vsubs"
        )
        == []
    )


def test_synthesized_identity_keeps_its_reading_under_a_suffix():
    """A drawn net of the same name can make the deck's synthesized substrate
    identity the later net. ``vsubs$1`` is still the synthesized global: never
    a match, with the same hint, including the one for a declared net that
    differs from it only in case."""
    bodies = [NmosBody("vsubs$1"), NmosBody("vsubs$1")]
    (finding,) = substrate_pin_findings("VNB", "VSUBS", bodies, "vsubs")
    assert _groups(finding) == [("vsubs$1", 2)]
    assert (
        "'vsubs' (or vsubs_iso<n>) is the deck's synthesized substrate global"
        in (finding["description"])
    )
    assert "differs from it only in case" in finding["description"]
    (finding,) = substrate_pin_findings(
        "VNB", "VGND", [NmosBody("vsubs_iso1$1")], "vsubs"
    )
    assert _groups(finding) == [("vsubs_iso1$1", 1)]
    assert "synthesized substrate global" in finding["description"]
    # A drawn rail of another name that a same-named net respelled is still
    # judged by its own name: the later of two `vgnd`s is offending with no
    # synthesized-identity hint.
    (finding,) = substrate_pin_findings("VNB", "VGND", [NmosBody("vgnd$1")], "vsubs")
    assert _groups(finding) == [("vgnd$1", 1)]
    assert "is the deck's synthesized substrate global" not in finding["description"]
