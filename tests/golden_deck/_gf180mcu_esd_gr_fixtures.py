"""Hand-authored golden pairs for gf180mcu's derived-region rules from issue
#11142: `ESD.3a`, `GR.4`, `GR.6` and `NW.1a_MV`.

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
