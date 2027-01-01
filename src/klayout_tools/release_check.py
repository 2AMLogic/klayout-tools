"""Check a block's release package (``klt release check``, issue #12407).

:func:`check_package` reads a directory ``klt release pack`` wrote -- or the
downloaded assets of a published release -- and reports every way it fails to
be one consistent package. Nothing in the provenance document is taken on
trust where the files can answer instead:

* every file ``SHA256SUMS`` lists is present and hashes to its entry, every
  required file is listed, and no file sits beside them unlisted;
* the packaged source stream hashes -- decompressed first when it was
  packaged gzip-compressed -- to the digest the provenance records, and the
  converted stream holds the same geometry under the same top cell;
* the signoff report's cited DRC and LVS reports are in the package and are
  the reports it graded (:mod:`.release_check_evidence`), each bound to that
  stream, and the packaged netlist is the reference the LVS reports compared;
* the block and PDK are the ones the caller expects, when it names them;
* the release status is the one the packaged signoff report supports.

A binding that cannot be verified is a failure, never a pass.

Pure library. The report's ``status`` is ``"pass"`` or ``"fail"``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from ._jsongz import READ_ERRORS
from .layout_diff import LayoutDiffError
from .layout_diff_flat import flattened_report
from .release_check_evidence import Findings, check_evidence, recorded_pdk_names
from .release_package import (
    CHECKSUMS,
    ENCODING_GZIP,
    LAYOUT_GDS,
    LAYOUT_OASIS,
    PROVENANCE,
    PROVENANCE_SCHEMA,
    REQUIRED_FILES,
    SIGNOFF_MANIFEST,
    SIGNOFF_REPORT,
    ReleaseError,
    file_sha256,
    is_commit,
    load_json_bytes,
    parse_checksums,
    read_bytes,
    release_status,
    signoff_passed,
)


def _listed_digests(directory: str, findings: Findings) -> dict[str, str]:
    """``SHA256SUMS`` as ``{name: hex}``; ``{}`` with a finding when it is
    missing or malformed."""
    path = os.path.join(directory, CHECKSUMS)
    if not os.path.isfile(path):
        findings.add("file_missing", f"{CHECKSUMS} is missing", CHECKSUMS)
        return {}
    try:
        return parse_checksums(read_bytes(path, CHECKSUMS))
    except ReleaseError as exc:
        findings.add("checksums_invalid", str(exc), CHECKSUMS)
        return {}


def _digest(path: str) -> str | None:
    """The file's SHA-256, or ``None`` when it cannot be read."""
    try:
        return file_sha256(path)
    except OSError:
        return None


def _check_files(directory: str, findings: Findings) -> int:
    """Compare the directory with ``SHA256SUMS`` both ways and against the
    required file set; return how many listed files hashed to their entry."""
    listed = _listed_digests(directory, findings)
    verified = 0
    for name in sorted(listed):
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            findings.add(
                "file_missing", f"{name} is listed in {CHECKSUMS} but absent", name
            )
        elif _digest(path) != listed[name]:
            findings.add(
                "hash_mismatch", f"{name} does not hash to its {CHECKSUMS} entry", name
            )
        else:
            verified += 1
    present = sorted(os.listdir(directory))
    for name in present:
        if name != CHECKSUMS and name not in listed:
            findings.add(
                "checksum_entry_missing", f"{name} has no entry in {CHECKSUMS}", name
            )
    for name in REQUIRED_FILES:
        if name not in present and name not in listed:
            findings.add("file_missing", f"required file {name} is missing", name)
    return verified


def _document(directory: str, name: str, findings: Findings) -> dict[str, Any] | None:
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


def _provenance(directory: str, findings: Findings) -> dict[str, Any] | None:
    """The provenance document, when it is one this build reads."""
    document = _document(directory, PROVENANCE, findings)
    if document is None:
        return None
    shape = {"layout": dict, "source": dict, "pdk": dict, "evidence": list}
    wrong = [
        key for key, kind in shape.items() if not isinstance(document.get(key), kind)
    ]
    if "source" not in wrong and not is_commit(document["source"].get("commit")):
        wrong.append("source.commit")
    if document.get("schema") != PROVENANCE_SCHEMA or wrong:
        findings.add(
            "provenance_invalid",
            f"{PROVENANCE} is not a {PROVENANCE_SCHEMA} document"
            + (f" (bad or missing: {', '.join(wrong)})" if wrong else ""),
            PROVENANCE,
        )
        return None
    return document


def _check_identity(
    provenance: Mapping[str, Any],
    documents: Mapping[str, Mapping[str, Any] | None],
    expect_block: str | None,
    expect_pdk: str | None,
    findings: Findings,
) -> None:
    """The block named by the provenance, the signoff report and the manifest
    is one block, and it and the PDK are the ones asked for."""
    block = provenance.get("block")
    for name, document in documents.items():
        if document is not None and document.get("block") != block:
            findings.add(
                "block_mismatch",
                f"{name} names block {document.get('block')!r}, "
                f"{PROVENANCE} names {block!r}",
                name,
            )
    if expect_block is not None and block != expect_block:
        findings.add(
            "block_mismatch",
            f"the package is block {block!r}, not the expected {expect_block!r}",
            PROVENANCE,
        )
    pdk = provenance["pdk"].get("name")
    if expect_pdk is not None and pdk != expect_pdk:
        findings.add(
            "pdk_mismatch",
            f"the package's PDK is {pdk!r}, not the expected {expect_pdk!r}",
            PROVENANCE,
        )


def _check_pdk_source(
    directory: str, provenance: Mapping[str, Any], findings: Findings
) -> None:
    """A PDK identity said to come from the DRC report is the one a packaged
    DRC report records."""
    pdk = provenance["pdk"]
    if pdk.get("source") != "drc_report":
        return
    recorded = recorded_pdk_names(directory, provenance["evidence"])
    if pdk.get("name") not in recorded:
        findings.add(
            "pdk_mismatch",
            f"{PROVENANCE} says PDK {pdk.get('name')!r} comes from the DRC "
            f"report, but the packaged DRC reports record {sorted(recorded)!r}",
            PROVENANCE,
        )


def _source_digest(
    directory: str, provenance: Mapping[str, Any], findings: Findings
) -> str | None:
    """``sha256:<hex>`` of the packaged source stream's bytes, recomputed --
    from the decompressed content when the stream was packaged gzip-compressed
    -- and required to be the digest the provenance records. ``None`` when
    the stream cannot be read."""
    source = provenance["layout"].get("source")
    source = source if isinstance(source, Mapping) else {}
    name = source.get("file")
    if name not in (LAYOUT_GDS, LAYOUT_OASIS):
        findings.add(
            "provenance_invalid",
            f"{PROVENANCE} names no packaged source stream",
            PROVENANCE,
        )
        return None
    path = os.path.join(directory, name)
    inflate = source.get("packaged_encoding") == ENCODING_GZIP
    try:
        digest = "sha256:" + file_sha256(path, inflate=inflate)
    except READ_ERRORS as exc:
        findings.add(
            "layout_hash_mismatch", f"could not read the source stream: {exc}", name
        )
        return None
    if digest != source.get("content_hash"):
        findings.add(
            "layout_hash_mismatch",
            f"{name} holds {digest}, not the checked stream "
            f"{source.get('content_hash')} the provenance records",
            name,
        )
    return digest


def _check_streams(
    directory: str, provenance: Mapping[str, Any], findings: Findings
) -> None:
    """The two packaged streams hold the recorded top cell and, under it, the
    same geometry -- so the conversion is the source stream, not merely a
    file beside it.

    The comparison is ``klt diff --flattened``'s: per-layer XOR of the merged
    geometry, the drawn layer set, the bounding box and the labels. It is
    deliberately not shape-for-shape: KLayout's OASIS writer stores a shape
    drawn twice in one place once, which changes no geometry."""
    gds = os.path.join(directory, LAYOUT_GDS)
    oasis = os.path.join(directory, LAYOUT_OASIS)
    if not (os.path.isfile(gds) and os.path.isfile(oasis)):
        return
    top = provenance["layout"].get("top_cell")
    try:
        report = flattened_report(gds, oasis, top=top, max_items=1)
    except LayoutDiffError as exc:
        findings.add("layout_conversion_mismatch", str(exc))
        return
    if not report["equivalent"]:
        findings.add(
            "layout_conversion_mismatch",
            f"{LAYOUT_GDS} and {LAYOUT_OASIS} do not hold the same geometry "
            f"under top cell {top!r} ({report['different_layer_count']} of "
            f"{report['layer_count']} layers differ)",
        )


def _check_status(
    provenance: Mapping[str, Any],
    signoff: Mapping[str, Any] | None,
    findings: Findings,
) -> None:
    """The recorded release status is the one the packaged signoff report and
    the source block support -- a package never reads as a passing release
    on its own say-so."""
    supported = release_status(signoff, provenance["source"])
    if signoff and signoff.get("tier") is not None and not signoff_passed(signoff):
        findings.add(
            "document_invalid",
            f"{SIGNOFF_REPORT} claims a tier without a complete, satisfied "
            "T1 checklist consistent with its counts",
            SIGNOFF_REPORT,
        )
    if provenance.get("release_status") != supported:
        findings.add(
            "release_status_mismatch",
            f"{PROVENANCE} says {provenance.get('release_status')!r}, but the "
            f"packaged signoff report and source support {supported!r}",
            PROVENANCE,
        )


def check_package(
    directory: str,
    *,
    expect_block: str | None = None,
    expect_pdk: str | None = None,
) -> dict[str, Any]:
    """Check the release package in ``directory`` and return the report.

    ``expect_block`` and ``expect_pdk`` are the block name and PDK name the
    caller requires; a package for another block or PDK fails.

    Raises :class:`~.release_package.ReleaseError` only when ``directory`` is
    not a readable directory; everything else is a finding in the report."""
    if not os.path.isdir(directory):
        raise ReleaseError(f"package directory '{directory}' is not a directory")
    findings = Findings()
    verified = _check_files(directory, findings)
    provenance = _provenance(directory, findings)
    signoff = _document(directory, SIGNOFF_REPORT, findings)
    manifest = _document(directory, SIGNOFF_MANIFEST, findings)
    if provenance is not None:
        _check_identity(
            provenance,
            {SIGNOFF_REPORT: signoff, SIGNOFF_MANIFEST: manifest},
            expect_block,
            expect_pdk,
            findings,
        )
        _check_pdk_source(directory, provenance, findings)
        digest = _source_digest(directory, provenance, findings)
        _check_streams(directory, provenance, findings)
        if signoff is not None:
            check_evidence(directory, provenance, signoff, digest, findings)
        _check_status(provenance, signoff, findings)
    provenance = provenance or {}
    return {
        "schema_version": 1,
        "status": "fail" if findings.failures else "pass",
        "package": directory,
        "block": provenance.get("block"),
        "pdk": provenance.get("pdk"),
        "release_status": provenance.get("release_status"),
        "source_commit": (provenance.get("source") or {}).get("commit"),
        "layout_content_hash": (
            (provenance.get("layout") or {}).get("source") or {}
        ).get("content_hash"),
        "verified_file_count": verified,
        "failure_count": len(findings.failures),
        "failures": findings.failures,
        "remote": None,
    }
