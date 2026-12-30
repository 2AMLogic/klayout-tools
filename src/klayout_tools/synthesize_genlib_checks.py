"""What fails a ``synthesis.abc_genlib`` run once it has run (issue #11667).

Two integrity checks over the finished run, both no-ops on the ``-liberty``
path (:func:`check_mapping`'s ``report`` is ``None`` there), because the
genlib path generated the mapping targets itself and so owns the risk that
the netlist Yosys wrote is not the netlist the Liberty can build:

- :func:`check_placeholders`: a placeholder gate reached the netlist -- the
  Liberty has no cell for that function.
- :func:`check_undriven_outputs` (issue #11964): a design output nothing
  drives. The one netlist-visible symptom of a generated gate naming a pin
  its Liberty cell lacks -- Yosys's ``clean`` removed every instance -- and
  invisible to ``structural``, because nothing in the netlist *reads* an
  output port.
"""

from __future__ import annotations

from typing import Any

from .netlist_connectivity_scan import FINDINGS_TEXT_MAX
from .synthesize_genlib import PLACEHOLDER_GATES


def placeholder_cells(counts: dict[str, int]) -> list[str]:
    """The placeholder gates present in a final ``num_cells_by_type``."""
    return sorted(cell for cell in PLACEHOLDER_GATES if counts.get(cell))


def check_placeholders(
    report: dict[str, Any] | None, counts: dict[str, Any], error_cls: type[Exception]
) -> None:
    """Fail a genlib run whose mapped netlist needs a placeholder gate: the
    Liberty has no cell for that function, so the netlist is not
    implementable. ``report`` is ``None`` on the ``-liberty`` path: no-op.
    """
    if report is None:
        return
    found = placeholder_cells(counts if isinstance(counts, dict) else {})
    if found:
        raise error_cls(
            "request.synthesis.abc_genlib left placeholder gate(s) in the "
            "netlist: " + ", ".join(found) + ". The liberty has no cell ABC "
            "could use for that function, so the netlist is not implementable."
        )


def check_undriven_outputs(
    report: dict[str, Any] | None,
    findings: list[dict[str, Any]],
    error_cls: type[Exception],
) -> None:
    """Fail a genlib run whose mapped netlist leaves a design output
    undriven (issue #11964): ``findings`` are the ``undriven_outputs`` of
    the netlist scan (:mod:`klayout_tools.netlist_connectivity_scan`),
    naming at most :data:`FINDINGS_TEXT_MAX` of them.

    The check does not ask whether the RTL drove the port: Yosys itself
    drives an output the RTL never drove with ``1'hx`` (an ``assign``, so a
    driver; the ``netlist_x_constants`` warning covers it), which leaves a
    driver the mapping lost as the one way an output floats bare.
    ``report`` is ``None`` on the ``-liberty`` path: no-op.
    """
    if report is None or not findings:
        return
    names = []
    for finding in findings[:FINDINGS_TEXT_MAX]:
        name = f"{finding['module']}.{finding['port']}"
        if finding["bits"]:
            name += f" ({len(finding['bits'])} bits)"
        names.append(name)
    more = len(findings) - len(names)
    if more > 0:
        names.append(f"(+{more} more)")
    raise error_cls(
        "request.synthesis.abc_genlib left design output(s) undriven in the "
        "mapped netlist: " + ", ".join(names) + ". Nothing drives them there, "
        "so the netlist is not implementable."
    )


def check_mapping(
    report: dict[str, Any] | None,
    counts: dict[str, Any],
    scan: dict[str, list[Any]],
    error_cls: type[Exception],
) -> None:
    """Both checks over a finished run: ``counts`` is the final
    ``num_cells_by_type`` and ``scan`` the ``open_input_scan`` result."""
    check_placeholders(report, counts, error_cls)
    check_undriven_outputs(report, scan["undriven_outputs"], error_cls)
