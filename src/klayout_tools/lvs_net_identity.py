"""Per-report stable net ids for ``klt lvs`` (issue #5833).

``mismatches[].net`` and ``net_correspondence[]`` name nets only by their
display string (``_name_or_none``, i.e. ``Net.expanded_name()`` through
``spice_safe_net_name``). Anonymous net names restart per circuit -- every
subcircuit's own internal ``"$0"`` -- so thousands of *distinct* layout
nets render under one shared display string in a hierarchical report, and
a consumer holding only the committed report cannot tell how many distinct
nets a ``net.split`` list actually accuses.

This module gives every net reference a stable id that disambiguates them:

* The identity is ``(side, compare scope, raw expanded name)``. The compare
  logger's ``scope`` counter is one value per compared circuit pair -- so
  the triple pins one net of one side of one circuit, no matter how its
  display string collides with another circuit's. It does **not** separate
  two nets of *one* circuit that share a name (flattened siblings, #1540):
  those collapse onto the first id. The ``*_structural_id`` fields
  (:func:`pair`, issue #9342) distinguish nets with different displayed
  device-terminal attachments. Colliding device names can also make those
  strings coincide; :func:`distinct_net_events` uses circuit-local ids.
* The reported id is a 0-based ordinal assigned per side in
  :func:`record_circuit_nets` -- nets of the circuit pair each
  ``begin_circuit`` hands the logger, in ``each_net()`` enumeration order,
  numbered from where the previous circuit pair left off. Same inputs ->
  same compare visit order -> same ids, so repeated runs against the same
  inputs stay diff-clean (the same determinism guarantee ``mismatches[]``
  and ``net_correspondence[]`` already make).
* Ids are unique **within one report and side only** -- they are not
  stable across re-extractions or runs (cross-extraction structural net
  identity is issue #5735's scope, deliberately not this one).

Issue #9810 adds what the ids cannot say -- *where* a net is. Each side
carries ``*_circuit`` (the circuit the net belongs to, read off the compare
scope the event was logged in: a net handed to the logger is a const
reference, whose own ``Net.circuit()`` refuses to answer) and the layout side
a ``layout_anchor`` -- :class:`~klayout_tools.extract_net_locations.\
LayoutNetLocations`' first drawn conductor shape of that very net. The
reference input is a netlist, so ``reference_anchor`` is always ``None``.

The display-name helpers are shared with gate-level LVS and mismatch reporting.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .extract_base import net_attachment_id, spice_safe_net_name

if TYPE_CHECKING:
    from .extract_net_locations import LayoutNetLocations

#: Both sides' ``_NetKey`` for one ``net_mismatch`` event, as the compare
#: logger records it parallel to the event (``None`` on an absent side).
_EventKeys = tuple[tuple[int, str] | None, tuple[int, str] | None]


class NetIdRegistry(dict[tuple[str, int, str], int]):
    """The identity registry a compare logger carries: ``(side, scope, raw
    expanded name)`` -> 0-based per-report id (``side`` is ``"layout"`` or
    ``"reference"``), plus in :attr:`circuits` the name of the circuit each
    ``(side, scope)`` compares (issue #9810). Both are filled by
    :func:`record_circuit_nets`; the per-side next-id counters ride beside it
    (:func:`new_registry`).
    """

    def __init__(self) -> None:
        super().__init__()
        self.circuits: dict[tuple[str, int], str | None] = {}


#: The four id keys every pair-shaped ``net`` object carries, all ``None``
#: -- for a producer that has no net object to read an id or an attachment
#: list off (a supply *group*, a pre-compare finding). Spread beside the two
#: name keys, so those entries keep :func:`pair`'s null-not-omitted rule.
NULL_NET_IDS: dict[str, None] = {
    "layout_id": None,
    "layout_structural_id": None,
    "reference_id": None,
    "reference_structural_id": None,
}

#: Issue #9810's four keys -- each side's owning circuit and its drawn anchor
#: -- all ``None``, for the same producers as :data:`NULL_NET_IDS` and for one
#: that carries net *names* only (a ``hints.same_nets`` declaration).
NULL_NET_ANCHORS: dict[str, None] = {
    "layout_circuit": None,
    "layout_anchor": None,
    "reference_circuit": None,
    "reference_anchor": None,
}

#: Every key beyond the two names that a synthetic pair-shaped ``net`` carries.
NULL_NET_IDENTITY: dict[str, None] = {**NULL_NET_IDS, **NULL_NET_ANCHORS}


def _name_or_none(obj: Any) -> str | None:
    """The reported name of a KLayout ``Net``/``Device`` (or a test double
    implementing the same protocol), or ``None`` for a missing side.

    A ``Net``'s ``expanded_name()`` (the branch every real net/device object
    hits) is passed through :func:`spice_safe_net_name` (issue #696) so a
    label-merged net's name matches the exact spelling `klt extract`'s
    ``nets[]``/``merged_net_labels[]`` and the written SPICE netlist already
    use (`|`-joined) -- not KLayout's own un-escaped, comma-joined
    ``Net.expanded_name()`` string. A no-op for every other name (device
    names, and the ``.name`` fallback below never carry a comma in
    practice).
    """
    if obj is None:
        return None
    if hasattr(obj, "expanded_name"):
        return spice_safe_net_name(obj.expanded_name())
    if hasattr(obj, "name"):
        name = obj.name
        name = name() if callable(name) else name
        return spice_safe_net_name(name) if name is not None else None
    return None


def _subcircuit_parent_name(obj: Any) -> str | None:
    """The name of the ``kdb.Circuit`` that contains subcircuit instance
    ``obj`` (a ``kdb.SubCircuit``, or ``None`` for a missing side), i.e.
    ``obj.circuit()`` -- **not** the circuit ``obj`` refers to (that is
    :func:`_subcircuit_ref_name`). Used to populate an unmatched-subcircuit
    ``mismatches[]`` entry's ``circuit`` field (issue #1132) so the finding
    names which module the missing instance lives in. ``getattr``-guarded so
    a stand-in test double that only implements ``expanded_name()`` (like
    the rest of this module's ``_FakeLogger`` fixtures) degrades to ``None``
    rather than raising.
    """
    if obj is None:
        return None
    method = getattr(obj, "circuit", None)
    if not callable(method):
        return None
    return _name_or_none(method())


def _subcircuit_ref_name(obj: Any) -> str | None:
    """The name of the ``kdb.Circuit`` subcircuit instance ``obj`` refers to
    (``obj.circuit_ref()``) -- its "cell type", as opposed to
    :func:`_subcircuit_parent_name`'s containing circuit. Populates an
    unmatched-subcircuit ``mismatches[]`` entry's ``subcircuit`` field (issue
    #1132). ``getattr``-guarded for the same reason as
    :func:`_subcircuit_parent_name`."""
    if obj is None:
        return None
    method = getattr(obj, "circuit_ref", None)
    if not callable(method):
        return None
    return _name_or_none(method())


def new_registry() -> tuple[NetIdRegistry, dict[str, int]]:
    """An empty id registry and its per-side counters -- one pair per
    compare logger (see ``_make_compare_logger``)."""
    return NetIdRegistry(), {"layout": 0, "reference": 0}


def record_circuit_nets(
    registry: NetIdRegistry,
    counters: dict[str, int],
    side: str,
    scope: int,
    circuit: Any,
) -> None:
    """Assign a stable id to every net of ``circuit`` (one side of one
    compared circuit pair, at compare ``scope``), numbered from where this
    side's previous circuit pair left off.

    Called from the logger's ``begin_circuit`` -- before any compare event
    of that scope can fire, so every net an event names already has its
    id. Re-entrant per (side, scope, name): a circuit pair handed to
    ``begin_circuit`` twice keeps its first numbering. Defensive against
    stand-in objects (test doubles) that expose neither ``each_net`` nor
    ``expanded_name``: they simply contribute no ids, and every lookup for
    their nets reports ``None``. The circuit's own name is recorded under
    ``(side, scope)`` as well (issue #9810), first one winning like the ids.
    """
    registry.circuits.setdefault((side, scope), _name_or_none(circuit))
    each_net = getattr(circuit, "each_net", None)
    if each_net is None:
        return
    next_id = counters[side]
    for net in each_net():
        expanded = getattr(net, "expanded_name", None)
        if expanded is None:
            continue
        name = expanded()
        if name is None:
            continue
        key = (side, scope, name)
        if key not in registry:
            registry[key] = next_id
            next_id += 1
    counters[side] = next_id


def lookup(
    registry: NetIdRegistry | None, side: str, key: tuple[int, str] | None
) -> int | None:
    """The stable id for one side's ``_NetKey`` (compare scope + raw
    expanded name), or ``None`` when any part is missing (no registry --
    the fake-logger classification tests -- a one-sided event, or a net the
    registry never recorded). ``None`` is the documented "no id on this
    side" spelling, matching the null-not-omitted convention of
    ``net.layout``/``net.reference``."""
    if registry is None or key is None:
        return None
    return registry.get((side, key[0], key[1]))


def name_key(scope: int | None, net: Any) -> tuple[int, str] | None:
    """``net``'s ``_NetKey`` at compare ``scope`` -- the registry's lookup
    key for one side (raw ``expanded_name``, *not* the display string
    ``_name_or_none`` renders). ``None`` when the event carried no net
    object (one-sided), no scope, or the object is a stand-in without
    ``expanded_name``."""
    if scope is None or net is None:
        return None
    expanded = getattr(net, "expanded_name", None)
    if expanded is None:
        return None
    name = expanded()
    return None if name is None else (scope, name)


def circuit_of(
    registry: NetIdRegistry | None, side: str, key: tuple[int, str] | None
) -> str | None:
    """The name of the circuit one side's ``_NetKey`` belongs to (issue
    #9810): the circuit that side compared at the key's compare scope.

    Read off the scope because the nets a compare logger receives are const
    references and ``Net.circuit()`` refuses them. ``None`` where the key is
    missing (a one-sided event, a stand-in net) or the scope never opened --
    the same null spelling as :func:`lookup`.
    """
    if registry is None or key is None:
        return None
    return registry.circuits.get((side, key[0]))


def anchor_of(locations: LayoutNetLocations | None, net: Any) -> dict[str, Any] | None:
    """``net``'s drawn anchor (issue #9810): the extraction's first conductor
    shape of that very net -- ``{"cell", "layer", "datatype", "bbox_um"}``,
    the payload of ``layout_locations`` less its ``net`` name.

    ``None`` without a net, without a bound extraction (a pre-extracted
    ``layout.netlist``, the fake-logger tests) or when the extraction has no
    shape to give (:meth:`LayoutNetLocations.locate`).
    """
    if locations is None or net is None:
        return None
    return locations.locate(net)


def pair(
    registry: NetIdRegistry | None,
    a: Any,
    b: Any,
    keys: tuple[tuple[int, str] | None, tuple[int, str] | None],
    locations: LayoutNetLocations | None = None,
) -> dict[str, Any]:
    """One ``mismatches[].net``/``net_correspondence[]`` object for an
    event's net pair (issue #5833): the display names ``_name_or_none``
    already produced for the two sides, plus each side's stable id (or
    ``None`` where that side has no net or no recorded id).

    Issue #9342 adds each side's ``*_structural_id`` -- the net's own
    attachment list (:func:`net_attachment_id`), computed from the net
    object rather than looked up by name. Same-named nets with distinct
    displayed attachments differ here, even if they share one ``layout_id``.
    ``None`` where that side has no net or the net has no device terminal.

    Issue #9810 adds each side's ``*_circuit`` (:func:`circuit_of`) and the
    layout side's ``layout_anchor`` (:func:`anchor_of`, read off ``locations``
    for the net object ``a`` itself, so same-named sibling nets each get
    their own). ``reference_anchor`` is always ``None``: the reference input
    is a netlist and has no drawn geometry. Where ``locations`` is ``None``
    the layout side has no anchor either, and says so with ``None`` -- never
    by omitting the key.

    Every producer of those two shapes builds them through this one
    function, so the new id fields can never drift apart from the
    names they disambiguate -- and every entry carries the keys, never
    omits them (the same null-not-omitted convention ``_mismatch``'s own
    docstring pins for ``net`` itself).
    """
    return {
        "layout": _name_or_none(a),
        "layout_id": lookup(registry, "layout", keys[0]),
        "layout_structural_id": net_attachment_id(a),
        "layout_circuit": circuit_of(registry, "layout", keys[0]),
        "layout_anchor": anchor_of(locations, a),
        "reference": _name_or_none(b),
        "reference_id": lookup(registry, "reference", keys[1]),
        "reference_structural_id": net_attachment_id(b),
        "reference_circuit": circuit_of(registry, "reference", keys[1]),
        "reference_anchor": None,
    }


def _event_attachment_ids(net: Any) -> frozenset[tuple[Any, ...]]:
    """Circuit-local identifiers of the real terminals and pins on a net.

    A device name can collide (SPICE R1 and C1 both become 1), so use the
    owning object's numeric id and terminal/pin id within the compare scope.
    """
    return frozenset(
        [
            ("device", ref.device().id(), ref.terminal_id())
            for ref in net.each_terminal()
        ]
        + [("pin", ref.pin_id()) for ref in net.each_pin()]
        + [
            ("subcircuit", ref.subcircuit().id(), ref.pin_id())
            for ref in net.each_subcircuit_pin()
        ]
    )


def distinct_net_events(
    events: Sequence[tuple[Any, _EventKeys]],
) -> list[tuple[Any, _EventKeys]]:
    """Keep the first event per distinct net (issue #10817).

    The event key carries the compare scope and raw net name. The circuit's
    terminal and pin ids distinguish same-named nets, even when their
    displayed attachment strings (``*_structural_id``) collide. These ids
    also survive fresh Python wrappers for the same KLayout net. For nets
    without attachments or scope, and test doubles, use object identity.
    """
    import klayout.db as kdb

    seen: set[tuple[_EventKeys, frozenset[tuple[Any, ...]] | int]] = set()
    kept: list[tuple[Any, _EventKeys]] = []
    for net, key in events:
        attachments = (
            _event_attachment_ids(net)
            if isinstance(net, kdb.Net) and key != (None, None)
            else frozenset()
        )
        identity = (key, attachments or id(net))
        if identity not in seen:
            seen.add(identity)
            kept.append((net, key))
    return kept


def _net_objects(list_name: str, entries: list[Any]) -> dict[tuple[str, ...], Any]:
    """The pair-shaped net object of each item of one report list, keyed by
    its concrete path: ``mismatches[i].net`` or ``net_correspondence[i]``."""
    objects: dict[tuple[str, ...], Any] = {}
    for index, entry in enumerate(entries):
        if list_name == "mismatches":
            net = entry.get("net") if isinstance(entry, Mapping) else None
            objects[("mismatches", str(index), "net")] = net
        else:
            objects[(list_name, str(index))] = entry
    return objects


def circuit_anchor_rerun_excludes(
    committed: Mapping[str, Any], fresh: Mapping[str, Any]
) -> set[tuple[str, ...]]:
    """The paths a rerun diff skips because the committed report predates
    the owning-circuit and anchor keys of issue #9810.

    A row is skipped only where the committed one lacks the key and the fresh
    one carries it: a field a report never carried cannot itself have
    drifted, so an older version-3 report still replays clean -- while a key
    the committed row does carry is compared like any other field, so a
    changed anchor or circuit still drifts. The paths are concrete, one per
    fresh row, because the shared diff rejects list wildcards; a length
    mismatch in either list drifts as a whole anyway and excludes nothing.
    """
    exclude: set[tuple[str, ...]] = set()
    for list_name in ("mismatches", "net_correspondence"):
        committed_list = committed.get(list_name)
        fresh_list = fresh.get(list_name)
        if not (
            isinstance(committed_list, list)
            and isinstance(fresh_list, list)
            and len(committed_list) == len(fresh_list)
        ):
            continue
        committed_rows = _net_objects(list_name, committed_list)
        for path, fresh_row in _net_objects(list_name, fresh_list).items():
            committed_row = committed_rows[path]
            if isinstance(fresh_row, Mapping) and isinstance(committed_row, Mapping):
                exclude.update(
                    (*path, key)
                    for key in NULL_NET_ANCHORS
                    if key in fresh_row and key not in committed_row
                )
    return exclude
