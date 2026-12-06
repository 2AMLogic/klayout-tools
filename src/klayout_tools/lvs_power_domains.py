"""Per-instance power domains for the ``klt lvs`` power/ground check (issue
#8996).

:func:`~klayout_tools.lvs_power._power_connectivity_findings` treats a design
as single-power-domain: one pin name reaching two nets is
``power.inconsistent_pin_net``, ``options.power_connectivity.expected_nets``
names exactly one net per pin name, and ``options.power_connectivity: false``
opts out to ``unchecked``. A design whose second supply domain rides on a cell
type the first one already uses -- most instances tie ``DVDD`` to the main
rail, one ties the same pin to a switched supply, on purpose -- therefore had
no declaration with which the audit returned ``match``.

``options.power_connectivity.domains`` is that declaration: a list of
per-instance overrides, each ``{"pin", "instances", "net"}`` with an optional
``"cell"``. The instances an entry claims -- an ``fnmatch`` glob on the
instance name, narrowed by a master glob -- leave that pin's consistency group
and must reach the entry's net instead: a literal name, or ``{"same_as":
{"instance", "pin"}}``, the net another instance's pin reaches, which names an
anonymous ``$N`` net without spelling it. The instances no entry claims are
graded exactly as before, and a declared domain whose net an instance outside
it also reaches is a ``power.merged_domains`` finding, so a short between the
domains cannot pass as two clean domains.

**Instance names.** ``klt extract --abstract-cells`` names each black-box
instance ``<cell name>_<index>``, the index being the instance's rank among
its cell type by ``(x, y, transform)`` in top-cell coordinates
(:func:`~klayout_tools.extract_abstract.collect_abstract_instances`), and a
pre-extracted ``layout.netlist`` spells it upper-cased -- so the globs are
folded case-insensitively. The name is a function of the placement, computed
by klt's own sort rather than by KLayout's net numbering, but it changes when
instances are added, removed or moved; an entry whose glob then matches
nothing is named in ``power_connectivity.unmatched_domains`` rather than
silently passing.

This module also owns the net-group and ground-caveat rendering every power
finding shares (:func:`_power_net_groups` and its neighbours), moved here
from :mod:`klayout_tools.lvs_power` when the domain findings needed it:
``lvs_power`` imports this module, never the reverse.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from typing import Any, NamedTuple

from .lvs_base import (
    _POWER_INSTANCE_SAMPLE_LIMIT,
    RULE_POWER_MERGED_DOMAINS,
    LvsError,
)
from .lvs_power_pins import _describe_pin_carriers
from .socket_check import classify_pin_by_name


def _power_net_groups(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group one pin name's :func:`_power_pin_connections` rows by the net
    each instance reaches, as ``power_connectivity.findings[].nets[]``
    entries (issue #1952).

    ``instance_count`` is always the exact, untruncated number of instances
    in the group; ``instances`` lists at most
    :data:`_POWER_INSTANCE_SAMPLE_LIMIT` of them, with
    ``instances_truncated`` saying whether anything was left out -- a real
    routed block puts hundreds of instances on one rail, and the few that
    differ are the whole point of the finding.
    """

    by_net: dict[str | None, list[dict[str, Any]]] = {}
    for row in rows:
        by_net.setdefault(row["net"], []).append(row)
    groups: list[dict[str, Any]] = []
    # `None` (an unconnected pin) sorts first, then net names alphabetically.
    for net in sorted(by_net, key=lambda name: (name is not None, name or "")):
        members = sorted(by_net[net], key=lambda row: (row["circuit"], row["instance"]))
        sample = members[:_POWER_INSTANCE_SAMPLE_LIMIT]
        groups.append(
            {
                "net": net,
                "instance_count": len(members),
                "instances": [
                    {
                        "circuit": row["circuit"],
                        "instance": row["instance"],
                        "cell": row["cell"],
                    }
                    for row in sample
                ],
                "instances_truncated": len(sample) < len(members),
            }
        )
    return groups


def _describe_power_net_groups(groups: list[dict[str, Any]]) -> str:
    """A compact ``'<net>' (N instance(s), e.g. X1)`` rendering of
    :func:`_power_net_groups`'s output for a finding's ``description``."""
    parts = []
    for group in groups:
        net = "no net" if group["net"] is None else repr(group["net"])
        example = group["instances"][0]["instance"] if group["instances"] else "?"
        parts.append(f"{net} ({group['instance_count']} instance(s), e.g. {example})")
    return "; ".join(parts)


#: Appended to a ground-class pin's ``power.inconsistent_pin_net`` /
#: ``power.unexpected_pin_net`` / ``power.merged_domains`` ``description``
#: (issues #2971, #8996). Abstract-cell
#: extraction black-boxes each cell, erasing the substrate taps that join
#: separate ground rails in a transistor-level extraction of the same GDS, so
#: a ground finding here can be a modelling artifact rather than a defect.
_GROUND_SUBSTRATE_CAVEAT = (
    ". Caveat for this ground pin: substrate continuity through the cells' "
    "own taps is not modelled in abstract-cell extraction, so separate "
    "Metal1 ground rails that a transistor-level extraction joins through "
    "the substrate are reported here as distinct nets -- this finding may "
    "be an artifact. To classify it, re-run klt extract without "
    "--abstract-cells and compare the pin's net count"
)


def _ground_pin_caveat(pin: str) -> str:
    """:data:`_GROUND_SUBSTRATE_CAVEAT` for a ground-class ``pin`` (by the
    repo's shared name heuristic), ``""`` for a power or signal pin."""
    return _GROUND_SUBSTRATE_CAVEAT if classify_pin_by_name(pin)[1] == "GROUND" else ""


_DOMAIN_EXAMPLE = (
    '{"pin": "VPWR", "instances": "u_iso_*", '
    '"net": {"same_as": {"instance": "u_iso_1", "pin": "VPWR"}}}'
)
_SAME_AS_EXAMPLE = (
    '{"same_as": {"instance": "<exact instance>", "pin": "<power/ground pin>"}}'
)


@dataclass(frozen=True)
class PowerDomain:
    """One ``options.power_connectivity.domains[]`` entry.

    ``index`` is the entry's position in the request list, which findings
    (``domain_index``) and ``unmatched_domains`` point back at, and ``raw``
    the entry as the caller wrote it. ``pin`` and a literal ``net`` are
    upper-cased once here, for the reason ``_parse_power_connectivity``
    upper-cases ``expected_nets``: SPICE is case-insensitive and the readers
    disagree about case. ``instances`` and ``cell`` keep the caller's
    spelling and are folded at match time. A ``same_as`` anchor is carried
    unresolved -- ``(instance, pin)``, upper-cased -- until
    :func:`resolve_power_domains` has the rows to read its net from; exactly
    one of ``net`` and ``same_as`` is set.
    """

    index: int
    pin: str
    instances: str
    cell: str | None
    net: str | None
    same_as: tuple[str, str] | None
    raw: dict[str, Any]


def _required_name(value: Any, where: str, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LvsError(f"{where} must be a non-empty {what} string")
    return value.strip()


def _parse_net(raw: Any, where: str) -> tuple[str | None, tuple[str, str] | None]:
    """``(literal net, same_as anchor)`` of a domain entry's ``net``."""
    if isinstance(raw, str) and raw.strip():
        return raw.strip().upper(), None
    if not isinstance(raw, dict) or set(raw) != {"same_as"}:
        raise LvsError(
            f"{where}.net must be a net-name string or an object of the form "
            f"{_SAME_AS_EXAMPLE}"
        )
    reference = raw["same_as"]
    if not isinstance(reference, dict) or set(reference) != {"instance", "pin"}:
        raise LvsError(
            f"{where}.net.same_as must be an object of the form {_SAME_AS_EXAMPLE}"
        )
    return None, (
        _required_name(
            reference["instance"], f"{where}.net.same_as.instance", "instance name"
        ).upper(),
        _required_name(
            reference["pin"], f"{where}.net.same_as.pin", "power/ground pin name"
        ).upper(),
    )


def _parse_domain(index: int, entry: Any) -> PowerDomain:
    where = f"options.power_connectivity.domains[{index}]"
    if not isinstance(entry, dict):
        raise LvsError(f"{where} must be a JSON object, e.g. {_DOMAIN_EXAMPLE}")
    unknown = sorted(set(entry) - {"pin", "instances", "cell", "net"})
    if unknown:
        raise LvsError(
            f"{where} accepts only 'pin', 'instances', 'cell' and 'net' "
            f"(got: {', '.join(unknown)})"
        )
    cell = entry.get("cell")
    net, same_as = _parse_net(entry.get("net"), where)
    return PowerDomain(
        index=index,
        pin=_required_name(
            entry.get("pin"), f"{where}.pin", "power/ground pin name"
        ).upper(),
        instances=_required_name(
            entry.get("instances"), f"{where}.instances", "instance-name glob"
        ),
        cell=(
            None
            if cell is None
            else _required_name(cell, f"{where}.cell", "master-name glob")
        ),
        net=net,
        same_as=same_as,
        raw=dict(entry),
    )


def parse_power_domains(option: Any) -> list[PowerDomain]:
    """The ``domains`` of an ``options.power_connectivity`` value, as
    :class:`PowerDomain` entries -- ``[]`` when the option is not an object
    or does not carry the key.

    A wrong-shaped value is a clean request error, like every other option
    parser: a non-empty JSON array of objects, each accepting only ``pin``,
    ``instances``, ``cell`` and ``net``; ``pin`` and ``instances`` are
    non-empty strings, ``cell`` an optional non-empty string, and ``net``
    either a non-empty net-name string or ``{"same_as": {"instance": ...,
    "pin": ...}}``. An empty list is refused rather than read as "no
    domains": it names nothing, so it cannot be the declaration a caller
    meant to make -- the discipline an empty ``expected_nets`` already
    follows.
    """
    if not isinstance(option, dict) or "domains" not in option:
        return []
    raw = option["domains"]
    if not isinstance(raw, list) or not raw:
        raise LvsError(
            "options.power_connectivity.domains must be a non-empty JSON array "
            f"of domain objects, e.g. [{_DOMAIN_EXAMPLE}]"
        )
    return [_parse_domain(index, entry) for index, entry in enumerate(raw)]


def _glob_matches(name: str, pattern: str) -> bool:
    """Case-insensitive ``fnmatch`` on both sides' upper case -- never
    :func:`fnmatch.fnmatch`, which folds case only on a case-insensitive
    filesystem, a platform-dependent match."""
    return fnmatchcase(name.upper(), pattern.upper())


def domain_matches(domain: PowerDomain, row: dict[str, Any]) -> bool:
    """Whether ``row``, one :func:`_power_pin_connections` row, is an
    instance the entry ``domain`` claims."""
    if row["pin"] != domain.pin or not _glob_matches(row["instance"], domain.instances):
        return False
    return domain.cell is None or _glob_matches(row["cell"], domain.cell)


def _same_as_net(
    where: str, anchor: tuple[str, str], rows: Sequence[dict[str, Any]]
) -> str:
    """The one net an anchor's rows reach, or why they name none -- naming the
    checked `rows` that carry its pin; `where` is the request path of the
    entry's `net.same_as`."""
    instance, pin = anchor
    named = f"instance {instance!r} pin {pin!r}"
    nets = {
        None if row["net"] is None else row["net"].upper()
        for row in rows
        if row["pin"] == pin and row["instance"].upper() == instance
    }
    if not nets:
        raise LvsError(
            f"{where} names {named}, which no checked layout-side instance "
            "carries as a power/ground pin: the pin is outside this run's "
            "power/ground pin universe or is a well/substrate-layer pin in "
            "excluded_pins, or the instance name is misspelt -- names are "
            "matched case-insensitively and are those of this run's extracted "
            f"layout netlist; {_describe_pin_carriers(rows, pin)}"
        )
    if len(nets) > 1:
        raise LvsError(
            f"{where} names {named}, which resolves to {len(nets)} different "
            f"nets ({', '.join(sorted(str(name) for name in nets))}) -- anchor "
            "the domain on an instance whose pin reaches exactly one net"
        )
    (net,) = nets
    if net is None:
        raise LvsError(
            f"{where} names {named}, whose pin reaches no net at all -- "
            "anchor the domain on an instance whose pin is connected"
        )
    return net


def resolve_power_domains(
    domains: Sequence[PowerDomain] | None, rows: Sequence[dict[str, Any]]
) -> list[PowerDomain]:
    """``domains`` with every ``same_as`` anchor replaced by the net that
    instance's pin actually reaches, read off the same ``rows`` the findings
    grade -- so a request never spells an anonymous ``$N``. Anchors are not
    chained: each resolves against the observed rows alone. An anchor no
    instance carries, one on no net, or one naming several nets is a clean
    request error; it cannot name a net, and guessing one would grade the
    domain against anything.

    The resolved net is upper-cased, as a literal ``net`` is: the findings
    compare ``row["net"].upper()`` against it, and an in-process extraction
    keeps a label's case (``vdd_sw``). ``cell`` narrows the instances an entry
    *claims*, not where its anchor may sit -- the anchor is typically another
    master (the I/O pad or power switch that supplies the domain)."""
    resolved: list[PowerDomain] = []
    for domain in domains or ():
        if domain.same_as is None:
            resolved.append(domain)
            continue
        where = f"options.power_connectivity.domains[{domain.index}].net.same_as"
        resolved.append(replace(domain, net=_same_as_net(where, domain.same_as, rows)))
    return resolved


class PowerGradeUnit(NamedTuple):
    """One group of a pin name's rows that is graded together against one
    expected net (issue #8996). ``source`` is the request spelling that
    declared ``expected`` and ``declaration`` its short form for a remedy
    text; ``domain`` is the entry a declared domain's unit belongs to, and
    ``None`` for the instances no entry claims."""

    rows: Sequence[dict[str, Any]]
    expected: str | None
    source: str
    declaration: str
    domain: PowerDomain | None


_EXPECTED_NETS = ("options.power_connectivity.expected_nets", "expected_nets")


def power_grade_units(
    entries: Sequence[dict[str, Any]],
    expected: str | None,
    pin_domains: Sequence[PowerDomain],
) -> list[PowerGradeUnit]:
    """The grading units of one pin name's ``entries`` (issue #8996): with no
    declared domain there is exactly one, the pin's rows under ``expected``
    -- the pre-#8996 behaviour. Otherwise one unit per resolved entry naming
    the pin, in request order, each under its own net, followed by the
    instances no entry claimed under ``expected``. An entry's glob is
    evaluated on its own, so two entries may claim the same instance; that
    is then graded twice, and `power.merged_domains` reports the overlap."""
    if not pin_domains:
        return [PowerGradeUnit(entries, expected, *_EXPECTED_NETS, None)]
    units: list[PowerGradeUnit] = []
    claimed: set[int] = set()
    for domain in pin_domains:
        rows = [row for row in entries if domain_matches(domain, row)]
        claimed.update(id(row) for row in rows)
        units.append(
            PowerGradeUnit(
                rows,
                domain.net,
                f"options.power_connectivity.domains[{domain.index}]",
                f"domains[{domain.index}]",
                domain,
            )
        )
    units.append(
        PowerGradeUnit(
            [row for row in entries if id(row) not in claimed],
            expected,
            *_EXPECTED_NETS,
            None,
        )
    )
    return units


def unmatched_power_domains(
    domains: Sequence[PowerDomain] | None, rows: Sequence[dict[str, Any]]
) -> list[dict[str, Any]]:
    """``power_connectivity.unmatched_domains`` (issue #8996): every declared
    entry whose glob matched no checked instance, as ``{"index", "domain"}``
    -- the entry's position in the request list and the entry as written.

    Such an entry was never exercised: nothing was checked for it, which
    reads identically to "checked and found correct" in ``status`` and
    ``findings``. The #1978 lesson for ``expected_nets``, repeated here: a
    consumer requiring every declared domain to have been checked must
    assert this list is empty.
    """
    return [
        {"index": domain.index, "domain": domain.raw}
        for domain in domains or ()
        if not any(domain_matches(domain, row) for row in rows)
    ]


def _contested_rows(
    domain: PowerDomain,
    on_net: Sequence[dict[str, Any]],
    pin_domains: Sequence[PowerDomain],
) -> list[dict[str, Any]]:
    """The ``on_net`` rows (those reaching ``domain``'s net) that are not
    exclusively its own: an instance *outside* the entry, or one inside it that
    another entry naming the same net claims too -- two overlapping entries
    for one net split a domain in two even when neither has an outsider."""
    return [
        row
        for row in on_net
        if not domain_matches(domain, row)
        or any(
            other is not domain
            and other.net == domain.net
            and domain_matches(other, row)
            for other in pin_domains
        )
    ]


def merged_domain_findings(
    entries: Sequence[dict[str, Any]], pin_domains: Sequence[PowerDomain]
) -> list[dict[str, Any]]:
    """``power.merged_domains`` for every declared domain of one pin name
    whose resolved net an instance *outside* it also reaches, or an instance
    of it that a second entry naming the same net claims too (issue #8996):
    the declared supply domains are not distinct, the signature of a short
    between two domains -- or of a declaration that splits one domain in two.
    Without this rule a short between the domains passes as two clean ones.

    ``entries`` are that pin's rows and ``pin_domains`` its resolved entries,
    in request order; an entry that claimed no row yields nothing here (it is
    ``unmatched_domains``' to report). ``nets`` is the one group on the
    merged net, domain and outsiders alike; ``instance_count`` the pin's row
    count, as for every sibling rule.
    """
    findings: list[dict[str, Any]] = []
    for domain in pin_domains:
        if not any(domain_matches(domain, row) for row in entries):
            continue
        on_net = [row for row in entries if (row["net"] or "").upper() == domain.net]
        contested = _contested_rows(domain, on_net, pin_domains)
        if not contested:
            continue
        scope = f"instances matching {domain.instances!r}"
        if domain.cell is not None:
            scope += f" of cell matching {domain.cell!r}"
        shared = sorted(
            {
                other.index
                for other in pin_domains
                if other is not domain
                and any(domain_matches(other, row) for row in contested)
            }
        )
        if shared:
            scope += ", shared with " + ", ".join(f"domains[{i}]" for i in shared)
        findings.append(
            {
                "rule": RULE_POWER_MERGED_DOMAINS,
                "severity": "error",
                "pin": domain.pin,
                "expected_net": domain.net,
                "domain_index": domain.index,
                "description": (
                    f"standard-cell power/ground pin {domain.pin!r}: the power "
                    "domain declared by "
                    f"options.power_connectivity.domains[{domain.index}] "
                    f"({scope}) resolves to net {domain.net!r}, which "
                    f"{len(contested)} instance(s) of this pin outside it, or "
                    "claimed again by another entry for the same net, also "
                    "reach "
                    f"-- {_describe_power_net_groups(_power_net_groups(on_net))}. "
                    "A declared domain must stay on a net of its own: "
                    "instances outside it on the same net mean the two supply "
                    "domains are shorted together, and two entries claiming "
                    "one instance for one net mean the declaration splits one "
                    "domain in two. Declare those instances in a "
                    "domain of their own, or fix the short between the domains"
                    f"{_ground_pin_caveat(domain.pin)}"
                ),
                "instance_count": len(entries),
                "nets": _power_net_groups(on_net),
            }
        )
    return findings
