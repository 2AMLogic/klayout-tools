"""Reference instance parameters a ``subckt-call`` conversion dropped (issue
#10538): the ``reference.parameter_dropped`` finding, the
``reference_parameter_coverage`` report block and
``options.strict_reference_parameters``.

``reference.form: "subckt-call"`` converts each device subcircuit call to a
plain-element card (:mod:`~klayout_tools.netlist_normalize`). The card's
geometry reaches the compare, and so does a multiplier the conversion can
expand; every other instance parameter is dropped. Before this issue the
report said nothing about a dropped parameter, so a ``match`` could bind a
layout to a reference the simulator reads as a different device: ``par=2`` on
a gf180mcu MIM capacitor, or ``s=2`` on a poly resistor, whose subcircuit
computes its body length as ``s*(r_length-2*r_dl)``.

The conversion now records what it did with each card's parameters
(:mod:`~klayout_tools._instance_parameters`) and this module reports it:

* ``reference_parameter_coverage`` lists, per device class, the instance
  parameters the conversion read, the ones it ignored and the ones it
  dropped. It is the gradeable form of the finding, present for every
  ``subckt-call`` reference.
* One ``reference.parameter_dropped`` entry per device class that dropped any
  parameter names each parameter and the cards that state it. It is a
  ``warning`` by default, like the other disclosures of what a ``match``
  leaves unverified (``device.parameter_excluded``,
  ``device.placeholder_value``, ``device.geometry_not_compared``).
* ``options.strict_reference_parameters: true`` makes each entry an
  ``error`` that forces ``status: "mismatch"``.

An *ignored* parameter is on the conversion's documented not-carried list: a
MOS card's parasitic estimates (``ad``/``as``/``pd``/``ps``/...) and a
non-unit ``mult``. A schematic exporter writes them on every MOS card, so they are
listed in the block and raise no entry: a clean compare of such a reference
keeps ``mismatch_count: 0``, and the strict option stays usable on it.

Kept out of :mod:`klayout_tools.lvs`, which is size-ratcheted; this module
imports nothing from it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from ._instance_parameters import CardRef, ClassParameters, InstanceParameters
from .lvs_base import LvsError
from .lvs_mismatch import _mismatch

#: Issue #10538: the ``subckt-call`` conversion dropped at least one instance
#: parameter of a reference device class before the compare. One entry per
#: device class; a warning unless ``options.strict_reference_parameters``.
CATEGORY_REFERENCE_PARAMETER_DROPPED = "reference.parameter_dropped"

#: ``options`` key that turns every entry into a ``status``-forcing error.
STRICT_OPTION = "strict_reference_parameters"

#: How many cards ``details.dropped_parameters[].instances`` names per
#: parameter; ``instance_count`` always carries the full number.
INSTANCE_LIMIT = 20

#: How many of those the one-line ``description`` spells out per parameter.
_DESCRIBED_INSTANCES = 3


class ReferenceParameters(NamedTuple):
    """What the reference stage reports about converted instance parameters.

    ``coverage`` is the ``reference_parameter_coverage`` block, ``None`` for a
    reference form that converts no card. ``warnings`` and ``errors`` are the
    ``reference.parameter_dropped`` entries: all in ``errors`` under
    ``options.strict_reference_parameters`` (they force ``status:
    "mismatch"``), all in ``warnings`` otherwise.
    """

    coverage: list[dict[str, Any]] | None
    warnings: list[dict[str, Any]]
    errors: list[dict[str, Any]]


def parse_strict_reference_parameters(
    options: Mapping[str, Any], reference_spec: Mapping[str, Any]
) -> bool:
    """Resolve ``options.strict_reference_parameters``; default ``False``.

    ``true`` beside a reference form other than ``"subckt-call"`` is a request
    error rather than a no-op: only that form's conversion drops instance
    parameters, so the option could never fail such a run.
    """
    value = options.get(STRICT_OPTION, False)
    if not isinstance(value, bool):
        raise LvsError(
            f"options.{STRICT_OPTION} must be a boolean -- true to report a "
            "reference instance parameter the subckt-call conversion dropped "
            'as an error that forces status "mismatch" (default false: a '
            "warning)"
        )
    form = reference_spec.get("form", "plain-element")
    if value and form != "subckt-call":
        raise LvsError(
            f'options.{STRICT_OPTION} only applies to reference.form: "subckt-call" '
            "(the form whose conversion drops instance parameters); this "
            f"request's reference.form is {form!r}"
        )
    return value


def strict_option_echo(strict: bool) -> dict[str, bool]:
    """The ``options`` echo: present only when the option is on, so a request
    without it produces a byte-identical ``options`` block."""
    return {STRICT_OPTION: True} if strict else {}


def _coverage_row(row: ClassParameters) -> dict[str, Any]:
    return {
        "class": row.device_class,
        "device_kind": row.kind,
        "cards": row.cards,
        "read": list(row.read),
        "ignored": list(row.ignored),
        "dropped": list(row.dropped),
    }


def _card(ref: CardRef) -> str:
    where = f" in '{ref.circuit}'" if ref.circuit else ""
    return f"{ref.instance}{where}"


def _dropped_text(name: str, refs: Sequence[CardRef]) -> str:
    shown = ", ".join(_card(ref) for ref in refs[:_DESCRIBED_INSTANCES])
    more = len(refs) - _DESCRIBED_INSTANCES
    return f"'{name}' on {shown}" + (f" and {more} more" if more > 0 else "")


def _description(row: ClassParameters, strict: bool) -> str:
    dropped = "; ".join(_dropped_text(name, refs) for name, refs in row.dropped.items())
    read = ", ".join(f"'{name}'" for name in row.read) or "none"
    consequence = (
        f"options.{STRICT_OPTION} is set, so this fails the run"
        if strict
        else "take a parameter the card should not state out of the reference, "
        f"or set options.{STRICT_OPTION} to fail the run on it"
    )
    return (
        f"reference device class '{row.device_class}' was converted from "
        f"{row.cards} subcircuit-call card(s) (request.reference.form: "
        '"subckt-call") and the conversion did not carry instance '
        f"parameter(s) {dropped} -- each was dropped before the compare, "
        "which ran as if the card did not state it: a 'match' does not "
        "confirm the layout agrees with it, and a simulator reading the same "
        "card may see a different device. Parameters the conversion read for "
        f"this class: {read}. {consequence[0].upper()}{consequence[1:]} (see "
        "docs/cli/lvs.md, 'reference.parameter_dropped')"
    )


def _finding(row: ClassParameters, strict: bool) -> dict[str, Any]:
    return _mismatch(
        CATEGORY_REFERENCE_PARAMETER_DROPPED,
        "error" if strict else "warning",
        _description(row, strict),
        "reference",
        device={"layout": None, "reference": None, "class": row.device_class},
        details={
            "device_kind": row.kind,
            "cards": row.cards,
            "read_parameters": list(row.read),
            "ignored_parameters": list(row.ignored),
            "dropped_parameters": [
                {
                    "parameter": name,
                    "instance_count": len(refs),
                    "instances": [
                        {"instance": ref.instance, "circuit": ref.circuit}
                        for ref in refs[:INSTANCE_LIMIT]
                    ],
                    "instances_truncated": len(refs) > INSTANCE_LIMIT,
                }
                for name, refs in row.dropped.items()
            ],
        },
    )


def reference_parameter_report(
    recorded: InstanceParameters, reference_form: str, strict: bool
) -> ReferenceParameters:
    """Report the cards ``recorded`` saw converted while the reference was
    read. Any form but ``"subckt-call"`` converts none and reports nothing."""
    if reference_form != "subckt-call":
        return ReferenceParameters(None, [], [])
    rows = recorded.classes()
    findings = [_finding(row, strict) for row in rows if row.dropped]
    return ReferenceParameters(
        [_coverage_row(row) for row in rows],
        [] if strict else findings,
        findings if strict else [],
    )


def coverage_block(coverage: list[dict[str, Any]] | None) -> dict[str, Any]:
    """The report's ``reference_parameter_coverage`` key: absent for a
    reference form that converts no card, so those reports are unchanged."""
    return {} if coverage is None else {"reference_parameter_coverage": coverage}


__all__ = [
    "CATEGORY_REFERENCE_PARAMETER_DROPPED",
    "INSTANCE_LIMIT",
    "STRICT_OPTION",
    "ReferenceParameters",
    "coverage_block",
    "parse_strict_reference_parameters",
    "reference_parameter_report",
    "strict_option_echo",
]
