"""Which reports a ``klt signoff --manifest`` row rests on (issue #12407).

``klt release pack`` packages them, ``klt release check`` binds them to the
packaged stream and the notes quote their coverage. All three ask
:func:`row_citations`, so none can skip a report another one reads.

The grader names a row's evidence in several places:

* ``citation`` -- a met row's only report, or the *first* of a list;
* ``citations`` -- every report of a met list;
* ``detail.cited_evidence`` -- the report behind a failed check, beside a
  null ``citation``;
* ``citations_graded`` -- every member of a list with its own verdict, by
  label only.

Some failures (a stale pin, a list whose other members passed) name no report
in full. The manifest entry the row was graded from does, so what the report
leaves out is read from there.
"""

from __future__ import annotations

import shlex
from collections.abc import Iterator, Mapping
from typing import Any

from ._json_pointer import resolve_json_pointer
from .release_package import (
    DRC_ITEM,
    LAYOUT_ITEM,
    LVS_ITEM,
    POWER_ITEM,
    ROLE_DRC_REPORT,
    ROLE_LAYOUT_ATTESTATION,
    ROLE_LVS_REPORT,
    STATUS_PRERELEASE,
    ReleaseError,
    release_status,
    report_pdk,
    t1_rows,
)
from .signoff_coverage_disclosure import drc_coverage_disclosure, item3_coverage_verdict
from .signoff_coverage_ratchet import COVERAGE_FIELDS, read_coverage_ratchet
from .signoff_deck_drift import deck_drift_disclosure
from .signoff_disclosed_evidence import lookup_evidence
from .signoff_drc_crosscheck import crosscheck_disclosure
from .signoff_runset import reproducible_rendering

#: ``T1 item: (envelope kind to keep or None for any, packaged role)`` for
#: the items whose whole evidence is one kind of report.
_SINGLE_KIND = {
    LAYOUT_ITEM: (None, ROLE_LAYOUT_ATTESTATION),
    DRC_ITEM: ("drc", ROLE_DRC_REPORT),
    LVS_ITEM: ("lvs", ROLE_LVS_REPORT),
}

#: The packaged role of each kind item 11 cites beside kinds that stay out.
_PART_ROLES = {"drc": ROLE_DRC_REPORT, "lvs": ROLE_LVS_REPORT}

#: The items :func:`shipped_citations` reads, in packaging order, with the
#: role a met row cannot do without.
REQUIRED_ROLES = {
    **{item: role for item, (_kind, role) in _SINGLE_KIND.items()},
    POWER_ITEM: ROLE_LVS_REPORT,
}

#: Verdicts reached without reading a report of the item's own kind: there is
#: no DRC, LVS or attestation result behind them to package or to bind.
_NO_REPORT = frozenset(
    {
        "command_failed",
        "command_timeout",
        "evidence_not_klt_native",
        "invalid_evidence",
        "invalid_pointer",
        "no_evidence",
        "ungradeable_by_build",
        "unreadable_evidence",
        "unrecognized_envelope",
        "wrong_kind",
    }
)


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _nested(citation: Any) -> Iterator[Mapping[str, Any]]:
    """``citation`` and every entry of its ``parts`` and ``members`` lists,
    in order, that names a file or a command."""
    stack = [citation]
    while stack:
        entry = stack.pop(0)
        if not isinstance(entry, Mapping):
            continue
        if _text(entry.get("file")) or _text(entry.get("command")):
            yield entry
        for key in ("parts", "members"):
            nested = entry.get(key)
            if isinstance(nested, list):
                stack.extend(nested)


def _quoted(row: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The citations the report itself carries for ``row``."""
    listed = row.get("citations")
    citations = listed if isinstance(listed, list) and listed else []
    detail = row.get("detail")
    failed = detail.get("cited_evidence") if isinstance(detail, Mapping) else None
    return [
        entry
        for citation in (*citations, row.get("citation"), failed)
        for entry in _nested(citation)
    ]


def _declared(
    row: Mapping[str, Any], manifest: Mapping[str, Any]
) -> list[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    """``(manifest entry, its verdict)`` for each member the manifest gives
    ``row``. The verdict is the member's own ``citations_graded`` record,
    else the row."""
    evidence, item = manifest.get("evidence"), row.get("id")
    if not isinstance(evidence, dict) or not isinstance(item, int):
        return []
    partition = _text(row.get("partition")) or _text(manifest.get("kind"))
    raw = lookup_evidence(evidence, item, partition)
    members = raw if isinstance(raw, list) else [raw]
    graded = row.get("citations_graded")
    if not isinstance(graded, list) or len(graded) != len(members):
        graded = [row] * len(members)
    return [
        ({"file": member} if isinstance(member, str) else member, verdict)
        for part, verdict in zip(members, graded, strict=True)
        for member in (
            part if item == POWER_ITEM and isinstance(part, list) else [part]
        )
        if isinstance(member, (str, Mapping)) and isinstance(verdict, Mapping)
    ]


def _key(entry: Mapping[str, Any]) -> tuple[str | None, str | None, str | None]:
    """What one citation names: a file or a command line, and the pointer
    into it. The manifest spells a command as argv, the report as text."""
    command, file = entry.get("command"), _text(entry.get("file"))
    if isinstance(command, list):
        file, command = None, shlex.join(str(part) for part in command)
    return file, None if file else _text(command), _text(entry.get("pointer"))


def unmatched_pins(
    row: Mapping[str, Any], manifest: Mapping[str, Any]
) -> Iterator[str]:
    """Check every manifest pin before deduplication. A stale pin is a
    legitimate reason for an unmet item, never for a met one."""
    if row.get("status") != "met":
        return
    quoted = _quoted(row)
    for member, _ in _declared(row, manifest):
        pin = member.get("content_hash")
        if pin is None:
            continue
        key = _key(member)
        matches = [entry for entry in quoted if _key(entry) == key]
        if not matches or any(entry.get("content_hash") != pin for entry in matches):
            yield key[0] or key[1] or "unnamed evidence"


def _coverage_matches(
    row: Mapping[str, Any],
    manifest: Mapping[str, Any],
    entry: Mapping[str, Any],
    envelope: Mapping[str, Any],
) -> bool:
    """Reproduce the grader's disclosure, including the optional five-field
    ratchet and any required declaration on a met item 3."""
    ratchet = read_coverage_ratchet(dict(manifest))
    item3 = row["id"] == DRC_ITEM
    met = row.get("status") == "met"
    widened = item3 and (met or row.get("reason") == "coverage_undisclosed")
    fields = ratchet.fields if widened else COVERAGE_FIELDS
    coverage = drc_coverage_disclosure("drc", envelope, fields)
    if entry.get("coverage") != coverage:
        return False
    if item3 and met and ratchet.on:
        for spec, _ in _declared(row, manifest):
            if _key(spec) == _key(entry):
                verdict = item3_coverage_verdict(
                    DRC_ITEM,
                    ratchet,
                    dict(spec),
                    ("met", None, dict(entry), {}),
                    envelope,
                )
                if verdict[0] != "met":
                    return False
    return True


def disclosure_mismatches(
    row: Mapping[str, Any],
    manifest: Mapping[str, Any],
    entry: Mapping[str, Any],
    envelope: Mapping[str, Any],
) -> list[str]:
    """Compare what signoff actually quotes, without consulting local decks
    or running commands from a downloaded manifest."""
    kind = entry.get("kind")
    if kind not in ("drc", "lvs") or (
        "graded_reason" in entry and row.get("status") != "met"
    ):
        return []  # The manifest fallback carries no disclosures.
    with reproducible_rendering():
        expected = deck_drift_disclosure(kind, dict(envelope))
    if kind == "drc":
        expected["drc_crosscheck"] = (crosscheck_disclosure(envelope) or {}).get(
            "drc_crosscheck"
        )
    mismatches = [key for key, value in expected.items() if entry.get(key) != value]
    if kind == "drc" and not withholds_names(manifest, entry):
        if not _coverage_matches(row, manifest, entry, envelope):
            mismatches.append("coverage")
    return mismatches


def row_citations(
    row: Mapping[str, Any], manifest: Mapping[str, Any], kind: str | None
) -> list[dict[str, Any]]:
    """Every citation of ``kind`` that ``row`` rests on, once each, in order.

    ``file`` is ``None`` for a command-backed citation. One the report only
    labels carries ``graded_reason`` and no ``check_status`` or ``coverage``.
    With ``kind`` ``None`` every kind counts. Item 2 rests on an attestation
    only when it is met: an unmet one claims nothing about the stream."""
    if row.get("id") == LAYOUT_ITEM and row.get("status") != "met":
        return []
    seen = set()
    found: list[dict[str, Any]] = []
    for entry in _quoted(row):
        key = _key(entry)
        if key not in seen and kind in (None, entry.get("kind")):
            found.append({**entry, "file": key[0]})
        seen.add(key)
    for member, verdict in _declared(row, manifest):
        key = file, command, pointer = _key(member)
        unread = _text(verdict.get("reason")) in _NO_REPORT
        if key in seen or not (file or command) or unread:
            continue
        seen.add(key)
        found.append(
            {
                "file": file,
                "command": command,
                "pointer": pointer,
                "kind": kind,
                "content_hash": (
                    None if verdict is row else verdict.get("content_hash")
                ),
                "graded_reason": verdict.get("reason"),
            }
        )
    return found


def cited_document(document: Any, entry: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """The report at a citation's JSON pointer, or the whole document."""
    pointer = entry.get("pointer")
    if isinstance(pointer, str):
        document, _ = resolve_json_pointer(document, pointer)
    return document if isinstance(document, Mapping) else None


def shipped_citations(
    row: Mapping[str, Any], manifest: Mapping[str, Any]
) -> list[tuple[str, dict[str, Any]]]:
    """``(packaged role, citation)`` for the evidence of ``row`` a package
    carries and binds: everything items 2, 3 and 4 rest on, and the DRC and
    LVS parts of item 11's compound citations."""
    item = row.get("id")
    if item == POWER_ITEM:
        return [
            (_PART_ROLES[kind], citation)
            for citation in row_citations(row, manifest, None)
            if (kind := _text(citation.get("kind"))) in _PART_ROLES
        ]
    if not isinstance(item, int) or item not in _SINGLE_KIND:
        return []
    kind, role = _SINGLE_KIND[item]
    return [(role, citation) for citation in row_citations(row, manifest, kind)]


def role_citations(
    signoff: Mapping[str, Any], manifest: Mapping[str, Any], role: str
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """``(row, citation)`` for each distinct report packaged as ``role``,
    under the first row that cites it."""
    found: dict[Any, tuple[dict[str, Any], dict[str, Any]]] = {}
    for row in t1_rows(signoff):
        for cited_role, citation in shipped_citations(row, manifest):
            if cited_role == role:
                found.setdefault(_key(citation), (row, citation))
    return list(found.values())


def command_items(signoff: Any, manifest: Mapping[str, Any]) -> list[int]:
    """The T1 items resting on a command's output. Nothing says which files
    the command read, so nothing ties its result to the named commit."""
    return sorted(
        {
            row["id"]
            for row in t1_rows(signoff)
            if isinstance(row.get("id"), int)
            and any(
                citation["file"] is None
                for citation in row_citations(row, manifest, None)
            )
        }
    )


def supported_status(signoff: Any, source: Any, manifest: Mapping[str, Any]) -> str:
    """:func:`~.release_package.release_status`, limited to a pre-release
    when a T1 row rests on a command."""
    if command_items(signoff, manifest):
        return STATUS_PRERELEASE
    return release_status(signoff, source)


def _has_redaction(value: Any) -> bool:
    if isinstance(value, Mapping):
        return value.get("redacted") is True or any(map(_has_redaction, value.values()))
    return isinstance(value, list) and any(map(_has_redaction, value))


def withholds_names(
    manifest: Mapping[str, Any], signoff: Mapping[str, Any] | None = None
) -> bool:
    """Whether the block keeps its coverage names private, by signoff's own
    reading of ``redact_coverage_names`` (a malformed value counts) or by a
    redacted entry in the report. The cited DRC report holds those names, so
    there is no package of such a block that could be shared."""
    return read_coverage_ratchet(dict(manifest)).redact or _has_redaction(signoff)


def drc_engines(report: Mapping[str, Any]) -> dict[str, Any]:
    """The report of each engine that ran in a two-engine DRC report, by
    engine name; empty for a single-engine report."""
    engines = report.get("reports")
    if report.get("mode") != "crosscheck" or not isinstance(engines, Mapping):
        return {}
    return {
        engine: engines[engine]
        for engine in ("curated", "native")
        if engines.get(engine) is not None
    }


def _drc_reports(
    signoff: Mapping[str, Any], manifest: Mapping[str, Any], files: Mapping[str, Any]
) -> Iterator[Mapping[str, Any]]:
    """Read the same DRC envelopes as the grader, including both engines."""
    for _row, entry in role_citations(signoff, manifest, ROLE_DRC_REPORT):
        report = cited_document(files.get(entry["file"]), entry)
        if report is None:
            continue  # The binding check reports any missing envelope.
        yield report
        for side in drc_engines(report).values():
            if isinstance(side, Mapping):
                yield side


def pdk_identity(
    signoff: Mapping[str, Any],
    manifest: Mapping[str, Any],
    files: Mapping[str, Any],
    *,
    name: str | None = None,
    revision: str | None = None,
) -> dict[str, str | None]:
    """Unify the PDK fields from all cited DRC reports and any declaration.
    A declaration can supply missing fields but cannot change a recorded one."""
    identity = {"name": name, "revision": revision}
    declared = name is not None or revision is not None
    for report in _drc_reports(signoff, manifest, files):
        for field, value in report_pdk(report).items():
            if value is None:
                continue
            if identity[field] not in (None, value):
                raise ReleaseError(
                    f"PDK {field} {identity[field]!r} conflicts with the "
                    f"cited DRC report's {value!r}"
                )
            identity[field] = value
    source = (
        "declared" if declared else "drc_report" if any(identity.values()) else None
    )
    return {**identity, "source": source}
