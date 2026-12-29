"""Pin-interface checks ``klt lvs`` makes itself over the two compared
netlists (issues #2845, #2854, #9149, #9160, #9194, #9246, #9928).

Split out of ``lvs.py`` to keep that file under its size-ratchet ceiling.
Each check compares what the two netlists *declare* -- the top circuits' pin
counts, the declared names a promoted pin net carries, an abstracted cell's
stub pins, what a top-level pin's net touches -- which ``NetlistComparer``
alone does not hold them to. Imports only ``lvs_base``/``lvs_mismatch``/
``lvs_net_identity``/``lvs_pin_anchors``/``lvs_same_nets_rejections``, so
``lvs.py`` can import this module at module level (the same direction
``lvs_pin_anchors`` takes).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple

from .lvs_base import (
    CATEGORY_PIN_COUNT,
    CATEGORY_PIN_DECLARED_SHORT,
    CATEGORY_PIN_OPEN,
    CATEGORY_PIN_UNMATCHED,
    STATUS_INCONCLUSIVE,
)
from .lvs_mismatch import _mismatch
from .lvs_net_identity import _name_or_none
from .lvs_pin_anchors import _pin_nets_by_name
from .lvs_same_nets_rejections import _mark_open_pin_anchor_refusals


class _CellPins(NamedTuple):
    """A circuit's declared interface: the circuit's name as its netlist
    spells it, and its pin names in declaration order."""

    name: str
    pins: list[str]


def _circuit_pins(circuit: Any) -> _CellPins:
    return _CellPins(circuit.name, [pin.name() for pin in circuit.each_pin()])


def _declared_cell_pins(
    circuits: Iterable[Any], abstracted_cells: list[dict[str, Any]]
) -> dict[str, _CellPins]:
    """Issue #9160: what each of ``circuits`` declares, for every cell
    ``abstracted_cells`` names, keyed by upper-cased circuit name -- the
    snapshot a stage takes of its own side before its flatten. The stages
    pass the circuits reachable from their compared top, so the snapshot is
    what the compare would have seen without the flatten: a cell outside
    that hierarchy is dropped before the compare, flattened or not, and is
    not read from here either. ``{}`` when nothing was abstracted."""
    names = {str(entry["cell"]).upper() for entry in abstracted_cells}
    declared: dict[str, _CellPins] = {}
    for circuit in circuits:
        pins = _circuit_pins(circuit)
        if pins.name.upper() in names:
            declared[pins.name.upper()] = pins
    return declared


def _strict_pin_count_check(
    enabled: bool,
    status: str,
    counts: dict[str, Any],
    layout_circuit: Any,
    reference_circuit: Any,
) -> tuple[str, list[dict[str, Any]]]:
    """Issue #2845: when ``enabled`` and the compared circuits' pin counts
    differ, force ``status`` to ``"mismatch"`` and return one ``pin.count``
    error finding carrying both counts. Names/order are not compared and
    ``counts`` is never altered. Otherwise ``(status, [])``."""
    layout_pins = counts["pins"]["layout"]
    reference_pins = counts["pins"]["reference"]
    if not enabled or layout_pins == reference_pins:
        return status, []
    finding = _mismatch(
        CATEGORY_PIN_COUNT,
        "error",
        f"top-level pin count differs: layout circuit '{layout_circuit.name}' "
        f"declares {layout_pins} pin(s), reference circuit "
        f"'{reference_circuit.name}' declares {reference_pins} "
        "(options.strict_top_level_pin_count)",
        "both",
        details={
            "layout_pin_count": layout_pins,
            "reference_pin_count": reference_pins,
        },
    )
    return "mismatch", [finding]


def _declared_pin_short_mismatches(
    pin_renames: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """One :data:`CATEGORY_PIN_DECLARED_SHORT` ``mismatches[]`` entry per
    ``error``-severity finding in the ``pin_renames`` block inline
    extraction returned (issue #2854), or ``[]``.

    ``klt lvs`` otherwise discards the extraction's own warnings
    (``_resolve_layout`` drops them -- LVS is topological), but a conductor
    shorting two declared interface pins is a *finding about the layout's
    declared interface*, not extraction prose: it explains the mismatch the
    compare already reports (the layout's one joined boundary net against
    the reference's two separate pins), so it is surfaced here as its own
    named entry -- the same append-here, diagnostic-only rationale
    ``device.class_family_unsatisfiable`` follows. The ``warning``-severity
    rename/collision disclosures stay extract-report-only: they cannot
    change what the compare pairs.
    """
    if not pin_renames:
        return []
    entries: list[dict[str, Any]] = []
    findings = pin_renames.get("findings")
    for finding in findings if isinstance(findings, list) else []:
        if not isinstance(finding, dict) or finding.get("severity") != "error":
            continue
        declared_pins = finding.get("declared_pins")
        entries.append(
            _mismatch(
                CATEGORY_PIN_DECLARED_SHORT,
                "error",
                str(
                    finding.get("message")
                    or "a promoted pin net carries 2+ declared pin names "
                    "(layout.rename_declared_pins) -- one conductor "
                    "shorting two declared interface pins"
                ),
                "layout",
                details={
                    "net": finding.get("net"),
                    "declared_pins": declared_pins
                    if isinstance(declared_pins, list)
                    else [],
                },
            )
        )
    return entries


def _abstract_cell_pin_findings(
    layout_netlist: Any,
    reference_netlist: Any,
    abstracted_cells: list[dict[str, Any]],
    pre_flatten: tuple[dict[str, _CellPins], dict[str, _CellPins]] | None = None,
) -> list[dict[str, Any]]:
    """Issue #9149: ``pin.unmatched`` errors for the reference-stub pins that
    a cell abstracted by ``request.layout.abstract_cells`` (issue #2853)
    lacks on the layout side.

    ``NetlistComparer`` tolerates a one-sided pin: for a pin-only stub's
    circuit pair it reports the reference pin it could not pair as a *match*
    and still returns ``True``, so a schematic stub declaring a pin the
    extracted black box does not have compared clean. For an abstracted cell
    the stub's pins *are* the cell's declared interface, so a missing one is
    a mismatch: the parent's connections to that pin were never verified.

    Every cell ``abstracted_cells`` names whose circuit both netlists still
    hold is checked, and a reference circuit declaring more pins than the
    layout circuit yields :func:`_stub_pins_absent_from_cell`. A FinFET
    macro retained for pin comparison must have the same names on both
    sides, including at equal arity.

    ``pre_flatten`` (issue #9160) is the ``(layout, reference)`` pair of
    :func:`_declared_cell_pins` snapshots the two stages took before their
    own flatten. The comparer sees no circuit either flatten removed, so
    with both on there was nothing left to check and a stub pin the layout
    lacked still passed. A cell neither netlist holds is now read from the
    snapshots; one a netlist still holds is left to the comparer, which
    reports the hierarchy difference itself. ``[]`` when nothing was
    abstracted, so every other request is unaffected.
    """
    names = {str(entry["cell"]).upper() for entry in abstracted_cells}
    if not names:
        return []
    layout_circuits = {c.name.upper(): c for c in layout_netlist.each_circuit()}
    reference_circuits = {c.name.upper(): c for c in reference_netlist.each_circuit()}
    findings: list[dict[str, Any]] = []
    for name in sorted(names):
        layout_circuit = layout_circuits.get(name)
        reference_circuit = reference_circuits.get(name)
        if layout_circuit is not None and reference_circuit is not None:
            findings.extend(
                _stub_pins_absent_from_cell(
                    _circuit_pins(layout_circuit),
                    _circuit_pins(reference_circuit),
                    exact=layout_circuit.dont_purge,
                )
            )
        elif (
            pre_flatten is not None
            and layout_circuit is None
            and reference_circuit is None
        ):
            findings.extend(_flattened_cell_pin_findings(name, *pre_flatten))
    return findings


def _flattened_cell_pin_findings(
    name: str,
    layout_declared: dict[str, _CellPins],
    reference_declared: dict[str, _CellPins],
) -> list[dict[str, Any]]:
    """Issue #9160: :func:`_stub_pins_absent_from_cell` over what the two
    sides declared for the circuit ``name`` before the flatten removed it
    from both. ``[]`` when either side never declared it."""
    layout_cell = layout_declared.get(name)
    reference_cell = reference_declared.get(name)
    if layout_cell is None or reference_cell is None:
        return []
    return _stub_pins_absent_from_cell(layout_cell, reference_cell)


def _stub_pins_absent_from_cell(
    layout_cell: _CellPins, reference_cell: _CellPins, *, exact: bool = False
) -> list[dict[str, Any]]:
    """Issue #9149: one ``pin.unmatched`` error per reference pin the
    abstracted cell's layout circuit lacks, ``[]`` when the reference
    circuit declares no more pins than it. Each side is its circuit's
    declared interface (:class:`_CellPins`), read off the compared netlist
    or, for a cell both flattens removed (issue #9160), off the snapshot
    taken before it. That count gate is what keeps an equal count under
    other names out of the report; inside it the missing names follow from
    the pin counts, so the result is never empty. Names compare without
    regard to case, the way the comparer pairs a pin-only circuit's pins,
    and a repeated pin name counts once per instance. With ``exact``
    (FinFET macro boundaries), report missing names on either side at any arity."""
    layout_name, layout_pins = layout_cell
    reference_name, reference_pins = reference_cell
    if not exact and len(reference_pins) <= len(layout_pins):
        return []
    excess = Counter(map(str.upper, reference_pins)) - Counter(
        map(str.upper, layout_pins)
    )
    spelled = {pin.upper(): pin for pin in reference_pins}
    findings = []
    for upper in sorted(excess):
        pin = spelled[upper]
        findings.append(
            _mismatch(
                CATEGORY_PIN_UNMATCHED,
                "error",
                f"abstracted cell '{layout_name}': reference stub "
                f"declares {len(reference_pins)} pin(s) "
                f"({', '.join(reference_pins)}) but the extracted layout cell "
                f"declares {len(layout_pins)} ({', '.join(layout_pins) or 'none'}); "
                f"reference pin '{pin}' has no counterpart on the layout side",
                "reference",
                net={"layout": None, "reference": pin},
                circuit={
                    "layout": layout_name,
                    "reference": reference_name,
                },
                details={"layout_pins": layout_pins, "reference_pins": reference_pins},
            )
        )
    if exact:
        # A FinFET macro is retained across flattening specifically to
        # compare *all* of its named terminals. Equal arity with a renamed
        # terminal is otherwise enough for the topology comparer to pass.
        extra_layout = Counter(map(str.upper, layout_pins)) - Counter(
            map(str.upper, reference_pins)
        )
        for pin in sorted(set(layout_pins)):
            if pin.upper() in extra_layout:
                findings.append(
                    _mismatch(
                        CATEGORY_PIN_UNMATCHED,
                        "error",
                        f"abstracted cell '{layout_name}': layout pin '{pin}' "
                        "has no counterpart in the reference stub",
                        "layout",
                        net={"layout": pin, "reference": None},
                        circuit={"layout": layout_name, "reference": reference_name},
                        details={
                            "layout_pins": layout_pins,
                            "reference_pins": reference_pins,
                        },
                    )
                )
    return findings


def _is_open(net: Any) -> bool:
    """Whether ``net`` touches no device terminal and no subcircuit pin."""
    return net.terminal_count() + net.subcircuit_pin_count() == 0


def _subcircuit_wired_pin_names(circuit: Any) -> set[str]:
    """Issue #9246: the upper-cased names of ``circuit``'s top-level pins
    whose net touches a subcircuit pin, resolved by the rule top-level pin
    anchoring uses (:func:`~klayout_tools.lvs_pin_anchors._pin_nets_by_name`:
    a name declared twice, an unnamed pin, a pin without a net and a
    repeated-label family name nothing). Read off the layout top *before*
    ``options.flatten_layout`` inlines its subcircuits, which is what takes
    those pins off the top's nets. A device terminal does not count: it
    survives the flatten."""
    nets, _families = _pin_nets_by_name(circuit)
    return {name for name, net in nets.items() if net.subcircuit_pin_count() > 0}


def _open_top_level_pin_findings(
    layout_circuit: Any,
    reference_circuit: Any,
    status: str,
    subcircuit_wired_before_flatten: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Issue #9194: one ``pin.open`` error per top-level pin name both sides
    declare exactly once whose layout net touches no device terminal and no
    subcircuit pin, while the reference pin's net touches at least one.

    ``NetlistComparer`` pairs nets by topology and leaves such a layout net
    -- the labelled stub a cut top-level wire leaves -- unmatched *without a
    finding*: the reference's same-named pin net pairs with the other
    fragment of the wire, the rest of the circuit matches, and the run
    reports ``status: "match"``. The open pin shows only as a
    ``net_correspondence`` row whose ``reference`` is ``null``. So the two
    compared top circuits are read again after the compare, whatever
    anchoring was on.

    Names pair by the rule top-level pin anchoring uses
    (:func:`~klayout_tools.lvs_pin_anchors._pin_nets_by_name`): without regard
    to case, and never for a name declared by more than one pin on one side,
    an unnamed pin, a pin with no net, or a repeated-label family (``BASE``,
    ``BASE$1``, ...) whose ``$k`` pairing is extractor order. A family on one
    side is not held to the other side's lone same-named pin either, as
    anchoring does not anchor it. ``details.pin`` carries the reference
    side's spelling and ``net`` each side's :func:`_name_or_none` name.

    Both sides open is a match -- an input left unconnected in the schematic
    and in the layout -- and a reference pin open where the layout pin is
    wired is left to ``options.anchor_top_level_pins``, whose assertion that
    case refuses. A pin whose anchor the comparer refused is reported like
    any other (issue #9928): the refusal follows from the open pin and its
    own text, written for a pin the two sides wire differently, is no
    diagnosis of it. That ``hints.rejected`` entry stays beside the
    ``pin.open`` one and is marked as the open pin's by
    :func:`~klayout_tools.lvs_same_nets_rejections._mark_open_pin_anchor_refusals`.
    An anchor that was only *applied* changes nothing.

    ``subcircuit_wired_before_flatten`` (issue #9246) is
    :func:`_subcircuit_wired_pin_names` read off the layout top before
    ``options.flatten_layout`` ran, or ``None`` when it did not. The flatten
    inlines every subcircuit, taking its pins off the layout top's nets, so
    a pin wired only through an abstracted cell would otherwise read as a
    cut wire while the reference -- which ``flatten_reference``'s keep list
    left hierarchical -- is wired by touching that cell's stub pins. Such a
    name is not reported when the reference pin is wired that same way, by
    subcircuit pins alone: touching a subcircuit pin is then what wired
    means on both sides. A reference pin with a device terminal on its net
    holds the layout pin to that standard -- a layout flattened against a
    flat reference must reach a device as well -- and is reported as before.
    A cut wire's labelled stub touches no subcircuit pin before the flatten
    either, so it is never in the set and is always reported; a pin wired
    through a device terminal keeps it through the flatten and was never
    open.

    ``status`` is the engine's own verdict for the compare these circuits
    produced. A timed-out compare
    (:data:`~klayout_tools.lvs_base.STATUS_INCONCLUSIVE`) reached none, and
    its report carries the ``compare.timeout`` entry alone, so ``[]`` is
    returned for it.
    """
    if status == STATUS_INCONCLUSIVE:
        return []
    layout_nets, layout_families = _pin_nets_by_name(layout_circuit)
    reference_nets, reference_families = _pin_nets_by_name(reference_circuit)
    for family in layout_families | reference_families:
        layout_nets.pop(family, None)
        reference_nets.pop(family, None)
    shared = set(layout_nets) & set(reference_nets)
    spared = subcircuit_wired_before_flatten or set()
    spelled = {
        (pin.name() or "").upper(): pin.name() for pin in reference_circuit.each_pin()
    }
    findings: list[dict[str, Any]] = []
    for pin_name in sorted(shared):
        layout_net = layout_nets[pin_name]
        reference_net = reference_nets[pin_name]
        if not _is_open(layout_net) or _is_open(reference_net):
            continue
        if pin_name in spared and reference_net.terminal_count() == 0:
            continue
        pin = spelled[pin_name]
        layout_name = _name_or_none(layout_net)
        reference_name = _name_or_none(reference_net)
        findings.append(
            _mismatch(
                CATEGORY_PIN_OPEN,
                "error",
                f"top-level pin '{pin}' is open on the layout side: its layout "
                f"net '{layout_name}' touches no device terminal and no "
                f"subcircuit pin, while the reference pin's net "
                f"'{reference_name}' is wired -- a cut in this pin's top-level "
                "wire is the ordinary cause (the labelled stub keeps the pin "
                "and drives nothing)",
                "layout",
                net={"layout": layout_name, "reference": reference_name},
                details={"pin": pin},
            )
        )
    return findings


def _open_pin_findings(
    engine: str,
    comparison: Any,
    layout_circuit: Any,
    reference_circuit: Any,
    subcircuit_wired_before_flatten: set[str] | None,
) -> list[dict[str, Any]]:
    """:func:`_open_top_level_pin_findings` as ``run_lvs`` calls it: on the
    compare's own ``status``, and ``[]`` for every engine but ``"klayout"``
    -- the netgen and ``klayout-runset`` engines emit no ``pin.open``. The
    refused anchors of the pins it names are marked in place in the
    compare's own ``mismatches`` (issue #9928), before ``run_lvs``
    aggregates them."""
    if engine != "klayout":
        return []
    findings = _open_top_level_pin_findings(
        layout_circuit,
        reference_circuit,
        comparison.status,
        subcircuit_wired_before_flatten,
    )
    _mark_open_pin_anchor_refusals(comparison.mismatches, findings)
    return findings
