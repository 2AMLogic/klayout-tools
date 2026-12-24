"""Non-adjacent metal overlap findings for `klt extract --parasitics`
(issue #10570): the report-only diagnostic naming the geometry the adjacent
level coupling pass leaves out -- `parasitics.unmodelled_overlaps[]`,
`parasitics.unmodelled_overlap_by_layer_pair` and the `warnings[]` summary
-- and proof that none of it moves an R or C value. The gf180mcu fixtures
are the issue's own 10 x 10 um Metal1-under-Metal3 plates, Metal2 empty,
half covered or fully covered; shared helpers come from `test_extract`."""

from __future__ import annotations

import random

import klayout.db as kdb
import pytest

import klayout_tools.extract_parasitics as extract_parasitics_module
import klayout_tools.extract_parasitics_unmodelled_overlap as unmodelled_module
from klayout_tools.extract import run_extract
from klayout_tools.extract_parasitics_unmodelled_overlap import (
    UNMODELLED_OVERLAP_MIN_UM2,
    UNMODELLED_OVERLAP_WARN_UM2,
)
from test_extract import _write_gds

# gf180mcu routing stack, 0-based as `deck.metals` indexes it. Labels sit on
# each metal's datatype-10 pin purpose; Via1 joins Metal1 to Metal2, Via2
# Metal2 to Metal3.
METAL1, METAL2, METAL3, METAL4 = (34, 0), (36, 0), (42, 0), (46, 0)
VIA1, VIA2, VIA3 = (35, 0), (38, 0), (40, 0)
PLATE = (0, 0, 10000, 10000)  # a 10 x 10 um plate: 100 um^2
APART = (20000, 0, 30000, 10000)  # the same plate, 10 um to the right
HALF = (0, 0, 5000, 10000)  # the plate's left half


def _pin(metal: tuple[int, int]) -> tuple[int, int]:
    return (metal[0], 10)


def _layout_with(shapes, labels=()):
    """A single-cell layout holding ``shapes`` (``(layer, datatype, box)``)
    and ``labels`` (``(layer, datatype, text, x, y)``)."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    for layer, datatype, box in shapes:
        top.shapes(layout.layer(layer, datatype)).insert(box)
    for layer, datatype, text, x, y in labels:
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Text(text, kdb.Trans(x, y))
        )
    return layout


def _centre(box):
    return (box[0] + box[2]) // 2, (box[1] + box[3]) // 2


def _plate_layout(cover=None, upper=METAL3, upper_box=PLATE):
    """Net ``LOW`` on Metal1 and net ``HIGH`` on ``upper``, each a labelled
    plate (coincident 10 x 10 um by default); ``cover`` (a Metal2 box) is
    drawn between them. Each net is labelled at its plate's centre."""
    plates = [(METAL1, PLATE), (upper, upper_box)]
    if cover is not None:
        plates.append((METAL2, cover))
    shapes = [(metal[0], 0, kdb.Box(*box)) for metal, box in plates]
    labels = [
        (*_pin(metal), name, *_centre(box))
        for (metal, box), name in zip(plates[:2], ("LOW", "HIGH"), strict=True)
    ]
    return _layout_with(shapes, labels)


def _run(tmp_path, layout, name="overlap", deck="gf180mcu", **kwargs):
    report = run_extract(
        _write_gds(layout, tmp_path / f"{name}.gds"),
        deck,
        output=str(tmp_path / f"{name}.spice"),
        parasitics=True,
        **kwargs,
    )
    return report, report["parasitics"]


def _net(para, name):
    return next(entry for entry in para["nets"] if entry["net"] == name)


def _plate(net_entry, index, layer):
    """The expected ``lower``/``upper`` object of a finding."""
    return {
        "net": net_entry["net"],
        "net_id": net_entry["net_id"],
        "metal_index": index,
        "layer": layer[0],
        "datatype": layer[1],
    }


def _low_high(para, area_um2, upper=METAL3, upper_index=2):
    return {
        "lower": _plate(_net(para, "LOW"), 0, METAL1),
        "upper": _plate(_net(para, "HIGH"), upper_index, upper),
        "area_um2": area_um2,
    }


def _unmodelled_warnings(report):
    return [w for w in report["warnings"] if "non-adjacent levels" in w]


def test_non_adjacent_overlap_is_one_finding_with_nets_layers_and_area(tmp_path):
    """Two nets on Metal1 and Metal3, coincident 10 x 10 um plates, Metal2
    empty: exactly one finding naming both nets, their levels and layers and
    the full 100 um^2 -- with the default net selection and no coupling
    element anywhere."""
    report, para = _run(tmp_path, _plate_layout())
    assert para["unmodelled_overlaps"] == [_low_high(para, 100.0)]
    assert para["unmodelled_overlap_by_layer_pair"] == {
        "0/2": {"count": 1, "area_um2": 100.0}
    }
    assert para["cc_count"] == 0
    assert all(entry["coupled"] == [] for entry in para["nets"])
    spice = (tmp_path / "overlap.spice").read_text().splitlines()
    assert sorted(line.split()[0] for line in spice if line[:1] == "C") == [
        "CHIGH",
        "CLOW",
    ]
    assert len(_unmodelled_warnings(report)) == 1


def test_intermediate_metal_shields_half_then_all_of_the_overlap(tmp_path):
    """Cover half the footprint with Metal2 and the finding reports the 50
    um^2 still exposed; cover all of it and the pair has no finding at all.
    The covering Metal2 carries no net of its own: any drawn conductor
    shields."""
    report, para = _run(tmp_path, _plate_layout(cover=HALF))
    assert para["unmodelled_overlaps"] == [_low_high(para, 50.0)]
    assert para["unmodelled_overlap_by_layer_pair"] == {
        "0/2": {"count": 1, "area_um2": 50.0}
    }
    assert not _unmodelled_warnings(report)

    _, para = _run(tmp_path, _plate_layout(cover=PLATE), name="full")
    assert para["unmodelled_overlaps"] == []
    assert para["unmodelled_overlap_by_layer_pair"] == {}


def test_adjacent_pair_keeps_its_coupling_capacitor_and_gets_no_finding(tmp_path):
    """Move the upper plate to Metal2 and the pair is the adjacent case the
    extractor already handles: one coupling capacitor, no finding."""
    report, para = _run(tmp_path, _plate_layout(upper=METAL2))
    assert para["unmodelled_overlaps"] == []
    assert para["unmodelled_overlap_by_layer_pair"] == {}
    assert para["cc_count"] == 1
    assert para["total_coupling_capacitance_ff"] == pytest.approx(5.9027)
    assert _net(para, "LOW")["coupled"][0]["levels"] == [[0, 1]]
    assert not _unmodelled_warnings(report)


def test_diagnostic_preserves_the_electrical_result(tmp_path):
    """The fixture keeps exactly the ground capacitors it had before the
    diagnostic existed: the same plates apart report the same per-net R/C."""
    _, overlapping = _run(tmp_path, _plate_layout(), name="overlapping")
    _, apart = _run(tmp_path, _plate_layout(upper_box=APART), name="apart")
    assert overlapping["unmodelled_overlaps"] and not apart["unmodelled_overlaps"]
    for name in ("LOW", "HIGH"):
        for field in ("resistance_ohm", "capacitance_ff", "by_layer", "coupled"):
            assert _net(overlapping, name)[field] == _net(apart, name)[field]
    assert _net(overlapping, "LOW")["capacitance_ff"] == pytest.approx(4.57724)
    assert _net(overlapping, "HIGH")["capacitance_ff"] == pytest.approx(2.21024)
    assert overlapping["model_revision"] == apart["model_revision"] == 4
    assert overlapping["total_coupling_capacitance_ff"] == 0.0


def test_one_nets_own_overlap_two_levels_apart_is_not_a_finding(tmp_path):
    """A net's upper plate over its own lower strap, its middle-level jumper
    elsewhere, is one net's via stack: connectivity, not an omitted coupling."""
    layout = _layout_with(
        [
            (METAL1[0], 0, kdb.Box(0, 0, 20000, 5000)),
            (METAL2[0], 0, kdb.Box(15000, 0, 20000, 5000)),
            (METAL3[0], 0, kdb.Box(0, 0, 20000, 10000)),
            (VIA1[0], 0, kdb.Box(16000, 1000, 17000, 2000)),
            (VIA2[0], 0, kdb.Box(18000, 1000, 19000, 2000)),
        ],
        [(*_pin(METAL1), "A", 1000, 2500)],
    )
    _, para = _run(tmp_path, layout, name="stack")
    assert [entry["net"] for entry in para["nets"]] == ["A"]
    assert para["unmodelled_overlaps"] == []
    assert para["unmodelled_overlap_by_layer_pair"] == {}


def test_two_nets_sharing_a_label_are_still_a_pair(tmp_path):
    """Two unconnected clusters both labelled ``A`` are two nodes (issue
    #9516): the overlap between them is a real finding, naming each island
    by its own ``net_id``."""
    layout = _layout_with(
        [(METAL1[0], 0, kdb.Box(*PLATE)), (METAL3[0], 0, kdb.Box(*PLATE))],
        [(*_pin(METAL1), "A", 5000, 5000), (*_pin(METAL3), "A", 5000, 5000)],
    )
    _, para = _run(tmp_path, layout, name="islands")
    islands = {entry["by_layer"][0]["layer"]: entry for entry in para["nets"]}
    assert set(islands) == {"metal0", "metal2"}
    assert para["unmodelled_overlaps"] == [
        {
            "lower": _plate(islands["metal0"], 0, METAL1),
            "upper": _plate(islands["metal2"], 2, METAL3),
            "area_um2": 100.0,
        }
    ]


def test_every_metal_level_between_shields_and_a_via_layer_does_not(tmp_path):
    """Metal1 under Metal4 with Metal2 and Metal3 each covering a distinct
    quarter: half the footprint is exposed. A via layer between two empty
    metal levels is no metal conductor and shields nothing (the finding is
    stated in the routing stack's metal levels, per docs/cli/extract.md)."""
    layout = _layout_with(
        [
            (METAL1[0], 0, kdb.Box(*PLATE)),
            (METAL4[0], 0, kdb.Box(*PLATE)),
            (METAL2[0], 0, kdb.Box(0, 0, 5000, 5000)),
            (METAL3[0], 0, kdb.Box(5000, 5000, 10000, 10000)),
        ],
        [(*_pin(METAL1), "LOW", 5000, 5000), (*_pin(METAL4), "HIGH", 5000, 5000)],
    )
    _, para = _run(tmp_path, layout, name="two_shields")
    assert para["unmodelled_overlaps"] == [
        _low_high(para, 50.0, upper=METAL4, upper_index=3)
    ]
    assert para["unmodelled_overlap_by_layer_pair"] == {
        "0/3": {"count": 1, "area_um2": 50.0}
    }

    via_only = _layout_with(
        [
            (METAL1[0], 0, kdb.Box(*PLATE)),
            (METAL3[0], 0, kdb.Box(*PLATE)),
            (VIA2[0], 0, kdb.Box(*PLATE)),
        ],
        [(*_pin(METAL1), "LOW", 5000, 5000), (*_pin(METAL3), "HIGH", 5000, 5000)],
    )
    _, para = _run(tmp_path, via_only, name="via_only")
    assert para["unmodelled_overlaps"] == [_low_high(para, 100.0)]


def test_below_minimum_area_is_counted_but_not_listed(tmp_path):
    """The per-pair list keeps to plate- and strap-scale overlaps; a smaller
    one still appears in the complete per-layer-pair account."""
    layout = _layout_with(
        [
            (METAL1[0], 0, kdb.Box(0, 0, 2000, 2000)),
            (METAL3[0], 0, kdb.Box(0, 0, 2000, 2000)),
        ],
        [(*_pin(METAL1), "LOW", 1000, 1000), (*_pin(METAL3), "HIGH", 1000, 1000)],
    )
    _, para = _run(tmp_path, layout, name="small")
    assert UNMODELLED_OVERLAP_MIN_UM2 == 10.0
    assert para["unmodelled_overlaps"] == []
    assert para["unmodelled_overlap_by_layer_pair"] == {
        "0/2": {"count": 1, "area_um2": 4.0}
    }


def test_one_finding_per_net_pair_and_level_pair(tmp_path):
    """One finding per net pair *and* level pair: a net strapped on Metal3
    and Metal4 over two Metal1 nets gives one finding on Metal1/Metal3 and
    one on Metal1/Metal4, each level pair accounted on its own."""
    layout = _layout_with(
        [
            (METAL1[0], 0, kdb.Box(0, 0, 10000, 10000)),
            (METAL1[0], 0, kdb.Box(20000, 0, 30000, 10000)),
            (METAL4[0], 0, kdb.Box(0, 0, 30000, 10000)),
            (METAL3[0], 0, kdb.Box(20000, 0, 30000, 10000)),
            (VIA3[0], 0, kdb.Box(25000, 5000, 26000, 6000)),
            (METAL2[0], 0, kdb.Box(0, 0, 30000, 2000)),
        ],
        [
            (*_pin(METAL1), "ZED", 5000, 5000),
            (*_pin(METAL1), "BEE", 25000, 5000),
            (*_pin(METAL4), "AYE", 5000, 8000),
        ],
    )
    _, para = _run(tmp_path, layout, name="two_pairs")
    # AYE's Metal4 plate covers both; its Metal3 part covers only BEE, and
    # the Metal2 strip shields the bottom 2 um of each 10 x 10 um overlap.
    aye = _net(para, "AYE")
    assert [
        (
            finding["lower"]["net"],
            finding["upper"]["net"],
            finding["lower"]["metal_index"],
            finding["upper"]["metal_index"],
            finding["area_um2"],
        )
        for finding in para["unmodelled_overlaps"]
    ] == [("BEE", "AYE", 0, 2, 80.0), ("ZED", "AYE", 0, 3, 80.0)]
    assert all(
        finding["upper"]["net_id"] == aye["net_id"]
        for finding in para["unmodelled_overlaps"]
    )
    assert para["unmodelled_overlap_by_layer_pair"] == {
        "0/2": {"count": 1, "area_um2": 80.0},
        "0/3": {"count": 1, "area_um2": 80.0},
    }


def test_scoped_run_shields_with_every_conductor_but_lists_measured_nets_only(
    tmp_path,
):
    """`--parasitics-net` scopes which nets can be plates (an unmeasured net
    has no region to report); a shield still counts whoever it belongs to."""
    layout = _plate_layout(cover=HALF)
    layout.cell("TOP").shapes(layout.layer(*_pin(METAL2))).insert(
        kdb.Text("MID", 2500, 5000)
    )
    _, para = _run(tmp_path, layout, name="scoped", parasitics_nets=["LOW", "HIGH"])
    assert para["unmodelled_overlaps"] == [_low_high(para, 50.0)]
    assert {entry["net"] for entry in para["nets"]} == {"LOW", "HIGH"}

    _, para = _run(tmp_path, layout, name="scoped_low", parasitics_nets=["LOW"])
    assert para["unmodelled_overlaps"] == []
    assert para["unmodelled_overlap_by_layer_pair"] == {}


def test_sky130_reports_li1_and_met2_by_their_own_layers(tmp_path):
    """A finding's levels are `deck.metals` indices and its layers the deck's
    own pairs: sky130's local interconnect is level 0, not a "Metal1"."""
    layout = _layout_with(
        [(67, 20, kdb.Box(*PLATE)), (69, 20, kdb.Box(*PLATE))],
        [(67, 5, "LOW", 5000, 5000), (69, 5, "HIGH", 5000, 5000)],
    )
    _, para = _run(tmp_path, layout, name="sky", deck="sky130")
    assert para["unmodelled_overlaps"] == [
        {
            "lower": _plate(_net(para, "LOW"), 0, (67, 20)),
            "upper": _plate(_net(para, "HIGH"), 2, (69, 20)),
            "area_um2": 100.0,
        }
    ]


def test_warning_summarises_findings_at_or_above_the_threshold(tmp_path):
    """One `warnings[]` entry per run, only when a finding reaches 100 um^2:
    it names the count, the threshold and the largest finding, however many
    findings there are."""
    assert UNMODELLED_OVERLAP_WARN_UM2 == 100.0
    report, _ = _run(tmp_path, _plate_layout(), name="at_threshold")
    (warning,) = _unmodelled_warnings(report)
    for fragment in (
        "adjacent metal levels only",
        "1 net pair(s)",
        "at least 100 um^2 each",
        "largest 100 um^2 of 34/0 under 42/0 between 'LOW' and 'HIGH'",
        "parasitics.unmodelled_overlaps[]",
    ):
        assert fragment in warning

    layout = _layout_with(
        [
            (METAL1[0], 0, kdb.Box(0, 0, 10000, 10000)),
            (METAL1[0], 0, kdb.Box(20000, 0, 40000, 10000)),
            (METAL3[0], 0, kdb.Box(0, 0, 40000, 10000)),
        ],
        [
            (*_pin(METAL1), "LOW", 5000, 5000),
            (*_pin(METAL1), "WIDE", 30000, 5000),
            (*_pin(METAL3), "HIGH", 1000, 1000),
        ],
    )
    report, _ = _run(tmp_path, layout, name="two_big")
    (warning,) = _unmodelled_warnings(report)
    assert "2 net pair(s)" in warning
    assert "largest 200 um^2 of 34/0 under 42/0 between 'WIDE' and 'HIGH'" in warning


def _random_stack(rng):
    """Rectangles on a 6 x 6 grid of 10 um cells, up to one per cell and level
    so nothing touches on a level; 70% are labelled with a name from a
    four-letter pool, so several nets share a label. Returns the
    ``(_layout_with)`` arguments."""
    shapes, labels = [], []
    for metal in (METAL1, METAL2, METAL3, METAL4):
        for cell in range(36):
            if rng.random() < 0.25:
                continue
            x0 = (cell % 6) * 10000 + rng.randint(0, 3000)
            y0 = (cell // 6) * 10000 + rng.randint(0, 3000)
            box = kdb.Box(
                x0, y0, x0 + rng.randint(2000, 6000), y0 + rng.randint(2000, 6000)
            )
            shapes.append((metal[0], 0, box))
            if rng.random() < 0.7:
                labels.append((*_pin(metal), rng.choice("ABCD"), x0 + 500, y0 + 500))
    return shapes, labels


def _brute_force_exposed_areas(metal_regions, net_ids, dbu, drawn):
    """The finding list's direct definition, with no index or piece walk:
    for every distinct net pair on levels two or more apart, ``lower & upper``
    minus each intervening level's drawn union, keyed like a finding."""
    reference = {}
    for lo in range(len(metal_regions) - 2):
        for hi in range(lo + 2, len(metal_regions)):
            for net_lo, region_lo in metal_regions[lo].items():
                for net_hi, region_hi in metal_regions[hi].items():
                    if net_lo is net_hi:
                        continue
                    exposed = region_lo & region_hi
                    for mid in range(lo + 1, hi):
                        exposed = exposed - drawn[f"metal{mid}"]
                    if not exposed.is_empty():
                        reference[(lo, hi, net_ids[net_lo], net_ids[net_hi])] = (
                            exposed.area() * dbu * dbu
                        )
    return reference


def test_pass_matches_a_brute_force_per_net_pair_reference(tmp_path, monkeypatch):
    """On a randomised four-level stack the piece-by-piece pass agrees with
    the direct definition on which net pairs exist and on every area. The
    per-pair list's minimum is set aside for the comparison."""
    captured = {}
    real = unmodelled_module.compute_unmodelled_overlaps

    def spy(metal_regions, net_ids, net_names, deck, dbu, drawn):
        captured.update(
            metal_regions=metal_regions, net_ids=net_ids, dbu=dbu, drawn=drawn
        )
        return real(metal_regions, net_ids, net_names, deck, dbu, drawn)

    monkeypatch.setattr(extract_parasitics_module, "compute_unmodelled_overlaps", spy)
    monkeypatch.setattr(unmodelled_module, "UNMODELLED_OVERLAP_MIN_UM2", 0.0)
    shapes, labels = _random_stack(random.Random(10570))
    _, para = _run(tmp_path, _layout_with(shapes, labels), name="random")
    reference = _brute_force_exposed_areas(**captured)
    assert len(reference) > 20
    got = {
        (
            finding["lower"]["metal_index"],
            finding["upper"]["metal_index"],
            finding["lower"]["net_id"],
            finding["upper"]["net_id"],
        ): finding["area_um2"]
        for finding in para["unmodelled_overlaps"]
    }
    assert set(got) == set(reference)
    for key, area_um2 in reference.items():
        assert got[key] == pytest.approx(area_um2, abs=1e-6)
    assert sum(
        bucket["area_um2"]
        for bucket in para["unmodelled_overlap_by_layer_pair"].values()
    ) == pytest.approx(sum(reference.values()), abs=1e-4)
