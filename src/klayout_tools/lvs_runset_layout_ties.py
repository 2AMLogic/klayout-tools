"""``hints.layout_short_nets`` on the ``klayout-runset`` engine (issue #11557).

A schematic that ties every body terminal to its rail -- HBT ``S``, MOS ``B``,
a poly resistor's or an inductor's substrate on ``vss``/``vdd``, no tap
instances -- could not match a layout drawing the PDK's tap cells between the
rail and the body net, which is how the PDK's own device cells are meant to be
used. The runset extracts each tap as a real two-terminal device (IHP's
``ptap1``/``ntap1``) and its compare has no tie fold, so the only route to
``match`` was a hand-derived reference carrying the tap cards -- whose report
then bound the copy, not the schematic flow's own file.

On this engine the hint is a request-side assertion of the drawn tie, applied
to the *layout* netlist immediately before the foundry compare: klt runs the
foundry runset behind a generated wrapper (the include-and-extend shape of the
name-binding overlay, :mod:`klayout_tools.lvs_runset_name_binding`, which
owns the wrapper) whose ``compare`` reads each ``[rail, body_net, ...]`` group
as ``[rail, body_net]`` pairs, removes every tap device -- a two-terminal
resistor-class device, KLayout's own typing of a well or substrate tap --
bridging the rail and a body net in a circuit where both resolve, joins the
body net into the rail, restores the rail's net and pin names, records what it
did, and calls the foundry compare. ``status`` is therefore still the foundry
compare's own answer, to a netlist the report discloses: one
``hints.layout_short_nets_applied`` warning per applied tie naming the
circuit, the nets and the tap classes removed.

A body net the layout leaves unlabelled has no name to put in a group, so
``taps`` selects ties from the extraction instead (issue #12166): each
``{"rail": ..., "device_class": ...}`` selector takes every net a tap device of
that class connects to that rail, in every circuit, as one more ``[rail,
body_net]`` tie restricted to that class. All ties of a circuit are resolved
against the netlist as extracted, before any join.

Two rules keep a typo or a wrong assertion visible rather than silent, both
raised after the runset ran and before its database is graded: a net name
that resolves in no circuit of the extracted layout netlist, and a pair no
tap device bridges anywhere. The request cannot join arbitrary layout nets or
hide a real open: nothing is joined that a tap device does not already
connect, and a tap no asserted pair covers is left for the compare to report.
A selector that no tap device answers, and ties of one circuit whose result
would depend on their order, are errors of the same kind.

:mod:`klayout_tools.lvs_layout_short_nets` is the ``klayout`` engine's own
hint of that name (an unconditional in-memory join); this module imports its
category and nothing else.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from typing import Any, NamedTuple

from .lvs_base import LvsError
from .lvs_layout_short_nets import CATEGORY_HINTS_LAYOUT_SHORT_NETS_APPLIED
from .lvs_runset_layout_ties_script import LAYOUT_TIES_SECTION

#: The keys of one ``hints.layout_short_nets.taps`` selector (issue #12166).
TAP_SELECTOR_KEYS = ("rail", "device_class")

#: The JSON file the wrapper reads from the run directory (the application's
#: working directory) and the one it writes there with the ties it applied
#: and those it could not.
LAYOUT_TIES_INPUT = "layout_ties_input.json"
LAYOUT_TIES_RECORD = "layout_ties.json"

#: ``provenance.runset.comparison_mode`` once a layout tie ran: the deck was
#: included, unmodified, behind a klt wrapper (the name-binding overlay's own
#: value, :mod:`klayout_tools.lvs_runset_name_binding`).
COMPARISON_MODE_OVERLAY = "foundry_runset_plus_overlay"


class LayoutTies(NamedTuple):
    """The ties a run applied: one :data:`CATEGORY` warning per applied
    ``(circuit, pair)`` in netlist and request order, and the same rows as
    ``{"circuit", "members", "taps"}`` (``taps``: tap class -> devices
    removed) for a caller that needs the classes without the warnings."""

    warnings: list[dict[str, Any]]
    applied: list[dict[str, Any]]


def tie_pairs(groups: list[list[str]]) -> list[list[str]]:
    """``groups`` as ``[rail, body_net]`` pairs, in request order."""
    return [[group[0], member] for group in groups for member in group[1:]]


def validated_tie_groups(nets: Any) -> list[list[str]]:
    """``hints.layout_short_nets.nets`` as plain ``[rail, body_net, ...]``
    groups, or :class:`LvsError` naming the bad group.

    Each group is two or more distinct non-empty net names (SPICE names are
    case-insensitive). A rail may lead several groups (``[["vdd", "W1"],
    ["vdd", "W2"]]``); a body net is named once -- as a body it may lead no
    group and belong to no other, since a second group naming it would make
    the join depend on group order.
    """
    groups: list[list[str]] = []
    for group in nets:
        if (
            not isinstance(group, list)
            or len(group) < 2
            or not all(isinstance(name, str) and name for name in group)
        ):
            raise LvsError(
                "hints.layout_short_nets.nets entries must be a list of two or "
                "more layout net names to merge into one net -- got "
                f"{group!r}"
            )
        if len({name.lower() for name in group}) < 2:
            raise LvsError(
                "hints.layout_short_nets.nets entries must name two or more "
                f"distinct nets (SPICE names are case-insensitive) -- got {group!r}"
            )
        groups.append(list(group))
    body_of: dict[str, list[str]] = {}
    for group in groups:
        for name in group[1:]:
            key = name.lower()
            earlier = body_of.setdefault(key, group)
            if earlier is not group:
                raise LvsError(
                    f"hints.layout_short_nets.nets: layout net {name!r} is named "
                    f"as a body net by two groups, {earlier!r} and {group!r} -- "
                    "a rail may lead several groups, but name each body net once"
                )
    for group in groups:
        owner = body_of.get(group[0].lower())
        if owner is not None and owner is not group:
            raise LvsError(
                f"hints.layout_short_nets.nets: layout net {group[0]!r} is a body "
                f"net of group {owner!r} and a rail of {group!r} -- name each "
                "net once"
            )
    return groups


def validated_tap_selectors(taps: list[Any]) -> list[dict[str, str]]:
    """``hints.layout_short_nets.taps`` as plain ``{"rail", "device_class"}``
    selectors, or :class:`LvsError` naming the bad one.

    Each is an object of exactly those two non-empty strings, and no selector
    is repeated (case-insensitively, like SPICE names).
    """
    selectors: list[dict[str, str]] = []
    seen: set[tuple[str, ...]] = set()
    for selector in taps:
        if (
            not isinstance(selector, dict)
            or set(selector) != set(TAP_SELECTOR_KEYS)
            or not all(isinstance(v, str) and v for v in selector.values())
        ):
            raise LvsError(
                "hints.layout_short_nets.taps entries must be an object with "
                "exactly the non-empty strings 'rail' and 'device_class' -- got "
                f"{selector!r}"
            )
        key = tuple(selector[name].lower() for name in TAP_SELECTOR_KEYS)
        if key in seen:
            raise LvsError(
                f"hints.layout_short_nets.taps repeats the selector {selector!r}"
            )
        seen.add(key)
        selectors.append({name: selector[name] for name in TAP_SELECTOR_KEYS})
    return selectors


def parse_tie_request(
    hints: Any, engine: str
) -> tuple[list[list[str]], list[dict[str, str]]]:
    """``(nets groups, tap selectors)`` of the ``hints.layout_short_nets`` a
    ``klayout-runset`` request may carry, each ``[]`` when not given (issues
    #11557, #12166).

    ``layout_short_nets`` must be an object holding ``nets``, ``taps`` or both
    and no other key, each a non-empty list; every other shape is a request
    error, raised before the runset is launched.
    """
    if not isinstance(hints, dict) or "layout_short_nets" not in hints:
        return [], []
    spec = hints["layout_short_nets"]
    if not isinstance(spec, dict):
        raise LvsError(
            "hints.layout_short_nets must be a JSON object with a 'nets' key "
            "and/or a 'taps' key"
        )
    for key in sorted(str(key) for key in spec if key not in ("nets", "taps")):
        raise LvsError(
            f"hints.layout_short_nets.{key} is not supported by engine "
            f"{engine!r} -- only nets and taps are accepted here (see "
            'docs/cli/lvs.md, "klayout-runset")'
        )
    for key in ("nets", "taps"):
        value = spec.get(key)
        if (key in spec or not spec) and not (isinstance(value, list) and value):
            raise LvsError(
                f"hints.layout_short_nets must declare a non-empty {key!r} key "
                "('nets': layout net-name groups to merge; 'taps': tap "
                "selectors)"
            )
    return (
        validated_tie_groups(spec.get("nets", [])),
        validated_tap_selectors(spec.get("taps", [])),
    )


def parse_layout_ties(hints: Any, engine: str) -> list[list[str]]:
    """:func:`parse_tie_request`'s ``nets`` groups alone."""
    return parse_tie_request(hints, engine)[0]


def hints_echo(
    net_ties_echo: dict[str, Any],
    groups: list[list[str]],
    selectors: Sequence[dict[str, str]] = (),
) -> dict[str, Any]:
    """The report's top-level ``hints`` echo: the request's own
    ``short_nets.nets`` (``net_ties_echo``, the reference-tie echo) and
    ``layout_short_nets`` groups and selectors as given, replayed by ``--check
    --rerun``; ``{}`` when the request declared none."""
    hints: dict[str, Any] = dict(net_ties_echo.get("hints") or {})
    ties: dict[str, Any] = {}
    if groups:
        ties["nets"] = [list(g) for g in groups]
    if selectors:
        ties["taps"] = [dict(s) for s in selectors]
    if ties:
        hints["layout_short_nets"] = ties
    return {"hints": hints} if hints else {}


def layout_tie_section(
    work_dir: str,
    groups: list[list[str]],
    selectors: Sequence[dict[str, str]] = (),
) -> str:
    """Ruby for the comparison wrapper's ``compare``, or ``""`` without a
    hint. The pairs and selectors the wrapper reads are written into
    ``work_dir``, the application's working directory."""
    if not groups and not selectors:
        return ""
    ties: dict[str, Any] = {"pairs": tie_pairs(groups)}
    if selectors:
        ties["taps"] = list(selectors)
    with open(os.path.join(work_dir, LAYOUT_TIES_INPUT), "w", encoding="utf-8") as h:
        json.dump(ties, h)
    return LAYOUT_TIES_SECTION % {
        "input": json.dumps(LAYOUT_TIES_INPUT),
        "record": json.dumps(LAYOUT_TIES_RECORD),
    }


def _raise_unapplied(
    groups: list[list[str]],
    selectors: Sequence[dict[str, str]],
    applied: list[dict[str, Any]],
    failed: list[list[Any]],
    resolved: set[int],
) -> None:
    """Raise :class:`LvsError` for the first requested tie the wrapper's
    record shows was not applied."""
    _raise_blocked(failed)  # first: a conflicted circuit applied nothing
    ambiguous = {
        json.dumps(row[1], sort_keys=True): row[0]
        for row in failed
        if row[2] == "ambiguous_layout_net"
    }
    _raise_unanswered_pairs(groups, applied, ambiguous)
    _raise_unanswered_selectors(selectors, resolved, ambiguous)


def _raise_blocked(failed: list[list[Any]]) -> None:
    """A name no circuit carries, then ties whose result depends on order."""
    for row in failed:
        if row[2] != "net_not_found":
            continue
        if isinstance(row[1], dict):
            raise LvsError(
                f"hints.layout_short_nets.taps: rail {row[3]!r} of selector "
                f"{row[1]!r} names no net of the extracted layout netlist"
            )
        raise LvsError(
            f"hints.layout_short_nets.nets: layout net {row[3]!r} in group "
            f"{list(row[1])!r} names no net of the extracted layout netlist"
        )
    for row in failed:
        if row[2] == "conflicting_ties":
            raise LvsError(
                f"hints.layout_short_nets: in layout circuit {row[0]!r} the tie "
                f"of {row[1][0]!r} to {row[1][1]!r} conflicts with another -- a "
                "body net would join two rails, or a net is both a rail and a "
                "body net -- so no tie was applied there"
            )


def _raise_unanswered_pairs(
    groups: list[list[str]],
    applied: list[dict[str, Any]],
    ambiguous: dict[str, str],
) -> None:
    """A ``nets`` pair applied in no circuit."""
    applied_pairs = {tuple(row["members"]) for row in applied}
    for pair in tie_pairs(groups):
        if tuple(pair) in applied_pairs:
            continue
        circuit = ambiguous.get(json.dumps(pair))
        if circuit is not None:
            raise LvsError(
                f"hints.layout_short_nets.nets: a net of group {pair!r} is carried "
                f"by more than one net of layout circuit {circuit!r}, so the "
                "tie names no single net -- the tie was not applied"
            )
        raise LvsError(
            f"hints.layout_short_nets.nets: no tap device (a two-terminal "
            f"resistor-class device) bridges layout nets {pair[0]!r} and "
            f"{pair[1]!r} in any circuit of the extracted layout netlist "
            "-- the tie was not applied; name the rail and the body net a "
            "tap cell connects"
        )


def _raise_unanswered_selectors(
    selectors: Sequence[dict[str, str]],
    resolved: set[int],
    ambiguous: dict[str, str],
) -> None:
    """A ``taps`` selector that found no body net in any circuit."""
    for index, selector in enumerate(selectors):
        if index in resolved:
            continue
        circuit = ambiguous.get(json.dumps(selector, sort_keys=True))
        if circuit is not None:
            raise LvsError(
                f"hints.layout_short_nets.taps: rail {selector['rail']!r} is "
                f"carried by more than one net of layout circuit {circuit!r}, so "
                "the selector names no single rail -- nothing was joined"
            )
        raise LvsError(
            f"hints.layout_short_nets.taps: no {selector['device_class']!r} tap "
            "device (a two-terminal resistor-class device of that class) "
            f"connects rail {selector['rail']!r} to another net in any circuit "
            "of the extracted layout netlist -- the selector resolved nothing "
            "and nothing was joined"
        )


def read_layout_ties(
    work_dir: str,
    groups: list[list[str]],
    selectors: Sequence[dict[str, str]] = (),
) -> LayoutTies:
    """The wrapper's record as :class:`LayoutTies`, or :class:`LvsError`
    naming the net, pair or selector when a name resolved in no circuit, no
    tap answered a pair or selector anywhere, or ties conflicted. ``groups``
    and ``selectors`` both empty is the no-hint case."""
    if not groups and not selectors:
        return LayoutTies([], [])
    from .lvs_mismatch import _mismatch

    path = os.path.join(work_dir, LAYOUT_TIES_RECORD)
    try:
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
        applied = [
            {"circuit": circuit, "members": list(pair), "taps": dict(taps)}
            for circuit, pair, taps in record["applied"]
        ]
        failed = [list(row) for row in record["failed"]]
        resolved = set(record["resolved"]) if selectors else set()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise LvsError(
            "the layout-tie overlay left no usable record of the ties it "
            f"applied ({path}: {exc})"
        ) from exc
    _raise_unapplied(groups, selectors, applied, failed, resolved)
    warnings = [
        _mismatch(
            CATEGORY_HINTS_LAYOUT_SHORT_NETS_APPLIED,
            "warning",
            "hints.layout_short_nets asserted a drawn tie on layout circuit "
            f"{row['circuit']!r}: removed {sum(row['taps'].values())} tap "
            f"device(s) ({row['taps']}) bridging {row['members'][0]!r} and "
            f"{row['members'][1]!r} and joined the body net into the rail "
            "before the runset compared -- this tie was asserted by the "
            "request, not read from the layout, so a 'match' reached through "
            "it does not prove the tap is drawn (see docs/cli/lvs.md, "
            "'hints.layout_short_nets_applied')",
            "layout",
            details={**row, "merged_net": row["members"][0]},
        )
        for row in applied
    ]
    return LayoutTies(warnings, applied)
