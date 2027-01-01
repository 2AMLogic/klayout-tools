"""The on-disk contract of a block release package (issue #12407).

``klt release pack`` writes a flat directory -- flat because the files become
the assets of one GitHub release -- and ``klt release check`` reads it back.
This module is what the two sides share: the fixed file names, the
``SHA256SUMS`` format, the provenance document's schema id, and the byte-level
helpers (deterministic gzip, stream-format detection) both need.

A package holds one layout stream. ``layout.gds.gz`` and ``layout.oas`` are
two encodings of it: one carries the *source* bytes -- the stream the cited
checks ran on, gzip-compressed when it was given uncompressed -- and the
other is a conversion klt wrote, recorded separately so a reader never takes
a converted file's digest for the checked stream's.

Pure library, stdlib only: nothing here needs KLayout.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import re
from collections.abc import Mapping
from typing import Any, TypeGuard

from ._jsongz import GZIP_MAGIC, READ_ERRORS

#: ``provenance.json``'s ``schema`` value.
PROVENANCE_SCHEMA = "klt.release.provenance/1"

LAYOUT_GDS = "layout.gds.gz"
LAYOUT_OASIS = "layout.oas"
RENDER_OVERVIEW = "render-overview.png"
RENDER_FULL = "render-full.png"
RENDER_NO_FILL = "render-no-fill.png"
SIGNOFF_MANIFEST = "signoff-manifest.json"
SIGNOFF_REPORT = "signoff-report.json"
PROVENANCE = "provenance.json"
NOTES = "RELEASE_NOTES.md"
CHECKSUMS = "SHA256SUMS"

#: The render views, in the order they are written and listed.
RENDER_VIEWS = (
    ("overview", RENDER_OVERVIEW),
    ("full", RENDER_FULL),
    ("no_fill", RENDER_NO_FILL),
)

#: Files every package holds, whatever the block's signoff state. The cited
#: DRC and LVS reports, the netlist and the other evidence are required by
#: what the packaged signoff report cites (``release_check``).
REQUIRED_FILES = (
    LAYOUT_GDS,
    LAYOUT_OASIS,
    RENDER_OVERVIEW,
    RENDER_FULL,
    RENDER_NO_FILL,
    SIGNOFF_MANIFEST,
    SIGNOFF_REPORT,
    PROVENANCE,
    NOTES,
    CHECKSUMS,
)

STATUS_RELEASE = "release"
STATUS_PRERELEASE = "prerelease"

#: How the source stream's bytes sit in their packaged file.
ENCODING_IDENTITY = "identity"
ENCODING_GZIP = "gzip"

FORMAT_GDS = "gds"
FORMAT_OASIS = "oasis"

#: The T1 checklist items whose citations a package carries: the layout
#: attestation, the DRC reports and the LVS reports.
LAYOUT_ITEM, DRC_ITEM, LVS_ITEM = 2, 3, 4
ROLE_LAYOUT_ATTESTATION = "layout_attestation"
ROLE_DRC_REPORT = "drc_report"
ROLE_LVS_REPORT = "lvs_report"
ROLE_EXTRACT_REPORT = "extract_report"

_GDS_MAGIC = b"\x00\x06\x00\x02"
_OASIS_MAGIC = b"%SEMI-OASIS\r\n"
_SUMS_LINE = re.compile(r"([0-9a-f]{64})  (\S.*)")
_COMMIT = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")


class ReleaseError(Exception):
    """Raised when a release command cannot run at all: an unreadable input,
    a stream klt cannot package, a ``gh`` call that failed. The CLI turns it
    into the error envelope and exit ``1``. A package that was read and found
    wanting is a ``fail`` report, not this."""


def sha256_hex(data: bytes) -> str:
    """The bare lowercase hex SHA-256 of ``data``."""
    return hashlib.sha256(data).hexdigest()


def content_hash(data: bytes) -> str:
    """``sha256:<hex>`` of ``data``, the form ``provenance.input`` records."""
    return "sha256:" + sha256_hex(data)


def bare_hex(digest: Any) -> str | None:
    """``digest`` as bare lowercase hex, or ``None`` when it is not a SHA-256
    in either the bare or the ``sha256:`` form."""
    if not isinstance(digest, str):
        return None
    value = digest.removeprefix("sha256:").lower()
    return value if re.fullmatch("[0-9a-f]{64}", value) else None


def is_commit(value: Any) -> bool:
    """Whether ``value`` is a full SHA-1 or SHA-256 commit id."""
    return isinstance(value, str) and _COMMIT.fullmatch(value) is not None


def read_bytes(path: str, what: str) -> bytes:
    """The bytes of ``path``; :class:`ReleaseError` naming ``what`` otherwise."""
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        raise ReleaseError(f"could not read {what} '{path}': {exc}") from exc


def is_gzip(data: bytes) -> bool:
    return data.startswith(GZIP_MAGIC)


def gunzip(data: bytes, what: str) -> bytes:
    """``data`` decompressed; :class:`ReleaseError` when it is not gzip."""
    try:
        return gzip.decompress(data)
    except READ_ERRORS as exc:
        raise ReleaseError(f"{what} is not a readable gzip stream: {exc}") from exc


def gzip_bytes(data: bytes) -> bytes:
    """``data`` gzip-compressed with no name and a zero timestamp in the
    header, so the same bytes always compress to the same file."""
    buffer = io.BytesIO()
    with gzip.GzipFile(
        filename="", mode="wb", fileobj=buffer, mtime=0, compresslevel=9
    ) as handle:
        handle.write(data)
    return buffer.getvalue()


def stream_format(data: bytes) -> str | None:
    """``"gds"`` or ``"oasis"`` for uncompressed stream bytes, else ``None``."""
    if data.startswith(_GDS_MAGIC):
        return FORMAT_GDS
    if data.startswith(_OASIS_MAGIC):
        return FORMAT_OASIS
    return None


def load_json_bytes(data: bytes, what: str) -> Any:
    """A JSON document from ``data``, gzip-transparent like every committed
    report klt reads."""
    if is_gzip(data):
        data = gunzip(data, what)
    try:
        return json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ReleaseError(f"{what} is not valid JSON: {exc}") from exc


def dump_json(document: Any) -> bytes:
    """The one serialisation of a package's own JSON documents: sorted keys,
    two-space indent, a trailing newline."""
    return (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("utf-8")


def format_checksums(digests: Mapping[str, str]) -> bytes:
    """``SHA256SUMS`` for ``{file name: bare hex}``, sorted by name, in the
    ``sha256sum`` text format (``<hex>  <name>``)."""
    lines = [f"{digests[name]}  {name}\n" for name in sorted(digests)]
    return "".join(lines).encode("utf-8")


def parse_checksums(data: bytes) -> dict[str, str]:
    """``{file name: bare hex}`` from ``SHA256SUMS`` bytes.

    Raises :class:`ReleaseError` for a line that is not ``<hex>  <name>``, a
    name that is not a plain file name, or a name listed twice."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ReleaseError(f"{CHECKSUMS} is not UTF-8 text: {exc}") from exc
    digests: dict[str, str] = {}
    for number, line in enumerate(text.splitlines(), start=1):
        match = _SUMS_LINE.fullmatch(line)
        if match is None:
            raise ReleaseError(
                f"{CHECKSUMS} line {number} is not '<sha256>  <file name>'"
            )
        digest, name = match.groups()
        if name in digests or not is_plain_name(name):
            raise ReleaseError(
                f"{CHECKSUMS} line {number} names {name!r}, which is listed "
                "twice or is not a plain file name"
            )
        digests[name] = digest
    return digests


def is_plain_name(name: Any) -> TypeGuard[str]:
    """Whether ``name`` is a file name with no directory part -- every file
    of a package sits directly in its directory."""
    return (
        isinstance(name, str)
        and name not in ("", ".", "..")
        and os.path.basename(name) == name
        and "\\" not in name
    )


def t1_rows(report: Any) -> list[dict[str, Any]]:
    """The T1 checklist rows of a ``klt signoff --manifest`` report."""
    items = report.get("items") if isinstance(report, Mapping) else None
    if not isinstance(items, list):
        return []
    return [row for row in items if isinstance(row, dict) and row.get("tier") == "T1"]


def t1_satisfied(row: Mapping[str, Any]) -> bool:
    """Apply signoff's T1 rule. Only item 6 allows a recorded exemption.
    Composition alone leaves an item unsatisfied."""
    return row.get("status") == "met" or (
        row.get("id") == 6 and row.get("status") == "not_applicable"
    )


def signoff_passed(report: Any) -> bool:
    """A claimed tier must agree with the T1 checklist and its counts."""
    rows = t1_rows(report)
    if not rows or not all(t1_satisfied(row) for row in rows):
        return False
    tier = report.get("tier")
    met = sum(row["status"] == "met" for row in rows)
    exempt = len(rows) - met
    return (
        isinstance(tier, str)
        and bool(tier.strip())
        and report.get("t1_item_count", len(rows)) == len(rows)
        and report.get("t1_met_count", met) == met
        and report.get("t1_not_applicable_count", exempt) == exempt
    )


def source_is_committed(source: Any) -> bool:
    """Whether a provenance ``source`` block says the package was built from
    the commit it names: read from a git checkout, with no uncommitted change
    to a tracked file, and every packaged input a tracked file."""
    return (
        isinstance(source, Mapping)
        and source.get("origin") == "git"
        and source.get("dirty") is False
        and source.get("untracked_inputs") == []
    )


def release_status(report: Any, source: Any) -> str:
    """``"release"`` only for a block graded at a tier and built from the
    commit its provenance names; ``"prerelease"`` otherwise."""
    if signoff_passed(report) and source_is_committed(source):
        return STATUS_RELEASE
    return STATUS_PRERELEASE


def report_pdk(report: Any) -> dict[str, Any]:
    """``{name, revision}`` from a report's ``provenance.pdk``; each ``None``
    when the report does not record it as a string."""
    provenance = report.get("provenance") if isinstance(report, Mapping) else None
    pdk = provenance.get("pdk") if isinstance(provenance, Mapping) else None
    pdk = pdk if isinstance(pdk, Mapping) else {}
    name, revision = pdk.get("name"), pdk.get("version")
    return {
        "name": name if isinstance(name, str) and name else None,
        "revision": revision if isinstance(revision, str) and revision else None,
    }


def cited_entries(citation: Any, kind: str | None) -> list[Mapping[str, Any]]:
    """The file-backed entries of a signoff row's ``citation``, in order: the
    citation itself and every entry of its ``parts`` and ``members`` lists.
    With ``kind``, only the entries of that envelope kind."""
    found: list[Mapping[str, Any]] = []
    stack = [citation]
    while stack:
        entry = stack.pop(0)
        if not isinstance(entry, Mapping):
            continue
        path = entry.get("file")
        if isinstance(path, str) and path and kind in (None, entry.get("kind")):
            found.append(entry)
        for key in ("parts", "members"):
            nested = entry.get(key)
            if isinstance(nested, list):
                stack.extend(nested)
    return found


def cited_files(citation: Any, kind: str | None) -> list[str]:
    """The evidence files :func:`cited_entries` names, once each."""
    files: list[str] = []
    for entry in cited_entries(citation, kind):
        if entry["file"] not in files:
            files.append(entry["file"])
    return files


def file_sha256(path: str, *, inflate: bool = False) -> str:
    """The bare hex SHA-256 of the file at ``path``, read in chunks; with
    ``inflate``, of its gzip-decompressed content. Reading a damaged file
    can raise ``OSError``, ``EOFError`` or ``zlib.error``."""
    digest = hashlib.sha256()
    opener = gzip.open if inflate else open
    with opener(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()
