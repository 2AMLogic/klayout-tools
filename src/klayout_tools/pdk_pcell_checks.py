"""Validity checks for a vendor PCell request, either side of its draw.

Split out of :mod:`klayout_tools.pdk_pcell` (file-size ratchet). The helpers
import ``PdkPCellError`` lazily because that module imports this one at
call time, not import time.

* :func:`check_pcell_counts` runs *before* the draw and refuses a negative
  array or finger count the vendor's draw never returns for (issue #10730).
* :func:`check_pcell_length` runs *before* the draw and refuses a non-positive
  gate length on a guard-ring FET the vendor's draw never returns for (issue
  #10768).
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


#: Per PCell library, the FET cells whose guard-ring draw is checked for a
#: non-positive ``l``. open_pdks gf180mcu's ``nfet`` and ``pfet`` raise ``l``
#: to the cell's minimum only when ``volt`` names one of its choices; with
#: ``volt`` unset a non-positive ``l`` reaches the draw as given, where the
#: guard ring's horizontal contact count comes out negative once ``l`` is
#: negative enough for the other parameters -- measured on open_pdks
#: ``f6eeac7``, ``nf`` = 1 hangs from ``l`` = -1.8 um down and ``nf`` = 5
#: already at -1 um, while ``l`` = 0 draws. KLayout reads a negative
#: ``CellInstArray`` count as 2^64 - 1, and the draw never returns: full CPU,
#: no file, no output. The limit moves with ``nf``, ``ld`` and ``deepnwell``,
#: so klt refuses every ``l`` <= 0 in that configuration -- none of them is a
#: device. This is klt's knowledge about this vendor code, not a rule of the
#: PDK.
_GUARD_RING_LENGTH_CELLS: dict[str, tuple[str, ...]] = {
    "gf180mcu_klayoutapi": ("nfet", "pfet"),
}


def check_pcell_length(
    library: str,
    pcell_name: str,
    declaration: Any,
    values: dict[str, Any],
) -> None:
    """Refuse a non-positive gate length on a guard-ring FET with ``volt`` unset.

    ``values`` holds the parameters the request names, type-checked by
    :func:`~klayout_tools.pdk_pcell_params.resolve_pcell_params`. Every other
    parameter reaches the vendor at the default ``declaration`` lists, so that
    default is what this check reads for it.

    Raises :class:`PdkPCellError` when a cell in :data:`_GUARD_RING_LENGTH_CELLS`
    is requested with ``bulk`` ``"Guard Ring"``, ``volt`` unset and ``l`` <= 0,
    naming ``l`` and its value. Any other request passes: with ``volt`` set the
    vendor raises ``l`` to its minimum before drawing; with another ``bulk``
    the vendor draws no guard ring. A cell with no entry is not checked, nor
    is a request whose ``l`` has no numeric value.
    """
    from .pdk_pcell import PdkPCellError

    if pcell_name not in _GUARD_RING_LENGTH_CELLS.get(library, ()):
        return
    defaults = {param.name: param.default for param in declaration.get_parameters()}
    used = {
        name: values.get(name, defaults.get(name)) for name in ("l", "bulk", "volt")
    }
    length = used["l"]
    if not isinstance(length, (int, float)) or length > 0:
        return
    if used["bulk"] == "Guard Ring" and used["volt"] is None:
        raise PdkPCellError(
            f"PDK PCell '{library}/{pcell_name}': params.l={length:g} um must be "
            "positive with bulk 'Guard Ring' and volt unset -- the vendor raises "
            "l to its minimum only when volt is set, and without that a "
            "non-positive l can turn its guard-ring contact count negative, "
            "which KLayout reads as a very large one, so the draw never "
            "returns (issue #10768). Pass a positive l, or set volt"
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
