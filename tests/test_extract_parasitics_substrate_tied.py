"""``klt extract --parasitics`` marks nets a drawn tap joins to the substrate
(issue #11145).

Such a net keeps its own label and still gets a ground capacitor, which returns
to the synthesized ``vsubs`` node the netlist writes separately. The report has
to say so, from connectivity, when no other label shares the substrate net.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from klayout_tools.extract_substrate_nets import attach_substrate_globals
from test_abstract_pin_net_join import _pad_layout
from test_extract import _write_gds
from test_extract_body_nets_isolated_region import _make_gf180mcu_isolated_nmos_layout

#: sky130 drawing layers.
NWELL = (64, 20)
TAP = (65, 44)
NSDM = (93, 44)
PSDM = (94, 20)
LICON = (66, 44)
LI1 = (67, 20)
LI1_TEXT = (67, 5)
MCON = (67, 44)
MET1 = (68, 20)

WARNING = "joined to a substrate global"


def _draw(layout: kdb.Layout, layer: tuple[int, int], *box: int) -> None:
    layout.top_cell().shapes(layout.layer(*layer)).insert(kdb.Box(*box))


def _label(layout: kdb.Layout, text: str, x: int, y: int) -> None:
    layout.top_cell().shapes(layout.layer(*LI1_TEXT)).insert(
        kdb.Text(text, kdb.Trans(x, y))
    )


def _wire(layout: kdb.Layout, text: str, x: int) -> None:
    """A labelled li1 wire with no contact: tied to nothing."""
    _draw(layout, LI1, x, 0, x + 2000, 400)
    _label(layout, text, x + 1000, 200)


def _tap(layout: kdb.Layout, text: str | None, x: int) -> None:
    """A labelled li1 wire contacted down to a p+ tap outside any n-well."""
    _draw(layout, LI1, x, 0, x + 2000, 400)
    _draw(layout, TAP, x, 0, x + 400, 400)
    _draw(layout, PSDM, x - 100, -100, x + 500, 500)
    _draw(layout, LICON, x + 110, 110, x + 280, 280)
    if text:
        _label(layout, text, x + 1000, 200)


def _new_layout() -> kdb.Layout:
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("TOP")
    return layout


def _extract(tmp_path: Path, layout: kdb.Layout, deck: str = "sky130", **options):
    path = _write_gds(layout, tmp_path / "in.gds")
    return run_extract(
        path, deck, output=str(tmp_path / "out.spice"), parasitics=True, **options
    )


def _globals_by_net(report) -> dict[str, list[str]]:
    return {n["net"]: n["substrate_globals"] for n in report["parasitics"]["nets"]}


def _substrate_warnings(report) -> list[str]:
    return [w for w in report["warnings"] if WARNING in w]


def test_the_only_substrate_label_is_marked_and_its_card_kept(tmp_path):
    layout = _new_layout()
    _tap(layout, "A", 0)

    report = _extract(tmp_path, layout)

    assert report["merged_net_labels"] == []
    assert _globals_by_net(report) == {"A": ["vsubs"]}
    (warning,) = _substrate_warnings(report)
    assert "1 net(s)" in warning and "'A' (vsubs)" in warning
    # Flagged, not omitted: the capacitance and its netlist card stay.
    (entry,) = report["parasitics"]["nets"]
    assert entry["capacitance_ff"] > 0
    netlist = Path(report["netlist_path"]).read_text()
    assert any(
        line.startswith("CA ") and line.split()[2] == "vsubs"
        for line in netlist.splitlines()
    )


def test_two_labelled_taps_merge_into_one_marked_net(tmp_path):
    layout = _new_layout()
    _tap(layout, "A", 0)
    _tap(layout, "B", 5000)

    report = _extract(tmp_path, layout)

    assert len(report["merged_net_labels"]) == 1
    assert list(_globals_by_net(report).values()) == [["vsubs"]]
    assert len(_substrate_warnings(report)) == 1


def test_a_tap_labelled_as_the_substrate_itself_has_no_card_and_no_warning(tmp_path):
    layout = _new_layout()
    _tap(layout, "vsubs", 0)

    report = _extract(tmp_path, layout)

    assert report["parasitics"]["nets"] == []
    assert _substrate_warnings(report) == []


def test_untied_conductor_is_neither_marked_nor_warned_about(tmp_path):
    layout = _new_layout()
    _wire(layout, "SIG", 0)

    report = _extract(tmp_path, layout)

    assert _globals_by_net(report) == {"SIG": []}
    assert _substrate_warnings(report) == []


def test_only_the_tapped_net_is_marked_beside_an_untied_one(tmp_path):
    layout = _new_layout()
    _tap(layout, "VSS", 0)
    _wire(layout, "SIG", 5000)

    report = _extract(tmp_path, layout)

    assert _globals_by_net(report) == {"SIG": [], "VSS": ["vsubs"]}
    (warning,) = _substrate_warnings(report)
    assert "'VSS'" in warning and "'SIG'" not in warning


def test_a_well_tap_is_not_a_substrate_join(tmp_path):
    layout = _new_layout()
    _draw(layout, NWELL, -500, -500, 2500, 900)
    _draw(layout, LI1, 0, 0, 2000, 400)
    _draw(layout, TAP, 0, 0, 400, 400)
    _draw(layout, NSDM, -100, -100, 500, 500)
    _draw(layout, LICON, 110, 110, 280, 280)
    _label(layout, "VPB", 1000, 200)

    report = _extract(tmp_path, layout)

    assert _globals_by_net(report)["VPB"] == []
    assert _substrate_warnings(report) == []


def test_one_aggregate_warning_counts_the_nets_it_does_not_name(tmp_path):
    """One substrate global is one net, so naming more than five would take six
    isolation islands: the cap is checked on the helper's own input instead."""
    nets = [
        {"net_id": index, "substrate_globals": [f"vsubs_iso{index}"]}
        for index in range(7)
    ]
    report = {"nets": [{"net": f"N{i}", "net_id": i} for i in range(7)]}
    warnings: list[str] = []

    attach_substrate_globals(report, (nets, [], {}), warnings, "vsubs")

    (warning,) = warnings
    assert "7 net(s)" in warning and "+2 more" in warning
    assert "'N4' (vsubs_iso4)" in warning and "'N5'" not in warning


def test_isolated_island_ties_name_their_own_substrate_global(tmp_path):
    layout = _make_gf180mcu_isolated_nmos_layout()
    # A p+ tap outside every DNWELL: the main substrate, beside two islands.
    for layer in ((22, 0), (31, 0), (34, 0)):  # Comp, Pplus, Metal1
        _draw(layout, layer, 60000, 0, 60600, 600)
    _draw(layout, (33, 0), 60200, 200, 60400, 400)  # Contact
    layout.top_cell().shapes(layout.layer(34, 10)).insert(
        kdb.Text("VSS", kdb.Trans(60300, 300))
    )

    report = _extract(tmp_path, layout, deck="gf180mcu")

    marked = {net: names for net, names in _globals_by_net(report).items() if names}
    assert set(marked) == {"TIE0", "TIE1", "VSS"}
    assert marked["VSS"] == ["vsubs"]
    assert sorted([marked["TIE0"], marked["TIE1"]]) == [
        ["vsubs_iso0"],
        ["vsubs_iso1"],
    ]
    (warning,) = _substrate_warnings(report)
    assert "3 net(s)" in warning


@pytest.mark.parametrize("tapped_pad", [0, 1])
def test_a_tap_survives_the_abstract_pin_join(tmp_path, tapped_pad):
    """``--abstract-cells`` joins the two routed pads of one pin at netlist
    level. Two same-named trees with a tap on only one of them: the joined net
    is marked whichever side that is."""
    gds = tmp_path / "pads.gds"
    _pad_layout(gds, ("RAIL", "RAIL"))
    layout = kdb.Layout()
    layout.read(str(gds))
    x = tapped_pad * 2000
    _draw(layout, MET1, x - 150, -1500, x + 150, -100)
    _draw(layout, MCON, x - 85, -1300, x + 85, -1130)
    _draw(layout, LI1, x - 200, -1450, x + 200, -1000)
    _draw(layout, TAP, x - 200, -1450, x + 200, -1000)
    _draw(layout, PSDM, x - 300, -1550, x + 300, -900)
    _draw(layout, LICON, x - 85, -1300, x + 85, -1130)

    report = _extract(tmp_path, layout, top="TOP", abstract_cell_patterns=("PAD_*",))

    assert any("joined routed pads" in w for w in report["warnings"])
    assert _globals_by_net(report) == {"RAIL": ["vsubs"]}
    assert len(_substrate_warnings(report)) == 1


def test_no_parasitics_adds_no_warning(tmp_path):
    layout = _new_layout()
    _tap(layout, "A", 0)
    path = _write_gds(layout, tmp_path / "in.gds")

    report = run_extract(path, "sky130", output=str(tmp_path / "out.spice"))

    assert report["parasitics"] is None
    assert _substrate_warnings(report) == []
