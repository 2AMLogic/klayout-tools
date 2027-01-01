"""The evidence bindings ``klt release check`` verifies (issue #12407).

The packaged ``klt signoff`` report drives the check. For each T1 item 3
(DRC) and item 4 (LVS) citation it names, the cited report must be in the
package, must be the report the signoff graded (same input digest, same
status), and must describe the packaged stream:

* a report that hashed the layout itself carries the stream's digest as its
  layout-role ``provenance.input.content_hash``;
* an LVS report that compared a pre-extracted netlist hashes that netlist
  instead, so the link runs through a packaged ``klt extract`` report whose
  ``netlist_sha256`` is that netlist and whose own layout digest is the
  stream;
* the packaged netlist is the reference each LVS report compared
  (``environment.reference_sha256``).

A met item 2 (Layout) must attest the packaged stream: one of the digests
``klt signoff`` itself reads from the attestation
(:func:`~.signoff_layout_stream.attested_stream_digests`) -- the single
layout digest, or an individual stream member of a set, never the aggregate.

Every link that cannot be read is ``binding_unverifiable``: an item graded
met on a command-backed citation the package cannot carry, a report with no
layout digest, an extracted-netlist compare with no extract report. A release
holds one stream and one netlist, so a report that ran on another stream
fails here even where ``klt signoff`` accepts a per-cell list.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from ._json_pointer import resolve_json_pointer
from ._provenance import INPUT_ROLE_NETLIST
from .release_package import (
    DRC_ITEM,
    LAYOUT_ITEM,
    LVS_ITEM,
    ROLE_DRC_REPORT,
    ROLE_EXTRACT_REPORT,
    SIGNOFF_REPORT,
    ReleaseError,
    bare_hex,
    cited_entries,
    file_sha256,
    is_plain_name,
    load_json_bytes,
    read_bytes,
    report_pdk,
    t1_rows,
)
from .signoff import SignoffError
from .signoff_layout_stream import attested_stream_digests, layout_input_digest


class Findings:
    """The failures a check has found, in the order it found them."""

    def __init__(self) -> None:
        self.failures: list[dict[str, Any]] = []

    def add(self, code: str, message: str, file: str | None = None) -> None:
        self.failures.append({"code": code, "message": message, "file": file})


@dataclass
class _Context:
    """What one evidence check reads: the recomputed stream digest, the
    packaged reports by the path the signoff report cites them under, the
    packaged extract reports and the packaged netlist's digest."""

    stream: str | None
    findings: Findings
    cited: dict[str, tuple[str, Any]] = field(default_factory=dict)
    extracts: list[tuple[str, Any]] = field(default_factory=list)
    netlist_hex: str | None = None


def _packaged(directory: str, entry: Any) -> tuple[str, Any] | None:
    """``(file name, JSON document)`` of one provenance evidence entry, or
    ``None`` when it names no readable JSON file of the package."""
    name = entry.get("file") if isinstance(entry, Mapping) else None
    if not is_plain_name(name):
        return None
    path = os.path.join(directory, name)
    if not os.path.isfile(path):
        return None
    try:
        return name, load_json_bytes(read_bytes(path, name), name)
    except ReleaseError:
        return None


def recorded_pdk_names(directory: str, evidence: list[Any]) -> set[str]:
    """The PDK names the packaged DRC reports record."""
    names = set()
    for entry in evidence:
        loaded = _packaged(directory, entry)
        if loaded is not None and entry.get("role") == ROLE_DRC_REPORT:
            name = report_pdk(loaded[1])["name"]
            if name is not None:
                names.add(name)
    return names


def _context(
    directory: str,
    provenance: Mapping[str, Any],
    stream: str | None,
    findings: Findings,
) -> _Context:
    context = _Context(stream, findings)
    for entry in provenance["evidence"]:
        loaded = _packaged(directory, entry)
        if loaded is None:
            continue
        if entry.get("role") == ROLE_EXTRACT_REPORT:
            context.extracts.append(loaded)
        elif isinstance(entry.get("cited_as"), str):
            context.cited[entry["cited_as"]] = loaded
    netlist = provenance.get("netlist")
    name = netlist.get("file") if isinstance(netlist, Mapping) else None
    if is_plain_name(name) and os.path.isfile(os.path.join(directory, name)):
        with contextlib.suppress(OSError):
            context.netlist_hex = file_sha256(os.path.join(directory, name))
    return context


def _envelope(entry: Mapping[str, Any], context: _Context) -> tuple[str, Any] | None:
    """``(package file, envelope)`` for one signoff citation: the packaged
    copy of the file it names, at its ``pointer`` when it carries one."""
    cited_as = entry["file"]
    loaded = context.cited.get(cited_as)
    if loaded is None:
        context.findings.add(
            "evidence_missing",
            f"the signoff report cites '{cited_as}', which is not in the package",
        )
        return None
    name, document = loaded
    pointer = entry.get("pointer")
    if isinstance(pointer, str):
        document, found = resolve_json_pointer(document, pointer)
        if not found:
            document = None
    if not isinstance(document, Mapping):
        context.findings.add(
            "binding_unverifiable", f"{name} holds no envelope at the cited place", name
        )
        return None
    return name, document


def _input_block(envelope: Mapping[str, Any]) -> Mapping[str, Any]:
    provenance = envelope.get("provenance")
    block = provenance.get("input") if isinstance(provenance, Mapping) else None
    return block if isinstance(block, Mapping) else {}


def _check_citation(
    entry: Mapping[str, Any], name: str, envelope: Mapping[str, Any], context: _Context
) -> None:
    """The packaged report is the one the signoff report graded: the digest
    and the status its citation quotes are the report's own."""
    cited = bare_hex(entry.get("content_hash"))
    actual = bare_hex(_input_block(envelope).get("content_hash"))
    if cited and actual and cited != actual:
        context.findings.add(
            "signoff_citation_mismatch",
            f"the signoff report cites '{entry['file']}' with input "
            f"sha256:{cited}, but the packaged {name} records sha256:{actual}",
            name,
        )
    quoted, status = entry.get("check_status"), envelope.get("status")
    if isinstance(quoted, str) and isinstance(status, str) and quoted != status:
        context.findings.add(
            "signoff_citation_mismatch",
            f"the signoff report graded '{entry['file']}' as {quoted!r}, but "
            f"the packaged {name} says {status!r}",
            name,
        )


def _bind_layout(
    kind: str, name: str, envelope: Mapping[str, Any], context: _Context
) -> None:
    """``envelope`` ran on the packaged stream."""
    try:
        digest = layout_input_digest(kind, envelope)
    except SignoffError:
        digest = None
    if digest is None:
        context.findings.add(
            "binding_unverifiable",
            f"{name} records no layout digest, so it cannot be tied to the "
            "packaged stream",
            name,
        )
    elif context.stream is not None and bare_hex(digest) != bare_hex(context.stream):
        context.findings.add(
            "layout_evidence_mismatch",
            f"{name} ran on {digest}, not the packaged stream {context.stream}",
            name,
        )


def _bind_extracted(name: str, envelope: Mapping[str, Any], context: _Context) -> None:
    """An LVS report that compared a pre-extracted netlist reaches the
    stream through the extract report that wrote that netlist."""
    environment = envelope.get("environment")
    environment = environment if isinstance(environment, Mapping) else {}
    netlist = bare_hex(environment.get("layout_sha256")) or bare_hex(
        _input_block(envelope).get("content_hash")
    )
    links = [
        (extract_name, document)
        for extract_name, document in context.extracts
        if isinstance(document, Mapping)
        and netlist is not None
        and bare_hex(document.get("netlist_sha256")) == netlist
    ]
    if not links:
        context.findings.add(
            "binding_unverifiable",
            f"{name} compared a pre-extracted netlist, and no packaged extract "
            "report ties that netlist to the packaged stream (pack with "
            "--extract-report)",
            name,
        )
    for extract_name, document in links:
        _bind_layout("extract", extract_name, document, context)


def _bind_reference(name: str, envelope: Mapping[str, Any], context: _Context) -> None:
    """The packaged netlist is the reference this LVS report compared."""
    environment = envelope.get("environment")
    environment = environment if isinstance(environment, Mapping) else {}
    reference = bare_hex(environment.get("reference_sha256"))
    if context.netlist_hex is None or reference is None:
        context.findings.add(
            "binding_unverifiable",
            f"{name} cannot be tied to a packaged netlist: "
            + (
                "no netlist is packaged"
                if context.netlist_hex is None
                else "it records no environment.reference_sha256"
            ),
            name,
        )
    elif reference != context.netlist_hex:
        context.findings.add(
            "netlist_evidence_mismatch",
            f"{name} compared reference sha256:{reference}, not the packaged "
            f"netlist sha256:{context.netlist_hex}",
            name,
        )


def _check_physical(row: Mapping[str, Any], kind: str, context: _Context) -> None:
    """One item 3 or item 4 row: every report it cites is packaged, is the
    report that was graded and describes the packaged stream."""
    entries = cited_entries(row.get("citation"), kind)
    if row.get("status") == "met" and not entries:
        context.findings.add(
            "binding_unverifiable",
            f"T1 item {row.get('id')} is met but cites no {kind} report file "
            "the package could carry",
        )
    for entry in entries:
        resolved = _envelope(entry, context)
        if resolved is None:
            continue
        name, envelope = resolved
        _check_citation(entry, name, envelope, context)
        if kind == "lvs":
            _bind_reference(name, envelope, context)
            if _input_block(envelope).get("role") == INPUT_ROLE_NETLIST:
                _bind_extracted(name, envelope, context)
                continue
        _bind_layout(kind, name, envelope, context)


def _check_attestation(row: Mapping[str, Any], context: _Context) -> None:
    """A met item 2 attests the packaged stream."""
    if row.get("status") != "met":
        return
    entries = cited_entries(row.get("citation"), None)[:1]
    resolved = _envelope(entries[0], context) if entries else None
    if not entries:
        context.findings.add(
            "binding_unverifiable",
            "T1 item 2 is met but cites no attestation file the package could carry",
        )
    if resolved is None:
        return
    name, envelope = resolved
    try:
        attested = attested_stream_digests(str(entries[0].get("kind")), envelope)
    except SignoffError:
        attested = frozenset()
    if not attested:
        context.findings.add(
            "binding_unverifiable",
            f"{name} attests no layout stream digest, so item 2 cannot be "
            "tied to the packaged stream",
            name,
        )
    elif context.stream is not None and context.stream not in attested:
        context.findings.add(
            "layout_evidence_mismatch",
            f"{name} attests {sorted(attested)!r}, not the packaged stream "
            f"{context.stream}",
            name,
        )


def _check_required_rows(
    signoff: Mapping[str, Any], rows: list[dict[str, Any]], findings: Findings
) -> None:
    """A tier cannot bypass a binding by omitting the row that carries it."""
    if signoff.get("tier") is None:
        return
    partitions = (
        ("analog", "digital") if signoff.get("kind") == "mixed-signal" else (None,)
    )
    for partition in partitions:
        present = [row.get("id") for row in rows if row.get("partition") == partition]
        for item in (LAYOUT_ITEM, DRC_ITEM, LVS_ITEM):
            if item not in present:
                suffix = f" ({partition})" if partition else ""
                findings.add(
                    "binding_unverifiable",
                    f"the claimed tier lacks T1 item {item}{suffix}",
                    SIGNOFF_REPORT,
                )


def check_evidence(
    directory: str,
    provenance: Mapping[str, Any],
    signoff: Mapping[str, Any],
    stream: str | None,
    findings: Findings,
) -> None:
    """Add a finding for every binding between the packaged stream, netlist
    and the evidence the packaged signoff report cites that does not hold or
    cannot be verified (see the module docstring). ``stream`` is the
    recomputed ``sha256:<hex>`` of the packaged source stream, or ``None``
    when it could not be read (already a finding)."""
    context = _context(directory, provenance, stream, findings)
    rows = t1_rows(signoff)
    _check_required_rows(signoff, rows, findings)
    for row in rows:
        item = row.get("id")
        if item == DRC_ITEM:
            _check_physical(row, "drc", context)
        elif item == LVS_ITEM:
            _check_physical(row, "lvs", context)
        elif item == LAYOUT_ITEM:
            _check_attestation(row, context)
