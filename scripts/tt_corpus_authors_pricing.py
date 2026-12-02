"""Pricing, the comparability filter and klt's side of the tt06 comparison.

Used by ``tt_corpus_authors.py``, which documents the whole comparison. Both
sides are priced with the one Liberty the baseline pins; the Liberty must
reproduce each printed area before a filtered figure is derived. The filter
takes ordinary buffers, constant drivers and physical-only classes out of a
per-type histogram, and records what it removed with its Liberty-priced area.

The baseline file carries no per-type histogram for klt, so klt's is read from
a fresh ``klt synthesize`` of the pinned source and admitted only when that run
produced the published mapping (``klt_histogram``).
"""

from __future__ import annotations

import hashlib
import re
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from tt_corpus_authors_artifacts import Excluded
from tt_corpus_baseline import LIBRARY, measured_area, synthesize, write_request

from klayout_tools.liberty_compare import LibertyCompareError, parse_liberty_text

AREA_TOLERANCE = Decimal("0.000001")
EXCLUDED_FOR_COMPARABILITY = (
    r"buf_\d+",
    r"conb_\d+",
    r"tap.*",
    r"fill.*",
    r"decap.*",
    r"diode.*",
)
_HEX64 = re.compile(r"[a-f0-9]{64}")
_TOP = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def load_liberty(path: Path, pins: dict[str, Any]) -> tuple[dict[str, Decimal], dict]:
    """Cell areas from the Liberty the baseline pins, the one price both
    sides share; any other file is refused."""
    deck = pins.get("deck") or {}
    expected = str(deck.get("content_hash", "")).removeprefix("sha256:")
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if not _HEX64.fullmatch(expected) or digest != expected:
        raise ValueError(
            f"{path}: sha256 {digest} is not the baseline's {deck.get('name')} "
            f"Liberty {expected}"
        )
    try:
        library = parse_liberty_text(data.decode("utf-8", "replace"), source=str(path))
    except LibertyCompareError as exc:
        raise ValueError(f"{path}: {exc}") from exc
    if library.args != [deck.get("name")]:
        raise ValueError(f"{path}: library {library.args} is not {deck.get('name')!r}")
    areas: dict[str, Decimal] = {}
    for cell in library.children("cell"):
        if cell.args:
            try:
                areas[cell.args[0]] = Decimal(cell.attributes["area"])
            except (KeyError, InvalidOperation):
                continue
    if not areas:
        raise ValueError(f"{path}: no cell declares an area")
    return areas, {"name": deck["name"], "content_hash": deck["content_hash"]}


def excluded_for_comparability(name: str) -> bool:
    suffix = name.removeprefix(LIBRARY + "__")
    return suffix != name and any(
        re.fullmatch(pattern, suffix) for pattern in EXCLUDED_FOR_COMPARABILITY
    )


def split(
    histogram: dict[str, int], area: Decimal, areas: dict[str, Decimal]
) -> dict[str, Any]:
    """Price a histogram with the Liberty and take out the excluded classes.

    The Liberty must reproduce ``area`` to the printed micrometre; otherwise
    a filtered area would be priced differently from the printed one.
    """
    try:
        priced = {name: count * areas[name] for name, count in histogram.items()}
    except KeyError as exc:
        raise Excluded(
            "unpriced", f"the Liberty declares no area for {exc.args[0]!r}"
        ) from exc
    total = sum(priced.values(), Decimal(0))
    if abs(total - area) > AREA_TOLERANCE:
        raise Excluded(
            "unpriced",
            f"the Liberty prices the histogram at {total} um2; the printed "
            f"area is {area} um2",
        )
    excluded = {
        name: {"count": histogram[name], "area_um2": float(priced[name])}
        for name in histogram
        if excluded_for_comparability(name)
    }
    removed = sum((priced[name] for name in excluded), Decimal(0))
    return {
        "excluded_for_comparability": excluded,
        "filtered": {
            "cells": sum(histogram.values())
            - sum(entry["count"] for entry in excluded.values()),
            "area_um2": float(area - removed),
        },
    }


def remap(cache: Path, row: dict[str, Any]) -> tuple[dict[str, Any], bytes]:
    """Run the default klt mapping of one baseline row from the cached
    source archive; return the synthesis report and the netlist bytes."""
    digest = row.get("source_sha256")
    if not isinstance(digest, str) or not _HEX64.fullmatch(digest):
        raise ValueError("invalid pinned source archive digest")
    blob = cache / "blobs" / digest
    if not blob.is_file():
        raise ValueError("missing Phase 1 source archive")
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        top = write_request(blob, work)
        if not _TOP.fullmatch(top):
            raise ValueError(f"invalid top module {top!r}")
        report = synthesize(work, top)
        run_id = report.get("run_id")
        if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
            raise ValueError("invalid synthesis run_id")
        netlist = work / ".klt" / "synthesize" / run_id / f"{top}_synth.v"
        return report, netlist.read_bytes()


def published_digest(data: bytes, banner: str) -> str:
    """sha256 of a netlist with its first-line build banner replaced by the
    pinned one.

    Yosys writes ``/* Generated by <version banner> */`` first, and the
    banner names the compiler, so two builds of one source differ in that
    line alone. On the pinned build the substitution changes nothing.
    """
    first, newline, body = data.partition(b"\n")
    if first.startswith(b"/* Generated by ") and first.endswith(b" */"):
        data = f"/* Generated by {banner} */".encode() + newline + body
    return hashlib.sha256(data).hexdigest()


def histogram_of(value: Any) -> dict[str, int]:
    if not isinstance(value, dict) or not all(
        isinstance(name, str) and type(count) is int and count >= 0
        for name, count in value.items()
    ):
        raise ValueError("invalid instance_counts_by_type")
    return dict(sorted(value.items()))


def klt_histogram(
    row: dict[str, Any],
    digest: str | None,
    cache: Path,
    banner: str,
    areas: dict[str, Decimal],
) -> dict[str, Any]:
    """The per-type histogram of the published default mapping, bound to it.

    ``digest`` is the ``baseline_sha256`` published for ``row``. A re-mapped
    netlist that does not hash to it is not evidence about the published
    mapping, so the histogram is withheld and the reason recorded.
    """
    if not isinstance(digest, str) or not _HEX64.fullmatch(digest):
        raise ValueError("no published baseline netlist digest")
    report, data = remap(cache, row)
    if hashlib.sha256(data).hexdigest() != report.get("netlist_sha256"):
        raise ValueError("synthesis report describes a different netlist")
    if published_digest(data, banner) != digest:
        raise ValueError("re-mapped netlist is not the published baseline netlist")
    if (report["instance_count"], measured_area(report)) != (
        row["instance_count"],
        row["area_um2"],
    ):
        raise ValueError("re-mapped count or area differs from the published baseline")
    histogram = histogram_of(report.get("instance_counts_by_type"))
    if sum(histogram.values()) != row["instance_count"]:
        raise ValueError("instance_counts_by_type does not sum to instance_count")
    return {
        "netlist_sha256": digest,
        "cells_by_type": histogram,
        **split(histogram, Decimal(str(row["area_um2"])), areas),
    }


def difference(
    klt: dict[str, Any], authors: dict[str, Any], key: str
) -> dict[str, Any]:
    """klt minus the authors for the raw (``key`` is ``raw``) or the filtered
    figure: area in um2 and in percent of the authors' area, cells beside."""
    mine, theirs = (
        (klt, authors) if key == "raw" else (klt["filtered"], authors["filtered"])
    )
    area = Decimal(str(theirs["area_um2"]))
    change = Decimal(str(mine["area_um2"])) - area
    return {
        "area_um2": float(change),
        "area_pct": float(Decimal(100) * change / area) if area else None,
        "cells": mine["cells"] - theirs["cells"],
    }
