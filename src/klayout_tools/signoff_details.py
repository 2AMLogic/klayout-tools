"""Per-kind ``detail`` excerpt builders for :mod:`.signoff`'s checks
(issues #2839, #4859; split out for the #2766 per-file size ratchet), and
the citation fragments quoted off an envelope or its evidence entry."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from .pex_boundary_paths import format_coverage
from .signoff_erc import _erc_antenna_only_detail
from .signoff_power_delivery import _strap_layers
from .signoff_sdf_delay import _is_sdf_annotated, _sdf_metadata


def _drc_rule_selection_detail(envelope: Mapping[str, Any]) -> dict[str, Any]:
    """``{"rule_selection": <block>}`` quoted verbatim off a `klt drc --rules`
    envelope (issue #2768), or ``{}`` when it carries none. Moved here
    unchanged from :mod:`.signoff` (issue #6123) for its size ceiling."""
    if "rule_selection" not in envelope:
        return {}
    return {"rule_selection": envelope.get("rule_selection")}


def _citation_pointer(spec: Mapping[str, Any]) -> dict[str, Any]:
    """The RFC 6901 ``pointer`` the evidence entry carried, as a citation
    fragment (issue #5815) -- ``{}`` (a no-op update) when it named none, so
    a citation of *part* of a composite document is distinguishable in the
    JSON from a whole-envelope citation of the same file. Moved here
    unchanged from :mod:`.signoff` (issue #9549) for its size ceiling."""
    pointer = spec.get("pointer")
    return {"pointer": pointer} if pointer is not None else {}


def _erc_detail(envelope: dict[str, Any]) -> dict[str, Any]:
    """:func:`_detail`'s ``"erc"`` branch (issue #2025), split out so adding
    a kind does not push :func:`_detail`'s own dispatch chain up by the size
    of the branch as well as by the branch itself."""
    rule_counts: dict[str, int] = {}
    for finding in envelope.get("erc_findings") or []:
        rule = finding.get("rule") if isinstance(finding, dict) else None
        if isinstance(rule, str):
            rule_counts[rule] = rule_counts.get(rule, 0) + 1
    return {
        "file": envelope.get("file"),
        "spec": envelope.get("spec"),
        "gate_role": envelope.get("gate_role"),
        "gate_count": envelope.get("gate_count"),
        "erc_finding_count": envelope.get("erc_finding_count"),
        # The connectivity half's own roll-up (issue #2179), beside the
        # antenna-driven `status` this check's `checks[].status` already
        # reports. Surfaced rather than merely consulted because it is what
        # makes an otherwise contradictory-looking entry legible: a check
        # with `status: "not_checked"` and `passed: true` is a run on a PDK
        # with no antenna-ratio table whose connectivity rules all passed
        # (:func:`_erc_passed`), and this field is the evidence for that.
        # `None` for a pre-#2179 envelope, which states no such verdict.
        "erc_status": envelope.get("erc_status"),
        **_erc_antenna_only_detail("erc", envelope),  # issue #12120
        # Per-rule breakdown, so "which of the five ERC rules fired" is
        # readable without re-opening the envelope -- the same reason `klt
        # drc`'s own `rule_counts` exists. Item 11 grades only three of these
        # rules (see :func:`_erc_supply_findings`), so a reader needs to see
        # which ones actually fired.
        "erc_rule_counts": dict(sorted(rule_counts.items())),
    }


def _place_and_route_detail(envelope: dict[str, Any]) -> dict[str, Any]:
    """:func:`_detail`'s ``"place-and-route"`` branch (issue #2025), split
    out for the same reason as :func:`_erc_detail`."""
    power = envelope.get("power") or {}
    straps = power.get("straps")
    return {
        "hdl_toplevel": envelope.get("hdl_toplevel"),
        "stage_reached": envelope.get("stage_reached"),
        "gds_path": envelope.get("gds_path"),
        "verilog_path": envelope.get("verilog_path"),
        # The `power` block is the only part of this response this module
        # reasons about -- T1 item 11's digital branch (issue #2025).
        # Surfaced verbatim so a "no PDN" verdict is readable beside the
        # artifact that caused it.
        "power_pdn": power.get("pdn"),
        "power_global_connect": power.get("global_connect"),
        "power_net": power.get("power_net"),
        "ground_net": power.get("ground_net"),
        "tapcell_master": power.get("tapcell_master"),
        "strap_layers": _strap_layers(envelope),
        "strap_count": len(straps) if isinstance(straps, list) else None,
    }


# --------------------------------------------------------------------------- #
# Provenance consistency (issue #251's provenance block; #309 AC #2)
# --------------------------------------------------------------------------- #


def _socket_check_detail(envelope: dict[str, Any]) -> dict[str, Any]:
    """:func:`_detail`'s ``"socket-check"`` excerpt (issue #2839)."""
    return {
        "socket": envelope.get("socket"),
        "socket_name": envelope.get("socket_name"),
        "failed_checks": [
            check.get("name")
            for check in envelope.get("checks") or []
            if isinstance(check, dict) and check.get("status") == "fail"
        ],
    }


def _seam_check_detail(envelope: dict[str, Any]) -> dict[str, Any]:
    """:func:`_detail`'s ``"seam-check"`` excerpt (issue #4189)."""
    violations = [v for v in envelope.get("violations") or [] if isinstance(v, dict)]
    return {
        "tiling": envelope.get("tiling"),
        "layer": envelope.get("layer"),
        "violation_count": len(violations),
        "violation_kinds": sorted({str(v.get("kind")) for v in violations}),
    }


def synthesis_disclosure(kind: str, envelope: dict[str, Any]) -> dict[str, Any]:
    if kind == "synthesize" and "synthesis" in envelope:
        return {"synthesis": envelope["synthesis"]}
    return {}


COMMAND_SCORER_STATEMENT = (
    "the caller's command gave this verdict; klt did not simulate or score the "
    "regression and cannot verify which sources the runner used"
)


def command_scorer_disclosure(kind: str, envelope: Mapping[str, Any]) -> dict[str, Any]:
    """``{"scoring_command": {"argv", "statement"}}`` for a
    ``functional-verification`` report whose ``engine`` is ``"command"``
    (issue #10814), else ``{}``.

    Such a report was scored by the caller's own runner (``testbench.command``,
    issue #10802): klt ran the command and recorded the summary it wrote, but
    cannot tell which sources it simulated. So wherever the verdict is
    repeated -- an aggregation check's ``detail``, a citation, a list member
    -- the report says who gave it and names the command. No grading rule
    reads this block. ``argv`` is the report's own
    ``environment.command.argv``, or ``None`` when it records none.
    """
    if kind != "functional-verification" or envelope.get("engine") != "command":
        return {}
    environment = envelope.get("environment")
    command = environment.get("command") if isinstance(environment, Mapping) else None
    argv = command.get("argv") if isinstance(command, Mapping) else None
    return {
        "scoring_command": {
            "argv": list(argv) if isinstance(argv, list) else None,
            "statement": COMMAND_SCORER_STATEMENT,
        }
    }


def graded_command_scorer(citation: dict[str, Any] | None) -> dict[str, Any]:
    """A graded list member's ``scoring_command`` block, copied from the
    citation a ``met`` member carries or the ``cited_evidence`` a refused one
    does (issue #10814); ``{}`` when neither carries one."""
    source = citation or {}
    if "scoring_command" not in source:
        return {}
    return {"scoring_command": source["scoring_command"]}


def _functional_verification_detail(envelope: dict[str, Any]) -> dict[str, Any]:
    """:func:`_detail`'s ``"functional-verification"`` excerpt (issue #10814),
    moved here unchanged for :mod:`.signoff`'s size ceiling, with the
    scoring-command disclosure a caller-scored report carries."""
    sdf = _sdf_metadata(envelope)
    return {
        "hdl_toplevel": envelope.get("hdl_toplevel"),
        "testbench": envelope.get("testbench"),
        "test_count": envelope.get("test_count"),
        "passed_count": envelope.get("passed_count"),
        "failed_count": envelope.get("failed_count"),
        "skipped_count": envelope.get("skipped_count"),
        # Whether this regression ran against back-annotated SDF timing
        # -- informational here, load-bearing for item 7 (see
        # :func:`_is_post_layout_evidence`).
        "sdf_annotated": _is_sdf_annotated(envelope),
        "sdf_corner": sdf.get("corner"),
        **command_scorer_disclosure("functional-verification", envelope),
    }


def _synthesize_detail(envelope: dict[str, Any]) -> dict[str, Any]:
    """:func:`_detail`'s ``"synthesize"`` excerpt (issue #4015)."""
    structural = envelope.get("structural") or {}
    detail = {
        "netlist_path": envelope.get("netlist_path"),
        "netlist_sha256": envelope.get("netlist_sha256"),
        "structural": {
            key: structural.get(key)
            for key in (
                "unexpected_latches",
                "comb_loops",
                "multi_driven",
                "has_critical",
            )
        },
    }
    return {**detail, **synthesis_disclosure("synthesize", envelope)}


def _lef_abstract_detail(envelope: dict[str, Any]) -> dict[str, Any]:
    """:func:`_detail`'s ``"lef-abstract"`` excerpt (issue #2839)."""
    return {
        "macro_name": envelope.get("macro_name"),
        "output": envelope.get("output"),
        "self_check_status": (envelope.get("self_check") or {}).get("status"),
        "power_pins_status": (envelope.get("power_pins") or {}).get("status"),
    }


def _model_run_detail(envelope: dict[str, Any]) -> dict[str, Any]:
    """:func:`_detail`'s ``"model-run"`` excerpt (issue #4859)."""
    return {
        "method": envelope.get("method"),
        "measurement_count": len(envelope.get("measurements") or []),
        "executed_by_klt": False,
    }


#: :func:`_detail`'s per-kind excerpt builders for the kinds that have one
#: of their own (issue #2839 moved ``erc``/``place-and-route`` here).
_DETAIL_BUILDERS: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
    "erc": _erc_detail,
    "place-and-route": _place_and_route_detail,
    "socket-check": _socket_check_detail,
    "seam-check": _seam_check_detail,
    "lef-abstract": _lef_abstract_detail,
    "model-run": _model_run_detail,
    "synthesize": _synthesize_detail,
    "functional-verification": _functional_verification_detail,
}


# --------------------------------------------------------------------------- #
# Citation-summary lines for the ``--format text`` rendering (moved here from
# ``cli/signoff_cmd.py``, which sits at its file-size ratchet ceiling; the CLI
# imports them back by name, so every call site reads exactly as before).
# --------------------------------------------------------------------------- #

#: How many entries of each `coverage` list the text rendering names before
#: summarising the rest as `+N more`. The JSON output always carries every
#: entry -- this cap only keeps a terminal line readable for a deck with
#: dozens of rule-free layers.
_COVERAGE_PREVIEW = 4


def _format_body_bias(body_bias: dict) -> str:
    """One line summarising a `pex` citation's `body_bias` statement (issue
    #1983): the verdict, and -- when it is `"unbiased"` -- how many devices
    and which synthesized nets are involved.

    The verdict is always shown, including `"biased"`, for the same reason
    `_format_coverage` always shows a `0`: "every device body had a DC bias
    path" is the statement item 7's evidence is being asked to make, and it
    must not be indistinguishable from an artifact that never made it (an
    envelope with no `body_bias` block prints no line at all; see the call
    site).
    """
    status = body_bias.get("status") or "unknown"
    if status == "biased":
        return f"{status} (every device body has a DC bias path)"
    if status == "not_assessed":
        # Issue #6559 reported every runset leg this way (no check ran);
        # since #11088 it means the leg's own netlist could not decide every
        # body. Either way the counts are `null` -- not `0`. Printing a count
        # (or the floating-body "not comparable" gloss below) would assert a
        # measured result for a verdict nothing measured, which is the claim
        # `not_assessed` exists to refuse.
        return (
            f"{status} (device-body bias was not decided for this leg, so no "
            'count is reported; see docs/cli/pex.md, "Runset engine")'
        )
    count = body_bias.get("unbiased_device_count") or 0
    nets = body_bias.get("unbiased_nets") or []
    shown = ", ".join(str(net) for net in nets[:_COVERAGE_PREVIEW])
    if len(nets) > _COVERAGE_PREVIEW:
        shown += f", +{len(nets) - _COVERAGE_PREVIEW} more"
    suffix = f" on {shown}" if nets else ""
    return (
        f"{status} ({count} device(s) with no DC bias path{suffix}) -- "
        "these post-layout numbers are not comparable to the schematic leg; "
        "see docs/cli/extract.md"
    )


def _format_boundary_path(name: str, entry: object) -> str:
    """``name=modelled|not_modelled`` plus the lateral / distributed-RC reach
    for one `boundary_paths` entry, and a merged leg's coupling coverage
    (issue #11089). Only a literal ``True`` reads as modelled."""
    entry = entry if isinstance(entry, dict) else {}
    text = f"{name}={'modelled' if entry.get('modelled') is True else 'not_modelled'}"
    for key in ("lateral", "distributed_rc"):
        if key in entry:
            reach = {True: "critical_nets_only", False: "off"}
            value = entry[key]
            text += f"({key}={reach[value] if type(value) is bool else 'unknown'})"
    if "coverage" in entry:
        text += f"(coverage={format_coverage(entry['coverage'])})"
    return text


def _format_names(value: object) -> str:
    """A list of names joined for a text line, or ``unknown``."""
    if not isinstance(value, list) or not value:
        return "unknown"
    return ", ".join(str(item) for item in value)


def _format_digital_in_place(block: dict) -> str:
    """One line quoting a `pex` citation's `digital_in_place` statement
    (issue #10244): the placed digital cell, what switched it, the legs the
    stimulus ran on, and each boundary path as modelled or not.

    The citation quotes the block whether or not the entry opted into grading
    it, so every inner shape is checked here: a malformed block renders as
    ``unknown`` / ``not_modelled``, never a traceback. The closing
    parenthetical is the block's own ``stimulus.verification``: the source
    cards were checked, the logic was not observed to toggle.
    """
    stimulus = block.get("stimulus")
    stimulus = stimulus if isinstance(stimulus, dict) else {}
    leg_field = "planned_legs" if "planned_legs" in stimulus else "legs"
    paths = block.get("boundary_paths")
    paths = paths if isinstance(paths, dict) else {}
    shown = "  ".join(_format_boundary_path(n, e) for n, e in paths.items())
    return (
        f"cell={block.get('cell')} x{block.get('instance_count')}  "
        f"switched_by={_format_names(stimulus.get('sources'))}  "
        f"{leg_field}={_format_names(stimulus.get(leg_field))}  "
        f"({stimulus.get('verification') or 'unverified'})  "
        f"boundary_paths: {shown or 'unknown'}"
    )


def _format_pex_extraction(pex_extraction: dict) -> str:
    """One line quoting a `pex` citation's `pex_extraction` disclosure (issue
    #6559): which extractor built the leg, whether it carried parasitics, and
    the measured parameters its `X` cards do not carry.

    The `parasitics_carried: false` case also says what that means for the
    `delta[]` rows beside it -- they are device-representation deltas, not
    parasitic ones -- because this line is the only place a reader of the text
    artifact learns that; the JSON-only disclosure would otherwise leave the
    human-readable item 7 reading exactly like a curated-deck run.
    """
    carried = pex_extraction.get("parasitics_carried")
    flag = str(carried).lower() if isinstance(carried, bool) else "unknown"
    parts = [
        f"engine={pex_extraction.get('engine') or 'unknown'}",
        f"parasitics_carried={flag}",
    ]
    uncarried = pex_extraction.get("params_not_carried") or {}
    if uncarried:
        shown = "; ".join(
            f"{device_class}: {', '.join(map(str, params))}"
            for device_class, params in uncarried.items()
        )
        parts.append(f"params_not_carried=[{shown}]")
    substrate = pex_extraction.get("substrate_return")
    if substrate:
        match = substrate.get("runset")
        parts.append(
            f"substrate return {substrate.get('node')} (runset {match or 'unmatched'})"
        )
    line = ", ".join(parts)
    if carried is False:
        line += (
            " -- this leg carries no parasitics, so its delta rows are "
            "device-representation deltas, not parasitic ones; see "
            'docs/cli/pex.md, "Runset engine"'
        )
    return line


def _pex_citation_lines(citation: dict) -> list[str]:
    """The text lines a `pex` citation's extraction disclosures render as
    (issues #1983, #6559, #10244), in print order; empty for any other kind
    and for evidence committed before every block existed.

    Returned rather than printed so the call site in ``cli/signoff_cmd.py`` --
    which sits exactly at its file-size ceiling -- stays a two-line loop
    however many disclosures this grows."""
    lines = []
    pex_extraction = citation.get("pex_extraction")
    if pex_extraction:
        lines.append(f"pex extraction: {_format_pex_extraction(pex_extraction)}")
    body_bias = citation.get("body_bias")
    if body_bias:
        lines.append(f"body bias: {_format_body_bias(body_bias)}")
    digital_in_place = citation.get("digital_in_place")
    if digital_in_place:
        lines.append(f"digital in place: {_format_digital_in_place(digital_in_place)}")
    return lines
