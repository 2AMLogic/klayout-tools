"""klt-owned substitute for gf180mcu's 10 V asymmetric FET PCells (issue #8839).

The PDK's ``nfet_10v0_asym`` / ``pfet_10v0_asym`` PCells
(``klayout_api_cells/draw_fet.py``) draw the centre drain COMP exactly one
contact wide, so every drain contact fails CO.4 (COMP overlap of contact,
0.07 um): 16 markers at W = 4 um, 212 at W = 50 um. The fix is filed upstream
as fossi-foundation/globalfoundries-pdk-libs-gf180mcu_fd_pr#59 -- a post-draw
step, ``_widen_ldmos_drain``, that moves every vertex either side of the drain
centre line (the cell's x = 0) out by ``cmp2cont`` (0.07 um), so the drain
COMP becomes ``cont_size + 2 * cmp2cont`` (0.36 um) and nothing that does not
cross x = 0 changes. An operator ruling (2026-12-03) lets klt ship that step
locally until the upstream PR reaches a PDK release: this is the one
sanctioned exception to ``docs/ARCHITECTURE.md``'s "wrap the proven engine"
rule, and it is built to retire itself.

Two entry points, both drawing with the resolved PDK's own routine first:

* :func:`draw_nfet_10v0_asym` / :func:`draw_pfet_10v0_asym` -- the PDK's own
  signatures and return values, so a generator that imports
  ``klayout_api_cells.draw_fet`` switches with a one-line import change.
* ``klt gen --pdk-pcell gf180mcu_klayoutapi/{n,p}fet_10v0_asym`` -- the CLI
  path in :mod:`klayout_tools.pdk_pcell`, whose report names the source.

:func:`fix_ldmos_drain` is the whole decision. It measures the drain COMP
under the centre drain contacts in the layout's database units and applies
the fd_pr#59 step only when the drain and contact both have the stock 0.22 um width.
A PDK that already ships the fix goes through as stock, untouched -- so the
substitute stops being used the day fd_pr#59 lands in an install, with no klt
change and no version string. Pure library: nothing here prints; which source
was used is logged through :data:`logger` at INFO.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ._pdk_pcell_registration import import_vendor_module

if TYPE_CHECKING:  # pragma: no cover - typing only
    import klayout.db as kdb

#: Which source drew a cell -- see :class:`DrainFix`.
SOURCE_STOCK = "stock"
SOURCE_SUBSTITUTE = "klt-substitute"

#: The klt PDK family and the vendor ``pya.Library`` both devices live in.
PDK_FAMILY = "gf180mcu"
LIBRARY = "gf180mcu_klayoutapi"

#: The two vendor PCells, by the names a ``--pdk-pcell`` request uses.
NFET = "nfet_10v0_asym"
PFET = "pfet_10v0_asym"

#: Each PCell mapped to the vendor draw routine in :data:`DRAW_MODULE` that
#: draws it.
DRAWS = {
    NFET: "draw_" + NFET,
    PFET: "draw_" + PFET,
}
CELLS = tuple(DRAWS)

#: The vendor submodule (inside the package that registered :data:`LIBRARY`)
#: holding both draw routines.
DRAW_MODULE = "draw_fet"

#: The upstream fix :func:`widen_ldmos_drain` transcribes.
UPSTREAM_PR = "fossi-foundation/globalfoundries-pdk-libs-gf180mcu_fd_pr#59"
UPSTREAM_URL = (
    "https://github.com/fossi-foundation/"
    "globalfoundries-pdk-libs-gf180mcu_fd_pr/pull/59"
)

#: gf180mcu COMP and CON, the two layers the drain measurement reads.
_COMP = (22, 0)
_CONTACT = (33, 0)

#: The stock drain and its contact are both one CO.1 cut wide.
_STOCK_WIDTH_UM = 0.22

#: CO.4, COMP overlap of contact -- the vendor's ``cmp2cont``, and the fd_pr#59
#: shift either side of the drain centre line.
COMP_OVER_CONTACT_UM = 0.07

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DrainFix:
    """What :func:`fix_ldmos_drain` found in one drawn device, and what it did.

    The attribute names are the post-draw contract ``klt gen --pdk-pcell``
    folds into its report (:mod:`klayout_tools.pdk_pcell_variant`):
    ``source`` is :data:`SOURCE_STOCK` or :data:`SOURCE_SUBSTITUTE`;
    ``details`` is the JSON-safe record; ``summary`` is the one sentence that
    goes into ``drc_hints.notes`` and the text report; ``warning`` is set only
    when klt passed stock geometry through that it could not verify.
    """

    source: str
    details: dict[str, Any]
    summary: str
    warning: str | None = None


def drain_comp_width(cell: kdb.Cell) -> tuple[int | None, int | None]:
    """``(drain_comp_width, drain_contact_width)`` in database units.

    The vendor draws the centre drain on the cell's x = 0 with one column of
    contacts over it, so a contact whose centre x is 0 sits on the drain --
    or, when a guard-ring row has an odd count, on the guard ring straddling
    the same line. The drain is the **narrowest** COMP under any of them: the
    stock strip is one contact wide, the guard ring orders of magnitude wider.

    ``(None, None)`` when the cell has no COMP, no CON, or no x-centred
    contact over COMP -- a geometry klt does not recognise, and must not touch.
    """
    import klayout.db as kdb

    layout = cell.layout()
    comp = layout.find_layer(*_COMP)
    contact = layout.find_layer(*_CONTACT)
    if comp is None or contact is None:
        return None, None

    comp_shapes = kdb.Region(cell.shapes(comp))
    width: int | None = None
    contact_width: int | None = None
    for shape in cell.shapes(contact).each():
        box = shape.bbox()
        if box.center().x != 0:
            continue
        enclosing = comp_shapes.interacting(kdb.Region(box))
        if enclosing.is_empty():
            continue
        enclosing_width = enclosing.bbox().width()
        if width is None or enclosing_width < width:
            width = enclosing_width
            contact_width = box.width()
    return width, contact_width


def _shifted_polygon(polygon: Any, shift: Callable[[int], int]) -> Any:
    """``polygon`` with every hull and hole vertex's x passed through ``shift``."""
    import klayout.db as kdb

    def moved(points: Any) -> list[Any]:
        return [kdb.Point(shift(point.x), point.y) for point in points]

    out = kdb.Polygon(moved(polygon.each_point_hull()))
    for hole in range(polygon.holes()):
        out.insert_hole(moved(polygon.each_point_hole(hole)))
    return out


def widen_ldmos_drain(cell: kdb.Cell, contact_layer: int, dx: int) -> None:
    """fd_pr#59's ``_widen_ldmos_drain``, transcribed (integer database units).

    Widen the centre drain by ``2 * dx``: every vertex left of x = 0 moves by
    ``-dx`` and every vertex right of it by ``+dx``, and each contact on
    ``contact_layer`` -- moved, never resized -- follows the sign of its
    centre. Every distance that does not cross x = 0 is unchanged: drift
    length, poly-to-drain, MVSD/MVPSD and implant overlaps, source and
    guard-ring spacing. Every width that crosses x = 0 grows by ``2 * dx``,
    so the drain COMP becomes ``cont_size + 2 * cmp2cont``.

    Acts on ``cell``'s own shapes only, in its local coordinates: nothing
    else in the caller's layout, and no installed vendor library, changes.
    Shapes keep their order on a layer; boxes and paths come back as
    polygons, as in the upstream step. Shapes that are neither (edges, edge
    pairs, points...) are carried across unmoved.
    """
    import klayout.db as kdb

    def shift(x: int) -> int:
        return x + dx if x > 0 else (x - dx if x < 0 else x)

    for layer in cell.layout().layer_indexes():
        shapes = cell.shapes(layer)
        if shapes.is_empty():
            continue
        # ``shapes.each()`` yields borrowed ``Shape`` handles into ``shapes``:
        # ``clear()`` invalidates them, and re-inserting one crashes KLayout
        # (SIGSEGV). Copy what is kept into an independent container first,
        # as fd_pr#59 does.
        kept = kdb.Shapes()
        moved: list[Any] = []
        for shape in shapes.each():
            if shape.is_text():
                text = shape.text
                moved.append(text.moved(shift(text.x) - text.x, 0))
            elif shape.is_box() or shape.is_polygon() or shape.is_path():
                polygon = shape.polygon
                if layer == contact_layer:
                    centre = polygon.bbox().center().x
                    moved.append(polygon.moved(shift(centre) - centre, 0))
                else:
                    moved.append(_shifted_polygon(polygon, shift))
            else:
                kept.insert(shape)
        shapes.clear()
        shapes.insert(kept)
        for shape in moved:
            shapes.insert(shape)


def fix_ldmos_drain(cell: kdb.Cell) -> DrainFix:
    """Apply the fd_pr#59 widening to ``cell`` iff its drain COMP is stock.

    Measures first (:func:`drain_comp_width`). A drain that already provides
    the required enclosure -- contact width plus ``2 * cmp2cont``, 0.36 um in
    fd_pr#59 -- goes through untouched as :data:`SOURCE_STOCK`, which is how
    the substitute falls through once the resolved PDK ships the fix. A cell
    with no recognisable drain also goes through untouched, with a
    :class:`DrainFix` ``warning``, since klt must never widen what it cannot
    measure. Only the one-contact-wide stock drain is widened.
    """
    layout = cell.layout()
    dbu = layout.dbu
    shift = round(COMP_OVER_CONTACT_UM / dbu)
    details: dict[str, Any] = {
        "summary": "",
        "drain_comp_width_um": None,
        "required_drain_comp_width_um": None,
        "contact_width_um": None,
        "shift_um": shift * dbu,
        "upstream": UPSTREAM_PR,
        "upstream_url": UPSTREAM_URL,
    }

    width, contact_width = drain_comp_width(cell)
    if width is None or contact_width is None:
        summary = (
            f"stock PDK PCell {cell.name}: klt found no centre drain COMP under "
            f"an x-centred contact on COMP {_COMP[0]}/{_COMP[1]} and CON "
            f"{_CONTACT[0]}/{_CONTACT[1]}, so it could not apply the fd_pr#59 "
            "CO.4 fix and left the vendor geometry untouched"
        )
        return DrainFix(
            source=SOURCE_STOCK,
            details={**details, "summary": summary},
            summary=summary,
            warning=(
                f"klt could not find the centre drain COMP in '{cell.name}', so "
                "it could not apply the fd_pr#59 CO.4 fix "
                f"({UPSTREAM_URL}); check this cell against CO.4 before use"
            ),
        )

    required = contact_width + 2 * shift
    details.update(
        drain_comp_width_um=width * dbu,
        required_drain_comp_width_um=required * dbu,
        contact_width_um=contact_width * dbu,
    )
    if width >= required:
        summary = (
            f"stock PDK PCell {cell.name}: its {width * dbu:g} um drain COMP "
            f"already provides the {required * dbu:g} um CO.4 needs, so the "
            "fd_pr#59 substitute was not applied"
        )
        return DrainFix(
            source=SOURCE_STOCK,
            details={**details, "summary": summary},
            summary=summary,
        )

    if not width == contact_width == round(_STOCK_WIDTH_UM / dbu):
        summary = (
            f"stock PDK PCell {cell.name}: unexpected drain COMP "
            f"({width * dbu:g} um) or contact width ({contact_width * dbu:g} um). "
            f"The fd_pr#59 correction requires both to be {_STOCK_WIDTH_UM:g} um. "
            "klt kept the vendor geometry. Check CO.4 before use."
        )
        return DrainFix(
            source=SOURCE_STOCK,
            details={**details, "summary": summary},
            summary=summary,
            warning=summary,
        )

    widen_ldmos_drain(cell, layout.find_layer(*_CONTACT), shift)
    summary = (
        f"klt substitute for {cell.name}: the stock PCell's {width * dbu:g} um "
        f"drain COMP is narrower than the {required * dbu:g} um CO.4 needs, so "
        "klt applied fd_pr#59's widening after the vendor drew it "
        f"({UPSTREAM_URL})"
    )
    return DrainFix(
        source=SOURCE_SUBSTITUTE,
        details={**details, "summary": summary},
        summary=summary,
    )


def draw_nfet_10v0_asym(
    layout: kdb.Layout,
    l: float,  # noqa: E741 - the PDK's own parameter name
    w: float,
    *,
    variant: str | None = None,
    root: str | None = None,
) -> kdb.Cell:
    """The PDK's own ``draw_nfet_10v0_asym(layout, l, w)``, then
    :func:`fix_ldmos_drain` on the cell it returns.

    ``variant`` / ``root`` pick the gf180mcu install exactly as for
    ``klt gen --pdk-pcell`` (default: the resolved one). Raises
    :class:`~klayout_tools.pdk_pcell.PdkPCellError` when none resolves or its
    vendor library cannot be imported here.
    """
    cell = _vendor_draw(DRAWS[NFET], variant, root)(layout, l, w)
    return _fixed(cell)


def draw_pfet_10v0_asym(
    layout: kdb.Layout,
    l: float,  # noqa: E741 - the PDK's own parameter name
    w: float,
    dgr_en: bool,
    *,
    variant: str | None = None,
    root: str | None = None,
) -> kdb.Cell:
    """The PDK's own ``draw_pfet_10v0_asym(layout, l, w, dgr_en)``, then
    :func:`fix_ldmos_drain` -- see :func:`draw_nfet_10v0_asym`.

    ``dgr_en`` is the PCell declaration's ``double_gr`` (double guard ring).
    """
    cell = _vendor_draw(DRAWS[PFET], variant, root)(layout, l, w, dgr_en)
    return _fixed(cell)


def _fixed(cell: kdb.Cell) -> kdb.Cell:
    """Run :func:`fix_ldmos_drain` on a freshly drawn vendor cell and log it."""
    fix = fix_ldmos_drain(cell)
    logger.info("%s", fix.summary)
    if fix.warning:
        logger.warning("%s", fix.warning)
    return cell


def _vendor_draw(routine: str, variant: str | None, root: str | None) -> Any:
    """Return ``routine`` from the resolved gf180mcu install's own vendor module.

    The install is the first one in klt's search order whose
    :data:`LIBRARY` loads (:func:`_gf180mcu_installs`), resolved exactly as
    ``klt gen --pdk-pcell`` resolves it (``klayout_tools.pdk_pcell._resolve_library``).
    An install that cannot be loaded is therefore reported the same way -- as
    a clean :class:`~klayout_tools.pdk_pcell.PdkPCellError` naming the missing
    module, never a traceback. :mod:`klayout_tools.pdk_pcell` is imported
    lazily because it reaches this module through
    :mod:`klayout_tools.pdk_pcell_variant`.
    """
    from .pdk_pcell import PdkPCellError, _resolve_library

    failures: list[str] = []
    for pdk_info in _gf180mcu_installs(variant, root):
        try:
            entry = _resolve_library(pdk_info, LIBRARY)
        except PdkPCellError as exc:
            failures.append(f"{pdk_info['variant']}: {exc}")
            logger.info(
                "gf180mcu install %s does not load '%s', trying the next one: %s",
                pdk_info["variant"],
                LIBRARY,
                exc,
            )
            continue
        try:
            module = import_vendor_module(
                f"{entry['package']}.{DRAW_MODULE}", Path(entry["package_dir"])
            )
        except ImportError as exc:  # - reported as an application error
            raise PdkPCellError(
                f"PDK PCell package '{entry['package']}' has no importable "
                f"'{DRAW_MODULE}' module: {exc}"
            ) from exc
        draw = getattr(module, routine, None)
        if draw is None:
            raise PdkPCellError(
                f"PDK PCell module '{module.__name__}' does not define {routine}()"
            )
        return draw
    raise PdkPCellError(
        f"no gf180mcu install ships a loadable '{LIBRARY}' PCell library: "
        + "; ".join(failures)
    )


def _gf180mcu_installs(variant: str | None, root: str | None) -> list[dict[str, Any]]:
    """Resolved gf180mcu installs to try, in klt's search order.

    A pinned ``variant`` (or ``$PDK``) names the only one. Otherwise every
    variant of the family, lowest name first, as
    :func:`klayout_tools.pdk.find_pdk_for_deck` orders them -- the caller
    then takes the first whose PCell library loads, which need not be the
    lowest: an install may ship only a package klt cannot import here, while
    a sibling variant ships the plain-``pya`` one these devices live in.

    Raises :class:`~klayout_tools.pdk_pcell.PdkPCellError` with klt's own
    not-found message when nothing resolves, exactly as the CLI reports it.
    """
    from .pdk import (
        PdkNotFoundError,
        find_pdk,
        find_pdk_for_deck,
        list_pdks,
        pdk_variant_family,
    )
    from .pdk_pcell import PdkPCellError

    pinned = variant if variant is not None else os.environ.get("PDK")
    try:
        if pinned is not None:
            names = [pinned]
        else:
            names = sorted(
                {
                    entry["name"]
                    for install in list_pdks(root)["installs"]
                    for entry in install["variants"]
                    if pdk_variant_family(entry["name"]) == PDK_FAMILY
                }
            )
            if not names:
                # No variant of the family anywhere: the deck resolver's own
                # not-found message is the right one, and it raises it.
                find_pdk_for_deck(PDK_FAMILY, variant=variant, root=root)
        return [find_pdk(variant=name, root=root) for name in names]
    except PdkNotFoundError as exc:
        raise PdkPCellError(str(exc)) from exc
