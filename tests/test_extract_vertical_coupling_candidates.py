"""The vertical-overlap coupling pass asks a box tree for its candidate net
pairs (issue #12187) and must produce what the all-pairs walk it replaced did.

The baseline here is that walk itself: with ``neighbour_index`` swapped for
one returning every upper net, in order, the pass's loop body is exactly the
all-pairs one.
"""

from __future__ import annotations

from functools import reduce
from operator import add

import klayout.db as kdb
import pytest

from klayout_tools import extract_parasitics_coupling as coupling
from klayout_tools.decks import sky130
from klayout_tools.extract import run_extract
from test_extract import CORPUS_DIR, _write_gds

_LI1, _MET1, _MET2, _MET3, _MET4 = (67, 20), (68, 20), (69, 20), (70, 20), (71, 20)
_MCON, _VIA, _VIA2, _VIA3 = (67, 44), (68, 44), (69, 44), (70, 44)
_CAPM = (89, 44)
_LABEL = {_LI1: (67, 5), _MET1: (68, 5), _MET2: (69, 5), _MET3: (70, 5)}
_LABEL[_MET4] = (71, 5)

_C_LI_MET1, _C_MET1_MET2, _C_MET2_MET3, _C_MET3_MET4, _ = (
    sky130.PARASITICS.metal_overlaps
)
#: Overlap areas (um^2, each a 1 um wide strip) of the ``A``/``B`` pair, one
#: per contribution in accumulation order, chosen so their float sum depends
#: on that order.
_AB_AREAS = (0.6, 0.7, 0.8, 0.9)
_AB_COEFS = (_C_LI_MET1, _C_LI_MET1, _C_MET1_MET2, _C_MET2_MET3)


def _all_pairs_index(regions):
    return lambda region, lookback_dbu: range(len(regions))


def _multi_level_layout() -> kdb.Layout:
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def draw(layer, x0, y0, x1, y1):
        box = kdb.DBox(x0, y0, x1, y1).to_itype(layout.dbu)
        top.shapes(layout.layer(*layer)).insert(box)

    def label(layer, name, x, y):
        text = kdb.Text(name, kdb.Trans(round(x * 1000), round(y * 1000)))
        top.shapes(layout.layer(*_LABEL[layer])).insert(text)

    # `A` and `B`: two via stacks far apart whose arms cross on three level
    # pairs, in both orientations on li1/met1 -- one pair, four contributions.
    for layer in (_LI1, _MET1, _MET2):
        draw(layer, 0, 0, 1, 11)
    for layer in (_LI1, _MET1, _MET2, _MET3):
        draw(layer, 20, 0, 21, 11)
    for x, cuts in ((0, (_MCON, _VIA)), (20, (_MCON, _VIA, _VIA2))):
        for cut in cuts:
            draw(cut, x + 0.4, 10.4, x + 0.55, 10.55)
    h1, h2, h3, h4 = _AB_AREAS
    draw(_LI1, 1, 0, 6, h1)
    draw(_MET1, 5, 0, 20, h1)
    draw(_LI1, 8, 3, 20, 3 + h2)
    draw(_MET1, 1, 3, 9, 3 + h2)
    draw(_MET1, 1, 6, 11, 6 + h3)
    draw(_MET2, 10, 6, 20, 6 + h3)
    draw(_MET2, 1, 9, 13, 9 + h4)
    draw(_MET3, 12, 9, 20, 9 + h4)
    label(_LI1, "A", 0.5, 0.5)
    label(_LI1, "B", 20.5, 0.5)

    # `C`: two separate li1 boxes strapped on met1 (one net on two adjacent
    # levels). `E` sits in the gap, inside `C`'s li1 bounding box but over
    # neither box; `F` sits over the second box.
    draw(_LI1, 30, 0, 31, 3)
    draw(_LI1, 40, 0, 41, 3)
    draw(_MET1, 30, 2.5, 41, 3)
    draw(_MCON, 30.4, 2.6, 30.55, 2.75)
    draw(_MCON, 40.4, 2.6, 40.55, 2.75)
    draw(_MET1, 35, 0, 36, 1)
    draw(_MET1, 40.2, 0, 40.8, 1)
    label(_LI1, "C", 30.5, 0.5)
    label(_MET1, "E", 35.5, 0.5)
    label(_MET1, "F", 40.5, 0.5)

    # Two distinct nets sharing the label `S`.
    draw(_LI1, 50, 0, 52, 2)
    draw(_MET1, 50.5, 0.5, 51.5, 1.5)
    label(_LI1, "S", 50.2, 0.2)
    label(_MET1, "S", 51, 1)

    # Boundary-only contact: `H` shares an edge with `G`, `I` a corner.
    draw(_LI1, 60, 0, 61, 1)
    draw(_MET1, 61, 0, 62, 1)
    draw(_MET1, 59, 1, 60, 2)
    label(_LI1, "G", 60.5, 0.5)
    label(_MET1, "H", 61.5, 0.5)
    label(_MET1, "I", 59.5, 1.5)

    # `M` (met1) overlapped from below by `N0` and from above by `N2`.
    draw(_LI1, 70, 0, 72, 2)
    draw(_MET1, 70, 0, 74, 2)
    draw(_MET2, 71, 0, 73, 2)
    label(_LI1, "N0", 70.5, 0.5)
    label(_MET1, "M", 73.5, 0.5)
    label(_MET2, "N2", 72, 1)

    # A MiM capacitor whose met4 top-plate routing overhangs `capm`.
    draw(_MET3, 80, 0, 90, 10)
    draw(_CAPM, 81, 1, 85, 5)
    draw(_VIA3, 82, 2, 82.2, 2.2)
    draw(_MET4, 81, 1, 88, 5)
    label(_MET3, "PB", 89, 9)
    label(_MET4, "PT", 87, 4)
    return layout


def _extract(layout_path, tmp_path, monkeypatch, *, all_pairs):
    """One extraction: the vertical pass's unrounded result (keyed by cluster
    id), the ``parasitics`` block, and the netlist and SPEF bytes."""
    tmp_path.mkdir()
    netlist, spef = tmp_path / "out.spice", tmp_path / "out.spef"
    vertical = []
    real = coupling.compute_vertical_coupling

    def capture(*args):
        deductions, coupling_ff, coupling_levels = real(*args)
        areas = coupling.collapse_deductions_um2(deductions, args[3])
        vertical.append(
            (
                [((net.cluster_id, level), a) for (net, level), a in areas.items()],
                list(coupling_ff.items()),
                list(coupling_levels.items()),
            )
        )
        return deductions, coupling_ff, coupling_levels

    with monkeypatch.context() as patch:
        patch.setattr(coupling, "compute_vertical_coupling", capture)
        if all_pairs:
            patch.setattr(coupling, "neighbour_index", _all_pairs_index)
        report = run_extract(
            str(layout_path),
            "sky130",
            output=str(netlist),
            parasitics=True,
            spef_output=str(spef),
        )
    (result,) = vertical
    return result, report["parasitics"], netlist.read_bytes(), spef.read_bytes()


def _both(layout_path, tmp_path, monkeypatch):
    """The indexed run, after checking it equals the all-pairs baseline."""
    baseline = _extract(layout_path, tmp_path / "all", monkeypatch, all_pairs=True)
    indexed = _extract(layout_path, tmp_path / "idx", monkeypatch, all_pairs=False)
    # Exact equality, no `approx`: deduction areas, per-pair float sums,
    # contributing level pairs, then everything emitted from them.
    for got, want in zip(indexed, baseline, strict=True):
        assert got == want
    return indexed


def test_multi_level_fixture_matches_the_all_pairs_pass(tmp_path, monkeypatch):
    path = _write_gds(_multi_level_layout(), tmp_path / "levels.gds")
    (deductions, coupling_ff, coupling_levels), block, _, _ = _both(
        path, tmp_path, monkeypatch
    )

    name_of = {net["net_id"]: net["net"] for net in block["nets"]}
    pairs = {
        tuple(sorted((name_of[a], name_of[b]))): (key, ff)
        for key, ff in coupling_ff
        for a, b in [key]
    }
    # Nothing for `E` (only inside `C`'s bounding box), `G`/`H`/`I` (boundary
    # contact) or a net with itself.
    assert set(pairs) == {
        ("A", "B"),
        ("C", "F"),
        ("S", "S"),
        ("M", "N0"),
        ("M", "N2"),
        ("PB", "PT"),
    }
    assert all(a != b for (a, b), _ff in coupling_ff)

    # `A`/`B`: four contributions whose sum depends on the order they are
    # added in, so the equality above pins that order.
    ab_key, ab_ff = pairs[("A", "B")]
    # Areas as the pass computes them (dbu^2 * dbu * dbu), added one at a time
    # (`sum` compensates on 3.12+, which would hide the order).
    terms = [
        round(area * 1000) * 1000 * 0.001 * 0.001 * coef
        for area, coef in zip(_AB_AREAS, _AB_COEFS, strict=True)
    ]
    assert ab_ff == reduce(add, terms)
    assert reduce(add, terms) != reduce(add, reversed(terms))
    assert dict(coupling_levels)[ab_key] == {(0, 1), (1, 2), (2, 3)}

    assert pairs[("C", "F")][1] == pytest.approx(0.6 * _C_LI_MET1)
    # The capacitor's own value covers the overlap under `capm`; only the
    # 12 um^2 overhang couples.
    assert pairs[("PB", "PT")][1] == pytest.approx(12.0 * _C_MET3_MET4)
    # `M`'s two partners overlap each other over 2 um^2: a union, not a sum.
    (m_id,) = (net_id for net_id, name in name_of.items() if name == "M")
    assert dict(deductions)[(m_id, 1)] == pytest.approx(6.0)


def test_routed_block_matches_the_all_pairs_pass(tmp_path, monkeypatch):
    path = CORPUS_DIR / "place_and_route" / "gcd.gds.gz"
    (_, coupling_ff, _), block, _, spef = _both(path, tmp_path, monkeypatch)
    assert len(coupling_ff) > 100
    assert block["cc_count"] == len(coupling_ff)
    assert spef


@pytest.mark.parametrize("nets_per_level", [128, 256])
def test_sparse_levels_are_not_scanned_pairwise(monkeypatch, nets_per_level):
    """One overlap per lower net: the work counted is the candidate pairs the
    pass examines, i.e. its calls to ``_bbox_overlap``."""
    circuit = kdb.Circuit()
    levels: list[dict] = [{} for _ in sky130.PARASITICS.metals]
    for level, regions in enumerate(levels[:2]):
        for k in range(nets_per_level):
            x = k * 1000
            net = circuit.create_net(f"n{level}_{k}")
            regions[net] = kdb.Region(kdb.Box(x, 0, x + 500, 500))
    net_ids = {net: i for i, net in enumerate((*levels[0], *levels[1]))}

    examined = 0
    overlaps = coupling._bbox_overlap

    def counting(a, b):
        nonlocal examined
        examined += 1
        return overlaps(a, b)

    monkeypatch.setattr(coupling, "_bbox_overlap", counting)

    def run():
        nonlocal examined
        examined = 0
        deductions, coupling_ff, coupling_levels = coupling.compute_vertical_coupling(
            levels, net_ids, sky130.PARASITICS, 0.001, circuit
        )
        areas = coupling.collapse_deductions_um2(deductions, 0.001)
        return examined, (list(areas.items()), coupling_ff, coupling_levels)

    indexed_count, indexed = run()
    monkeypatch.setattr(coupling, "neighbour_index", _all_pairs_index)
    baseline_count, baseline = run()

    assert indexed_count == nets_per_level
    assert baseline_count == nets_per_level**2
    assert indexed == baseline
    assert len(indexed[1]) == nets_per_level
