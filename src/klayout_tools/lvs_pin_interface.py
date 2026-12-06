"""Pin-interface checks ``klt lvs`` makes itself over the two compared
netlists (issues #2845, #9149).

Split out of ``lvs.py`` to keep that file under its size-ratchet ceiling.
Each check compares what the two netlists *declare* -- the top circuits' pin
counts, an abstracted cell's stub pins -- which ``NetlistComparer`` alone
does not hold them to. Imports only ``lvs_base``/``lvs_mismatch``, so
``lvs.py`` can import this module at module level (the same direction
``lvs_pin_anchors`` takes).
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from .lvs_base import CATEGORY_PIN_COUNT, CATEGORY_PIN_UNMATCHED
from .lvs_mismatch import _mismatch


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
    narrow: a layout circuit declaring pins the stub lacks, an equal count
    under other names, and a cell flattened away by ``flatten_layout`` /
    ``flatten_reference`` are all left to the comparer as before. ``[]`` when
    nothing was abstracted, so every other request is unaffected.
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
                _stub_pins_absent_from_cell(layout_circuit, reference_circuit)
            )
    return findings


def _stub_pins_absent_from_cell(
    layout_circuit: Any, reference_circuit: Any
) -> list[dict[str, Any]]:
    """Issue #9149: one ``pin.unmatched`` error per reference pin the
    ``layout_circuit`` of an abstracted cell lacks, ``[]`` when the reference
    circuit declares no more pins than it. That count gate is what keeps an
    equal count under other names out of the report; inside it the missing
    names follow from the pin counts, so the result is never empty. Names
    compare without regard to case, the way the comparer pairs a pin-only
    circuit's pins, and a repeated pin name counts once per instance."""
    reference_pins = [pin.name() for pin in reference_circuit.each_pin()]
    layout_pins = [pin.name() for pin in layout_circuit.each_pin()]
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
                f"abstracted cell '{layout_circuit.name}': reference stub "
                f"declares {len(reference_pins)} pin(s) "
                f"({', '.join(reference_pins)}) but the extracted layout cell "
                f"declares {len(layout_pins)} ({', '.join(layout_pins) or 'none'}); "
                f"reference pin '{pin}' has no counterpart on the layout side",
                "reference",
                net={"layout": None, "reference": pin},
                circuit={
                    "layout": layout_circuit.name,
                    "reference": reference_circuit.name,
                },
                details={"layout_pins": layout_pins, "reference_pins": reference_pins},
            )
        )
    return findings
