"""Check a block's release package (``klt release check``, issue #12407).

:func:`check_package` reads a directory ``klt release pack`` wrote -- or the
downloaded assets of a published release -- and reports every way it fails to
be one consistent package. Nothing in the provenance document is taken on
trust where the files can answer instead:

* every file ``SHA256SUMS`` lists is present and hashes to its entry, every
  required file is listed, and no file sits beside them unlisted;
* the packaged source stream hashes -- decompressed first when it was
  packaged gzip-compressed -- to the digest the provenance records, and the
  converted stream holds the same top cells with the same geometry;
* each packaged stream is in the format its name promises;
* the signoff report, the provenance and the files agree on what the package
  holds (:mod:`.release_check_documents`);
* the DRC and LVS reports cited for items 3, 4 and 11 are in the package and are
  the reports it graded (:mod:`.release_check_evidence`), each bound to that
  stream, and the packaged netlist is the reference the LVS reports compared;
* the block does not withhold names the packaged reports disclose;
* the block and PDK are the ones the caller expects, when it names them;
* the release status is the one the packaged signoff report supports.

A binding that cannot be verified is a failure, never a pass.

Pure library. The report's ``status`` is ``"pass"`` or ``"fail"``.
"""

from __future__ import annotations

import gzip
import os
from collections.abc import Mapping
from typing import Any

from ._jsongz import READ_ERRORS
from ._layout import load_layout
from .layout_diff import LayoutDiffError
from .layout_diff_flat import compare_flattened
from .release_check_context import Findings
from .release_check_documents import (
    check_disclosure,
    check_inventory,
    check_signoff,
    read_document,
    read_provenance,
)
from .release_check_evidence import check_evidence
from .release_citations import supported_status
from .release_package import (
    CHECKSUMS,
    ENCODING_GZIP,
    FORMAT_GDS,
    FORMAT_OASIS,
    LAYOUT_GDS,
    LAYOUT_OASIS,
    PROVENANCE,
    REQUIRED_FILES,
    SIGNOFF_MANIFEST,
    SIGNOFF_REPORT,
    ReleaseError,
    file_sha256,
    parse_checksums,
    read_bytes,
    stream_format,
    tier_is_supported,
)

#: The format each packaged stream's name promises.
_FORMATS = {LAYOUT_GDS: FORMAT_GDS, LAYOUT_OASIS: FORMAT_OASIS}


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


def _check_files(
    directory: str, listed: Mapping[str, str], findings: Findings
) -> dict[str, str]:
    """Compare the directory with ``SHA256SUMS`` both ways and against the
    required file set. Keep the digests we could verify for inventory checks."""
    verified = {}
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
            verified[name] = listed[name]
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


def _source_digest(
    directory: str, provenance: Mapping[str, Any], findings: Findings
) -> str | None:
    """``sha256:<hex>`` of the packaged source stream's bytes, recomputed --
    from the decompressed content when the stream was packaged gzip-compressed
    -- and required to be the digest the provenance records. ``None`` when
    the stream cannot be read."""
    source = provenance["layout"]["source"]
    name = source["file"]
    if _FORMATS.get(name) != source["format"]:
        findings.add(
            "provenance_invalid",
            f"{PROVENANCE} names no packaged source stream: {name!r} as "
            f"{source['format']!r}",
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


def _head(path: str, *, inflate: bool) -> bytes:
    opener = gzip.open if inflate else open
    with opener(path, "rb") as handle:
        return bytes(handle.read(64))


def _check_formats(directory: str, findings: Findings) -> None:
    """``layout.gds.gz`` is gzip-compressed GDSII and ``layout.oas`` is OASIS.
    KLayout opens a stream by its content, so the geometry comparison alone
    would accept one format under both names."""
    for name, promised in _FORMATS.items():
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        compressed = name == LAYOUT_GDS
        try:
            actual = stream_format(_head(path, inflate=compressed))
        except READ_ERRORS:
            actual = None
        if actual != promised:
            findings.add(
                "layout_format_mismatch",
                f"{name} is not {'gzip-compressed ' if compressed else ''}{promised}",
                name,
            )


def _check_streams(
    directory: str, provenance: Mapping[str, Any], findings: Findings
) -> None:
    """Check each top separately, since comparing their union can hide
    geometry missing from one cell behind another cell's geometry.

    The comparison is ``klt diff --flattened``'s: per-layer XOR of the merged
    geometry, the drawn layer set, the bounding box and the labels. It is
    deliberately not shape-for-shape: KLayout's OASIS writer stores a shape
    drawn twice in one place once, which changes no geometry."""
    gds = os.path.join(directory, LAYOUT_GDS)
    oasis = os.path.join(directory, LAYOUT_OASIS)
    if not (os.path.isfile(gds) and os.path.isfile(oasis)):
        return
    try:
        left = load_layout(gds, LayoutDiffError)
        right = load_layout(oasis, LayoutDiffError)
        gds_tops = {cell.name for cell in left.top_cells()}
        oasis_tops = {cell.name for cell in right.top_cells()}
        if gds_tops != oasis_tops:
            findings.add(
                "layout_conversion_mismatch",
                f"Top cells only in {LAYOUT_GDS}: {sorted(gds_tops - oasis_tops)!r}. "
                f"Only in {LAYOUT_OASIS}: {sorted(oasis_tops - gds_tops)!r}.",
            )
            return
        # An explicit --top can select a cell within the hierarchy.
        for top in sorted(gds_tops | {provenance["layout"]["top_cell"]}):
            report = compare_flattened(
                (gds, left), (oasis, right), top=top, max_items=1
            )
            if not report["equivalent"]:
                findings.add(
                    "layout_conversion_mismatch",
                    f"{LAYOUT_GDS} and {LAYOUT_OASIS} do not hold the same geometry "
                    f"under top cell {top!r} ({report['different_layer_count']} of "
                    f"{report['layer_count']} layers differ)",
                )
    except LayoutDiffError as exc:
        findings.add("layout_conversion_mismatch", str(exc))


def _check_status(
    provenance: Mapping[str, Any],
    signoff: Mapping[str, Any] | None,
    manifest: Mapping[str, Any],
    findings: Findings,
) -> None:
    """The recorded release status is the one the packaged signoff report and
    the source block support -- a package never reads as a passing release
    on its own say-so."""
    supported = supported_status(signoff, provenance["source"], manifest)
    # The grader can legitimately award a tier for a shorter checklist.
    # That supports a pre-release only, even if the rows add up.
    if signoff and signoff.get("tier") is not None and not tier_is_supported(signoff):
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
    listed = _listed_digests(directory, findings)
    verified = _check_files(directory, listed, findings)
    provenance = read_provenance(directory, findings)
    signoff = read_document(directory, SIGNOFF_REPORT, findings)
    manifest = read_document(directory, SIGNOFF_MANIFEST, findings)
    check_disclosure(signoff, manifest, findings)
    _check_formats(directory, findings)
    if provenance is not None:
        check_inventory(directory, provenance, listed, verified, findings)
        _check_identity(
            provenance,
            {SIGNOFF_REPORT: signoff, SIGNOFF_MANIFEST: manifest},
            expect_block,
            expect_pdk,
            findings,
        )
        digest = _source_digest(directory, provenance, findings)
        _check_streams(directory, provenance, findings)
        if signoff is not None:
            check_signoff(signoff, provenance, findings)
            check_evidence(
                directory, provenance, signoff, manifest or {}, digest, findings
            )
        _check_status(provenance, signoff, manifest or {}, findings)
    known = provenance or {"source": {}, "layout": {"source": {}}}
    return {
        "schema_version": 1,
        "status": "fail" if findings.failures else "pass",
        "package": directory,
        "block": known.get("block"),
        "pdk": known.get("pdk"),
        "release_status": known.get("release_status"),
        "source_commit": known["source"].get("commit"),
        "layout_content_hash": known["layout"]["source"].get("content_hash"),
        "verified_file_count": len(verified),
        "failure_count": len(findings.failures),
        "failures": findings.failures,
        "remote": None,
    }
