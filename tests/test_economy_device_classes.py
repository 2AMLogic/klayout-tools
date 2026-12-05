"""What the six ``klt economy --device-classes`` classes hold (issue #8990):
the device-class partition of a top cell's bbox
(:mod:`klayout_tools.economy_device_classes`).

The flag, map and output contract live in
``tests/test_economy_device_classes_cli.py``; the fixtures are shared from
``helpers/economy_device_class_fixtures.py``. The real-deck tests at the
bottom re-derive their expected areas from the PDK's own published layer
numbers with plain ``klayout.db`` calls, independent of the module under
test.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers.economy_device_class_fixtures import (
    ACTIVE,
    ARBITRARY,
    CAP,
    MET1,
    ORACLE,
    POLY,
    REPRO,
    REPRO_MAP,
    RES,
    SAB,
    SKY130,
    SKY130_MAP,
    TAPMARK,
    TAPPED,
    block_via_map,
    classes_through,
    flat_region,
    hierarchy,
    layout,
    partition,
    run_economy,
    um2,
    write_map,
)
from klayout_tools.decks import get_extraction_deck, known_extraction_deck_names
from klayout_tools.economy_device_classes import (
    deck_conductors,
    spec_from_deck,
    spec_from_map,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
BUF4_GDS = REPO_ROOT / "blocks/sky130_fd_sc_hd__buf_4/output/sky130_fd_sc_hd__buf_4.gds"
BANDGAP_GDS = REPO_ROOT / "tests/fixtures/legacy_bandgap_gds/sky130-bandgap.gds"
BIAS_CORE_GDS = REPO_ROOT / "blocks/sky130-temp-por/output/bias_core.gds"


def _without_source(block: dict) -> dict:
    """The block minus its ``source``: all that should differ between the
    deck and map routes to the same layers."""
    return {k: v for k, v in block.items() if k != "source"}


def deck_as_map(deck) -> dict:
    """The deck's recognition layers written out in the map's field names."""

    def layer(pair: tuple[int, int]) -> str:
        return f"{pair[0]}/{pair[1]}"

    conductors = deck.metals + deck.vias + (deck.contact,)
    if deck.poly_interconnect is not None:
        conductors += (deck.poly_interconnect,)
    return {
        "active": layer(deck.active),
        "poly": layer(deck.poly),
        "tap": None if deck.tap is None else layer(deck.tap),
        "conductors": [layer(c) for c in conductors],
        "resistors": [
            {
                "body": layer(r.body),
                "marker": layer(r.marker),
                "requires": [layer(x) for x in r.requires],
                "excludes": [layer(x) for x in r.excludes],
                "topology": r.topology,
            }
            for r in deck.resistors
        ],
        "capacitors": [
            {"top_plate": layer(c.top_plate), "bottom_plate": layer(c.bottom_plate)}
            for c in deck.capacitors
        ],
    }


# --- the issue's reproduction -----------------------------------------------


def test_issue_reproduction_oracle_through_a_map(tmp_path, capsys):
    gds = tmp_path / "repro.gds"
    layout(ARBITRARY, *REPRO).write(str(gds))

    rc, block = block_via_map(tmp_path, gds, capsys, REPRO_MAP)

    assert rc == 0
    assert list(block["classes"]) == list(ORACLE)
    assert block["classes"] == pytest.approx(ORACLE)
    # Metal over the MOS is the MOS; the gate over the diffusion is not routing.
    assert block["classes"]["mos"] == pytest.approx(20.0)
    assert block["classes"]["routing"] == pytest.approx(100.0 + 4.0)
    assert block["bbox_area_um2"] == pytest.approx(3200.0)
    assert block["sum_um2"] == pytest.approx(3200.0)
    assert block["residual_um2"] == 0.0
    assert block["tolerance_um2"] == 0.001
    assert block["sums_to_total"] is True


def test_sky130_deck_and_an_equivalent_map_match_the_oracle(tmp_path, capsys):
    gds = tmp_path / "repro.gds"
    layout(SKY130, *REPRO).write(str(gds))

    rc, payload = run_economy(gds, capsys, "--device-classes", "--deck", "sky130")

    assert rc == 0
    via_deck = payload["device_classes"]
    assert via_deck["source"] == "sky130"
    assert via_deck["classes"] == pytest.approx(ORACLE)
    assert via_deck["sums_to_total"] is True
    _, via_map = block_via_map(tmp_path, gds, capsys, SKY130_MAP)
    assert _without_source(via_map) == _without_source(via_deck)


def test_every_registered_deck_dumps_to_an_identical_map(tmp_path):
    """A deck written out in the map's field names resolves to the same spec."""
    for name in known_extraction_deck_names():
        deck = get_extraction_deck(name)
        assert spec_from_map(
            str(write_map(tmp_path, deck_as_map(deck), f"{name}.json"))
        ) == (spec_from_deck(deck)), name


def test_deck_conductors_are_the_metals_vias_contact_and_poly_interconnect():
    """No shipped deck declares ``poly_interconnect``; a deck that does adds
    it to the conductor set after ``metals``, ``vias`` and ``contact``."""
    deck = SimpleNamespace(
        metals=((1, 0), (2, 0)),
        vias=((3, 0),),
        contact=(4, 0),
        poly_interconnect=(5, 0),
    )

    assert deck_conductors(deck) == ((1, 0), (2, 0), (3, 0), (4, 0), (5, 0))


# --- class definitions -------------------------------------------------------


def test_undeclared_families_are_zero(tmp_path, capsys):
    """No ``resistors``/``capacitors``: both are 0.0, the unmarked gate body
    (40) and lower plate (100) are routing, and the two marks lie over
    conductors, so they add no area."""
    bare = {k: v for k, v in REPRO_MAP.items() if k not in ("resistors", "capacitors")}

    assert classes_through(tmp_path, capsys, bare, *REPRO) == pytest.approx(
        partition(mos=20, tap=20, routing=244, spacing=2916)
    )


@pytest.mark.parametrize("missing", ["requires", "excludes"])
def test_resistor_requires_and_excludes_are_honoured(tmp_path, capsys, missing):
    """Marked gate (0,0)-(2,10) = 20 um2. ``requires`` names a layer drawn
    only over the right half, ``excludes`` one drawn over the left half:
    either way the right half (10) is the resistor and the rest routing."""
    half = (SAB, 1, 0, 2, 10) if missing == "requires" else (SAB, 0, 0, 1, 10)
    marked = {
        **REPRO_MAP,
        "resistors": [{"body": "2/0", "marker": "4/0", missing: ["6/0"]}],
    }

    classes = classes_through(
        tmp_path, capsys, marked, (POLY, 0, 0, 2, 10), (RES, 0, 0, 2, 10), half
    )

    assert classes == pytest.approx(partition(resistor=10, routing=10))


def test_abutting_heads_topology_takes_the_marked_body(tmp_path, capsys):
    """sg13g2-style: the mark (10,0)-(20,5) *is* the resistive body and the
    ``body`` layer only its two terminal heads, (0,0)-(10,5) and
    (20,0)-(30,5), abutting it. ``body & marker`` is empty, so the default
    ``overlap`` rule recognises nothing (a mark without body overlap is not a
    resistor: the orphan mark is spacing) while ``abutting_heads`` takes it."""
    heads = ((POLY, 0, 0, 10, 5), (POLY, 20, 0, 30, 5), (RES, 10, 0, 20, 5))

    by_overlap = classes_through(
        tmp_path,
        capsys,
        {**REPRO_MAP, "resistors": [{"body": "2/0", "marker": "4/0"}]},
        *heads,
    )
    abutting = classes_through(
        tmp_path,
        capsys,
        {
            **REPRO_MAP,
            "resistors": [
                {"body": "2/0", "marker": "4/0", "topology": "abutting_heads"}
            ],
        },
        *heads,
    )

    assert by_overlap == pytest.approx(partition(routing=100, spacing=50))
    assert abutting == pytest.approx(partition(resistor=50, routing=100))


def test_only_the_gated_diffusion_island_is_mos(tmp_path, capsys):
    """Two 10 x 2 islands (x 0..10 and 12..22) under one gate stripe
    (4,-1)-(6,9) crossing only the first: the gated island is MOS, its
    neighbour is tap, and the gate's 2 x 10 run less the 4 um2 over the
    gated island is routing; bbox 22 x 10 = 220."""
    classes = classes_through(
        tmp_path,
        capsys,
        REPRO_MAP,
        (ACTIVE, 0, 0, 10, 2),
        (ACTIVE, 12, 0, 22, 2),
        (POLY, 4, -1, 6, 9),
    )

    assert classes == pytest.approx(partition(mos=20, tap=20, routing=16, spacing=164))


def test_overlapping_device_layers_stay_disjoint(tmp_path, capsys):
    """A marked gate run (0,0)-(20,10) and a capacitor whose top-plate mark
    and lower plate both span (10,0)-(30,10) overlap on (10,0)-(20,10): the
    capacitor (200) is carved out first and the resistor keeps the other
    half of its marked body (100); the gate under the top plate is the
    capacitor, not routing."""
    classes = classes_through(
        tmp_path,
        capsys,
        REPRO_MAP,
        (POLY, 0, 0, 30, 10),
        (RES, 0, 0, 20, 10),
        (MET1, 10, 0, 30, 10),
        (CAP, 10, 0, 30, 10),
    )

    assert classes == pytest.approx(partition(resistor=100, capacitor=200))


def test_distinct_tap_layer_joins_the_tap_class(tmp_path, capsys):
    """A deck's own tap layer (7/0) is a ``tap`` source beside the active
    layer: a tap mark (0,0)-(10,2) over bare field, with a met1 wire under
    it, and bare diffusion (20,0)-(30,2) are both tap (20 each) -- the tap
    class is carved out before routing, so the wire under the mark is not
    routing. bbox 30 x 2 = 60."""
    gds = tmp_path / "cell.gds"
    shapes = ((TAPMARK, 0, 0, 10, 2), (MET1, 0, 0, 10, 2), (ACTIVE, 20, 0, 30, 2))
    layout(TAPPED, *shapes).write(str(gds))
    rc, block = block_via_map(tmp_path, gds, capsys, {**REPRO_MAP, "tap": "7/0"})

    assert rc == 0
    assert block["classes"] == pytest.approx(partition(tap=40, spacing=20))


def test_unmarked_lower_plate_is_routing(tmp_path, capsys):
    """Only the lower-plate polygons that interact with a top-plate mark are
    capacitor: of two 10 x 10 plates the marked one (100) is the capacitor
    and the other is routing. bbox 30 x 10 = 300."""
    classes = classes_through(
        tmp_path,
        capsys,
        REPRO_MAP,
        (MET1, 0, 0, 10, 10),
        (MET1, 20, 0, 30, 10),
        (CAP, 20, 0, 30, 10),
    )

    assert classes == pytest.approx(partition(capacitor=100, routing=100, spacing=100))


def test_bottom_plate_merged_with_its_wire_counts_whole(tmp_path, capsys):
    """Recognition is per polygon: a met1 wire (30,4)-(60,6) abutting the
    marked plate (20,0)-(30,10) merges into one 160 um2 bottom-plate polygon,
    and the whole polygon is capacitor. bbox (20,0)-(60,10) = 40 x 10 = 400."""
    classes = classes_through(
        tmp_path,
        capsys,
        REPRO_MAP,
        (MET1, 20, 0, 30, 10),
        (MET1, 30, 4, 60, 6),
        (CAP, 20, 0, 30, 10),
    )

    assert classes == pytest.approx(partition(capacitor=160, spacing=240))


def test_child_instances_are_flattened(tmp_path, capsys):
    """The same gated island in a leaf placed twice 60 um apart under TOP
    (bbox 70 x 4 = 280): both copies are MOS (2 x 20) and both gates' field
    overhangs routing (2 x 4)."""
    gds = tmp_path / "top.gds"
    hierarchy(ARBITRARY, (ACTIVE, 0, 0, 10, 2), (POLY, 4, -1, 6, 3)).write(str(gds))
    rc, payload = run_economy(
        gds,
        capsys,
        "--device-classes",
        "--device-class-map",
        str(write_map(tmp_path, REPRO_MAP)),
    )

    assert rc == 0
    assert payload["top"] == "TOP"
    assert payload["device_classes"]["classes"] == pytest.approx(
        partition(mos=40, routing=8, spacing=232)
    )


# --- real decks --------------------------------------------------------------


@pytest.mark.skipif(not BUF4_GDS.is_file(), reason="canary GDS not present")
def test_sky130_deck_on_a_real_standard_cell(tmp_path, capsys):
    rc, payload = run_economy(BUF4_GDS, capsys, "--device-classes", "--deck", "sky130")

    assert rc == 0
    block = payload["device_classes"]
    assert block["classes"]["mos"] > 0
    assert all(area >= 0 for area in block["classes"].values())
    assert block["sums_to_total"] is True
    assert block["sum_um2"] == pytest.approx(10.048)  # the cell's bbox area


@pytest.mark.skipif(not BANDGAP_GDS.is_file(), reason="canary GDS not present")
def test_sky130_deck_on_a_real_analog_block_without_mim(tmp_path, capsys):
    """``bandgap_core_routed`` draws poly resistors and no MiM capacitor: the
    resistor class is exactly its ``poly.res`` layer, and the capacitor
    class is 0.0 rather than invented area."""
    rc, payload = run_economy(
        BANDGAP_GDS, capsys, "--device-classes", "--deck", "sky130"
    )

    assert rc == 0
    block = payload["device_classes"]
    assert block["source"] == "sky130"
    assert block["classes"]["mos"] > 0
    assert block["classes"]["resistor"] == pytest.approx(
        um2(flat_region(BANDGAP_GDS, (66, 13)))
    )
    assert block["classes"]["capacitor"] == 0.0
    assert block["sums_to_total"] is True
    assert block["sum_um2"] == pytest.approx(73989.408)  # the block's bbox area


@pytest.mark.skipif(not BIAS_CORE_GDS.is_file(), reason="canary GDS not present")
def test_sky130_deck_matches_the_pdk_layers_on_a_real_analog_block(tmp_path, capsys):
    """``bias_core`` draws MOS, ``poly.res`` resistors under their implant
    masks and a MiM capacitor. The expected resistor and capacitor areas are
    re-derived here from the PDK's published recognition layers with plain
    ``klayout.db`` calls: poly.res (66/13) is the resistor, and ``capm``
    (89/44) plus the ``met3`` (70/20) polygons under it is the capacitor."""
    rc, payload = run_economy(
        BIAS_CORE_GDS, capsys, "--device-classes", "--deck", "sky130"
    )

    assert rc == 0
    block = payload["device_classes"]
    assert block["source"] == "sky130"
    classes = block["classes"]
    assert classes["mos"] > 0
    assert classes["resistor"] > 0
    assert classes["capacitor"] > 0
    assert classes["resistor"] == pytest.approx(
        um2(flat_region(BIAS_CORE_GDS, (66, 13)))
    )
    capm = flat_region(BIAS_CORE_GDS, (89, 44))
    met3 = flat_region(BIAS_CORE_GDS, (70, 20))
    assert classes["capacitor"] == pytest.approx(um2(capm + met3.interacting(capm)))
    assert block["sums_to_total"] is True


@pytest.mark.skipif(not BIAS_CORE_GDS.is_file(), reason="canary GDS not present")
def test_deck_and_its_map_agree_on_a_real_analog_block(tmp_path, capsys):
    """The same sky130 recognition layers read from a map file give the same
    partition as ``--deck sky130`` on a real block, which draws on every
    level the deck's conductor set names."""
    _, via_deck = run_economy(
        BIAS_CORE_GDS, capsys, "--device-classes", "--deck", "sky130"
    )
    sky130 = get_extraction_deck("sky130")
    _, via_map = block_via_map(tmp_path, BIAS_CORE_GDS, capsys, deck_as_map(sky130))

    assert _without_source(via_map) == _without_source(via_deck["device_classes"])
