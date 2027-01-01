"""The packaged JSON documents ``klt release check`` reads (issue #12407):
whether each has the shape the other checks rely on, and whether they agree
on what the package holds.

* :func:`read_provenance` refuses a provenance document with a missing or
  mistyped field, so a later check never meets one;
* :func:`check_signoff` requires the signoff report to carry a T1 checklist
  that matches its own counts and the ones the provenance records, with items
  2, 3 and 4 in every partition -- at any tier, a pre-release included;
* :func:`check_disclosure` refuses a block that keeps its coverage names
  private, since the package holds the report that lists them;
* :func:`check_inventory` requires the provenance's file list, evidence list
  and netlist to be the files that are there.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from .release_check_context import Findings
from .release_citations import withholds_names
from .release_package import (
    CHECKSUMS,
    DRC_ITEM,
    LAYOUT_ITEM,
    LVS_ITEM,
    NOTES,
    PROVENANCE,
    PROVENANCE_SCHEMA,
    SIGNOFF_MANIFEST,
    SIGNOFF_REPORT,
    ReleaseError,
    bare_hex,
    is_commit,
    is_plain_name,
    load_json_bytes,
    read_bytes,
    t1_rows,
)

_OPTIONAL_TEXT = (str, type(None))

#: The provenance fields the checks read, by path, with the types each may
#: have. A parent comes before its children.
_FIELDS: tuple[tuple[str, tuple[type, ...]], ...] = (
    ("block", (str,)),
    ("release_status", (str,)),
    ("source", (dict,)),
    ("source.commit", (str,)),
    ("pdk", (dict,)),
    ("pdk.name", _OPTIONAL_TEXT),
    ("pdk.revision", _OPTIONAL_TEXT),
    ("pdk.source", _OPTIONAL_TEXT),
    ("signoff", (dict,)),
    ("layout", (dict,)),
    ("layout.top_cell", (str,)),
    ("layout.source", (dict,)),
    ("layout.source.file", (str,)),
    ("layout.source.format", (str,)),
    ("layout.source.packaged_encoding", (str,)),
    ("layout.source.content_hash", (str,)),
    ("netlist", (dict, type(None))),
    ("evidence", (list,)),
    ("files", (list,)),
)


def read_document(
    directory: str, name: str, findings: Findings
) -> dict[str, Any] | None:
    """The JSON object in packaged file ``name``; ``None`` (with a finding
    when the file is there but is not one) otherwise."""
    path = os.path.join(directory, name)
    if not os.path.isfile(path):
        return None
    try:
        document = load_json_bytes(read_bytes(path, name), name)
    except ReleaseError as exc:
        findings.add("document_invalid", str(exc), name)
        return None
    if not isinstance(document, dict):
        findings.add("document_invalid", f"{name} is not a JSON object", name)
        return None
    return document


def _lookup(document: Mapping[str, Any], path: str) -> Any:
    """The value at dotted ``path``; ``KeyError`` when a step is missing."""
    value: Any = document
    for key in path.split("."):
        if not isinstance(value, Mapping):
            raise KeyError(path)
        value = value[key]
    return value


def _wrong_fields(document: Mapping[str, Any]) -> list[str]:
    wrong: list[str] = []
    for path, types in _FIELDS:
        if any(path.startswith(f"{parent}.") for parent in wrong):
            continue
        try:
            valid = isinstance(_lookup(document, path), types)
        except KeyError:
            valid = False
        if not valid:
            wrong.append(path)
    if not {"source", "source.commit"} & set(wrong) and not is_commit(
        document["source"]["commit"]
    ):
        wrong.append("source.commit")
    for key in ("evidence", "files"):
        if key not in wrong:
            wrong += [
                f"{key}[{index}]"
                for index, entry in enumerate(document[key])
                if not isinstance(entry, dict)
                or not isinstance(entry.get("file"), str)
                or not isinstance(entry.get("role"), str)
            ]
    return wrong


def read_provenance(directory: str, findings: Findings) -> dict[str, Any] | None:
    """The provenance document, when it is one this build reads."""
    document = read_document(directory, PROVENANCE, findings)
    if document is None:
        return None
    wrong = _wrong_fields(document)
    if document.get("schema") != PROVENANCE_SCHEMA or wrong:
        findings.add(
            "provenance_invalid",
            f"{PROVENANCE} is not a {PROVENANCE_SCHEMA} document"
            + (f" (bad or missing: {', '.join(wrong)})" if wrong else ""),
            PROVENANCE,
        )
        return None
    return document


def check_disclosure(
    signoff: Mapping[str, Any] | None,
    manifest: Mapping[str, Any] | None,
    findings: Findings,
) -> None:
    """The block does not withhold what the packaged DRC reports disclose."""
    if withholds_names(manifest or {}, signoff):
        findings.add(
            "evidence_private",
            f"{SIGNOFF_MANIFEST} or {SIGNOFF_REPORT} redacts coverage names, "
            "which the packaged DRC reports would disclose",
            SIGNOFF_MANIFEST,
        )


def _reasons(row: Mapping[str, Any]) -> list[Any]:
    """Every reason a row gives: its own and each graded member's."""
    graded = row.get("citations_graded")
    members = graded if isinstance(graded, list) else []
    return [e.get("reason") for e in (row, *members) if isinstance(e, Mapping)]


def check_signoff(
    signoff: Mapping[str, Any], provenance: Mapping[str, Any], findings: Findings
) -> None:
    """The signoff report's checklist is there, adds up, and is the one the
    provenance summarises."""
    rows = t1_rows(signoff)
    counts = {
        "t1_item_count": len(rows),
        "t1_met_count": sum(row.get("status") == "met" for row in rows),
    }
    if not rows or any(signoff.get(key) != value for key, value in counts.items()):
        findings.add(
            "document_invalid",
            f"{SIGNOFF_REPORT} holds {counts['t1_item_count']} T1 rows, "
            f"{counts['t1_met_count']} of them met, but reports "
            f"{signoff.get('t1_met_count')!r} of {signoff.get('t1_item_count')!r}",
            SIGNOFF_REPORT,
        )
    for row in rows:
        if not all(isinstance(reason, _OPTIONAL_TEXT) for reason in _reasons(row)):
            findings.add(
                "document_invalid",
                f"{SIGNOFF_REPORT} gives T1 item {row.get('id')!r} a reason that "
                "is not text",
                SIGNOFF_REPORT,
            )
    summary = {key: signoff.get(key) for key in ("tier", *counts)}
    if {key: provenance["signoff"].get(key) for key in summary} != summary:
        findings.add(
            "document_invalid",
            f"{PROVENANCE} summarises a signoff report other than the packaged one",
            PROVENANCE,
        )
    mixed = signoff.get("kind") == "mixed-signal"
    for partition in ("analog", "digital") if mixed else (None,):
        present = [row.get("id") for row in rows if row.get("partition") == partition]
        for item in (LAYOUT_ITEM, DRC_ITEM, LVS_ITEM):
            if item not in present:
                suffix = f" ({partition})" if partition else ""
                findings.add(
                    "binding_unverifiable",
                    f"{SIGNOFF_REPORT} lacks T1 item {item}{suffix}",
                    SIGNOFF_REPORT,
                )


def check_inventory(
    directory: str,
    provenance: Mapping[str, Any],
    listed: Mapping[str, str],
    verified: Mapping[str, str],
    findings: Findings,
) -> None:
    """The files the provenance says the package holds are the files it
    holds. ``listed`` is ``SHA256SUMS``; a file it names and the directory
    lacks, or the reverse, is already a finding."""
    roles = {entry["file"]: entry["role"] for entry in provenance["files"]}
    present = set(os.listdir(directory))
    for name in sorted(set(roles) - present - set(listed)):
        findings.add(
            "file_missing", f"{name} is listed in {PROVENANCE} but absent", name
        )
    for name in sorted((present & set(listed)) - set(roles) - {NOTES, CHECKSUMS}):
        findings.add("inventory_mismatch", f"{PROVENANCE} does not list {name}", name)
    netlist = provenance["netlist"]
    claimed = [(entry["file"], entry["role"]) for entry in provenance["evidence"]]
    if netlist is not None:
        claimed.append((netlist.get("file"), "netlist"))
    for name, role in claimed:
        if not is_plain_name(name) or roles.get(name) != role:
            findings.add(
                "inventory_mismatch",
                f"{PROVENANCE} names {name!r} as {role}, which its file list does not",
                PROVENANCE,
            )
    if netlist is None or not is_plain_name(name := netlist.get("file")):
        return
    # Missing, unreadable and mismatched assets already have a finding.
    if name in verified and verified[name] != bare_hex(netlist.get("content_hash")):
        findings.add(
            "netlist_evidence_mismatch",
            f"{name} is not the netlist {PROVENANCE} records "
            f"({netlist.get('content_hash')})",
            name,
        )
