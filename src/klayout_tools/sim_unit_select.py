"""Named-unit selection for a plain ``klt sim`` run: ``--corner ID`` (#12548).

A plain ``klt sim request.json --corner tt/1.620V/-40C`` used to accept the
flag and then run the whole grid, because ``--corner`` reached only the
``--regrade`` and ``--compare-decks`` modes. Probing one or two units of a
large grid meant a derived request -- tightened axes, ``corners.units`` or a
top-level ``exclude`` -- which is a *different* request: Monte Carlo seeds
are derived from the expansion, so narrowing the axes re-seeds the surviving
samples, relative netlist and model paths can break once the copy moves, and
a ``--resume`` fingerprint stops matching.

This module selects units *after* the request's own expansion, by the
``units[].corner_id`` values ``klt sim --dry-run`` lists, so every selected
row is the row the unrestricted sweep would have produced: same id, same
``params``, same sample index and seeds, same measurements. The selection
rides the internal ``request["_regrade"]`` wire field ``--regrade`` already
ships to off-host workers -- with no ``tmax`` and no solver options, since
nothing is tightened -- so a ``batch``/``remote`` worker applies the identical
deterministic filter and a worker too old to apply it is refused by the
existing ``_regrade`` runner gates (:mod:`klayout_tools.sim_regrade`).

Refused before anything is dispatched: an id absent from the expansion (a
typo, or a unit ``exclude`` removed), a repeated id, an empty selection, a
deck-list or command-list request, and a request that already carries a
``_regrade`` document of its own.

The report says what ran. ``environment.unit_selection`` in a sweep report
and ``unit_selection`` in a dry-run report carry the selected ids and the
unrestricted expansion's unit count, so a two-unit probe of an eight-unit
grid reads as 2 of 8 -- ``corner_count`` and ``coverage.corners_simulated``
are 2, the measurement summaries and the verdict cover those two units
alone -- and is never mistaken for the grid's own verdict.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from .sim_commands import COMMANDS_FIELD
from .sim_decks import DECKS_FIELD
from .sim_errors import SimError
from .sim_regrade import REGRADE_REQUEST_FIELD, is_unit_selection

if TYPE_CHECKING:
    from .sim_slice import UnitSlice

#: The report key of a plain selection's record: under ``environment`` in a
#: sweep report, top level in a dry-run report.
UNIT_SELECTION_KEY = "unit_selection"


def validate_corner_ids(raw: Any) -> list[str]:
    """The ``--corner`` selection as the CLI and :func:`klayout_tools.sim.run_sim`
    receive it: a non-empty list of unique, non-empty strings."""
    if not isinstance(raw, (list, tuple)):
        raise SimError("--corner selection must be a list of corner ids")
    ids = list(raw)
    if not ids:
        raise SimError(
            "--corner selection is empty: name at least one corner id from "
            "`klt sim --dry-run`, or drop the flag to run the whole grid"
        )
    seen: set[str] = set()
    duplicates: list[str] = []
    for item in ids:
        if not isinstance(item, str) or not item.strip():
            raise SimError(
                f"every --corner id must be a non-empty string (got {item!r}); the "
                "ids are `klt sim --dry-run` units[].corner_id values"
            )
        if item in seen and item not in duplicates:
            duplicates.append(item)
        seen.add(item)
    if duplicates:
        raise SimError(
            "--corner repeats corner id(s) "
            f"{', '.join(duplicates)}: each selected unit is dispatched once"
        )
    return ids


def apply(
    request: dict[str, Any],
    corner_ids: Sequence[str] | None,
    *,
    unit_slice: UnitSlice | None = None,
) -> dict[str, Any]:
    """``request`` carrying the ``--corner`` selection, or ``request`` itself
    when ``corner_ids`` is ``None`` (no selection: today's sweep unchanged).

    ``unit_slice`` is the ``--shard``/``--units`` selection (#12425), refused
    together with a ``--corner`` selection: a slice is described against the
    whole expansion for ``sim-merge --slices``, so slicing a selection would
    report two unit counts and a merge that cannot exist.

    The selection rides :data:`~klayout_tools.sim_regrade.REGRADE_REQUEST_FIELD`
    with ``select_corner_ids`` alone, so :func:`~klayout_tools.sim_regrade.
    prepare_regrade` filters the expansion on the client and on an off-host
    worker alike. A deck-list or command-list request has no corner ids to
    select, and a request that already carries a ``_regrade`` document is not
    overwritten -- each is refused by name.

    :func:`klayout_tools.sim.run_sim` calls this after
    :func:`~klayout_tools.sim_batch_job_identity.submitting`, so the
    file-as-loaded ``request_sha256`` a job is staged with stays that of the
    request document: the selection is a flag's effect on the run, not an
    edit of the file.
    """
    # Staged requests carry the selection on the wire, without a CLI flag.
    if unit_slice is not None and (
        corner_ids is not None or is_unit_selection(request.get(REGRADE_REQUEST_FIELD))
    ):
        raise SimError(
            "--corner cannot be combined with --shard/--units: a slice is taken "
            "of the whole expansion and merged with `klt sim-merge --slices`; "
            "select named units without a slice, or slice the grid without --corner"
        )
    if corner_ids is None:
        return request
    ids = validate_corner_ids(corner_ids)
    if COMMANDS_FIELD in request or DECKS_FIELD in request:
        raise SimError(
            "--corner selects corner-sweep units by corner id; a deck-list or "
            "command-list request carries none (its units are decks or commands)"
        )
    if request.get(REGRADE_REQUEST_FIELD) is not None:
        raise SimError(
            "--corner cannot be combined with a request that already carries "
            f"{REGRADE_REQUEST_FIELD} (a --regrade writes its own selection)"
        )
    return {**request, REGRADE_REQUEST_FIELD: {"select_corner_ids": ids}}


def report_entry(
    request: dict[str, Any], rows: Sequence[dict[str, Any]], expanded_unit_count: int
) -> dict[str, Any]:
    """Describe the selected rows in this report against the original grid.

    A job-id attach can cover only one shard of the submitted selection.
    Use the dry-run units or collected corners after that narrowing.
    """
    if not is_unit_selection(request.get(REGRADE_REQUEST_FIELD)):
        return {}
    return {
        UNIT_SELECTION_KEY: {
            "selected_corner_ids": [row["corner_id"] for row in rows],
            "expanded_unit_count": expanded_unit_count,
        }
    }
