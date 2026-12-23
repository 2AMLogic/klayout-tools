"""The per-net cut-landing inventory of ``klt extract --parasitics``
(issue #10571).

The written star counts conductor sheet resistance only. ``parasitics.nets[].
cut_landings`` says what that leaves out: every contact/via landing of the
net by role pair, cut count and the deck's per-cut ohms; the cuts it does not
list are in ``tests/test_extract_unlisted_cuts.py``. These tests pin the
three states the report has to tell apart (an unpriced landing, a priced
zero, a net with no landings), the hand-computed cases of the issue's
acceptance criteria (the SKY130 mixed-contact fixture and the GF180MCU
inverter), and that nothing the star writes moves.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.resistance_graph_fixtures import (
    drop_sg13g2_cuts,
    make_sg13g2_two_level_layout,
    make_sky130_mixed_contact_layout,
)
from klayout_tools.extract_base import PARASITIC_MODEL_SCOPE
from klayout_tools.extract_cut_landings import count_landings, source_drain_regions
from test_extract import _write_gds, run_extract

GF180_INVERTER = (
    Path(__file__).parent
    / "corpus"
    / "gf180mcu"
    / "gf180mcu_fd_sc_mcu9t5v0__clkinv_1.gds"
)
SKY130_INVERTER = (
    Path(__file__).parent / "corpus" / "sky130" / "sky130_fd_sc_hd__inv_1.gds"
)

_LICON_OHM = 152.0  # sky130 PARASITICS.poly_contact, nominal
_MCON_OHM = 9.3  # sky130 PARASITICS.cuts, li1 -> met1
_MIXED_CONTACT_CUTS_OHM = _LICON_OHM + _MCON_OHM


def _cut(box: kdb.Box) -> kdb.Region:
    return kdb.Region(box)


def _by_net(report: dict) -> dict[str, dict]:
    return {entry["net"]: entry for entry in report["parasitics"]["nets"]}


# -- unit level: the landing test itself --------------------------------------


def _mos_netlist() -> tuple[kdb.Netlist, kdb.Net, kdb.Net]:
    """A circuit with one net carrying the ``S`` terminal of one MOS3 device
    and the ``D`` terminal of another. The netlist stays alive as long as
    its nets are used: a KLayout object outlives its owner only as a dangling
    reference."""
    netlist = kdb.Netlist()
    mos = kdb.DeviceClassMOS3Transistor()
    netlist.add(mos)
    top = kdb.Circuit()
    netlist.add(top)
    net, gate, other = (top.create_net(name) for name in ("N", "G", "A"))
    for terminals in (
        (("S", net), ("G", gate), ("D", other)),
        (("S", other), ("G", gate), ("D", net)),
    ):
        device = top.create_device(mos)
        for name, pin in terminals:
            device.connect_terminal(name, pin)
    return netlist, net, gate


def test_source_drain_regions_unions_terminal_shapes_per_role():
    """Shapes come from the net's MOS ``S``/``D`` terminals and are kept only
    on a registered source/drain layer: a shape on another layer is ignored,
    several terminals of one role fold into one region, and a net with no
    source/drain terminal has none."""
    netlist, net, gate = _mos_netlist()
    source, drain = (ref.device() for ref in net.each_terminal())
    shapes = {
        (source.id(), "S"): {
            3: _cut(kdb.Box(0, 0, 10, 10)),
            7: _cut(kdb.Box(0, 0, 10, 10)),
        },
        (source.id(), "G"): {3: _cut(kdb.Box(0, 0, 10, 10))},
        (drain.id(), "D"): {9: _cut(kdb.Box(50, 0, 60, 10)), 12: kdb.Region()},
    }

    class _L2n:
        def shapes_of_terminal(self, terminal):
            return shapes[(terminal.device().id(), terminal.terminal_def().name)]

    layers = {3: "nfet_sd", 9: "nfet_sd", 12: "pfet_sd"}
    regions = source_drain_regions(_L2n(), net, layers)
    assert set(regions) == {"nfet_sd"}
    assert regions["nfet_sd"].count() == 2
    assert source_drain_regions(_L2n(), gate, layers) == {}
    assert netlist


def test_count_landings_lists_two_sided_cuts_and_counts_the_rest():
    """A cut is a landing when it overlaps the upper conductor and one of the
    lower ones; a cut on the upper conductor alone, or off it, is counted as
    unlisted. Parallel cuts of one type are counted one each."""
    metal0 = kdb.Region(kdb.Box(0, 0, 1000, 200))
    conductors = {
        "metal0": metal0,
        "poly": kdb.Region(kdb.Box(0, 0, 300, 200)),
        "nfet_sd": kdb.Region(kdb.Box(600, 0, 1000, 200)),
    }
    cuts = kdb.Region()
    for box in (
        kdb.Box(50, 50, 150, 150),  # poly landing
        kdb.Box(200, 50, 300, 150),  # poly landing, beside the first
        kdb.Box(650, 50, 750, 150),  # source/drain landing
        kdb.Box(450, 50, 550, 150),  # metal0 only: where current leaves
        kdb.Box(1200, 50, 1300, 150),  # off every conductor
    ):
        cuts.insert(box)
    assert count_landings(
        cuts.merged(), ("nfet_sd", "pfet_sd", "poly"), "metal0", conductors
    ) == ({("nfet_sd", "metal0"): 1, ("poly", "metal0"): 2}, 2)


def test_count_landings_takes_a_cut_touching_two_lower_roles_in_priority_order():
    conductors = {
        "metal0": kdb.Region(kdb.Box(0, 0, 1000, 200)),
        "poly": kdb.Region(kdb.Box(0, 0, 1000, 200)),
        "pfet_sd": kdb.Region(kdb.Box(0, 0, 1000, 200)),
    }
    assert count_landings(
        _cut(kdb.Box(50, 50, 150, 150)),
        ("nfet_sd", "pfet_sd", "poly"),
        "metal0",
        conductors,
    ) == ({("pfet_sd", "metal0"): 1}, 0)


def test_count_landings_counts_a_touching_pair_as_one_cut():
    """One merged cut-layer polygon is one cut, the unit the graph prices."""
    conductors = {
        "metal0": kdb.Region(kdb.Box(0, 0, 1000, 200)),
        "metal1": kdb.Region(kdb.Box(0, 0, 1000, 200)),
    }
    apart = kdb.Region()
    apart.insert(kdb.Box(50, 50, 150, 150))
    apart.insert(kdb.Box(200, 50, 300, 150))
    touching = kdb.Region()
    touching.insert(kdb.Box(50, 50, 150, 150))
    touching.insert(kdb.Box(150, 50, 250, 150))
    assert count_landings(apart.merged(), ("metal0",), "metal1", conductors) == (
        {("metal0", "metal1"): 2},
        0,
    )
    assert count_landings(touching.merged(), ("metal0",), "metal1", conductors) == (
        {("metal0", "metal1"): 1},
        0,
    )


def test_count_landings_without_the_upper_conductor_or_without_cuts():
    conductors = {"metal0": kdb.Region(kdb.Box(0, 0, 1000, 200))}
    cuts = _cut(kdb.Box(50, 50, 150, 150))
    assert count_landings(cuts, ("metal0",), "metal1", conductors) == ({}, 1)
    assert count_landings(kdb.Region(), ("metal0",), "metal1", {"metal1": cuts}) == (
        {},
        0,
    )


# -- the written star is unchanged, the omission is inventoried ---------------


def test_mixed_contact_inventory_accounts_for_the_series_cuts(tmp_path):
    """Issue #10571's SKY130 fixture: poly -licon-> li1 -mcon-> met1 in
    series. The star's resistance is the three strips' sheet resistance, the
    two landings are listed at their deck nominals, and the one-sided licon
    (poly only) and via (met1 only) are where current leaves the conductor,
    not landings."""
    path = _write_gds(make_sky130_mixed_contact_layout(), tmp_path / "mixed.gds")
    report = run_extract(
        path, "sky130", output=str(tmp_path / "mixed.spice"), parasitics=True
    )
    (entry,) = report["parasitics"]["nets"]
    assert entry["cut_landings"] == [
        {
            "lower_role": "metal0",
            "upper_role": "metal1",
            "cut_count": 1,
            "ohm_per_cut": _MCON_OHM,
        },
        {
            "lower_role": "poly",
            "upper_role": "metal0",
            "cut_count": 1,
            "ohm_per_cut": _LICON_OHM,
        },
    ]
    omitted = sum(
        landing["cut_count"] * landing["ohm_per_cut"]
        for landing in entry["cut_landings"]
    )
    assert omitted == pytest.approx(_MIXED_CONTACT_CUTS_OHM)
    # The star carries the strips alone: 48.2 ohm/sq over 4 um, 12.8 over
    # 3.7 um and 0.125 over 1.7 um, all 0.17 um wide.
    strips = 48.2 * 4000 / 170 + 12.8 * 3700 / 170 + 0.125 * 1700 / 170
    assert entry["resistance_ohm"] == pytest.approx(strips, rel=1e-6)
    assert sum(layer["resistance_ohm"] for layer in entry["by_layer"]) == pytest.approx(
        strips, rel=1e-6
    )
    assert report["parasitics"]["model_revision"] == 4


def test_inventory_ignores_the_graph_cut_override(tmp_path):
    """``cut_landings`` prices every landing from the deck, whatever
    ``--resistance-graph-r-cut`` asks the graph to use."""
    path = _write_gds(make_sky130_mixed_contact_layout(), tmp_path / "mixed.gds")
    plain = run_extract(
        path, "sky130", output=str(tmp_path / "plain.spice"), parasitics=True
    )
    ideal = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "ideal.spice"),
        parasitics=True,
        resistance_graph=True,
        resistance_graph_r_cut_ohm=0.0,
    )
    (plain_entry,) = plain["parasitics"]["nets"]
    (ideal_entry,) = ideal["parasitics"]["nets"]
    assert ideal_entry["cut_landings"] == plain_entry["cut_landings"]
    # The graph's own pair value does follow the override: with ideal cuts
    # it is the strips' series sum, which the star also reports.
    assert ideal_entry["resistance_graph"]["pair_resistance_ohm"][0][
        1
    ] == pytest.approx(plain_entry["resistance_ohm"], rel=1e-6)


def test_gf180_inverter_inventory_preserves_the_conductor_totals(tmp_path):
    """Issue #10571's reproduction: the GF180MCU clock inverter's ``ZN``
    keeps its 0.9314 ohm conductor total, its single ``metal0`` layer row and
    its two 0.4657 ohm SPICE legs, and now lists the three source/drain
    landings the star leaves out."""
    report = run_extract(
        str(GF180_INVERTER),
        "gf180mcu",
        output=str(tmp_path / "inv.spice"),
        parasitics=True,
    )
    zn = _by_net(report)["ZN"]
    assert zn["cut_landings"] == [
        {
            "lower_role": "nfet_sd",
            "upper_role": "metal0",
            "cut_count": 1,
            "ohm_per_cut": 6.3,
        },
        {
            "lower_role": "pfet_sd",
            "upper_role": "metal0",
            "cut_count": 2,
            "ohm_per_cut": 5.2,
        },
    ]
    assert zn["resistance_ohm"] == 0.9314
    assert zn["by_layer"] == [
        {"layer": "metal0", "resistance_ohm": 0.9314, "capacitance_ff": 0.329147}
    ]
    assert [leg["resistance_ohm"] for leg in zn["terminals"]] == [0.4657, 0.4657]
    netlist = Path(report["netlist_path"]).read_text()
    assert "RZN_t0 ZN__t0 ZN 0.4657" in netlist
    assert "RZN_t1 ZN__t1 ZN 0.4657" in netlist
    assert report["parasitics"]["model_revision"] == 4
    # Every other net is inventoried by the same rule.
    assert {name: entry["cut_landings"] for name, entry in _by_net(report).items()} == {
        "I": [
            {
                "lower_role": "poly",
                "upper_role": "metal0",
                "cut_count": 2,
                "ohm_per_cut": 8.0,
            }
        ],
        "VDD": [
            {
                "lower_role": "pfet_sd",
                "upper_role": "metal0",
                "cut_count": 2,
                "ohm_per_cut": 5.2,
            }
        ],
        "VSS": [
            {
                "lower_role": "nfet_sd",
                "upper_role": "metal0",
                "cut_count": 1,
                "ohm_per_cut": 6.3,
            }
        ],
        "ZN": zn["cut_landings"],
    }


def test_gf180_pair_resistance_brackets_the_parallel_and_series_cut_bounds(tmp_path):
    """How to read a count: ``ZN``'s two pfet cuts share one drain, so they
    are in parallel (5.2 / 2 ohm) while the nfet cut is on the other branch
    in series. Re-pricing the cuts inside the same graph moves the
    device-to-device pair by 6.3 + 2.6 ohm at least and by 6.3 + 2 x 5.2 at
    most -- above the star's whole 0.9314 ohm series sum either way."""
    kw = {"parasitics": True, "resistance_graph": True}
    deck_cuts = _by_net(
        run_extract(
            str(GF180_INVERTER), "gf180mcu", output=str(tmp_path / "d.spice"), **kw
        )
    )["ZN"]
    ideal_cuts = _by_net(
        run_extract(
            str(GF180_INVERTER),
            "gf180mcu",
            output=str(tmp_path / "i.spice"),
            resistance_graph_r_cut_ohm=0.0,
            **kw,
        )
    )["ZN"]
    assert deck_cuts["cut_landings"] == ideal_cuts["cut_landings"]

    def pair(entry: dict) -> float:
        return entry["resistance_graph"]["pair_resistance_ohm"][0][1]

    assert pair(deck_cuts) > deck_cuts["resistance_ohm"]
    assert pair(ideal_cuts) < deck_cuts["resistance_ohm"]
    moved = pair(deck_cuts) - pair(ideal_cuts)
    assert 6.3 + 5.2 / 2 <= moved <= 6.3 + 2 * 5.2


@pytest.mark.parametrize(("corner", "ohm_per_cut"), [("hrlc", 15.0), ("lrhc", 0.0)])
def test_cut_price_follows_the_selected_corner_and_keeps_a_published_zero(
    tmp_path, corner, ohm_per_cut
):
    """``ohm_per_cut`` is the deck value at the selected corner; GF180MCU's
    low-R corner prices every cut at a published 0 ohm, reported as ``0.0``,
    not as unpriced."""
    report = run_extract(
        str(GF180_INVERTER),
        "gf180mcu",
        output=str(tmp_path / "inv.spice"),
        parasitics=True,
        deck_options={"parasitic_corner": corner},
    )
    zn = _by_net(report)["ZN"]
    assert [
        (landing["lower_role"], landing["cut_count"]) for landing in zn["cut_landings"]
    ] == [
        ("nfet_sd", 1),
        ("pfet_sd", 2),
    ]
    assert {landing["ohm_per_cut"] for landing in zn["cut_landings"]} == {ohm_per_cut}
    assert None not in {landing["ohm_per_cut"] for landing in zn["cut_landings"]}


# -- unpriced landings and nets without landings ------------------------------


def test_sky130_source_drain_contacts_are_listed_unpriced(tmp_path):
    """sky130 curates no ``diffusion_contacts`` row. The source/drain
    landings are still counted -- the omission is real -- with
    ``ohm_per_cut: null``, while the poly contact carries its deck value."""
    report = run_extract(
        str(SKY130_INVERTER),
        "sky130",
        output=str(tmp_path / "inv.spice"),
        parasitics=True,
    )
    by_net = _by_net(report)
    assert by_net["A"]["cut_landings"] == [
        {
            "lower_role": "poly",
            "upper_role": "metal0",
            "cut_count": 1,
            "ohm_per_cut": 152.0,
        }
    ]
    assert by_net["Y"]["cut_landings"] == [
        {
            "lower_role": "nfet_sd",
            "upper_role": "metal0",
            "cut_count": 2,
            "ohm_per_cut": None,
        },
        {
            "lower_role": "pfet_sd",
            "upper_role": "metal0",
            "cut_count": 3,
            "ohm_per_cut": None,
        },
    ]
    assert by_net["VGND"]["cut_landings"][0]["ohm_per_cut"] == 9.3


def test_a_net_without_cuts_has_no_landings(tmp_path):
    """A net drawn on one metal level only has an empty inventory, which is
    a third state, distinct from an unpriced landing."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(68, 20)).insert(kdb.Box(0, 0, 2000, 300))
    top.shapes(layout.layer(68, 5)).insert(kdb.Text("W", kdb.Trans(1000, 150)))
    report = run_extract(
        _write_gds(layout, tmp_path / "wire.gds"),
        "sky130",
        output=str(tmp_path / "wire.spice"),
        parasitics=True,
    )
    (entry,) = report["parasitics"]["nets"]
    assert entry["cut_landings"] == []
    assert entry["unlisted_cut_count"] == 0


def test_an_uncurated_landing_type_is_listed_unpriced(tmp_path, monkeypatch):
    """sg13g2 prices the Metal1-Metal2 landing at 9 ohm; with the deck's
    ``cuts`` removed the same landing is counted with ``ohm_per_cut: null``.
    The fixture's ``Cont`` touches Metal1 alone, so it is not a landing."""
    path = _write_gds(make_sg13g2_two_level_layout(), tmp_path / "sg.gds")
    kw = {"output": str(tmp_path / "sg.spice"), "parasitics": True}
    priced = run_extract(path, "sg13g2", **kw)["parasitics"]["nets"][0]["cut_landings"]
    assert priced == [
        {
            "lower_role": "metal0",
            "upper_role": "metal1",
            "cut_count": 1,
            "ohm_per_cut": 9.0,
        }
    ]
    drop_sg13g2_cuts(monkeypatch)
    unpriced = run_extract(path, "sg13g2", **kw)["parasitics"]["nets"][0][
        "cut_landings"
    ]
    assert unpriced == [
        {
            "lower_role": "metal0",
            "upper_role": "metal1",
            "cut_count": 1,
            "ohm_per_cut": None,
        }
    ]


# -- the model says so, in the JSON and in the written netlist -----------------


def test_model_scope_states_that_cut_resistance_is_left_out(tmp_path):
    scope = PARASITIC_MODEL_SCOPE["resistance"]
    assert (
        "contact and via (cut) resistance is not part of the written star or ladder"
        in scope
    )
    assert "`cut_landings[]`" in scope
    assert "`unlisted_cut_count`" in scope
    assert "`--resistance-graph`" in scope
    report = run_extract(
        str(GF180_INVERTER),
        "gf180mcu",
        output=str(tmp_path / "inv.spice"),
        parasitics=True,
    )
    assert report["parasitics"]["model"]["resistance"] == scope
    header = Path(report["netlist_path"]).read_text().splitlines()
    assert header[1] == "* parasitic model (--parasitics):"
    assert f"* - resistance: {scope}" in header


def test_extract_docs_document_the_cut_landing_inventory():
    """Doc contract (issue #10571): the model-scope table, the JSON example
    and the SPICE header example in ``docs/cli/extract.md`` carry the
    resistance scope verbatim, and the field is documented."""
    text = (Path(__file__).parent.parent / "docs" / "cli" / "extract.md").read_text()
    scope = PARASITIC_MODEL_SCOPE["resistance"]
    assert f'| `resistance`  | `"{scope}"` |' in text
    assert f'"resistance": "{scope}",' in text
    assert f"* - resistance: {scope}" in text
    assert "`cut_landings`" in text
    assert "| `unlisted_cut_count` | integer |" in text
    assert "nets[].cut_landings" in text
    assert "#10571" in text
    for phrase in (
        "unpriced",
        "priced zero",
        "in parallel",
    ):
        assert phrase in text
