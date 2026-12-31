"""``klt pex`` multi-top mode: shaping the report (issue #5494).

The companion to :mod:`klayout_tools.pex_multi_top`, which owns the mode's
*mechanics* (normalising ``--top``, refusing what the mode does not define,
extracting each top and concatenating the results). This module owns what
the run then *reports*:

- :func:`_extraction_block` -- the ``extraction`` block for one
  ``run_extract`` report, built once from the combined report (the top-level
  field) and once per ``--top`` (each ``tops[]`` entry's own).
- :func:`_combine_extract_reports` / :func:`_combine_parasitics` -- one
  synthetic ``run_extract`` report describing the *combined* extracted
  netlist, reduced so it never reads cleaner than the worst top.
- :func:`_tops_block` -- the additive ``tops`` field, where per-top
  attribution lives.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any

from . import env_provenance
from ._provenance import content_hash
from .extract import SPICE_GLOBAL_GROUND_NODE
from .extract_resistance_graph_caps import ResistanceGraphCaps
from .extract_runset_flags import RUNSET_ENGINE
from .extract_substrate_global import (
    GlobalPortRenames,
    substrate_node_scope,
    with_deck_nodes,
)
from .pex_body_bias import _COMBINED_BODY_BIAS, _body_bias_report, _combine_body_bias

#: ``parasitics.integrity`` counters that are sums across extractions
#: (issue #5494). The remaining keys (``short_threshold_ohm``,
#: ``cap_tolerance``, ``max_detail_items``) are thresholds the caller's own
#: flags fix, identical for every top of one run, so the first top's are the
#: run's.
_INTEGRITY_SUM_KEYS = (
    "nets_checked",
    "nets_with_findings",
    "open_nets",
    "island_components",
    "orphan_nodes",
    "suspicious_resistors",
    "short_candidates",
    "capacitance_mismatches",
    "poly_dominant_nets",
)


def _union_in_top_order(values: Sequence[Sequence[str]]) -> list[str]:
    """The union of per-top name lists, first occurrence in ``--top`` order
    (issue #5523).

    When every top's list is identical -- the case for a plain
    ``--critical-net`` echo, which is this run's own flag repeated back by
    each extraction -- the first top's list is returned **verbatim**, so a
    deliberately repeated name (``--critical-net a --critical-net a``,
    echoed "as given, not sorted/deduplicated") survives unchanged and the
    field stays byte-identical to a single-top run's.

    The lists differ only when the names were *resolved* per top rather than
    echoed (``--critical-net-pattern`` / ``--critical-net-all``, which
    :func:`klayout_tools.extract_netselect._adopt_resolved_net_selectors` replaces with
    the set that matched *that* cell). Then the union is taken, so the
    combined field names every net scoped as critical anywhere in the
    combined netlist instead of the first top's resolution only -- the same
    "never cleaner than the worst top" rule the rest of this module follows.
    """
    first = list(values[0]) if values else []
    if all(list(value) == first for value in values[1:]):
        return first
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        for name in value:
            if name not in seen:
                seen.add(name)
                out.append(name)
    return out


def _combine_parasitics(blocks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """The ``parasitics`` block describing the *combined* netlist (issue
    #5494): the first top's, with ``nets[]`` concatenated in ``--top`` order
    and every ``integrity`` counter summed.

    The echo fields (``model``, ``distributed_rc``, ``mom_rlc_override``,
    ``parasitic_variant``, the resistance-graph data) are the caller's own
    flags, identical across tops, so the first top's are the run's.

    ``critical_nets`` is only *usually* such an echo (issue #5523): with
    ``--critical-net-pattern`` / ``--critical-net-all`` it is the set the
    pattern resolved to against *that top's* nets, which differs per top, so
    it goes through :func:`_union_in_top_order` -- verbatim when every top
    agrees, their union when they do not.

    The two *diagnostic* parts are not echoes either: an integrity finding on
    the second top must not be invisible in a report whose ``netlist`` names
    the file that top's devices are in. So the counters are summed and the
    per-net entries concatenated -- the top-level block then reads as badly
    as the worst top, never cleaner.

    Two tops can each own a net of the same name (``vsubs``, a supply), so
    the concatenated ``nets[]`` can carry two same-named entries. They are
    carried verbatim and in ``--top`` order rather than merged: ``tops[]``
    is where a reader attributes a net to the extraction it came from.
    """
    combined = dict(blocks[0])
    nets: list[Any] = []
    for block in blocks:
        nets.extend(block.get("nets") or [])
    if any("nets" in block for block in blocks):
        combined["nets"] = nets
    if any("critical_nets" in block for block in blocks):
        combined["critical_nets"] = _union_in_top_order(
            [block.get("critical_nets") or [] for block in blocks]
        )
    ties = [
        block["substrate_dc_tie"] for block in blocks if block.get("substrate_dc_tie")
    ]
    if ties:
        tied = [net for tie in ties for net in tie["nets"]]
        combined["substrate_dc_tie"] = {**ties[0], "nets": tied}
        if any("scope" in net for net in tied):
            # Issue #11838: the tops can differ, so not the first top's value.
            combined["substrate_dc_tie"]["node_scope"] = substrate_node_scope(tied)
    summaries = [
        block["integrity"]
        for block in blocks
        if isinstance(block.get("integrity"), dict)
    ]
    if summaries:
        combined["integrity"] = {
            **summaries[0],
            **{
                key: sum(summary.get(key) or 0 for summary in summaries)
                for key in _INTEGRITY_SUM_KEYS
                if any(key in summary for summary in summaries)
            },
        }
    return combined


def _combine_extract_reports(
    reports: Sequence[Mapping[str, Any]],
    *,
    netlist_path: str,
    netlist_sha256: str | None,
    port_renames: GlobalPortRenames | None = None,
) -> dict[str, Any]:
    """One synthetic ``run_extract`` report describing the *combined*
    extracted netlist a multi-top run simulated (issue #5494).

    Built so every downstream reader in this module -- :func:`_body_bias_
    report`, the ``extraction`` block, ``provenance`` -- keeps reading one
    report, exactly as it does for a single-top run, while the values it
    reads describe the file the extracted leg actually ran.

    The rule the issue settles, and the one this function implements: the
    combined report must **never read cleaner than the worst top**.

    - ``netlist_path``/``netlist_sha256`` identify the combined file.
    - ``device_count``/``net_count`` are sums -- the combined netlist really
      does contain all of them.
    - ``unbiased_pmos_body_nets`` is the concatenation in ``--top`` order, so
      :func:`_body_bias_report` reports ``unbiased`` when *any* top is and
      carries every top's entries. A reader of ``klt signoff``'s item-7
      citation sees the disclosure, which is the whole point of the field.
    - A runset leg has no such array: its body bias is read off each top's
      own netlist, whose anonymous nets are numbered per top. So the combined
      report carries :func:`klayout_tools.pex_body_bias._combine_body_bias`'s
      worst-top reduction of the per-top blocks (issue #11088), and the first
      top's ``devices[]`` never stands for every top.
    - ``unsupported_devices`` (issue #5477, forwarded here since #5523) is
      the concatenation in ``--top`` order, for the same reason. It is
      **not** a flag echo:
      :func:`klayout_tools.extract._detect_unsupported_devices` computes it
      per extracted cell from the marker geometry *that cell* draws, so a
      clean first top and a flagged second top must not combine to a clean
      top-level field -- the combined netlist really is missing the second
      top's devices, and that limit disclosure is the field's whole job.
    - ``parasitics`` is :func:`_combine_parasitics`, after ``port_renames``
      (per top) marks the ties whose deck node differs from their net name.
    - Everything else -- the flag echoes (``label_layers``,
      ``device_models``, ``rename_declared_pins``, ``pin_ties``, ``pdk``) and
      ``provenance`` -- is the first top's. Those are this run's own inputs,
      identical for every top because every top is extracted with the same
      flags, the same deck and the same PDK, from the same layout stream.
    - ``top`` stays the first top's name and is deliberately *unused* in
      multi-top mode: every diagnostic that keyed on it is run once per top
      instead (see :func:`_per_top_preflight`).

    Per-top detail is never lost -- it is reported under ``tops[]``, built
    from these same per-top reports by :func:`_tops_block`.
    """
    combined = dict(reports[0])
    combined["netlist_path"] = netlist_path
    combined["netlist_sha256"] = netlist_sha256
    combined["device_count"] = sum(report["device_count"] for report in reports)
    combined["net_count"] = sum(report["net_count"] for report in reports)
    unbiased: list[Any] = []
    for report in reports:
        unbiased.extend(report.get("unbiased_pmos_body_nets") or [])
    if any("unbiased_pmos_body_nets" in report for report in reports):
        combined["unbiased_pmos_body_nets"] = unbiased
    unsupported: list[Any] = []
    for report in reports:
        unsupported.extend(report.get("unsupported_devices") or [])
    if any("unsupported_devices" in report for report in reports):
        combined["unsupported_devices"] = unsupported
    blocks = [report.get("parasitics") or {} for report in reports]
    if port_renames:
        combined["global_port_renames"] = port_renames
        blocks = [
            with_deck_nodes(block, port_renames.get(report["top"].lower(), {}))
            for report, block in zip(reports, blocks, strict=True)
        ]
    combined["parasitics"] = _combine_parasitics(blocks)
    if any(report.get("engine") == RUNSET_ENGINE for report in reports):
        combined[_COMBINED_BODY_BIAS] = _combine_body_bias(
            [_body_bias_report(report) for report in reports]
        )
    return combined


def _substrate_tie_fields(parasitics: Mapping[str, Any]) -> dict[str, Any]:
    tie = parasitics.get("substrate_dc_tie")
    if tie is None:
        return {}
    return {"substrate_dc_tie": {**tie, "reference_node": SPICE_GLOBAL_GROUND_NODE}}


def _parasitic_integrity_report(
    parasitics: Mapping[str, Any],
) -> dict[str, Any] | None:
    """The ``extraction.parasitic_integrity`` block (issue #2764):
    propagate the extraction's own per-net parasitic RC network integrity
    diagnostics into this command's summary.

    ``klt pex`` re-simulates the netlist the extraction wrote, so a broken
    emitted network (a ladder split into islands, a shorted pair, a
    NaN-valued resistor) is exactly the kind of defect that would otherwise
    surface only as a confusing ``delta[]`` row. ``klt extract --parasitics``
    already checks the network it emits and reports per-net status values;
    `klt pex` carries them through so a committed pex record is
    self-describing about the health of the network its numbers were
    measured on.

    ``None`` when the extraction report carries no ``integrity`` summary
    (never for this command's own runs -- extraction always runs with
    ``--parasitics`` here -- but kept for a caller-supplied report from an
    older build). The per-net entries are re-attached from the extraction's
    ``parasitics.nets[]`` entries (where ``run_extract`` inlines them, so
    rerun canonicalization re-sorts them together) in that same order,
    verbatim, under the summary's ``nets`` key -- byte-identical payloads to
    ``klt extract``'s own inline blocks. This block is reported, never
    folded into ``status``: like ``body_bias``, grading on it is a
    policy decision for the evidence consumer, not one this command makes.
    """
    summary = parasitics.get("integrity")
    if not isinstance(summary, dict):
        return None
    nets = [
        {
            "net": entry.get("net"),
            "net_id": entry.get("net_id"),
            "rc_model": entry.get("rc_model"),
            "integrity": entry.get("integrity"),
        }
        for entry in parasitics.get("nets") or []
        if isinstance(entry, dict) and entry.get("integrity") is not None
    ]
    return {**summary, "nets": nets}


def _extraction_block(
    extract_report: Mapping[str, Any],
    *,
    deck_name: str | None,
    netlist_sha256: str | None,
    resistance_graph: bool,
    resistance_graph_r_cut_ohm: float | None,
    resistance_graph_caps: ResistanceGraphCaps | None = None,
    pin_controls: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The report's ``extraction`` block for one ``run_extract`` report.

    Factored out of :func:`run_pex`'s response literal (issue #5494) with no
    change to a single field, so a multi-top run can build the same block
    twice: once from the combined report (the top-level ``extraction``) and
    once per ``--top`` (each ``tops[]`` entry's own ``extraction``), which is
    what makes a ``tops[]`` sub-block readable by anything that can already
    read the top-level one.

    ``netlist_sha256`` is passed in rather than read from ``extract_report``
    because a ``--tie-net`` rewrite re-hashes the file after extraction (see
    :func:`run_pex`), so the extract-time hash no longer identifies the file
    the report points at.

    ``pin_controls`` is :func:`klayout_tools.pex_runset.pin_control_fields`
    of the run's options -- the echo of the three pin-promotion controls
    (issue #9556), merged verbatim. The caller's own flags rather than
    anything the report carries, like ``resistance_graph`` above: they are
    identical for every top, so the top-level block and each ``tops[]``
    entry report the same values.
    """
    from .pex_asap7 import netlist_adaptation_for_deck
    from .pex_resistance_graph import _resistance_graph_echo
    from .pex_runset import extraction_fields

    parasitics = extract_report.get("parasitics") or {}
    return {
        "deck": deck_name,
        "netlist_adaptation": netlist_adaptation_for_deck(deck_name),
        "device_count": extract_report["device_count"],
        "net_count": extract_report["net_count"],
        "netlist_sha256": netlist_sha256,
        "model": parasitics.get("model"),
        # Additive field (issue #976): echoes `--critical-net` back --
        # `[]` when the flag was never given, byte-identical to before
        # this feature existed.
        "critical_nets": parasitics.get("critical_nets") or [],
        # Additive field (issue #977): echoes `--distributed-rc` back --
        # `False` when the flag was never given, byte-identical to
        # before this feature existed.
        "distributed_rc": bool(parasitics.get("distributed_rc")),
        # Additive field (issue #988, Epic #709 Phase 3a): `None`
        # unless `--mom-rlc-net` was given, in which case it is `klt
        # extract`'s own substitution report (see
        # `run_extract`'s `mom_rlc_net` docstring paragraph) --
        # byte-identical to before this feature existed otherwise.
        "mom_rlc_override": parasitics.get("mom_rlc_override"),
        # Additive field (issue #2686): `klt extract`'s own
        # `label_layers` echo for this run's extraction -- the applied
        # `--label-layer` mapping as `{role: [layer, datatype] | null}`,
        # or `None` when the flag was never given.
        "label_layers": extract_report.get("label_layers"),
        # Additive field (issue #4234): `klt extract`'s `device_models`
        # echo -- the applied `--device-model` mapping, or `None`.
        "device_models": extract_report.get("device_models"),
        # Additive fields (issue #5477): `klt extract`'s own device
        # coverage disclosure -- `device_classes` (issue #221, what the
        # resolved deck can recognise) and `unsupported_devices` (issue
        # #2919, the deck-declared "cannot extract this yet" marker
        # geometry the layout draws) -- forwarded verbatim in every mode,
        # so a committed envelope carries the same limit statement the
        # extraction it cites published, instead of making a reader
        # re-run `klt extract`. Neither sees a family the deck declares
        # no class for *and* that draws no marker layer (e.g. `pnpMPA` on
        # sg13cmos5l); see `run_pex` on `model_mismatch` for that gap.
        "device_classes": extract_report.get("device_classes"),
        "unsupported_devices": extract_report.get("unsupported_devices"),
        # Additive field (issue #2854): echoes the effective
        # `--rename-declared-pins` value back -- `False` when the flag
        # was never given, byte-identical to before this feature
        # existed. The renames themselves are `klt extract`'s own
        # `pin_renames` report, visible here through the extraction's
        # written netlist (`.SUBCKT` header) rather than re-embedded.
        "rename_declared_pins": bool(extract_report.get("rename_declared_pins")),
        "tie_declared_pins": "pin_ties" in extract_report,
        # Additive field (issue #4383): the PDK install this extraction
        # actually read -- `klt extract`'s own `pdk` block (`variant`,
        # `root` as `{path, scope}`, `version`), `None` without `--pdk`.
        "pdk": extract_report.get("pdk"),
        **_substrate_tie_fields(parasitics),
        **extraction_fields(extract_report),
        # Additive field (issue #2764): the extraction's own
        # per-net parasitic RC network integrity diagnostics --
        # threshold/tolerances, aggregate counts, and one entry per net
        # (verbatim per-net payloads, `parasitics.nets[]` order). See
        # `_parasitic_integrity_report`.
        "parasitic_integrity": _parasitic_integrity_report(parasitics),
        # Additive fields, each present only when its flags were given: the
        # `--parasitics-file` the coefficients came from (issue #11236) and
        # the temperature the resistances were evaluated at (issue #12122).
        **{
            key: parasitics[key]
            for key in ("coefficient_file", "resistance_temperature")
            if key in parasitics
        },
        # Additive field (issue #3056): echoes `--parasitic-variant`
        # back so a variant run is attributable -- present only when
        # the flag was given, byte-identical to before otherwise.
        **(
            {"parasitic_variant": parasitics["parasitic_variant"]}
            if "parasitic_variant" in parasitics
            else {}
        ),
        # Additive field (issue #4037): present only with
        # `--resistance-graph`.
        **(
            {
                "resistance_graph": _resistance_graph_echo(
                    parasitics, resistance_graph_r_cut_ohm, resistance_graph_caps
                )
            }
            if resistance_graph
            else {}
        ),
        **(pin_controls or {}),
    }


def _device_only_result_fields(
    device_only_netlist_path: str | None,
    device_only_parity: dict[str, Any] | None,
    *,
    repo_root: Any,
    published_path: str | None = None,
) -> dict[str, Any]:
    """Additive report fields (issue #3298), present only under
    ``--device-only-leg`` so a run without it is byte-identical to before.
    Moved here verbatim from :mod:`klayout_tools.pex` (file-size ratchet,
    issue #11236)."""
    if device_only_netlist_path is None:
        return {}
    return {
        "device_only_netlist": env_provenance.repo_relative_path(
            published_path or device_only_netlist_path, repo_root=repo_root
        ),
        # The hash is of the run's own file: a published copy can be shared.
        "device_only_netlist_sha256": content_hash(device_only_netlist_path),
        **(device_only_parity or {}),
    }


def _tops_block(
    per_top_reports: Sequence[Mapping[str, Any]],
    per_top_preflight: Sequence[Mapping[str, Any]],
    *,
    multi_top: bool,
    deck_name: str | None,
    resistance_graph: bool,
    resistance_graph_r_cut_ohm: float | None,
    resistance_graph_caps: ResistanceGraphCaps | None = None,
    repo_root: str | None,
    pin_controls: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]] | None:
    """The additive ``tops`` field (issue #5494).

    ``None`` on a zero- or one-``--top`` run -- the whole envelope is then
    exactly what it was before this mode existed, with this one extra key
    whose ``null`` says "single-top run, every singular field below describes
    the one extraction". That is what keeps the change additive under
    ``docs/json-contract.md``: no existing field changes type or meaning, and
    a reader that does not know about ``tops`` is unaffected.

    On a multi-top run, one entry per ``--top`` **in ``--top`` order**, each
    carrying that top's own ``top``, ``netlist`` (the per-top staged
    extraction, not the combined file), ``extraction``, ``body_bias``, the
    three pre-flight mismatch diagnostics and ``provenance`` -- each in the
    same shape as the top-level field of that name, built by the same
    helper, so anything that can read the top level can read one of these.

    This is where per-top detail lives. The top-level fields describe the
    *combined* netlist the extracted leg actually simulated and are reduced
    so they never read cleaner than the worst top (see
    :func:`_combine_extract_reports` and :func:`_first_firing`); when a
    reader needs to know *which* top contributed a count, a floating body or
    a mismatch, this is the field that answers.
    """
    if not multi_top:
        return None
    entries: list[dict[str, Any]] = []
    for report, preflight in zip(per_top_reports, per_top_preflight, strict=True):
        netlist_path = os.path.abspath(report["netlist_path"])
        entries.append(
            {
                "top": preflight["top"],
                "netlist": env_provenance.repo_relative_path(
                    netlist_path or None, repo_root=repo_root
                ),
                "extraction": _extraction_block(
                    report,
                    deck_name=deck_name,
                    netlist_sha256=report["netlist_sha256"],
                    resistance_graph=resistance_graph,
                    resistance_graph_r_cut_ohm=resistance_graph_r_cut_ohm,
                    resistance_graph_caps=resistance_graph_caps,
                    pin_controls=pin_controls,
                ),
                # `--tie-net` is refused with two or more tops, so no tie
                # can apply to a per-top block: `_body_bias_report`'s second
                # argument is always `None` here.
                "body_bias": _body_bias_report(report),
                "pin_count_mismatch": preflight["pin_count_mismatch"],
                "flat_dut_mismatch": preflight["flat_dut_mismatch"],
                "pin_order_mismatch": preflight["pin_order_mismatch"],
                "provenance": report["provenance"],
            }
        )
    return entries
