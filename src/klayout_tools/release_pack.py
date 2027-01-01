"""Build a block's release package (``klt release pack``, issue #12407).

:func:`run_pack` takes a block's signoff manifest and layout and writes one
flat directory: the layout as compressed GDSII and as OASIS, the netlist the
LVS reports compare against, three renders, the manifest with the
``klt signoff`` report graded from it and the DRC and LVS reports cited for
items 3, 4 and 11, a provenance document, release notes and ``SHA256SUMS``. File names
and formats are :mod:`.release_package`'s.

Nothing written depends on the clock, the host or the directory: gzip headers
carry no name or time, klt writes streams without timestamps, and no path
outside the package is recorded. The same commit packed twice with the same
settings and tool versions gives the same bytes in every file.

A block that is not graded at a tier is still packed. Its provenance says
``"release_status": "prerelease"`` and its notes open with that; only a block
graded at a tier on the full checklist from a clean, committed tree is a
``"release"``.

Everything is read before anything is written. A checkout that moves, or an
input that changes, in between is an error, so a package never mixes two
versions of a file.

The finished directory is read back by :func:`.release_check.check_package`
and the verdict is part of the report, so a package that would not verify is
known before it is published.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from . import release_pack_evidence as evidence_source
from ._layout import load_layout, resolve_top_cell, write_layout
from ._provenance import klayout_version, klt_build_handle, klt_version
from .release_check import check_package
from .release_citations import pdk_identity, supported_status
from .release_notes import render_notes
from .release_package import (
    CHECKSUMS,
    ENCODING_GZIP,
    ENCODING_IDENTITY,
    FORMAT_GDS,
    FORMAT_OASIS,
    LAYOUT_GDS,
    LAYOUT_OASIS,
    NOTES,
    PROVENANCE,
    PROVENANCE_SCHEMA,
    RENDER_VIEWS,
    ROLE_DRC_REPORT,
    SIGNOFF_MANIFEST,
    SIGNOFF_REPORT,
    ReleaseError,
    content_hash,
    dump_json,
    format_checksums,
    gunzip,
    gzip_bytes,
    is_gzip,
    read_bytes,
    sha256_hex,
    stream_format,
    t1_rows,
    t1_satisfied,
)
from .release_reads import Reads, record_reads
from .render import RenderError, render_report
from .render_fit import FIT_GEOMETRY

#: Render size in pixels when none is given.
DEFAULT_SIZE = 2048


@dataclass(frozen=True)
class PackOptions:
    """What ``klt release pack`` was asked for; see ``docs/cli/release.md``."""

    manifest: str
    layout: str
    output_dir: str
    netlist: str | None = None
    extract_reports: tuple[str, ...] = ()
    top: str | None = None
    pdk: str | None = None
    pdk_revision: str | None = None
    render_pdk: str | None = None
    fill_cells: tuple[str, ...] = ()
    fill_datatypes: tuple[int, ...] = ()
    width: int = DEFAULT_SIZE
    height: int = DEFAULT_SIZE
    source_commit: str | None = None
    repo_root: str | None = None
    tiers_doc: str | None = None
    asset_base_url: str | None = None


def _require_free_output(path: str) -> None:
    """Refuse an output that is not a directory or already holds anything,
    so a package never mixes two runs. Nothing is created until every file
    is ready to be written."""
    if not os.path.lexists(path):
        return
    try:
        occupied = bool(os.listdir(path))
    except OSError as exc:
        raise ReleaseError(f"output '{path}' is not a usable directory: {exc}") from exc
    if occupied:
        raise ReleaseError(
            f"output directory '{path}' is not empty; pack into a new or "
            "empty directory"
        )


def _converted(layout: Any, name: str) -> bytes:
    """``layout`` written by klt under ``name`` (whose extension selects the
    format), as bytes."""
    with tempfile.TemporaryDirectory(prefix="klt-release-") as scratch:
        target = os.path.join(scratch, name)
        write_layout(layout, target, ReleaseError)
        return read_bytes(target, "converted layout")


def _layout_files(options: PackOptions) -> tuple[dict[str, bytes], dict[str, Any]]:
    """``({package file: bytes}, provenance layout block)`` for the stream.

    The source bytes are packaged verbatim -- gzip-compressed here when they
    were given as plain GDSII -- and the other format is written by klt from
    the same stream and recorded as a conversion."""
    raw = read_bytes(options.layout, "layout")
    plain = gunzip(raw, f"layout '{options.layout}'") if is_gzip(raw) else raw
    stream = stream_format(plain)
    if stream is None or (stream == FORMAT_OASIS and is_gzip(raw)):
        raise ReleaseError(
            f"layout '{options.layout}' is not a GDSII stream (plain or "
            "gzip-compressed) or a plain OASIS stream"
        )
    layout = load_layout(options.layout, ReleaseError)
    top = resolve_top_cell(layout, options.top, ReleaseError, path=options.layout)
    if stream == FORMAT_GDS:
        source_name, converted_name = LAYOUT_GDS, LAYOUT_OASIS
        packaged = raw if is_gzip(raw) else gzip_bytes(raw)
        encoding = ENCODING_IDENTITY if is_gzip(raw) else ENCODING_GZIP
        converted = _converted(layout, "layout.oas")
    else:
        source_name, converted_name = LAYOUT_OASIS, LAYOUT_GDS
        packaged, encoding = raw, ENCODING_IDENTITY
        converted = gzip_bytes(_converted(layout, "layout.gds"))
    block = {
        "top_cell": top.name,
        "source": {
            "file": source_name,
            "format": stream,
            "packaged_encoding": encoding,
            "content_hash": content_hash(raw),
        },
        "conversions": [
            {
                "file": converted_name,
                "format": FORMAT_OASIS if stream == FORMAT_GDS else FORMAT_GDS,
                "from": content_hash(raw),
                "writer": f"klt {klt_version()} (KLayout {klayout_version()})",
            }
        ],
    }
    return {source_name: packaged, converted_name: converted}, block


def _render_settings(options: PackOptions) -> dict[str, dict[str, Any]]:
    """The three views: the whole stream in KLayout's default styles, the
    same without the dummy fill, and the overview -- fill removed, in the
    ``showcase`` palette when ``--render-pdk`` names a deck that has one."""
    plain: dict[str, Any] = {
        "preset": None,
        "pdk": None,
        "exclude_cells": [],
        "exclude_datatypes": [],
    }
    no_fill = {
        **plain,
        "exclude_cells": list(options.fill_cells),
        "exclude_datatypes": list(options.fill_datatypes),
    }
    overview = dict(no_fill)
    if options.render_pdk is not None:
        overview.update(preset="showcase", pdk=options.render_pdk)
    return {"overview": overview, "full": plain, "no_fill": no_fill}


def _renders(
    options: PackOptions, top: str
) -> tuple[dict[str, bytes], list[dict[str, Any]]]:
    """``({package file: PNG bytes}, provenance renders list)``, each image
    written by ``klt render``'s own library call."""
    settings = _render_settings(options)
    files: dict[str, bytes] = {}
    records = []
    for view, name in RENDER_VIEWS:
        chosen = settings[view]
        with tempfile.TemporaryDirectory(prefix="klt-release-") as scratch:
            try:
                report = render_report(
                    options.layout,
                    output_dir=scratch,
                    width=options.width,
                    height=options.height,
                    top=top,
                    labels=False,
                    fit=FIT_GEOMETRY,
                    overview_only=True,
                    preset=chosen["preset"],
                    pdk=chosen["pdk"],
                    exclude_cells=chosen["exclude_cells"] or None,
                    exclude_datatypes=chosen["exclude_datatypes"] or None,
                )
            except RenderError as exc:
                raise ReleaseError(f"could not render the {view} view: {exc}") from exc
            files[name] = read_bytes(report["overview"], f"{view} render")
        records.append(
            {
                "view": view,
                "file": name,
                "width": options.width,
                "height": options.height,
                **chosen,
            }
        )
    return files, records


def _inventory(
    layout: Mapping[str, Any],
    netlist: dict[str, Any] | None,
    evidence: list[evidence_source.Evidence],
) -> list[dict[str, Any]]:
    """Every packaged file but the notes and ``SHA256SUMS``, with its role."""
    by_format = {FORMAT_GDS: "layout_gds", FORMAT_OASIS: "layout_oasis"}
    streams = [layout["source"], *layout["conversions"]]
    entries = [
        {"file": stream["file"], "role": by_format[stream["format"]]}
        for stream in streams
    ]
    if netlist is not None:
        entries.append({"file": netlist["file"], "role": "netlist"})
    entries += [{"file": name, "role": f"render_{view}"} for view, name in RENDER_VIEWS]
    entries += [
        {"file": SIGNOFF_MANIFEST, "role": "signoff_manifest"},
        {"file": SIGNOFF_REPORT, "role": "signoff_report"},
        {"file": PROVENANCE, "role": "provenance"},
    ]
    entries += [
        {"file": item.entry["file"], "role": item.entry["role"]} for item in evidence
    ]
    return sorted(entries, key=lambda entry: entry["file"])


def _write(directory: str, files: Mapping[str, bytes]) -> None:
    try:
        os.makedirs(directory, exist_ok=True)
        for name in sorted(files):
            with open(os.path.join(directory, name), "wb") as handle:
                handle.write(files[name])
    except OSError as exc:
        raise ReleaseError(f"could not write package '{directory}': {exc}") from exc


def _unmet(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "id": row.get("id"),
            "title": row.get("title"),
            "partition": row.get("partition"),
            "reason": row.get("reason"),
        }
        for row in t1_rows(report)
        if not t1_satisfied(row)
    ]


def _report(
    options: PackOptions,
    provenance: Mapping[str, Any],
    signoff: Mapping[str, Any],
    digests: Mapping[str, str],
) -> dict[str, Any]:
    """The ``klt release pack`` payload, with the package's own check."""
    check = check_package(options.output_dir)
    roles = {entry["file"]: entry["role"] for entry in provenance["files"]}
    roles.update({NOTES: "notes", CHECKSUMS: "checksums"})
    return {
        "schema_version": 1,
        "status": "packed",
        "release_status": provenance["release_status"],
        "block": provenance["block"],
        "kind": provenance["kind"],
        "pdk": provenance["pdk"],
        "output_dir": options.output_dir,
        "source": provenance["source"],
        "layout_content_hash": provenance["layout"]["source"]["content_hash"],
        "top_cell": provenance["layout"]["top_cell"],
        "tier": signoff.get("tier"),
        "t1_met_count": signoff.get("t1_met_count"),
        "t1_item_count": signoff.get("t1_item_count"),
        "unmet_items": _unmet(signoff),
        "files": [
            {"file": name, "role": roles.get(name), "sha256": digests[name]}
            for name in sorted(digests)
        ],
        "check": {"status": check["status"], "failures": check["failures"]},
    }


def run_pack(options: PackOptions) -> dict[str, Any]:
    """Write the release package ``options`` describes and return the
    ``klt release pack`` payload.

    Raises :class:`~.release_package.ReleaseError` when no package can be
    written: an input that cannot be read, a manifest that cannot be graded,
    a layout that is not one GDSII or OASIS stream with a single top cell (or
    the ``--top`` named), a cited LVS report whose reference netlist cannot
    be found, a source commit that cannot be established, a checkout or an
    input that changed meanwhile, a block that keeps its coverage names
    private, or an output directory that is not empty."""
    _require_free_output(options.output_dir)
    with record_reads() as reads:
        files, provenance, signoff, digests = _build(options, reads)
    _write(options.output_dir, files)
    return _report(options, provenance, signoff, digests)


def _build(
    options: PackOptions, reads: Reads
) -> tuple[dict[str, bytes], dict[str, Any], dict[str, Any], dict[str, str]]:
    """``(package files, provenance, signoff report, digests)``, all in
    memory and all from one state of the checkout."""
    root = evidence_source.repository_root(options.repo_root, options.manifest)
    started_at = evidence_source.checkout_head(root)
    override = evidence_source.checklist_override(options.tiers_doc)
    manifest_bytes, manifest, signoff = evidence_source.grade(
        options.manifest, override, options.repo_root
    )
    graded_from = reads.files(root)
    evidence = evidence_source.cited_evidence(signoff, manifest)
    pdk = pdk_identity(
        signoff,
        manifest,
        evidence_source.documents(evidence, ROLE_DRC_REPORT),
        name=options.pdk,
        revision=options.pdk_revision,
    )
    evidence.extend(evidence_source.extract_evidence(options.extract_reports))
    netlist = evidence_source.netlist(
        options.netlist, signoff, manifest, evidence, root
    )
    layout_files, layout = _layout_files(options)
    render_files, renders = _renders(options, layout["top_cell"])
    inputs = [options.manifest, options.layout, *(item.path for item in evidence)]
    inputs.extend(evidence_source.grading_inputs(signoff, manifest))
    inputs.extend(graded_from)
    if override is not None:
        inputs.append(override)
        signoff["source_doc"] = evidence_source.checklist_label(root, override)
    if netlist is not None:
        inputs.append(netlist.path)
    source = evidence_source.source_identity(
        root, options.source_commit, inputs, started_at
    )
    reads.require_unchanged(inputs)
    commit, _spec = klt_build_handle()
    netlist_entry = None if netlist is None else netlist.entry
    provenance = {
        "schema": PROVENANCE_SCHEMA,
        "block": manifest.get("block"),
        "kind": manifest.get("kind"),
        "pdk": pdk,
        "source": source,
        "tools": {
            "klt_version": klt_version(),
            "klt_git_commit": commit,
            "klayout_version": klayout_version(),
        },
        "release_status": supported_status(signoff, source, manifest),
        "signoff": {
            "tier": signoff.get("tier"),
            "t1_met_count": signoff.get("t1_met_count"),
            "t1_item_count": signoff.get("t1_item_count"),
        },
        "layout": layout,
        "netlist": netlist_entry,
        "renders": renders,
        "evidence": [item.entry for item in evidence],
        "files": _inventory(layout, netlist_entry, evidence),
    }
    files = {**layout_files, **render_files}
    files.update({item.entry["file"]: item.data for item in evidence})
    if netlist is not None:
        files[netlist.entry["file"]] = netlist.data
    files[SIGNOFF_MANIFEST] = manifest_bytes
    files[SIGNOFF_REPORT] = evidence_source.report_bytes(signoff)
    files[PROVENANCE] = dump_json(provenance)
    digests = {name: sha256_hex(data) for name, data in files.items()}
    files[NOTES] = render_notes(
        provenance, signoff, manifest, digests, options.asset_base_url
    )
    digests[NOTES] = sha256_hex(files[NOTES])
    files[CHECKSUMS] = format_checksums(digests)
    return files, provenance, signoff, digests
