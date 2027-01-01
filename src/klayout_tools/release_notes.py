"""Release notes for a block release package (issue #12407).

:func:`render_notes` writes ``RELEASE_NOTES.md`` from the package's own
documents -- the provenance file, the packaged ``klt signoff`` report and the
file digests -- and from nothing else, so the notes cannot say more than the
files beside them do. Same documents, same bytes.

A block that is not graded at a tier is titled a pre-release, opens with a
notice saying so and lists every T1 item that is not met with its reason.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .design_evidence_tiers import CANONICAL_DOC_LABEL
from .release_citations import command_items, role_citations
from .release_package import (
    CHECKSUMS,
    NOTES,
    RENDER_FULL,
    RENDER_NO_FILL,
    RENDER_OVERVIEW,
    ROLE_DRC_REPORT,
    STATUS_RELEASE,
    full_checklist,
    t1_rows,
    t1_satisfied,
)

#: The words every pre-release's notice opens with.
PRERELEASE_NOTICE = "**Pre-release"

_ROLE_TEXT = {
    "layout_gds": "layout, compressed GDSII",
    "layout_oasis": "layout, OASIS",
    "netlist": "netlist the LVS reports compare against",
    "render_overview": "render: overview",
    "render_full": "render: full physical stream",
    "signoff_manifest": "signoff manifest",
    "signoff_report": "`klt signoff` report",
    "provenance": "provenance",
    "drc_report": "DRC report",
    "lvs_report": "LVS report",
    "extract_report": "extraction report",
    "layout_attestation": "layout attestation (T1 item 2)",
}


def _code(value: Any) -> str:
    return "unknown" if value is None else f"`{value}`"


def _row_label(row: Mapping[str, Any]) -> str:
    partition = row.get("partition")
    suffix = f" ({partition})" if partition else ""
    return f"#{row.get('id')} {row.get('title')}{suffix}"


def _source_line(source: Mapping[str, Any]) -> str:
    line = f"- **Source commit:** {_code(source.get('commit'))}"
    if source.get("origin") != "git":
        return line + " (declared; the files were not read from a git checkout)"
    if source.get("dirty"):
        line += " with uncommitted changes to tracked files"
    untracked = source.get("untracked_inputs") or []
    if untracked:
        names = ", ".join(_code(name) for name in untracked)
        line += f"; inputs not tracked at this commit: {names}"
    return line


def _identity(provenance: Mapping[str, Any]) -> list[str]:
    pdk = provenance.get("pdk") or {}
    layout = provenance.get("layout") or {}
    source = layout.get("source") or {}
    tools = provenance.get("tools") or {}
    revision = pdk.get("revision")
    return [
        "## What this is",
        "",
        f"- **Block:** {_code(provenance.get('block'))} "
        f"(kind {_code(provenance.get('kind'))})",
        f"- **PDK:** {_code(pdk.get('name'))}"
        + (f", revision {_code(revision)}" if revision else ", revision unknown"),
        f"- **Top cell:** {_code(layout.get('top_cell'))}",
        _source_line(provenance.get("source") or {}),
        f"- **Layout SHA-256:** {_code(source.get('content_hash'))} -- the "
        f"stream the checks are bound to, carried by `{source.get('file')}` "
        f"({source.get('packaged_encoding')})",
        f"- **Tools:** klt {_code(tools.get('klt_version'))}, "
        f"KLayout {_code(tools.get('klayout_version'))}",
        "",
    ]


def _notice(report: Mapping[str, Any], manifest: Mapping[str, Any]) -> list[str]:
    """The notice a pre-release opens with: T1 not met, or met by a package
    or by evidence that the commit it names does not account for."""
    commands = command_items(report, manifest)
    if not full_checklist(report):
        count = report.get("build_t1_item_count")
        scope = (
            f"The grading build requires {count} distinct items."
            if count is not None
            else "The grading build's checklist size is unknown."
        )
        reason = (
            f"{PRERELEASE_NOTICE}** The {report.get('t1_item_count')}-item "
            f"checklist does not establish a full T1 pass. {scope}"
        )
    elif report.get("tier") and commands:
        items = ", ".join(f"#{item}" for item in commands)
        reason = (
            f"{PRERELEASE_NOTICE}:** the block is graded "
            f"{_code(report.get('tier'))}, but the evidence for {items} comes "
            "from a command, and nothing shows which files that command read."
        )
    elif report.get("tier"):
        reason = (
            f"{PRERELEASE_NOTICE}:** the block is graded "
            f"{_code(report.get('tier'))}, but this package was not built "
            "from a clean checkout of the commit it names."
        )
    else:
        reason = (
            f"{PRERELEASE_NOTICE}: this block does not pass T1** "
            f"({report.get('t1_met_count')} of {report.get('t1_item_count')} "
            "items met). The items not met are listed under "
            "[T1 signoff](#t1-signoff)."
        )
    return [f"> {reason}", ""]


def _signoff(report: Mapping[str, Any]) -> list[str]:
    met, exempt, unmet = [], [], []
    for row in t1_rows(report):
        if row.get("status") == "met":
            met.append(row)
        elif t1_satisfied(row):
            exempt.append(row)
        else:
            unmet.append(row)
    tier = report.get("tier")
    extra = f", {len(exempt)} not applicable" if exempt else ""
    lines = ["## T1 signoff", ""]
    doc = report.get("source_doc")
    if doc and doc != CANONICAL_DOC_LABEL:
        lines += [f"Graded using the alternate checklist {_code(doc)}.", ""]
    lines += [
        f"Tier: {_code(tier) if tier else '**none**'} -- "
        f"{report.get('t1_met_count')} of {report.get('t1_item_count')} T1 "
        f"items met{extra}.",
        "",
        "### Met",
        "",
        *([f"- {_row_label(row)}" for row in met] or ["- none"]),
        "",
    ]
    if exempt:
        lines += [
            "### Not applicable",
            "",
            *[f"- {_row_label(row)}" for row in exempt],
            "",
        ]
    lines += [
        "### Not met",
        "",
        *(
            [f"- {_row_label(row)} -- `{row.get('reason')}`" for row in unmet]
            or [
                "- none"
                if full_checklist(report)
                else "- The full T1 checklist remains unverified."
            ]
        ),
        "",
    ]
    return lines


#: A coverage list longer than this is folded under a ``<details>`` block.
_FOLD_AFTER = 12


def _coverage_value(name: str, value: Any) -> list[str]:
    """One ``coverage`` field as the signoff report quotes it: a list of
    names with its count -- every name, folded when there are many -- or the
    value itself for any other shape."""
    if not (isinstance(value, list) and all(isinstance(e, str) for e in value)):
        return [f"- `{name}`: `{value}`"]
    if not value:
        return [f"- `{name}`: none"]
    names = ", ".join(f"`{entry}`" for entry in value)
    if len(value) <= _FOLD_AFTER:
        return [f"- `{name}` ({len(value)}): {names}"]
    return [
        f"- `{name}` ({len(value)}):",
        "",
        "  <details><summary>all names</summary>",
        "",
        f"  {names}",
        "",
        "  </details>",
    ]


def _graded_as(citation: Mapping[str, Any]) -> str:
    """The verdict of one citation: the status the signoff report quotes, or
    why it refused the report when it quotes none."""
    if "check_status" in citation:
        return f"status {_code(citation['check_status'])}"
    reason = citation.get("graded_reason")
    return f"not credited ({_code(reason)})" if reason else "status not quoted"


def _coverage_fields(coverage: Any) -> list[str]:
    if not (isinstance(coverage, Mapping) and coverage):
        return ["- the signoff report quotes no coverage for this citation"]
    return [line for name in coverage for line in _coverage_value(name, coverage[name])]


def _citation_coverage(citation: Mapping[str, Any]) -> list[str]:
    """The gaps of the report cited, or of each engine in a two-engine one:
    the citation's own ``coverage`` is then the curated engine's alone."""
    crosscheck = citation.get("drc_crosscheck")
    engines = crosscheck.get("engines") if isinstance(crosscheck, Mapping) else None
    if not (isinstance(engines, Mapping) and engines):
        return [*_coverage_fields(citation.get("coverage")), ""]
    lines = []
    for engine, side in engines.items():
        if isinstance(side, Mapping):
            lines += [f"The {engine} engine, status {_code(side.get('status'))}:", ""]
            lines += [*_coverage_fields(side.get("coverage")), ""]
        else:
            lines += [f"The {engine} engine gave no report.", ""]
    return lines


def _coverage(report: Mapping[str, Any], manifest: Mapping[str, Any]) -> list[str]:
    lines = ["## Known DRC coverage gaps", ""]
    cited = role_citations(report, manifest, ROLE_DRC_REPORT)
    if not cited:
        return lines + [
            "No DRC report is cited, so nothing is known about DRC coverage.",
            "",
        ]
    for row, citation in cited:
        source = citation["file"] or citation.get("command")
        lines += [
            f"{_row_label(row)}: {_code(source)}, {_graded_as(citation)}. "
            "Quoted from the cited report's `coverage` block:",
            "",
            *_citation_coverage(citation),
        ]
    return lines


def _no_fill_description(
    provenance: Mapping[str, Any], digests: Mapping[str, str]
) -> str:
    view: Mapping[str, Any] = next(
        (r for r in provenance.get("renders", []) if r.get("view") == "no_fill"), {}
    )
    if not (view.get("exclude_cells") or view.get("exclude_datatypes")):
        return "render: no fill selectors given"
    # Exclusions can match nothing or have no visible effect at this scale.
    if digests.get(RENDER_NO_FILL) == digests.get(RENDER_FULL):
        return "render: fill selectors applied, identical to full view"
    return "render: dummy fill removed"


def _files(provenance: Mapping[str, Any], digests: Mapping[str, str]) -> list[str]:
    roles = {
        entry.get("file"): entry.get("role")
        for entry in provenance.get("files") or []
        if isinstance(entry, Mapping)
    }
    lines = ["## Files", "", "| File | What it is | SHA-256 |", "| --- | --- | --- |"]
    for name in sorted(digests):
        role = str(roles.get(name))
        description = _ROLE_TEXT.get(role, role)
        if name == RENDER_NO_FILL:
            description = _no_fill_description(provenance, digests)
        lines.append(f"| `{name}` | {description} | `{digests[name]}` |")
    lines += [
        "",
        f"`{CHECKSUMS}` lists these digests and that of `{NOTES}`. Verify a "
        "download with `klt release check`.",
        "",
    ]
    return lines


def render_notes(
    provenance: Mapping[str, Any],
    report: Mapping[str, Any],
    manifest: Mapping[str, Any],
    digests: Mapping[str, str],
    asset_base_url: str | None = None,
) -> bytes:
    """``RELEASE_NOTES.md`` for a package.

    ``provenance`` is the package's provenance document, ``report`` its
    ``klt signoff`` report, ``manifest`` the manifest that report grades and
    ``digests`` the bare SHA-256 of every packaged file the table lists (all
    but the notes and ``SHA256SUMS``).
    ``asset_base_url`` prefixes the overview image so it renders in a GitHub
    release body; without it the link is relative to the package directory.
    """
    released = provenance.get("release_status") == STATUS_RELEASE
    base = f"{asset_base_url.rstrip('/')}/" if asset_base_url else ""
    block = provenance.get("block")
    lines = [
        f"# {block} -- {'release' if released else 'pre-release'}",
        "",
    ]
    if not released:
        lines += _notice(report, manifest)
    lines += [f"![layout overview]({base}{RENDER_OVERVIEW})", ""]
    lines += _identity(provenance)
    lines += _signoff(report)
    lines += _coverage(report, manifest)
    lines += _files(provenance, digests)
    return "\n".join(lines).encode("utf-8")
