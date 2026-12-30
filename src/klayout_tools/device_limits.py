"""``klt device-limits``: per-device geometry limits, checked before layout
(issue #12236).

A PDK's DRC rules bound the drawn size of some devices (SG13G2: the MIM
capacitor's area, ``MIM.f``/``MIM.g``), while its SPICE models simulate any
size. This module reads a netlist's device instances and reports the ones
whose ``w``/``l`` no layout could draw.

It is a lexical reader, not a simulator: a size it cannot read as a number is
listed under ``not_evaluated``, never counted as passing. The limits are a
curated table transcribed from the open PDK (no installed PDK is needed).

The netlist's ``.include``/``.inc`` closure is read, because the device under
test usually lives in an included file; a target that cannot be read is
listed in ``unread_includes`` and keeps the verdict from being ``clean``.
``.lib <file> <section>`` references (the PDK models) are not followed and are
listed in ``unfollowed_libs``.
"""

from __future__ import annotations

import math
import os
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any

from ._option_scale import declared as declared_scale
from ._spice_number import NUMBER_RE, suffix_scale
from ._spice_text import circuit_lines, logical_lines
from ._spice_tokens import split_card_assignments, split_spice_tokens
from .decks.rules import RuleProvenance
from .netlist_normalize import NormalizeError
from .pdk_families import pdk_variant_family

SCHEMA_VERSION = 1

STATUS_CLEAN = "clean"
STATUS_VIOLATIONS = "violations"
STATUS_INCOMPLETE = "incomplete"
STATUS_NOT_CHECKED = "not_checked"

_UM2_PER_M2 = Decimal(10) ** 12
_UM_PER_M = Decimal(10) ** 6


class DeviceLimitsError(Exception):
    """The check could not run (no readable SPICE netlist)."""


@dataclass(frozen=True)
class AreaLimit:
    """One per-device bound on the drawn area ``w * l``. A value exactly at
    ``limit_um2`` is within it."""

    rule: str
    bound: str  # "min" | "max"
    limit_um2: Decimal
    provenance: RuleProvenance

    def violated_by(self, area_um2: Decimal) -> bool:
        if self.bound == "min":
            return area_um2 < self.limit_um2
        return area_um2 > self.limit_um2


@dataclass(frozen=True)
class LimitedDevice:
    """A PDK device subcircuit with limits, and the sizes its model takes when
    an instance omits them."""

    defaults: dict[str, str]
    limits: tuple[AreaLimit, ...]


def _ihp_mim_provenance(rule_id: str) -> RuleProvenance:
    # Only the maximal runset defines MIM.f/MIM.g (the curated `sg13g2` deck
    # does not transcribe it). `sg13g2_tech_default.json` beside it carries the
    # same values as `Mim_f`/`Mim_g`.
    return RuleProvenance(
        source_repo="IHP-GmbH/IHP-Open-PDK",
        source_path=(
            "ihp-sg13g2/libs.tech/klayout/tech/drc/rule_decks/sg13g2_maximal.drc"
        ),
        rule_id=rule_id,
        commit="5cccb161f7492697cfa52eb14dc03beb00bdca9e",  # v0.3.0 tag
    )


# "Min./Max. MIM area per MIM device (um^2)" = 1.30 / 5625.00.
_SG13G2_MIM_LIMITS = (
    AreaLimit("MIM.f", "min", Decimal("1.3"), _ihp_mim_provenance("MIM.f")),
    AreaLimit("MIM.g", "max", Decimal("5625.0"), _ihp_mim_provenance("MIM.g")),
)

# `.param l=7u` / `.param w=7u` in both subcircuits of the same commit's
# `ihp-sg13g2/libs.tech/ngspice/models/capacitors_mod.lib`.
_SG13G2_MIM = LimitedDevice({"w": "7u", "l": "7u"}, _SG13G2_MIM_LIMITS)

#: ``{PDK family: {lower-cased device name: limits}}``. A family absent here
#: has no limit data and is reported ``not_checked``. ``rfcmim`` is what IHP's
#: ``cap_rfcmim.sym`` names the device on its LVS-format ``C`` card.
DEVICE_LIMITS: dict[str, dict[str, LimitedDevice]] = {
    "sg13g2": dict.fromkeys(("cap_cmim", "cap_rfcmim", "rfcmim"), _SG13G2_MIM),
}


@dataclass(frozen=True)
class _Card:
    line: str
    file: str | None  # None: the netlist named on the command line
    subckt: str | None  # innermost enclosing `.subckt`


@dataclass
class _Netlist:
    """What one walk of the include closure collected."""

    root_dir: str
    lines: list[str] = field(default_factory=list)
    cards: list[_Card] = field(default_factory=list)
    #: lower-cased names of the subcircuits the closure defines
    defined: set[str] = field(default_factory=set)
    #: ``{defined subcircuit: {parameter: default}}``
    defaults: dict[str, dict[str, str]] = field(default_factory=dict)
    unread_includes: list[dict[str, Any]] = field(default_factory=list)
    unfollowed_libs: list[dict[str, Any]] = field(default_factory=list)
    stack: list[str] = field(default_factory=list)
    active: set[str] = field(default_factory=set)
    seen: set[tuple[str, tuple[str, ...]]] = field(default_factory=set)

    def read(self, path: str, label: str | None, text: str) -> None:
        real = os.path.realpath(path)
        site = (real, tuple(self.stack))
        if real in self.active or site in self.seen:
            return
        self.seen.add(site)
        self.active.add(real)
        for line in circuit_lines(logical_lines(text)):
            self.lines.append(line)
            self._line(line, path, label)
        self.active.discard(real)

    def _line(self, line: str, path: str, label: str | None) -> None:
        parts = line.split(None, 1)
        word = parts[0].lower()
        rest = parts[1] if len(parts) == 2 else ""
        if word == ".subckt":
            self._open_subckt(line)
        elif word == ".ends":
            if self.stack:
                self.stack.pop()
        elif word == ".param" and self.stack:
            self._add_defaults(split_spice_tokens(line)[1:])
        elif word in (".include", ".inc") and rest:
            self._include(rest, path, label)
        elif word == ".lib":
            tokens = split_spice_tokens(rest)
            if len(tokens) >= 2:  # one token opens a section, not a reference
                self.unfollowed_libs.append(
                    {"target": tokens[0], "section": tokens[1], "file": label}
                )
        elif word[0] in "xc":
            subckt = self.stack[-1] if self.stack else None
            self.cards.append(_Card(line, label, subckt))

    def _open_subckt(self, line: str) -> None:
        tokens = split_spice_tokens(line)
        if len(tokens) < 2:
            return
        self.stack.append(tokens[1])
        name = tokens[1].lower()
        self.defined.add(name)
        self.defaults.setdefault(name, {})
        self._add_defaults(tokens[2:])

    def _add_defaults(self, tokens: list[str]) -> None:
        assignments, _ = split_card_assignments(tokens, unbraced_expressions=True)
        current = self.defaults[self.stack[-1].lower()]
        current.update({name.lower(): value for name, value in assignments})

    def _include(self, rest: str, parent: str, label: str | None) -> None:
        rest = rest.strip()
        if rest[0] in "\"'":
            target = rest[1:].split(rest[0], 1)[0]
        else:
            target = rest.split()[0]
        expanded = os.path.expanduser(os.path.expandvars(target))
        path = os.path.join(os.path.dirname(parent), expanded)
        reason = None
        if "$" in expanded:
            reason = "unset_variable"
        elif not os.path.isfile(path):
            reason = "not_found"
        else:
            try:
                text = _read_text(path)
            except OSError:
                reason = "unreadable"
        if reason is None:
            self.read(path, os.path.relpath(path, self.root_dir), text)
        else:
            self.unread_includes.append(
                {"target": target, "reason": reason, "file": label}
            )


def _read_text(path: str) -> str:
    # utf-8-sig: a byte-order mark must not hide the first line's card.
    with open(path, encoding="utf-8-sig", errors="replace") as handle:
        return handle.read()


def _metres(raw: str) -> Decimal | None:
    """``raw`` as an exact decimal, or ``None`` when it is not a plain number
    (a parameter reference or expression). Decimal, not float: ``75u * 75u``
    must compare equal to a 5625 um^2 limit."""
    value = raw.strip()
    while len(value) >= 2 and (
        value[0] + value[-1] in ("{}", "()", "''", '""')  # one wrapping pair
    ):
        value = value[1:-1].strip()
    match = NUMBER_RE.match(value)
    if match is None or not math.isfinite(float(match.group(1))):
        return None
    return Decimal(match.group(1)) * Decimal(repr(suffix_scale(match.group(2))))


class _NotEvaluated(Exception):
    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason
        self.detail = detail


def _size(
    key: str,
    params: dict[str, str],
    defaults: dict[str, str] | None,
    scale: Decimal,
) -> Decimal:
    """One drawn size in metres. ``defaults`` is what an omitted parameter
    takes; ``None`` for a card that is not a subcircuit call."""
    raw = params.get(key)
    if raw is None and defaults is not None:
        raw = defaults.get(key)
    if raw is None:
        raise _NotEvaluated("missing_size", f"no {key}= and no default for it")
    value = _metres(raw)
    if value is None:
        raise _NotEvaluated("unresolved_expression", f"{key}={raw}")
    if value <= 0:
        raise _NotEvaluated("non_positive_size", f"{key}={raw}")
    # ngspice multiplies written and defaulted sizes alike by `.option scale`.
    return value * scale


def _device_of(card: _Card) -> tuple[str, str | None, dict[str, str]]:
    """``(instance name, device name, parameters)`` of one X or C card."""
    tokens = split_spice_tokens(card.line)
    assignments, model = split_card_assignments(tokens[1:], unbraced_expressions=True)
    if not assignments and len(tokens) > 1:
        model = tokens[-1]
    return tokens[0], model, {name.lower(): value for name, value in assignments}


@dataclass
class _Results:
    instance_count: int = 0
    findings: list[dict[str, Any]] = field(default_factory=list)
    not_evaluated: list[dict[str, Any]] = field(default_factory=list)
    unchecked: set[str] = field(default_factory=set)


def _check_card(
    card: _Card,
    netlist: _Netlist,
    devices: dict[str, LimitedDevice],
    scale: Decimal | None,
    results: _Results,
) -> None:
    instance, model, params = _device_of(card)
    name = (model or "").lower()
    device = devices.get(name)
    is_call = instance[0].lower() == "x"
    if device is None:
        if is_call and name and name not in netlist.defined:
            results.unchecked.add(name)
        return
    results.instance_count += 1
    where = {
        "instance": instance,
        "subckt": card.subckt,
        "file": card.file,
        "device": name,
    }
    # A definition in the netlist's own closure is what the simulator uses, so
    # its defaults (or lack of them) win over the PDK model's.
    defaults = netlist.defaults.get(name, device.defaults) if is_call else None
    try:
        if scale is None:
            raise _NotEvaluated(
                "invalid_scale", "'.option scale' is not a single positive number"
            )
        width = _size("w", params, defaults, scale)
        length = _size("l", params, defaults, scale)
        area = width * length * _UM2_PER_M2
        if not math.isfinite(float(area)):
            raise _NotEvaluated("out_of_range", "w*l is too large to report")
    except _NotEvaluated as exc:
        results.not_evaluated.append(
            {**where, "reason": exc.reason, "detail": exc.detail}
        )
        return
    for limit in device.limits:
        if limit.violated_by(area):
            results.findings.append(
                {
                    **where,
                    "rule": limit.rule,
                    "quantity": "area",
                    "bound": limit.bound,
                    "measured": float(area),
                    "limit": float(limit.limit_um2),
                    "unit": "um^2",
                    "w_um": float(width * _UM_PER_M),
                    "l_um": float(length * _UM_PER_M),
                    "defaulted_params": [k for k in ("w", "l") if k not in params],
                }
            )


def _limit_entries(devices: dict[str, LimitedDevice]) -> list[dict[str, Any]]:
    """The rules checked, each with the devices it was applied to."""
    entries: dict[str, dict[str, Any]] = {}
    for name, device in devices.items():
        for limit in device.limits:
            entry = entries.setdefault(
                limit.rule,
                {
                    "rule": limit.rule,
                    "devices": [],
                    "quantity": "area",
                    "bound": limit.bound,
                    "limit": float(limit.limit_um2),
                    "unit": "um^2",
                    "source": asdict(limit.provenance),
                },
            )
            entry["devices"].append(name)
    return list(entries.values())


def run_device_limits(netlist_path: str, pdk: str) -> dict[str, Any]:
    """The ``klt device-limits`` report for one SPICE netlist and PDK variant."""
    if not os.path.isfile(netlist_path):
        raise DeviceLimitsError(f"netlist not found: {netlist_path}")
    # A schematic has no SPICE cards, so it would read as `clean`.
    if netlist_path.lower().endswith((".sch", ".sym")):
        raise DeviceLimitsError(
            f"not a SPICE netlist: {netlist_path} (export it with `klt netlist`)"
        )
    try:
        text = _read_text(netlist_path)
    except OSError as exc:
        raise DeviceLimitsError(f"cannot read netlist: {exc}") from exc
    netlist = _Netlist(os.path.dirname(os.path.abspath(netlist_path)))
    netlist.read(os.path.abspath(netlist_path), None, text)

    try:
        declared = declared_scale(netlist.lines)
        scale = Decimal(1) if declared is None else Decimal(repr(declared))
    except NormalizeError:
        declared, scale = None, None

    family = pdk_variant_family(pdk)
    devices = DEVICE_LIMITS.get(family, {})
    results = _Results()
    for card in netlist.cards:
        _check_card(card, netlist, devices, scale, results)

    if not devices:
        status = STATUS_NOT_CHECKED
    elif results.findings:
        status = STATUS_VIOLATIONS
    elif results.not_evaluated or netlist.unread_includes:
        status = STATUS_INCOMPLETE
    else:
        status = STATUS_CLEAN

    return {
        "schema_version": SCHEMA_VERSION,
        "netlist": netlist_path,
        "pdk": pdk,
        "pdk_family": family,
        "status": status,
        "checked_devices": list(devices),
        "limits": _limit_entries(devices),
        "scale": declared,
        "instance_count": results.instance_count,
        "evaluated_count": results.instance_count - len(results.not_evaluated),
        "finding_count": len(results.findings),
        "findings": results.findings,
        "not_evaluated": results.not_evaluated,
        "unchecked_devices": sorted(results.unchecked),
        "unread_includes": netlist.unread_includes,
        "unfollowed_libs": netlist.unfollowed_libs,
    }
