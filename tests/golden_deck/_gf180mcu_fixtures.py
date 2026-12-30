"""Hand-authored golden pairs for gf180mcu's derived-region rules.

Issue #11142: `ESD.3a`, `GR.4`, `GR.6` and `NW.1a_MV`. Issue #11308: `CO.7`.
Issue #12046: `PL.4`, `PL.5a` and `DF.6`.
None fits a generic builder, whose bare one- or two-layer geometry would derive
an empty region. `GR.11` is an `"area"` rule, outside `ALLOWED_CHECKS`; its
pair lives in `tests/test_drc_gf180mcu_esd_guard_ring.py`.
"""

from __future__ import annotations

from typing import Any

_Fixture = dict[str, Any]


def _shapes(*items: tuple[tuple[int, int], list[int]]) -> _Fixture:
    return {"shapes": [{"layer": list(layer), "box": box} for layer, box in items]}


def _esd_to_ncomp(gap: int) -> _Fixture:
    # NCOMP is the 1000 dbu `Comp` square; its `Nplus` overhangs it by 200.
    return _shapes(
        ((22, 0), [0, 0, 1000, 1000]),  # Comp
        ((32, 0), [-200, -200, 1200, 1200]),  # Nplus
        ((24, 0), [1000 + gap, 0, 2600 + gap, 1000]),  # ESD
    )


def _on_guard_ring(layer: tuple[int, int], width: int) -> _Fixture:
    # The Pad (GR.11) sits well inside the bar, clear of `PAD.4`'s Metal5
    # enclosure.
    return _shapes(
        (layer, [0, 0, width, 40_000]),
        ((167, 5), [0, 0, 20_000, 40_000]),  # GUARD_RING_MK
        ((37, 0), [3000, 3000, 8000, 8000]),  # Pad
    )


def _nwell_in_dualgate(width: int) -> _Fixture:
    return _shapes(
        ((21, 0), [0, 0, width, 4000]),  # Nwell
        ((55, 0), [-1000, -1000, 3000, 5000]),  # Dualgate
    )


GF180MCU_ESD_GR_FIXTURES: dict[str, tuple[_Fixture, _Fixture]] = {
    "esd.separation.ncomp.1": (_esd_to_ncomp(500), _esd_to_ncomp(700)),
    **{
        f"{stem}.width.guard_ring_mk.1": (
            _on_guard_ring(layer, 11_900),
            _on_guard_ring(layer, 12_100),
        )
        for stem, layer in (
            ("metal1", (34, 0)),
            ("metal2", (36, 0)),
            ("metal3", (42, 0)),
            ("metal4", (46, 0)),
            ("metal5", (81, 0)),
            ("metaltop", (53, 0)),
        )
    },
    "comp.width.guard_ring_mk.1": (
        _on_guard_ring((22, 0), 15_900),
        _on_guard_ring((22, 0), 16_100),
    ),
    "nwell.width.mv.1": (_nwell_in_dualgate(760), _nwell_in_dualgate(960)),
}

# `contact.separation.poly2.1` (CO.7, 150 dbu, issue #11308): a one-transistor
# pair -- `Comp` crossed by a `Poly2` gate stripe, with a 220 dbu source
# contact under its `Metal1` strap 140 dbu (violate) / 150 dbu (clean, exactly
# the threshold) from the gate's near edge. Both operands are derived
# (`Contact AND Comp` against `Poly2 AND Comp`), so no generic pair reaches
# them. The 300 dbu `Nplus` overhang clears NP.5a's 230 gate overlap and
# NP.5b's 160 COMP overlap, and the contact sits >= 130 dbu inside `Comp`
# (CO.4's 70).
GF180MCU_CONTACT_FIXTURES: dict[str, tuple[_Fixture, _Fixture]] = {
    "contact.separation.poly2.1": (
        _shapes(
            ((22, 0), [0, 0, 1800, 1000]),  # Comp
            ((30, 0), [500, -300, 1000, 1300]),  # Poly2 gate
            ((32, 0), [-300, -300, 2100, 1300]),  # Nplus
            ((33, 0), [140, 390, 360, 610]),  # Contact
            ((34, 0), [50, 250, 450, 750]),  # Metal1
        ),
        _shapes(
            ((22, 0), [0, 0, 1800, 1000]),  # Comp
            ((30, 0), [500, -300, 1000, 1300]),  # Poly2 gate
            ((32, 0), [-300, -300, 2100, 1300]),  # Nplus
            ((33, 0), [130, 390, 350, 610]),  # Contact
            ((34, 0), [40, 250, 440, 750]),  # Metal1
        ),
    ),
}


def _gate(comp_width: int, poly: list[int], mv: bool) -> _Fixture:
    # One `Comp`, one `Poly2` box, and for the 5V/6V column a `Dualgate` around
    # both. No implant: unimplanted `Comp` stays clear of the tap-distance rules.
    dualgate = [((55, 0), [-800, -800, 3000, 2000])] if mv else []
    return _shapes(
        ((22, 0), [0, 0, comp_width, 1000]),  # Comp
        ((30, 0), poly),  # Poly2
        *dualgate,
    )


# Issue #12046: each pair sits one 10 dbu step either side of its threshold.
# `PL.4` shortens a gate stripe's end cap, `DF.6` moves the stripe toward the
# left `Comp` edge and `PL.5a` moves field `Poly2` toward the right one. The
# 5V/6V `Comp` is wider so its stripe clears `DF.6_MV`'s 400 dbu.
GF180MCU_GATE_FIXTURES: dict[str, tuple[_Fixture, _Fixture]] = {
    f"{stem}{infix}.1": (violate, clean)
    for mv, infix, width, left, overhang, space in (
        (False, "", 1000, 400, 240, 100),
        (True, ".mv", 1400, 600, 400, 300),
    )
    for stem, violate, clean in (
        (
            "poly2.endcap.comp",
            _gate(width, [left, -210, left + 200, 1210], mv),
            _gate(width, [left, -220, left + 200, 1220], mv),
        ),
        (
            "comp.enclosing.poly2",
            _gate(width, [overhang - 10, -300, overhang + 190, 1300], mv),
            _gate(width, [overhang, -300, overhang + 200, 1300], mv),
        ),
        (
            "poly2.separation.comp",
            _gate(width, [width + space - 10, 0, width + space + 190, 1000], mv),
            _gate(width, [width + space, 0, width + space + 200, 1000], mv),
        ),
    )
}

#: Every gf180mcu hand-authored pair, by rule id.
GF180MCU_FIXTURES: dict[str, tuple[_Fixture, _Fixture]] = (
    GF180MCU_ESD_GR_FIXTURES | GF180MCU_CONTACT_FIXTURES | GF180MCU_GATE_FIXTURES
)
