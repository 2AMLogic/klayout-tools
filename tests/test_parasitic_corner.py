"""GF180MCU D RC corners from the pinned Magic deck (#8134)."""

import klayout.db as kdb
import pytest

from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.pex import PexError, run_pex
from klayout_tools.pex_dry_run import run_pex_dry_run


@pytest.fixture
def plates(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    # A 10 × 1 µm Metal1 wire, with 4 µm² under a separate Metal2 wire.
    for layer, box, net in (
        (34, kdb.Box(0, 0, 10000, 1000), "A"),
        (36, kdb.Box(3000, 0, 7000, 1000), "B"),
    ):
        top.shapes(layout.layer(layer, 0)).insert(box)
        top.shapes(layout.layer(layer, 10)).insert(kdb.Text(net, 5000, 500))
    path = tmp_path / "plates.gds"
    layout.write(str(path))
    return str(path)


@pytest.mark.parametrize(
    ("corner", "sheet", "area", "fringe", "overlap"),
    [
        ("nominal", 0.090, 0.030, 0.039431, 0.059027),
        ("hrhc", 0.104, 0.033126, 0.041362, 0.073630),
        ("hrlc", 0.104, 0.026273, 0.038065, 0.049257),
        ("lrhc", 0.076, 0.033126, 0.041362, 0.073630),
        ("lrlc", 0.076, 0.026273, 0.038065, 0.049257),
    ],
)
def test_corner_changes_report_and_spice(
    plates, tmp_path, corner, sheet, area, fringe, overlap
):
    output = tmp_path / "selected.spice"
    report = run_extract(
        plates,
        "gf180mcu",
        output=str(output),
        parasitics=True,
        deck_options={"parasitic_corner": corner},
    )
    deck = report["provenance"]["deck"]
    assert deck["options"]["parasitic_corner"] == corner
    assert deck["options_explicit"]["parasitic_corner"] is True
    rc = report["parasitics"]
    a = next(n for n in rc["nets"] if n["net"] == "A")
    # Four of the ten square microns are screened by the other plate.
    assert a["resistance_ohm"] == pytest.approx(10 * sheet)
    assert a["capacitance_ff"] == pytest.approx(6 * area + 22 * fringe)
    assert rc["total_coupling_capacitance_ff"] == pytest.approx(4 * overlap)
    values = {
        line.split()[0]: float(line.split()[-1])
        for line in output.read_text().splitlines()
        if line.startswith(("RA ", "CA ", "Ccc_A_B "))
    }
    assert values["RA"] == pytest.approx(a["resistance_ohm"])
    assert values["CA"] * 1e15 == pytest.approx(a["capacitance_ff"])
    assert values["Ccc_A_B"] * 1e15 == pytest.approx(4 * overlap)


def test_nominal_netlist_survives_corner_selection(plates, tmp_path):
    def extract(name, options):
        output = tmp_path / (name + ".spice")
        result = run_extract(
            plates,
            "gf180mcu",
            parasitics=True,
            output=str(output),
            deck_options=options,
        )
        return output.read_bytes(), result["provenance"]["deck"]

    implicit, a = extract("first", None)
    explicit, b = extract("explicit", {"parasitic_corner": "nominal"})
    selected, c = extract("selected", {"parasitic_corner": "lrlc"})
    again, last = extract("last", None)
    assert implicit == explicit == again
    assert implicit != selected
    assert a["options"]["parasitic_corner"] == "nominal"
    assert a["options_explicit"]["parasitic_corner"] is False
    assert a == last
    assert a["options_hash"] == b["options_hash"] != c["options_hash"]


def test_pex_corner_matches_extract(plates, tmp_path):
    options = {"parasitic_corner": "hrlc"}
    direct = tmp_path / "direct.spice"
    pex = tmp_path / "pex.spice"
    result = run_extract(
        plates, "gf180mcu", output=str(direct), parasitics=True, deck_options=options
    )
    replay = run_pex(
        plates, [], "gf180mcu", output=str(pex), extract_only=True, deck_options=options
    )
    assert pex.read_bytes() == direct.read_bytes()
    assert replay["provenance"]["deck"] == result["provenance"]["deck"]


@pytest.mark.parametrize(("deck", "corner"), [("sky130", "hrhc"), ("gf180mcu", "ff")])
def test_invalid_corner_names_deck_and_value(plates, deck, corner):
    from klayout_tools.decks import InvalidDeckOptionError, resolve_deck_option_values

    options = {"parasitic_corner": corner}
    with pytest.raises(InvalidDeckOptionError, match=f"{deck}.*{corner}"):
        resolve_deck_option_values(deck, options, parasitics=True)
    with pytest.raises(ExtractError, match=f"{deck}.*{corner}"):
        run_extract(plates, deck, parasitics=True, deck_options=options)
    with pytest.raises(PexError, match=f"{deck}.*{corner}"):
        run_pex_dry_run(plates, [], deck, extract_only=True, deck_options=options)


@pytest.mark.parametrize(
    ("corner", "poly", "ndiff", "pdiff", "via"),
    [
        ("nominal", 8.0, 6.3, 5.2, 4.5),
        ("hrhc", 15.0, 15.0, 15.0, 15.0),
        ("hrlc", 15.0, 15.0, 15.0, 15.0),
        ("lrhc", 0.0, 0.0, 0.0, 0.0),
        ("lrlc", 0.0, 0.0, 0.0, 0.0),
    ],
)
def test_corner_cuts_and_caller_override(corner, poly, ndiff, pdiff, via):
    from klayout_tools.decks import get_parasitics_deck
    from klayout_tools.decks.parasitics import resolve_parasitic_corner
    from klayout_tools.extract_cut_resistance import cut_resistance_resolver

    deck = resolve_parasitic_corner(
        "gf180mcu", get_parasitics_deck("gf180mcu"), {"parasitic_corner": corner}
    )
    select = cut_resistance_resolver(None, deck)
    assert deck.diffusion is None
    expected = {
        ("poly", "metal0"): poly,
        ("nfet_sd", "metal0"): ndiff,
        ("pfet_sd", "metal0"): pdiff,
    }
    expected.update({(f"metal{i}", f"metal{i + 1}"): via for i in range(4)})
    for roles, ohms in expected.items():
        assert select(*roles) == ohms
        for override in (0.0, 2.5):
            assert cut_resistance_resolver(override, deck)(*roles) == override


def test_corner_keeps_net_mom_override(plates):
    result = run_extract(
        plates,
        "gf180mcu",
        parasitics=True,
        deck_options={"parasitic_corner": "hrhc"},
        mom_rlc_net="A",
        mom_rlc_resistance_ohm=2.0,
        mom_rlc_capacitance_ff=9.0,
    )
    a = next(n for n in result["parasitics"]["nets"] if n["net"] == "A")
    assert a["resistance_ohm"] == 2.0
    assert a["capacitance_ff"] == 9.0


def test_pex_dry_run_names_corner_and_device_leg_keeps_device_options(plates):
    from klayout_tools.pex_runset import PexExtractOptions

    options = {"metal_top": "30K", "parasitic_corner": "hrlc"}
    plan = run_pex_dry_run(
        plates, [], "gf180mcu", extract_only=True, deck_options=options
    )
    assert plan["deck_options"]["parasitic_corner"] == "hrlc"
    assert plan["deck_options"]["metal_top"] == "30K"
    assert PexExtractOptions(deck_options=options).device_only_kwargs()[
        "deck_options"
    ] == {"metal_top": "30K"}


@pytest.mark.parametrize(
    ("corner", "override", "sheet", "cut"),
    [
        ("hrhc", None, 0.104, 15.0),
        ("lrhc", None, 0.076, 0.0),
        ("lrhc", 2.5, 0.076, 2.5),
    ],
)
def test_via_landing_applies_corner_and_override(
    tmp_path, corner, override, sheet, cut
):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    # A 4 µm Metal1 strip and 2 µm Metal2 strip share one Via1.
    # The terminal cuts at their other ends touch only one conductor each.
    for layer, left, right in [
        (34, 0, 4000),
        (36, 2000, 4000),
        (33, 0, 260),
        (35, 3740, 4000),
        (38, 2000, 2260),
    ]:
        top.shapes(layout.layer(layer, 0)).insert(kdb.Box(left, 0, right, 260))
    top.shapes(layout.layer(34, 10)).insert(kdb.Text("A", 1000, 130))
    path = tmp_path / "joined.gds"
    layout.write(str(path))
    result = run_extract(
        str(path),
        "gf180mcu",
        parasitics=True,
        resistance_graph=True,
        resistance_graph_r_cut_ohm=override,
        deck_options={"parasitic_corner": corner},
    )
    (net,) = result["parasitics"]["nets"]
    graph = net["resistance_graph"]
    assert graph["status"] == "ok"
    assert graph["selected_resistance_ohm"] == pytest.approx(sheet * 6000 / 260 + cut)


@pytest.mark.parametrize("corner", ["hrhc", "hrlc", "lrhc", "lrlc"])
def test_all_coefficients_match_installed_magic_style(corner):
    from klayout_tools.decks import get_parasitics_deck
    from klayout_tools.decks.parasitics import resolve_parasitic_corner
    from test_parasitic_cut_resistance import _tech_file

    path = _tech_file("gf180mcu")
    if path is None:
        pytest.skip("pinned GF180MCU D Magic technology file is unavailable")
    # Magic independently groups styles for R and C. Collect both sets of
    # rows for this style and compare the applied deck in ohms and fF.
    rows = []
    selected = False
    for line in path.read_text().splitlines():
        fields = line.split("#", 1)[0].split()
        if fields[:1] == ["variants"]:
            selected = f"({corner})" in fields[1].split(",")
        elif selected and fields:
            rows.append(fields)

    def published(*prefix):
        (row,) = [row for row in rows if row[: len(prefix)] == list(prefix)]
        return float(row[len(prefix)]) / 1000

    deck = resolve_parasitic_corner(
        "gf180mcu", get_parasitics_deck("gf180mcu"), {"parasitic_corner": corner}
    )
    for i, layer in enumerate((deck.poly, *deck.metals)):
        role, material = (f"allm{i}", f"metal{i}") if i else ("*poly", "active")
        sheet = f"({role})/{material}" if i else "(allpolynonres)/active"
        assert layer.sheet_res_ohm_sq == pytest.approx(published("resist", sheet))
        assert layer.cap_area_ff_um2 == pytest.approx(
            published("defaultareacap", role, material)
        )
        assert layer.cap_perim_ff_um == pytest.approx(
            published("defaultperimeter", role, material)
        )
        if i:
            assert deck.metal_sidewalls[i - 1] == pytest.approx(
                published("defaultsidewall", role, material)
            )
        if i > 1:
            assert deck.metal_overlaps[i - 2] == pytest.approx(
                published(
                    "defaultoverlap", role, material, f"allm{i - 1}", f"metal{i - 1}"
                )
            )
    for cut in deck.cuts:
        assert cut.nominal_ohm == pytest.approx(published("contact", cut.name))
