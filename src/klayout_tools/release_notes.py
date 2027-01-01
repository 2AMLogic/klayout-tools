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

from .release_package import (
    CHECKSUMS,
    DRC_ITEM,
    NOTES,
    RENDER_OVERVIEW,
    STATUS_RELEASE,
    t1_rows,
)

#: The words every pre-release's notice opens with.
PRERELEASE_NOTICE = "**Pre-release"

_ROLE_TEXT = {
    "layout_gds": "layout, compressed GDSII",
    "layout_oasis": "layout, OASIS",
    "netlist": "netlist the LVS reports compare against",
    "render_overview": "render: overview",
    "render_full": "render: full physical stream",
    "render_no_fill": "render: dummy fill removed",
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
        line += f"; packaged inputs not tracked at this commit: {names}"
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


def _notice(report: Mapping[str, Any]) -> list[str]:
    """The notice a pre-release opens with: T1 not met, or met by a package
    that was not built from the commit it names."""
    if report.get("tier"):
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
    rows = t1_rows(report)
    met = [row for row in rows if row.get("status") == "met"]
    unmet = [row for row in rows if row.get("status") != "met"]
    tier = report.get("tier")
    lines = [
        "## T1 signoff",
        "",
        f"Tier: {_code(tier) if tier else '**none**'} -- "
        f"{report.get('t1_met_count')} of {report.get('t1_item_count')} T1 "
        "items met.",
        "",
        "### Met",
        "",
        *([f"- {_row_label(row)}" for row in met] or ["- none"]),
        "",
        "### Not met",
        "",
        *(
            [f"- {_row_label(row)} -- `{row.get('reason')}`" for row in unmet]
            or ["- none"]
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


def _coverage(report: Mapping[str, Any]) -> list[str]:
    lines = ["## Known DRC coverage gaps", ""]
    cited = [
        row
        for row in t1_rows(report)
        if row.get("id") == DRC_ITEM and isinstance(row.get("citation"), Mapping)
    ]
    if not cited:
        return lines + [
            "No DRC report is cited, so nothing is known about DRC coverage.",
            "",
        ]
    for row in cited:
        citation = row["citation"]
        lines.append(
            f"{_row_label(row)}: {_code(citation.get('file'))}, status "
            f"{_code(citation.get('check_status'))}. Quoted from the cited "
            "report's `coverage` block:"
        )
        lines.append("")
        coverage = citation.get("coverage")
        if isinstance(coverage, Mapping) and coverage:
            for name in coverage:
                lines += _coverage_value(name, coverage[name])
        else:
            lines.append("- the signoff report quotes no coverage for this citation")
        lines.append("")
    return lines


def _files(provenance: Mapping[str, Any], digests: Mapping[str, str]) -> list[str]:
    roles = {
        entry.get("file"): entry.get("role")
        for entry in provenance.get("files") or []
        if isinstance(entry, Mapping)
    }
    lines = ["## Files", "", "| File | What it is | SHA-256 |", "| --- | --- | --- |"]
    for name in sorted(digests):
        role = str(roles.get(name))
        lines.append(f"| `{name}` | {_ROLE_TEXT.get(role, role)} | `{digests[name]}` |")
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
    digests: Mapping[str, str],
    asset_base_url: str | None = None,
) -> bytes:
    """``RELEASE_NOTES.md`` for a package.

    ``provenance`` is the package's provenance document, ``report`` its
    ``klt signoff`` report and ``digests`` the bare SHA-256 of every packaged
    file the table lists (all but the notes and ``SHA256SUMS``).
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
        lines += _notice(report)
    lines += [f"![layout overview]({base}{RENDER_OVERVIEW})", ""]
    lines += _identity(provenance)
    lines += _signoff(report)
    lines += _coverage(report)
    lines += _files(provenance, digests)
    return "\n".join(lines).encode("utf-8")
