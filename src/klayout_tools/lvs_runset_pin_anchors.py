"""``options.anchor_top_level_pins`` on ``"klayout-runset"`` (issue #11984).

The ``"klayout"`` engine anchors top-level pin names with
``NetlistComparer.same_nets`` (issue #2692) because the comparer pairs nets
by topology and never by pin name. A foundry runset's stock ``compare`` has
the same gap with nothing to close it: a circuit with two interchangeable
halves -- two identical devices whose gate labels are exchanged -- reports
``match`` with the two pins crossed in ``net_correspondence``. With the
option on, this engine reaches the same hook through the include-and-extend
wrapper of :mod:`klayout_tools.lvs_runset_name_binding` (no foundry file is
copied or patched): the wrapper's ``compare`` binds, with ``same_nets!``, the
layout net each top-level pin lands on to the reference net of the
same-named pin -- for every pin name declared on both sides, in every
same-named pair of top circuits -- records what it bound, and calls the
foundry compare. ``status`` is therefore still the foundry compare's own
answer, to pins it could not exchange.

The runset silently ignores a ``same_nets!`` it cannot resolve, so the
wrapper resolves every pin itself and records the ones it could not bind (a
name two pins share on one side, a repeated-label family ``BASE``/``BASE$1``,
a pin that resolves to no net); :func:`pin_anchor_findings` turns the record
into the report's disclosures, and :func:`pin_anchoring_block` states whether
anchoring ran and how many pins it held -- the ``"klayout"`` engine's own
block (issue #8197).

Without the option the request is unchanged, but the report still discloses
a crossed pairing the compare accepted (:func:`crossed_pin_findings`): a
top-level pin paired with a reference pin of another name although both names
are declared on both sides. An intact layout pairs every pin with its own
name, so a true match gains nothing.

Subcircuit pins are not anchored, as on the ``"klayout"`` engine: the
comparer already pairs an instance's pins through its parent.
"""

from __future__ import annotations

import json
import os
from operator import itemgetter
from typing import Any, NamedTuple

from .lvs_base import CATEGORY_TOPOLOGY_TOP_LEVEL_PINS_ANCHORED, LvsError
from .lvs_mismatch import _mismatch
from .lvs_runset_findings import _paired_ok
from .lvs_runset_name_binding import legacy_stock_mode_excludes

#: The request option, shared with the ``"klayout"`` engine (issue #2692).
ANCHOR_OPTION = "anchor_top_level_pins"

#: ``mismatches[].category`` of a top-level pin pair the compare matched
#: under two different names although both are declared on both sides.
CATEGORY_PINS_CROSSED = "topology.top_level_pins_crossed"

#: ``mismatches[].category`` of a pin name declared on both sides that the
#: wrapper could not bind; ``details.reason`` says why.
CATEGORY_PIN_UNBOUND = "topology.top_level_pin_unbound"

#: The JSON file the wrapper writes into the run directory (the application's
#: working directory) with the pins it anchored and those it could not.
PIN_ANCHORS_RECORD = "top_level_pin_anchors.json"

#: How many anchored pin names the disclosure lists before truncating: the
#: ``"klayout"`` engine's own limit (``lvs_pin_anchors``).
_ANCHORED_PIN_SAMPLE_LIMIT = 20

#: The body of the comparison wrapper's ``compare``, run before the foundry
#: compare; ``%(record)s`` is :data:`PIN_ANCHORS_RECORD`. Names are folded to
#: upper case, the ``"klayout"`` engine's rule: the layout side is
#: case-sensitive and the SPICE side is not, so folding is what lets a layout
#: pin line up with its reference counterpart at all.
_SECTION = """  anchored = []
  unbound = []
  families = lambda do |named|
    grouped = Hash.new { |h, k| h[k] = {} }
    named.each_key { |name| grouped[name.sub(/\\$\\d+\\z/, "")][name] = true }
    grouped.select { |_, members| members.size > 1 }.keys
  end
  netlist.top_circuits.each do |layout_circuit|
    reference_circuit = schematic.circuit_by_name(layout_circuit.name)
    next if reference_circuit.nil?
    named = [layout_circuit, reference_circuit].map do |circuit|
      pins = Hash.new { |h, k| h[k] = [] }
      circuit.each_pin do |pin|
        name = pin.name.to_s.upcase
        pins[name] << pin unless name.empty?
      end
      pins
    end
    (layout_pins, reference_pins) = named
    skip = (families.call(layout_pins) + families.call(reference_pins)).uniq
    (layout_pins.keys & reference_pins.keys).sort.each do |name|
      if skip.include?(name.sub(/\\$\\d+\\z/, ""))
        unbound << [layout_circuit.name, name, "repeated_label_family"]
        next
      end
      layout_same, reference_same = layout_pins[name], reference_pins[name]
      if layout_same.size != 1 || reference_same.size != 1
        unbound << [layout_circuit.name, name, "ambiguous_pin_name"]
        next
      end
      net = layout_circuit.net_for_pin(layout_same[0].id)
      ref_net = reference_circuit.net_for_pin(reference_same[0].id)
      if net.nil? || ref_net.nil?
        side = net.nil? ? "layout" : "reference"
        unbound << [layout_circuit.name, name, side + "_pin_netless"]
        next
      end
      same_nets!(layout_circuit, net, reference_circuit, ref_net)
      anchored << [layout_circuit.name, name]
    end
  end
  File.write(%(record)s, JSON.generate({"anchored" => anchored, "unbound" => unbound}))
"""

_UNBOUND_REASONS = {
    "ambiguous_pin_name": "two pins of one circuit carry this name",
    "repeated_label_family": (
        "it belongs to a repeated-label family (BASE, BASE$1, ...) whose $k "
        "numbering follows extractor order"
    ),
    "layout_pin_netless": "the layout pin resolves to no net",
    "reference_pin_netless": "the reference pin resolves to no net",
}


class PinAnchors(NamedTuple):
    """What an anchored run's wrapper bound: ``anchored`` rows ``{"circuit",
    "pin"}`` and ``unbound`` rows ``{"circuit", "pin", "reason"}``, each sorted
    by ``(circuit, pin)``, and whether anchoring was on at all. ``enabled``
    false is the stock path -- no wrapper ran, nothing was read -- whose
    :meth:`findings` is empty and whose :meth:`block` says so."""

    enabled: bool
    anchored: list[dict[str, str]]
    unbound: list[dict[str, str]]

    def findings(self) -> list[dict[str, Any]]:
        """The disclosures of an anchored run: one
        :data:`CATEGORY_TOPOLOGY_TOP_LEVEL_PINS_ANCHORED` warning per top
        circuit whose pins were anchored (the ``"klayout"`` engine's own
        entry, issue #2692), and one :data:`CATEGORY_PIN_UNBOUND` warning per
        pin name declared on both sides that could not be bound. All
        warnings: anchoring only removes a degree of freedom from the
        compare, so none of these moves ``status``."""
        if not self.enabled:
            return []
        by_circuit: dict[str, list[str]] = {}
        for row in self.anchored:
            by_circuit.setdefault(row["circuit"], []).append(row["pin"])
        findings: list[dict[str, Any]] = []
        for circuit, members in sorted(by_circuit.items()):
            pins = sorted(members)
            sample = pins[:_ANCHORED_PIN_SAMPLE_LIMIT]
            findings.append(
                _mismatch(
                    CATEGORY_TOPOLOGY_TOP_LEVEL_PINS_ANCHORED,
                    "warning",
                    f"{len(pins)} top-level pin name(s) declared on both sides of "
                    f"circuit {circuit!r} were anchored by name before the runset "
                    "compared (options.anchor_top_level_pins): each one's layout "
                    "net is asserted to match the reference net of the same-named "
                    "pin, which the runset's own topology-only net pairing does "
                    "not otherwise require -- a swap between two pins of identical "
                    "topology now reads mismatch instead of match (docs/cli/lvs.md, "
                    '"klayout-runset")',
                    "both",
                    details={
                        "pins": sample,
                        "pin_count": len(pins),
                        "pins_truncated": len(sample) < len(pins),
                    },
                    circuit={"layout": circuit, "reference": circuit},
                )
            )
        for row in self.unbound:
            circuit, pin = row["circuit"], row["pin"]
            why = _UNBOUND_REASONS.get(row["reason"], row["reason"])
            findings.append(
                _mismatch(
                    CATEGORY_PIN_UNBOUND,
                    "warning",
                    f"top-level pin {pin!r} of circuit {circuit!r} was not anchored "
                    f"although both sides declare it ({why}), so it stayed free to "
                    "pair by topology and a swap of it can still read match "
                    '(docs/cli/lvs.md, "klayout-runset")',
                    "both",
                    details=dict(row),
                    circuit={"layout": circuit, "reference": circuit},
                )
            )
        return findings

    def block(self) -> dict[str, Any]:
        """The report's ``top_level_pin_anchoring`` block (issue #8197): the
        option as requested, and how many pins the wrapper bound -- ``0`` when
        enabled but no top-level pin name is declared on both sides."""
        return {"enabled": self.enabled, "anchored_pin_count": len(self.anchored)}


def parse_anchor_top_level_pins(options: dict[str, Any]) -> bool:
    """Whether anchoring was opted into; the option must be a boolean. No
    form-dependent default applies on this engine, so omitted is ``False``."""
    value = options.get(ANCHOR_OPTION, False)
    if not isinstance(value, bool):
        raise LvsError(
            f"options.{ANCHOR_OPTION} must be a boolean -- true to "
            "anchor every top-level pin name declared on both sides by name "
            "before the runset compares, false to compare on topology alone"
        )
    return value


def pin_anchor_section(enabled: bool) -> str:
    """Ruby for the comparison wrapper's ``compare``, or ``""`` when
    anchoring is off so the deck runs as installed."""
    if not enabled:
        return ""
    return _SECTION % {"record": json.dumps(PIN_ANCHORS_RECORD)}


def read_pin_anchors(work_dir: str, enabled: bool) -> PinAnchors:
    """The wrapper's record as :class:`PinAnchors`; an empty, disabled one
    when ``enabled`` is false (no wrapper ran). :class:`LvsError` when the
    wrapper ran for the anchors but left no readable record -- the deck never
    reached its ``compare``, so no pin was anchored, and a silent "nothing was
    bound" is not an answer."""
    if not enabled:
        return PinAnchors(False, [], [])
    path = os.path.join(work_dir, PIN_ANCHORS_RECORD)
    by_name = itemgetter("circuit", "pin")
    try:
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
        anchored = [
            {"circuit": circuit, "pin": pin} for circuit, pin in record["anchored"]
        ]
        unbound = [
            {"circuit": circuit, "pin": pin, "reason": reason}
            for circuit, pin, reason in record["unbound"]
        ]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise LvsError(
            "the runset ran behind klt's top-level pin anchor wrapper but left "
            f"no usable record of the pins it anchored ({path}: {exc})"
        ) from exc
    return PinAnchors(True, sorted(anchored, key=by_name), sorted(unbound, key=by_name))


def crossed_pin_findings(xref: Any) -> list[dict[str, Any]]:
    """One :data:`CATEGORY_PINS_CROSSED` warning per top-level pin pair the
    compare matched under two different names although both names are
    declared on both sides -- the shape a swapped symmetric port leaves in
    the cross-reference. Only circuit pairs whose layout circuit is a top
    are read, and only pairs graded matched: an unmatched pin is already a
    ``pin.unmatched`` finding. ``[]`` for an intact compare."""
    layout_netlist = xref.netlist_a()
    tops = (
        {circuit.name for circuit in layout_netlist.top_circuits()}
        if layout_netlist is not None
        else set()
    )
    findings: list[dict[str, Any]] = []
    for cp in xref.each_circuit_pair():
        first, second = cp.first(), cp.second()
        if first is None or second is None or first.name not in tops:
            continue
        layout_names = {(pin.name() or "").upper() for pin in first.each_pin()}
        reference_names = {(pin.name() or "").upper() for pin in second.each_pin()}
        for pair in xref.each_pin_pair(cp):
            p1, p2 = pair.first(), pair.second()
            if p1 is None or p2 is None or not _paired_ok(pair):
                continue
            layout_name, reference_name = p1.name(), p2.name()
            if layout_name.upper() == reference_name.upper():
                continue
            if (
                layout_name.upper() in reference_names
                and reference_name.upper() in layout_names
            ):
                findings.append(
                    _mismatch(
                        CATEGORY_PINS_CROSSED,
                        "warning",
                        f"layout top-level pin {layout_name!r} was paired with "
                        f"reference pin {reference_name!r} of circuit "
                        f"{first.name!r}, although both names are declared on "
                        "both sides: the runset's compare pairs nets by "
                        "topology, never by pin name, so two pins of identical "
                        "topology are interchangeable and a swap between them "
                        "reads match. Set options.anchor_top_level_pins: true "
                        "to hold each pin to its name (docs/cli/lvs.md, "
                        '"klayout-runset")',
                        "both",
                        net={"layout": layout_name, "reference": reference_name},
                        circuit={"layout": first.name, "reference": second.name},
                    )
                )
    return findings


def pin_anchor_rerun_excludes(
    committed: dict[str, Any], fresh: dict[str, Any]
) -> set[tuple[str, ...]]:
    """The paths a ``--check --rerun`` diff skips because the committed
    ``klayout-runset`` report predates issue #11984's crossed-pin
    disclosure: such a report carries no ``top_level_pin_anchoring`` block
    (the block itself ``rerun_lvs_report`` already skips for a report that
    lacks it). The fresh rerun of a swapped layout then lists
    :data:`CATEGORY_PINS_CROSSED` warnings the committed one never could.
    Only when removing exactly those entries makes the two ``mismatches``
    lists and ``category_counts`` equal -- the disclosure is the whole
    difference -- are ``mismatches``, ``mismatch_count`` and
    ``category_counts`` skipped; any other difference is compared as
    before, and a committed report that carries the block excludes nothing."""
    if (
        committed.get("engine") != "klayout-runset"
        or "top_level_pin_anchoring" in committed
    ):
        return set()
    fresh_mismatches = fresh.get("mismatches")
    committed_mismatches = committed.get("mismatches")
    if not isinstance(fresh_mismatches, list) or not isinstance(
        committed_mismatches, list
    ):
        return set()
    without = [
        entry
        for entry in fresh_mismatches
        if not (
            isinstance(entry, dict) and entry.get("category") == CATEGORY_PINS_CROSSED
        )
    ]
    if without != committed_mismatches:
        return set()
    fresh_counts = fresh.get("category_counts")
    if isinstance(fresh_counts, dict):
        fresh_counts = {
            k: v for k, v in fresh_counts.items() if k != CATEGORY_PINS_CROSSED
        }
    if fresh_counts != committed.get("category_counts"):
        return set()
    return {("mismatches",), ("mismatch_count",), ("category_counts",)}


def runset_rerun_excludes(
    committed: dict[str, Any], fresh: dict[str, Any]
) -> set[tuple[str, ...]]:
    """Every ``--check --rerun`` exclusion owed to the age of a committed
    ``klayout-runset`` report: one written before name binding (#8560) and one
    written before the crossed-pin disclosure (#11984)."""
    return legacy_stock_mode_excludes(committed, fresh) | pin_anchor_rerun_excludes(
        committed, fresh
    )
