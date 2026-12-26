"""``klt pex``'s ``body_bias`` block (issue #1983), split out of
:mod:`klayout_tools.pex` for its size-ratchet ceiling (issue #6559) -- the
``signoff_yield_disclosure`` precedent: a pure function over an extraction
report, re-imported into ``pex`` by name so ``pex.<name>`` keeps resolving.

``klt pex --engine klayout-runset`` adds one verdict to the vocabulary below,
``"not_assessed"``. Issue #6559 reported it unconditionally: nothing had
measured a runset leg's bodies. Since issue #11088 the leg *is* measured, off
the runset's own ``devices[]``/``nets[]`` (:func:`_runset_body_bias_report`),
and ``"not_assessed"`` is what it reports where that netlist does not carry
enough to decide.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from .extract_runset_flags import RUNSET_ENGINE

#: Issue #1983: ``body_bias.status`` values -- whether the extracted netlist
#: this run re-simulated has a DC bias path for every device body.
#
#: - ``"biased"``: every PMOS body terminal resolved to a real, named net, so
#:   both legs' operating points are comparable.
#: - ``"unbiased"``: at least one PMOS body landed on an anonymous,
#:   KLayout-synthesized net with **no DC bias path at all** (``klt
#:   extract``'s own ``unbiased_pmos_body_nets[]``, issue #555). Per
#:   ``docs/cli/extract.md`` -> "Coverage", that makes a full-circuit
#:   resimulation of the extracted netlist "physically wrong, not merely
#:   imprecise" -- the run converges and produces numbers, and those numbers
#:   are not comparable to the schematic leg's.
#
#: A ``--engine klayout-runset`` leg (issue #11088) reads the same two
#: verdicts off its own netlist, for the body of every MOS device of either
#: polarity: see :func:`_runset_body_bias_report`.
#
#: Deliberately a *separate* verdict from this command's top-level
#: ``status``, which stays exactly what it has always been (every graded
#: ``delta[]`` row met its tolerance). See :func:`_body_bias_report`.
BODY_BIAS_BIASED = "biased"
BODY_BIAS_UNBIASED = "unbiased"
#: Issue #4245: every reported-unbiased net was merged into a schematic net by
#: a caller's ``--tie-net`` declaration. Deliberately not ``"biased"``: that
#: means the *layout* drew the bias path.
BODY_BIAS_TIED = "tied"
#: ``body_bias.tied[].source`` for a ``--tie-net`` tie.
TIE_SOURCE_DECLARED = "declared"

#: Issue #6559: the extraction came from ``--engine klayout-runset``. Since
#: issue #11088 that leg is assessed like any other, so this verdict now means
#: "looked, and the netlist does not carry enough to decide" -- never a clean
#: result. ``body_bias.reason`` (additive, only beside this status) says which
#: of the :func:`_runset_body_bias_report` limits applied.
BODY_BIAS_NOT_ASSESSED = "not_assessed"
BODY_BIAS_REASON_NO_DEVICES = "devices_not_reported"
BODY_BIAS_REASON_HIERARCHICAL = "hierarchical_netlist"
BODY_BIAS_REASON_UNKNOWN_CLASS = "unknown_device_class"

#: The key a multi-top run's combined report carries its already-reduced
#: ``body_bias`` block under, so :func:`_body_bias_report` returns it instead
#: of re-deriving one from the first top's ``devices[]``.
_COMBINED_BODY_BIAS = "combined_body_bias"

_DC_PATH_BIASED = "biased"
_DC_PATH_UNBIASED = "unbiased"
_DC_PATH_UNDECIDED = "undecided"
#: ``device_class_kinds`` tokens (``klt extract --engine klayout-runset``)
#: through which a DC path is followed, and the ones known to block it. A
#: class of any other kind, or one the report does not type, leaves the
#: decision open.
_DC_CONDUCTING_KINDS = frozenset({"resistor", "resistor_with_bulk", "inductor"})
_DC_BLOCKING_KINDS = frozenset(
    {"mos3", "mos4", "bjt3", "bjt4", "capacitor", "capacitor_with_bulk", "diode"}
)
_ANONYMOUS_NET = re.compile(r"\$[0-9]+")


def _not_assessed(reason: str | None) -> dict[str, Any]:
    report: dict[str, Any] = {
        "status": BODY_BIAS_NOT_ASSESSED,
        "unbiased_device_count": None,
        "unbiased_nets": None,
        "unbiased_pmos_body_nets": None,
    }
    if reason:
        report["reason"] = reason
    return report


def _measured(status: str, entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "status": status,
        "unbiased_device_count": len(entries),
        "unbiased_nets": sorted(
            {entry["net"] for entry in entries if entry["net"] is not None}
        ),
        "unbiased_pmos_body_nets": list(entries),
    }


def _is_anonymous(name: str, reported: Mapping[str, bool]) -> bool:
    """Whether ``name`` is KLayout's own ``$N`` placeholder in the written
    netlist.

    A real name is never a placeholder -- including one an anonymous net
    adopted on the merged route (a curated label or a declared port,
    :mod:`klayout_tools.pex_merged_leg`): the netlist the leg re-simulated
    spells it that way, so the body sits on a named net. The ``$N`` spelling
    alone cannot decide, because a drawn ``$1`` label looks the same;
    ``reported`` is the runset report's ``nets[]`` verdict by name
    (``structural_id`` is set exactly for a synthesized name). The
    placeholder reading stands for a name ``nets[]`` does not carry."""
    if _ANONYMOUS_NET.fullmatch(name.removeprefix("\\")) is None:
        return False
    return reported.get(name, True)


def _conductive_nets(
    device: Mapping[str, Any], kinds: Mapping[str, str]
) -> list[str] | None:
    """The nets a DC path may leave ``device`` through, ``[]`` for a device
    known to block one, or ``None`` when the device's class is not typed."""
    nets = device["nets"]
    if "g" in nets:
        return []
    kind = kinds.get(device["class"])
    if kind in _DC_CONDUCTING_KINDS:
        return [
            net for terminal, net in nets.items() if terminal != "w" and net is not None
        ]
    return [] if kind in _DC_BLOCKING_KINDS else None


def _dc_path_verdict(
    body_net: str | None,
    devices_on_net: Mapping[str, list[Mapping[str, Any]]],
    kinds: Mapping[str, str],
    anonymous: Mapping[str, bool],
    verdicts: dict[str, str],
) -> str:
    """Whether the body on ``body_net`` has a DC bias path: a named net, or
    one reached through DC-conducting devices (a well or substrate tap).

    The walk crosses only conducting devices, so every net it reaches shares
    the body's verdict and one result is cached for all of them."""
    if body_net is None:
        return _DC_PATH_UNBIASED
    if body_net in verdicts:
        return verdicts[body_net]
    seen = {body_net}
    queue = [body_net]
    undecided = False
    while queue:
        net = queue.pop()
        if not _is_anonymous(net, anonymous):
            verdicts.update(dict.fromkeys(seen, _DC_PATH_BIASED))
            return _DC_PATH_BIASED
        for device in devices_on_net.get(net, ()):
            conductive = _conductive_nets(device, kinds)
            if conductive is None:
                undecided = True
            elif net in conductive:
                fresh = [other for other in conductive if other not in seen]
                seen.update(fresh)
                queue.extend(fresh)
    verdict = _DC_PATH_UNDECIDED if undecided else _DC_PATH_UNBIASED
    verdicts.update(dict.fromkeys(seen, verdict))
    return verdict


def _runset_body_bias_report(extract_report: Mapping[str, Any]) -> dict[str, Any]:
    """The ``body_bias`` block of a ``--engine klayout-runset`` leg (issue
    #11088), read off the runset's own ``devices[]`` and ``nets[]``.

    **What a body is.** A device with a ``g`` terminal is a MOS device of
    either polarity -- a runset's class names are the PDK's own, so there is
    no ``deck.pfet_class`` to match -- and its ``b`` terminal is the body. A
    bipolar's ``b`` is its base: no ``g``, so it is never assessed.

    **The DC-path rule.** A body has a DC bias path when its net carries a
    name, or reaches a named net through devices whose KLayout class conducts
    DC (``device_class_kinds`` ``resistor``, ``resistor_with_bulk`` or
    ``inductor``: a well or substrate tap such as IHP's ``ntap1``/``ptap1``,
    or a resistor). A junction diode, a capacitor and every transistor block
    one. So a well the runset left anonymous is ``biased`` when a tap device
    joins it to a labelled rail, and ``unbiased`` when nothing does.

    **``unbiased_pmos_body_nets`` under this engine** holds every unbiased
    MOS body, of either polarity: the name is the block's shared shape, and
    the count beside it is not a PMOS-only count either.

    **``not_assessed`` reasons** (``reason``): ``devices_not_reported`` when
    the report carries no ``devices[]``; ``hierarchical_netlist`` when the
    runset wrote devices outside the selected circuit, whose bodies
    ``devices[]`` does not describe (re-run the runset flat to assess them);
    ``unknown_device_class`` when a body net with no path reaches a device
    whose class the report does not type. A floating body found in the
    selected circuit still reads ``unbiased`` beside either limit -- a known
    defect outranks an unknown. Counts then describe the selected circuit
    alone, as ``extraction.extra_circuits`` already discloses.

    Nets are reported as the written netlist spells them, which is why the
    merged route renames ``devices[]`` before this runs
    (:mod:`klayout_tools.pex_merged_leg`). A net that adopted a curated
    label or a declared port there is a named net: its body reads ``biased``,
    as the curated engine would read the same label.
    """
    devices = extract_report.get("devices")
    if not isinstance(devices, list):
        return _not_assessed(BODY_BIAS_REASON_NO_DEVICES)
    kinds = extract_report.get("device_class_kinds") or {}
    anonymous = {
        net["name"]: net.get("structural_id") is not None
        for net in extract_report.get("nets") or []
        if isinstance(net, Mapping)
    }
    devices_on_net: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for device in devices:
        for net in device["nets"].values():
            if net is not None:
                devices_on_net[net].append(device)
    entries: list[dict[str, Any]] = []
    verdicts: dict[str, str] = {}
    undecided = False
    for device in devices:
        nets = device["nets"]
        if "g" in nets and "b" in nets:
            verdict = _dc_path_verdict(
                nets["b"], devices_on_net, kinds, anonymous, verdicts
            )
            if verdict == _DC_PATH_UNBIASED:
                entries.append({"device": device["name"], "net": nets["b"]})
            undecided = undecided or verdict == _DC_PATH_UNDECIDED
    return _reduce_body_bias(
        entries, undecided, bool(extract_report.get("extra_circuits"))
    )


def _reduce_body_bias(
    entries: Sequence[Mapping[str, Any]], undecided: bool, hierarchical: bool
) -> dict[str, Any]:
    """Worst verdict first: a body known to be unbiased, then a limit that
    left the others undecided, then a clean ``biased``."""
    if entries:
        return _measured(BODY_BIAS_UNBIASED, entries)
    if hierarchical:
        return _not_assessed(BODY_BIAS_REASON_HIERARCHICAL)
    if undecided:
        return _not_assessed(BODY_BIAS_REASON_UNKNOWN_CLASS)
    return _measured(BODY_BIAS_BIASED, [])


def _combine_body_bias(blocks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The combined ``body_bias`` of a multi-top run whose tops were each
    assessed by :func:`_runset_body_bias_report` (issue #11088): never cleaner
    than the worst top. Any ``unbiased`` top gives ``unbiased`` with every
    unbiased top's count and entries; otherwise any ``not_assessed`` top gives
    ``not_assessed`` with those tops' reasons; otherwise ``biased``.

    The per-top blocks are reduced rather than the tops' ``devices[]``
    concatenated: each top numbers its own anonymous nets, so one top's
    floating ``\\$7`` must not be joined to another top's tapped ``\\$7``."""
    statuses = [block["status"] for block in blocks]
    if BODY_BIAS_UNBIASED in statuses:
        known = [block for block in blocks if block["status"] == BODY_BIAS_UNBIASED]
        return _measured(
            BODY_BIAS_UNBIASED,
            [entry for block in known for entry in block["unbiased_pmos_body_nets"]],
        )
    if BODY_BIAS_NOT_ASSESSED in statuses:
        reasons = dict.fromkeys(
            block["reason"] for block in blocks if block.get("reason")
        )
        return _not_assessed(", ".join(reasons) or None)
    return _measured(BODY_BIAS_BIASED, [])


def _body_bias_report(
    extract_report: Mapping[str, Any],
    ties: Sequence[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """The ``body_bias`` block (issue #1983): whether the extracted netlist
    this run re-simulated actually has a DC bias path for every device body.

    Built from the extraction this command drove itself -- ``klt extract``
    already detects the condition and reports it as
    ``unbiased_pmos_body_nets[]`` (issue #555), so nothing here re-derives
    it; this reduces that array to a verdict plus its counts and carries the
    entries through into `klt pex`'s own envelope. A runset leg has no such
    array: its verdict is read off the netlist itself
    (:func:`_runset_body_bias_report`), or carried from the per-top verdicts
    of a multi-top run (:func:`_combine_body_bias`).

    **Why this belongs in the `klt pex` report and not only in the
    extraction's.** ``docs/cli/extract.md`` states that a PMOS body on an
    anonymous, synthesized net has no DC bias path at all, which makes a
    full-circuit resimulation of that netlist *physically wrong, not merely
    imprecise*. `klt pex`'s entire output is such a resimulation, compared
    row-by-row against a schematic leg -- so this condition does not merely
    reduce the precision of a ``delta[]`` row, it invalidates the comparison
    the row reports. A `klt pex` record is also the artifact
    ``docs/design-evidence-tiers.md`` item 7 is cited from, and that record
    never carried the extraction's own JSON: a reader of the evidence had no
    way to tell a post-layout number measured on a properly-biased netlist
    from one measured on a floating-body netlist. That is the gap issue
    #1983 reported.

    **Reported, not enforced.** ``status`` is untouched: a run whose deltas
    all met tolerance still reports ``status: "pass"`` with
    ``body_bias.status: "unbiased"``. Whether an unbiased body should
    invalidate the verdict is a policy question for the consumer of the
    evidence (see ``docs/cli/signoff.md`` and
    ``docs/design-evidence-tiers.md`` item 7), not one this command answers
    on the caller's behalf -- and answering it here would retroactively fail
    every design on a PDK whose deck has no well-tap mechanism, which is a
    separate decision from making the condition visible.

    ``unbiased_pmos_body_nets`` is carried verbatim (same field name, same
    ``{"device", "net"}`` entry shape as ``klt extract``'s own) rather than
    re-spelled, so a reader who knows one artifact already knows the other.
    """
    if extract_report.get("engine") == RUNSET_ENGINE:
        combined = extract_report.get(_COMBINED_BODY_BIAS)
        if isinstance(combined, dict):
            return dict(combined)
        return _runset_body_bias_report(extract_report)
    entries = list(extract_report.get("unbiased_pmos_body_nets") or [])
    unbiased_nets = sorted({entry["net"] for entry in entries})
    report: dict[str, Any] = {
        "status": BODY_BIAS_UNBIASED if entries else BODY_BIAS_BIASED,
        "unbiased_device_count": len(entries),
        "unbiased_nets": unbiased_nets,
        "unbiased_pmos_body_nets": entries,
    }
    if ties:
        # Issue #4245: additive. `unbiased_*` above keep reporting what the
        # layout drew; the caller's declared ties are stated beside them, so
        # "tied by declaration" never reads as a drawn tap.
        report["tied"] = [
            {
                "extracted_net": extracted,
                "schematic_net": schematic,
                "source": TIE_SOURCE_DECLARED,
            }
            for extracted, schematic in ties
        ]
        if {extracted for extracted, _ in ties} >= set(unbiased_nets):
            report["status"] = BODY_BIAS_TIED
    return report
