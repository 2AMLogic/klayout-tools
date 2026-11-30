#!/usr/bin/env python3
"""Join the tt06 authors' submitted synthesis figures to klt's default mapping.

Populate the Phase 1 cache as in tt_corpus_baseline.py. With the baseline's
klt, Yosys and sky130A on PATH, run from the repository root:

    root=$(klt pdk find --pdk sky130A --format json \\
        | python -c 'import json, sys; print(json.load(sys.stdin)["root"])')
    lib="$root/libs.ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
    python scripts/tt_corpus_authors.py --shuttle-repo TinyTapeout/tinytapeout-06 \\
        --shuttle-commit 4f8caad5f922725e81f85e38e301f856363efbde \\
        --liberty "$lib" --output tests/corpus/tt_sky130_authors.json

For every design of the Phase 2 sample this reads the authors' cell count and
chip area from the shuttle repository's ``projects/<macro>/stats/
synthesis-stats.txt`` at one pinned commit, through the Phase 1 cache, and
joins klt's default ``instance_count`` and ``area_um2`` from
``tt_sky130_baseline.json`` by exact repository and commit. No figure is
typed in: the published file holds the artifacts' digests and what they
print.

Each measured row carries the artifact (stage ``synthesis``, path, URL,
sha256), the flow pins ``commit_id.json`` records, the raw ``cells`` and
``area_um2`` with the per-type histogram, and the classes excluded for
comparability with their counts and Liberty-priced area, so the raw and the
filtered figure are both reconstructable. The filter drops ordinary buffers
``buf_<n>``, constant drivers ``conb_<n>`` and any ``tap*``, ``fill*``,
``decap*`` or ``diode*`` class; clock buffers stay. Both sides are priced
with the one Liberty the baseline pins, and it must reproduce each printed
area before a filtered figure is derived.

The headline compares raw to raw. The signed difference is klt minus the
authors by area (um2 and percent of the authors' area), with the cell counts
beside it, for the raw and the filtered figure.

The baseline file carries no per-type histogram for klt, so the filtered klt
figure is read from a fresh ``klt synthesize`` of the pinned source, and
admitted only when that run produced the published mapping:
``tt_sky130_optimized.json`` records the ``baseline_sha256`` of every default
netlist, and the re-mapped netlist must hash to it. Yosys writes its build
banner as the netlist's first line, so two builds of one source differ in
that line alone; it is replaced by the pinned banner before hashing. A row
whose re-mapping does not match keeps its raw join and records why the
filtered klt figure is unavailable.

A design with nothing to compare is an explicit exclusion, counted in the
headline: ``absent`` (HTTP 404), ``expired`` (HTTP 410), ``unavailable``
(any other transport failure), ``unparseable`` (no stat section for the
macro, a histogram that does not sum to the printed cell count, no chip
area, or no readable ``commit_id.json``), ``commit_mismatch`` (the artifact
hardened another source commit), ``klt_unmeasured`` (nothing on the klt side
to join), ``not_in_sample`` (a baseline design outside the sample) and
``invalid`` (an input the row depends on is malformed). Exit 2 means an
input the whole file depends on is wrong: the Liberty is not the baseline's,
the shuttle license is unreadable, or the input files disagree.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import re
import subprocess
import tarfile
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

import yaml
from tt_corpus_baseline import LIBRARY, SAMPLE, measured_area, synthesize, write_request
from tt_corpus_fetch import (
    DEFAULT_MIN_INTERVAL_S,
    BlobCache,
    FetchError,
    PacedHttpTransport,
    Transport,
    detect_license,
    safe_macro,
)

from klayout_tools.liberty_compare import LibertyCompareError, parse_liberty_text

BASELINE = SAMPLE.with_name("tt_sky130_baseline.json")
NETLISTS = SAMPLE.with_name("tt_sky130_optimized.json")
ATTRIBUTION = SAMPLE.with_name("tt06_sky130_attribution.json")
RAW_URL = "https://raw.githubusercontent.com/{repository}/{commit}/{path}"
GITHUB = "https://github.com/"
STAGE = "synthesis"
SCHEMA_VERSION = 1
AREA_TOLERANCE = Decimal("0.000001")
EXCLUDED_FOR_COMPARABILITY = (
    r"buf_\d+",
    r"conb_\d+",
    r"tap.*",
    r"fill.*",
    r"decap.*",
    r"diode.*",
)
_HTTP_STATUS = re.compile(r"HTTP Error (\d+)")
_HEX64 = re.compile(r"[a-f0-9]{64}")
_COMMIT = re.compile(r"[a-f0-9]{40}")
_REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")
_SECTION = re.compile(r"^=== (.+) ===$")
_CELLS = re.compile(r"^\s+Number of cells:\s*(\d+)\s*$")
_TYPE = re.compile(r"^\s+(\S+)\s+(\d+)\s*$")
_AREA = re.compile(r"^\s+Chip area for module '\\(.+?)':\s*(\S+)\s*$")
_TOP = re.compile(r"[A-Za-z_][A-Za-z0-9_$]*")
_RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
ROW_ERRORS = (
    OSError,
    KeyError,
    ValueError,
    TypeError,
    tarfile.TarError,
    EOFError,
    yaml.YAMLError,
    subprocess.TimeoutExpired,
)


class Excluded(ValueError):
    """A design leaves the comparison; ``exclusion`` is its reason token."""

    def __init__(self, exclusion: str, reason: str) -> None:
        super().__init__(reason)
        self.exclusion = exclusion


# --------------------------------------------------------------------------
# Authors' artifacts
# --------------------------------------------------------------------------


def fetch(cache: BlobCache, url: str) -> tuple[bytes, str]:
    """One artifact through the cache; a transport failure is an exclusion."""
    try:
        data, digest, _ = cache.fetch(url)
    except FetchError as exc:
        status = _HTTP_STATUS.search(str(exc))
        exclusion = {404: "absent", 410: "expired"}.get(
            int(status.group(1)) if status else 0, "unavailable"
        )
        raise Excluded(exclusion, str(exc)) from exc
    return data, digest


def parse_stats(text: str, macro: str) -> dict[str, Any]:
    """The macro's section of a Yosys ``stat``: printed cells, chip area and
    the per-type histogram, which must sum to the printed cell count."""
    lines = text.splitlines()
    start = next(
        (i for i, line in enumerate(lines) if line == f"=== {macro} ==="), None
    )
    if start is None:
        raise Excluded("unparseable", f"no stat section for module {macro!r}")
    cells = area = None
    histogram: dict[str, int] = {}
    for line in lines[start + 1 :]:
        if _SECTION.match(line):
            break
        if found := _CELLS.match(line):
            cells = int(found.group(1))
        elif found := _AREA.match(line):
            if found.group(1) != macro:
                raise Excluded(
                    "unparseable",
                    f"chip area is printed for module {found.group(1)!r}",
                )
            area = found.group(2)
        elif cells is not None and (found := _TYPE.match(line)):
            histogram[found.group(1)] = int(found.group(2))
    if cells is None:
        raise Excluded("unparseable", "no Number of cells line")
    if area is None:
        raise Excluded("unparseable", f"no Chip area printed for module {macro!r}")
    try:
        printed = Decimal(area)
    except InvalidOperation as exc:
        raise Excluded("unparseable", f"Chip area {area!r} is not a number") from exc
    if not printed.is_finite() or printed < 0:
        raise Excluded("unparseable", f"Chip area {area!r} is not a non-negative area")
    counted = sum(histogram.values())
    if counted != cells:
        raise Excluded(
            "unparseable",
            f"the cell types sum to {counted}; the printed Number of cells is {cells}",
        )
    return {
        "cells": cells,
        "area": printed,
        "cells_by_type": dict(sorted(histogram.items())),
    }


def read_commit_id(data: bytes, design: dict[str, Any]) -> dict[str, Any]:
    """The flow pins ``commit_id.json`` records, once its commit is the pinned
    source; an artifact of another commit describes other source."""
    try:
        doc = json.loads(data)
    except ValueError as exc:
        raise Excluded("unparseable", f"commit_id.json is not JSON: {exc}") from exc
    commit = doc.get("commit") if isinstance(doc, dict) else None
    if not isinstance(commit, str) or not commit:
        raise Excluded("unparseable", "commit_id.json names no commit")
    if commit != design["commit"]:
        raise Excluded(
            "commit_mismatch",
            f"commit_id.json hardened commit {commit}; the pinned source is "
            f"{design['commit']}",
        )
    return {key: doc.get(key) for key in ("openlane_version", "pdk_version")}


def authors_side(
    design: dict[str, Any], cache: BlobCache, source: dict[str, Any]
) -> dict[str, Any]:
    """The authors' figures of one design, read from its artifacts only."""
    macro = design["macro"]
    if safe_macro(macro) is None:
        raise Excluded("unavailable", f"unsafe macro name: {macro!r}")
    prefix = f"projects/{macro}/"
    repository = source["repository"].removeprefix(GITHUB)

    def artifact(path: str) -> tuple[bytes, dict[str, str]]:
        url = RAW_URL.format(repository=repository, commit=source["commit"], path=path)
        data, digest = fetch(cache, url)
        return data, {"path": path, "url": url, "sha256": digest}

    data, stats_artifact = artifact(prefix + "stats/synthesis-stats.txt")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise Excluded(
            "unparseable", f"synthesis-stats.txt is not UTF-8: {exc}"
        ) from exc
    parsed = parse_stats(text, macro)
    data, commit_id = artifact(prefix + "commit_id.json")
    flow = read_commit_id(data, design)
    return {
        "artifact": {"stage": STAGE, **stats_artifact},
        "flow": {"commit_id": commit_id, **flow},
        "cells": parsed["cells"],
        "area_um2": float(parsed["area"]),
        "cells_by_type": parsed["cells_by_type"],
    }


# --------------------------------------------------------------------------
# Pricing and the comparability filter
# --------------------------------------------------------------------------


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


# --------------------------------------------------------------------------
# klt's side
# --------------------------------------------------------------------------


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


# --------------------------------------------------------------------------
# Assembly
# --------------------------------------------------------------------------


def shuttle_source(cache: BlobCache, repository: str, commit: str) -> dict[str, Any]:
    """The pinned shuttle repository and the license read from it at that
    commit; both are fetched once per run."""
    if not _COMMIT.fullmatch(commit):
        raise ValueError(f"--shuttle-commit must be a 40-hex commit, not {commit!r}")
    if not _REPOSITORY.fullmatch(repository):
        raise ValueError(f"--shuttle-repo must be owner/name, not {repository!r}")
    url = RAW_URL.format(repository=repository, commit=commit, path="LICENSE")
    try:
        data, digest, _ = cache.fetch(url)
    except FetchError as exc:
        raise ValueError(f"shuttle license unreadable at {commit}: {exc}") from exc
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w") as tar:
        member = tarfile.TarInfo("shuttle/LICENSE")
        member.size = len(data)
        tar.addfile(member, io.BytesIO(data))
    license_ = detect_license(archive.getvalue())
    if license_["spdx"] is None:
        raise ValueError(f"shuttle license at {commit} matches no known license")
    return {
        "repository": GITHUB + repository,
        "commit": commit,
        "license": {**license_, "url": url, "sha256": digest},
    }


def attribution(designs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    credit: dict[str, dict[str, Any]] = {}
    for row in designs:
        if row["macro"] in credit:
            raise ValueError(f"duplicate attribution for {row['macro']}")
        credit[row["macro"]] = row
    return credit


def measure(
    design: dict[str, Any],
    credit: dict[str, Any],
    klt_rows: list[dict[str, Any]],
    digest: str | None,
    cache: BlobCache,
    source: dict[str, Any],
    areas: dict[str, Decimal],
    banner: str,
) -> dict[str, Any]:
    row: dict[str, Any] = {key: design[key] for key in ("macro", "repo", "commit")}
    row.update(title=credit["title"], author=credit["author"], license=None)
    try:
        if len(klt_rows) != 1:
            raise Excluded(
                "klt_unmeasured",
                "no baseline row joins on this repository and commit"
                if not klt_rows
                else "ambiguous baseline rows for this repository and commit",
            )
        baseline_row = klt_rows[0]
        row["license"] = baseline_row["license"]
        if "instance_count" not in baseline_row or "area_um2" not in baseline_row:
            raise Excluded(
                "klt_unmeasured",
                "the baseline excluded this design: "
                + str(baseline_row.get("exclusion_reason")),
            )
        authors = authors_side(design, cache, source)
        klt = {
            "cells": baseline_row["instance_count"],
            "area_um2": baseline_row["area_um2"],
        }
        try:
            klt.update(klt_histogram(baseline_row, digest, cache.root, banner, areas))
        except ROW_ERRORS as exc:
            klt["unavailable_reason"] = str(exc)
        try:
            authors.update(
                split(
                    authors["cells_by_type"],
                    Decimal(str(authors["area_um2"])),
                    areas,
                )
            )
        except Excluded as exc:
            authors["unavailable_reason"] = str(exc)
        row.update(authors=authors, klt=klt)
        row["difference"] = {"raw": difference(klt, authors, "raw")}
        if "filtered" in authors and "filtered" in klt:
            row["difference"]["filtered"] = difference(klt, authors, "filtered")
    except Excluded as exc:
        row.update(exclusion=exc.exclusion, exclusion_reason=str(exc))
    except ROW_ERRORS as exc:
        row.update(exclusion="invalid", exclusion_reason=str(exc))
    return row


def run(
    sample: dict[str, Any],
    baseline: dict[str, Any],
    netlists: dict[str, Any],
    credit: dict[str, dict[str, Any]],
    cache: BlobCache,
    *,
    repository: str,
    commit: str,
    liberty: Path,
) -> dict[str, Any]:
    shuttle = sample["id"]
    if baseline.get("shuttle") != shuttle or netlists.get("shuttle") != shuttle:
        raise ValueError(
            "the baseline, the netlist digests and the sample name different shuttles"
        )
    areas, liberty_identity = load_liberty(liberty, baseline["pins"])
    source = shuttle_source(cache, repository, commit)
    klt_rows: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for baseline_row in baseline["designs"]:
        klt_rows.setdefault((baseline_row["repo"], baseline_row["commit"]), []).append(
            baseline_row
        )
    digests = {
        (row["repo"], row["commit"]): row.get("baseline_sha256")
        for row in netlists["designs"]
    }
    banner = baseline["pins"]["yosys"]
    rows = []
    for design in sample["projects"]:
        key = (design["repo"], design["commit"])
        if design["macro"] not in credit:
            raise ValueError(f"no attribution for {design['macro']}")
        rows.append(
            measure(
                design,
                credit[design["macro"]],
                klt_rows.pop(key, []),
                digests.get(key),
                cache,
                source,
                areas,
                banner,
            )
        )
    for key in sorted(klt_rows):
        for baseline_row in klt_rows[key]:
            rows.append(
                {
                    **{
                        field: baseline_row[field]
                        for field in ("macro", "repo", "commit")
                    },
                    "license": baseline_row["license"],
                    "exclusion": "not_in_sample",
                    "exclusion_reason": (
                        "no sample design joins on this repository and commit"
                    ),
                }
            )
    measured = sum("difference" in row for row in rows)
    return {
        "schema_version": SCHEMA_VERSION,
        "shuttle": shuttle,
        "source": source,
        "stage": STAGE,
        "comparability_filter": {
            "library": LIBRARY,
            "excluded_patterns": list(EXCLUDED_FOR_COMPARABILITY),
        },
        "liberty": liberty_identity,
        "klt_pins": baseline["pins"],
        "total": len(rows),
        "measured": measured,
        "filtered_joined": sum("filtered" in row.get("difference", {}) for row in rows),
        "excluded": len(rows) - measured,
        "designs": rows,
    }


def main(argv: list[str] | None = None, transport: Transport | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--shuttle-repo",
        required=True,
        help="owner/name of the shuttle repository that published the artifacts, "
        "e.g. TinyTapeout/tinytapeout-06",
    )
    parser.add_argument(
        "--shuttle-commit",
        required=True,
        help="commit of that repository the artifacts are read at",
    )
    parser.add_argument(
        "--liberty",
        type=Path,
        required=True,
        help="the baseline's Liberty; both sides are priced with it",
    )
    parser.add_argument("--baseline", type=Path, default=BASELINE)
    parser.add_argument(
        "--netlists",
        type=Path,
        default=NETLISTS,
        help="the published file recording each default netlist's baseline_sha256",
    )
    parser.add_argument("--attribution", type=Path, default=ATTRIBUTION)
    parser.add_argument("--sample", type=Path, default=SAMPLE)
    parser.add_argument("--cache-dir", type=Path, default=Path(".cache/tt-corpus"))
    parser.add_argument(
        "--min-interval",
        type=float,
        default=DEFAULT_MIN_INTERVAL_S,
        help="pacing floor in seconds between requests (default %(default)s)",
    )
    args = parser.parse_args(argv)

    try:
        sample = json.loads(args.sample.read_text())
        cache = BlobCache(
            args.cache_dir, transport or PacedHttpTransport(args.min_interval)
        )
        doc = run(
            sample,
            json.loads(args.baseline.read_text()),
            json.loads(args.netlists.read_text()),
            attribution(json.loads(args.attribution.read_text())["designs"]),
            cache,
            repository=args.shuttle_repo,
            commit=args.shuttle_commit,
            liberty=args.liberty,
        )
    except ROW_ERRORS as exc:
        print(json.dumps({"schema_version": SCHEMA_VERSION, "error": str(exc)}))
        return 2
    args.output.write_text(json.dumps(doc, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
