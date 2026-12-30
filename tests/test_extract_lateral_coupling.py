"""Lateral (same-layer sidewall) coupling tests for `klt extract
--parasitics --critical-net` (issue #976 / Epic #709 Phase 2a; the gf180mcu
deck table and the `parasitics.lateral_coupling` capability signal are
issue #5742; the sg13g2 deck table is issue #9653).

Split out of `test_extract.py` (issue #5742) when the new tests pushed
that module past its file-size ratchet ceiling; the shared sky130
fixtures (`_make_lateral_coupling_layout`, `_write_gds`, `_lateral_run`)
are imported from there."""

from __future__ import annotations

import dataclasses
import itertools

import klayout.db as kdb
import pytest

from klayout_tools.extract import run_extract
from test_extract import _lateral_run, _make_lateral_coupling_layout, _write_gds


def test_lateral_coupling_matches_when_only_one_side_critical(tmp_path):
    """The lateral pass qualifies a pair when *either* side is named --
    naming the non-victim side (`AGR`) finds the identical pair."""
    path = _write_gds(_make_lateral_coupling_layout(), tmp_path / "lateral.gds")
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "lateral.spice"),
        parasitics=True,
        critical_nets=["AGR"],
    )
    para = report["parasitics"]
    assert para["cc_count"] == 1
    assert para["total_coupling_capacitance_ff"] == pytest.approx(0.044)


def _make_gf180mcu_lateral_coupling_layout(top_name: str = "TOP") -> kdb.Layout:
    """Two same-layer (Metal1, gf180mcu ``metals[0]``) nets purpose-built
    for the lateral coupling pass on the gf180mcu deck (issue #5742):

    - Net ``AGR``: a 2x1 um Metal1 bar.
    - Net ``VIC``: a 2x1 um Metal1 bar 0.24 um to the right -- inside
      Metal1's own lookback (``metal_sidewall_lookback_um[0]`` = 2x
      ``metal1.space.1`` = 0.46 um) and DRC-legal against the 0.23 um
      ``metal1.space.1`` rule itself, with a fully-facing 1 um edge.

    No vertical-overlap geometry, so the fixture's coupling is lateral-only
    (the sky130 twin above, retargeted to gf180mcu's Metal1 layer/label
    purpose)."""
    layout = kdb.Layout()
    top = layout.create_cell(top_name)

    def draw(layer, datatype, box):
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(layer, datatype, text, x, y):
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(x, y))
        )

    draw(34, 0, kdb.Box(0, 0, 2000, 1000))  # Metal1, net AGR
    label(34, 10, "AGR", 1000, 500)
    draw(34, 0, kdb.Box(2240, 0, 4240, 1000))  # Metal1, net VIC -- 0.24 um gap
    label(34, 10, "VIC", 3240, 500)

    return layout


def test_lateral_coupling_null_without_critical_net_selection(tmp_path):
    """`lateral_coupling` is `null` when no critical-net selection was
    requested (issue #5742): the field signals a capability state for a
    lateral pass, and no lateral pass ran -- neither "computed" nor
    "unmodelled" applies."""
    para = _lateral_run(tmp_path)["parasitics"]
    assert para["lateral_coupling"] is None
    assert para["cc_count"] == 0


def test_lateral_coupling_computed_on_gf180mcu_deck(tmp_path):
    """Issue #5742, deck half: the gf180mcu deck curates
    `metal_sidewalls`, so `--critical-net` on it is no longer an
    unconditional zero -- `lateral_coupling` reads "computed" and the
    AGR<->VIC pair couples at 1 um facing edge x Metal1's 0.040512 fF/um
    coefficient (`defaultsidewall allm1 metal1 40.512`, aF/um / 1000,
    gf180mcuD.tech @ the deck's pinned commit, nominal corner)."""
    path = _write_gds(
        _make_gf180mcu_lateral_coupling_layout(), tmp_path / "lateral.gds"
    )
    report = run_extract(
        path,
        "gf180mcu",
        output=str(tmp_path / "lateral.spice"),
        parasitics=True,
        critical_nets=["VIC"],
    )
    para = report["parasitics"]
    assert para["lateral_coupling"] == "computed"
    assert para["cc_count"] == 1
    assert para["total_coupling_capacitance_ff"] == pytest.approx(0.040512)
    # The deck now curates the coefficient, so the "no lateral coupling
    # coefficient" warning must no longer fire.
    assert not any("PARASITICS.metal_sidewalls" in w for w in report["warnings"])


def _make_sg13g2_lateral_coupling_layout(top_name: str = "TOP") -> kdb.Layout:
    """Same-layer (Metal2, sg13g2 ``metals[1]``) nets purpose-built for the
    lateral coupling pass on the sg13g2 deck (issue #9653):

    - Net ``AGR``: a 2x1 um Metal2 bar.
    - Net ``VIC``: a 2x1 um Metal2 bar 0.22 um to the right -- inside
      Metal2's own lookback (``metal_sidewall_lookback_um[1]`` = 2x
      ``metal2.space.1`` = 0.42 um) and DRC-legal against the 0.21 um
      ``metal2.space.1`` rule itself, with a fully-facing 1 um edge.
    - Net ``FAR``: a 2x1 um Metal2 bar 0.50 um to the right of ``VIC`` --
      outside the same lookback, so it must contribute zero lateral
      coupling to ``VIC``.

    No vertical-overlap geometry, so the fixture's coupling is lateral-only
    (the gf180mcu twin above, retargeted to sg13g2's Metal2.drawing (10/0)
    and Metal2.text (10/25) layers)."""
    layout = kdb.Layout()
    top = layout.create_cell(top_name)

    def draw(layer, datatype, box):
        top.shapes(layout.layer(layer, datatype)).insert(box)

    def label(layer, datatype, text, x, y):
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(x, y))
        )

    draw(10, 0, kdb.Box(0, 0, 2000, 1000))  # Metal2, net AGR
    label(10, 25, "AGR", 1000, 500)
    draw(10, 0, kdb.Box(2220, 0, 4220, 1000))  # Metal2, net VIC -- 0.22 um gap
    label(10, 25, "VIC", 3220, 500)
    draw(10, 0, kdb.Box(4720, 0, 6720, 1000))  # Metal2, net FAR -- 0.50 um gap
    label(10, 25, "FAR", 5720, 500)

    return layout


def test_lateral_coupling_computed_on_sg13g2_deck(tmp_path):
    """Issue #9653, the deck half gf180mcu got in #5742: the sg13g2 deck
    curates `metal_sidewalls`, so `--critical-net` on it is no longer an
    unconditional zero -- `lateral_coupling` reads "computed" and the
    AGR<->VIC pair couples at 1 um facing edge x Metal2's 0.040981 fF/um
    coefficient (`defaultsidewall allm2 metal2 40.981`, aF/um / 1000,
    ihp-sg13g2-extract.tech @ the deck's pinned PDK commit, nominal
    `variants ()` corner)."""
    path = _write_gds(_make_sg13g2_lateral_coupling_layout(), tmp_path / "lateral.gds")
    report = run_extract(
        path,
        "sg13g2",
        output=str(tmp_path / "lateral.spice"),
        parasitics=True,
        critical_nets=["VIC"],
    )
    para = report["parasitics"]
    assert para["lateral_coupling"] == "computed"
    assert para["cc_count"] == 1
    assert para["total_coupling_capacitance_ff"] == pytest.approx(0.040981)

    by_net = {entry["net"]: entry for entry in para["nets"]}
    assert set(by_net) == {"AGR", "VIC", "FAR"}
    assert by_net["VIC"]["coupled"] == [
        {
            "net": "AGR",
            "net_id": by_net["AGR"]["net_id"],
            "capacitance_ff": pytest.approx(0.040981),
            "levels": [],
            "lateral_levels": [1],  # Metal2 is metals[1] (Metal1, Metal2, ...)
        }
    ]
    assert by_net["AGR"]["coupled"] == [
        {
            "net": "VIC",
            "net_id": by_net["VIC"]["net_id"],
            "capacitance_ff": pytest.approx(0.040981),
            "levels": [],
            "lateral_levels": [1],
        }
    ]
    assert by_net["FAR"]["coupled"] == []

    # The written SPICE carries one two-terminal `C` card between AGR's and
    # VIC's hub nodes, at the same facing-edge x coefficient value.
    cc_lines = [
        ln
        for ln in (tmp_path / "lateral.spice").read_text().splitlines()
        if ln.startswith("Ccc_")
    ]
    assert len(cc_lines) == 1
    assert float(cc_lines[0].split()[3]) == pytest.approx(0.040981e-15)

    # The deck now curates the coefficient, so the "no lateral coupling
    # coefficient" warning must no longer fire.
    assert not any("PARASITICS.metal_sidewalls" in w for w in report["warnings"])


# `defaultsidewall` rows of `libs.tech/magic/ihp-sg13g2-extract.tech` at
# `sg13g2.py`'s pinned IHP-Open-PDK commit `_IHP_OPEN_PDK_COMMIT`
# (`5cccb161...`, the v0.3.0 tag), nominal `variants ()` corner block (lines
# 189-502): (`EXTRACTION_DECK.metals` level, magic alias, file line, first
# parameter in aF/um). The `hrhc`/`lrhc` (lines 503-812) and `hrlc`/`lrlc`
# (813-1120) blocks repeat the aliases with different numbers and are not
# used.
_SG13G2_SIDEWALL_ROWS = (
    ("Metal1", "allm1 metal1", 212, 28.735),
    ("Metal2", "allm2 metal2", 238, 40.981),
    ("Metal3", "allm3 metal3", 269, 37.679),
    ("Metal4", "allm4 metal4", 305, 49.526),
    ("Metal5", "allm5 metal5", 346, 53.129),
    ("TopMetal1", "allm6 metal6", 392, 162.172),
    ("TopMetal2", "allm7 metal7", 443, 227.323),
)

# 2x each level's own same-layer minimum spacing: `metal1.space.1` 0.18 um,
# `metal2-5.space.1` 0.21 um, `topmetal1.space.1` 1.64 um, `topmetal2.space.1`
# 2.00 um.
_SG13G2_LOOKBACK_UM = (0.36, 0.42, 0.42, 0.42, 0.42, 3.28, 4.0)


def test_sg13g2_metal_sidewalls_pin_tech_rows_and_lookbacks():
    """Issue #9653: every one of the seven sg13g2 `metal_sidewalls`
    coefficients is the first parameter of its own `defaultsidewall` row
    (aF/um / 1000 -> fF/um), and every lookback is 2x the deck's own
    `metalN.space.1` / `topmetalN.space.1` minimum-spacing rule -- read back
    from `sg13g2.DECK` rather than assumed, TopMetal1/TopMetal2 included."""
    from klayout_tools.decks import sg13g2

    deck = sg13g2.PARASITICS
    assert len(deck.metals) == len(_SG13G2_SIDEWALL_ROWS)
    assert len(deck.metal_sidewalls) == len(deck.metals)
    assert len(deck.metal_sidewall_lookback_um) == len(deck.metals)
    spacing_dbu = {rule.id: rule.threshold_dbu for rule in sg13g2.DECK}
    for index, (level, alias, line, aF_per_um) in enumerate(_SG13G2_SIDEWALL_ROWS):
        coefficient = deck.metal_sidewalls[index]
        assert coefficient == pytest.approx(aF_per_um / 1000), (level, alias, line)
        rule_id = f"{level.lower()}.space.1"
        lookback = deck.metal_sidewall_lookback_um[index]
        assert lookback == pytest.approx(_SG13G2_LOOKBACK_UM[index]), (level, rule_id)
        assert lookback == pytest.approx(
            2 * spacing_dbu[rule_id] * sg13g2.NOMINAL_DBU_UM
        ), (level, rule_id)


def test_sg13g2_metal_sidewalls_match_fetched_tech_file_when_available():
    """Differential twin of the pin above (issue #9653), the way
    `test_parasitic_corner.py` reads an installed gf180mcu magic tech file:
    where the pinned IHP-Open-PDK release has been fetched
    (`scripts/fetch-ihp-sg13g2.sh` ships the v0.3.0 tag archive -- the same
    commit the deck pins to), parse its `ihp-sg13g2-extract.tech` and compare
    every nominal-corner `defaultsidewall` first parameter with the deck.
    Skipped where no install is present; the literal pin above is the
    CI-checkable half."""
    from helpers.ihp_sg13g2_root import find_ihp_sg13g2
    from klayout_tools.decks import sg13g2

    root = find_ihp_sg13g2(require_stdcell=False)
    if root is None:
        pytest.skip("pinned IHP-Open-PDK install not fetched locally")
    tech = root / "libs.tech/magic/ihp-sg13g2-extract.tech"
    if not tech.is_file():
        pytest.skip(f"{tech} is not present in the fetched install")

    # Only the block whose variant list is exactly `()`: the file's other
    # blocks (`(hrhc),(lrhc)`, `(hrlc),(lrlc)`, the `(),(hrhc),...`
    # catch-alls) repeat the aliases with different numbers.
    nominal_rows = []
    selected = False
    for line in tech.read_text().splitlines():
        fields = line.split("#", 1)[0].split()
        if fields[:1] == ["variants"]:
            selected = fields[1] == "()"
        elif selected and fields:
            nominal_rows.append(fields)

    deck = sg13g2.PARASITICS
    for index, (level, alias, line, _) in enumerate(_SG13G2_SIDEWALL_ROWS):
        prefix = ["defaultsidewall", *alias.split()]
        (row,) = [row for row in nominal_rows if row[: len(prefix)] == prefix]
        first_parameter_af_per_um = float(row[len(prefix)])
        assert deck.metal_sidewalls[index] == pytest.approx(
            first_parameter_af_per_um / 1000
        ), (level, alias, line)


def test_lateral_coupling_unmodelled_on_deck_without_sidewalls(tmp_path, monkeypatch):
    """Issue #5742, signal half: a deck that curates no `metal_sidewalls`
    reports `lateral_coupling: "unmodelled"` -- machine-readable, no
    string-matching required -- while the existing prose warning stays
    (back-compat). Both read the same `any(metal_sidewalls)` predicate, so
    neither can report a capability the other denies for a resolved
    selection."""
    import klayout_tools.extract as extract_mod
    from klayout_tools.decks import sky130

    empty_deck = dataclasses.replace(
        sky130.PARASITICS, metal_sidewalls=(), metal_sidewall_lookback_um=()
    )
    monkeypatch.setattr(extract_mod, "get_parasitics_deck", lambda name: empty_deck)
    path = _write_gds(_make_lateral_coupling_layout(), tmp_path / "lateral.gds")
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "lateral.spice"),
        parasitics=True,
        critical_nets=["VIC"],
    )
    para = report["parasitics"]
    assert para["lateral_coupling"] == "unmodelled"
    assert para["cc_count"] == 0
    assert para["total_coupling_capacitance_ff"] == 0.0
    assert any("PARASITICS.metal_sidewalls" in w for w in report["warnings"])


# Issue #12311's Metal1 rectangles (um). `a` is net A; `left` and `right` sit
# 0.18 um either side of it and are strapped into net B on Metal2 through Via1.
# A's two facing edges are 0.6 um long and B's are 0.3 um.
_UNEQUAL_EDGE_M1_BOXES = {
    "a": (0.07, 0.30, 0.37, 0.90),
    "left": (-0.47, 0.46, -0.11, 0.76),
    "right": (0.55, 0.46, 0.91, 0.76),
}
_UNEQUAL_EDGE_VIA1_X = {"left": -0.385, "right": 0.635}


def _unequal_edge_run(tmp_path, order, *, critical):
    """Extract the Metal1 rectangles inserted in ``order`` and return A-B's
    ``(capacitance_ff, lateral_coupling, levels, lateral_levels, spice_value)``,
    having checked both nets' entries and the single SPICE card against it."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")

    def draw(layer, datatype, shape):
        top.shapes(layout.layer(layer, datatype)).insert(shape)

    for name in order:
        draw(8, 0, kdb.DBox(*_UNEQUAL_EDGE_M1_BOXES[name]))
        if name in _UNEQUAL_EDGE_VIA1_X:
            x = _UNEQUAL_EDGE_VIA1_X[name]
            draw(19, 0, kdb.DBox(x, 0.515, x + 0.19, 0.705))
    draw(10, 0, kdb.DBox(-0.6, 0.51, 1.1, 0.71))  # the same strap in every case
    draw(8, 25, kdb.DText("A", kdb.DTrans(0.2, 0.4)))
    draw(10, 25, kdb.DText("B", kdb.DTrans(1.05, 0.61)))

    path = _write_gds(layout, tmp_path / "order.gds")
    spice = tmp_path / "order.spice"
    para = run_extract(
        path,
        "sg13g2",
        output=str(spice),
        parasitics=True,
        critical_net_all=critical,
    )["parasitics"]
    by_net = {entry["net"]: entry for entry in para["nets"]}
    (to_b,) = by_net["A"]["coupled"]
    (to_a,) = by_net["B"]["coupled"]
    assert (to_b["net"], to_a["net"]) == ("B", "A")
    for key in ("capacitance_ff", "levels", "lateral_levels"):
        assert to_a[key] == to_b[key]
    (card,) = [ln for ln in spice.read_text().splitlines() if ln.startswith("Ccc_")]
    spice_value = card.split()[3]
    assert float(spice_value) == pytest.approx(
        to_b["capacitance_ff"] * 1e-15, abs=1e-21
    )
    return (
        to_b["capacitance_ff"],
        para["lateral_coupling"],
        tuple(map(tuple, to_b["levels"])),
        tuple(to_b["lateral_levels"]),
        spice_value,
    )


def test_sg13g2_lateral_coupling_ignores_polygon_insertion_order(tmp_path):
    """Issue #12311: with unequal facing edges the pass measured one side only,
    and which side followed the Metal1 insertion order. Both nets' facing
    lengths now count (their mean), for each of B's rectangles."""
    vertical_ff = 0.004033
    per_side_ff = (0.6 + 0.3) / 2 * 0.028735
    lateral_ff = {}
    for sides in (("left",), ("right",), ("left", "right")):
        results = set()
        for order in itertools.permutations(("a", *sides)):
            baseline = _unequal_edge_run(tmp_path, order, critical=False)
            assert baseline[:4] == (vertical_ff, None, ((0, 1),), ())
            results.add(_unequal_edge_run(tmp_path, order, critical=True))
        ((total_ff, capability, levels, lateral_levels, _spice),) = results
        assert (capability, levels, lateral_levels) == ("computed", ((0, 1),), (0,))
        lateral_ff[sides] = total_ff - vertical_ff
        assert lateral_ff[sides] == pytest.approx(len(sides) * per_side_ff, abs=2e-6)

    assert lateral_ff["left", "right"] == pytest.approx(
        lateral_ff[("left",)] + lateral_ff[("right",)], abs=2e-6
    )
