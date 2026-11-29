"""``asap7_finfet`` reference generator PCell for ``klt gen`` (issue #2762).

Geometry comes from :func:`klayout_tools.gen_asap7.finfet_layout`, shared with
the describe/validate callbacks. :func:`_build_asap7_box_pcell` is the box-
producing PCell scaffolding both ASAP7 PCells (``asap7_finfet`` and the
sibling ``asap7_tap``, issue #8146) are built from.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import klayout.db as kdb


def _build_asap7_box_pcell(
    generator_name: str,
    *,
    doc: str,
    declare_params: Callable[[Any], None],
    display_text: Callable[[Any], str],
    layout_info: Callable[[Any], dict[str, Any]],
) -> dict[str, type[kdb.PCellDeclarationHelper]]:
    """Build one ASAP7 integer-dbu box PCell (lazy ``klayout.db`` import).

    ``declare_params(pcell)`` declares the ``klt gen`` request params on the
    PCell, ``display_text(pcell)`` formats them for the variant's cell name,
    and ``layout_info(pcell)`` returns the generator's ``{"boxes": {role:
    [Box, ...]}}`` mapping in :data:`ASAP7_DBU_UM` integer dbu, which is
    inserted on :data:`ASAP7_LAYERS` rescaled to the producing layout's dbu.
    """
    import klayout.db as kdb

    from klayout_tools.gen_asap7 import ASAP7_DBU_UM, ASAP7_LAYERS

    # PCellDeclarationHelper exposes its declared params and Type* constants
    # dynamically, which the type checker cannot see; type the base as Any.
    pcell_base: Any = kdb.PCellDeclarationHelper

    class _Asap7BoxPCell(pcell_base):
        __doc__ = doc

        def __init__(self) -> None:
            super().__init__()
            declare_params(self)

        def display_text_impl(self) -> str:
            return display_text(self)

        def produce_impl(self) -> None:
            info = layout_info(self)
            # The PCell is produced in the library layout (dbu 0.001), not the
            # 0.00025 output layout, so convert the integer-dbu geometry to
            # this layout's dbu; KLayout rescales on instantiation.
            scale = ASAP7_DBU_UM / self.layout.dbu
            for role, boxes in info["boxes"].items():
                li = self.layout.layer(kdb.LayerInfo(*ASAP7_LAYERS[role]))
                for b in boxes:
                    self.cell.shapes(li).insert(
                        kdb.Box(*(int(round(v * scale)) for v in b))
                    )

    return {generator_name: _Asap7BoxPCell}


def _build_asap7_finfet_pcell() -> dict[str, type[kdb.PCellDeclarationHelper]]:
    """Build the ``asap7_finfet`` PCell (lazy ``klayout.db`` import, like the
    sibling ``_build_<family>_pcell`` factories)."""
    from klayout_tools.gen_asap7 import finfet_layout

    def declare_params(pcell: Any) -> None:
        pcell.param(
            "device",
            pcell.TypeString,
            "'nfet' (default) or 'pfet'",
            default="nfet",
        )
        pcell.param("nfin", pcell.TypeInt, "Fins per gate finger (1..16)", default=2)
        pcell.param(
            "nf",
            pcell.TypeInt,
            "Gate fingers (1..16); extracted nfin is nfin * nf",
            default=1,
        )
        pcell.param(
            "vt",
            pcell.TypeString,
            "Threshold flavour: 'rvt' (default), 'lvt' or 'slvt'",
            default="rvt",
        )

    return _build_asap7_box_pcell(
        "asap7_finfet",
        doc="Multi-fin, multi-finger ASAP7 nFET/pFET on the fin and gate grids.",
        declare_params=declare_params,
        display_text=lambda pcell: (
            f"asap7_finfet({pcell.device},{pcell.nfin}x{pcell.nf},{pcell.vt})"
        ),
        layout_info=lambda pcell: finfet_layout(
            pcell.device, pcell.nfin, pcell.nf, pcell.vt
        ),
    )
