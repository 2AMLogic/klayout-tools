"""Terminal evidence on a ``device.unmatched`` entry that names both devices.

``NetlistComparer`` reports a device it could not pair through
``device_mismatch(a, b, msg)``, and ``b`` is not always missing: when the
device has a same-class candidate whose terminals do not all sit on
equivalent nets, the comparer hands over that candidate as well. Issue #11889:
``klt lvs`` reported such an event as "device has no counterpart on the other
side" -- about a pair it named on both sides -- with nothing to say which
terminal kept them apart, so a real miswire read exactly like a comparer
pairing failure.

:func:`describe_unmatched_device` keeps the one-sided entry as it was and
gives a both-named entry each side's terminal nets as compared, plus the
terminals whose nets provably do not correspond. The verdict is untouched:
``compare()`` already said "mismatch" and still does.

:func:`unmatched_terminal_rerun_excludes` keeps ``klt lvs --check --rerun``
from reporting a committed report that predates this evidence as ``drifted``
on the keys and wording it never carried.
"""

from __future__ import annotations

from typing import Any

from .lvs_base import CATEGORY_DEVICE_UNMATCHED
from .lvs_mismatch import _has_interchangeable_terminals
from .lvs_net_identity import _name_or_none
from .lvs_replay import _COMBINE_LINEAGE_DETAILS

#: ``(compare scope, expanded net name)`` -- the compare logger's own net
#: identity, see ``lvs_mismatch._NetKey``.
_NetKey = tuple[int, str]

_ONE_SIDED_DESCRIPTION = "device has no counterpart on the other side"
_DEGRADED_DESCRIPTION = (
    "device has no counterpart on the other side, but the "
    "circuit is too small for the comparer to pair it "
    "structurally -- the root cause is the parameter "
    "difference reported as 'device.property' on this same "
    'device pair (see docs/cli/lvs.md, "Negative controls")'
)

#: ``details.terminal_nets``: each side's terminal nets as compared.
TERMINAL_NETS = "terminal_nets"
#: ``details.differing_terminals``: the terminals whose nets do not correspond.
DIFFERING_TERMINALS = "differing_terminals"
_DETAILS_KEYS = (TERMINAL_NETS, DIFFERING_TERMINALS)


def _terminals(device: Any) -> list[tuple[str, Any | None]] | None:
    """``(terminal name, net)`` per terminal ``device``'s class declares, in
    class order; ``None`` for a stand-in that carries no nets."""
    if not hasattr(device, "net_for_terminal"):
        return None
    return [
        (definition.name, device.net_for_terminal(definition.id()))
        for definition in device.device_class().terminal_definitions()
    ]


def _net_pairing(logger: Any) -> dict[_NetKey, _NetKey]:
    """The layout-to-reference net association the comparer made: every clean
    pairing plus every both-sided ``net_mismatch`` event, which the comparer
    flagged without disowning (``lvs_mismatch._net_correspondence``)."""
    paired: dict[_NetKey, _NetKey] = dict(getattr(logger, "matched_net_keys", ()))
    for key_a, key_b in getattr(logger, "net_mismatch_keys", ()):
        if key_a is not None and key_b is not None:
            paired.setdefault(key_a, key_b)
    return paired


def _interchangeable_pair(device_class: Any) -> tuple[str, str] | None:
    """The two terminals ``device_class`` declares exchangeable, so the
    comparer pairs a device either way round: ``A``/``B`` of a two-terminal
    passive, ``S``/``D`` of a MOS transistor; ``None`` for any other class."""
    import klayout.db as kdb

    if isinstance(device_class, kdb.DeviceClassMOS3Transistor):
        return ("S", "D")
    if _has_interchangeable_terminals(device_class):
        return ("A", "B")
    return None


def _corresponds(
    net_a: Any | None,
    net_b: Any | None,
    scope: int | None,
    paired: dict[_NetKey, _NetKey],
    paired_reference: set[_NetKey],
) -> bool | None:
    """Whether layout net ``net_a`` is the net reference net ``net_b``
    corresponds to: ``None`` where the comparer left ``net_a`` unpaired, so
    nothing establishes the answer either way."""
    if net_a is None and net_b is None:
        return True
    if net_a is None or net_b is None:
        return False
    key_a = (scope, net_a.expanded_name())
    key_b = (scope, net_b.expanded_name())
    if key_a in paired:
        return paired[key_a] == key_b
    # The reference net corresponds to another layout net, so not to this one.
    return False if key_b in paired_reference else None


def _differing(
    terminals_a: list[tuple[str, Any | None]],
    terminals_b: dict[str, Any | None],
    scope: int | None,
    paired: dict[_NetKey, _NetKey],
    paired_reference: set[_NetKey],
) -> list[str] | None:
    """The layout terminals whose net is not the one the same-named reference
    terminal sits on, or ``None`` where any terminal is undecidable -- a
    layout terminal with no reference namesake included."""
    differing: list[str] = []
    for name, net_a in terminals_a:
        if name not in terminals_b:
            return None
        verdict = _corresponds(
            net_a, terminals_b[name], scope, paired, paired_reference
        )
        if verdict is None:
            return None
        if not verdict:
            differing.append(name)
    return differing


def terminal_evidence(logger: Any, index: int, a: Any, b: Any) -> dict[str, Any]:
    """The ``details`` keys issue #11889 adds for the ``index``-th
    ``device_mismatch`` event's layout device ``a`` and reference device
    ``b``: ``terminal_nets`` always, ``differing_terminals`` only where every
    terminal's correspondence could be decided and at least one differs.

    An interchangeable-terminal class is read both ways round, and the
    reading with fewer differing terminals wins, because that is the reading
    the comparer itself accepts: a resistor whose ``A``/``B`` are swapped
    against its counterpart is not held apart by the swap. ``{}`` when
    either device carries no terminals to read (the classification unit
    tests' stand-ins).
    """
    terminals_a = _terminals(a)
    terminals_b = _terminals(b)
    if terminals_a is None or terminals_b is None:
        return {}
    scopes = getattr(logger, "device_mismatch_scopes", None) or ()
    scope = scopes[index] if index < len(scopes) else None
    paired = _net_pairing(logger)
    paired_reference = set(paired.values())
    by_name = dict(terminals_b)
    differing = _differing(terminals_a, by_name, scope, paired, paired_reference)
    pair = _interchangeable_pair(a.device_class())
    if pair is not None and all(name in by_name for name in pair):
        swapped = _differing(
            terminals_a,
            {**by_name, pair[0]: by_name[pair[1]], pair[1]: by_name[pair[0]]},
            scope,
            paired,
            paired_reference,
        )
        if differing is None or (swapped is not None and len(swapped) < len(differing)):
            differing = swapped
    evidence: dict[str, Any] = {
        TERMINAL_NETS: {
            side: {name: _name_or_none(net) for name, net in terminals}
            for side, terminals in (("layout", terminals_a), ("reference", terminals_b))
        }
    }
    if differing:
        evidence[DIFFERING_TERMINALS] = differing
    return evidence


def _listing(differing: list[str], terminal_nets: dict[str, dict[str, Any]]) -> str:
    """``terminal A is on nets that do not correspond (layout \\$5, reference
    D0)``, or the plural with each terminal's nets -- the description is all
    the text renderer prints, so it names the nets itself."""

    def nets(name: str) -> str:
        layout = terminal_nets["layout"].get(name) or "unconnected"
        reference = terminal_nets["reference"].get(name) or "unconnected"
        return f"layout {layout}, reference {reference}"

    if len(differing) == 1:
        (name,) = differing
        return f"terminal {name} is on nets that do not correspond ({nets(name)})"
    *head, last = differing
    pairs = "; ".join(f"{name}: {nets(name)}" for name in differing)
    subject = (
        f"terminals {', '.join(head)} and {last} are on nets that do not correspond"
    )
    return f"{subject} ({pairs})"


def _description(evidence: dict[str, Any]) -> str:
    differing = evidence.get(DIFFERING_TERMINALS)
    if differing:
        listing = _listing(differing, evidence[TERMINAL_NETS])
        return (
            f"the comparer did not pair these devices: {listing} -- see "
            f"details.{DIFFERING_TERMINALS}"
        )
    pointer = f" -- see details.{TERMINAL_NETS}" if evidence else ""
    return (
        "the comparer did not pair these devices, and no differing terminal "
        f"could be established{pointer}"
    )


def describe_unmatched_device(
    logger: Any,
    index: int,
    a: Any,
    b: Any,
    degraded: Any,
    details: dict[str, Any] | None,
) -> tuple[str, dict[str, Any] | None]:
    """The ``(description, details)`` of the ``device.unmatched`` entry for the
    ``index``-th ``device_mismatch`` event, whose layout device ``a`` and
    reference device ``b`` are each ``None`` where that side has none.

    A one-sided entry keeps its wording -- the issue #282 one when
    ``degraded`` (that recovery's record) is set -- and the ``details`` it
    was given. A both-named entry says the comparer did not pair the two
    devices, and its ``details`` gains :func:`terminal_evidence` beside the
    keys it already carries (a fold's ``constituents`` /
    ``combined_parameters``).
    """
    if a is None or b is None:
        description = _DEGRADED_DESCRIPTION if degraded else _ONE_SIDED_DESCRIPTION
        return description, details
    evidence = terminal_evidence(logger, index, a, b)
    if not evidence:
        return _description(evidence), details
    return _description(evidence), {**(details or {}), **evidence}


def _both_named(entry: Any) -> bool:
    if (
        not isinstance(entry, dict)
        or entry.get("category") != CATEGORY_DEVICE_UNMATCHED
    ):
        return False
    device = entry.get("device")
    return (
        isinstance(device, dict)
        and device.get("layout") is not None
        and device.get("reference") is not None
    )


def _details_of(entry: Any) -> dict[str, Any] | None:
    details = entry.get("details") if isinstance(entry, dict) else None
    return details if isinstance(details, dict) else None


def unmatched_terminal_rerun_excludes(
    committed: dict[str, Any], fresh: dict[str, Any]
) -> set[tuple[str, ...]]:
    """The ``mismatches[i]`` paths a rerun diff skips because the committed
    report predates issue #11889's terminal evidence.

    A report predates it when none of its both-named ``device.unmatched``
    entries carries ``terminal_nets``. On every such entry the fresh report
    then has a new ``description``, and ``details`` keys the committed one
    never had -- the rule ``rerun_lvs_report`` already applies to the
    fold-lineage evidence issue #9208 added: the whole ``details`` where the
    committed entry's is ``null`` and the fresh one holds nothing a build
    before this issue did not write (its own keys, or the lineage's -- a
    report predating both has ``null`` there, and a diff stopped at a
    ``null`` parent never reaches the keys it could skip), each key
    otherwise. A committed report that carries the evidence on any entry
    excludes nothing, so a changed terminal net or differing terminal is
    compared like any other field. The paths are concrete, one per fresh
    entry, because the shared diff rejects list wildcards; a length mismatch
    between the two lists drifts as a whole anyway and excludes nothing.
    """
    committed_mismatches = committed.get("mismatches")
    fresh_mismatches = fresh.get("mismatches")
    if not (
        isinstance(committed_mismatches, list)
        and isinstance(fresh_mismatches, list)
        and len(committed_mismatches) == len(fresh_mismatches)
    ):
        return set()
    if any(
        TERMINAL_NETS in (_details_of(entry) or {})
        for entry in committed_mismatches
        if _both_named(entry)
    ):
        return set()
    exclude: set[tuple[str, ...]] = set()
    for index, (committed_entry, fresh_entry) in enumerate(
        zip(committed_mismatches, fresh_mismatches, strict=True)
    ):
        if not (_both_named(committed_entry) and _both_named(fresh_entry)):
            continue
        exclude.add(("mismatches", str(index), "description"))
        details = _details_of(fresh_entry) or {}
        keys = set(_DETAILS_KEYS) & set(details)
        if not keys:
            continue
        if (
            set(details) <= keys | set(_COMBINE_LINEAGE_DETAILS)
            and _details_of(committed_entry) is None
        ):
            exclude.add(("mismatches", str(index), "details"))
        else:
            exclude.update(
                ("mismatches", str(index), "details", key) for key in sorted(keys)
            )
    return exclude
