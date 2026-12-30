"""Issue #8191: ``options.normalize_stacks`` through the public ``klt lvs``
path and its request plumbing -- echo, replay, the planar-deck refusal, the
disclosure shape, and when a flat side is reduced at all.

One synthetic ASAP7 series pair drawn in the test canvas goes through
``run_lvs`` (no PDK assets). The reduction rules themselves are pinned on
hand-built netlists in ``test_lvs_stack_reduction.py``; the pinned corpus
lives in ``test_asap7_stack_normalise.py``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import klayout.db as kdb
import pytest

from klayout_tools.lvs import LvsError, _reconstruct_lvs_request, run_lvs
from klayout_tools.lvs_base import CATEGORY_TOPOLOGY_STACK_NORMALISED
from klayout_tools.lvs_finfet import make_finfet_reference_reader
from klayout_tools.lvs_layout_stage import _stack_normalise
from klayout_tools.lvs_stack_normalise import (
    is_flat,
    pairs_cover_devices,
    parse_normalize_stacks,
    stack_disclosures,
    stack_replay_options,
)
from test_asap7_finfet import (
    _NCARD,
    ACTIVE,
    FIN,
    GATE,
    GATE_PIN,
    LISD,
    M1,
    M1_PIN,
    SDT,
    V0,
    _Canvas,
    _draw_implants,
    _errors,
    _lvs,
    _write,
)
from test_lvs_stack_reduction import _DRAWN_BA, _anchored_match, _build, _devices


def test_disclosures_and_replay_follow_the_record_shape():
    records = [
        {
            "circuit": "C",
            "side": "layout",
            "kind": "series-order",
            "chains": 2,
            "stages": 1,
            "devices_before": 4,
            "devices_after": 4,
        },
        {
            "circuit": "C",
            "side": "reference",
            "kind": "parallel-fold",
            "chains": 2,
            "devices_before": 4,
            "devices_after": 2,
            "status": "applied",
        },
    ]
    entries = stack_disclosures(records, CATEGORY_TOPOLOGY_STACK_NORMALISED)
    assert [e["category"] for e in entries] == [CATEGORY_TOPOLOGY_STACK_NORMALISED] * 2
    assert all(e["severity"] == "warning" for e in entries)
    assert (
        "reordered 2 series chain(s) and permuted 1 series stage path(s)"
        in entries[0]["description"]
    )
    assert "folded 2 parallel series stack(s)" in entries[1]["description"]
    assert stack_replay_options({"normalize_stacks": True}) == {
        "normalize_stacks": True
    }
    assert stack_replay_options({"normalize_stacks": False}) == {}
    assert stack_replay_options({}) == {}


def test_option_shape_and_the_planar_refusal():
    assert parse_normalize_stacks({}, finfet=True) is False
    assert parse_normalize_stacks({"normalize_stacks": True}, finfet=True) is True
    with pytest.raises(LvsError, match="JSON boolean"):
        parse_normalize_stacks({"normalize_stacks": "yes"}, finfet=True)
    with pytest.raises(LvsError, match="requires a FinFET layout.deck"):
        parse_normalize_stacks({"normalize_stacks": True}, finfet=False)


def _draw_series_pair(fins: int = 3) -> kdb.Layout:
    """``S - A - mid - B - D``: two nFET gates over one diffusion run, the
    shared source/drain column left uncontacted."""
    c = _Canvas(0.00025)
    y1 = 108 + fins * 108
    width = 300 + 2 * 216 + 300
    c.box(ACTIVE, 184, 108, 300 + 2 * 216 + 100, y1)
    for k in range(fins + 2):
        c.box(FIN, 0, 40 + k * 108, width, 68 + k * 108)
    _draw_implants(
        c, polarity="n", select=True, well=False, vt=None, width=width, y1=y1
    )
    c.box(GATE, 284, -20, 364, y1 + 160)
    c.box(GATE, 284, y1 + 80, 500, y1 + 160)
    c.text(GATE_PIN, "A", 300, y1 + 120)
    c.box(GATE, 500, -160, 580, y1 + 20)
    c.box(GATE, 364, -160, 580, -80)
    c.text(GATE_PIN, "B", 400, -120)
    for cx in (168, 384, 600):
        c.box(SDT, cx, 108, cx + 96, y1)
        c.box(LISD, cx, 108, cx + 96, y1)
    c.box(LISD, 168, -150, 264, 108)
    c.box(V0, 180, -150, 252, -100)
    c.box(M1, 170, -160, 262, -90)
    c.text(M1_PIN, "S", 200, -120)
    c.box(LISD, 600, y1, 696, y1 + 400)
    c.box(V0, 612, y1 + 300, 684, y1 + 372)
    c.box(M1, 600, y1 + 330, 700, y1 + 400)
    c.text(M1_PIN, "D", 640, y1 + 360)
    return c.layout


#: The drawn order, ``S - A - mid - B - D``: both sides agree, no entry.
_CDL_ALIKE = (
    ".SUBCKT TOP S A B D\n"
    "MM0 D B mid vsubs nmos_rvt w=81n l=20n nfin=3\n"
    "MM1 mid A S vsubs nmos_rvt w=81n l=20n nfin=3\n"
    ".ENDS\n"
)
#: ``S - B - mid - A - D``: the same two devices in the other series order.
_CDL_DIFFERENT = (
    ".SUBCKT TOP S A B D\n"
    "MM0 D A mid vsubs nmos_rvt w=81n l=20n nfin=3\n"
    "MM1 mid B S vsubs nmos_rvt w=81n l=20n nfin=3\n"
    ".ENDS\n"
)


def _series_lvs(tmp_path, cdl: str, options: dict | None) -> dict:
    layout = _write(_draw_series_pair(), tmp_path)
    reference = tmp_path / "series.cdl"
    reference.write_text(cdl)
    request = {
        "layout": {"file": layout, "deck": "asap7", "top": "TOP"},
        "reference": {"netlist": str(reference), "top": "TOP"},
    }
    if options is not None:
        request["options"] = options
    return run_lvs(json.dumps(request))


def test_public_path_matches_a_series_pair_only_with_the_option(tmp_path):
    anchored = {"anchor_top_level_pins": True}
    assert _series_lvs(tmp_path, _CDL_ALIKE, anchored)["status"] == "match"
    drawn_differently = _series_lvs(tmp_path, _CDL_DIFFERENT, anchored)
    assert drawn_differently["status"] == "mismatch"
    assert "topology.stack_normalised" not in drawn_differently["category_counts"]
    assert drawn_differently["options"]["normalize_stacks"] is False

    report = _series_lvs(
        tmp_path, _CDL_DIFFERENT, {**anchored, "normalize_stacks": True}
    )

    assert report["status"] == "match", _errors(report)[:3]
    assert report["options"]["normalize_stacks"] is True
    entries = [
        m
        for m in report["mismatches"]
        if m["category"] == CATEGORY_TOPOLOGY_STACK_NORMALISED
    ]
    # The reference already reads A-then-B from D; only the layout is rewritten.
    assert [
        (e["side"], e["details"]["kind"], e["details"]["chains"]) for e in entries
    ] == [("layout", "series-order", 1)]
    assert all(e["severity"] == "warning" for e in entries)
    # A pair drawn alike gets no entry with the option on.
    alike = _series_lvs(tmp_path, _CDL_ALIKE, {**anchored, "normalize_stacks": True})
    assert alike["status"] == "match"
    assert "topology.stack_normalised" not in alike["category_counts"]


def test_flattening_already_flat_stacks_preserves_the_public_lvs_result(tmp_path):
    report = _series_lvs(
        tmp_path,
        _CDL_DIFFERENT,
        {
            "anchor_top_level_pins": True,
            "normalize_stacks": True,
            "flatten_layout": True,
            "flatten_reference": True,
        },
    )
    assert report["status"] == "match", _errors(report)
    assert report["category_counts"][CATEGORY_TOPOLOGY_STACK_NORMALISED] == 1
    assert "topology.flattened" not in report["category_counts"]


def test_option_round_trips_through_rerun_reconstruction(tmp_path):
    on = _lvs(tmp_path, _NCARD.format(n=3), options={"normalize_stacks": True})
    assert on["status"] == "match" and on["options"]["normalize_stacks"] is True
    assert _reconstruct_lvs_request(on)["options"]["normalize_stacks"] is True
    off = _lvs(tmp_path, _NCARD.format(n=3))
    assert off["options"]["normalize_stacks"] is False
    assert "normalize_stacks" not in _reconstruct_lvs_request(off)["options"]


#: ``TOP`` instantiates ``CELL``, which draws ``VSS - A(6) - n - B(3) - Y`` (bulks
#: on ``VSS``, the way a block-level CDL ties them).
_HIERARCHICAL_CDL = (
    ".SUBCKT CELL A B VSS Y\n"
    "MM0 Y A n VSS nmos_rvt w=162n l=20n nfin=6\n"
    "MM1 n B VSS VSS nmos_rvt w=81n l=20n nfin=3\n"
    ".ENDS\n"
    ".SUBCKT TOP A B VSS Y\n"
    "XCELL A B VSS Y CELL\n"
    ".ENDS\n"
)


def _read(tmp_path, text: str) -> kdb.Netlist:
    path = tmp_path / "hierarchical.cdl"
    path.write_text(text)
    netlist = kdb.Netlist()
    netlist.read(str(path), make_finfet_reference_reader())
    return netlist


def _opts(**overrides) -> SimpleNamespace:
    settings = {
        "normalize_stacks": True,
        "flatten_layout": False,
        "flatten_reference": False,
        "finfet_layout": True,
        "supply_nets": [],
    }
    return SimpleNamespace(**{**settings, **overrides})


@pytest.mark.parametrize(
    "pins, called, kept",
    [("VDD VSSG", True, True), ("VDD VSSG", False, False), ("A VSSG", False, True)],
    ids=["rail-called", "rail-uncalled", "signal-uncalled"],
)
def test_normalize_stacks_drops_only_uncalled_rail_stubs(tmp_path, pins, called, kept):
    tap_call = f"XTAP {pins} TAP\n"
    cdl = f".SUBCKT TAP {pins}\n.ENDS\n.SUBCKT TOP {pins}\n{tap_call}.ENDS\n"
    reference = _read(tmp_path, cdl)
    layout = _read(tmp_path, cdl if called else cdl.replace(tap_call, ""))
    request = {
        "layout": {"top": "TOP"},
        "reference": {"top": "TOP", "form": "gate-level-verilog"},
    }
    _stack_normalise(
        (layout, reference),
        request,
        _opts(flatten_reference=True, supply_nets=["vssg"]),
        [],
        reference_subckts=frozenset({"TAP"}),
    )

    top = reference.circuit_by_name("TOP")
    assert [sub.circuit_ref().name for sub in top.each_subcircuit()] == (
        ["TAP"] if kept else []
    )


def test_routed_asap7_variant_is_normalised_before_flattening(tmp_path):
    layout = _read(tmp_path, _HIERARCHICAL_CDL)
    reference = _read(
        tmp_path,
        _HIERARCHICAL_CDL.replace("Y A n", "VSS A n").replace(
            "n B VSS VSS", "n B Y VSS"
        ),
    )
    layout_cell = layout.circuit_by_name("CELL")
    # The extracted midpoint does not carry a pin label.
    layout_cell.net_by_name("N").name = ""
    layout_cell.name = "CELL_ASAP7_75T_R$VAR1"
    reference.circuit_by_name("CELL").name = "CELL_ASAP7_75T_R"
    assert pairs_cover_devices(layout, reference, "TOP", "TOP")
    records = _stack_normalise(
        (layout, reference),
        {"layout": {"top": "TOP"}, "reference": {"top": "TOP"}},
        _opts(flatten_layout=True, flatten_reference=True),
        [],
    )
    assert records
    assert {row["circuit"].upper() for row in records} <= {
        "CELL_ASAP7_75T_R$VAR1",
        "CELL_ASAP7_75T_R",
    }
    assert _anchored_match(layout, reference)


def test_a_flat_side_is_reduced_only_once_both_sides_are_flat(tmp_path):
    """A flat layout has no per-cell counterpart for the reference's ``CELL``.
    Before any flatten neither side may be rewritten -- canonicalising the
    layout alone would turn a stack both sides draw alike into a mismatch --
    and a request that keeps the sides as they are gets no normalisation at
    all. Once the reference is flattened the two tops hold the whole design
    and are reduced as one pair, by the same drawn-alike rule."""
    request = {"layout": {"top": "TOP"}, "reference": {"top": "TOP"}}
    layout = _build(["A", "B", "VSS", "Y"], _DRAWN_BA)
    reference = _read(tmp_path, _HIERARCHICAL_CDL)
    assert is_flat(layout, "TOP") and not is_flat(reference, "TOP")
    assert not pairs_cover_devices(layout, reference, "TOP", "TOP")
    before = _devices(layout)

    assert _stack_normalise((layout, reference), request, _opts(), []) == []
    assert _devices(layout) == before

    # Both sides drew VSS-B-A-Y: after the flatten the plans agree.
    layout = _build(["A", "B", "VSS", "Y"], _DRAWN_BA)
    reference = _read(tmp_path, _HIERARCHICAL_CDL)
    assert (
        _stack_normalise(
            (layout, reference), request, _opts(flatten_reference=True), []
        )
        == []
    )
    assert is_flat(reference, "TOP")
    assert _anchored_match(layout, reference)

    # The reference cell drawn in the canonical order: the flat layout is
    # the side that gets rewritten, as one pair of tops.
    canonical = _HIERARCHICAL_CDL.replace(
        "MM0 Y A n VSS nmos_rvt w=162n l=20n nfin=6\n"
        "MM1 n B VSS VSS nmos_rvt w=81n l=20n nfin=3",
        "MM0 Y B n VSS nmos_rvt w=81n l=20n nfin=3\n"
        "MM1 n A VSS VSS nmos_rvt w=162n l=20n nfin=6",
    )
    assert canonical != _HIERARCHICAL_CDL
    layout = _build(["A", "B", "VSS", "Y"], _DRAWN_BA)
    reference = _read(tmp_path, canonical)
    records = _stack_normalise(
        (layout, reference), request, _opts(flatten_reference=True), []
    )
    assert [(r["side"], r["circuit"], r["kind"]) for r in records] == [
        ("layout", "TOP", "series-order")
    ]
    assert _anchored_match(layout, reference)
