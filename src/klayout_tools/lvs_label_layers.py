"""``request.layout.label_layers`` (issue #2686) of ``klt lvs``: parse, echo
and replay."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._jsonnum import is_int
from .lvs_base import LvsError


def _parse_layout_label_layers(
    layout_spec: dict[str, Any],
) -> dict[str, tuple[int, int] | None] | None:
    """``request.layout.label_layers`` (issue #2686) as the ``{role: (layer,
    datatype) | None}`` mapping
    :func:`~klayout_tools.extract.extract_netlist_from_layout`'s own
    ``label_layers`` parameter takes, or ``None`` when the field is absent
    or ``null``.

    The JSON shape is exactly ``klt extract``'s request-document
    ``label_layers`` field (issue #2656): an object mapping a label role
    (``well``/``poly``/``metal<i>``) to a ``[layer, datatype]`` pair of
    non-negative integers, or ``null`` to read no label layer for that role.
    Validated without coercion (a bool, a float, a string ``"8/25"`` or a
    wrong-length array is rejected, never converted), matching
    :func:`klayout_tools.cli._request_document.get_label_layer_map_as_pairs`.
    An empty object is accepted and is a no-op, the same as ``klt extract``
    given an empty ``label_layers`` object.

    Role *names* are not checked here: the role set depends on the deck, and
    :meth:`~klayout_tools.decks.ExtractionDeck.with_label_layers` rejects an
    unknown one during inline extraction (surfaced as :class:`LvsError`,
    naming the roles that deck does have).

    A non-empty override is **extraction-only**: it changes where inline
    extraction reads net/pin name text from, so it requires ``layout.file``
    plus ``layout.deck``. The pre-extracted ``layout.netlist`` shape is
    rejected outright -- its net names were fixed when that netlist was
    written, and silently accepting an override that cannot rename anything
    would read as "the override had no effect". (``layout.deck_options`` is
    different on purpose: it *is* honored for that shape, issue #585.)
    """
    raw = layout_spec.get("label_layers")
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise LvsError(
            "request.layout.label_layers must be a JSON object mapping a label "
            'role to a [layer, datatype] pair (or null), e.g. {"metal0": [8, 25]}'
        )
    overrides: dict[str, tuple[int, int] | None] = {}
    for role, value in raw.items():
        if value is None:
            overrides[role] = None
            continue
        if not (
            isinstance(value, list)
            and len(value) == 2
            and all(is_int(v) and v >= 0 for v in value)
        ):
            raise LvsError(
                f"request.layout.label_layers.{role} must be a [layer, datatype] "
                f"pair of non-negative integers, or null (got {value!r})"
            )
        overrides[role] = (value[0], value[1])
    if overrides and "netlist" in layout_spec:
        raise LvsError(
            "request.layout.label_layers applies only to inline extraction "
            "(request.layout.file + request.layout.deck): a pre-extracted "
            "request.layout.netlist already carries its net names and cannot "
            "be re-read from a different label purpose -- re-extract it with "
            "`klt extract --label-layer ...`, or give request.layout.file instead"
        )
    if overrides and not layout_spec.get("deck"):
        raise LvsError("request.layout.label_layers requires request.layout.deck")
    return overrides


def _label_layers_echo(
    label_layers: Mapping[str, tuple[int, int] | None] | None,
) -> dict[str, Any]:
    """``{"label_layers": {role: [layer, datatype] | null}}`` when this run
    applied a non-empty ``layout.label_layers`` override (issue #2686), else
    ``{}``.

    Omitted entirely (not ``null``) when no override was applied, so every
    report from a request without the field -- and every report committed
    before it existed -- stays byte-identical, and ``--check --rerun`` of
    such a report cannot see the field as drift. The value shape is ``klt
    extract``'s own ``label_layers`` echo (sorted by role, a cleared role kept
    as ``null``); :func:`_label_layers_replay` reads it back.
    """
    if not label_layers:
        return {}
    return {
        "label_layers": {
            role: (None if layer is None else [layer[0], layer[1]])
            for role, layer in sorted(label_layers.items())
        }
    }


def _label_layers_replay(committed: dict[str, Any]) -> dict[str, Any]:
    """The ``request.layout`` key that rebuilds a committed report's
    ``label_layers`` echo (issue #2686), or ``{}`` for a report without one
    (every run that applied no override, and every report committed before
    the field existed -- those replay exactly as they used to).

    Passed through verbatim, ``null`` roles included: a malformed recorded
    value stays malformed, so :func:`_parse_layout_label_layers` rejects it
    on replay rather than it silently becoming a different, valid override.
    """
    echoed = committed.get("label_layers")
    if not isinstance(echoed, dict) or not echoed:
        return {}
    return {"label_layers": dict(echoed)}
