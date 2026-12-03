"""Pin the shared ring-geometry params of ``guard_ring``/``well_island`` (#8410).

Both generators declare these nine params through one helper
(``gen_pcells/_ring_frame_params.py``) with two wording knobs. The
``klt gen --list`` JSON contract covers each param's name, position, type,
default and description, so this test pins all of them against the strings
each generator emitted before the dedupe. A swapped knob or a reordered
declaration fails here. ``tests/test_gen.py`` is at its file-size ceiling,
so the test lives in this module.
"""

from __future__ import annotations

import pytest

from klayout_tools.gen import list_generators

_CONTACTS_UNIFORM = (
    "Tap contacts evenly spaced along each ring side -- applied uniformly to "
    "all four sides unless overridden per-axis by "
    "contacts_per_side_ns/contacts_per_side_ew"
)
_CONTACTS_NS = (
    "Tap contacts on the N/S (top/bottom) sides, spaced along inner_width_um "
    "-- 0 (default) inherits contacts_per_side"
)
_CONTACTS_EW = (
    "Tap contacts on the E/W (left/right) sides, spaced along inner_height_um "
    "-- 0 (default) inherits contacts_per_side"
)
_GAP_TAIL = "on this side: '' (default, closed ring), 'N', 'S', 'E' or 'W'"


def _expected(inner_area_adj: str, ring_noun: str) -> list[dict[str, object]]:
    rows = [
        (
            "inner_width_um",
            "double",
            3.0,
            f"Width of the {inner_area_adj} inner area (um)",
        ),
        (
            "inner_height_um",
            "double",
            3.0,
            f"Height of the {inner_area_adj} inner area (um)",
        ),
        ("ring_width_um", "double", 0.42, "Tap ring thickness (um)"),
        ("contacts_per_side", "int", 4, _CONTACTS_UNIFORM),
        ("contacts_per_side_ns", "int", 0, _CONTACTS_NS),
        ("contacts_per_side_ew", "int", 0, _CONTACTS_EW),
        (
            "ring_gap_side",
            "string",
            "",
            f"Cut one routing opening through the {ring_noun} {_GAP_TAIL}",
        ),
        (
            "ring_gap_um",
            "double",
            0.0,
            "Length of the ring opening along its side (um), when ring_gap_side is set",
        ),
        (
            "ring_gap_offset_um",
            "double",
            0.0,
            "Shift of the ring opening from its side's midpoint (um): "
            "+x on 'N'/'S', +y on 'E'/'W'",
        ),
    ]
    return [
        {"name": n, "type": t, "default": d, "description": desc}
        for n, t, d, desc in rows
    ]


@pytest.mark.parametrize(
    ("generator", "inner_area_adj", "ring_noun"),
    [("guard_ring", "protected", "ring"), ("well_island", "enclosed", "tap ring")],
)
def test_ring_frame_params_pinned(
    generator: str, inner_area_adj: str, ring_noun: str
) -> None:
    report = list_generators()
    (entry,) = [g for g in report["generators"] if g["name"] == generator]
    # The nine shared params lead each generator's public param list.
    assert entry["params"][:9] == _expected(inner_area_adj, ring_noun)
