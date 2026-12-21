"""Gate-level power-pin evidence and supply-net classification for LVS."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from .lvs_net_identity import _name_or_none
from .lvs_supply_universe import _net_name_aliases, _SupplyPinUniverse


def _circuit_pin_names(circuit: Any) -> list[str]:
    """``circuit``'s declared pin names, upper-cased, skipping unnamed pins.

    Upper-cased because SPICE is case-insensitive and the two sides of the
    comparison reach this module through different readers:
    ``NetlistSpiceReader`` normalises what it reads to upper case, while
    :func:`~klayout_tools.verilog_netlist.parse_subckt_pin_orders` reports a
    library file's ``.subckt`` header verbatim. Folding both to one case is
    what lets a library pin order line up with the reference circuit read
    back from the converted SPICE (issue #1622).
    """
    each_pin = getattr(circuit, "each_pin", None)
    if not callable(each_pin):
        return []
    return [name.upper() for pin in each_pin() if (name := pin.name())]


def _reference_signal_pin_names(netlist: Any | None) -> frozenset[str] | None:
    """Every pin name declared on any circuit in ``netlist`` (upper-cased),
    or ``None`` when ``netlist`` itself is unavailable.

    Issue #1622: a ``reference.form: "gate-level-verilog"`` reference
    netlist never carries power/ground pins at all -- its conversion only
    ever emits the *signal* subset of a standard cell's real PDK pin order
    (``verilog_netlist.py``'s own "No power/ground pins" docstring note;
    see also ``docs/cli/lvs.md``'s "No power/ground pins" section). So
    every pin name that appears *anywhere* in the reference netlist is, by
    construction, a genuine **signal** pin.

    That makes this the *subtrahend* in :func:`_gate_level_power_pin_names`'s
    derivation, never a power-pin test on its own: "this pin name is absent
    from the reference" says nothing by itself, because a reference that
    never instantiates a given master says nothing at all about that
    master's pins (see that function's docstring).

    **And it is only half the guard** (issue #2076). Subtracting this set
    excludes a signal pin that *some* instance in the design connects --
    it cannot exclude one that the design's only carrier of that pin name
    leaves dangling, because then the conversion emits no pin of that name
    anywhere and this set does not contain it at all. The complementary
    half -- requiring every instantiated master to declare a pin before
    admitting it -- lives in :func:`_gate_level_power_pin_evidence`.
    """
    if netlist is None:
        return None
    each_circuit = getattr(netlist, "each_circuit", None)
    if not callable(each_circuit):
        return None
    names: set[str] = set()
    for circuit in each_circuit():
        names.update(_circuit_pin_names(circuit))
    return frozenset(names)


def _pins_declared_by_every_master(
    declared_sets: Sequence[set[str]], signal_pin_names: frozenset[str]
) -> set[str]:
    """Condition 2 of :func:`_gate_level_power_pin_evidence` over one
    library's instantiated masters: the pin names every one of them declares,
    with the *supply-only candidates* counted as one master (issue #10160).

    ``declared_sets`` holds each master's library-declared pin set (non-empty,
    upper-cased). A master is a **supply-only candidate** when the reference
    carries none of its declared pins on any circuit -- every filler, tap,
    endcap and decap a DEF-derived reference instantiates as ``cell X ();``.
    Every other master is signal-bearing.

    **Why the candidates are not intersected one by one.** A tap cell may
    declare fewer supplies than the rest of its library: gf180mcu's
    ``filltie`` declares ``VDD VSS`` beside four-pin ``fill_*``/``endcap``,
    sky130's ``tapvpwrvgnd_1`` ``VGND VPWR`` beside four-pin
    ``fill_*``/``decap_*``. Intersected on its own it cut the universe to its
    two pins, so the filler stopped being a subset of it and stayed on the
    reference side while the layout side still pruned it. The candidates
    contribute the **union** of their declared pins instead: a pin survives
    when every signal-bearing master declares it and at least one candidate
    does. A candidate still narrows the signal-bearing intersection, which
    keeps the #2076 guard for a reference with one signal-bearing shape.

    **Where it stops.** The union only ever narrows the signal-bearing
    intersection. With no signal-bearing master there is nothing to narrow --
    a union alone would admit every pin any connectionless cell declares -- so
    the plain intersection applies, as it does with no candidate. A tap cell
    that is the *only* candidate still narrows the universe to its own pins:
    the pin lists cannot separate "the tap cell omits the well ties" from "the
    filler omits ``ZN``".
    """
    signal_bearing = [pins for pins in declared_sets if pins & signal_pin_names]
    candidates = [pins for pins in declared_sets if not pins & signal_pin_names]
    if not signal_bearing or not candidates:
        return set.intersection(*declared_sets)
    joint: set[str] = set().union(*candidates)
    return set.intersection(*signal_bearing) & joint


def _gate_level_power_pin_evidence(
    reference_netlist: Any | None,
    library_pin_orders: Mapping[str, list[str]] | None,
) -> tuple[frozenset[str] | None, list[str], bool]:
    """``(power_pin_names, masters, corroborated)`` -- the derived
    power/ground pin universe (issue #1622) together with the evidence it
    rests on: the sorted names of the library cells (masters) the reference
    instantiates, and whether that evidence is genuinely cross-corroborated
    (issue #2076).

    ``power_pin_names`` is the set of pin names (upper-cased) that are
    demonstrably **power/ground** pins of this PDK's standard-cell library,
    derived from data ``run_lvs`` has already read -- or ``None`` when there
    is not enough evidence to derive one at all.

    The derivation, and why each part of it is load-bearing:

    * ``library_pin_orders`` is the standard-cell library's own
      ``.subckt`` data (see :func:`_resolve_gate_level_pin_orders`), i.e.
      each cell's **full** PDK pin order -- signal *and* power/ground.
    * :func:`~klayout_tools.verilog_netlist.convert_gate_level_verilog`
      emits, for each cell the Verilog instantiates, only the pins that
      Verilog actually connects -- structurally never a power/ground pin.

    So a pin the library declares but the conversion did not carry is a
    *candidate* power/ground pin. Two independent conditions must both hold
    before one is admitted, and the second is what issue #2076 added:

    1. **No reference circuit carries the name.**
       :func:`_reference_signal_pin_names` is subtracted, so a pin that any
       instance of any cell connects is a signal pin.
    2. **Every library cell the reference instantiates declares the name.**
       A genuine supply is declared by every standard cell in the library's
       logic set -- the conversion drops it on *all* of them, so it survives
       the intersection. A signal pin is declared by only some of them. A
       library cell that declares **zero** pins at all is no evidence and is
       skipped rather than intersected (issue #8297 -- see
       :func:`_gate_level_power_pin_evidence_detail`). The fillers and tap
       cells the reference instantiates count as **one** cell between them
       (issue #10160 -- see :func:`_pins_declared_by_every_master`).

    Condition 1 alone is the pre-#2076 rule, and it does not hold when the
    design's **only carrier of a pin name leaves that pin dangling**: CTS
    emits clock-load cells with unconnected outputs (``sky130_fd_sc_hd__inv_1
    clkload0 (.A(clknet));`` -- ``Y`` dangling), so if no other instantiated
    master declares ``Y``, the conversion emits no ``Y`` pin anywhere, the
    subtrahend is empty for it, and a signal output is admitted as a supply.
    That inflated ``power_pins``, and -- once CTS put two clock loads on two
    different leaf nets -- produced a spurious
    :data:`RULE_POWER_INCONSISTENT_PIN_NET` finding on a layout whose
    supplies were perfectly connected. Condition 2 excludes it: the
    flip-flops declare ``Q``, the clock buffers ``X``, and neither declares
    ``Y``, while all three declare the four supplies.

    These rules need no PDK-specific pin lists or cell-name patterns, such
    as the earlier fill and tap cell workaround in ``docs/cli/lvs.md``.

    Only cells instantiated in the reference supply evidence. For example,
    if the library has a flip-flop but the reference only uses buffers, treating
    the flip-flop's unused CLK/D/Q pins as supplies could prune a stray
    flip-flop from the layout and hide a missing-cell defect.

    **Where the evidence genuinely runs out, and why it is reported rather
    than guessed at.** Condition 2 is a cross-master corroboration, so it
    can only corroborate when there is more than one *genuinely distinct*
    master: a reference instantiating a single library cell -- or several
    drive-strength variants of the same one -- that leaves one of its pins
    dangling offers nothing that separates that pin from the cell's
    supplies -- both are declared identically by every instantiated master
    and carried by none. Counting *names* (``len(masters) > 1``) is not
    enough: ``mylib__inv_1``/``mylib__inv_2`` are two masters by name but
    declare the identical pin order, so their intersection is no more
    informative than either alone -- a dangling ``Y`` on both survives
    exactly as it would with only one of them instantiated. ``corroborated``
    is therefore true only when the instantiated masters' full declared pin
    sets are not all identical, i.e. there are at least two distinct
    *shapes* among them (the flip-flop's ``CLK``/``D``/``Q`` vs. the
    inverter's ``A``/``Y``, not merely two differently-named inverters).
    ``masters`` is returned alongside the universe -- and alongside
    ``corroborated`` -- precisely so a same-shape-only case is visible in
    the report (``power_connectivity.power_pins_derivation``, see
    :func:`_power_pins_derivation`) instead of being silently indistinguishable
    from a genuinely corroborated one. Narrowing further -- e.g. demanding
    that a supply be declared by every cell in the *whole* library -- was
    measured against both supported PDKs and rejected: it admits only
    ``VGND``/``VPWR`` for sky130 (9 of 437 cells omit a well tie) and only
    ``VDD``/``VSS`` for gf180mcu, dropping the well-tie pins out of the
    checked universe and out of :func:`_is_power_only_circuit`'s tap-cell
    classification -- real supply-defect coverage traded away to fix a case
    the intersection above already fixes.

    ``power_pin_names`` is ``None`` when either input is missing/unusable,
    and an empty set when nothing qualifies; :func:`_is_power_only_circuit`
    treats both as "no evidence" and prunes nothing. ``masters`` is ``[]``
    whenever the universe is ``None``, the reference instantiates no cell of
    this library at all, or every cell it instantiates declares zero pins.
    """
    return _gate_level_power_pin_evidence_detail(reference_netlist, library_pin_orders)[
        :3
    ]


def _gate_level_power_pin_evidence_detail(
    reference_netlist: Any | None,
    library_pin_orders: Mapping[str, list[str]] | None,
) -> tuple[frozenset[str] | None, list[str], bool, list[dict[str, Any]] | None]:
    """:func:`_gate_level_power_pin_evidence`'s three values plus a fourth,
    ``libraries`` (issue #2707): ``None`` when the single-library rule
    (:data:`POWER_PINS_RULE_EVERY_INSTANTIATED_MASTER`) applied, otherwise one
    record per pin-order source library the instantiated masters came from
    (:data:`POWER_PINS_RULE_EVERY_MASTER_PER_LIBRARY`).

    **The per-library rule.** Library attribution comes from
    ``library_pin_orders.cell_libraries`` (see :class:`_AttributedPinOrders`).
    When the instantiated masters span two or more libraries, the
    intersection is taken *within* each library and the results are unioned,
    then the reference's signal pins are subtracted (condition 1, which is
    library-independent). ``corroborated`` is true only when **every**
    contributing library has at least two distinct declared-pin shapes.

    **Single-master library decision (issue #2707).** A library contributing
    exactly one master (typically one SRAM macro) is *admitted* to the union,
    with ``corroborated: false`` for that library. Not admitting it would
    silently drop the power check for exactly the designs (macro-bearing
    blocks) that most need it. Admission costs little: the layout-side
    power-pin connections only report pins actually observed on layout
    instances, and a macro signal pin left dangling in the reference could
    only be mistaken for a supply -- the same disclosed limitation the
    single-library single-master case already carries. No second source of
    evidence is required; instead the per-library ``corroborated`` and the
    top-level ``reason`` name each uncorroborated library so a reader can
    discount it.

    Skip masters with zero declared pins before counting masters or grouping by
    library (issue #8297). Intersecting with an empty set would erase the supply
    evidence from every other cell. If all masters are pinless, the check
    reports that it has no evidence.

    Condition 2 is :func:`_pins_declared_by_every_master`, per library (issue
    #10160). It changes which pins are admitted, never ``masters`` or
    ``corroborated``: every master with a declared pin is still listed, and a
    supply-only candidate's pin set always differs from a signal-bearing one.
    """
    if not library_pin_orders or reference_netlist is None:
        return None, [], False, None
    signal_pin_names = _reference_signal_pin_names(reference_netlist)
    if signal_pin_names is None:
        return None, [], False, None
    # Case-folded once: library cell names are verbatim from the `.subckt`
    # header (lower case, in both supported libraries), while the reference
    # circuit names come back from `NetlistSpiceReader` upper-cased.
    by_upper_name = {
        str(cell).upper(): pins for cell, pins in library_pin_orders.items()
    }
    cell_libraries: Mapping[str, str | None] = getattr(
        library_pin_orders, "cell_libraries", {}
    )
    masters: set[str] = set()
    declared_per_master: list[set[str]] = []
    groups: dict[str | None, list[tuple[str, set[str]]]] = {}
    for circuit in reference_netlist.each_circuit():
        name = str(circuit.name).upper()
        pins = by_upper_name.get(name)
        if pins is None or name in masters:
            continue
        declared = {pin.upper() for pin in pins if pin}
        if not declared:
            continue
        masters.add(name)
        declared_per_master.append(declared)
        groups.setdefault(cell_libraries.get(name), []).append((name, declared))
    if not declared_per_master:
        return frozenset(), [], False, None

    if len(groups) <= 1:
        corroborated_pins = _pins_declared_by_every_master(
            declared_per_master, signal_pin_names
        )
        # Genuine corroboration requires at least two distinct declared-pin
        # *shapes* -- not just two master names -- see the docstring above.
        distinct_shapes = {frozenset(pins) for pins in declared_per_master}
        corroborated = len(distinct_shapes) > 1
        return (
            frozenset(corroborated_pins - signal_pin_names),
            sorted(masters),
            corroborated,
            None,
        )

    universe: set[str] = set()
    libraries: list[dict[str, Any]] = []
    all_corroborated = True
    for library in sorted(groups, key=lambda value: (value is None, value or "")):
        members = groups[library]
        declared_sets = [declared for _, declared in members]
        library_pins = (
            _pins_declared_by_every_master(declared_sets, signal_pin_names)
            - signal_pin_names
        )
        universe |= library_pins
        library_corroborated = len({frozenset(d) for d in declared_sets}) > 1
        all_corroborated = all_corroborated and library_corroborated
        libraries.append(
            {
                "library": library,
                "masters": sorted(name for name, _ in members),
                "master_count": len(members),
                "corroborated": library_corroborated,
                "power_pins": sorted(library_pins),
            }
        )
    return frozenset(universe), sorted(masters), all_corroborated, libraries


def _gate_level_power_pin_names(
    reference_netlist: Any | None,
    library_pin_orders: Mapping[str, list[str]] | None,
) -> frozenset[str] | None:
    """Just the power/ground pin universe half of
    :func:`_gate_level_power_pin_evidence` -- the form
    :func:`_prune_power_only_circuits` wants, which needs the
    classification but has no report block to disclose the evidence in."""
    return _gate_level_power_pin_evidence(reference_netlist, library_pin_orders)[0]


def _is_power_only_circuit(
    circuit: Any, power_pin_names: frozenset[str] | None
) -> bool:
    """True when every pin ``circuit`` declares is a known power/ground pin
    of this PDK's standard-cell library (see
    :func:`_gate_level_power_pin_names`) -- i.e. ``circuit`` is a power-only
    cell (a filler/tap cell, whose real PDK pin list is
    ``VPWR``/``VGND``/``VPB``/``VNB`` and nothing else) that is out of
    scope for a signal-only ``gate-level-verilog`` compare (issue #1622).

    Structural, not name-pattern: this never special-cases a cell-name glob
    like ``fill_*``/``tap*`` -- it looks only at ``circuit``'s own declared
    pins, so it also catches an equally power-only cell instantiated under
    an unrelated name (e.g. sky130's ``tapvpwrvgnd_1`` tap cell, which the
    superseded ``[!f]*`` glob workaround in ``docs/cli/lvs.md`` did not
    exclude).

    It is deliberately a *positive* test ("every pin is a known power pin")
    rather than the absence test it replaced ("no pin appears in the
    reference"). The absence test could not tell a power-only master apart
    from a signal-bearing master the reference simply never instantiates --
    the false negative this direction rules out by construction.

    A falsy/``None`` ``power_pin_names`` (no derivable universe) and a
    circuit with zero declared pins both return ``False`` -- neither is
    evidence this circuit is power-only, and the safe default on missing
    evidence is to leave the circuit in place and keep reporting the
    existing topology mismatch rather than risk masking a real one.
    """
    if circuit is None or not power_pin_names:
        return False
    pin_names = _circuit_pin_names(circuit)
    if not pin_names:
        return False
    return all(name in power_pin_names for name in pin_names)


def _boundary_supply_nets(
    circuit: Any, power_pin_names: frozenset[str]
) -> Iterator[Any]:
    """The **boundary-side** half of :func:`_layout_supply_net_names`'s two
    traversals: for every pin ``circuit`` itself declares whose name is a
    known power pin, the net that pin resolves to (issue #2136).

    This is the cell-interior view -- an extracted ``..._inv_1``'s own
    ``VPWR``/``VGND`` nets -- which :func:`_instance_supply_nets` alone
    never reaches, because the instance-side walk only ever sees nets in a
    *parent* circuit.
    """
    for pin in circuit.each_pin():
        pin_name = pin.name()
        if pin_name and pin_name.upper() in power_pin_names:
            yield circuit.net_for_pin(pin.id())


def _instance_supply_nets(
    circuit: Any, power_pin_names: frozenset[str]
) -> Iterator[Any]:
    """The **instance-side** half of :func:`_layout_supply_net_names`'s two
    traversals: for every subcircuit instance in ``circuit``, and every pin
    its master declares whose name is a known power pin, the net ``circuit``
    wires that pin to (issue #2136).

    This is the top-level power grid (the same edge set
    :func:`_power_pin_connections` walks for the ``power_connectivity``
    report), and it is the only evidence available in a circuit that does
    not itself declare a supply pin -- the case
    :func:`_boundary_supply_nets` cannot cover.
    """
    for sub in circuit.each_subcircuit():
        ref = sub.circuit_ref()
        if ref is None:
            continue
        for pin in ref.each_pin():
            pin_name = pin.name()
            if pin_name and pin_name.upper() in power_pin_names:
                yield sub.net_for_pin(pin.id())


def _layout_supply_net_names(
    layout_netlist: Any | None, power_pin_names: frozenset[str] | None
) -> frozenset[str] | None:
    """Every layout net name (upper-cased) that is demonstrably carrying a
    standard-cell **power/ground** pin, or ``None`` when there is not enough
    evidence to derive one (issue #2136).

    Structural, not name-pattern -- the same discipline
    :func:`_is_power_only_circuit` applies, and for the same
    PDK-independence reason (sky130's ``VPWR``/``VGND``/``VPB``/``VNB`` vs.
    gf180mcu's ``VDD``/``VSS``/``VNW``/``VPW``): a net qualifies only
    because something the *library* declares to be a power pin
    (``power_pin_names``, derived by :func:`_gate_level_power_pin_names`)
    actually lands on it. Two traversals, one helper each, both needed --
    neither subsumes the other, which is why this is a union and not a
    choice:

    * **Boundary side** -- :func:`_boundary_supply_nets`, the cell-interior
      view an instance-side walk never reaches.
    * **Instance side** -- :func:`_instance_supply_nets`, the top-level
      power grid, the only evidence in a circuit that declares no supply
      pin of its own.

    Each yielded net is recorded under every spelling
    :func:`_supply_net_spellings` gives it (the ``|``-joined label-merged
    form *and* each alias), so a correspondence entry matches whichever of
    the two the compare-time net object reports.

    Returns ``None`` for a falsy/``None`` ``power_pin_names`` (no derivable
    universe) or an unusable netlist, and an empty set when nothing
    qualifies -- callers treat both as "no evidence" and flag nothing, the
    same missing-evidence discipline :func:`_is_power_only_circuit` follows.
    """
    if layout_netlist is None or not power_pin_names:
        return None
    each_circuit = getattr(layout_netlist, "each_circuit", None)
    if not callable(each_circuit):
        return None
    names: set[str] = set()
    for circuit in each_circuit():
        for net in _boundary_supply_nets(circuit, power_pin_names):
            names.update(_net_name_aliases(_name_or_none(net)))
        for net in _instance_supply_nets(circuit, power_pin_names):
            names.update(_net_name_aliases(_name_or_none(net)))
    return frozenset(names)


def _supply_pin_universe(
    layout_netlist: Any | None,
    reference_netlist: Any | None,
    library_pin_orders: Mapping[str, list[str]] | None,
) -> _SupplyPinUniverse | None:
    """Bundle the two name sets :func:`_build_net_correspondence` needs to
    tell a verified net correspondence apart from a supply-net fallback
    (issue #2136), or ``None`` when either side yields no evidence.

    ``None`` is the answer for every ``reference.form`` other than
    ``"gate-level-verilog"`` (nothing licenses calling any pin name a power
    pin there -- the same restriction that scopes
    :func:`_prune_power_only_circuits` and the
    ``power_connectivity`` report), and for a ``gate-level-verilog`` run
    whose library pin orders could not be resolved. A ``None`` universe
    leaves ``net_correspondence[]`` byte-identical to what it was before
    this issue.
    """
    power_pin_names = _gate_level_power_pin_names(reference_netlist, library_pin_orders)
    if not power_pin_names:
        return None
    layout_supply_nets = _layout_supply_net_names(layout_netlist, power_pin_names)
    if not layout_supply_nets:
        return None
    return _SupplyPinUniverse(power_pin_names, layout_supply_nets)
