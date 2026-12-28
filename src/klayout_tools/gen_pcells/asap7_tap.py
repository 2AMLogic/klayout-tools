"""``asap7_tap`` substrate/well tap PCell for ``klt gen`` (issue #4841).

Geometry comes from :func:`klayout_tools.gen_asap7_tap.tap_layout`, shared
with the describe/validate callbacks; the box-producing PCell scaffolding is
:func:`.asap7_finfet._build_asap7_box_pcell` (issue #8146).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import klayout.db as kdb

from .asap7_finfet import _build_asap7_box_pcell


def _build_asap7_tap_pcell() -> dict[str, type[kdb.PCellDeclarationHelper]]:
    """Build the ``asap7_tap`` PCell (lazy ``klayout.db`` import)."""
    from klayout_tools.gen_asap7_tap import tap_layout

    def declare_params(pcell: Any) -> None:
        pcell.param(
            "device",
            pcell.TypeString,
            "'ptap' (default, p+ in substrate) or 'ntap' (n+ in n-well)",
            default="ptap",
        )
        pcell.param("nfin", pcell.TypeInt, "Tap height in fins (2..16)", default=2)
        pcell.param("ncol", pcell.TypeInt, "S/D contact columns (1..16)", default=1)
        pcell.param(
            "ring",
            pcell.TypeBoolean,
            "Draw a rectangular tap ring (needs ncol >= 2)",
            default=False,
        )
        pcell.param(
            "inner_nfin",
            pcell.TypeInt,
            "Ring only: fins of hole between the top and bottom bars",
            default=2,
        )

    return _build_asap7_box_pcell(
        "asap7_tap",
        doc="ASAP7 substrate (ptap) or n-well (ntap) tap, optionally a ring.",
        declare_params=declare_params,
        display_text=lambda pcell: (
            f"asap7_tap({pcell.device},{pcell.nfin}x{pcell.ncol}"
            f"{',ring' if pcell.ring else ''})"
        ),
        layout_info=lambda pcell: tap_layout(
            pcell.device, pcell.nfin, pcell.ncol, bool(pcell.ring), pcell.inner_nfin
        ),
    )


def _build_asap7_pcells() -> dict[str, type[kdb.PCellDeclarationHelper]]:
    """Build every ASAP7 PCell (finfet + tap) for `gen.py`'s single hook."""
    from .asap7_finfet import _build_asap7_finfet_pcell

    return {**_build_asap7_finfet_pcell(), **_build_asap7_tap_pcell()}
