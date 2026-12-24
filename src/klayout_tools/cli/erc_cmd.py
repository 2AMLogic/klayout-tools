"""``klt erc`` command: serialise the layer-by-layer connectivity model and
per-gate antenna-ratio verdict as text or JSON.

Output goes through the shared envelope helpers in :mod:`.output`, as with
every other ``klt`` subcommand -- see ``docs/json-contract.md``.

Exit codes (see ``docs/cli/erc.md`` for the full table):
    0 - "clean" (at least one antenna level graded, no antenna/connectivity
        finding) or "clean_partial" (the common rollup rule, issue #2109 --
        every executed check passed, but some requested antenna work was
        skipped, e.g. a full sky130 stack whose met3-5 roles have no
        antenna-ratio limit)
    1 - failed to run (bad file/spec, malformed stackup/via declaration,
        unknown --pdk, --findings-only together with --pdk, ambiguous top
        cell, or no net carries any gate-role geometry at all) -- returned
        by ``emit_error`` as ``output.ERROR_EXIT_CODE``
    3 - an actual finding/limit failure
    4 - no relevant checks (not_checked)
(2 is reserved for argparse usage errors, as with every other ``klt``
subcommand.)

The exit code answers the *antenna* question, because ``status`` does (see
``_EXIT_CODE_BY_STATUS`` below). On a PDK with no antenna-ratio table --
every PDK but sky130 and ihp-sg13g2 today, any run that omits ``--pdk``, and every
``--findings-only`` run (issue #2219, which skips the antenna accumulation
outright) -- that answer is permanently ``4``, however clean the design is.
A caller that wants only
the connectivity/structural read reads the payload's own ``erc_status``
(issue #2179) instead of the exit code; it is ``"clean"``/``"violations"``
regardless of whether an antenna table exists.

``--check <report>`` (issue #3060) switches ``klt erc`` from running a fresh
check into *verifying a previously committed* ``--format json`` report still
reproduces, as ``klt drc``/``klt lvs`` do -- see ``docs/cli/erc.md``,
"--check / --rerun". It is mutually exclusive with the positional ``file``/
``spec``. Cheap mode re-hashes the recorded layout and spec; ``--rerun``
re-runs ERC from the echoed inputs and diffs verdict-bearing fields. Both
report ``status: "match"`` (exit 0) or ``"drifted"`` (exit 3).

``--validate-spec <spec>`` (issue #4034) checks a spec file's schema and
cross-references without reading any layout and without producing a verdict:
``status: "valid"`` (exit 0) or the ordinary exit-1 error. It is mutually
exclusive with ``file``/``--check`` and refuses the layout-only flags.
"""

import argparse
import json
import sys

from ..coverage_work import coverage_work_count
from ..env_provenance import render_path_field
from ..erc import (
    ErcError,
    check_erc_report,
    rerun_erc_report,
    run_erc,
    validate_erc_spec,
)
from ..erc_pnr import supply_spec_from_pnr
from ..erc_spec import DISCLOSURE_KIND_UNEXPRESSIBLE
from ._request_file import RequestFileError, load_request_file
from ._stdout_encoding import escaped
from .output import (
    emit_error,
    emit_success,
    render_check_text,
    render_rerun_drift,
    write_json_file,
)

#: `status` -> exit code (issue #2115, applying the common rollup rule's
#: exit codes, #2109). `"clean_partial"` reports the same exit `0` as
#: `"clean"`: a partial result is a real, successful run, just not this
#: verb's *unconditional* success -- `klt signoff` is where that
#: distinction actually gates a citation (`docs/coverage-contract.md`'s
#: "Signoff qualification").
_EXIT_CODE_BY_STATUS = {
    "clean": 0,
    "clean_partial": 0,
    "violations": 3,
    "not_checked": 4,
}


def _emit_error(args: argparse.Namespace, exc: Exception) -> int:
    """``emit_error`` for a failed run, carrying the caller's strings.

    A text error line names what the caller passed -- the layout, the spec,
    the top cell, the deck, the committed report, the ``--pnr-response``
    file -- and, under ``--check --rerun``, the inputs the report recorded,
    which the rerun's error hands up in its own ``carried``. Printed raw, a
    line break in one of them split the line and an escape code reached the
    terminal (issue #10771); carried, each control character shows as an
    escape. ``--pdk`` and ``--output`` are left out: a message shows them
    through ``repr()``, which escapes them itself. The JSON envelope keeps
    the message as composed.
    """
    return emit_error(
        "erc",
        str(exc),
        args.format,
        carried=tuple(
            value
            for value in (
                args.file,
                args.spec,
                args.top,
                args.deck,
                args.check,
                args.validate_spec,
                args.pnr_response,
                *getattr(exc, "carried", ()),
            )
            if value
        ),
    )


def run(args: argparse.Namespace) -> int:
    if args.validate_spec is not None or args.pnr_response is not None:
        return _run_spec_mode(args)

    if args.check is not None:
        if args.output is not None:
            return emit_error(
                "erc", "--output cannot be combined with --check", args.format
            )
        # `file` is in `--check`'s mutually exclusive argparse group
        # (parser.py), and `spec` cannot be given without it -- so
        # file/spec alongside --check is already a usage error (exit 2).
        return _run_check(args)

    if args.rerun:
        return emit_error("erc", "--rerun requires --check <report>", args.format)
    if args.file is None or args.spec is None:
        return emit_error(
            "erc", "file and spec are required unless --check is given", args.format
        )

    try:
        report = run_erc(
            args.file,
            args.spec,
            top=args.top,
            pdk=args.pdk,
            deck=args.deck,
            findings_only=args.findings_only,
            omit_antenna_tables=args.omit_antenna_tables,
            compact=args.compact,
            progress=(
                args.progress
                if args.progress is not None
                else ("heartbeat" if not sys.stderr.isatty() else False)
            ),
        )
    except ErcError as exc:
        return _emit_error(args, exc)

    if args.output is not None:
        try:
            write_json_file(report, args.output)
        except OSError as exc:
            return emit_error(
                "erc", f"could not write report {args.output!r}: {exc}", args.format
            )
    emit_success(report, args.format, _print_text)
    return _EXIT_CODE_BY_STATUS[report["status"]]


def _run_spec_mode(args: argparse.Namespace) -> int:
    mode = "--pnr-response" if args.pnr_response is not None else "--validate-spec"
    layout_only = {
        "--output": args.output is not None,
        "--top": args.top is not None,
        "--pdk": args.pdk is not None,
        "--deck": args.deck is not None,
        "--findings-only": args.findings_only,
        "--omit-antenna-tables": args.omit_antenna_tables,
        "--compact": args.compact,
        "--rerun": args.rerun,
        "--progress": args.progress is not None,
    }
    conflicts = [flag for flag, given in layout_only.items() if given]
    if conflicts:
        return emit_error(
            "erc",
            f"{mode} reads no layout and runs no check, so it cannot "
            f"be combined with {', '.join(conflicts)}",
            args.format,
        )
    try:
        if args.pnr_response is not None:
            spec = supply_spec_from_pnr(load_request_file(args.pnr_response))
            # Both formats emit the editable JSON document, ready for redirection.
            emit_success(
                spec, args.format, lambda data: print(json.dumps(data, indent=2))
            )
            return 0
        result = validate_erc_spec(args.validate_spec)
    except (ErcError, RequestFileError) as exc:
        return _emit_error(args, exc)

    emit_success(result, args.format, _print_validate_spec_text)
    return 0


def _print_validate_spec_text(result: dict) -> None:
    print(f"spec: {escaped(result['spec'])}")
    print(f"status: {result['status']}")
    for section, count in result["counts"].items():
        print(f"  {section}: {count}")


def _run_check(args: argparse.Namespace) -> int:
    try:
        if args.rerun:
            result = rerun_erc_report(args.check)
        else:
            result = check_erc_report(args.check)
    except ErcError as exc:
        return _emit_error(args, exc)

    text_renderer = render_rerun_drift if args.rerun else render_check_text
    emit_success(result, args.format, text_renderer)

    return 0 if result["status"] == "match" else 3


def _print_declared_nets(report: dict) -> None:
    """The island count each declared net was actually graded on (issue
    #2497), rendered even when it passed -- the JSON payload's ``nets[]``.

    A clean ``erc.unconnected_net`` verdict is a statement about islands
    *carrying the declared label*, not about the islands the net's conductor
    geometry forms, so the courtesy view names the number it rests on rather
    than leaving a reader to assume the whole net was measured. ``.get``
    because this renderer is also pointed at stored payloads produced before
    the field existed; the block is skipped entirely when the spec declared
    no ``nets``, so text output is byte-identical for every spec that does
    not use the section.
    """
    declared_nets = report.get("nets") or []
    if not declared_nets:
        return
    print(f"declared nets: {len(declared_nets)}")
    for entry in declared_nets:
        print(
            f"  {escaped(entry['name'])}: matched_islands={entry['matched_islands']} "
            f"(expected {entry['expected_islands']}, "
            "counted over islands carrying the label)"
        )
        # Issue #2510: the unlabelled remainder on the roles this net owns
        # (`nets[].roles`). Printed only when measured, so an entry that
        # declares no roles -- and every stored pre-#2510 payload -- renders
        # exactly as before.
        if entry.get("unlabelled_islands") is not None:
            # Issue #2524: the declared `unlabelled_allowed_boxes` carve-out's
            # own effect, appended only when it excused something -- so a
            # measured-but-undeclared entry (and every stored pre-#2524
            # payload) renders exactly as #2510 left it.
            allowed = entry.get("unlabelled_allowed_islands") or 0
            suffix = f" allowed={allowed}" if allowed else ""
            print(
                f"    unlabelled on {','.join(map(escaped, entry['roles']))}: "
                f"islands={entry['unlabelled_islands']} "
                f"area={entry['unlabelled_area_um2']}um^2{suffix}"
            )


def _print_skipped_coverage(report: dict) -> None:
    """Name each skipped ``erc_coverage`` entry and its reason (issue #3745).

    A skipped ``erc.missing_tie:*`` (degenerate tap declaration) leaves
    ``erc_findings`` empty and the exit status 0, so ``erc_status:
    clean_partial`` alone is easy to read past. Printed only when something
    was skipped, so output is byte-identical otherwise. ``.get`` because
    this renderer is also pointed at stored payloads."""
    skipped = (report.get("erc_coverage") or {}).get("skipped") or []
    if not skipped:
        return
    skipped_count = sum(map(coverage_work_count, skipped))
    print(f"erc_skipped: {skipped_count} (not checked; see erc_coverage.skipped)")
    for entry in skipped:
        print(f"  {escaped(entry['id'])}: {escaped(entry['reason'])}")


def _print_gate_count(report: dict) -> None:
    """The gate count line, plus a note when it is zero (issue #2896).

    A passive-only cell has no transistor gate, so the antenna half has
    nothing to grade; say so rather than leaving a bare ``gates: 0``.
    """
    print(f"gates: {report['gate_count']}")
    if not report["gate_count"]:
        print("  (no transistor gate in this cell; antenna checks not applicable)")


def _print_antenna_tables_omitted(report: dict) -> None:
    """The ``--omit-antenna-tables`` note, printed only when the flag was used,
    followed by the gate and per-level counts of a ``--pdk`` projection
    (issue #10216)."""
    if report.get("antenna_tables_omitted"):
        print("antenna_tables_omitted: True (--omit-antenna-tables)")
    summary = report.get("antenna_summary")
    if summary is None:
        return
    counts = " ".join(f"{k}={v}" for k, v in summary["gates"].items())
    print(f"antenna_summary (gates): {counts}")
    for level in summary["levels"]:
        worst = level["worst"]
        worst_text = (
            f"{worst['antenna_ratio']} ({worst['gate_id']})" if worst else "none"
        )
        print(
            f"antenna_summary {escaped(level['layer'])}: pass={level['pass']} "
            f"violate={level['violate']} unchecked={level['unchecked']} "
            f"with_conductor={level['gates_with_conductor']} worst_ratio={worst_text}"
        )


def _print_compact_note(report: dict) -> None:
    """The ``--compact`` note (issue #2965), printed only when the payload
    carries the top-level ``compact`` block."""
    compact = report.get("compact")
    if compact is None:
        return
    print(
        f"  (--compact: per-gate rows omitted; "
        f"{compact['antenna_levels_skipped']} antenna levels skipped "
        f"for {compact['skipped_reason']})"
    )


def _where(bbox: dict) -> str:
    """A raw-database-unit box in the rendering ``klt drc``'s own text
    violations use."""
    return f"({bbox['left']},{bbox['bottom']})-({bbox['right']},{bbox['top']})"


def _print_short_location(finding: dict) -> None:
    """Where a metal ``erc.supply_short`` is (issue #10716): the text view
    of ``labels`` -- the shorted island and the two labels the path runs
    between. Printed only for a finding that carries the fields, so every
    other rule, and every stored payload produced before they existed,
    renders exactly as before."""
    labels = finding.get("labels")
    if labels is None:
        return
    if finding.get("bbox") is not None:
        print(
            f"    shorted island: {_where(finding['bbox'])}  layer={finding['layer']}"
        )
    ends = []
    for name in (finding["net"], finding["other_net"]):
        label = next((entry for entry in labels if entry["net"] == name), None)
        if label is None:
            ends.append(f"{name} (no label reached)")
        else:
            ends.append(f"{name} ({label['x']},{label['y']}) on {label['layer']}")
    print(f"    labels: {' -> '.join(ends)}  ({finding['label_count']} on the island)")


def _print_short_path(finding: dict) -> None:
    """The conductor path of a metal ``erc.supply_short`` (issue #10716):
    its length, its extent and its listed shapes, one line each."""
    path = finding.get("path")
    if path is None:
        if finding.get("labels") is not None:
            print("    path: none found between the labels")
        return
    count = finding["path_shape_count"]
    note = f"  (first and last of {count})" if len(path) < count else ""
    print(
        f"    path: {count} shape{'s' if count != 1 else ''} over "
        f"{_where(finding['path_bbox'])}{note}"
    )
    for shape in path:
        print(f"      {shape['layer']} {_where(shape['bbox'])}")


def _print_text(report: dict) -> None:
    """The courtesy text view. Every name, path and reason the layout, the
    spec or the caller supplied -- a gate's label, a stackup role, a declared
    net, a finding's description, the paths, the ``--pdk`` and ``--deck``
    names -- is fitted by ``escaped``: a label holding a line break printed
    rows of its own, ``erc_status: clean`` among them, and an escape code
    reached the terminal (issue #10761). What ``klt`` derives itself -- ids,
    verdicts, reasons of its own -- is printed as it is.
    """
    print(f"file: {escaped(render_path_field(report['file']))}")
    print(f"spec: {escaped(report['spec'])}")
    print(f"pdk: {escaped(report['pdk'])}")
    # `--deck` (issue #2204): omitted entirely when no deck was selected, so
    # a caller who never opts into deck-driven device-marker auto-detection
    # sees byte-identical text output to before this issue -- matching
    # `provenance.devices`' own conditional-field convention in JSON mode.
    deck_provenance = (report.get("provenance") or {}).get("deck")
    if deck_provenance is not None:
        print(f"deck: {escaped(deck_provenance['name'])}")
    print(f"findings_only: {report['findings_only']}")
    _print_antenna_tables_omitted(report)
    print(f"status: {report['status']}")
    print(f"gate_role: {escaped(report['gate_role'])}")
    _print_gate_count(report)
    _print_compact_note(report)

    for gate in report["gates"]:
        print()
        label = gate["net"] if gate["net"] else gate["gate_id"]
        # (issue #9453) A declared-supply gate is exempt from grading; say
        # so on the gate line rather than leaving a bare `unchecked`.
        exemption = gate.get("antenna_exemption")
        exempt = (
            f" antenna_exemption={exemption['reason']} "
            f"({', '.join(map(escaped, exemption['nets']))})"
            if exemption
            else ""
        )
        print(
            f"{gate['gate_id']} ({escaped(label)}): "
            f"gate_area={gate['gate_area_um2']} um^2 "
            f"antenna_verdict={gate['antenna_verdict']}{exempt}"
        )
        for level in gate["levels"]:
            if level["step_area_um2"] is None:
                # `--findings-only` (issue #2219): the accumulation was
                # never performed, so say that rather than rendering the
                # nulls as if they were measurements. An exempt gate names
                # its exemption reason instead (issue #9453).
                why = f"({exemption['reason']})" if exemption else "(--findings-only)"
                print(
                    f"  {escaped(level['layer'])}: accumulation skipped {why}  "
                    "verdict=unchecked"
                )
                continue
            print(
                f"  {escaped(level['layer'])}: step={level['step_area_um2']} um^2  "
                f"cumulative={level['cumulative_area_um2']} um^2  "
                f"antenna_ratio={level['antenna_ratio']} "
                f"(max={level['antenna_ratio_max']}) "
                f"verdict={level['verdict']}"
            )
            remedy = level["remedy"]
            if remedy is not None:
                target = remedy["target_layer"]
                suffix = f" -> {escaped(target)}" if target else ""
                print(f"    remedy: {remedy['type']}{suffix}")

    print()
    print(f"erc_status: {report['erc_status']}")
    # The spec's own "no tap declared, here is why" statement (issue
    # #2234), when it declared one. The JSON payload carries it as
    # `ties_disclosure`; surfacing it here keeps the courtesy view from
    # rendering a disclosing stream identically to one that never declared
    # `ties` at all -- the exact conflation the disclosure form exists to
    # end. A non-default `kind` (issue #2247) is named in the label for the
    # same reason: the two disclosures have different remedies, and a human
    # reading the terminal should not have to open the JSON to tell a
    # "redraw the layout" case from a "use a different build" one. `.get`
    # because this renderer is also pointed at stored payloads produced
    # before the field existed.
    disclosure = report.get("ties_disclosure")
    if disclosure is not None:
        kind = disclosure.get("kind", DISCLOSURE_KIND_UNEXPRESSIBLE)
        label = (
            "ties_disclosure"
            if kind == DISCLOSURE_KIND_UNEXPRESSIBLE
            else f"ties_disclosure ({kind})"
        )
        print(f"{label}: {escaped(disclosure['reason'])}")
        # (issue #2541) Which classes the disclosure is about, when the
        # spec named them -- a partial declaration's disclosure says
        # nothing useful in the courtesy view without them ("some tie you
        # cannot see was not declared"). Printed as a trailing line rather
        # than folded into the label above so the existing single-line
        # rendering of every pre-#2541 disclosure is unchanged.
        undeclared = disclosure.get("undeclared_classes") or []
        if undeclared:
            print(f"  undeclared classes: {', '.join(map(escaped, undeclared))}")
    _print_declared_nets(report)
    _print_skipped_coverage(report)
    print(f"erc_findings: {report['erc_finding_count']}")
    for finding in report["erc_findings"]:
        subject = finding["net"] or finding["gate_id"] or finding["layer"] or "?"
        print(
            f"  [{finding['rule']}] {escaped(subject)}: "
            f"{escaped(finding['description'])}"
        )
        # Per-island locations for a multi-island `erc.unconnected_net`
        # (issue #2194) -- the count alone says nothing about where to
        # look. Raw-database-unit boxes, same `(left,bottom)-(right,top)`
        # rendering `klt drc`'s own text violations use.
        for i, island in enumerate(finding["islands"] or []):
            bbox = island["bbox"]
            where = (
                f"({bbox['left']},{bbox['bottom']})-({bbox['right']},{bbox['top']})"
                if bbox is not None
                else "?"
            )
            print(
                f"    island {i + 1}: {where}  layer={escaped(island['layer'])}  "
                f"shapes={island['shape_count']}"
            )
        # A metal `erc.supply_short` (issue #10716) has no islands to list:
        # its two names share one. It says where that island is, which
        # labels the short joins, and the conductor path between them.
        _print_short_location(finding)
        _print_short_path(finding)
