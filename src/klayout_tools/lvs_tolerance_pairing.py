"""Pairing-stage device proposals for ``options.parameter_tolerance`` (issue #11339).

``NetlistComparer`` pairs devices from the net structure and compares their
parameters only afterwards, so an off-value device never carries a net
pairing through itself. When such a device is the only route to a net -- a
resistor whose far end also touches a device the layout never extracted --
that net stays unpaired, and because a two-terminal passive's interchangeable
terminals join both its nets into one cluster the comparer cannot split
without the device, every other device on the cluster fails verification
too: the whole compare reads as a wiring fault (``devices.matched: 0``) over
a residual far inside the requested tolerance. :func:`_degraded_param_pair`
(issue #282) reconstructs exactly one such pair; this module recovers the
general shape.

**Method.** When the clean routes -- an already-paired ``param_mismatches``
pair, or the single degraded pair -- leave nothing to snap, the devices each
compare scope left unmatched on both sides are proposed in pairs two ways.
By value (:func:`_value_pairs`): within one device class, a layout device and
a reference device that are each other's only in-tolerance counterpart among
the unmatched devices -- which is how an off-value resistor inside a hundred
identical blocks is found, the shape the issue was reported from, where
everything else pairs and the cascade is a handful of devices. By structure
(:func:`unique_device_pairs`): the joint connectivity refinement
``options.derive_net_anchors`` uses (:mod:`klayout_tools.lvs_derived_anchors`),
read over the device vertices of the scope's circuit pair, leaves a device
class with exactly one member on each side -- which is how a whole compare
that collapsed is recovered, whatever the nets are called. Each proposed
pair whose every differing parameter is within the tolerance is snapped like
any other snap and a real ``compare()`` runs -- in
:mod:`klayout_tools.lvs_tolerance_passes`, which confirms, restores and
discloses. Nothing is asserted on the comparer, and
nothing is disclosed until that compare confirms the pair *and* matched
strictly more devices than the pass before it. The verdict is always the
comparer's own.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import TYPE_CHECKING, Any, NamedTuple

from .lvs_derived_anchors import _circuit_graph, _pin_equivalence_roles, _refine
from .lvs_mismatch_tolerance import _tolerated_device_pair, _ToleratedParam
from .lvs_timeout import CompareBudget

if TYPE_CHECKING:
    from .lvs_mismatch import ExcludedParameters

#: How many ``(layout device, reference device)`` probes the value-based route
#: of :func:`_value_pairs` makes per device class and compare scope at most.
#: Each probe is one parameter comparison, so this bounds the route's cost on
#: a collapse that left thousands of devices of one class unmatched -- where
#: nothing is unique by value anyway -- at a few milliseconds.
_MAX_VALUE_PAIR_PROBES = 4096


class _CascadePair(NamedTuple):
    """One device pair the refinement proposed from the unmatched cascade,
    with the snap records its parameter differences resolved to."""

    layout_device: Any
    reference_device: Any
    records: list[_ToleratedParam]


def _device_key(device: Any) -> tuple[str, int] | None:
    """``(circuit name, device id)`` -- an identity stable across compares,
    unlike the const references a logger hands out (a fresh Python wrapper
    per callback), and unique where an expanded name is not (``R1`` and
    ``Q1`` of one circuit both expand to ``1``)."""
    try:
        return (device.circuit().name, device.id())
    except (AttributeError, RuntimeError):
        return None


def unique_device_pairs(
    layout_circuit: Any,
    reference_circuit: Any,
    *,
    hints: Mapping[str, Any],
    check: Callable[[], None],
) -> list[tuple[Any, Any]]:
    """The ``(layout device, reference device)`` pairs a joint connectivity
    refinement of the two circuits finds unique on both sides (issue #11339).

    The same refinement :func:`lvs_derived_anchors._derive` runs for
    ``options.derive_net_anchors``, so its rules apply: nets are seeded by
    the shared pin names, every device vertex carries its class, terminals
    the comparer exchanges freely share a role, and a class holding
    different numbers of vertices on the two sides contributes no edge to its
    neighbours' signatures -- which is what lets a device next to one the
    other side lacks still pair. Nothing is read from parameter values or
    net names. A class with several members on either side is a symmetry the
    refinement cannot break and yields nothing.

    ``check`` is the pass's deadline checkpoint, observed after each graph
    build and at the top of every refinement round.
    """
    from .lvs_pin_anchors import _pin_nets_by_name

    shared = set(_pin_nets_by_name(layout_circuit)[0]) & set(
        _pin_nets_by_name(reference_circuit)[0]
    )
    roles = _pin_equivalence_roles(hints)
    circuits = (layout_circuit, reference_circuit)
    sides = []
    for circuit in circuits:
        sides.append(_circuit_graph(circuit, shared_pins=shared, roles=roles))
        check()
    colors, _rounds = _refine(sides, check)
    # `_refine` observes the deadline as each round starts, not after the last.
    check()

    members: dict[int, list[list[Any]]] = {}
    for side, (circuit, graph) in enumerate(zip(circuits, sides, strict=True)):
        devices = list(circuit.each_device())
        # `_circuit_graph` appends one vertex per device, in `each_device()`
        # order, right after the net vertices; a device class it re-orders
        # makes this route find nothing, which is the safe direction.
        offset = len(graph.nets)
        kinds = graph.kinds[offset : offset + len(devices)]
        if len(kinds) != len(devices) or any(kind[0] != "device" for kind in kinds):
            return []
        for index, device in enumerate(devices):
            color = colors[side][offset + index]
            members.setdefault(color, [[], []])[side].append(device)
    return [
        (layout[0], reference[0])
        for layout, reference in members.values()
        if len(layout) == 1 and len(reference) == 1
    ]


def _pair_key(a: Any, b: Any) -> tuple[tuple[str, int], tuple[str, int]] | None:
    """``_device_key`` of both devices, or ``None`` when either has none."""
    key_a, key_b = _device_key(a), _device_key(b)
    if key_a is None or key_b is None:
        return None
    return key_a, key_b


def _keys(devices: Sequence[Any]) -> set[tuple[str, int]]:
    return {key for device in devices if (key := _device_key(device)) is not None}


def _one_sided_by_scope(logger: Any) -> dict[int, tuple[list[Any], list[Any]]]:
    """Per compare scope, the devices the comparer reported with no
    counterpart: ``(layout-only, reference-only)`` for every scope that left
    at least one on each side."""
    layout_only: dict[int, list[Any]] = {}
    reference_only: dict[int, list[Any]] = {}
    scopes = list(getattr(logger, "device_mismatch_scopes", ()) or ())
    for index, (a, b) in enumerate(logger.device_mismatches):
        if index >= len(scopes):
            break
        if a is not None and b is None:
            layout_only.setdefault(scopes[index], []).append(a)
        elif a is None and b is not None:
            reference_only.setdefault(scopes[index], []).append(b)
    return {
        scope: (layout_only[scope], reference_only[scope])
        for scope in sorted(layout_only.keys() & reference_only.keys())
    }


def _circuit_pair(a: Any, b: Any) -> tuple[Any, Any] | None:
    """The circuits ``a`` (layout) and ``b`` (reference) belong to -- readable
    from the const references a logger hands out, as a compare scope's own
    circuit pair is not."""
    try:
        return a.circuit(), b.circuit()
    except (AttributeError, RuntimeError):
        return None


def _nets_of(device: Any) -> frozenset[str] | None:
    """The expanded names of the nets ``device``'s terminals touch."""
    try:
        return frozenset(
            net.expanded_name()
            for terminal in device.device_class().terminal_definitions()
            if (net := device.net_for_terminal(terminal.id())) is not None
        )
    except (AttributeError, RuntimeError):
        return None


def _distinguishable(devices: Sequence[Any]) -> bool:
    """False when two of ``devices`` share all their nets: parallel devices
    the comparer would pair arbitrarily, which is the documented limit of
    issue #3023 (and its anchor workaround), not a pair a value may choose."""
    nets = [_nets_of(device) for device in devices]
    return None not in nets and len(set(nets)) == len(nets)


def _by_class(
    layout_only: Sequence[Any],
    reference_only: Sequence[Any],
    equivalent_classes: AbstractSet[tuple[str, str]] | None,
) -> dict[str, tuple[list[Any], list[Any]]]:
    """The unmatched devices grouped by device class, an
    ``options.device_class_pairs`` pair counted as one class on its
    reference-side name. The mapping is directed, layout to reference, so it
    renames layout devices only: applied to the reference side too it would
    move a class named on both sides of the request a second time."""
    fold = {layout: reference for layout, reference in equivalent_classes or ()}
    groups: dict[str, tuple[list[Any], list[Any]]] = {}

    for devices, side, renames in ((layout_only, 0, fold), (reference_only, 1, {})):
        for device in devices:
            name = device.device_class().name.lower()
            groups.setdefault(renames.get(name, name), ([], []))[side].append(device)
    return groups


def _value_pairs(
    layout_only: Sequence[Any],
    reference_only: Sequence[Any],
    tolerance: float,
    *,
    excluded_parameters: ExcludedParameters | None,
    equivalent_classes: AbstractSet[tuple[str, str]] | None,
) -> list[_CascadePair]:
    """Per device class, the pairs a *value* alone leaves no choice about:
    each is the other's only in-tolerance counterpart among the unmatched
    devices (issue #11339).

    The refinement of :func:`unique_device_pairs` needs a device to be unique
    in its whole circuit, so it cannot see an off-value resistor that is one
    of a hundred identical blocks -- the shape the issue was reported from,
    where everything else pairs and the cascade is a handful of devices.
    Within that handful the class and the value settle it. A class whose
    unmatched devices share all their nets on either side is left alone
    (:func:`_distinguishable`), and so is one with too many to probe.
    """
    pairs: list[_CascadePair] = []
    for layout_devices, reference_devices in _by_class(
        layout_only, reference_only, equivalent_classes
    ).values():
        if not (
            _distinguishable(layout_devices) and _distinguishable(reference_devices)
        ):
            continue
        if len(layout_devices) * len(reference_devices) > _MAX_VALUE_PAIR_PROBES:
            continue
        candidates = {
            (i, j): records
            for i, a in enumerate(layout_devices)
            for j, b in enumerate(reference_devices)
            if (records := _tolerated_device_pair(a, b, tolerance, excluded_parameters))
        }
        rows = Counter(i for i, _ in candidates)
        columns = Counter(j for _, j in candidates)
        pairs.extend(
            _CascadePair(layout_devices[i], reference_devices[j], candidates[i, j])
            for i, j in candidates
            if rows[i] == 1 and columns[j] == 1
        )
    return pairs


def _refinement_pairs(
    circuits: tuple[Any, Any],
    layout_only: Sequence[Any],
    reference_only: Sequence[Any],
    *,
    tolerance: float,
    excluded_parameters: ExcludedParameters | None,
    hints: Mapping[str, Any],
    check: Callable[[], None],
) -> list[_CascadePair]:
    """The refinement's unique pairs that are the unmatched devices of one
    compare scope, with their snap records."""
    layout_keys = _keys(layout_only)
    reference_keys = _keys(reference_only)
    pairs: list[_CascadePair] = []
    for a, b in unique_device_pairs(*circuits, hints=hints, check=check):
        key = _pair_key(a, b)
        records = (
            None
            if key is None or key[0] not in layout_keys or key[1] not in reference_keys
            else _tolerated_device_pair(a, b, tolerance, excluded_parameters)
        )
        if records:
            pairs.append(_CascadePair(a, b, records))
    return pairs


def _cascade_pairs(
    logger: Any,
    tolerance: float,
    *,
    excluded_parameters: ExcludedParameters | None,
    equivalent_classes: AbstractSet[tuple[str, str]] | None,
    hints: Mapping[str, Any],
    compare_timeout_s: float | None,
) -> tuple[list[_CascadePair], CompareBudget]:
    """The in-tolerance device pairs behind the unmatched cascade, with the
    pass budget the refinement charged.

    Raises :class:`CompareTimeout` when collecting the proposals outlives
    that budget, before anything is snapped -- whether or not there are any.
    """
    budget = CompareBudget(compare_timeout_s)
    pairs: dict[tuple[tuple[str, int], tuple[str, int]], _CascadePair] = {}
    for layout_only, reference_only in _one_sided_by_scope(logger).values():
        proposed = _value_pairs(
            layout_only,
            reference_only,
            tolerance,
            excluded_parameters=excluded_parameters,
            equivalent_classes=equivalent_classes,
        )
        circuits = _circuit_pair(layout_only[0], reference_only[0])
        if circuits is not None:
            proposed += _refinement_pairs(
                circuits,
                layout_only,
                reference_only,
                tolerance=tolerance,
                excluded_parameters=excluded_parameters,
                hints=hints,
                check=budget.check,
            )
        for pair in proposed:
            key = _pair_key(pair.layout_device, pair.reference_device)
            if key is not None:
                pairs.setdefault(key, pair)
    budget.check()
    return list(pairs.values()), budget
