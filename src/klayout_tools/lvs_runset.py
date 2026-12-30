"""``"klayout-runset"`` engine for ``klt lvs`` (issue #2849): run a PDK's own
KLayout LVS runset in batch and take the verdict from its ``.lvsdb``.

The standalone application reads the supplied layout and schematic with the
PDK's device definitions. ``layout.abstract_cells`` and ``layout.label_scope``
hand the same runset a temporary stream; ``options.anchor_top_level_pins``
runs it behind klt's comparison wrapper so top-level pins keep their names
(issue #11984). See ``docs/cli/lvs.md``.

A readable cross-reference database supplies the comparison even when the driver exits
nonzero; without one, a nonzero exit raises ``LvsError``. ``provenance.runset`` records
the exit. Coverage records declared and recognized device classes on both sides. An
empty compare is inconclusive (exit 4, ``coverage.nothing_checked``).
"""

from __future__ import annotations

import os
import shutil
import tempfile
from collections import Counter
from typing import Any

from . import lvs_runset_netlist, runset_launch
from .env_provenance_repo import repo_relative_path
from .lvs_base import LvsError
from .lvs_runset_census import (
    _attach_reference_source,
    _build_coverage,
    _class_census,
    nothing_compared,
)
from .lvs_runset_census import _deck_device_list as _deck_device_list
from .lvs_runset_empty import _empty_extraction_verdict
from .lvs_runset_environment import runset_environment
from .lvs_runset_findings import (
    _classify,
    _first_circuit_name,
    _net_correspondence,
    _pair_counts,
    paired_subcircuit_cells,
)
from .lvs_runset_gate_level import (
    gate_provenance,
    module_names_echo,
    pin_order_files_echo,
)
from .lvs_runset_label_scope import prepare_label_scope
from .lvs_runset_layout_ties import (
    COMPARISON_MODE_OVERLAY,
    hints_echo,
    layout_tie_section,
    parse_tie_request,
    read_layout_ties,
)
from .lvs_runset_name_binding import (
    NAME_BINDING_OPTION,
    name_binding_enabled,
    name_binding_findings,
    name_binding_script,
    read_name_binding,
    record_name_binding,
    validate_name_binding_option,
)
from .lvs_runset_passthrough import passthrough_finding, reference_conversion_echo
from .lvs_runset_pin_anchors import (
    ANCHOR_OPTION,
    crossed_pin_findings,
    parse_anchor_top_level_pins,
    pin_anchor_section,
    read_pin_anchors,
)
from .lvs_runset_ports import augment_verdict, strict_top_port_mode
from .lvs_runset_power import (
    POWER_CONNECTIVITY_DEFAULT,
    PowerConnectivityOptions,
    parse_power_connectivity,
    runset_power_connectivity,
)
from .lvs_runset_power import (
    POWER_PINS_RULE_NAMED_SUBCIRCUIT_PINS as POWER_PINS_RULE_NAMED_SUBCIRCUIT_PINS,
)
from .pdk_root_token import install_root_of, tokenise_pdk_path
from .runset_deck_vars import (
    RESERVED_RUNSET_VARS as RESERVED_RUNSET_VARS,
)

RUNSET_ENGINE = "klayout-runset"

#: Default wall-clock budget for the runset (a real PDK runset on a sizeable
#: block can run for minutes); override via ``options.runset_timeout_s``.
RUNSET_DEFAULT_TIMEOUT_S = 600.0

#: Options only this engine reads; other engines refuse them (#9697).
RUNSET_ONLY_OPTIONS = ("runset_timeout_s", "klayout_binary", NAME_BINDING_OPTION)

#: The ``options`` keys the report echoes: each shapes the verdict, so
#: ``--check --rerun`` replays them from the echo. ``anchor_top_level_pins``
#: (issue #11984) is the ``klayout`` engine's own option.
_ECHOED_OPTIONS = (*RUNSET_ONLY_OPTIONS, "power_connectivity", ANCHOR_OPTION)

#: Request ``options`` keys this engine understands; anything else is refused,
#: not silently ignored -- an option believed in force but absent is worse.
#: ``keep_extracted`` (issue #11103) is read but not echoed: an output-side
#: flag cannot change a verdict, and replaying it would write a file.
_ALLOWED_OPTIONS = (*_ECHOED_OPTIONS, lvs_runset_netlist.KEEP_EXTRACTED_OPTION)

#: Status vocabulary shared with the other engines (see ``cli/lvs_cmd.py``).
STATUS_MATCH = "match"
STATUS_MISMATCH = "mismatch"
STATUS_INCONCLUSIVE = "inconclusive"

CATEGORY_NO_DEVICES = "coverage.no_devices_recognized"
CATEGORY_RUNSET_INCOMPLETE = "runset.incomplete"


def _parse_options(raw: Any, layout: dict[str, Any]) -> dict[str, Any]:
    options = raw or {}
    if not isinstance(options, dict):
        raise LvsError("request.options must be a JSON object")
    bad = [k for k in options if k not in _ALLOWED_OPTIONS]
    if bad:
        raise LvsError(
            f"options.{bad[0]} is not supported by engine '{RUNSET_ENGINE}' "
            f"(supported: {', '.join(_ALLOWED_OPTIONS)})"
        )
    validate_name_binding_option(options, layout)
    parse_power_connectivity(options)
    parse_anchor_top_level_pins(options)
    return options


def _validate_request(
    request: dict[str, Any], request_dir: str
) -> tuple[str, str, str, dict[str, str], dict[str, Any]]:
    """Validate the request shape; return ``(layout, reference, deck_file,
    deck_vars, options)`` with paths resolved. Raises ``LvsError``."""
    from .lvs_runset_reference import (
        _existing_file,
        _parse_deck_vars,
        refuse_unsupported,
    )

    refuse_unsupported(request, request["layout"], request["reference"])
    deck_file = _existing_file(request.get("deck_file"), request_dir, "deck_file")
    layout = _existing_file(request["layout"]["file"], request_dir, "layout.file")
    reference = _existing_file(
        request["reference"]["netlist"], request_dir, "reference.netlist"
    )
    return (
        layout,
        reference,
        deck_file,
        _parse_deck_vars(request.get("deck_vars")),
        _parse_options(request.get("options"), request["layout"]),
    )


def read_lvsdb_verdict(
    lvsdb_path: str,
    reference_path: str | None = None,
    *,
    sg13g2: bool = False,
    pin_reference_path: str | None = None,
    power: PowerConnectivityOptions = POWER_CONNECTIVITY_DEFAULT,
    hierarchical: bool = False,
) -> dict[str, Any]:
    """Read ``lvsdb_path`` and derive the verdict, mismatches, census and
    coverage from its cross-reference. Raises ``LvsError`` when the
    database is unreadable or carries no cross-reference, except that a db
    with no cross-reference *and no extracted layout devices* (the runset
    recognized nothing, so it never compared) is graded instead: see
    :func:`_empty_extraction_verdict`. ``reference_path`` is the reference
    SPICE, used when the db does not carry the reference netlist. When given,
    ``pin_reference_path`` declares the required interface before deck transforms.
    ``power`` is ``options.power_connectivity`` resolved (issues #9021, #9022)
    and shapes the ``power_connectivity`` block. ``hierarchical`` (issue
    #11284) grades a gate-level Verilog reference, whose cells are pin-only
    stubs: the cell instances the compare paired are its work. A crossed
    top-level pin pair is disclosed as a warning (issue #11984)."""
    import klayout.db as kdb

    l2n = kdb.LayoutVsSchematic()
    try:
        l2n.read(lvsdb_path)
        xref = l2n.xref()
    except Exception as exc:
        raise LvsError(
            f"could not read the runset's .lvsdb database '{lvsdb_path}': {exc}"
        ) from exc
    if xref is None or xref.circuit_count() == 0:
        extracted = l2n.netlist()
        if extracted is not None and not _class_census(extracted)[1]:
            verdict = _empty_extraction_verdict(l2n, reference_path, power)
            if verdict:
                return verdict
        raise LvsError(
            "the runset's .lvsdb database carries no layout-vs-schematic "
            "cross-reference (the runset extracted the layout but did not "
            "compare it to the schematic) -- no verdict is possible"
        )

    layout_top = _first_circuit_name(xref, "first")
    mismatches, any_error, not_compared = _classify(
        xref, layout_top, pin_reference_path, signal_only=hierarchical
    )
    mismatches += crossed_pin_findings(xref)
    layout_declared, layout_counts, layout_unnamed = _class_census(xref.netlist_a())
    ref_declared, ref_counts, ref_unnamed = _class_census(xref.netlist_b())
    compared_cells = paired_subcircuit_cells(xref) if hierarchical else []
    nothing = not (layout_counts or ref_counts) and not compared_cells
    if nothing:
        mismatches.append(nothing_compared(hierarchical))
    if any_error:
        status = STATUS_MISMATCH
    elif not_compared or nothing:
        status = STATUS_INCONCLUSIVE
    else:
        status = STATUS_MATCH
    from .lvs_passive_pairing import runset_pairing

    counts = _pair_counts(xref)
    return {
        **(
            {"sg13g2_passive_pairing": runset_pairing(xref, counts["devices"], status)}
            if sg13g2
            else {}
        ),
        "status": status,
        "mismatches": mismatches,
        "power_connectivity": runset_power_connectivity(
            l2n.netlist(), power.enabled, power.expected_nets, power.domains
        ),
        "coverage": _build_coverage(
            layout_declared,
            ref_declared,
            layout_counts,
            ref_counts,
            layout_unnamed + ref_unnamed,
            compared_cells,
        ),
        "device_census": {"layout": layout_counts, "reference": ref_counts},
        "counts": counts,
        "net_correspondence": _net_correspondence(xref),
        "top": layout_top,
        "reference_top": _first_circuit_name(xref, "second"),
    }


def run_lvs_klayout_runset(request: dict[str, Any], request_dir: str) -> dict[str, Any]:
    """Run ``request`` through the PDK runset and return the ``klt lvs``
    envelope. See this module's docstring; request fields are documented in
    ``docs/cli/lvs.md`` ("klayout-runset")."""
    from .lvs import (
        _DECK_FILE_GIVEN_KEY,
        SCHEMA_VERSION,
        _unresolved_reference_subckt_calls,
    )

    # Issue #5795: the caller's own --deck-file form, stashed by _merge_deck_flags.
    echo = request.pop(_DECK_FILE_GIVEN_KEY, None) or request.get("deck_file")
    layout, reference, deck_file, deck_vars, options = _validate_request(
        request, request_dir
    )
    power = parse_power_connectivity(options)
    anchor_pins = parse_anchor_top_level_pins(options)  # issue #11984
    keep_extracted = lvs_runset_netlist.keep_extracted_requested(options)
    # Tokenised like the DRC deck when the runset sits inside a PDK (#8493).
    deck_file_echo = tokenise_pdk_path(echo, install_root_of(deck_file))
    top = request["layout"].get("top")
    timeout_s = float(options.get("runset_timeout_s", RUNSET_DEFAULT_TIMEOUT_S))
    binary = runset_launch.resolve_klayout_binary(
        options, request_dir, error_cls=LvsError
    )
    ties, taps = parse_tie_request(request.get("hints"), RUNSET_ENGINE)  # #11557

    from .lvs import layout_str_list
    from .lvs_passive_pairing import runset_report_field
    from .lvs_runset_abstract import abstract_findings, prepare_abstract_inputs
    from .lvs_runset_reference import _unresolved_reference_calls, prepare_reference

    work_dir = tempfile.mkdtemp(prefix="klt-lvs-runset-")
    try:
        prepared = prepare_reference(
            reference, request, work_dir, deck_file, request_dir
        )
        ref_sp, scan_top, source_top, passthrough, filtered, net_ties, gate = prepared
        pin_reference_path = (
            ref_sp if deck_vars.get("top_lvl_pins", "").lower() == "true" else None
        )
        scope = prepare_label_scope(layout, request["layout"], deck_file, work_dir)
        effective_layout, ref_sp, abstract_echo = prepare_abstract_inputs(
            scope.layout,
            ref_sp,
            top,
            layout_str_list(request["layout"], "abstract_cells"),
            deck_file,
            work_dir,
            deck_vars.get("metal_level", "6LM"),
        )
        # Ties first (they restore the rail's pin names), then the anchors (#11984).
        script = name_binding_script(
            work_dir,
            deck_file,
            abstract_echo,
            options,
            pre_compare=layout_tie_section(work_dir, ties, taps)
            + pin_anchor_section(anchor_pins),
        )
        lvsdb_path, completed = runset_launch.run_runset(
            binary=binary,
            deck_file=script,
            layout=effective_layout,
            reference=ref_sp,
            top=top,
            deck_vars=deck_vars,
            timeout_s=timeout_s,
            work_dir=work_dir,
            error_cls=LvsError,
        )
        # Issue #11557: grade the asserted ties before the database -- an
        # unresolved net or a pair no tap bridges is the run's answer.
        layout_ties = read_layout_ties(work_dir, ties, taps)
        try:
            diagnose_passives = (
                request["reference"].get("deck") == "sg13g2"
                or os.path.basename(deck_file) == "sg13g2.lvs"
            )
            verdict = read_lvsdb_verdict(
                lvsdb_path,
                ref_sp,
                sg13g2=diagnose_passives,
                pin_reference_path=pin_reference_path,
                power=power,
                hierarchical=gate is not None,
            )
        except LvsError as exc:
            if completed.returncode == 0:
                raise
            # A crash after extraction left a db with no cross-reference:
            # keep the exit-status diagnosis, not just the db-read message.
            raise LvsError(
                runset_launch.nonzero_exit_message(binary, completed)
            ) from exc
        shown_top = top or verdict["top"]
        augment_verdict(
            verdict, lvsdb_path, scope.layout, deck_file, shown_top, scope.texts
        )
        _attach_reference_source(verdict, ref_sp, deck_file, deck_vars)
        record = read_name_binding(
            script, deck_file, ran=name_binding_enabled(options, abstract_echo)
        )
        pin_anchors = read_pin_anchors(work_dir, anchor_pins)
        unresolved = (
            _unresolved_reference_calls(
                ref_sp,
                scan_top,
                verdict["coverage"]["declared_device_classes"],
                deck_file,
                _unresolved_reference_subckt_calls,
            )
            + passthrough_finding(passthrough, verdict)
            + abstract_findings(abstract_echo, lvsdb_path)
            + name_binding_findings(record)
        )
        extracted_netlist = None  # #11103: read before the work dir goes.
        if keep_extracted:
            extracted_netlist = lvs_runset_netlist.write_extracted_netlist(
                lvsdb_path,
                request_dir,
                shown_top,
                layout=layout,
                reference=reference,
                staged_reference=ref_sp,
                deck_file=deck_file,
                pin_order_sources=gate.sources if gate else (),
            )
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    # Removed-card disclosures are warnings, never the status decision (#9316, #11087),
    # as are the applied layout ties (#11557) and the anchored pins (#11984).
    mismatches = (
        verdict["mismatches"] + unresolved + filtered.disclosures + layout_ties.warnings
    )
    mismatches += pin_anchors.findings()
    if unresolved:
        verdict["status"] = STATUS_MISMATCH
    category_counts = Counter(m["category"] for m in mismatches)
    category_error_counts = Counter(
        m["category"] for m in mismatches if m["severity"] == "error"
    )

    application_version = runset_launch.application_version(binary)
    provenance, repo_root = gate_provenance(layout, application_version, gate)
    provenance["deck"] = {
        "name": os.path.basename(deck_file),
        "content_hash": runset_launch.sha_prefixed(deck_file),
        "released": None,
    }
    runset_output = (completed.stdout or "") + (completed.stderr or "")
    runset_block = {
        "deck_file": deck_file_echo,
        "deck_vars": deck_vars,
        "content_hash": runset_launch.sha_prefixed(deck_file),
        "klayout_application_version": application_version,
        "exit_status": completed.returncode,
        "engine_error_lines": runset_launch.error_lines(runset_output),
        # Issue #6903: the strict-port answer and the xref's own log.
        "strict_top_port_mode": strict_top_port_mode(runset_output),
        "xref_log": verdict.pop("runset_xref_log", []),
    }
    record_name_binding(abstract_echo, runset_block, record)
    # The deck ran behind klt's wrapper for the ties (#11557) or anchors (#11984).
    if record is None and (layout_ties.applied or pin_anchors.enabled):
        runset_block["comparison_mode"] = COMPARISON_MODE_OVERLAY
    provenance["runset"] = runset_block

    return {
        "schema_version": SCHEMA_VERSION,
        "engine": RUNSET_ENGINE,
        **abstract_echo,
        **scope.echo,
        **reference_conversion_echo(
            request["reference"],
            passthrough,
            pin_order_files_echo(gate, repo_root) if gate else None,
            filtered.policy,
            deck_file,
            net_ties,
        ),
        **hints_echo(net_ties.echo, ties, taps),
        **module_names_echo(gate),
        "layout": repo_relative_path(layout, repo_root=repo_root),
        "reference": request["reference"]["netlist"],
        "top": shown_top,
        "reference_top": source_top or verdict["reference_top"],
        "deck_file": deck_file_echo,
        "deck_vars": deck_vars,
        "options": {k: options[k] for k in _ECHOED_OPTIONS if k in options},
        "hints_applied": None,
        "status": verdict["status"],
        "power_connectivity": verdict["power_connectivity"],
        "body_verification": None,
        "top_level_pin_anchoring": pin_anchors.block(),
        "device_parameter_coverage": None,
        "coverage": verdict["coverage"],
        "device_census": verdict["device_census"],
        **runset_report_field(verdict, diagnose_passives),
        "mismatch_count": len(mismatches),
        "error_count": sum(category_error_counts.values()),
        "category_counts": dict(sorted(category_counts.items())),
        "category_error_counts": dict(sorted(category_error_counts.items())),
        "counts": verdict["counts"],
        "warnings": scope.warnings + verdict.get("warnings", []),
        "device_classes": verdict["coverage"]["declared_device_classes"]["layout"],
        "environment": runset_environment(
            binary,
            runset_block,
            layout,
            reference,
            request["reference"],
            extracted_netlist,
        ),
        "provenance": provenance,
        "mismatches": mismatches,
        "net_correspondence": verdict["net_correspondence"],
        "device_correspondence": None,
    }


def runset_lvs_response(
    request: dict[str, Any],
    request_dir: str,
    portable_paths: bool,
    omit_mismatches: bool,
    omit_net_correspondence: bool,
) -> dict[str, Any]:
    """The ``klayout-runset`` engine's finished report: the runset's own
    report (:func:`run_lvs_klayout_runset`) with both compaction knobs
    applied, then the ``portable_paths`` rewrite. Lives here rather than in
    ``lvs`` so that module stays under its size ratchet (issue #11147). Each
    knob blanks its own list only, after the runset has tallied its findings,
    so every summary field keeps its full-run value."""
    # Deferred: `_finish_response` lives in ``lvs`` (which imports this module).
    from .lvs import _finish_response

    report = run_lvs_klayout_runset(request, request_dir)
    report["mismatches_omitted"] = omit_mismatches
    if omit_mismatches:
        report["mismatches"] = []
    # Issue #11147: the runset's own `net_correspondence[]` (issue #2870)
    # compacts the same way -- the count is read off the full list first.
    report["net_correspondence_omitted"] = omit_net_correspondence
    report["net_correspondence_count"] = len(report["net_correspondence"])
    if omit_net_correspondence:
        report["net_correspondence"] = []
    return _finish_response(report, portable=portable_paths, request_dir=request_dir)
