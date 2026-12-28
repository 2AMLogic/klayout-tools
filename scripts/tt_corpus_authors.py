#!/usr/bin/env python3
"""Join the tt06 authors' submitted synthesis figures to klt's default mapping.

Populate the Phase 1 cache as in tt_corpus_baseline.py. With the baseline's
klt, Yosys and sky130A on PATH, run from the repository root:

    libs_ref=$(klt pdk find --pdk sky130A --format json \\
      | python -c 'import json, sys; print(json.load(sys.stdin)["assets"]["libs_ref"])')
    lib="$libs_ref/sky130_fd_sc_hd/lib/sky130_fd_sc_hd__tt_025C_1v80.lib"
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

This file assembles the rows and is the command line. Reading the authors'
artifacts lives in ``tt_corpus_authors_artifacts.py``; Liberty pricing, the
comparability filter and klt's re-mapping live in
``tt_corpus_authors_pricing.py``.
"""

from __future__ import annotations

import argparse
import io
import json
import re
import subprocess
import tarfile
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml
from tt_corpus_authors_artifacts import GITHUB, RAW_URL, STAGE, Excluded, authors_side
from tt_corpus_authors_pricing import (
    EXCLUDED_FOR_COMPARABILITY,
    difference,
    klt_histogram,
    load_liberty,
    split,
)
from tt_corpus_baseline import LIBRARY, SAMPLE
from tt_corpus_fetch import (
    DEFAULT_MIN_INTERVAL_S,
    BlobCache,
    FetchError,
    PacedHttpTransport,
    Transport,
    detect_license,
)

BASELINE = SAMPLE.with_name("tt_sky130_baseline.json")
NETLISTS = SAMPLE.with_name("tt_sky130_optimized.json")
ATTRIBUTION = SAMPLE.with_name("tt06_sky130_attribution.json")
SCHEMA_VERSION = 1
_COMMIT = re.compile(r"[a-f0-9]{40}")
_REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*")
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
