"""Pin the shared ring-geometry params of the ring-bearing generators.

``guard_ring`` and ``well_island`` both declare nine ring-geometry params
through one helper (``gen_pcells/_ring_frame_params.py``, issue #8410) with
two wording knobs. The three ``ring_gap_*`` rows of that helper come from
``declare_ring_gap_params``, which four composite generators also call
directly (issue #8885). The ``klt gen --list`` JSON contract covers each
param's name, position, type, default and description, so these tests pin all
of them against the strings each generator emitted before the dedupes. A
swapped knob or a reordered declaration fails here. ``tests/test_gen.py`` is
at its file-size ceiling, so the tests live in this module.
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


def _gap_rows(ring_noun: str, opening_noun: str) -> list[dict[str, object]]:
    """The three ``ring_gap_*`` rows: the opening is cut through the
    ``ring_noun`` and called the ``opening_noun`` in its length/offset rows."""
    return [
        {
            "name": "ring_gap_side",
            "type": "string",
            "default": "",
            "description": f"Cut one routing opening through the {ring_noun} "
            f"{_GAP_TAIL}",
        },
        {
            "name": "ring_gap_um",
            "type": "double",
            "default": 0.0,
            "description": f"Length of the {opening_noun} along its side (um), when "
            "ring_gap_side is set",
        },
        {
            "name": "ring_gap_offset_um",
            "type": "double",
            "default": 0.0,
            "description": f"Shift of the {opening_noun} from its side's "
            "midpoint (um): +x on 'N'/'S', +y on 'E'/'W'",
        },
    ]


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
    ]
    return [
        {"name": n, "type": t, "default": d, "description": desc}
        for n, t, d, desc in rows
    ] + _gap_rows(ring_noun, "ring opening")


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


@pytest.mark.parametrize(
    ("generator", "ring_noun", "opening_noun", "before", "after"),
    [
        ("guard_ring", "ring", "ring opening", "contacts_per_side_ew", "add_well"),
        ("well_island", "tap ring", "ring opening", "contacts_per_side_ew", "net"),
        (
            "mos_array",
            "guard ring",
            "guard-ring opening",
            "add_guard_ring",
            "ring_padding_um",
        ),
        (
            "diff_pair",
            "guard ring",
            "guard-ring opening",
            "add_guard_ring",
            "ring_padding_um",
        ),
        (
            "bjt_array",
            "collector ring",
            "collector-ring opening",
            "add_collector_ring",
            None,
        ),
        (
            "esd_device",
            "tap ring",
            "tap-ring opening",
            "add_guard_ring",
            "ring_padding_um",
        ),
    ],
)
def test_ring_gap_params_pinned(
    generator: str,
    ring_noun: str,
    opening_noun: str,
    before: str,
    after: str | None,
) -> None:
    report = list_generators()
    (entry,) = [g for g in report["generators"] if g["name"] == generator]
    params = entry["params"]
    names = [p["name"] for p in params]
    (start,) = [i for i, name in enumerate(names) if name == "ring_gap_side"]
    # The three rows directly follow ``before``; ``after`` is the one public
    # param that follows them, or None when they end the list (bjt_array).
    assert names[start - 1] == before
    assert params[start : start + 3] == _gap_rows(ring_noun, opening_noun)
    assert names[start + 3 : start + 4] == ([after] if after is not None else [])
