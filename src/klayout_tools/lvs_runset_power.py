"""The ``power_connectivity`` block of the ``klayout-runset`` engine (issue
#3206) and its ``options.power_connectivity`` handling (issues #9021, #9022),
split from :mod:`.lvs_runset` to keep that module within the file-size
ratchet; ``lvs_runset`` re-exports :func:`runset_power_connectivity`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from .lvs_base import POWER_STATUS_MATCH, POWER_STATUS_MISMATCH
from .lvs_power_domains import (
    PowerDomain,
    parse_power_domains,
    unmatched_power_domains,
)

#: ``power_pins_derivation.rule`` for this engine: no library pin-order data,
#: so the power/ground universe is the extracted subcircuits' supply-named pins.
POWER_PINS_RULE_NAMED_SUBCIRCUIT_PINS = "named-power-ground-pin-of-extracted-subcircuit"


class PowerConnectivityOptions(NamedTuple):
    """``options.power_connectivity`` as :func:`parse_power_connectivity`
    resolves it: ``enabled``, the upper-cased ``expected_nets`` (``None`` when
    none was declared) and the parsed ``domains`` (``[]`` when none was
    declared). One value, so ``lvs_runset`` threads it through both of its
    verdict builders as a single argument."""

    enabled: bool
    expected_nets: dict[str, str] | None
    domains: list[PowerDomain]


#: What an omitted ``options.power_connectivity`` resolves to.
POWER_CONNECTIVITY_DEFAULT = PowerConnectivityOptions(True, None, [])


def parse_power_connectivity(
    options: Mapping[str, Any],
) -> PowerConnectivityOptions:
    """``options.power_connectivity`` resolved for this engine.

    Resolved by the ``klayout`` engine's own
    :func:`.lvs_power._parse_power_connectivity` and
    :func:`.lvs_power_domains.parse_power_domains` (the two calls
    ``lvs_run_options`` makes), so both engines accept one vocabulary --
    ``false``, ``true``, ``{"expected_nets": {...}}``, ``{"domains": [...]}``
    (issues #8996, #9022), the two keys alone or together -- and refuse a
    wrong-shaped value with the same ``LvsError`` text. ``expected_nets`` is
    the upper-cased mapping, or ``None`` when none was declared.
    """
    from .lvs_power import _parse_power_connectivity

    enabled, expected_nets, _echo = _parse_power_connectivity(options)
    return PowerConnectivityOptions(
        enabled, expected_nets, parse_power_domains(options.get("power_connectivity"))
    )


def runset_power_connectivity(
    netlist: Any,
    enabled: bool = True,
    expected_nets: dict[str, str] | None = None,
    domains: Sequence[PowerDomain] | None = None,
) -> dict[str, Any]:
    """The ``power_connectivity`` block for the runset's own extracted netlist
    (``LayoutVsSchematic.netlist()``, issue #3206), via the same :mod:`.lvs_power` walk
    the ``klayout`` engine uses: every extracted subcircuit instance's power/ground pins
    must reach one consistent net. ``unchecked`` (with a reason) when there is no
    netlist, or no subcircuit instance with a supply-named pin -- a flat extraction
    has no instance pins to walk, and "no evidence" is never a clean verdict.

    ``enabled``, ``expected_nets`` and ``domains`` are
    :func:`parse_power_connectivity`'s result (issues #9021, #9022).
    ``enabled=False`` (``options.power_connectivity: false``) reports
    ``unchecked`` and walks nothing, so a genuinely multi-domain design gets the
    opt-out its ``power.inconsistent_pin_net`` finding names. ``expected_nets`` is
    graded as :func:`.lvs_power._power_connectivity_report` grades it: a named pin
    takes the absolute ``power.unexpected_pin_net`` check in place of the consistency
    check, the block echoes the resolved mapping, and a named pin nothing was
    observed on is listed in ``unchecked_expected_pins`` instead of reading as
    checked. ``domains`` is graded by the same
    :func:`.lvs_power._power_connectivity_findings`: each entry's net grades the
    instances it claims (winning over ``expected_nets`` there), the instances no
    entry claims keep the rules above, and the block adds ``unmatched_domains`` --
    present only when ``domains`` was declared, so a request without it reports
    the block it always did. Pin and net names are upper-cased here too
    (idempotent on the parser's output), so a direct call cannot name a pin the
    walk then misses on case alone.
    """
    from .lvs_power import (
        _power_connectivity_findings,
        _power_connectivity_unchecked,
        _power_pin_connections,
    )
    from .lvs_runset import RUNSET_ENGINE
    from .socket_check import classify_pin_by_name

    expected = {pin.upper(): net.upper() for pin, net in (expected_nets or {}).items()}
    if not enabled:
        return _power_connectivity_unchecked(
            "disabled by options.power_connectivity: false"
        )
    if netlist is None:
        return _power_connectivity_unchecked(
            f"engine '{RUNSET_ENGINE}' produced no extracted netlist in its "
            ".lvsdb database to run the power/ground connectivity walk on"
        )
    masters: dict[str, set[str]] = {}
    for circuit in netlist.each_circuit():
        if not any(True for _ in circuit.each_ref()):
            continue  # never instantiated (the top): no instance pins to walk
        for pin in circuit.each_pin():
            name = (pin.name() or "").upper()
            if name and classify_pin_by_name(name)[1] in ("POWER", "GROUND"):
                masters.setdefault(str(circuit.name).upper(), set()).add(name)
    universe = frozenset(name for names in masters.values() for name in names)
    derivation = {
        "rule": POWER_PINS_RULE_NAMED_SUBCIRCUIT_PINS,
        "masters": sorted(masters),
        "master_count": len(masters),
        "corroborated": False,
        "reason": (
            "the runset's extracted netlist carries no library pin-order "
            "data, so power/ground pins are recognised by name only"
        ),
    }
    rows = _power_pin_connections(netlist, universe) if universe else []
    if not rows:
        return _power_connectivity_unchecked(
            "no subcircuit instance in the runset's extracted netlist "
            "declares a power/ground-named pin -- the extraction carries no "
            "instance-level power connectivity to check",
            derivation if universe else None,
        )

    findings = _power_connectivity_findings(rows, expected, domains)
    observed_pins = {row["pin"] for row in rows}
    return {
        "status": POWER_STATUS_MISMATCH if findings else POWER_STATUS_MATCH,
        "reason": None,
        "power_pins": sorted(observed_pins),
        "power_pins_derivation": derivation,
        "instance_count": len({(row["circuit"], row["instance"]) for row in rows}),
        "expected_nets": dict(sorted(expected.items())) if expected else None,
        "unchecked_expected_pins": (
            sorted(set(expected) - observed_pins) if expected else []
        ),
        **(
            {"unmatched_domains": unmatched_power_domains(domains, rows)}
            if domains
            else {}
        ),
        "excluded_pins": [],
        "well_pin_method": None,
        "substrate_pin_method": None,
        "findings": findings,
        "finding_count": len(findings),
    }
