"""Pin-interface checks ``klt lvs`` makes itself over the two compared
netlists (issues #2845, #9149, #9160).

Split out of ``lvs.py`` to keep that file under its size-ratchet ceiling.
Each check compares what the two netlists *declare* -- the top circuits' pin
counts, an abstracted cell's stub pins -- which ``NetlistComparer`` alone
does not hold them to. Imports only ``lvs_base``/``lvs_mismatch``, so
``lvs.py`` can import this module at module level (the same direction
``lvs_pin_anchors`` takes).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any, NamedTuple

from .lvs_base import CATEGORY_PIN_COUNT, CATEGORY_PIN_UNMATCHED
from .lvs_mismatch import _mismatch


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
    layout circuit yields :func:`_stub_pins_absent_from_cell`. Deliberately
    narrow: a layout circuit declaring pins the stub lacks and an equal
    count under other names are left to the comparer as before.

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
                    _circuit_pins(layout_circuit), _circuit_pins(reference_circuit)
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
    layout_cell: _CellPins, reference_cell: _CellPins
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
    and a repeated pin name counts once per instance."""
    layout_name, layout_pins = layout_cell
    reference_name, reference_pins = reference_cell
    if len(reference_pins) <= len(layout_pins):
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
    return findings
