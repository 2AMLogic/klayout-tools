"""Tests for the ASAP7 post-merge M4 track-grid repair (issue #7817).

Three tiers, mirroring ``tests/test_place_and_route_power_stack.py``'s split:

- unit checks on generated geometry (no binary): the reporter's measured
  shapes (issue #7817: a 24 nm M4 wire at y 53,988-54,012, an 84 nm column
  whose pad merge makes a 96 nm section, on-track neighbours) and exactly
  what the repair draws for each, that a foreign conductor in the patch
  ring blocks the patch, that an off-grid wire carrying its own V3 is left
  (the ``V3.M4.AUX.2`` protection), and that a non-ASAP7 PDK is a
  byte-identical no-op;
- a **static parity** check pinning the thresholds this pass hard-codes to
  the ones ``decks/asap7.drc`` states;
- a **differential oracle** gated on the ``klayout`` binary: the real deck
  over the same generated layout must flag the three families before the
  repair and clear them -- raising nothing else -- after it, and a target
  the pass reports in ``left`` must stay exactly what the deck flags.
"""

from __future__ import annotations

import random
import re
import shutil

import klayout.db as kdb
import pytest

from klayout_tools._layout import write_layout
from klayout_tools.decks.asap7_rules import DECK_PATH
from klayout_tools.drc import run_drc_klayout_engine
from klayout_tools.place_and_route_m4_grid import (
    _ACROSS_SPACE_NM,
    _ALONG_SPACE_NM,
    _GRID_NM,
    _MAX_WIDTH_NM,
    _MIN_ALONG_WIDTH_NM,
    _REACH_NM,
    _candidate_bands,
    _contacts,
    _family_violations,
    _is_target,
    _region_sections,
    _report,
    _sections,
    repair_m4_grid,
)

#: The deck's own nominal dbu (``asap7.lyt``): 0.25 nm.
DBU = 0.00025

M4 = (40, 0)
V3 = (35, 0)
LEF_TO_GDS = {"M4": M4, "V3": V3}

_needs_klayout = pytest.mark.skipif(
    shutil.which("klayout") is None,
    reason="klayout binary is not installed on this machine",
)


def _nm(value: float) -> int:
    """Nanometres at the DRM's 1x drawing scale -> database units."""
    return int(round(value / 1000.0 / DBU))


class _Builder:
    """M4-only geometry at the reporter's measured coordinates (issue
    #7817): a 24 nm stub spanning y 53,988-54,012 -- off the 24 nm grid on
    both edges and off the 48 nm track grid, so ``M4.AUX.1`` and
    ``M4.AUX.2`` both flag it -- beside an on-track wire at y
    54,000-54,024, plus an ~84 nm x 900 nm column whose via-pad merge makes
    one section 96 nm wide (``M4.W.3``'s even-multiple class) and leaves
    the 84 nm edge off grid (``M4.AUX.1``)."""

    def __init__(self) -> None:
        self.layout = kdb.Layout()
        self.layout.dbu = DBU
        self.top = self.layout.create_cell("top")

    def box(self, layer, x0, y0, x1, y1) -> None:
        self.top.shapes(self.layout.layer(*layer)).insert(
            kdb.Box(_nm(x0), _nm(y0), _nm(x1), _nm(y1))
        )

    def reporter_shapes(self, *, blocker: bool = False, own_v3: bool = False) -> None:
        # The off-grid 24 nm stub (M4.AUX.1 + M4.AUX.2).
        self.box(M4, 0, 53988, 300, 54012)
        # The on-track control wire: 24 nm on the 48 nm track grid, clean.
        self.box(M4, 600, 54000, 900, 54024)
        # The 84 nm column and its pad merge: a 96 nm (M4.W.3) section
        # over x 2000-2088, an off-grid 84 nm edge (M4.AUX.1) beyond it.
        self.box(M4, 2000, 0, 2900, 84)
        self.box(M4, 2000, 84, 2088, 96)
        if blocker:
            # 20 nm from the stub's end: inside the repair ring's 40 nm
            # along margin (and itself an M4.S.2 violation), so no patch
            # may draw toward it.
            self.box(M4, 320, 54000, 500, 54024)
        if own_v3:
            # A V3 whose horizontal edges coincide with the stub's: the
            # only V3.M4.AUX.2-clean configuration. Growing the stub past
            # the V3 edges would newly flag that rule, so the stub is left.
            self.box(V3, 100, 53988, 118, 54012)

    def run(self, variant: str = "asap7A") -> dict:
        return repair_m4_grid(
            kdb,
            layout=self.layout,
            top_cell=self.top,
            variant=variant,
            lef_to_gds=LEF_TO_GDS,
        )

    def merged(self, layer) -> list[kdb.Box]:
        index = self.layout.find_layer(*layer)
        region = kdb.Region(self.top.begin_shapes_rec(index)).merged()
        return sorted(
            (p.bbox() for p in region.each()), key=lambda b: (b.left, b.bottom)
        )


def _deck_counts(path) -> dict[str, int]:
    """Violations per rule the packaged ASAP7 deck reports on a GDS."""
    counts: dict[str, int] = {}
    for violation in run_drc_klayout_engine(str(path), str(DECK_PATH))["violations"]:
        counts[violation["rule"]] = counts.get(violation["rule"], 0) + 1
    return counts


def test_reporter_shapes_are_repaired_with_documented_geometry():
    """Every new edge lands on the 24 nm grid, every repaired band's height
    is an odd multiple of it (so ``M4.W.3``'s even-multiple classes and
    ``W.2``'s maximum are both escaped), the x extent never moves, and the
    on-track control wire is untouched."""
    b = _Builder()
    b.reporter_shapes()
    report = b.run()
    assert report["status"] == "repaired"
    assert report["targets"] == 2
    assert report["repaired"] == 2
    assert report["left"] == 0
    assert report["patches"] == 4  # two bands x (grow-below + grow-above)
    assert b.merged(M4) == [
        # The stub: the 72 nm (3 x 24) band y 53,952-54,024.
        kdb.Box(0, _nm(53952), _nm(300), _nm(54024)),
        # The control wire, byte-for-byte as drawn.
        kdb.Box(_nm(600), _nm(54000), _nm(900), _nm(54024)),
        # The column + pad merge: the 120 nm (5 x 24) band y -24..96,
        # a perfect rectangle (the notch and the bend go with it).
        kdb.Box(_nm(2000), _nm(-24), _nm(2900), _nm(96)),
    ]


def test_a_pure_w3_rectangle_is_a_target_and_is_repaired():
    """A 96 nm on-grid rectangle carries no AUX marker of its own -- only
    the even-multiple width -- and is still repaired."""
    b = _Builder()
    b.box(M4, 0, 0, 300, 96)
    report = b.run()
    assert report == {
        "status": "repaired",
        "reason": None,
        "patches": 1,
        "targets": 1,
        "repaired": 1,
        "left": 0,
    }
    # The 120 nm (5 x 24) band starting one grid step below: the most
    # balanced of the two candidates (the [0, 120] one grows 24 nm up
    # instead, and sorts after by lowest-bottom).
    assert b.merged(M4) == [kdb.Box(0, _nm(-24), _nm(300), _nm(96))]


def test_foreign_conductor_in_the_spacing_ring_blocks_the_repair():
    """An on-track wire 20 nm from the stub's end sits inside the band's
    M4.S.2 ring, so no patch may draw: the target is counted in ``left``
    and its geometry is untouched."""
    b = _Builder()
    b.reporter_shapes(blocker=True)
    report = b.run()
    assert report["status"] == "violations"
    assert report["targets"] == 2
    assert report["repaired"] == 1  # the column/pad target is still free
    assert report["left"] == 1
    stubs = [box for box in b.merged(M4) if box.left == 0]
    assert stubs == [kdb.Box(0, _nm(53988), _nm(300), _nm(54012))]


def test_off_grid_wire_carrying_its_own_v3_is_left():
    """Growing the stub past its V3's coincident horizontal edges would
    newly flag ``V3.M4.AUX.2`` (V3 must be exactly as wide as the M4 it
    lands on), so the wire is left for via geometry this pass does not
    touch -- the enclosure around the V3 is unchanged."""
    b = _Builder()
    b.reporter_shapes(own_v3=True)
    report = b.run()
    assert report["targets"] == 2
    assert report["left"] == 1
    assert b.merged(M4) == [
        kdb.Box(0, _nm(53988), _nm(300), _nm(54012)),
        kdb.Box(_nm(600), _nm(54000), _nm(900), _nm(54024)),
        kdb.Box(_nm(2000), _nm(-24), _nm(2900), _nm(96)),
    ]
    assert b.merged(V3) == [kdb.Box(_nm(100), _nm(53988), _nm(118), _nm(54012))]


def test_wire_merged_with_an_on_track_neighbour_becomes_one_clean_band():
    """The reporter's cluster: the off-grid stub already overlaps the
    on-track wire, so the merged polygon mixes off- and on-grid sections.
    The repair bands the whole conductor -- one rectangle, every edge on
    the grid, no bend (``M4.AUX.3`` clears as a side effect)."""
    b = _Builder()
    b.box(M4, 0, 53988, 300, 54012)
    b.box(M4, 250, 54000, 700, 54024)
    report = b.run()
    assert report == {
        "status": "repaired",
        "reason": None,
        "patches": 2,
        "targets": 1,
        "repaired": 1,
        "left": 0,
    }
    assert b.merged(M4) == [kdb.Box(0, _nm(53976), _nm(700), _nm(54048))]


def test_clean_layout_reports_clean_and_draws_nothing():
    b = _Builder()
    b.box(M4, 0, 54000, 300, 54024)
    b.box(M4, 600, 0, 900, 72)  # odd multiple, on-grid
    report = b.run()
    assert report["status"] == "clean"
    assert report["patches"] == 0
    assert b.merged(M4) == [
        kdb.Box(0, _nm(54000), _nm(300), _nm(54024)),
        kdb.Box(_nm(600), 0, _nm(900), _nm(72)),
    ]


def test_absent_m4_layer_in_the_layout_reports_clean():
    b = _Builder()
    b.box(V3, 0, 0, 18, 24)
    report = b.run()
    assert report["status"] == "clean"
    assert report["patches"] == 0


def test_non_asap7_pdk_is_a_byte_identical_no_op(tmp_path):
    b = _Builder()
    b.reporter_shapes()
    before = tmp_path / "before.gds"
    write_layout(b.layout, str(before), RuntimeError)
    report = b.run(variant="sky130A")
    assert report["status"] == "skipped"
    assert "not ASAP7" in report["reason"]
    after = tmp_path / "after.gds"
    write_layout(b.layout, str(after), RuntimeError)
    assert before.read_bytes() == after.read_bytes()


def test_missing_m4_layer_in_the_map_reports_a_named_skip():
    b = _Builder()
    b.reporter_shapes()
    report = repair_m4_grid(
        kdb,
        layout=b.layout,
        top_cell=b.top,
        variant="asap7A",
        lef_to_gds={k: v for k, v in LEF_TO_GDS.items() if k != "M4"},
    )
    assert report["status"] == "skipped"
    assert report["reason"] == "no M4 layer in the KLayout layer map"


def test_rerun_is_deterministic(tmp_path):
    """Two fresh builds of the reporter's layout repair to the same GDS,
    bytes identical (the pass sorted its targets and candidates)."""
    outs = []
    for i in range(2):
        b = _Builder()
        b.reporter_shapes()
        assert b.run()["status"] == "repaired"
        path = tmp_path / f"run{i}.gds"
        write_layout(b.layout, str(path), RuntimeError)
        outs.append(path.read_bytes())
    assert outs[0] == outs[1]


def test_thresholds_match_the_deck():
    """Static parity: the numbers this pass hard-codes are the ones
    ``decks/asap7.drc`` states (ASAP7 has no curated rule table to resolve
    them from, so this test keeps the two in step)."""
    text = DECK_PATH.read_text(encoding="utf-8")
    # The M4-M7 loop's own per-layer table: M4's grid 24 nm and W.2
    # maximum 480 nm.
    assert re.search(r'\{ "M4" => \[m4, :h, 24, 480\]', text)
    assert _GRID_NM == 24.0
    assert _MAX_WIDTH_NM == 480.0
    # W.5's along minimum and S.2's along spacing, shared by the family.
    assert "along_width(m, dir, 44.nm)" in text
    assert _MIN_ALONG_WIDTH_NM == 44.0
    assert "along_space(m, dir, 40.nm)" in text
    assert _ALONG_SPACE_NM == 40.0
    # S.1's across spacing is the layer grid itself (24 nm for M4).
    assert "across_space(m, dir, g.nm)" in text
    assert _ACROSS_SPACE_NM == _GRID_NM
    # W.3's even-multiple loop, from the first even multiple up to wmax.
    assert "(2 * g).step(wmax, 2 * g).map do |w|" in text
    # AUX.1's 24 nm grid (offset 0) and AUX.2's 48 nm track grid.
    assert "across_ongrid(m, dir, g.nm)" in text
    assert "across_ongrid(stretched, dir, (2 * g).nm)" in text
    # The V3 exact-width rule whose mirror protects a V3-carrying wire.
    assert "(horz(v3.overlapping(m4)) - horz(m4))" in text


@_needs_klayout
def test_counts_match_the_real_deck(tmp_path):
    """The differential oracle (issue #7817): the packaged ASAP7 deck
    flags the three reported families on the generated layout -- the
    reporter's measured shapes -- the repair clears them, and no other
    rule family's count rises."""
    b = _Builder()
    b.reporter_shapes()
    before = tmp_path / "reporter.gds"
    b.layout.write(str(before))

    before_counts = _deck_counts(before)
    assert before_counts.get("M4.AUX.1", 0) > 0
    assert before_counts.get("M4.AUX.2", 0) > 0
    assert before_counts.get("M4.W.3", 0) > 0

    assert b.run()["status"] == "repaired"
    after = tmp_path / "reporter-repaired.gds"
    b.layout.write(str(after))
    after_counts = _deck_counts(after)
    for rule in ("M4.AUX.1", "M4.AUX.2", "M4.W.3"):
        assert after_counts.get(rule, 0) == 0, (rule, after_counts)
    for rule, count in after_counts.items():
        assert count <= before_counts.get(rule, 0), (rule, before_counts, after_counts)


@_needs_klayout
def test_wire_merged_with_an_on_track_neighbour_clears_the_deck(tmp_path):
    b = _Builder()
    b.box(M4, 0, 53988, 300, 54012)
    b.box(M4, 250, 54000, 700, 54024)
    gds = tmp_path / "merged.gds"
    b.layout.write(str(gds))
    assert _deck_counts(gds).get("M4.AUX.1", 0) > 0
    assert b.run()["status"] == "repaired"
    gds = tmp_path / "merged-repaired.gds"
    b.layout.write(str(gds))
    assert _deck_counts(gds) == {}


@_needs_klayout
def test_blocked_target_stays_what_the_deck_flags(tmp_path):
    """A target counted in ``left`` is not forced: with the column/pad
    target absent, the blocked stub is the only target, nothing is drawn,
    and the deck's counts are identical before and after the run."""
    b = _Builder()
    b.box(M4, 0, 53988, 300, 54012)
    b.box(M4, 320, 54000, 500, 54024)
    before = tmp_path / "blocked.gds"
    b.layout.write(str(before))
    before_counts = _deck_counts(before)
    assert before_counts.get("M4.AUX.1", 0) > 0
    assert before_counts.get("M4.AUX.2", 0) > 0

    report = b.run()
    assert report == {
        "status": "violations",
        "reason": None,
        "patches": 0,
        "targets": 1,
        "repaired": 0,
        "left": 1,
    }
    after = tmp_path / "blocked-repaired.gds"
    b.layout.write(str(after))
    assert _deck_counts(after) == before_counts


@_needs_klayout
def test_v3_carrying_target_is_left_without_raising_v3_m4_aux2(tmp_path):
    """The refusal the V3 mirror guards: leaving the wire keeps the deck's
    V3.M4.AUX.2 count at zero while the M4 families it carries stay
    flagged (they are the honest ``left``)."""
    b = _Builder()
    b.reporter_shapes(own_v3=True)
    gds = tmp_path / "v3.gds"
    b.layout.write(str(gds))
    assert _deck_counts(gds).get("V3.M4.AUX.2", 0) == 0

    report = b.run()
    assert report["left"] == 1
    gds = tmp_path / "v3-repaired.gds"
    b.layout.write(str(gds))
    counts = _deck_counts(gds)
    assert counts.get("V3.M4.AUX.2", 0) == 0
    assert counts.get("M4.AUX.1", 0) > 0


@pytest.mark.parametrize("contact", ["V3", "V4", "M4.pin"])
def test_repair_preserves_foreign_contacts(contact, tmp_path):
    from klayout_tools.extract import run_extract

    b = _Builder()
    b.box(M4, 0, 108, 300, 132)
    child = b.layout.create_cell("NEIGHBOUR")
    b.top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans()))
    b.top.shapes(b.layout.layer(40, 251)).insert(kdb.Text("SIGNAL", _nm(240), _nm(120)))
    if contact == "M4.pin":
        child.shapes(b.layout.layer(40, 251)).insert(
            kdb.Text("OTHER", _nm(108), _nm(100))
        )
    else:
        via, other = (45, 50) if contact == "V4" else (35, 30)
        child.shapes(b.layout.layer(via, 0)).insert(
            kdb.Box(_nm(96), _nm(80), _nm(120), _nm(104))
        )
        b.box((other, 0), 96, 0, 120, 250)
        child.shapes(b.layout.layer(other, 251)).insert(
            kdb.Text("OTHER", _nm(108), _nm(40))
        )
    before = b.merged(M4)
    assert b.run()["left"] == 1
    assert b.merged(M4) == before
    if contact == "V4":
        # Flatten this tiny fixture so the extractor exposes both top pins.
        b.top.flatten(-1, False)
        path, netlist = tmp_path / "untouched.gds", tmp_path / "untouched.spi"
        b.layout.write(str(path))
        result = run_extract(str(path), "asap7", top="top", output=str(netlist))
        assert result["warnings"] == []
        pins = next(
            line.split()[2:]
            for line in netlist.read_text().splitlines()
            if line.upper().startswith(".SUBCKT TOP ")
        )
        assert set(pins) == {"SIGNAL", "OTHER"}


def test_repair_uses_a_band_clear_of_a_foreign_cut():
    b = _Builder()
    b.box(M4, 0, 108, 300, 132)
    b.box((45, 0), 96, 68, 120, 92)
    # The first candidate (72..144 nm) would reach that V4. The next
    # band remains clear, and a different V4 already on M4 stays connected.
    b.box((45, 0), 192, 108, 216, 132)
    assert b.run()["repaired"] == 1
    assert b.merged(M4) == [kdb.Box(_nm(0), _nm(96), _nm(300), _nm(168))]


# --------------------------------------------------------------------------- #
# Issue #11644: the neighbourhood index answers what the whole layer did.
# --------------------------------------------------------------------------- #

V4 = (45, 0)
PIN = (40, 251)
LEF_TO_GDS_WITH_V4 = {"M4": M4, "V3": V3, "V4": V4}


def _reference_repair(kdb, *, layout, top_cell, variant, lef_to_gds) -> dict:
    """The pass as it was before issue #11644, kept as the oracle: every
    question a candidate asks is put to the whole layer -- ``m4 - poly``,
    ``m4.interacting(context).merged()``, ``cuts.interacting(patch)``,
    ``labels.interacting(patch)`` -- and every patch is merged back into
    the whole region."""
    m4_index = layout.find_layer(*lef_to_gds["M4"])
    m4 = kdb.Region(top_cell.begin_shapes_rec(m4_index)).merged()
    cuts, labels = _contacts(kdb, layout, top_cell, lef_to_gds)
    grid, wmax = _nm(_GRID_NM), _nm(_MAX_WIDTH_NM)
    report = _report("clean")
    for poly in sorted(m4.each(), key=lambda polygon: polygon.bbox()):
        if not _is_target(kdb, poly, grid, 2 * grid, wmax):
            continue
        report["targets"] += 1
        patch = _reference_polygon(
            kdb,
            top_cell=top_cell,
            m4_index=m4_index,
            m4=m4,
            poly=poly,
            cuts=cuts,
            labels=labels,
            dbu_um=layout.dbu,
        )
        if patch is None:
            report["left"] += 1
            continue
        m4 = (m4 + patch).merged()
        report["repaired"] += 1
        report["patches"] += patch.count()
    if report["left"]:
        report["status"] = "violations"
    elif report["patches"]:
        report["status"] = "repaired"
    return report


def _reference_polygon(
    kdb, *, top_cell, m4_index, m4, poly, cuts, labels, dbu_um
) -> kdb.Region | None:
    grid, wmax = _nm(_GRID_NM), _nm(_MAX_WIDTH_NM)
    along, across = _nm(_ALONG_SPACE_NM), _nm(_ACROSS_SPACE_NM)
    poly_region = kdb.Region(poly)
    others = m4 - poly_region
    for bottom, top in _candidate_bands(poly.bbox(), grid, 2 * grid, wmax):
        band_box = kdb.Box(poly.bbox().left, bottom, poly.bbox().right, top)
        patch = kdb.Region(band_box) - poly_region
        if patch.is_empty():
            continue
        zone = kdb.Region(band_box.enlarged(along, across)) - poly_region
        if not (zone & others).is_empty():
            continue
        if (
            any(
                not layer.interacting(patch).not_overlapping(poly_region).is_empty()
                for layer in cuts
            )
            or not labels.interacting(patch).not_interacting(poly_region).is_empty()
        ):
            continue
        reach = _nm(_REACH_NM)
        context = kdb.Region(band_box.enlarged(reach, reach))
        local = m4.interacting(context).merged()
        v3_local = cuts[0].interacting(context)
        before = _family_violations(kdb, local, v3_local, dbu_um)
        after = _family_violations(kdb, (local + patch).merged(), v3_local, dbu_um)
        if after - before:
            continue
        for piece in patch.each():
            top_cell.shapes(m4_index).insert(piece)
        return patch
    return None


def _mixed_fixture() -> tuple[kdb.Layout, kdb.Cell]:
    """Repaired and left targets, a non-box target, and a target whose
    decision depends on an earlier patch, far enough apart not to see each
    other: a target no candidate repairs safely is left; one carrying its
    own V3 is left; one whose every band covers a foreign pin label is
    left; the column/pad merge is repaired as one rectangle; a V4 the
    first band would reach sends a target to its second band; and in the
    pair at the right, the lower stub's drawn patch is what pushes the
    upper one to its second band."""
    b = _Builder()
    b.box(M4, 0, 53988, 300, 54012)
    # Left: a foreign wire 20 nm from the lower stub's end.
    b.box(M4, 0, 53868, 300, 53892)
    b.box(M4, 320, 53856, 500, 53880)
    # Repaired, non-box.
    b.box(M4, 2000, 0, 2900, 84)
    b.box(M4, 2000, 84, 2088, 96)
    # Repaired with its second band: a V4 the first would reach.
    b.box(M4, 10000, 108, 10300, 132)
    b.box(V4, 10200, 68, 10212, 92)
    b.box(V4, 10100, 108, 10112, 132)
    # Left: its own V3.
    b.box(M4, 15000, 100000, 15300, 100024)
    b.box(V3, 15100, 100000, 15118, 100024)
    # Left: a foreign label in the notch every band fills.
    b.box(M4, 20000, 0, 20900, 84)
    b.box(M4, 20000, 84, 20888, 96)
    b.top.shapes(b.layout.layer(*PIN)).insert(kdb.Text("OTHER", _nm(20894), _nm(90)))
    # The pair: the lower stub's first band meets the wire below it, so it
    # takes its second (53880-53952); that patch then fills the upper
    # stub's first zone (from 53928), which its own polygon (to 53916)
    # does not reach, so the upper stub takes its second band too.
    b.box(M4, 25000, 53892, 25300, 53916)
    b.box(M4, 25320, 53784, 25500, 53856)
    b.box(M4, 25000, 53988, 25300, 54012)
    return b.layout, b.top


def test_repaired_geometry_and_report_are_what_the_whole_layer_implementation_drew():
    """The acceptance oracle of issue #11644: on a fixture with repaired
    and left targets, a non-box target and a target whose decision depends
    on an earlier patch, the indexed pass draws the geometry and reports
    the counts the whole-layer implementation did (recorded from it)."""
    layout, top = _mixed_fixture()
    report = repair_m4_grid(
        kdb,
        layout=layout,
        top_cell=top,
        variant="asap7A",
        lef_to_gds=LEF_TO_GDS_WITH_V4,
    )
    assert report == {
        "status": "violations",
        "reason": None,
        "patches": 10,
        "targets": 8,
        "repaired": 5,
        "left": 3,
    }
    region = kdb.Region(top.begin_shapes_rec(layout.layer(*M4))).merged()
    drawn = sorted(
        ((p.bbox().left, p.bbox().bottom, p.bbox().right, p.bbox().top), p.is_box())
        for p in region.each()
    )
    assert drawn == [
        # The blocked stub, as drawn, and the stub on the 72 nm band
        # 53952-54024.
        ((_nm(0), _nm(53868), _nm(300), _nm(53892)), True),
        ((_nm(0), _nm(53952), _nm(300), _nm(54024)), True),
        # The blocked stub's foreign wire, as drawn.
        ((_nm(320), _nm(53856), _nm(500), _nm(53880)), True),
        # The column + pad merge: the 120 nm band -24..96.
        ((_nm(2000), _nm(-24), _nm(2900), _nm(96)), True),
        # The V4 target on its second band, 96-168.
        ((_nm(10000), _nm(96), _nm(10300), _nm(168)), True),
        # The V3-carrying stub, as drawn.
        ((_nm(15000), _nm(100000), _nm(15300), _nm(100024)), True),
        # The labelled column: its notch and bend are left as drawn.
        ((_nm(20000), _nm(0), _nm(20900), _nm(96)), False),
        # The pair: the lower stub on its second band (53880-53952), the
        # upper one on its second band (53976-54048), the wire below them
        # as drawn.
        ((_nm(25000), _nm(53880), _nm(25300), _nm(53952)), True),
        ((_nm(25000), _nm(53976), _nm(25300), _nm(54048)), True),
        ((_nm(25320), _nm(53784), _nm(25500), _nm(53856)), True),
    ]


def _random_spec(rng: random.Random, boxes: int, span: int) -> list[tuple]:
    """Shapes on a 12 nm lattice (the half grid, so every other line is
    off-grid): M4 boxes of the widths the families flag and clean ones,
    overlapping so targets merge into non-box polygons, V3/V4 cuts and
    pin labels among them."""
    spec = []
    for _ in range(boxes):
        x, y = rng.randrange(0, span) * 12, rng.randrange(0, span) * 12
        width = rng.choice((24, 36, 48, 72, 84, 96, 120, 168))
        height = rng.choice((24, 36, 48, 72, 84, 96, 120))
        spec.append((M4, (x, y, x + width, y + height)))
    for _ in range(boxes):
        x, y = rng.randrange(0, span) * 12, rng.randrange(0, span) * 12
        spec.append((rng.choice((V3, V4)), (x, y, x + 18, y + 24)))
    for i in range(boxes // 2):
        x, y = rng.randrange(0, span) * 12, rng.randrange(0, span) * 12
        spec.append((PIN, kdb.Text(f"P{i}", _nm(x), _nm(y))))
    return spec


def _build(spec: list[tuple]) -> tuple[kdb.Layout, kdb.Cell]:
    b = _Builder()
    for layer, shape in spec:
        if isinstance(shape, kdb.Text):
            b.top.shapes(b.layout.layer(*layer)).insert(shape)
        else:
            b.box(layer, *shape)
    return b.layout, b.top


def _geometry(layout, top) -> kdb.Region:
    return kdb.Region(top.begin_shapes_rec(layout.layer(*M4))).merged()


def test_indexed_pass_matches_the_whole_layer_implementation_on_random_layouts():
    """Seeded random layouts: the report and the drawn M4 are the whole-layer
    implementation's, whatever mix of repaired, left, non-box and
    patch-dependent targets the seed makes."""
    # Sparse seeds (16 boxes over 60 lattice steps) repair most targets;
    # crowded ones (10 over 30) leave most, with cuts and labels in the way.
    totals = {"repaired": 0, "left": 0}
    for seed in range(16):
        density = (16, 60) if seed % 2 == 0 else (10, 30)
        spec = _random_spec(
            random.Random(11644 + seed), boxes=density[0], span=density[1]
        )
        results = []
        for repair in (repair_m4_grid, _reference_repair):
            layout, top = _build(spec)
            report = repair(
                kdb,
                layout=layout,
                top_cell=top,
                variant="asap7A",
                lef_to_gds=LEF_TO_GDS_WITH_V4,
            )
            results.append((report, _geometry(layout, top)))
        assert results[0][0] == results[1][0], seed
        assert (results[0][1] ^ results[1][1]).is_empty(), seed
        for key in totals:
            totals[key] += results[0][0][key]
    # The seeds exercise both outcomes; a run that repaired or left nothing
    # would compare nothing.
    assert min(totals.values()) > 0, totals


def _random_polygons(rng: random.Random, shapes: int) -> kdb.Region:
    """Rectilinear polygons with notches and holes: boxes unioned on a
    lattice, then boxes removed."""
    region = kdb.Region()
    for _ in range(shapes):
        x, y = rng.randrange(-12, 12) * 4, rng.randrange(-12, 12) * 4
        box = (x, y, x + rng.randrange(1, 6) * 4, y + rng.randrange(1, 6) * 4)
        region |= kdb.Region(kdb.Box(*box))
    for _ in range(shapes // 2):
        x, y = rng.randrange(-12, 12) * 4, rng.randrange(-12, 12) * 4
        box = (x, y, x + rng.randrange(1, 4) * 4, y + rng.randrange(1, 4) * 4)
        region -= kdb.Region(kdb.Box(*box))
    return region


def test_strip_decomposition_by_edge_sweep_is_the_region_booleans_one():
    """Issue #11644: ``_sections`` cuts a rectilinear polygon by sweeping
    its horizontal edges once instead of a Region boolean per strip; on
    seeded polygons with notches and holes, with the holes kept and with
    them resolved into the contour, the pieces are the booleans' pieces
    (so ``_is_target`` classifies the same). A slanted polygon keeps the
    booleans."""
    rng = random.Random(11644)
    non_box = 0
    for _ in range(60):
        for poly in _random_polygons(rng, rng.randrange(2, 14)).each():
            expected = sorted(_region_sections(kdb, poly))
            assert sorted(_sections(kdb, poly)) == expected
            non_box += not poly.is_box()
            resolved = kdb.Polygon(poly)
            resolved.resolve_holes()
            assert sorted(_sections(kdb, resolved)) == expected
            grid, wmax = _nm(_GRID_NM), _nm(_MAX_WIDTH_NM)
            assert _is_target(kdb, resolved, grid, 2 * grid, wmax) == _is_target(
                kdb, poly, grid, 2 * grid, wmax
            )
    assert non_box > 50
    slanted = kdb.Polygon(
        [kdb.Point(0, 0), kdb.Point(_nm(400), _nm(400)), kdb.Point(_nm(400), 0)]
    )
    assert _sections(kdb, slanted) == _region_sections(kdb, slanted)
