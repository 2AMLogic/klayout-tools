"""The closest trial of an incomplete layer search (#9071).

``routing.suggest_layers`` (:mod:`.gen_compose_layer_suggest`) publishes
``layer_suggestions.assignments`` only when a trial routed every net. On
``conflict`` and ``budget_exhausted`` the block names the nets the closest
trial still left open (``unresolved_nets``); until #9071 it did not name the
assignment that produced them, so a caller could see that a better trial
existed without being able to obtain or replay it, and hand-pinning
``connectivity[].layer_role`` to shrink a search that stopped at its budget
-- the documented remedy -- had nothing to start from.

:func:`note_closest_trial` records that trial in the incomplete block when
it left fewer nets open than the original request:

.. code-block:: json

    {"assignments": {"NET_A": "metal3"},
     "unresolved_nets": ["NET_B"],
     "nets_closed": ["NET_A", "NET_D"],
     "nets_opened": ["NET_B"]}

* ``assignments`` replays exactly like a ``resolved`` mapping -- only the
  nets that moved, decoded by the same :func:`assignments` -- but is
  **partial**: the replay reproduces ``unresolved_nets``, not a routed
  composition.
* ``unresolved_nets`` is the trial's own list of open nets; the block's
  ``unresolved_nets`` is this same list.
* ``nets_closed`` and ``nets_opened`` compare that list with the original
  request's ``unrouted_nets``, in declaration order. Fewer nets open is not
  a subset: a moved net's new backbone can block a net the original request
  routed, so ``nets_opened`` can be non-empty.
* ``well_taps`` is the bare-well repair every trial carried (#8879), as a
  ``resolved`` search records it: the replayed request needs it too.

The saved layout, the top-level fields and the exit code do not change.
"""

from __future__ import annotations

from typing import Any

from . import gen_compose_well_tap as _well_tap


def assignments(
    labels: list[str], roles: tuple[str, ...], climbs: tuple[int, ...]
) -> dict[str, str]:
    """The replayable ``{net: layer_role}`` mapping one climb tuple encodes:
    only the nets that actually moved, in declaration order."""
    return {
        label: roles[climb - 1]
        for label, climb in zip(labels, climbs, strict=True)
        if climb
    }


def note_closest_trial(
    block: dict[str, Any],
    search: Any,
    connectivity: list[dict[str, Any]],
    searchable: tuple[int, ...],
    roles: tuple[str, ...],
    baseline_unrouted: list[str],
    repairs: dict[str, list[dict[str, str]]],
) -> None:
    """Record ``search``'s closest trial in an incomplete ``block``.

    ``search`` is the search's outcome and ``baseline_unrouted`` the original
    request's own ``unrouted_nets``. A trial is the closest one only when it
    left strictly fewer nets open than that, so a search where none did
    records nothing.
    """
    climbs = search.best_climbs
    if climbs is None or len(search.best_unrouted) >= len(baseline_unrouted):
        return
    baseline = set(baseline_unrouted)
    trial = set(search.best_unrouted)
    declared = [entry["net"] for entry in connectivity]
    labels = [connectivity[index]["net"] for index in searchable]
    closed = baseline - trial
    opened = trial - baseline
    closest = {
        "assignments": assignments(labels, roles, climbs),
        "unresolved_nets": search.best_unrouted,
        "nets_closed": [net for net in declared if net in closed],
        "nets_opened": [net for net in declared if net in opened],
    }
    _well_tap.note_repairs(closest, repairs)
    block["closest_trial"] = closest
