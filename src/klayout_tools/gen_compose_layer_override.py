"""Per-net / per-leg ``layer_role`` resolution for ``klt gen-compose``
(#1655), lifted out of :func:`klayout_tools.gen_compose.compose` (issue
#8250, the first PR of that function's split).

``compose()`` is a ~1,400-line function whose nested closures capture
their state implicitly, so none of them can be unit-tested or read alone.
These two were the cheapest to lift: each is a pure function of its
arguments, and ``compose()`` is their only caller (for the net, leg,
waypoint and pin-request ``layer_role`` fields alike).
:func:`resolve_override_layer` takes the caller's memo dict instead of
owning one, so the cache and its lifetime are exactly what the closure
had -- one resolution per role per request, shared by every entry that
names that role.

Both resolve through the *same* curated-deck lookups the request-level
``routing.layer_role`` / ``routing.width_um`` fields go through
(:mod:`klayout_tools.gen_compose_layer_rules`), so a per-net choice can
never see a different role table, width floor or error than the
request-level fields do. The error text is JSON-contract output and is
byte-for-byte what the closures raised.
"""

from __future__ import annotations

from typing import Any

from .gen_compose_base import GenComposeError, LayerWidthError
from .gen_compose_layer_rules import min_width_um_for_layer, resolve_route_layer


def resolve_override_layer(
    pdk_info: dict[str, Any],
    role: str,
    where: str,
    cache: dict[str, tuple[int, int]],
) -> tuple[int, int]:
    """Resolve a per-net/per-leg ``layer_role`` to ``(layer, datatype)``.

    Deliberately the *same* resolver (and therefore the same role table,
    the same unknown-role/absent-layer errors) ``routing.layer_role``
    uses -- only the field name quoted in the message is re-labelled, so
    a bad per-net role points the caller at their own field rather than
    at the request-level one (mirrors
    :func:`_resolve_cross_block_route_layer`'s own re-labelling).
    """
    if role not in cache:
        try:
            cache[role] = resolve_route_layer(pdk_info["variant"], role)
        except GenComposeError as exc:
            raise GenComposeError(
                str(exc).replace("routing.layer_role", where)
            ) from exc
    return cache[role]


def effective_width_um(
    pdk_info: dict[str, Any],
    layer: tuple[int, int] | None,
    requested_um: float | None,
    inherited_um: float,
    where: str,
) -> float:
    # `where` names this entry's own width field (e.g.
    # "request.connectivity[2] (net 'VBIAS').width_um").
    """Resolve (and floor-check) one net's/leg's own drawn width.

    ``requested_um`` is that entry's own ``width_um`` when it declared
    one; otherwise the width is *inherited* (``routing.width_um`` for a
    net, the net's own effective width for a leg), which is what keeps a
    request that names only a ``layer_role`` from silently changing the
    width it draws at. Either way the result is floored against the
    effective layer's own minimum-width rule from the same curated deck
    `klt drc` judges the composed layout with (#1501's lookup, reused) --
    an inherited width that does not clear a *different* plane's stricter
    floor is an application error naming this entry's own ``width_um``
    as the fix, never a silent widening of the primary plane (the
    regression #1620 fixed for ``cross_block_width_um``).
    """
    width = inherited_um if requested_um is None else requested_um
    floor = min_width_um_for_layer(pdk_info["variant"], layer)
    if floor is not None and width < floor[0] - 1e-9:
        floor_um, rule_id = floor
        if requested_um is None:
            raise LayerWidthError(
                f"the layer this entry routes on has a stricter PDK deck "
                f"minimum width ('{rule_id}', >= {floor_um}um) than the "
                f"inherited routing width ({width}um) -- set {where} "
                "rather than widening routing.width_um for every net"
            )
        raise LayerWidthError(
            f"{where} ({width}um) is narrower than the resolved PDK "
            "deck's own minimum width for the layer this entry routes on "
            f"-- '{rule_id}' requires >= {floor_um}um"
        )
    return width
