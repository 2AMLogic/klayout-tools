"""The evidence bindings ``klt release check`` verifies (issue #12407).

The packaged ``klt signoff`` report drives the check. For each DRC and LVS
report it cites for T1 items 3, 4 and 11, the cited report must be in the
package, must be the report the signoff graded (same input digest, same
status), and must describe the packaged stream. That holds for every member
of a list and for the report behind a failed check
(:func:`~.release_citations.row_citations`), on a pre-release too:

* a report that hashed the layout itself carries the stream's digest as its
  layout-role ``provenance.input.content_hash``, as does each engine's report
  in a two-engine DRC run;
* an LVS report that compared a pre-extracted netlist hashes that netlist
  instead, so the link runs through a packaged ``klt extract`` report whose
  ``netlist_sha256`` is the netlist the signoff graded and whose own layout
  digest is the stream;
* the packaged netlist is the reference each LVS report compared
  (``environment.reference_sha256``), and is all of it: a netlist that pulls
  in other files is not represented by the one file a package holds. It is
  also the reference the signoff report graded, and an LVS report behind a met
  item passes signoff's own rule.

A met item 2 (Layout) must attest the packaged stream: one of the digests
``klt signoff`` itself reads from the attestation
(:func:`~.signoff_layout_stream.attested_stream_digests`) -- the single
layout digest, or an individual stream member of a set, never the aggregate
-- and its verdict must be the one the signoff quotes.

Every link that cannot be read is ``binding_unverifiable``: an item graded
on a command-backed citation the package cannot carry, a report with no
layout digest, an extracted-netlist compare with no extract report, a
reference with includes. A release
holds one stream and one netlist, so a report that ran on another stream
fails here even where ``klt signoff`` accepts a per-cell list.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any, cast

from ._provenance import INPUT_ROLE_NETLIST
from .release_check_context import Context, Findings, read_context
from .release_citations import (
    REQUIRED_ROLES,
    cited_document,
    disclosure_mismatches,
    drc_engines,
    pdk_identity,
    shipped_citations,
    unmatched_pins,
)
from .release_package import (
    LAYOUT_ITEM,
    PROVENANCE,
    ROLE_DRC_REPORT,
    ROLE_LAYOUT_ATTESTATION,
    ROLE_LVS_REPORT,
    SIGNOFF_MANIFEST,
    ReleaseError,
    bare_hex,
    file_sha256,
    t1_rows,
)
from .signoff import SignoffError, _check_passed
from .signoff_drc_crosscheck import crosscheck_project
from .signoff_evidence_pin import common_input_hash
from .signoff_layout_stream import attested_stream_digests, layout_input_digest

_ROLE_TEXT = {
    ROLE_LAYOUT_ATTESTATION: "attestation",
    ROLE_DRC_REPORT: "drc report",
    ROLE_LVS_REPORT: "lvs report",
}


def _check_pdk(
    pdk: Mapping[str, Any], signoff: Mapping[str, Any], context: Context
) -> None:
    """Reconstruct the identity from the packaged reports before accepting it."""
    files = {
        path: doc
        for (role, path), (_, doc) in context.cited.items()
        if role == ROLE_DRC_REPORT
    }
    declared = pdk if pdk["source"] == "declared" else {}
    try:
        expected = pdk_identity(
            signoff,
            context.manifest,
            files,
            name=declared.get("name"),
            revision=declared.get("revision"),
        )
    except ReleaseError as exc:
        context.findings.add("pdk_mismatch", str(exc), PROVENANCE)
        return
    for key, value in expected.items():
        if pdk[key] != value:
            context.findings.add(
                "pdk_mismatch",
                f"{PROVENANCE} records PDK {key} {pdk[key]!r}, "
                f"but the cited DRC reports support {value!r}",
                PROVENANCE,
            )


def _envelope(
    entry: Mapping[str, Any], role: str, context: Context
) -> tuple[str, Mapping[str, Any]] | None:
    """``(package file, envelope)`` for one signoff citation: the packaged
    copy of the file it names, at its ``pointer`` when it carries one, read
    the way the grader reads it (a two-engine DRC report as one verdict)."""
    cited_as = entry["file"]
    context.used.add((role, cited_as))
    loaded = context.cited.get((role, cited_as))
    if loaded is None:
        context.findings.add(
            "evidence_missing",
            f"the signoff report cites '{cited_as}', which is not in the package",
        )
        return None
    name, raw = loaded
    document = cited_document(raw, entry)
    if document is None:
        context.findings.add(
            "binding_unverifiable", f"{name} holds no envelope at the cited place", name
        )
        return None
    return name, crosscheck_project(document) or document


def _block(envelope: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    block = envelope.get(key)
    return block if isinstance(block, Mapping) else {}


def _input_block(envelope: Mapping[str, Any]) -> Mapping[str, Any]:
    return _block(_block(envelope, "provenance"), "input")


def _check_graded(
    entry: Mapping[str, Any], name: str, envelope: Mapping[str, Any], context: Context
) -> bool:
    """The packaged report is the one the signoff report graded: the digest
    and the status its citation quotes are the report's own. ``False`` when
    the quoted digest is missing from the report, which then ties to nothing."""
    if "check_status" in entry and entry["check_status"] != envelope.get("status"):
        context.findings.add(
            "signoff_citation_mismatch",
            f"the signoff report graded '{entry['file']}' as "
            f"{entry['check_status']!r}, but the packaged {name} says "
            f"{envelope.get('status')!r}",
            name,
        )
    cited = entry.get("content_hash")
    if cited is None:
        return True
    actual: str | None
    if entry.get("content_hash_basis") == "evidence_file":
        actual = file_sha256(os.path.join(context.directory, name))
    else:
        actual = bare_hex(common_input_hash(_input_block(envelope).get("content_hash")))
    if actual is None:
        context.findings.add(
            "binding_unverifiable",
            f"the signoff report cites '{entry['file']}' with input {cited}, but "
            f"the packaged {name} records no input digest",
            name,
        )
        return False
    if bare_hex(cited) != actual:
        context.findings.add(
            "signoff_citation_mismatch",
            f"the signoff report cites '{entry['file']}' with input "
            f"{cited}, but the packaged {name} records sha256:{actual}",
            name,
        )
    return True


def _reports(
    row: Mapping[str, Any], context: Context
) -> list[tuple[str, dict[str, Any], str, Mapping[str, Any]]]:
    """``(role, citation, package file, envelope)`` for every report ``row``
    rests on that is packaged and ties to what was graded; a finding for each
    of the others, and for a met row that names none of the kind it needs."""
    item, met = row["id"], row.get("status") == "met"
    cited, required = shipped_citations(row, context.manifest), REQUIRED_ROLES[item]
    if met and all(role != required for role, _entry in cited):
        cited.append((required, {"file": None}))
    found = []
    for role, entry in cited:
        if entry["file"] is None:
            context.findings.add(
                "binding_unverifiable",
                f"T1 item {item} is {row.get('status')} but cites no "
                f"{_ROLE_TEXT[role]} file the package could carry",
            )
            continue
        resolved = _envelope(entry, role, context)
        if resolved is not None and _check_graded(entry, *resolved, context):
            found.append((role, entry, *resolved))
    return found


def _bind_layout(
    kind: str,
    name: str,
    envelope: Mapping[str, Any],
    context: Context,
    engine: str | None = None,
) -> None:
    """``envelope`` -- one ``engine``'s, when the file holds two -- ran on the
    packaged stream."""
    label = name if engine is None else f"{name} ({engine} engine)"
    try:
        digest = layout_input_digest(kind, envelope)
    except SignoffError:
        digest = None
    if digest is None:
        context.findings.add(
            "binding_unverifiable",
            f"{label} records no layout digest, so it cannot be tied to the "
            "packaged stream",
            name,
        )
    elif context.stream is not None and bare_hex(digest) != bare_hex(context.stream):
        context.findings.add(
            "layout_evidence_mismatch",
            f"{label} ran on {digest}, not the packaged stream {context.stream}",
            name,
        )


def _bind_extracted(name: str, envelope: Mapping[str, Any], context: Context) -> None:
    """An LVS report that compared a pre-extracted netlist reaches the
    stream through the extract report that wrote that netlist.
    :func:`check_evidence` binds every packaged extract report to the stream."""
    netlist = bare_hex(_input_block(envelope).get("content_hash"))
    if netlist is None or not any(
        bare_hex(document.get("netlist_sha256")) == netlist
        for _name, document in context.extracts
        if isinstance(document, Mapping)
    ):
        context.findings.add(
            "binding_unverifiable",
            f"{name} compared a pre-extracted netlist, and no packaged extract "
            "report ties that netlist to the packaged stream (pack with "
            "--extract-report)",
            name,
        )


def _bind_reference(name: str, envelope: Mapping[str, Any], context: Context) -> None:
    """The packaged netlist is the reference this LVS report compared."""
    reference = bare_hex(_block(envelope, "environment").get("reference_sha256"))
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


def _unpackaged(environment: Mapping[str, Any], side: str) -> str | None:
    """Why the top-level file of an LVS report's ``side`` netlist is not all
    the compare read, or ``None`` when the report records nothing more.
    ``klt lvs`` lists every file it followed in ``<side>_netlist_closure``,
    the top-level one first, and a reference's Verilog sources beside it."""
    if environment.get(f"{side}_netlist_closure_error") is not None:
        return "the report could not record which files it includes"
    closure = environment.get(f"{side}_netlist_closure")
    others: list[Any] = []
    if closure is not None:
        top = closure[0] if isinstance(closure, list) and closure else None
        digest = bare_hex(top.get("sha256")) if isinstance(top, Mapping) else None
        if digest is None or digest != bare_hex(environment.get(f"{side}_sha256")):
            return "the report's include closure does not start at that netlist"
        others += closure[1:]
    if side == "reference" and environment.get("reference_verilog"):
        others.append({"path": "reference_verilog sources"})
    if not others:
        return None
    names = [
        str(entry.get("path") or entry.get("target"))
        if isinstance(entry, Mapping)
        else str(entry)
        for entry in others
    ]
    return f"the compare also read {', '.join(names)}"


def _check_single_file(
    name: str, envelope: Mapping[str, Any], side: str, context: Context
) -> None:
    """One file is the whole ``side`` netlist. Its digest covers only the
    top-level file, so with includes neither the packaged reference nor an
    extract report says what was compared."""
    reason = _unpackaged(_block(envelope, "environment"), side)
    if reason is None and side == "reference" and context.netlist_includes:
        reason = "the packaged netlist includes another file"
    if reason is not None:
        context.findings.add(
            "binding_unverifiable",
            f"{name}: one file does not hold the whole {side} netlist: {reason}. "
            "Run klt lvs on a netlist with its includes expanded",
            name,
        )


def _check_drc(
    entry: Mapping[str, Any], name: str, envelope: Mapping[str, Any], context: Context
) -> None:
    """The grader reads a two-engine report as its curated side, so the sides
    are taken from the file: each one has to have run on this stream."""
    raw = cited_document(context.cited[ROLE_DRC_REPORT, entry["file"]][1], entry)
    engines = drc_engines(raw or {})
    if not engines:
        _bind_layout("drc", name, envelope, context)
    for engine, side in engines.items():
        report = side if isinstance(side, Mapping) else {}
        _bind_layout("drc", name, report, context, engine)


def _lvs_passes(envelope: Mapping[str, Any]) -> bool:
    """Signoff's own pass rule for an LVS report. The grader validated the
    report's shape first; an edited one that no longer has it does not pass."""
    try:
        return _check_passed("lvs", cast(Any, envelope))
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


def _check_lvs_grade(
    row: Mapping[str, Any],
    entry: Mapping[str, Any],
    name: str,
    envelope: Mapping[str, Any],
    context: Context,
) -> None:
    """The report supports the grade beyond its status: it passes when the
    row is met, and it compared the reference the signoff report quotes."""
    if row.get("status") == "met" and not _lvs_passes(envelope):
        context.findings.add(
            "signoff_citation_mismatch",
            f"T1 item {row['id']} is met, but the packaged {name} does not pass "
            "klt signoff's LVS rule",
            name,
        )
    drift = _block(entry, "reference_drift")
    graded = bare_hex(drift.get("cited_reference_sha256"))
    compared = bare_hex(_block(envelope, "environment").get("reference_sha256"))
    if None not in (graded, compared) and graded != compared:
        context.findings.add(
            "signoff_citation_mismatch",
            f"the signoff report graded '{entry['file']}' against reference "
            f"sha256:{graded}, but the packaged {name} compared sha256:{compared}",
            name,
        )


def _check_lvs(name: str, envelope: Mapping[str, Any], context: Context) -> None:
    block = _input_block(envelope)
    recorded = block.get("content_hash")
    compared = _block(envelope, "environment").get("layout_sha256")
    # klt lvs hashes one file into both fields.
    if None not in (recorded, compared) and bare_hex(recorded) != bare_hex(compared):
        context.findings.add(
            "signoff_citation_mismatch",
            f"{name} records two layout inputs: environment.layout_sha256 is "
            f"{compared}, provenance.input.content_hash is {recorded}",
            name,
        )
    _bind_reference(name, envelope, context)
    _check_single_file(name, envelope, "reference", context)
    if block.get("role") == INPUT_ROLE_NETLIST:
        _check_single_file(name, envelope, "layout", context)
        _bind_extracted(name, envelope, context)
    else:
        _bind_layout("lvs", name, envelope, context)


def _check_reports(row: Mapping[str, Any], context: Context) -> None:
    for role, entry, name, envelope in _reports(row, context):
        if role == ROLE_DRC_REPORT:
            _check_drc(entry, name, envelope, context)
        else:
            _check_lvs_grade(row, entry, name, envelope, context)
            _check_lvs(name, envelope, context)
        for field in disclosure_mismatches(row, context.manifest, entry, envelope):
            context.findings.add(
                "signoff_citation_mismatch",
                f"T1 item {row['id']} quotes {field} inconsistent with {name}",
                name,
            )


def _check_attestation(row: Mapping[str, Any], context: Context) -> None:
    """A met item 2 attests the packaged stream. Its members may each attest
    other streams too, as a set does: one of them has to be this one."""
    attested: set[str] = set()
    names = []
    for _role, entry, name, envelope in _reports(row, context):
        try:
            digests = attested_stream_digests(str(entry.get("kind")), envelope)
        except SignoffError:
            digests = frozenset()
        if not digests:
            context.findings.add(
                "binding_unverifiable",
                f"{name} attests no layout stream digest, so item 2 cannot be "
                "tied to the packaged stream",
                name,
            )
        names.append(name)
        attested |= digests
    if attested and context.stream is not None and context.stream not in attested:
        context.findings.add(
            "layout_evidence_mismatch",
            f"{', '.join(names)} attests {sorted(attested)!r}, not the packaged "
            f"stream {context.stream}",
            names[0],
        )


def check_evidence(
    directory: str,
    provenance: Mapping[str, Any],
    signoff: Mapping[str, Any],
    manifest: Mapping[str, Any],
    stream: str | None,
    findings: Findings,
) -> None:
    """Add a finding for every binding between the packaged stream, netlist
    and the evidence the packaged signoff report cites that does not hold or
    cannot be verified (see the module docstring). ``manifest`` is the
    packaged signoff manifest. ``stream`` is the recomputed ``sha256:<hex>``
    of the packaged source stream, or ``None`` when it could not be read
    (already a finding)."""
    context = read_context(directory, provenance, manifest, stream, findings)
    _check_pdk(provenance["pdk"], signoff, context)
    for row in t1_rows(signoff):
        item = row.get("id")
        if item == LAYOUT_ITEM:
            _check_attestation(row, context)
        elif isinstance(item, int) and item in REQUIRED_ROLES:
            _check_reports(row, context)
        for label in unmatched_pins(row, manifest):
            findings.add(
                "signoff_citation_mismatch",
                f"T1 item {item} is met but its manifest content_hash for "
                f"'{label}' does not match the graded citation",
                SIGNOFF_MANIFEST,
            )
    for name, document in context.extracts:
        envelope = document if isinstance(document, Mapping) else {}
        _bind_layout("extract", name, envelope, context)
    for role, cited_as in sorted(set(context.cited) - context.used):
        name = context.cited[role, cited_as][0]
        findings.add(
            "inventory_mismatch",
            f"{PROVENANCE} packages {name} as the {role} cited as '{cited_as}', "
            "which the signoff report does not cite",
            name,
        )
