"""Driver->sink Elmore delay and matched-set statistics for ``klt extract
--parasitics`` (issue #9674).

``parasitics.nets[]`` already carries a net's lumped C, each terminal's star
leg R and its coupling pairs, but nothing that says how *late* a sink sees an
edge, and nothing that compares nets with each other. A matched bus could only
be graded on "the Cs are equal". This module adds both, as **report-only
post-processing** of what the emitter already wrote: it reads the finished
``nets[]`` entries and changes no emitted netlist, extraction value or
existing field.

* ``--parasitics-delay DEVICE.TERMINAL`` (repeatable) names the driving
  terminal -- the same ``terminals[].device`` / ``terminals[].terminal``
  spelling the report carries. :func:`attach_delays` then computes,
  per net, the first-order Elmore delay from that terminal to every other
  terminal on the topology that was actually emitted, and writes
  ``terminals[].delay_ps``, ``delay_ps`` (the worst sink), ``delay_model`` and
  ``delay_driver``. A net the delay cannot be computed for gets ``null`` and a
  ``warnings`` entry; a driver is never inferred.
* ``parasitics.set_statistics`` is added when ``--parasitics-net-pattern``
  selected more than one net: ``min`` / ``max`` / ``spread`` and the worst
  adjacent pair of ``c_ff``, ``r_ohm`` and ``delay_ps``.

The model is deliberately small. Elmore is the first moment of the impulse
response, ``T(sink) = sum_k R(shared path to k and sink) * C_k`` on an RC
tree; it is exact for none of the waveforms a SPICE run produces and is
reported as an **estimate** (``parasitics.delay.estimate``). Both emitted
topologies are trees, so the kernel is :func:`elmore_delays`:

``elmore_star``
    The driver's own leg R to the hub, the hub's ground C plus coupling, and
    one leg R to each sink. A star leg carries no capacitance, so every sink
    of one net sees the same delay: ``R(driver leg) * C(hub)``.
``elmore_ladder``
    A ``--distributed-rc`` net: segment resistors between adjacent legs, one
    ground C per leg, coupling on the middle leg (the net's own hub).

Coupling capacitance to other nets is counted as grounded at this net's hub
(the neighbour is held quiet, Miller factor 1); there is no switching-
aggressor derating. ``--parasitic-variant drop-c-ground`` / ``drop-c-coupling``
remove the capacitance they did not emit, so the estimate describes the
written network, not the extracted one.

Like the rest of the parasitics subsystem this is a **private implementation
module, not part of the public API**.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from .extract_base import ExtractError
from .extract_report_canonicalize import structural_net_name

if TYPE_CHECKING:
    from .extract_netselect import NetSelectors
    from .extract_parasitic_body import ParasiticVariants

#: ``ohm * fF`` is ``1e-15 s``, i.e. ``1e-3 ps``.
PS_PER_OHM_FF = 1e-3

#: ``parasitics.delay.model``: the delay family. The per-net ``delay_model``
#: names the topology it was evaluated on.
DELAY_MODEL = "elmore"
STAR_MODEL = "elmore_star"
LADDER_MODEL = "elmore_ladder"

#: How ``set_statistics[].worst_adjacent_pair`` orders nets before pairing
#: neighbours, echoed as ``set_statistics.adjacency``.
ADJACENCY_ORDER = "natural-sorted net name (anonymous nets by attachment)"

#: ``parasitics.model.delay`` -- present only under ``--parasitics-delay``, so
#: a run without the flag keeps ``model`` byte-identical.
DELAY_MODEL_SCOPE = (
    f"first-order Elmore delay (sum of R*C along the driver->sink path) on the "
    f"emitted topology -- `{STAR_MODEL}` for the lumped star, `{LADDER_MODEL}` "
    "for a --distributed-rc ladder. An estimate (`parasitics.delay.estimate`), "
    "not a field solve or a SPICE transient: coupling to other nets counts as "
    "grounded (neighbours held quiet), sinks carry no pin capacitance so every "
    "sink of a star sees the same delay, and there is no slew, skew or "
    "higher-moment term"
)

_REPORT_SET_STATISTICS = "set_statistics"

#: ``set_statistics`` key -> the ``nets[]`` field it summarises.
_QUANTITIES = (
    ("c_ff", "capacitance_ff"),
    ("r_ohm", "resistance_ohm"),
    ("delay_ps", "delay_ps"),
)

_MAX_NAMED_NETS = 8

_Edge = tuple[str, str, float]


@dataclass(frozen=True)
class DelayDriver:
    """One ``--parasitics-delay DEVICE.TERMINAL`` value."""

    device: str
    terminal: str

    @property
    def spelling(self) -> str:
        return f"{self.device}.{self.terminal}"


def parse_delay_drivers(
    values: Sequence[str] | None, *, parasitics: bool
) -> tuple[DelayDriver, ...]:
    """The requested drivers, in given order with repeats dropped; ``()`` when
    the flag was not given.

    A value splits on its **last** ``.`` -- a terminal name never contains one
    but a hierarchical device name can (``XI0.M1.D`` is device ``XI0.M1``,
    terminal ``D``). Anything without both halves is refused rather than read
    as a guess, as is the flag without ``--parasitics`` (there is no net model
    to take a delay on).
    """
    if not values:
        return ()
    if not parasitics:
        raise ExtractError("--parasitics-delay requires --parasitics")
    drivers: dict[tuple[str, str], DelayDriver] = {}
    for raw in values:
        device, _, terminal = raw.strip().rpartition(".")
        if not device or not terminal:
            raise ExtractError(
                f"--parasitics-delay {raw!r} must be DEVICE.TERMINAL, the "
                "`terminals[].device` and `terminals[].terminal` spelling of "
                "the driving device terminal (e.g. M1.D)"
            )
        drivers.setdefault((device, terminal), DelayDriver(device, terminal))
    return tuple(drivers.values())


# ---------------------------------------------------------------------------
# The Elmore kernel
# ---------------------------------------------------------------------------


def elmore_delays(
    edges: Iterable[_Edge], node_c_ff: Mapping[str, float], source: str
) -> dict[str, float]:
    """Elmore delay in ps from ``source`` to every node it reaches.

    ``edges`` are undirected ``(node_a, node_b, resistance_ohm)`` resistors,
    ``node_c_ff`` the capacitance to ground at each node (absent means 0).
    The source is an ideal voltage source: its own capacitance is not charged
    through any resistor, so it contributes nothing. For a node ``n`` on the
    tree rooted at ``source``, ``T(n) = T(parent) + R(edge) * C(subtree
    below the edge)``, which is the textbook ``sum_k R_shared(k, n) * C_k``
    evaluated in one pass.

    Raises :class:`ValueError` when the resistors contain a loop -- Elmore on
    a mesh needs a different algorithm, and a wrong tree would give a wrong
    number silently.
    """
    adjacency: dict[str, list[tuple[str, float, int]]] = {}
    for index, (a, b, ohms) in enumerate(edges):
        adjacency.setdefault(a, []).append((b, ohms, index))
        adjacency.setdefault(b, []).append((a, ohms, index))

    order = [source]
    seen = {source}
    # child -> (parent, edge index, edge ohms); the source has no entry.
    up: dict[str, tuple[str, int, float]] = {}
    for node in order:  # grows while iterated: a breadth-first walk
        for neighbour, ohms, index in adjacency.get(node, ()):
            if node in up and up[node][1] == index:
                continue
            if neighbour in seen:
                raise ValueError(
                    f"the resistors form a loop through {node!r} and "
                    f"{neighbour!r}, so there is no RC tree to take Elmore on"
                )
            seen.add(neighbour)
            up[neighbour] = (node, index, ohms)
            order.append(neighbour)

    below_ff = {node: float(node_c_ff.get(node, 0.0)) for node in order}
    for node in reversed(order[1:]):
        below_ff[up[node][0]] += below_ff[node]
    delay_ps = {source: 0.0}
    for node in order[1:]:
        parent, _, ohms = up[node]
        delay_ps[node] = delay_ps[parent] + ohms * below_ff[node] * PS_PER_OHM_FF
    return delay_ps


# ---------------------------------------------------------------------------
# One net
# ---------------------------------------------------------------------------


class _NotComputable(Exception):
    """A net no delay can be taken on; ``str(exc)`` is the warning reason."""


def _coupling_ff(net: Mapping[str, Any], variants: ParasiticVariants | None) -> float:
    """Capacitance to other nets that the written network really carries --
    ``coupled[]`` still lists the pairs under ``drop-c-coupling``."""
    if variants is not None and variants.drop_c_coupling:
        return 0.0
    return sum(c.get("capacitance_ff", 0.0) for c in net.get("coupled") or ())


def _star_tree(
    net: Mapping[str, Any], variants: ParasiticVariants | None
) -> tuple[list[_Edge], dict[str, float]]:
    hub = net["hub_net"]
    ground_ff = net["capacitance_ff"]
    if variants is not None and variants.drops_c_ground(net["net"]):
        ground_ff = 0.0  # the star's ground capacitor was never written
    # A hub-only terminal (`drop-r`, `drop-r-body`) *is* the hub node.
    edges = [
        (t["leg_net"], hub, t["resistance_ohm"])
        for t in net["terminals"]
        if t["leg_net"] != hub
    ]
    return edges, {hub: ground_ff + _coupling_ff(net, variants)}


def _ladder_tree(
    net: Mapping[str, Any], variants: ParasiticVariants | None
) -> tuple[list[_Edge], dict[str, float]]:
    edges = [(s["net_a"], s["net_b"], s["resistance_ohm"]) for s in net["segments"]]
    node_c_ff = {t["leg_net"]: t["capacitance_ff"] for t in net["terminals"]}
    hub = net["hub_net"]  # the middle leg: where coupling attaches
    node_c_ff[hub] = node_c_ff.get(hub, 0.0) + _coupling_ff(net, variants)
    return edges, node_c_ff


_TOPOLOGIES: dict[
    str, tuple[str, Callable[..., tuple[list[_Edge], dict[str, float]]]]
] = {
    "lumped": (STAR_MODEL, _star_tree),
    "distributed": (LADDER_MODEL, _ladder_tree),
}


def _find_driver(
    net: Mapping[str, Any], drivers: Sequence[DelayDriver]
) -> tuple[int, DelayDriver]:
    """The index of the net's driving terminal in ``terminals[]``."""
    hits = [
        (index, driver)
        for index, terminal in enumerate(net.get("terminals") or ())
        for driver in drivers
        if (terminal.get("device"), terminal.get("terminal"))
        == (driver.device, driver.terminal)
    ]
    if not hits:
        wanted = ", ".join(d.spelling for d in drivers)
        raise _NotComputable(
            f"none of the requested driver(s) {wanted} is a terminal of it"
        )
    if len(hits) > 1:
        raise _NotComputable(
            "more than one requested driver sits on it, so no driver is assumed"
        )
    return hits[0]


def _terminal_delays(
    net: Mapping[str, Any], times: Mapping[str, float]
) -> list[float | None]:
    """Each terminal's delay in ``terminals[]`` order; ``None`` for one whose
    node the driver does not reach."""
    return [
        None if (value := times.get(t["leg_net"])) is None else round(value, 6)
        for t in net["terminals"]
    ]


def _compute_net_delay(
    net: dict[str, Any],
    drivers: Sequence[DelayDriver],
    variants: ParasiticVariants | None,
) -> None:
    """Write the delay fields onto ``net``, or raise :class:`_NotComputable`."""
    rc_model = net.get("rc_model")
    if rc_model not in _TOPOLOGIES:
        raise _NotComputable(
            f"its {rc_model!r} network is neither the star nor the distributed "
            "ladder Elmore is taken on"
        )
    if net.get("inductance_nh"):
        raise _NotComputable(
            "it carries a series inductor (--mom-rlc-inductance-nh) that an "
            "RC Elmore estimate does not describe"
        )
    driver_index, driver = _find_driver(net, drivers)
    if len(net["terminals"]) < 2:
        raise _NotComputable(
            "its requested driver is its only terminal, so there is no sink"
        )
    model, build_tree = _TOPOLOGIES[rc_model]
    edges, node_c_ff = build_tree(net, variants)
    try:
        times = elmore_delays(
            edges, node_c_ff, net["terminals"][driver_index]["leg_net"]
        )
    except ValueError as exc:
        raise _NotComputable(str(exc)) from exc
    per_terminal = _terminal_delays(net, times)
    sinks = [
        delay
        for index, delay in enumerate(per_terminal)
        if index != driver_index and delay is not None
    ]
    if not sinks:
        raise _NotComputable("no sink terminal is connected to its driver")
    for terminal, delay in zip(net["terminals"], per_terminal, strict=True):
        terminal["delay_ps"] = delay
    net["delay_ps"] = max(sinks)
    net["delay_model"] = model
    net["delay_driver"] = driver.spelling


def _null_net_delay(net: dict[str, Any]) -> None:
    net["delay_ps"] = None
    net["delay_model"] = None
    net["delay_driver"] = None
    for terminal in net.get("terminals") or ():
        terminal["delay_ps"] = None


def _name_nets(names: Sequence[str]) -> str:
    shown = ", ".join(repr(n) for n in names[:_MAX_NAMED_NETS])
    extra = len(names) - _MAX_NAMED_NETS
    return f"{shown} and {extra} more" if extra > 0 else shown


def _attach_delays(
    report: dict[str, Any],
    drivers: Sequence[DelayDriver],
    variants: ParasiticVariants | None,
    warnings: list[str],
) -> None:
    unresolved: dict[str, list[str]] = {}
    for net in report.get("nets") or ():
        try:
            _compute_net_delay(net, drivers, variants)
        except _NotComputable as exc:
            _null_net_delay(net)
            unresolved.setdefault(str(exc), []).append(net["net"])
    for reason, names in unresolved.items():
        warnings.append(
            f"--parasitics-delay: delay_ps is null for net(s) {_name_nets(names)} "
            f"-- {reason}. See docs/cli/extract.md's '--parasitics-delay' section."
        )
    report["delay"] = {
        "model": DELAY_MODEL,
        "estimate": True,
        "unit": "ps",
        "drivers": [d.spelling for d in drivers],
    }
    report.setdefault("model", {})["delay"] = DELAY_MODEL_SCOPE


# ---------------------------------------------------------------------------
# Matched-set statistics
# ---------------------------------------------------------------------------


def _digit_run_key(run: str) -> tuple[int, str]:
    """A digit run's key without ``int()`` (it refuses over 4300 digits, which a
    label can have): fewer significant digits is smaller, then by spelling."""
    significant = run.lstrip("0")
    return len(significant), significant


def _attachments(net: Mapping[str, Any]) -> str:
    """The net's sorted ``<device>.<terminal>`` list: structure, not a counter."""
    terminals = net.get("terminals") or ()
    return ",".join(sorted(f"{t.get('device')}.{t.get('terminal')}" for t in terminals))


def _natural_key(net: Mapping[str, Any]) -> tuple[Any, ...]:
    """``bus2`` before ``bus10``. ``re.split`` with a capture group alternates
    text (even index) and digit runs (odd), so parts compare like with like.
    An anonymous ``\\$<n>`` net is ordered by its attachment-derived name (the
    one the canonical view reports), not its counter. Nets sharing one label
    (un-strapped islands) tie-break on terminals, then measured values --
    never ``net_id``: a renumbering must not change the reported pair."""
    attachments = _attachments(net)
    name = structural_net_name(net["net"], attachments)
    parts = [
        _digit_run_key(part) if index % 2 else part
        for index, part in enumerate(re.split(r"(\d+)", name))
    ]
    values = [(net.get(f) is None, net.get(f) or 0.0) for _, f in _QUANTITIES]
    return (parts, name, attachments, values)


def _worst_adjacent_pair(
    have: Sequence[tuple[Mapping[str, Any], float]],
) -> dict[str, Any] | None:
    """The neighbouring pair (in ``have``'s order) whose values differ most;
    the first such pair on a tie."""
    best: tuple[float, Mapping[str, Any], Mapping[str, Any]] | None = None
    for (first, a), (second, b) in zip(have, have[1:], strict=False):
        delta = abs(b - a)
        if best is None or delta > best[0]:
            best = (delta, first, second)
    if best is None:
        return None
    delta, first, second = best
    return {
        "nets": [first["net"], second["net"]],
        "net_ids": [first.get("net_id"), second.get("net_id")],
        "delta": round(delta, 6),
    }


def _quantity_statistics(
    matched: Sequence[Mapping[str, Any]], field_name: str
) -> dict[str, Any] | None:
    """``min`` / ``max`` / ``spread`` of one ``nets[]`` field over the nets
    that have it, plus the nets that do not (``excluded_nets``). ``None`` when
    no matched net carries it."""
    have = [(n, n[field_name]) for n in matched if n.get(field_name) is not None]
    if not have:
        return None
    values = [value for _, value in have]
    return {
        "min": min(values),
        "max": max(values),
        "spread": round(max(values) - min(values), 6),
        "worst_adjacent_pair": _worst_adjacent_pair(have),
        "excluded_nets": [n["net"] for n in matched if n.get(field_name) is None],
    }


def _pattern_members(
    nets: Iterable[Mapping[str, Any]], net_selectors: NetSelectors
) -> list[Mapping[str, Any]]:
    """The nets ``--parasitics-net-pattern`` matched in the layout, one per net
    (not per spelling): each resolved match joined to its emitted row by
    ``net_id``, or a bare ``{"net": name}`` when it has no row (no
    ground-eligible geometry). That has no quantity, so it is counted and
    listed in each ``excluded_nets`` rather than dropped."""
    rows = {n.get("net_id"): n for n in nets}
    return [
        rows.get(net_id, {"net": name})
        for net_id, name in net_selectors.parasitics_pattern_nets.items()
    ]


def _set_statistics(
    nets: Iterable[Mapping[str, Any]], net_selectors: NetSelectors | None
) -> dict[str, Any] | None:
    """Statistics over the nets ``--parasitics-net-pattern`` selected; ``None``
    unless that flag was given and selected more than one net."""
    if net_selectors is None or not net_selectors.parasitics_patterns:
        return None
    matched = sorted(_pattern_members(nets, net_selectors), key=_natural_key)
    if len(matched) < 2:
        return None
    statistics: dict[str, Any] = {
        "net_count": len(matched),
        "adjacency": ADJACENCY_ORDER,
    }
    for key, field_name in _QUANTITIES:
        statistics[key] = _quantity_statistics(matched, field_name)
    return statistics


def attach_delays(
    report: dict[str, Any] | None,
    drivers: Sequence[DelayDriver] | None,
    variants: ParasiticVariants | None,
    net_selectors: NetSelectors | None,
    warnings: list[str],
) -> None:
    """Add the ``--parasitics-delay`` fields and ``set_statistics`` to a
    finished ``parasitics`` block, in place.

    A no-op for ``report is None`` (no ``--parasitics``). With no driver and no
    pattern-matched pair the report is left byte-identical to a run without
    this module.
    """
    if report is None:
        return
    if drivers:
        _attach_delays(report, drivers, variants, warnings)
    statistics = _set_statistics(report.get("nets") or (), net_selectors)
    if statistics is not None:
        report[_REPORT_SET_STATISTICS] = statistics
