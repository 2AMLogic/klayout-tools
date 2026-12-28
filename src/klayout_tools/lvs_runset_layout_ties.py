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

Two rules keep a typo or a wrong assertion visible rather than silent, both
raised after the runset ran and before its database is graded: a net name
that resolves in no circuit of the extracted layout netlist, and a pair no
tap device bridges anywhere. The request cannot join arbitrary layout nets or
hide a real open: nothing is joined that a tap device does not already
connect, and a tap no asserted pair covers is left for the compare to report.

:mod:`klayout_tools.lvs_layout_short_nets` is the ``klayout`` engine's own
hint of that name (an unconditional in-memory join); this module imports its
category and nothing else.
"""

from __future__ import annotations

import json
import os
from typing import Any, NamedTuple

from .lvs_base import LvsError
from .lvs_layout_short_nets import CATEGORY_HINTS_LAYOUT_SHORT_NETS_APPLIED

#: The JSON file the wrapper reads from the run directory (the application's
#: working directory) and the one it writes there with the ties it applied
#: and those it could not.
LAYOUT_TIES_INPUT = "layout_ties_input.json"
LAYOUT_TIES_RECORD = "layout_ties.json"

#: ``provenance.runset.comparison_mode`` once a layout tie ran: the deck was
#: included, unmodified, behind a klt wrapper (the name-binding overlay's own
#: value, :mod:`klayout_tools.lvs_runset_name_binding`).
COMPARISON_MODE_OVERLAY = "foundry_runset_plus_overlay"

#: The body of the comparison wrapper's ``compare``: run before the foundry
#: compare, with ``%(input)s`` and ``%(record)s`` the two file names above.
#: Nets are compared by ``cluster_id`` -- the Ruby binding compares wrapper
#: objects, not the nets they hold. A name carried by two nets of one circuit
#: is left to the compare and recorded, not guessed.
_SECTION = """  ties = JSON.parse(File.read(%(input)s))
  applied = []
  failed = []
  # Which names the netlist carries, read before any join folds a body net.
  seen = {}
  netlist.each_circuit do |circuit|
    ties["pairs"].each do |pair|
      pair.each do |name|
        seen[name] = true unless circuit.net_by_name(name).nil?
      end
    end
  end
  ties["pairs"].each do |pair|
    pair.each do |name|
      failed << [nil, pair, "net_not_found", name] unless seen[name]
    end
  end
  netlist.each_circuit do |circuit|
    ties["pairs"].each do |pair|
      found = pair.map { |name| circuit.nets_by_name(name) }
      if found.any? { |nets| nets.size != 1 }
        if found.any? { |nets| nets.size > 1 }
          failed << [circuit.name, pair, "ambiguous_layout_net"]
        end
        next
      end
      rail = found[0][0]
      body = found[1][0]
      ids = [rail.cluster_id, body.cluster_id]
      bridges = []
      circuit.each_device do |device|
        cls = device.device_class
        next unless cls.is_a?(RBA::DeviceClassResistor) &&
          cls.terminal_definitions.size == 2
        dids = cls.terminal_definitions.map { |t| device.net_for_terminal(t.id) }
        next unless dids.all? { |n| !n.nil? }
        dids = dids.map { |n| n.cluster_id }
        if dids.uniq.size == 2 && ids.include?(dids[0]) && ids.include?(dids[1])
          bridges << [device, cls.name]
        end
      end
      if bridges.empty?
        failed << [circuit.name, pair, "no_tap_device"]
        next
      end
      taps = {}
      bridges.each do |device, name|
        circuit.remove_device(device)
        taps[name] = (taps[name] || 0) + 1
      end
      circuit.join_nets(rail, body)
      rail.name = pair[0]
      rail.each_pin do |ref|
        pin = ref.pin
        circuit.rename_pin(pin.id, pair[0]) if pin.name != pair[0]
      end
      applied << [circuit.name, pair, taps]
    end
  end
  File.write(%(record)s, JSON.generate({"applied" => applied, "failed" => failed}))
"""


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


def parse_layout_ties(hints: Any, engine: str) -> list[list[str]]:
    """The ``hints.layout_short_nets.nets`` groups a ``klayout-runset`` request
    may carry, or ``[]`` without the hint (issue #11557).

    ``layout_short_nets`` must be an object whose only key is a non-empty
    ``nets`` list; every other shape is a request error, raised before the
    runset is launched.
    """
    if not isinstance(hints, dict) or "layout_short_nets" not in hints:
        return []
    spec = hints["layout_short_nets"]
    if not isinstance(spec, dict):
        raise LvsError(
            "hints.layout_short_nets must be a JSON object with a 'nets' key"
        )
    for key in sorted(str(key) for key in spec if key != "nets"):
        raise LvsError(
            f"hints.layout_short_nets.{key} is not supported by engine "
            f"{engine!r} -- only nets is accepted here (see docs/cli/lvs.md, "
            '"klayout-runset")'
        )
    nets = spec.get("nets")
    if not isinstance(nets, list) or not nets:
        raise LvsError(
            "hints.layout_short_nets must declare a non-empty 'nets' key "
            "(layout net-name groups to merge)"
        )
    return validated_tie_groups(nets)


def hints_echo(
    net_ties_echo: dict[str, Any], groups: list[list[str]]
) -> dict[str, Any]:
    """The report's top-level ``hints`` echo: the request's own
    ``short_nets.nets`` (``net_ties_echo``, the reference-tie echo) and
    ``layout_short_nets.nets`` groups as given, replayed by ``--check
    --rerun``; ``{}`` when the request declared neither."""
    hints: dict[str, Any] = dict(net_ties_echo.get("hints") or {})
    if groups:
        hints["layout_short_nets"] = {"nets": [list(g) for g in groups]}
    return {"hints": hints} if hints else {}


def layout_tie_section(work_dir: str, groups: list[list[str]]) -> str:
    """Ruby for the comparison wrapper's ``compare``, or ``""`` without a
    hint. The pairs the wrapper reads are written into ``work_dir``, the
    application's working directory."""
    if not groups:
        return ""
    with open(os.path.join(work_dir, LAYOUT_TIES_INPUT), "w", encoding="utf-8") as h:
        json.dump({"pairs": tie_pairs(groups)}, h)
    return _SECTION % {
        "input": json.dumps(LAYOUT_TIES_INPUT),
        "record": json.dumps(LAYOUT_TIES_RECORD),
    }


def read_layout_ties(work_dir: str, groups: list[list[str]]) -> LayoutTies:
    """The wrapper's record as :class:`LayoutTies`, or :class:`LvsError`
    naming the net or the pair when a name resolved in no circuit or no tap
    bridged a pair anywhere. ``groups`` empty is the no-hint case."""
    if not groups:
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
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise LvsError(
            "the layout-tie overlay left no usable record of the ties it "
            f"applied ({path}: {exc})"
        ) from exc
    applied_pairs = {tuple(row["members"]) for row in applied}
    for row in failed:
        if row[2] == "net_not_found":
            raise LvsError(
                f"hints.layout_short_nets.nets: layout net {row[3]!r} in group "
                f"{list(row[1])!r} names no net of the extracted layout netlist"
            )
    for pair in tie_pairs(groups):
        if tuple(pair) in applied_pairs:
            continue
        ambiguous = next(
            (
                row
                for row in failed
                if row[1] == pair and row[2] == "ambiguous_layout_net"
            ),
            None,
        )
        if ambiguous is not None:
            raise LvsError(
                f"hints.layout_short_nets.nets: a net of group {pair!r} is carried "
                f"by more than one net of layout circuit {ambiguous[0]!r}, so the "
                "tie names no single net -- the tie was not applied"
            )
        raise LvsError(
            f"hints.layout_short_nets.nets: no tap device (a two-terminal "
            f"resistor-class device) bridges layout nets {pair[0]!r} and "
            f"{pair[1]!r} in any circuit of the extracted layout netlist "
            "-- the tie was not applied; name the rail and the body net a "
            "tap cell connects"
        )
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
