"""Join gate-level port aliases and prune power-only circuits before LVS."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from .lvs_base import (
    CATEGORY_TOPOLOGY_POWER_ONLY_PRUNED,
    CATEGORY_TOPOLOGY_REFERENCE_PORT_ALIAS_JOINED,
)
from .lvs_combine import _purge_emptied_nets
from .lvs_gate_level import _gate_level_power_pin_names, _is_power_only_circuit
from .lvs_mismatch import _mismatch


def _apply_gate_level_port_aliases(
    port_aliases: Mapping[str, Mapping[str, str]],
    reference_netlist: Any,
) -> list[dict[str, Any]]:
    """Join a reference-side port's net onto its ``assign``-alias target's
    net, for every module a ``reference.form: "gate-level-verilog"``
    conversion carried a port-to-port (or port-to-internal-net) alias for
    (issue #2021, the other half of issue #1994's 77 false LVS errors).

    **The gap this closes.** ``convert_gate_level_verilog`` resolves an
    ``assign <alias> = <target>;`` statement transparently for every
    *instance* connection (see ``verilog_netlist.py``'s own docstring), but
    never for a module's own declared port list -- a ``.SUBCKT`` boundary
    pin whose only Verilog-level connection was an ``assign`` is emitted as
    its own pin, with nothing inside the body ever referencing its name
    (every instance that would have used it was rewritten to the alias's
    *target* instead). Reading that SPICE back with ``NetlistSpiceReader``
    creates exactly the isolated, zero-device/zero-terminal net that
    implies, which ``NetlistComparer`` then reports as an unmatched pin/net
    even when the layout is completely correct -- gate-level Verilog
    routinely carries a port-to-port alias like ``assign dbg_uart_byte[i] =
    rx_byte[i];``, where the layout has exactly one physical net serving
    both names.

    **Fix, applied here rather than in the SPICE text.** SPICE has no
    pin-alias primitive, and repeating one net name across two ``.SUBCKT``
    header positions would just drop the other, distinct declared name --
    so this runs *after* ``NetlistSpiceReader`` has built the real
    ``kdb.Circuit``/``kdb.Net``/``kdb.Pin`` objects, using
    ``Circuit.connect_pin()`` to move the alias port's declared pin onto its
    canonical target's net. Deliberately not ``Circuit.join_nets()``: that
    method merges the two nets' *pins* into one (renamed to a
    comma-joined string), which loses the alias port's own name entirely --
    verified directly against a real ``kdb.Netlist`` in this issue's own
    investigation. ``connect_pin`` instead leaves both declared pins in
    place, each still individually named, now both pointing at the same
    net -- the exact "one net, two named pins" shape a correctly-wired
    layout already has, so the two sides compare cleanly on both the
    pin-name match and the net match. The alias port's now-disconnected
    original net (zero terminals, zero pins, zero subcircuit pins once its
    pin is moved off it) is left for :func:`_purge_emptied_nets` to remove,
    exactly like every other emptied net this module already cleans up.

    ``port_aliases`` is
    :func:`klayout_tools.verilog_netlist.collect_gate_level_port_aliases`'s
    own return shape, ``{<module name>: {<alias port>: <canonical net>}}``
    -- every module ``read_reference_netlist`` parsed with at least one
    port-to-port/port-to-net alias, empty (the common case) for every
    reference this fix does not apply to.

    A multi-hop alias chain (``assign c = b; assign b = a;``) collapses
    every alias port for one canonical target into a single
    :func:`_mismatch` entry and is applied correctly regardless of
    dict-iteration order: every alias in a group is looked up and moved
    onto the *same*, already-resolved ``canonical_net`` object, never
    re-resolved by name after an earlier move in the same group could have
    changed what that name refers to.

    Never raises: a module name that does not resolve to a circuit in
    ``reference_netlist``, or an alias/canonical port name that does not
    resolve to a net inside that circuit (should not happen in practice --
    the mapping was derived from the exact same parse
    ``convert_gate_level_verilog`` used to build the SPICE this netlist was
    read from -- but this is an internal consistency hook, not a
    caller-facing contract like ``hints.same_nets``), is silently skipped
    rather than treated as a request error.

    Returns one ``severity: "warning"``
    :data:`CATEGORY_TOPOLOGY_REFERENCE_PORT_ALIAS_JOINED` entry per joined
    canonical net (naming every alias port folded into it), so a
    ``"match"`` reached this way stays auditable -- the same disclosure
    discipline :func:`_apply_reference_device_bulk`/
    :func:`_apply_reference_placeholder_values` follow for their own
    reference-side fixups. Empty when ``port_aliases`` is empty (the common
    case).
    """

    entries: list[dict[str, Any]] = []
    for module_name in sorted(port_aliases):
        aliases = port_aliases[module_name]
        if not aliases:
            continue
        circuit = reference_netlist.circuit_by_name(module_name)
        if circuit is None:
            continue
        entries.extend(_join_circuit_port_aliases(module_name, circuit, aliases))
    if entries:
        _purge_emptied_nets(reference_netlist)
    return entries


def _join_circuit_port_aliases(
    module_name: str, circuit: Any, aliases: Mapping[str, str]
) -> list[dict[str, Any]]:
    """Connect alias pins in one circuit and report each joined group."""
    entries: list[dict[str, Any]] = []
    # Join every alias of a canonical target in the same pass.
    groups: dict[str, list[str]] = {}
    for alias_name, canonical_name in sorted(aliases.items()):
        if alias_name == canonical_name:
            continue
        groups.setdefault(canonical_name, []).append(alias_name)
    for canonical_name in sorted(groups):
        alias_names = groups[canonical_name]
        canonical_net = circuit.net_by_name(canonical_name)
        if canonical_net is None:
            continue
        joined: list[str] = []
        for alias_name in alias_names:
            alias_pin = circuit.pin_by_name(alias_name)
            alias_net = circuit.net_by_name(alias_name)
            if alias_pin is None or alias_net is None or alias_net is canonical_net:
                continue
            circuit.connect_pin(alias_pin, canonical_net)
            joined.append(alias_name)
        if not joined:
            continue
        entries.append(
            _mismatch(
                CATEGORY_TOPOLOGY_REFERENCE_PORT_ALIAS_JOINED,
                "warning",
                f"reference circuit '{module_name}' declared port(s) "
                f"{', '.join(sorted(joined))} via a plain 'assign "
                f"<port> = ...;' alias (request.reference.form: "
                f'"gate-level-verilog") -- joined onto the same net as '
                f"'{canonical_name}' before comparing, matching a "
                f"layout with a single physical net for these names, "
                f"instead of reporting them as unmatched (see "
                f"docs/cli/lvs.md, "
                '"topology.reference_port_alias_joined")',
                "reference",
                circuit={"layout": None, "reference": module_name},
                details={
                    "canonical_net": canonical_name,
                    "aliased_ports": sorted(joined),
                },
            )
        )
    return entries


def _purge_named_circuits(netlist: Any, removed_names: Sequence[str]) -> None:
    """Remove every circuit named in ``removed_names`` from ``netlist``,
    along with every subcircuit instance of it, then purge any net left
    empty as a result -- the mechanical removal step shared by the
    layout-side and reference-side halves of
    :func:`_prune_power_only_circuits` (issues #1622, #2244). A no-op for an
    empty ``removed_names``.

    Every instance of a to-be-removed circuit type must be detached first --
    ``Netlist.purge_circuit`` refuses (leaves a dangling reference behind)
    if the circuit still has callers.
    """
    removed_set = set(removed_names)
    if not removed_set:
        return
    for circuit in list(netlist.each_circuit()):
        for sub in list(circuit.each_subcircuit()):
            ref = sub.circuit_ref()
            if ref is not None and ref.name in removed_set:
                circuit.remove_subcircuit(sub)
    for name in removed_names:
        target = netlist.circuit_by_name(name)
        if target is not None:
            netlist.purge_circuit(target)
    # Issue #500's precedent: a net left with no terminals/pins/subcircuit
    # pins once its only connection (the just-removed instance) is gone is
    # not part of the netlist's topology by any definition -- see
    # `_purge_emptied_nets`'s own docstring.
    _purge_emptied_nets(netlist)


def _reference_power_only_masters(
    reference_netlist: Any,
    library_pin_orders: Mapping[str, list[str]] | None,
    power_pin_names: frozenset[str] | None,
    *,
    keep_circuit: Any | None = None,
) -> list[str]:
    """The sorted names of every circuit in ``reference_netlist`` that is a
    power-only library master -- the reference-side counterpart to
    :func:`_is_power_only_circuit` (issue #2244).

    **Cannot reuse `_is_power_only_circuit` directly.** That function
    classifies a circuit by its *own* declared pins, which is correct for a
    layout-side abstraction (whose declared pin list is the real PDK pin
    order, e.g. ``klt extract --abstract-cells``' output) but wrong for a
    ``gate-level-verilog`` reference's own ``.SUBCKT`` stub for the same
    cell: :func:`~klayout_tools.verilog_netlist.convert_gate_level_verilog`
    only ever emits the pins the Verilog actually connects (see that
    module's "No power/ground pins" note), so a power-only master's
    reference-side stub can declare **zero** pins at all when every instance
    leaves every pin unconnected -- exactly the shape a DEF-derived
    ``write_verilog`` reference produces for a filler/tap/endcap instance
    (``library__fill_4 FILLER_0_10 ();``, an empty connection list, because
    the cell has no signal pins to connect in the first place). Zero
    declared pins is what :func:`_is_power_only_circuit` treats as "no
    evidence" and refuses to prune (the same discipline that keeps a
    genuinely unresolvable circuit from being masked).

    So this checks the *library's* full declared pin order for the same
    cell name instead -- the same ``library_pin_orders`` lookup
    :func:`_gate_level_power_pin_evidence` already performs to find which
    masters the reference instantiates at all, reused here rather than
    re-derived. A circuit qualifies when its name resolves to a library
    cell whose full declared pin order is non-empty and is a subset of
    ``power_pin_names``; ``keep_circuit`` (the caller's own resolved
    reference top circuit, when given) is excluded by identity, mirroring
    :func:`_prune_power_only_circuits`'s layout-side guard for the same
    "never prune the compare target itself" reason.

    The subset test is only as wide as ``power_pin_names``. A tap cell that
    declares fewer supplies than the fillers beside it used to narrow that
    universe to its own pins and leave the fillers here, unpruned (issue
    #10160); the derivation now counts those masters together -- see
    :func:`~klayout_tools.lvs_gate_level._pins_declared_by_every_master`.
    """
    if not library_pin_orders or not power_pin_names:
        return []
    by_upper_name = {
        str(cell).upper(): pins for cell, pins in library_pin_orders.items()
    }
    names: set[str] = set()
    for circuit in reference_netlist.each_circuit():
        if circuit == keep_circuit:
            continue
        pins = by_upper_name.get(str(circuit.name).upper())
        if not pins:
            continue
        pin_set = {pin.upper() for pin in pins if pin}
        if pin_set and pin_set <= power_pin_names:
            names.add(str(circuit.name))
    return sorted(names)


def _power_only_pruned_mismatch(
    removed_layout_names: Sequence[str], removed_reference_names: Sequence[str]
) -> dict[str, Any]:
    """Build the single ``topology.power_only_pruned`` disclosure for
    :func:`_prune_power_only_circuits`'s layout-side removals,
    reference-side removals, or both (issue #2244) -- always exactly one
    entry regardless of how many circuits were removed or from which
    side(s), so a ``"match"`` reached this way stays auditable without the
    entry count itself becoming a second signal.
    """

    total = len(removed_layout_names) + len(removed_reference_names)
    if removed_layout_names and removed_reference_names:
        side = "both"
        description = (
            "removed circuit(s) whose every declared pin is a power/ground "
            "pin of the reference library, and every instance of them, from "
            "both the layout and the reference before comparing -- the "
            "reference itself instantiated a power-only master (e.g. a "
            "DEF-derived write_verilog filler/tap/endcap instance with no "
            f"signal connections) -- {total} circuit(s): layout "
            f"{', '.join(removed_layout_names)}; reference "
            f"{', '.join(removed_reference_names)} (see docs/cli/lvs.md, "
            '"topology.power_only_pruned")'
        )
    elif removed_layout_names:
        side = "layout"
        description = (
            "removed layout-side circuit(s) whose every declared pin is a "
            "power/ground pin of the reference library (a pin the library "
            "declares but the gate-level-Verilog reference never carries), "
            f"and every instance of them, before comparing -- {total} "
            f"circuit(s): {', '.join(removed_layout_names)} (see "
            'docs/cli/lvs.md, "topology.power_only_pruned")'
        )
    else:
        side = "reference"
        description = (
            "removed reference-side circuit(s) whose every declared pin "
            "(per the reference library's own .subckt declaration) is a "
            "power/ground pin -- the reference itself instantiated a "
            "power-only master (e.g. a DEF-derived write_verilog "
            "filler/tap/endcap instance with no signal connections) that "
            "has no counterpart on the layout side -- and every instance "
            f"of them, before comparing -- {total} circuit(s): "
            f"{', '.join(removed_reference_names)} (see docs/cli/lvs.md, "
            '"topology.power_only_pruned")'
        )
    return _mismatch(CATEGORY_TOPOLOGY_POWER_ONLY_PRUNED, "warning", description, side)


def _prune_power_only_circuits(
    layout_netlist: Any,
    reference_netlist: Any,
    library_pin_orders: Mapping[str, list[str]] | None,
    *,
    layout_keep_name: str | None = None,
    reference_keep_name: str | None = None,
    evidence_netlist: Any | None = None,
    only: frozenset[str] | None = None,
) -> dict[str, Any] | None:
    """Issue #1622 (layout side) / #2244 (reference side): remove every
    circuit whose entire declared pin list is power/ground -- a filler/
    tap-cell master, e.g. sky130's unconditionally-inserted
    ``tapvpwrvgnd_1`` tap cell (``place_and_route.py``'s ``_TAPCELL_CELLS``)
    or a ``fill_*`` row-gap filler (issue #1442) -- along with every
    subcircuit instance of it, from **whichever side(s) actually
    instantiate it** before the compare runs.

    **Why removal, not just suppressing its own mismatch report.** A
    ``klt place-and-route`` ``verilog_path`` reference conversion never
    instantiates a cell with no logic function at all (see
    ``verilog_netlist.py``'s "No power/ground pins" note), so a power-only
    layout circuit has nothing on that reference to describe it. Filtering
    the resulting finding out of ``mismatches[]`` after the fact (the
    obvious first instinct, and what a ``_build_mismatches``-level check
    would do) fixes nothing: ``status`` is always derived from
    ``compare()``'s own boolean result, never re-derived from
    ``mismatches[]`` (see this module's docstring and ``run_lvs``), so the
    verdict would stay ``"mismatch"``. It is also not the only finding --
    left in place, the *containing* circuit fails to verify too:
    ``NetlistComparer`` cannot pair the container's subcircuit-instance list
    against the other side's (one side has an extra instance the other
    cannot describe), and reports a second, consequential ``circuit could
    not be matched to a counterpart`` finding for the *container* (KLayout's
    own ``circuit_skipped`` event, both sides present). Removing the circuit
    and its instances before ``compare()`` ever runs is the only thing that
    makes the container's own comparison clean and the verdict ``"match"``.

    **Not every ``write_verilog`` consumer honors the "never instantiates a
    power-only cell" assumption** (issue #2244). A gate-level netlist
    produced by reading a routed DEF back through ``write_verilog`` (or any
    other DEF-derived netlist writer, as opposed to ``klt
    place-and-route``'s own ``verilog_path`` writer) contains a
    filler/tap/endcap instantiation line per placed physical-only component,
    each with an empty connection list (``library__fill_4 FILLER_0_10
    ();``). Read back through
    :func:`~klayout_tools.verilog_netlist.convert_gate_level_verilog`, each
    such cell type becomes its own zero-pin ``.SUBCKT`` stub on the
    *reference* side -- a power-only master the freshly-layout-pruned
    layout side can no longer match, surfacing as a ``topology`` "circuit
    could not be matched to a counterpart" error cascade (one per
    reference type, one per reference instance) stranded around an
    otherwise-clean ``power_connectivity: "match"`` verdict. This function
    therefore prunes symmetrically: a master's type and every instance of it
    are removed from the layout side, the reference side, or both,
    whichever actually instantiate it -- never just one side unconditionally.

    Mirrors the known-safe downstream workaround issue #1622 cites
    (2AMLogic/sky130-fpga issue #20: stripping a layout-side ``.SUBCKT``
    whose pin list is a non-empty subset of ``{VPWR, VGND, VPB, VNB}``, plus
    its instance lines, from the extracted SPICE netlist before calling
    ``klt lvs``) -- implemented natively here, and structurally
    (:func:`_is_power_only_circuit`/:func:`_reference_power_only_masters`'s
    pin-list checks against the power-pin universe
    :func:`_gate_level_power_pin_names` derives from the PDK library's own
    pin-order data) rather than a hardcoded, per-PDK power-pin name table or
    a cell-name glob.

    **Scoped to gate-level Verilog only** -- the caller invokes this for
    ``reference.form: "gate-level-verilog"`` and for a composite reference
    (issue #11156), where ``evidence_netlist`` (the converted Verilog alone)
    supplies the power-pin universe and ``only`` limits pruning, on both
    sides, to those upper-cased library cells: an analog block is never
    removed. That restriction is load-bearing, not caution.
    ``library_pin_orders`` (the resolved standard-cell
    library's full ``.subckt`` pin orders) exists only for that form, and
    the power-pin derivation it feeds is sound only because a
    ``gate-level-verilog`` reference is a *conversion of the same design*
    through that known library, guaranteed never to carry a power pin's
    *connection* (whether or not it emits the pin itself). A
    ``"plain-element"``/``"subckt-call"`` reference is arbitrary SPICE with
    no library behind it, so nothing there licenses calling any pin name a
    power pin -- applying an unscoped version of this masked a genuine
    unmatched signal circuit (a layout-only ``.SUBCKT`` with pins
    ``A``/``Y`` against a flat reference declaring only ``IN``/``OUT``
    vanished from the report), which
    ``test_run_lvs_power_only_pruning_is_scoped_to_gate_level_verilog``
    now guards against.

    Note this classification is broader than "filler/tap" by design: it
    also catches the other *purely* physical cells a P&R flow inserts
    without the logic netlist knowing -- decoupling capacitors, whose PDK
    pin list is supplies and well ties only -- which are equally invisible
    to a signal-only compare and equally not a topology defect. It stops
    exactly where the evidence does: a physical-only cell that declares
    any non-power pin (e.g. sky130's antenna diode, whose pin list
    includes ``DIODE``) is **not** pruned, because nothing in the data
    establishes that pin as power/ground. That is the intended direction of
    error -- an un-pruned cell costs a reported topology mismatch, a
    wrongly-pruned one masks a real defect. Every removal is named in the
    returned disclosure, so a ``"match"`` that depended on one stays
    auditable from the report alone.

    ``layout_keep_name``/``reference_keep_name`` (the caller's own
    ``layout.top``/``reference.top``, when given) are never pruned even if
    they happen to classify as power-only -- this runs before
    ``select_circuit`` resolves the actual compare targets, and removing
    the very circuit the caller asked to compare would turn a
    classification edge case into a confusing "circuit not found" error
    instead of a clean no-op. Not expected to matter in practice (a real
    design's top circuit always has genuine signal I/O), but cheap to guard
    against.

    Returns a single ``severity: "warning"`` ``mismatches[]`` entry
    (``category: "topology.power_only_pruned"``, built by
    :func:`_power_only_pruned_mismatch`) naming every circuit removed from
    every side pruned, so a ``"match"`` reached this way is never silently
    indistinguishable from one reached against either netlist's original,
    unpruned shape -- or ``None`` when nothing was power-only on either side
    (the common case, and always the case when there is no derivable
    power-pin universe, e.g. a ``reference_netlist`` with no library-cell
    circuits at all), in which case there is nothing to disclose.
    """
    power_pin_names = _gate_level_power_pin_names(
        reference_netlist if evidence_netlist is None else evidence_netlist,
        library_pin_orders,
    )
    if not power_pin_names:
        return None
    # Resolved through the netlist's own `circuit_by_name` (whatever
    # case-folding convention it applies -- e.g. a `NetlistSpiceReader`
    # netlist matches `"top"` against a circuit actually named `"TOP"`) and
    # compared by object equality -- a plain name-string comparison against
    # `circuit.name` would miss that case-folding and could let this guard
    # silently fail to protect the real top circuit. Deliberately *not*
    # `cell_index`-based (unlike `_prune_extra_top_circuits`'s own
    # object-identity check): a `kdb.Netlist` read straight from SPICE/
    # Verilog text, with no backing `kdb.Layout`, reports `cell_index == 0`
    # for every circuit -- a real, pre-existing gap in that comparison,
    # tracked separately (issue #1657) rather than fixed here (out of this
    # issue's own scope) -- so this guard uses `==`, which compares
    # correctly in that same no-Layout-backing case.
    layout_keep_circuit = (
        layout_netlist.circuit_by_name(layout_keep_name)
        if layout_keep_name is not None
        else None
    )
    removed_layout_names = sorted(
        {
            circuit.name
            for circuit in layout_netlist.each_circuit()
            if circuit != layout_keep_circuit
            and (only is None or circuit.name.upper() in only)
            and _is_power_only_circuit(circuit, power_pin_names)
        }
    )
    # Only resolved (and only matters) when there is something to guard --
    # keeps this call site usable against a lightweight `each_circuit()`-only
    # test double that does not implement `circuit_by_name` when no reference
    # top name is given (see `_reference_power_only_masters`'s own tests).
    reference_keep_circuit = (
        reference_netlist.circuit_by_name(reference_keep_name)
        if reference_keep_name is not None
        else None
    )
    removed_reference_names = _reference_power_only_masters(
        reference_netlist,
        library_pin_orders,
        power_pin_names,
        keep_circuit=reference_keep_circuit,
    )
    if only is not None:
        removed_reference_names = [
            name for name in removed_reference_names if name.upper() in only
        ]
    if not removed_layout_names and not removed_reference_names:
        return None
    _purge_named_circuits(layout_netlist, removed_layout_names)
    _purge_named_circuits(reference_netlist, removed_reference_names)
    return _power_only_pruned_mismatch(removed_layout_names, removed_reference_names)
