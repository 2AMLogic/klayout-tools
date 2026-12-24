"""Validity checks for a vendor PCell request, either side of its draw.

Split out of :mod:`klayout_tools.pdk_pcell` (file-size ratchet). The helpers
import ``PdkPCellError`` lazily because that module imports this one at
call time, not import time.

* :func:`check_pcell_counts` runs *before* the draw and refuses a negative
  array or finger count the vendor's draw never returns for (issue #10730).
* :func:`check_pcell_variant` runs *after* it, on the cell KLayout produced.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    from .pdk_pcell_env import VariantEnv

#: Per PCell library, the parameters its cells pass to KLayout as an array or
#: finger count. open_pdks gf180mcu's resistors (``array_x``, ``array_y``) and
#: FETs (``nf``) hand them to ``CellInstArray``, which reads a negative count
#: as a very large one, so the draw allocates memory and never returns. These
#: are the only integer parameters that library declares (open_pdks
#: ``f6eeac7``).
_COUNT_PARAMS: dict[str, tuple[str, ...]] = {
    "gf180mcu_klayoutapi": ("array_x", "array_y", "nf"),
}


def check_pcell_counts(library: str, pcell_name: str, values: dict[str, Any]) -> None:
    """Raise :class:`PdkPCellError` when the request makes a count negative.

    ``values`` holds only the parameters the request names, type-checked by
    :func:`~klayout_tools.pdk_pcell_params.resolve_pcell_params`; the vendor's
    default for each of these counts is 1. The error names every negative
    count and its value. Zero passes: the vendor's draw returns for it. A
    library with no :data:`_COUNT_PARAMS` entry is not checked.
    """
    from .pdk_pcell import PdkPCellError

    negative = [
        f"params.{name}={values[name]}"
        for name in _COUNT_PARAMS.get(library, ())
        if values.get(name, 0) < 0
    ]
    if negative:
        raise PdkPCellError(
            f"PDK PCell '{library}/{pcell_name}': {', '.join(negative)} must not "
            "be negative -- KLayout reads a negative count as a very large one, "
            "so the vendor's draw may never return (issue #10730)"
        )


def check_pcell_variant(
    layout: Any,
    variant: int,
    library: str,
    pcell_name: str,
    env: VariantEnv | None = None,
) -> None:
    """Raise :class:`PdkPCellError` unless ``variant`` names a usable cell.

    KLayout does not propagate an exception a vendor PCell raises inside
    ``produce_impl``: ``PCellDeclarationHelper.produce`` prints ``ERROR:
    ...`` to stderr and ``add_pcell_variant`` still returns -- measured on
    gf180mcuA's ``cap_mim`` with ``GF_PDK_OPTION`` unset (issue #5936) as a
    *valid* index whose cell has an empty name and no geometry. An unnamed
    cell is what makes the written GDS unreadable ("Empty cell name" on
    read-back), so an empty name is the failure signal -- not geometry
    count, which a vendor PCell may legitimately drive to zero.

    ``env`` is the PDK-variant environment variable the draw saw (issue
    #10492). When the family's PCells read one, the error names it, its
    value and where that came from -- a stale export is a likely cause.
    """
    from .pdk_pcell import PdkPCellError

    cell = layout.cell(variant) if layout.is_valid_cell_index(variant) else None
    if cell is None or not cell.name:
        raise PdkPCellError(
            f"PDK PCell '{library}/{pcell_name}' failed while producing "
            "geometry: KLayout caught the vendor PCell's exception (see the "
            "'ERROR:' line on stderr) and left the variant cell unnamed -- "
            "check the PCell's requirements, e.g. required environment "
            "variables or parameter values"
            + (f". {env.describe()}" if env is not None else "")
        )
