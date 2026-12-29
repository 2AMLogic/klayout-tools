"""Vendor PCell variant production: instantiate, validate, post-draw correct.

``produce_pdk_pcell`` moved here from :mod:`klayout_tools.pdk_pcell`
(file-size ratchet, as :mod:`klayout_tools.pdk_pcell_checks` was before it)
when issue #8839 added the second half. A vendor PCell whose stock geometry
is known-broken upstream can carry a klt-owned **post-draw correction**: a
callable registered under ``(library, cell)`` in :data:`_POST_DRAWS` that
takes the freshly produced variant cell and returns a :class:`PostDraw`
saying what -- if anything -- it changed. ``generate_pdk_pcell`` folds that
into its report with :func:`with_post_draw`, so the stream's provenance names
the klt substitute and the upstream fix it mirrors.

This is the one sanctioned exception to ``docs/ARCHITECTURE.md``'s "wrap the
proven engine" rule (operator ruling 2026-12-03, issue #8839): the vendor
still draws, klt only corrects afterwards, only while the resolved PDK lacks
the upstream fix, and it says so in the report.

This module imports from :mod:`klayout_tools.pdk_pcell` at call time, not
import time, because that module imports this one -- the same shape
:mod:`klayout_tools.pdk_pcell_checks` has.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from . import gf180mcu_ldmos
from ._pdk_pcell_registration import vendor_stdout_to_stderr
from .pdk_output_dbu import resolve_output_dbu
from .pdk_pcell_checks import check_pcell_counts, check_pcell_length, check_pcell_size
from .pdk_pcell_env import VariantEnv, add_variant, variant_env
from .pdk_pcell_params import resolve_pcell_params

if TYPE_CHECKING:  # pragma: no cover - typing only
    import klayout.db as kdb

#: Fallback database unit (um) when the PDK has no required stream dbu
#: and no readable tech-LEF ``DATABASE MICRONS`` declaration.
_FALLBACK_DBU_UM = 0.001


class PostDraw(Protocol):
    """What a post-draw correction returns -- the contract :func:`apply_post_draw`
    folds into a report.

    Structural on purpose: a correction's own result type
    (:class:`klayout_tools.gf180mcu_ldmos.DrainFix`) satisfies it without
    importing this module, which already imports that one for the registry.
    """

    source: str
    details: dict[str, Any] | None
    summary: str
    warning: str | None


#: klt-owned post-draw corrections, keyed by the ``(library, cell)`` a
#: ``--pdk-pcell`` request names -- only ever a vendor PCell whose stock
#: geometry is known-broken upstream and whose fix is filed there (issue
#: #8839). Each takes the produced variant cell in its local coordinates.
_POST_DRAWS: dict[tuple[str, str], Any] = {
    (gf180mcu_ldmos.LIBRARY, cell): gf180mcu_ldmos.fix_ldmos_drain
    for cell in gf180mcu_ldmos.CELLS
}


def apply_post_draw(
    layout: kdb.Layout, variant: int, library: str, pcell_name: str
) -> PostDraw | None:
    """Run the correction registered for ``library/pcell_name`` on the variant
    cell; ``None`` when that cell has none (every ordinary vendor PCell)."""
    correction = _POST_DRAWS.get((library, pcell_name))
    if correction is None:
        return None
    from .pdk_pcell import PdkPCellError

    try:
        return correction(layout.cell(variant))
    except Exception as exc:  # - klt's own correction, never a traceback
        raise PdkPCellError(
            f"klt post-draw correction for '{library}/{pcell_name}' failed: "
            f"{type(exc).__name__}: {exc}"
        ) from exc


def with_post_draw(
    report: dict[str, Any],
    post_draw: PostDraw | None,
    env: VariantEnv | None = None,
) -> dict[str, Any]:
    """Fold a post-draw outcome into a ``klt gen --pdk-pcell`` report.

    ``pdk_pcell`` gains ``source`` and ``substitute`` (the correction's
    ``details``), its ``summary`` is appended to ``drc_hints.notes``, and a
    ``warning`` to ``warnings`` -- all additive, and nothing at all when
    ``post_draw`` is ``None``. Returns the same dict.

    ``env`` is the PDK-variant variable the draw saw (issue #10492): a
    caller's value that disagrees with the resolved variant joins ``warnings``.
    """
    if env is not None and env.warning:
        report["warnings"].append(env.warning)
    if post_draw is None:
        return report
    report["pdk_pcell"].update(source=post_draw.source, substitute=post_draw.details)
    report["drc_hints"]["notes"].append(post_draw.summary)
    if post_draw.warning:
        report["warnings"].append(post_draw.warning)
    return report


@vendor_stdout_to_stderr()
def produce_pdk_pcell(
    entry: dict[str, Any],
    pcell_name: str,
    cell_name: str,
    raw_params: dict[str, Any],
    pdk_info: dict[str, Any],
) -> tuple[kdb.Layout, kdb.Cell, PostDraw | None, VariantEnv | None]:
    """Instantiate ``entry``'s ``pcell_name`` into a fresh layout, validate
    the variant, then run any registered post-draw correction on it.

    The request's parameters are type-checked against the vendor declaration.
    A size or a negative count klt knows the vendor's draw never returns for
    is then refused (issue #10532,
    :func:`~klayout_tools.pdk_pcell_checks.check_pcell_size`; issue #10730,
    :func:`~klayout_tools.pdk_pcell_checks.check_pcell_counts`) -- all before
    the draw starts, so none of them can stall or mislead.

    A gate length the vendor's guard-ring draw never returns for is refused
    before the draw starts (issue #10768,
    :func:`~klayout_tools.pdk_pcell_checks.check_pcell_length`).

    KLayout swallows a vendor ``produce`` failure and leaves an unnamed cell
    (issue #5936), so the variant is validated right after
    ``add_pcell_variant``. Otherwise identical in shape to klt's own
    ``_produce``: resolve the declaration, ``add_pcell_variant``, insert into
    a fresh top cell at the PDK's output stream dbu (#8845, a
    `klt gen-compose` precondition). See :mod:`klayout_tools.pdk_pcell_checks`.

    For a family with a PDK-variant variable, a live variant KLayout would
    reuse must match a validated draw under the same value
    (:func:`klayout_tools.pdk_pcell_env.add_variant`): the vendor code does
    not run again for it, so it may be another option's geometry.

    Returns ``(layout, top, post_draw, env)``. The third is what
    :func:`apply_post_draw` did to the variant for a cell registered in
    :data:`_POST_DRAWS`, else ``None``; the correction runs on the variant in
    its own coordinates before the top cell instances it, so the top's single
    child is the corrected device. The fourth is the PDK-variant environment
    variable the vendor draw saw (:mod:`klayout_tools.pdk_pcell_env`, issue
    #10492), ``None`` for a family whose PCells read none.
    """
    import klayout.db as kdb

    from .pdk_pcell import (  # lazy: that module imports this one
        PdkPCellError,
        _apply_tkinter_workaround,
    )

    handle = entry["handle"]
    try:
        declaration = handle.layout().pcell_declaration(pcell_name)
        available = sorted(handle.layout().pcell_names())
    except Exception as exc:  # - vendor code, never a traceback
        raise PdkPCellError(
            f"PDK PCell library '{entry['library']}' is unusable: "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    if declaration is None:
        raise PdkPCellError(
            f"unknown PCell '{pcell_name}' in PDK PCell library "
            f"'{entry['library']}' -- available: "
            f"{', '.join(available) if available else '(none)'} "
            "(see `klt gen --list-pdk-pcells`)"
        )

    values = resolve_pcell_params(entry["library"], pcell_name, declaration, raw_params)
    check_pcell_size(entry["library"], pcell_name, declaration, values)
    check_pcell_counts(entry["library"], pcell_name, values)
    check_pcell_length(entry["library"], pcell_name, declaration, values)

    layout = kdb.Layout()
    layout.dbu = resolve_output_dbu(pdk_info) or _FALLBACK_DBU_UM
    _apply_tkinter_workaround(entry["package"])
    try:
        with variant_env(pdk_info["variant"]) as env:
            variant = add_variant(layout, handle, declaration, values, env)
        top = layout.create_cell(cell_name)
        top.insert(kdb.CellInstArray(variant, kdb.Trans()))
        post_draw = apply_post_draw(layout, variant, entry["library"], pcell_name)
    except PdkPCellError:
        # A caught exception can outlive this call and retain its frames.
        layout._destroy()
        raise
    except Exception as exc:  # - vendor code, never a traceback
        layout._destroy()
        raise PdkPCellError(
            f"PDK PCell '{entry['library']}/{pcell_name}' failed while "
            f"producing geometry: {type(exc).__name__}: {exc}"
        ) from exc
    return layout, top, post_draw, env
