"""The engine-free prefix of :func:`klayout_tools.extract.extract_netlist_from_layout`
(issue #5464), split out so ``klt pex --dry-run`` can run exactly the same
checks the real extraction runs without ever starting the extraction engine.

Everything here is cheap and side-effect-free: file existence, deck
resolution, the RC table's ``parasitic_corner``, the layout read, top-cell
resolution, the FinFET option refusal and the declared-pin-set requirement.
Nothing writes, and no device or connectivity extraction happens -- reading
the stream to resolve ``--top`` is a file read, not an extraction.

The label settings are graded here too, since this is the one place that
holds the resolved deck, the stream and the request's ``label_layers``
together before anything mutates the layout: ``label_scope`` is validated
first, the LVS coverage block (``ignored_layers``/``warnings``/
``substrate_net``, issue #6900) is written into a caller's ``coverage``
mapping, and the issue #11715 entries for a ``metal<i>`` override whose
conductor the hierarchy never draws are returned as
:attr:`LayoutPreflight.label_override_warnings` for ``klt extract``'s own
``warnings[]``.

One helper, two callers: :func:`klayout_tools.extract.extract_netlist_from_layout`
(which then goes on to extract) and
:func:`klayout_tools.pex_dry_run.run_pex_dry_run` (which stops here). The
split exists so the two can never drift -- a dry run that re-implemented
these checks would report the same errors only by coincidence.
:func:`resolve_parasitics_deck` is the same arrangement for the RC table,
which :func:`klayout_tools.extract.run_extract` resolves before any geometry
is evaluated.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, NamedTuple

from ._c_stdout import read_layout
from ._deck_refusal import RegistryRefusal
from ._layout import resolve_top_cell
from .decks import (
    ExtractionDeck,
    InvalidDeckOptionError,
    InvalidLabelLayerError,
    UnknownExtractionDeckError,
)
from .decks.parasitics import resolve_parasitic_corner
from .extract_label_scope import dangling_label_override_warnings, validate_label_scope
from .extract_layer_coverage import capture_layout_coverage
from .extract_progress import stage
from .extract_spef import ExtractError

if TYPE_CHECKING:  # pragma: no cover -- typing only
    import klayout.db as kdb

    from .decks import ExtractionDeck, ParasiticsDeck


class LayoutPreflight(NamedTuple):
    """What :func:`preflight_layout` resolved: the extraction ``deck``, the
    read-in ``layout``, the resolved ``top_cell``, and the issue #11715
    ``warnings[]`` entries for ``label_layers`` overrides that cannot take
    effect (``[]`` when every override can, or none was given)."""

    deck: ExtractionDeck
    layout: kdb.Layout
    top_cell: kdb.Cell
    label_override_warnings: list[str]


def resolve_extract_top(layout: kdb.Layout, top: str | None, path: str) -> kdb.Cell:
    """:func:`~klayout_tools._layout.resolve_top_cell` for ``klt extract``
    (issue #10766): the same cell, or an error whose ``carried`` names the
    ``--top`` value and the ``path`` its message cites.

    ``resolve_top_cell`` raises whatever ``error_cls`` each verb passes, so it
    cannot hand those strings to a class that may not read them; both
    engines resolve their top through here, where the class does.
    """
    try:
        return resolve_top_cell(layout, top, ExtractError, path=path)
    except ExtractError as exc:
        exc.carried = tuple(value for value in (top, path) if value)
        raise


def require_declared_set_for_rename(
    rename_declared_pins: bool,
    declared_pins: frozenset[str] | None,
    def_pins: frozenset[str] | None,
    flag: str = "--rename-declared-pins",
) -> None:
    """Issue #2854: ``--rename-declared-pins`` with neither ``--pins`` nor
    ``--def-pins`` is a clean :class:`ExtractError`, not a silent no-op --
    there is no declared set to rename *to*, and silently extracting an
    unrenameable netlist would defeat the flag's whole purpose (canonical
    pin names for ``klt lvs``'s ``options.anchor_top_level_pins``)."""
    if rename_declared_pins and declared_pins is None and def_pins is None:
        raise ExtractError(
            f"{flag} requires a declared pin set to rename "
            "to -- pass --pins <A,B,...> (or --def-pins <def>), the same "
            "set whose reconciliation survives the pins it names"
        )


def extraction_deck_error(exc: Exception, deck_name: str) -> ExtractError:
    """Wrap a registry refusal whose cause retains any positional fields.

    A refusal built with fields -- a rejected deck option, an unknown
    label-layer role (issues #10859, #10875) -- names the deck among them, so
    the deck name is not ``carried`` too; any other refusal is.
    """
    if isinstance(exc, RegistryRefusal) and exc.fields:
        return ExtractError(str(exc))
    return ExtractError(str(exc), carried=(deck_name,))


def resolve_parasitics_deck(
    deck_name: str, deck_options: Mapping[str, str] | None
) -> ParasiticsDeck:
    """The RC table of ``deck_name`` at the ``parasitic_corner`` its
    ``deck_options`` name: one lookup for ``run_extract`` and the ``klt pex``
    dry run, raised as the same :class:`ExtractError`.

    The table is read off :mod:`klayout_tools.extract`'s own module
    attribute ``get_parasitics_deck``, as :func:`preflight_layout` reads the
    deck factory, so a caller that substitutes a parasitics deck there sees
    it here too; the module is imported inside the function because `extract`
    imports this one at load time.

    The registry error preserves the deck name and rejected corner at their
    positions in the diagnostic, for text rendering (issue #10859).
    """
    from . import extract as _extract

    try:
        return resolve_parasitic_corner(
            deck_name, _extract.get_parasitics_deck(deck_name), deck_options
        )
    except (UnknownExtractionDeckError, InvalidDeckOptionError) as exc:
        raise extraction_deck_error(exc, deck_name) from exc


def preflight_layout(
    path: str,
    deck_name: str | None,
    *,
    top: str | None = None,
    deck_options: Mapping[str, str] | None = None,
    label_layers: Mapping[str, tuple[int, int] | None] | None = None,
    label_scope: str | None = None,
    coverage: dict[str, Any] | None = None,
    refuse_options: Mapping[str, Any] | None = None,
    deck: ExtractionDeck | None = None,
) -> LayoutPreflight:
    """Resolve ``deck_name`` and ``path``'s top cell without extracting
    anything.

    ``deck`` (issue #11236) is an already-resolved deck to use in place of
    the registry lookup: the one a ``--parasitics-file`` without ``--deck``
    builds from its ``layers`` block, which no deck name identifies. The
    label-layer overrides are its caller's to have applied.

    ``label_scope`` is validated before anything is read; ``coverage``, when
    given, is ``klt lvs``'s coverage block, filled by
    :func:`~klayout_tools.extract_layer_coverage.capture_layout_coverage`
    from the stream as read -- before any abstraction or inlining changes it
    -- and left untouched for ``None`` (``klt extract`` and ``klt pex``).

    ``refuse_options`` is the ``{flag: requested}`` mapping
    :func:`klayout_tools.extract_finfet.refuse_layout_options` grades -- a
    FinFET deck runs its own recogniser and implements none of the
    planar-only options, so they are refused by name instead of being
    half-applied (issue #2761). A caller that can set none of them passes
    ``None``.

    Raises :class:`ExtractError` for an invalid ``label_scope``, a
    missing/unreadable file, an unknown deck, an invalid
    ``deck_options``/``label_layers`` entry, or a missing/ambiguous top
    cell. Errors identify the layout path, deck name, top cell, rejected
    deck option or unknown label-layer role for text rendering (issues
    #10766, #10859, #10875).
    """
    validate_label_scope(label_scope, error_cls=ExtractError)
    if not os.path.exists(path):
        raise ExtractError(f"file not found: {path}", carried=(path,))
    if os.path.isdir(path):
        raise ExtractError(f"not a file: {path}", carried=(path,))

    if deck is None:
        # Resolved through :mod:`klayout_tools.extract`'s own module
        # attribute, not a direct ``decks`` import:
        # ``extract.get_extraction_deck`` is the single seam the deck
        # factory is reached through (the same late-bound lookup
        # ``extract_validate`` uses), so a caller that substitutes a deck
        # there sees it here too. Imported inside the function because
        # `extract` imports this module at load time.
        from . import extract as _extract

        # No deck and no name is a caller error the registry lookup names.
        name = deck_name if deck_name is not None else ""
        try:
            deck = _extract.get_extraction_deck(name, deck_options, label_layers)
        except (
            UnknownExtractionDeckError,
            InvalidDeckOptionError,
            InvalidLabelLayerError,
        ) as exc:
            raise extraction_deck_error(exc, name) from exc

    layout, top_cell = _finish_preflight(path, deck, top, deck_name, refuse_options)
    capture_layout_coverage(
        coverage, layout, top_cell, deck, label_scope, label_layers=label_layers
    )
    return LayoutPreflight(
        deck,
        layout,
        top_cell,
        dangling_label_override_warnings(layout, top_cell, deck, label_layers),
    )


def _finish_preflight(
    path: str,
    deck: ExtractionDeck,
    top: str | None,
    deck_name: str | None,
    refuse_options: Mapping[str, Any] | None,
) -> tuple[kdb.Layout, kdb.Cell]:
    """The half of :func:`preflight_layout` that needs the KLayout database:
    the layout read, the top cell and the FinFET option refusal (a no-op for
    a file-built deck, which names no FinFET family)."""
    # Imported lazily (after the cheap checks above) so `klt --version` and
    # argument parsing never pay the cost of loading the KLayout database
    # module -- same discipline as `_layout.load_layout`.
    import klayout.db as kdb

    layout = kdb.Layout()
    try:
        with stage("read_layout"):
            read_layout(layout, path)
    except Exception as exc:  # klayout raises RuntimeError for bad/unknown streams
        raise ExtractError(
            f"could not read layout '{path}': {exc}", carried=(path, str(exc))
        ) from exc

    top_cell = resolve_extract_top(layout, top, path)

    # Issue #2761: a FinFET deck runs its own recogniser (see
    # `extract_finfet`), which implements none of the planar-only options
    # below -- refuse them by name instead of half-applying them.
    from .extract_finfet import refuse_layout_options

    refuse_layout_options(deck, deck_name or "", **dict(refuse_options or {}))

    return layout, top_cell
