"""Text renderers for a tier report's citations and summary dispositions.

Moved out of :mod:`.cli.signoff_cmd` to keep that module under its size
ratchet, following the same precedent as the ``signoff_*`` module splits:
the not-applicable, justified-gap, structural-row and composition renderers
live here. The tier summary and per-item listings distinguish these
dispositions from met items. Composed rows use ``[COMP ]`` and name the
sub-blocks that supply their evidence.
"""

from __future__ import annotations

import json
import shlex

from ..signoff_composition import STATUS_MET_BY_COMPOSITION
from ..signoff_coverage_disclosure import drc_citation_lines
from ..signoff_evidence_pin import CONTENT_HASH_BASIS_EVIDENCE_FILE
from ..signoff_git_source import member_label
from ..signoff_justified_gap import FINDING_JUSTIFIED_GAP_WITHOUT_ISSUE_LINK
from ..signoff_store_pin import CONTENT_HASH_BASIS_ARTIFACT_MANIFEST
from ..signoff_text_line import print_report_line
from ..signoff_unmatched_evidence import FINDING_UNMATCHED_EVIDENCE_KEY
from ..signoff_unmet_reasons import _REASON_LAYOUT_STREAM_MISMATCH
from ._stdout_encoding import encodable_on_stdout, escaped
from .color import Palette


def input_verified_statement(citation: dict) -> str | None:
    """Describe the hash source and whether the grader read its bytes."""
    verified = citation.get("input_verified")
    if verified is None and citation.get("content_hash") is None:
        return None
    closure = citation.get("sim_closure") or {}
    if closure.get("status") == "stale":
        paths = ", ".join(
            escaped(row.get("path") or "(unnamed)") for row in closure["stale"]
        )
        return f"CHANGED -- recorded hashes differ for simulation includes {paths}"
    basis = citation.get("content_hash_basis")
    if basis == CONTENT_HASH_BASIS_ARTIFACT_MANIFEST:
        return (
            "used the sha256 recorded for the member in the committed store manifest "
            "-- the artifact itself was not read"
        )
    if basis == CONTENT_HASH_BASIS_EVIDENCE_FILE:
        return "re-hashed the evidence file itself -- matches"
    if verified is True:
        return "re-hashed the artifact this envelope names -- matches"
    if verified is False:
        return (
            "CHANGED -- the artifact this envelope names no longer matches "
            "the content_hash it recorded"
        )
    return (
        "not re-hashed (content_hash compared against this envelope's own "
        "claim only -- the artifact itself was not read)"
    )


def _not_applicable_suffix(report: dict) -> str:
    """``", N not_applicable"`` when the report has items satisfied by a
    recorded "not applicable" (issue #2865); empty otherwise, so a report
    with none renders exactly as before."""
    count = report.get("t1_not_applicable_count")
    return f", {count} not_applicable" if count else ""


def _justified_gap_suffix(report: dict) -> str:
    """``", N justified gaps"`` when the report declares justified gaps
    (issue #5599); empty otherwise, so a report declaring none renders
    exactly as before -- "N met, M justified gaps, K unmet" readable at a
    glance."""
    count = report.get("t1_justified_gap_count")
    return f", {count} justified gaps" if count else ""


def _composed_suffix(report: dict) -> str:
    """``", N composed (parent boundary uncovered)"`` when the report has
    rows met by composition (issue #6927); empty otherwise, so a report
    that composes nothing renders exactly as before. The parenthetical is
    the point of the count: composition is visible evidence, never T1 --
    the parent's own boundary is exactly what those rows do not cover."""
    count = report.get("t1_composed_count")
    return f", {count} composed (parent boundary uncovered)" if count else ""


def _print_t1_scope_shortfall(row: dict, source_doc: str, palette: Palette) -> None:
    """Print the one-line disclosure for a checklist shorter than what this
    build grades (issue #2202), or nothing when there is none to make.

    ``row`` is a tier report or one ``--fleet`` ``blocks[]`` entry -- both
    carry the ``t1_item_count``/``build_t1_item_count`` pair, and the
    shortfall is a property of that pair, not of the mode. Both callers
    therefore delegate the *whole* decision here (rather than testing a
    returned line themselves) so neither grows a branch for it.

    Printed only for a genuine shortfall (this build grades *more* than the
    parsed doc lists). The opposite skew -- a doc listing items this build
    has no rules for -- is already loud per row (``graded_by_build: false``),
    and ``None`` (this build cannot read its own doc) claims nothing at all,
    matching the JSON field's own rule.
    """
    build_count = row.get("build_t1_item_count")
    doc_count = row["t1_item_count"]
    if build_count is None or build_count <= doc_count:
        return
    print_report_line(
        f"scope: {build_count - doc_count} more T1 item(s) "
        f"this build grades are not in {source_doc}",
        style=(palette.red, palette.reset),
        before="        ",
        after=f" (this build's own doc lists {build_count})",
    )


def status_marker(status: str, palette: Palette) -> tuple[str, str]:
    """The ``(marker, color)`` for an item ``status`` in the text report.

    Moved here from ``signoff_cmd.py`` (issue #6927) so the new
    ``met_by_composition`` status -- yellow, never the plain MET green --
    lives beside the other per-disposition renderers in this module.
    """
    if status == STATUS_MET_BY_COMPOSITION:
        return "COMP ", palette.yellow
    if status == "met":
        return "MET  ", palette.green
    if status == "not_applicable":
        return "N/A  ", palette.green
    return "UNMET", palette.red


def _print_composed_from(item: dict) -> None:
    """Print sub-block citations for composed rows (#6927) and unmet rows (#7361).

    Evidence hashes let readers spot stale citations in a saved text report.
    """
    if item["status"] == STATUS_MET_BY_COMPOSITION:
        label = "composed from"
        entries = item.get("composed_from") or []
    elif item["status"] == "unmet":
        label = "sub-block"
        entries = (item.get("detail") or {}).get("composition", [])
    else:
        return
    for entry in entries:
        source = entry["source"] if entry["source"] is not None else "<inline>"
        note = (
            f", content_hash={entry['content_hash']}"
            if entry.get("content_hash")
            else ""
        )
        print_report_line(
            f"        {label}: {entry['block']} "
            f"(source={source}, status={entry['status']}{note})"
        )


def _print_not_applicable(item: dict) -> None:
    """The evidence behind a ``not_applicable`` item (issue #2865): the
    ratified spec and the committed statement, each with its content hash,
    and the statement's per-row reasons."""
    block = item.get("not_applicable")
    if not block:
        return
    spec = block["spec"]
    statement = block["statement"]
    print_report_line(
        f"        not applicable: spec {spec['file']} "
        f"(status={spec['status']}, rows={spec['row_count']}, "
        f"content_hash={spec['content_hash']})"
    )
    print_report_line(
        f"        statement: {statement['file']} "
        f"(content_hash={statement['content_hash']})"
    )
    for row in statement["rows"]:
        print_report_line(f"          {row['id']} [{row['class']}]: {row['reason']}")


def _print_justified_gaps(item: dict) -> None:
    """Each justified declared gap with its evidence (issue #5599): the
    human reason, the hash-bound rationale artifact, and the issue that
    would close it -- with the missing-link finding inline when no issue is
    recorded (operator ruling on #5858, 2026-11-17)."""
    for gap in (item.get("detail") or {}).get("justified_gaps") or []:
        print_report_line(f"        justified gap: {gap['id']} [{gap['reason']}]")
        print_report_line(
            f"          rationale: {gap['rationale']['file']} "
            f"(content_hash={gap['rationale']['content_hash']})"
        )
        if gap["issue"]:
            print_report_line(f"          issue: {gap['issue']}")
        else:
            print_report_line(
                f"          finding: {FINDING_JUSTIFIED_GAP_WITHOUT_ISSUE_LINK} "
                "-- no issue names what would close this gap"
            )


def _print_unmatched_evidence_keys(result: dict) -> None:
    """One line per ``evidence`` key no graded row reads (issue #9617), or
    nothing when every key is read.

    The justified-gap finding is printed inline beside its gap; this one
    belongs to no row -- the key matched none -- so it is printed once, in
    the report header with the other manifest declarations, where a claimant
    checking whether their citation counted will look. Reported only: the
    verdict below it is unchanged by the key."""
    for finding in result.get("findings") or []:
        if finding.get("finding") == FINDING_UNMATCHED_EVIDENCE_KEY:
            print_report_line(
                f"finding: {FINDING_UNMATCHED_EVIDENCE_KEY} "
                f"-- evidence key {finding['key']!r} matches no graded row; "
                "it was not graded and cannot change the verdict"
            )


def print_layout_stream_mismatch(item: dict) -> None:
    """Issue #9884: under an item 2 refused with ``layout_stream_mismatch``,
    the streams it attests and each cited physical report that hashed
    another -- both digests, so the pairing reads without the JSON. Prints
    nothing for every other item."""
    block = (item.get("detail") or {}).get(_REASON_LAYOUT_STREAM_MISMATCH)
    if not block:
        return
    print_report_line(
        f"        layout stream: item 2 attests {', '.join(block['attested'])}"
    )
    for conflict in block["conflicts"]:
        citation = conflict["citation"]
        if "pointer" in conflict:
            citation += f"#{conflict['pointer']}"
        if "cwd" in conflict:
            citation += f" [cwd={conflict['cwd']}]"
        print_report_line(
            f"        layout stream: item {conflict['item']} {conflict['kind']} "
            f"({citation}) hashed {conflict['content_hash']}, "
            "which item 2 did not attest"
        )


def _sta_corner_label(entry: dict) -> str:
    """The corner an ``sta_timing_failed`` entry names, fitted to one line.

    The name is copied from the cited `klt sta` report, so a string goes
    through :func:`escaped`: an ESC or a line break in it prints as ``\\x1b``
    or ``\\n`` instead of driving the terminal or starting a row. A name that
    is not a string prints as its JSON, like the values beside it. Only a
    missing or empty name reads as unnamed."""
    corner = entry["corner"]
    if corner is None or corner == "":
        return "(single corner)" if entry.get("single_corner") else "(unnamed corner)"
    return escaped(corner) if isinstance(corner, str) else json.dumps(corner)


def _print_sta_timing_failed(item: dict) -> None:
    """Issue #10448: one line per `klt sta` corner that failed the slack or
    ``timing_status`` rule, with the values compared, so a ``check_failed``
    row says which corner and which side. Prints nothing for every other
    item.

    The corner name and the citation label are the report's and the
    manifest's own text, so both are escaped; the values are JSON, which
    escapes a control character itself."""
    for entry in (item.get("detail") or {}).get("sta_timing_failed") or []:
        values = ", ".join(
            f"{key}={json.dumps(entry[key])}"
            for key in ("worst_slack_ns", "worst_hold_slack_ns", "timing_status")
        )
        source = f" [{escaped(entry['citation'])}]" if "citation" in entry else ""
        line = (
            f"        timing failed: {_sta_corner_label(entry)} "
            f"({', '.join(entry['failed'])}): {values}{source}"
        )
        print_report_line(encodable_on_stdout(line))


def print_unmet_listings(item: dict) -> None:
    """The per-offender lines under an unmet item's ``reason:`` line."""
    _print_sta_timing_failed(item)
    print_layout_stream_mismatch(item)


def print_binding_members(members: list[dict] | None) -> None:
    """Print each member's status (issue #3044) and its ``reason``, if any
    (#9471). Moved unchanged from :mod:`.signoff_cmd`, which imports it back
    by name, for that module's file-size ratchet."""
    for member in members or []:
        path = escaped(member_label(member.get("path")))
        suffix = f" ({member['reason']})" if member.get("reason") else ""
        print_report_line(f"        member {path}: {member.get('status')}{suffix}")


def _print_partition_boundary(result: dict) -> None:
    """Print a `"mixed-signal"` manifest's declared partition boundary (issue
    #2278) under the `block:`/`kind:` header, or nothing when it declared
    none.

    Printed **once per declared partition**, not on each of that partition's
    eleven rows: unlike `coverage`/`body_bias` (per-citation facts, shown
    beside the citation they qualify), the boundary is one constant statement
    per partition, and restating it eleven times would bury the checklist it
    qualifies. The JSON carries it per row as well, where a consumer
    filtering `.items[]` needs each row to be self-contained.

    Absent entirely when nothing was declared -- "no statement" must not read
    as "the partitions were defined" -- exactly as an undeclared boundary is
    absent from the JSON rather than rendered `null`.
    """
    boundary = result.get("partition_boundary") or {}
    if not boundary:
        return
    print_report_line("partition boundary:")
    for partition, text in boundary.items():
        print_report_line(f"  {partition}: {text}")


def _print_manifest_notes(result: dict) -> None:
    """The report header's statements about the manifest itself, printed
    ahead of the ``tier:`` line: the declared partition boundary, then any
    ``evidence`` key no graded row reads (issue #9617). One call, so the
    tier-report renderer gains no line for the second."""
    _print_partition_boundary(result)
    _print_unmatched_evidence_keys(result)


def print_upstream_source(result: dict, label: str) -> None:
    """Print the manifest's upstream repository and commit when declared."""
    upstream = result.get("upstream_source")
    if upstream:
        print_report_line(f"{label}: {upstream['repository']} @ {upstream['commit']}")


def _print_structural_rows(item: dict) -> None:
    """Each structurally dispositioned row with its evidence (issue #6985):
    the claimed fact and the hash-bound artifact that evidences it. The
    hash pin proves the artifact is unchanged, not that the property holds
    -- ``klt`` records and freshness-pins it, it does not execute any
    check."""
    for row in (item.get("detail") or {}).get("structural_rows") or []:
        print_report_line(f"        structural: {row['id']} [{row['claim']}]")
        print_report_line(
            f"          artifact: {row['artifact']['file']} "
            f"(content_hash={row['artifact']['content_hash']})"
        )


#: How a ``detail.fv_inputs[]`` entry that did not verify reads, by status.
_FV_INPUT_STATEMENTS = {
    "stale": ("CHANGED", "recorded hash no longer matches"),
    "unverifiable": ("NOT COMPARED", "no readable, tracked file or no recorded hash"),
}


def print_unverified_graded_citations(item: dict) -> None:
    """One line per list member whose input no longer verifies (issue #8341).

    The ``cite:``/``input:`` lines describe only the item's primary
    citation, so an ``input_verified: false`` on any other
    ``citations_graded[]`` entry was reachable only through the JSON. Every
    ``False`` member is listed here, the primary included when it is one, so
    the count does not depend on manifest order. ``True`` and ``None``
    members print nothing, and an item without the list prints nothing.
    Disclosure only: no grade reads this.

    A refused ``functional-verification`` citation (issue #10460) also names
    each input that did not verify, from ``detail.fv_inputs``: the changed
    source or request, and any that could not be compared. A source's
    ``path`` is the cited report's own text and a request's the manifest's,
    so both go through :func:`escaped`: an ESC or a line break in one prints
    as ``\\x1b`` or ``\\n`` instead of driving the terminal or starting a row.
    """
    graded = item.get("citations_graded") or []
    for position, entry in enumerate(graded, start=1):
        if entry.get("input_verified") is False:
            print_report_line(
                f"        input CHANGED (member {position} of {len(graded)}): "
                f"{escaped(entry.get('citation'))} -- recorded hash no longer matches"
            )
    for entry in (item.get("detail") or {}).get("fv_inputs") or []:
        said = _FV_INPUT_STATEMENTS.get(entry.get("status"))
        if said is not None:
            print_report_line(
                f"        input {said[0]} ({escaped(entry.get('role'))}): "
                f"{escaped(entry.get('path'))} -- {said[1]}"
            )


def _print_stale_deck_drift(drift: dict, member: str = "") -> None:
    """The ``deck_drift: stale`` line for one citation's ``deck_drift`` entry
    (issue #9550); nothing for any other state. ``member`` qualifies the line
    for a list member (``" (member 2 of 3: b.json)"``)."""
    if drift.get("state") != "stale":
        return
    print_report_line(
        f"        deck_drift: stale{member} -- the cited report ran against a deck "
        "this klt does not ship "
        f"(cited_deck_content_hash={drift.get('cited_deck_content_hash')}, "
        f"running_deck_content_hash={drift.get('running_deck_content_hash')}, "
        f"cited_klt_version={drift.get('cited_klt_version')})"
    )


def _print_citation_deck_drift(
    citation: dict, member: str = "", label: str | None = None
) -> None:
    parts = citation.get("parts") or []
    if not parts:
        where = f"{member}: {escaped(label)}" if label else member
        _print_stale_deck_drift(
            citation.get("deck_drift") or {}, f" ({where})" if where else ""
        )
        return
    # The lead part is also copied into the compound citation. Print each
    # part once and identify its evidence, including within grouped item 11.
    for part in parts:
        source = escaped(part.get("file") or part.get("command"))
        where = member or part["kind"]
        _print_stale_deck_drift(part.get("deck_drift") or {}, f" ({where}: {source})")


def print_citation_disclosures(citation: dict, item: dict | None = None) -> None:
    """Print stale decks for DRC, LVS and ERC, plus DRC coverage and waivers.

    ``coverage:`` (issue #2002) is the cited run's own coverage statement,
    shown beside the "clean" it qualifies -- item 3's doc requires the claim
    to disclose these and ``klt signoff`` does not grade them, so a reviewer
    needs them in the artifact they read; absent for evidence committed
    before ``klt drc`` reported coverage. ``waived:`` (issue #9549) follows
    it for a citation whose ``klt drc`` run applied ``--waivers``; both come
    from :func:`..signoff_coverage_disclosure.drc_citation_lines`, the one
    renderer the ``detail.cited_evidence`` echo of a refusal shares.

    ``deck_drift:`` prints one line per stale report. List members include
    their position and evidence label. Compound citations identify each
    stale part by its artifact. The JSON carries all three deck states.
    """
    members = (item or {}).get("citations") or []
    if len(members) < 2:
        _print_citation_deck_drift(citation)
    else:
        graded = (item or {}).get("citations_graded") or []
        aligned = len(graded) == len(members)
        for position, member in enumerate(members, start=1):
            where = f"member {position} of {len(members)}"
            label = graded[position - 1].get("citation") if aligned else None
            _print_citation_deck_drift(member, where, label)
    for line in drc_citation_lines(citation):
        print_report_line(f"        {line}")


def command_scorer_statement(block: dict, where: str = "") -> str:
    """The ``scoring command:`` text for one ``scoring_command`` block (issue
    #10814): the command as ``shlex.join`` shows it, then the block's own
    statement.

    Each ``argv`` element goes through :func:`escaped` before the join, so a
    newline, CR, ESC or U+2028 in a recorded argument prints as its escape
    and neither ends the line nor starts a row: ``argv`` is the cited
    report's text, never the renderer's. A report that records no ``argv``
    says so instead of naming a command.
    """
    argv = block.get("argv")
    shown = (
        shlex.join(escaped(part) for part in argv)
        if isinstance(argv, list)
        else "(argv not recorded)"
    )
    return f"scoring command{where}: {shown} -- {block.get('statement')}"


def command_scorer_suffix(detail: dict | None) -> str:
    """What the envelope-aggregation text appends to a check's own line for a
    report scored by the caller's command (issue #10814); ``""`` for every
    other check."""
    block = (detail or {}).get("scoring_command")
    return f" ({command_scorer_statement(block)})" if block else ""


def print_command_scorers(item: dict) -> None:
    """One ``scoring command:`` line per caller-scored report a tier item
    cites (issue #10814), or nothing when it cites none.

    A ``met`` item is read through ``citation`` and every ``citations[]``
    member, an unmet one through ``citations_graded[]`` and, failing that,
    ``detail.cited_evidence``. So a functional report listed after the
    group's first member -- the only one the ``cite:`` line names -- still
    says who scored it, whether it or another member is what failed. A list
    qualifies each line with the member's position and evidence label, as
    the ``deck_drift:`` lines do.
    """
    citations = item.get("citations") or []
    if not citations and item.get("citation"):
        citations = [item["citation"]]
    graded = item.get("citations_graded") or []
    cited = (item.get("detail") or {}).get("cited_evidence") or {}
    if citations:
        members = [(c, c.get("file") or c.get("command")) for c in citations]
    elif graded:
        members = [(g, g.get("citation")) for g in graded]
    else:
        members = [(cited, cited.get("file") or cited.get("command"))]
    for position, (member, label) in enumerate(members, start=1):
        block = member.get("scoring_command")
        if not block:
            continue
        where = (
            f" (member {position} of {len(members)}: {escaped(label)})"
            if len(members) > 1
            else ""
        )
        print_report_line(f"        {command_scorer_statement(block, where)}")
