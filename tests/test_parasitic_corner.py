"""GF180MCU D RC corners from the pinned Magic deck (#8134), and sky130's
(#11273)."""

import klayout.db as kdb
import pytest

from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.pex import PexError, run_pex
from klayout_tools.pex_dry_run import run_pex_dry_run

STYLES = ("nominal", "hrhc", "hrlc", "lrhc", "lrlc")

#: The two-plate layout per deck: `(drawing, label)` layers of the lower and
#: the upper metal, whose sheet resistance, ground capacitance and mutual
#: overlap the tests below read.
PLATE_LAYERS = {
    "gf180mcu": ((34, 0), (34, 10), (36, 0), (36, 10)),
    "sky130": ((68, 20), (68, 5), (69, 20), (69, 5)),
}

#: Net A's metal per deck and style, as published in the pinned Magic deck:
#: (sheet ohm/sq, area fF/um^2, fringe fF/um, overlap with the metal above
#: fF/um^2).
PLATE_COEFFICIENTS = {
    "gf180mcu": {
        "nominal": (0.090, 0.030, 0.039431, 0.059027),
        "hrhc": (0.104, 0.033126, 0.041362, 0.073630),
        "hrlc": (0.104, 0.026273, 0.038065, 0.049257),
        "lrhc": (0.076, 0.033126, 0.041362, 0.073630),
        "lrlc": (0.076, 0.026273, 0.038065, 0.049257),
    },
    "sky130": {
        "nominal": (0.125, 0.02578, 0.04057, 0.13386),
        "hrhc": (0.145, 0.0357, 0.04959, 0.313),
        "hrlc": (0.145, 0.0202, 0.03441, 0.0804),
        "lrhc": (0.105, 0.0357, 0.04959, 0.313),
        "lrlc": (0.105, 0.0202, 0.03441, 0.0804),
    },
}


@pytest.fixture
def plates(tmp_path):
    """Per deck, a 10 × 1 µm wire A on the lower metal with 4 µm² of it under
    a separate wire B on the upper metal."""
    return {
        deck: _write_plates(tmp_path / f"{deck}.gds", *layers)
        for deck, layers in PLATE_LAYERS.items()
    }


def _write_plates(path, lower, lower_label, upper, upper_label):
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for layer, label, box, net in (
        (lower, lower_label, kdb.Box(0, 0, 10000, 1000), "A"),
        (upper, upper_label, kdb.Box(3000, 0, 7000, 1000), "B"),
    ):
        top.shapes(layout.layer(*layer)).insert(box)
        top.shapes(layout.layer(*label)).insert(kdb.Text(net, 5000, 500))
    layout.write(str(path))
    return str(path)


@pytest.mark.parametrize("deck", sorted(PLATE_COEFFICIENTS))
@pytest.mark.parametrize("corner", STYLES)
def test_corner_changes_report_and_spice(plates, tmp_path, deck, corner):
    sheet, area, fringe, overlap = PLATE_COEFFICIENTS[deck][corner]
    output = tmp_path / "selected.spice"
    report = run_extract(
        plates[deck],
        deck,
        output=str(output),
        parasitics=True,
        deck_options={"parasitic_corner": corner},
    )
    provenance = report["provenance"]["deck"]
    assert provenance["options"]["parasitic_corner"] == corner
    assert provenance["options_explicit"]["parasitic_corner"] is True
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


@pytest.mark.parametrize("deck", sorted(PLATE_COEFFICIENTS))
def test_nominal_netlist_survives_corner_selection(plates, tmp_path, deck):
    def extract(name, options):
        output = tmp_path / (name + ".spice")
        result = run_extract(
            plates[deck],
            deck,
            parasitics=True,
            output=str(output),
            deck_options=options,
        )
        return output.read_bytes(), result["parasitics"], result["provenance"]["deck"]

    implicit, implicit_rc, first = extract("first", None)
    explicit, explicit_rc, nominal = extract(
        "explicit", {"parasitic_corner": "nominal"}
    )
    selected, _, low = extract("selected", {"parasitic_corner": "lrlc"})
    again, _, last = extract("last", None)
    assert implicit == explicit == again
    assert implicit != selected
    assert implicit_rc == explicit_rc
    assert first["options"]["parasitic_corner"] == "nominal"
    assert first["options_explicit"]["parasitic_corner"] is False
    assert nominal["options_explicit"]["parasitic_corner"] is True
    assert first == last
    assert first["options_hash"] == nominal["options_hash"] != low["options_hash"]


@pytest.mark.parametrize("deck", sorted(PLATE_COEFFICIENTS))
def test_pex_corner_matches_extract(plates, tmp_path, deck):
    options = {"parasitic_corner": "hrlc"}
    direct = tmp_path / "direct.spice"
    pex = tmp_path / "pex.spice"
    result = run_extract(
        plates[deck], deck, output=str(direct), parasitics=True, deck_options=options
    )
    replay = run_pex(
        plates[deck], [], deck, output=str(pex), extract_only=True, deck_options=options
    )
    assert pex.read_bytes() == direct.read_bytes()
    assert replay["provenance"]["deck"] == result["provenance"]["deck"]


@pytest.mark.parametrize(
    ("deck", "corner"),
    [
        ("sky130", "ff"),
        ("gf180mcu", "ff"),
        ("sg13g2", "hrhc"),
        ("sg13cmos5l", "hrhc"),
        ("asap7", "hrhc"),
    ],
)
def test_invalid_corner_names_deck_and_value(plates, deck, corner):
    from klayout_tools.decks import InvalidDeckOptionError, resolve_deck_option_values

    # Refused before the layout is read, so any deck's layout serves.
    layout = plates["gf180mcu"]
    options = {"parasitic_corner": corner}
    with pytest.raises(InvalidDeckOptionError, match=f"{deck}.*{corner}"):
        resolve_deck_option_values(deck, options, parasitics=True)
    with pytest.raises(ExtractError, match=f"{deck}.*{corner}"):
        run_extract(layout, deck, parasitics=True, deck_options=options)
    with pytest.raises(PexError, match=f"{deck}.*{corner}"):
        run_pex_dry_run(layout, [], deck, extract_only=True, deck_options=options)


@pytest.mark.parametrize(
    ("deck", "available"),
    [
        ("gf180mcu", "nominal, hrhc, hrlc, lrhc, lrlc"),
        ("sky130", "nominal, hrhc, hrlc, lrhc, lrlc"),
        ("sg13g2", "nominal"),
    ],
)
def test_refusal_lists_the_deck_styles(available, deck):
    from klayout_tools.decks import InvalidDeckOptionError, resolve_deck_option_values

    with pytest.raises(InvalidDeckOptionError) as raised:
        resolve_deck_option_values(deck, {"parasitic_corner": "typ"}, parasitics=True)
    assert str(raised.value) == (
        f"deck '{deck}' has no parasitic_corner=typ (available: {available})"
    )


#: Per deck and style, the published cut resistances in ohms: the poly
#: contact, the diffusion contacts in deck order, and each inter-metal cut
#: from the lowest pair up.
CUTS_AT_STYLE = {
    "gf180mcu": {
        "nominal": (8.0, (6.3, 5.2), (4.5, 4.5, 4.5, 4.5)),
        "hrhc": (15.0, (15.0, 15.0), (15.0, 15.0, 15.0, 15.0)),
        "hrlc": (15.0, (15.0, 15.0), (15.0, 15.0, 15.0, 15.0)),
        "lrhc": (0.0, (0.0, 0.0), (0.0, 0.0, 0.0, 0.0)),
        "lrlc": (0.0, (0.0, 0.0), (0.0, 0.0, 0.0, 0.0)),
    },
    "sky130": {
        "nominal": (152.0, (), (9.3, 4.5, 3.41, 3.41, 0.38)),
        "hrhc": (252.0, (), (23.0, 15.0, 8.0, 8.0, 0.891)),
        "hrlc": (252.0, (), (23.0, 15.0, 8.0, 8.0, 0.891)),
        "lrhc": (52.0, (), (1.6, 2.0, 0.5, 0.5, 0.012)),
        "lrlc": (52.0, (), (1.6, 2.0, 0.5, 0.5, 0.012)),
    },
}


@pytest.mark.parametrize("deck", sorted(CUTS_AT_STYLE))
@pytest.mark.parametrize("corner", STYLES)
def test_corner_cuts_and_caller_override(deck, corner):
    from klayout_tools.decks import get_parasitics_deck
    from klayout_tools.decks.parasitics import resolve_parasitic_corner
    from klayout_tools.extract_cut_resistance import cut_resistance_resolver

    poly, diffusion, vias = CUTS_AT_STYLE[deck][corner]
    nominal = get_parasitics_deck(deck)
    selected = resolve_parasitic_corner(deck, nominal, {"parasitic_corner": corner})
    assert selected.diffusion is None
    diffusion_roles = [role for role, _cut in nominal.diffusion_contacts]
    assert diffusion_roles in ([], ["nfet_sd", "pfet_sd"])
    expected = {("poly", "metal0"): poly}
    expected.update(
        zip([(role, "metal0") for role in diffusion_roles], diffusion, strict=True)
    )
    expected.update(
        {(f"metal{i}", f"metal{i + 1}"): ohms for i, ohms in enumerate(vias)}
    )
    assert len(nominal.cuts) == len(vias)
    select = cut_resistance_resolver(None, selected)
    for roles, ohms in expected.items():
        assert select(*roles) == ohms
        for override in (0.0, 2.5):
            assert cut_resistance_resolver(override, selected)(*roles) == override


@pytest.mark.parametrize("deck", sorted(PLATE_COEFFICIENTS))
def test_corner_keeps_net_mom_override(plates, deck):
    result = run_extract(
        plates[deck],
        deck,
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
        plates["gf180mcu"],
        [],
        "gf180mcu",
        extract_only=True,
        deck_options=options,
    )
    assert plan["deck_options"]["parasitic_corner"] == "hrlc"
    assert plan["deck_options"]["metal_top"] == "30K"
    assert PexExtractOptions(deck_options=options).device_only_kwargs()[
        "deck_options"
    ] == {"metal_top": "30K"}


@pytest.mark.parametrize("deck", sorted(PLATE_COEFFICIENTS))
def test_pex_dry_run_accepts_every_style(plates, deck):
    for corner in STYLES[1:]:
        plan = run_pex_dry_run(
            plates[deck],
            [],
            deck,
            extract_only=True,
            deck_options={"parasitic_corner": corner},
        )
        assert plan["deck_options"]["parasitic_corner"] == corner


#: Per deck, the via-landing layout's layers (drawing, and the lower metal's
#: label layer): lower metal, upper metal, a cut touching only the lower
#: metal, the cut joining the two, a cut touching only the upper metal, and
#: the label layer.
VIA_LANDING_LAYERS = {
    "gf180mcu": ((34, 0), (36, 0), (33, 0), (35, 0), (38, 0), (34, 10)),
    "sky130": ((68, 20), (69, 20), (67, 44), (68, 44), (69, 44), (68, 5)),
}

#: (style, explicit cut override, the two metals' shared sheet ohm/sq, the
#: joining cut's resistance) per deck.
VIA_LANDING_CASES = {
    "gf180mcu": [
        ("hrhc", None, 0.104, 15.0),
        ("lrhc", None, 0.076, 0.0),
        ("lrhc", 2.5, 0.076, 2.5),
    ],
    "sky130": [
        ("hrhc", None, 0.145, 15.0),
        ("lrhc", None, 0.105, 2.0),
        ("lrhc", 2.5, 0.105, 2.5),
    ],
}


@pytest.mark.parametrize(
    ("deck", "corner", "override", "sheet", "cut"),
    [
        pytest.param(deck, *case, id=f"{deck}-{case[0]}-{case[1]}")
        for deck, cases in VIA_LANDING_CASES.items()
        for case in cases
    ],
)
def test_via_landing_applies_corner_and_override(
    tmp_path, deck, corner, override, sheet, cut
):
    lower, upper, lower_cut, join, upper_cut, label = VIA_LANDING_LAYERS[deck]
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    # A 4 µm lower-metal strip and 2 µm upper-metal strip share one cut.
    # The terminal cuts at their other ends touch only one conductor each.
    for layer, left, right in [
        (lower, 0, 4000),
        (upper, 2000, 4000),
        (lower_cut, 0, 260),
        (join, 3740, 4000),
        (upper_cut, 2000, 2260),
    ]:
        top.shapes(layout.layer(*layer)).insert(kdb.Box(left, 0, right, 260))
    top.shapes(layout.layer(*label)).insert(kdb.Text("A", 1000, 130))
    path = tmp_path / "joined.gds"
    layout.write(str(path))
    result = run_extract(
        str(path),
        deck,
        parasitics=True,
        resistance_graph=True,
        resistance_graph_r_cut_ohm=override,
        deck_options={"parasitic_corner": corner},
    )
    (net,) = result["parasitics"]["nets"]
    graph = net["resistance_graph"]
    assert graph["status"] == "ok"
    assert graph["selected_resistance_ohm"] == pytest.approx(sheet * 6000 / 260 + cut)


#: The Magic `contact` row naming each deck's poly contact.
POLY_CONTACT_ROW = {"gf180mcu": "pc", "sky130": "pc,xpc"}


def _conductor(deck, index):
    """The Magic `(alias, material)` of conductor ``index`` of a deck's
    ``(poly, *metals)``."""
    if index == 0:
        return "*poly", "active"
    if deck == "sky130":
        index -= 1
        if index == 0:
            return "allli", "locali"
    return f"allm{index}", f"metal{index}"


@pytest.mark.parametrize("deck", sorted(PLATE_COEFFICIENTS))
@pytest.mark.parametrize("corner", STYLES[1:])
def test_all_coefficients_match_installed_magic_style(deck, corner):
    from klayout_tools.decks import get_parasitics_deck
    from klayout_tools.decks.parasitics import resolve_parasitic_corner
    from test_parasitic_cut_resistance import _tech_file

    path = _tech_file(deck)
    if path is None:
        pytest.skip(f"pinned {deck} Magic technology file is unavailable")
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

    deck_at_corner = resolve_parasitic_corner(
        deck, get_parasitics_deck(deck), {"parasitic_corner": corner}
    )
    for i, layer in enumerate((deck_at_corner.poly, *deck_at_corner.metals)):
        alias, material = _conductor(deck, i)
        sheet = "(allpolynonres)/active" if i == 0 else f"({alias})/{material}"
        assert layer.sheet_res_ohm_sq == pytest.approx(published("resist", sheet))
        assert layer.cap_area_ff_um2 == pytest.approx(
            published("defaultareacap", alias, material)
        )
        assert layer.cap_perim_ff_um == pytest.approx(
            published("defaultperimeter", alias, material)
        )
        if i:
            assert deck_at_corner.metal_sidewalls[i - 1] == pytest.approx(
                published("defaultsidewall", alias, material)
            )
        if i > 1:
            below = _conductor(deck, i - 1)
            assert deck_at_corner.metal_overlaps[i - 2] == pytest.approx(
                published("defaultoverlap", alias, material, *below)
            )
    for cut in deck_at_corner.cuts:
        assert cut.nominal_ohm == pytest.approx(published("contact", cut.name))
    assert deck_at_corner.poly_contact.nominal_ohm == pytest.approx(
        published("contact", POLY_CONTACT_ROW[deck])
    )
