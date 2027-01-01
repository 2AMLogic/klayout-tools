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
from .release_package import DRC_ITEM, LAYOUT_ITEM, ReleaseError, report_pdk, t1_rows
from .signoff_disclosed_evidence import lookup_evidence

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
        for member, verdict in zip(members, graded, strict=True)
        if isinstance(member, (str, Mapping)) and isinstance(verdict, Mapping)
    ]


def _key(entry: Mapping[str, Any]) -> tuple[str | None, str | None, str | None]:
    """What one citation names: a file or a command line, and the pointer
    into it. The manifest spells a command as argv, the report as text."""
    command, file = entry.get("command"), _text(entry.get("file"))
    if isinstance(command, list):
        file, command = None, shlex.join(str(part) for part in command)
    return file, None if file else _text(command), _text(entry.get("pointer"))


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
        if key in seen or not (file or command) or verdict.get("reason") in _NO_REPORT:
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


def _drc_reports(
    signoff: Mapping[str, Any], manifest: Mapping[str, Any], files: Mapping[str, Any]
) -> Iterator[Mapping[str, Any]]:
    """Read the same DRC envelopes as the grader, including both engines."""
    for row in t1_rows(signoff):
        if row.get("id") != DRC_ITEM:
            continue
        for entry in row_citations(row, manifest, "drc"):
            report = cited_document(files.get(entry["file"]), entry)
            if report is None:
                continue  # The binding check reports any missing envelope.
            yield report
            engines = report.get("reports")
            if report.get("mode") == "crosscheck" and isinstance(engines, Mapping):
                for engine in ("curated", "native"):
                    side = engines.get(engine)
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
